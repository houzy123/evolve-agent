"""编排器 (Orchestrator)

职责：协调认知层（Cognitive Layer）和记忆层（Memory Layer）的协作。

决策逻辑：
1. 查询Memory层（Playbook）
2. 高成功率 → Turbo执行（零Token）
3. 中成功率 → Checkpoint执行（验证）
4. 低成功率/无匹配 → 调用Cognitive层（Agent规划）
5. 执行失败 → 调用Cognitive层（Agent修复）→ Evolution层记录

架构：
    用户任务
       │
       ▼
┌──────────────┐
│  Orchestrator │
│   编排器       │
└──────────────┘
   │         │
   ▼         ▼
Memory层   Cognitive层
(Playbook)   (Agent)
   │         │
   ▼         ▼
Executor   Evolution层
           (学习)

使用示例：
    from core.orchestrator import Orchestrator

    orch = Orchestrator(executor, agent_manager, playbook_manager, metrics)
    await orch.setup()

    result = await orch.execute("知乎登录", stage="zhihu")
    # 自动决策：Turbo / Checkpoint / Agent规划
"""

import time
from typing import Any, Dict, List, Optional

# 核心组件导入
from core.agents.agent_manager import AgentManager
from core.evolution.evolution_engine import EvolutionEngine
from core.executor import BrowserExecutor, Context, DesktopExecutor, ExecutionResult
from core.metrics import MetricsTracker
from core.playbook import Playbook, PlaybookManager
from core.task_analyzer import Step

# 认知层组件（可选依赖，由另一个子代理创建）
try:
    from core.cognitive.planner import CognitivePlanner
    PLANNER_AVAILABLE = True
except ImportError:
    PLANNER_AVAILABLE = False

try:
    from core.cognitive.recovery_analyzer import RecoveryAnalyzer
    RECOVERY_ANALYZER_AVAILABLE = True
except ImportError:
    RECOVERY_ANALYZER_AVAILABLE = False


class Orchestrator:
    """认知-记忆混合编排器

    协调三层架构的工作：
    - Memory层（Turbo/Checkpoint）：日常执行，零Token消耗
    - Cognitive层（Agent规划/修复）：需要思考时调用Agent
    - Evolution层（学习）：Agent干预后将知识沉淀到Playbook

    Attributes:
        executor: 动作执行器（BrowserExecutor或DesktopExecutor）
        agent_manager: Agent管理器（可选）
        playbook_manager: Playbook管理器
        metrics: 性能指标追踪器
        planner: 认知规划器（可选）
        recovery_analyzer: 恢复分析器（可选）
        evolution: 进化引擎
    """

    def __init__(
        self,
        executor: Any,
        agent_manager: Optional[AgentManager],
        playbook_manager: PlaybookManager,
        metrics_tracker: MetricsTracker,
    ):
        """初始化编排器

        Args:
            executor: 执行器实例（BrowserExecutor或DesktopExecutor）
            agent_manager: Agent管理器实例（可为None）
            playbook_manager: Playbook管理器实例
            metrics_tracker: 性能指标追踪器实例
        """
        self.executor = executor
        self.agent_manager = agent_manager
        self.playbook_manager = playbook_manager
        self.metrics = metrics_tracker

        # 三层组件初始化
        # 认知层组件（条件导入，可能由其他子代理创建）
        if PLANNER_AVAILABLE and agent_manager is not None:
            self.planner = CognitivePlanner(agent_manager)
        else:
            self.planner = None

        if RECOVERY_ANALYZER_AVAILABLE and agent_manager is not None:
            self.recovery_analyzer = RecoveryAnalyzer(agent_manager)
        else:
            self.recovery_analyzer = None

        # 进化层（始终可用）
        self.evolution = EvolutionEngine(playbook_manager)

    async def setup(self) -> None:
        """初始化Agent和相关资源

        调用AgentManager的setup进行健康检查。
        如果Agent不可用，仍然可以继续运行（降级模式）。
        """
        if self.agent_manager is not None:
            try:
                await self.agent_manager.setup()
            except Exception as e:
                print(f"[Orchestrator] Agent初始化失败，将使用降级模式: {e}")

    async def execute(
        self,
        task: str,
        stage: str = "",
        variables: Optional[Dict[str, str]] = None,
        screenshot: Optional[bytes] = None,
    ) -> Dict[str, Any]:
        """执行任务的统一入口

        自动决策执行路径：
        1. 查询Playbook（Memory层）
        2. 根据成功率选择执行模式
        3. 需要时调用Agent（Cognitive层）
        4. Agent修复成功后触发Evolution层记录

        Args:
            task: 任务自然语言描述，如"知乎登录"
            stage: 阶段标识（zhihu/wps/wechat）
            variables: 变量替换映射，如{"username": "xxx"}
            screenshot: 当前屏幕截图（PNG bytes，用于Agent规划）

        Returns:
            执行结果字典，包含：
            - success: 整体是否成功
            - mode: 使用的执行模式（turbo/checkpoint/agent）
            - steps: 执行的步数
            - llm_calls: LLM调用次数
            - agent_calls: Agent调用次数
        """
        if variables is None:
            variables = {}

        print(f"[Orchestrator] 执行任务: {task}")

        # 开始指标追踪
        self.metrics.start_task(task, stage, playbook_hit=False)

        # Step 1: 查询Memory层
        playbook = self._find_best_playbook(task, stage)

        result: Dict[str, Any]

        if playbook is not None:
            success_rate = playbook.success_rate
            print(f"[Orchestrator] 找到Playbook: 成功率{success_rate:.0%}")

            # Step 2: 根据成功率决策执行模式
            if success_rate >= 0.85:
                # 高成功率 → Turbo模式（零Token）
                result = await self._execute_turbo(playbook, variables)
            elif success_rate >= 0.5:
                # 中成功率 → Checkpoint模式（验证）
                result = await self._execute_checkpoint(playbook, variables)
            else:
                # 低成功率 → Agent增强模式
                result = await self._execute_with_agent(playbook, variables, screenshot)
        else:
            # 无Playbook → Agent规划模式
            print(f"[Orchestrator] 无匹配Playbook，调用Agent规划...")
            result = await self._execute_agent_planning(task, stage, variables, screenshot)

        # 结束指标追踪
        self.metrics.finish_task(result.get("success", False))

        return result

    def _find_best_playbook(self, task: str, stage: str) -> Optional[Playbook]:
        """查询最佳匹配的Playbook

        通过PlaybookManager.query()按关键词和阶段匹配，
        返回成功率最高的候选。

        Args:
            task: 任务描述
            stage: 阶段标识

        Returns:
            最佳匹配的Playbook对象，无匹配返回None
        """
        results = self.playbook_manager.query(task, stage=stage, top_k=3)
        if results:
            # 返回成功率最高的
            return max(results, key=lambda p: p.success_rate)
        return None

    async def _execute_turbo(
        self, playbook: Playbook, variables: Dict[str, str]
    ) -> Dict[str, Any]:
        """Turbo模式：直接回放Playbook（零Token消耗）

        高成功率Playbook的极速执行模式。
        逐步骤回放，失败时尝试恢复或切换到Agent修复。

        Args:
            playbook: 高成功率的Playbook对象
            variables: 变量替换映射

        Returns:
            执行结果字典
        """
        print(f"[Orchestrator] 模式: Turbo (零Token)")

        steps = playbook.steps
        success_count = 0
        agent_calls = 0

        for i, step_dict in enumerate(steps):
            # 变量替换
            step = self._build_step(step_dict, variables)

            # 执行步骤
            result = await self._execute_step(step)

            if result.get("success"):
                success_count += 1
            else:
                # 执行失败 → 先尝试Playbook内置恢复，再调用Agent修复
                print(f"[Orchestrator] 步骤{i}失败，尝试修复...")
                recovery_result = await self._handle_failure(playbook, i, step_dict, result)
                agent_calls += recovery_result.get("agent_calls", 0)
                if not recovery_result.get("recovered", False):
                    # 更新Playbook统计（标记失败）
                    self.playbook_manager.update_stats(playbook.id, False, time.time())
                    return {
                        "success": False,
                        "mode": "turbo",
                        "failed_at": i,
                        "error": result.get("error", "Unknown error"),
                        "steps": i + 1,
                        "success_steps": success_count,
                        "llm_calls": 0,
                        "agent_calls": agent_calls,
                    }

        # 更新Playbook统计（标记成功）
        self.playbook_manager.update_stats(playbook.id, True, time.time())

        return {
            "success": True,
            "mode": "turbo",
            "steps": len(steps),
            "success_steps": success_count,
            "llm_calls": 0,
            "agent_calls": agent_calls,
        }

    async def _execute_checkpoint(
        self, playbook: Playbook, variables: Dict[str, str]
    ) -> Dict[str, Any]:
        """Checkpoint模式：带验证的回放

        中等成功率Playbook的谨慎执行模式。
        在关键步骤后进行验证，确保执行正确性。

        Args:
            playbook: Playbook对象
            variables: 变量替换映射

        Returns:
            执行结果字典
        """
        print(f"[Orchestrator] 模式: Checkpoint")

        steps = playbook.steps
        checkpoints = getattr(playbook, "checkpoints", [])
        success_count = 0
        agent_calls = 0

        for i, step_dict in enumerate(steps):
            step = self._build_step(step_dict, variables)

            result = await self._execute_step(step)

            if result.get("success"):
                success_count += 1

                # 检查是否有checkpoint需要验证
                cp = self._get_checkpoint_for_step(checkpoints, i)
                if cp is not None:
                    verified = await self._verify_checkpoint(cp)
                    if not verified:
                        print(f"[Orchestrator] Checkpoint验证失败，调用Agent...")
                        recovery = await self._handle_failure(
                            playbook, i, step_dict, {"error": "checkpoint_failed"}
                        )
                        agent_calls += recovery.get("agent_calls", 0)
                        if not recovery.get("recovered", False):
                            self.playbook_manager.update_stats(playbook.id, False, time.time())
                            return {
                                "success": False,
                                "mode": "checkpoint",
                                "failed_at": i,
                                "error": "Checkpoint verification failed",
                                "steps": i + 1,
                                "success_steps": success_count,
                                "llm_calls": 0,
                                "agent_calls": agent_calls,
                            }
            else:
                recovery = await self._handle_failure(playbook, i, step_dict, result)
                agent_calls += recovery.get("agent_calls", 0)
                if not recovery.get("recovered", False):
                    self.playbook_manager.update_stats(playbook.id, False, time.time())
                    return {
                        "success": False,
                        "mode": "checkpoint",
                        "failed_at": i,
                        "error": result.get("error", "Step failed"),
                        "steps": i + 1,
                        "success_steps": success_count,
                        "llm_calls": 0,
                        "agent_calls": agent_calls,
                    }

        # 更新Playbook统计
        self.playbook_manager.update_stats(playbook.id, True, time.time())

        return {
            "success": True,
            "mode": "checkpoint",
            "steps": len(steps),
            "success_steps": success_count,
            "llm_calls": 0,
            "agent_calls": agent_calls,
        }

    async def _execute_with_agent(
        self,
        playbook: Playbook,
        variables: Dict[str, str],
        screenshot: Optional[bytes],
    ) -> Dict[str, Any]:
        """Agent增强模式：Playbook成功率低时Agent辅助

        Playbook存在但成功率低（<50%），先用Agent感知当前状态，
        然后执行Checkpoint模式。

        Args:
            playbook: 成功率低的Playbook对象
            variables: 变量替换映射
            screenshot: 当前屏幕截图

        Returns:
            执行结果字典
        """
        print(f"[Orchestrator] 模式: Agent增强（Playbook成功率低）")

        # 先用Agent感知当前状态
        if screenshot is not None and self.agent_manager is not None:
            try:
                perceive = await self.agent_manager.perceive(
                    screenshot, playbook.task
                )
                print(
                    f"[Orchestrator] Agent感知: "
                    f"{perceive.get('description', '')[:60]}"
                )
            except Exception as e:
                print(f"[Orchestrator] Agent感知失败: {e}")

        # 然后执行Checkpoint模式
        return await self._execute_checkpoint(playbook, variables)

    async def _execute_agent_planning(
        self,
        task: str,
        stage: str,
        variables: Dict[str, str],
        screenshot: Optional[bytes],
    ) -> Dict[str, Any]:
        """Agent规划模式：无Playbook时Agent从零规划

        没有匹配的Playbook时，调用Agent进行任务规划，
        生成新的Playbook并保存到Memory层。

        Args:
            task: 任务描述
            stage: 阶段标识
            variables: 变量替换映射
            screenshot: 当前屏幕截图（Agent规划必需）

        Returns:
            执行结果字典
        """
        print(f"[Orchestrator] 模式: Agent规划（无Playbook）")

        if screenshot is None:
            print(f"[Orchestrator] 错误: Agent规划需要屏幕截图")
            return {
                "success": False,
                "mode": "agent_plan",
                "error": "需要截图",
                "steps": 0,
                "llm_calls": 0,
                "agent_calls": 0,
            }

        if self.agent_manager is None or not self.agent_manager.is_available():
            print(f"[Orchestrator] 错误: Agent不可用")
            return {
                "success": False,
                "mode": "agent_plan",
                "error": "Agent不可用",
                "steps": 0,
                "llm_calls": 0,
                "agent_calls": 0,
            }

        # 调用Agent规划（如果认知层规划器可用则使用，否则降级）
        playbook: Optional[Playbook] = None
        if self.planner is not None:
            try:
                playbook = await self.planner.plan_task(task, screenshot, stage)
            except Exception as e:
                print(f"[Orchestrator] 规划器失败: {e}")

        # 规划器不可用或失败时，使用AgentManager直接规划
        if playbook is None:
            try:
                # 使用AgentManager的decide_action进行逐步规划
                # 这里简化处理：让Agent分析任务并返回步骤列表
                action_result = await self.agent_manager.decide_action(
                    goal=task, screenshot=screenshot
                )
                # 将Agent决策结果转换为Playbook步骤
                steps = self._convert_agent_action_to_steps(action_result)
                if steps:
                    playbook = self.playbook_manager.record(
                        task=task, stage=stage, steps=steps, success=True
                    )
            except Exception as e:
                print(f"[Orchestrator] Agent规划失败: {e}")

        if playbook is None:
            return {
                "success": False,
                "mode": "agent_plan",
                "error": "Agent规划失败",
                "steps": 0,
                "llm_calls": 1,
                "agent_calls": 1,
            }

        print(
            f"[Orchestrator] Agent生成新Playbook已保存: "
            f"{len(playbook.steps)} 步骤"
        )

        # 用新生成的Playbook执行Checkpoint模式
        result = await self._execute_checkpoint(playbook, variables)
        result["mode"] = "agent_plan"
        result["llm_calls"] = result.get("llm_calls", 0) + 1
        result["agent_calls"] = result.get("agent_calls", 0) + 1
        return result

    async def _handle_failure(
        self,
        playbook: Playbook,
        step_index: int,
        step_dict: Dict[str, Any],
        error_result: Dict[str, Any],
    ) -> Dict[str, Any]:
        """处理执行失败：调用Agent分析并修复

        修复顺序：
        1. 先检查Playbook内置的recovery策略
        2. 内置恢复失败 → 调用Agent分析错误
        3. Agent修复成功 → 触发Evolution层记录

        Args:
            playbook: 当前执行的Playbook
            step_index: 失败步骤索引
            step_dict: 失败的步骤字典
            error_result: 错误结果字典

        Returns:
            恢复结果字典，包含recovered标志和agent_calls计数
        """
        error_info = error_result.get("error", "Unknown error")
        agent_calls = 0

        # 1. 先检查Playbook内置的recovery
        recovery = step_dict.get("recovery", {})
        if recovery and recovery.get("actions"):
            print(
                f"[Orchestrator] 尝试Playbook内置恢复策略: "
                f"{recovery.get('condition', '')}"
            )
            recovered = await self._execute_recovery_actions(recovery["actions"])
            if recovered:
                # 重试原步骤
                step = self._build_step(step_dict, {})
                retry = await self._execute_step(step)
                if retry.get("success"):
                    print(f"[Orchestrator] 内置恢复成功")
                    return {"recovered": True, "method": "playbook_recovery", "agent_calls": 0}

        # 2. 内置恢复失败 → 调用Agent分析
        if self.agent_manager is not None and self.agent_manager.is_available():
            print(f"[Orchestrator] 调用Agent分析错误...")

            # 截图当前状态
            screenshot = await self._capture_screenshot()

            if screenshot is not None:
                try:
                    # 优先使用RecoveryAnalyzer（如果可用）
                    if self.recovery_analyzer is not None:
                        recovery_result = await self.recovery_analyzer.analyze(
                            error_info=error_info,
                            screenshot=screenshot,
                            failed_step=step_dict,
                        )
                    else:
                        # 降级：直接使用AgentManager的analyze_error
                        recovery_result = await self.agent_manager.analyze_error(
                            screenshot=screenshot,
                            error_info=error_info,
                        )
                    agent_calls += 1

                    # 执行Agent建议的恢复动作
                    actions = recovery_result.get("actions", [])
                    if not actions:
                        actions = recovery_result.get("recovery_actions", [])

                    for action in actions:
                        action_step = self._build_step(action, {})
                        await self._execute_step(action_step)

                    # 重试原步骤
                    step = self._build_step(step_dict, {})
                    retry = await self._execute_step(step)

                    if retry.get("success"):
                        print(f"[Orchestrator] Agent修复成功")

                        # 3. 进化Playbook！将Agent学到的知识写入
                        should_update = recovery_result.get(
                            "should_update_playbook", True
                        )
                        if should_update:
                            await self.evolution.record_intervention(
                                playbook_id=playbook.id,
                                intervention_type="recovery",
                                failed_step_index=step_index,
                                agent_recovery=recovery_result,
                                success=True,
                            )

                        return {
                            "recovered": True,
                            "method": "agent_recovery",
                            "agent_calls": agent_calls,
                        }
                except Exception as e:
                    print(f"[Orchestrator] Agent修复异常: {e}")

        return {"recovered": False, "agent_calls": agent_calls}

    async def _execute_step(self, step: Step) -> Dict[str, Any]:
        """执行单个步骤

        复用原有executor的execute方法，将Step和Context传给executor。

        Args:
            step: Step数据类实例

        Returns:
            执行结果字典（success/error格式）
        """
        try:
            context = Context(page=getattr(self.executor, "page", None))
            result = await self.executor.execute(step, context)
            # ExecutionResult是dataclass，有success和message属性
            if hasattr(result, "success"):
                if result.success:
                    return {"success": True}
                else:
                    return {
                        "success": False,
                        "error": getattr(result, "message", "Unknown error"),
                    }
            # 兼容字典格式
            return dict(result) if isinstance(result, dict) else {"success": bool(result)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    async def _execute_recovery_actions(self, actions: List[Dict[str, Any]]) -> bool:
        """执行恢复动作序列

        逐个执行恢复动作，任何一个失败则返回False。

        Args:
            actions: 恢复动作列表

        Returns:
            是否全部恢复成功
        """
        if not actions:
            return False

        print(f"[Orchestrator] 执行恢复策略 ({len(actions)} 个动作)")

        for action in actions:
            step = self._build_step(action, {})
            try:
                result = await self._execute_step(step)
                if not result.get("success"):
                    print(f"[Orchestrator] 恢复动作失败: {action.get('target', '')}")
                    return False
            except Exception as e:
                print(f"[Orchestrator] 恢复动作异常: {e}")
                return False

        print(f"[Orchestrator] 恢复成功")
        return True

    async def _verify_checkpoint(self, checkpoint: Dict[str, Any]) -> bool:
        """验证checkpoint

        轻量级验证，不消耗Token：
        - url_contains: 检查当前URL
        - element_exists: 检查元素是否存在
        - text_visible: 检查文本是否可见

        Args:
            checkpoint: 检查点配置字典

        Returns:
            验证是否通过
        """
        verify_type = checkpoint.get("verify_type", "")
        verify_value = checkpoint.get("verify_value", "")

        if not verify_type or not verify_value:
            return True

        try:
            executor_page = getattr(self.executor, "page", None)
            if executor_page is None:
                return True  # 无法验证时默认通过

            if verify_type == "url_contains":
                current_url = executor_page.url
                return verify_value in current_url

            elif verify_type == "element_exists":
                locator = executor_page.locator(verify_value)
                count = await locator.count()
                return count > 0

            elif verify_type == "text_visible":
                content = await executor_page.content()
                return verify_value in content

            return True  # 未知类型默认通过

        except Exception as e:
            print(f"[Orchestrator] Checkpoint验证异常: {e}")
            return False

    async def _capture_screenshot(self) -> Optional[bytes]:
        """捕获屏幕截图

        优先使用executor.page的screenshot方法。

        Returns:
            PNG格式的截图bytes，失败返回None
        """
        try:
            executor_page = getattr(self.executor, "page", None)
            if executor_page is not None:
                return await executor_page.screenshot()
        except Exception:
            pass
        return None

    def _get_checkpoint_for_step(
        self, checkpoints: List[Dict[str, Any]], step_index: int
    ) -> Optional[Dict[str, Any]]:
        """获取指定步骤的checkpoint配置

        Args:
            checkpoints: 检查点列表
            step_index: 步骤索引

        Returns:
            对应的checkpoint字典，未找到返回None
        """
        for cp in checkpoints:
            if cp.get("step_index") == step_index:
                return cp
        return None

    def _build_step(
        self, step_dict: Dict[str, Any], variables: Dict[str, str]
    ) -> Step:
        """从字典构建Step数据类

        支持变量替换，将 {{key}} 替换为 variables 中的值。

        Args:
            step_dict: 步骤字典，包含action/target/selector/value/timeout等
            variables: 变量替换映射

        Returns:
            Step数据类实例
        """
        action = step_dict.get("action", "wait")
        target = step_dict.get("target", "")
        selector = step_dict.get("selector", "")
        value = step_dict.get("value", "")
        timeout = step_dict.get("timeout", 10)

        # 变量替换
        if variables:
            selector = self._replace_vars(selector, variables)
            value = self._replace_vars(value, variables)
            target = self._replace_vars(target, variables)

        return Step(
            action=action,
            target=target,
            selector=selector,
            value=value,
            timeout=timeout,
        )

    @staticmethod
    def _replace_vars(text: str, variables: Dict[str, str]) -> str:
        """替换文本中的变量占位符

        将 {{key}} 格式的占位符替换为对应值。

        Args:
            text: 原始文本
            variables: 变量映射

        Returns:
            替换后的文本
        """
        if not text or not variables:
            return text
        result = text
        for key, val in variables.items():
            result = result.replace(f"{{{{{key}}}}}", str(val))
        return result

    @staticmethod
    def _convert_agent_action_to_steps(action_result: Dict[str, Any]) -> List[Dict[str, Any]]:
        """将Agent决策结果转换为Playbook步骤列表

        Agent返回的是单个动作，将其包装为步骤列表。
        实际项目中可能需要更复杂的转换逻辑。

        Args:
            action_result: Agent决策结果字典

        Returns:
            Playbook步骤字典列表
        """
        steps: List[Dict[str, Any]] = []

        action = action_result.get("action", "")
        params = action_result.get("params", {})

        if action and action != "unknown":
            step = {
                "action": action,
                "target": params.get("target", "agent_decided"),
                "selector": params.get("selector", ""),
                "value": params.get("value", ""),
                "timeout": params.get("timeout", 10),
            }
            steps.append(step)

        return steps
