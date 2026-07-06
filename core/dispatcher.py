"""智能调度器 (SmartDispatcher) — EVOLVE架构核心

实现三种执行模式的智能切换：
- Mode A (Turbo Replay): 零感知直接回放，零Token消耗
- Mode B (Checkpoint Validate): 关键检查点验证，少量Token
- Mode C (Full Planning): 完整LLM规划，一次性消耗

决策依据：
1. Playbook是否存在
2. Playbook成功率
3. 当前上下文是否匹配Playbook
4. 历史失败模式

Usage::

    dispatcher = SmartDispatcher(executor, llm_client, playbook_manager)
    result = await dispatcher.execute("写知乎文章", stage="zhihu")
"""

import asyncio
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

from core.executor import BrowserExecutor, Context, DesktopExecutor, ExecutionResult
from core.exception_handler import ExceptionHandler
from core.llm import LLMClient
from core.metrics import MetricsTracker
from core.playbook import Playbook, PlaybookManager
from core.task_analyzer import Step, TaskAnalyzer
from core.verifier import Verifier, VerifyType
from loguru import logger

# Agent集成（可选依赖）
try:
    from core.agents.agent_manager import AgentManager
    AGENT_AVAILABLE = True
except ImportError:
    AGENT_AVAILABLE = False


class ExecutionMode(Enum):
    """执行模式"""
    TURBO_REPLAY = "turbo"           # Mode A: 零感知回放
    CHECKPOINT_VALIDATE = "checkpoint"  # Mode B: 检查点验证
    FULL_PLANNING = "planning"       # Mode C: 完整规划


@dataclass
class ExecutionResult:
    """执行结果"""
    success: bool
    message: str
    mode: ExecutionMode
    steps_executed: int = 0
    llm_calls: int = 0
    duration: float = 0.0


class SmartDispatcher:
    """智能调度器 — 根据任务和Playbook状态选择最优执行模式。

    Args:
        executor: 执行器（BrowserExecutor或DesktopExecutor）
        llm_client: LLM客户端（用于Mode C规划）
        playbook_manager: 操作手册管理器
        metrics_tracker: 指标追踪器（可选）
        turbo_threshold: Turbo模式成功率阈值（默认0.85）
        checkpoint_threshold: 检查点模式成功率阈值（默认0.5）
    """

    def __init__(
        self,
        executor: Any,
        llm_client: LLMClient,
        playbook_manager: PlaybookManager,
        metrics_tracker: Optional[MetricsTracker] = None,
        turbo_threshold: float = 0.85,
        checkpoint_threshold: float = 0.5,
        enable_verification: bool = True,
        enable_exception_handling: bool = True,
        agent_manager=None,
    ):
        self.executor = executor
        self.llm = llm_client
        self.playbooks = playbook_manager
        self.metrics = metrics_tracker
        self.turbo_threshold = turbo_threshold
        self.checkpoint_threshold = checkpoint_threshold
        self.agent_manager = agent_manager  # Agent管理器（可选）
        self._step_count = 0  # 当前执行步数
        self.task_analyzer = TaskAnalyzer(llm_client)

        # 新增：验证器和异常处理器
        self.verifier = Verifier(executor) if enable_verification else None
        self.exception_handler = ExceptionHandler(
            llm_client, executor, self.verifier
        ) if enable_exception_handling else None

    async def execute(self, task: str, stage: str = "zhihu", variables: Dict[str, str] = None) -> ExecutionResult:
        """执行任务的智能入口。

        自动决策使用哪种模式执行。

        Args:
            task: 任务描述
            stage: 阶段（zhihu/wps/wechat）
            variables: 变量替换（如 {"title": "xxx"}）

        Returns:
            ExecutionResult
        """
        start_time = time.time()
        variables = variables or {}

        # Step 1: 查询Playbook
        playbook = self._find_best_playbook(task, stage)

        # Step 2: 决策执行模式
        mode = self._decide_mode(task, playbook)
        print(f"[*] 调度决策: {mode.value} 模式")
        print(f"    Playbook: {'命中' if playbook else '未命中'}")
        if playbook:
            print(f"    成功率: {playbook.success_rate:.0%}")
            print(f"    版本: v{playbook.version if hasattr(playbook, 'version') else 1}")

        # Step 3: 按模式执行
        if mode == ExecutionMode.TURBO_REPLAY:
            result = await self._execute_turbo(playbook, variables)
        elif mode == ExecutionMode.CHECKPOINT_VALIDATE:
            result = await self._execute_checkpoint(playbook, variables)
        else:  # FULL_PLANNING
            result = await self._execute_planning(task, stage, variables)

        duration = time.time() - start_time

        # 记录指标
        if self.metrics:
            self.metrics.record_step(duration, result.success)

        return ExecutionResult(
            success=result.success,
            message=result.message,
            mode=mode,
            steps_executed=getattr(result, 'steps_executed', 0),
            llm_calls=getattr(result, 'llm_calls', 0),
            duration=duration,
        )

    def _find_best_playbook(self, task: str, stage: str) -> Optional[Playbook]:
        """查找最佳匹配的Playbook。"""
        candidates = self.playbooks.query(task, stage, top_k=3)
        if not candidates:
            return None
        # 按成功率排序，返回最佳
        return max(candidates, key=lambda p: p.success_rate)

    def _decide_mode(self, task: str, playbook: Optional[Playbook]) -> ExecutionMode:
        """决策执行模式。

        决策逻辑：
        1. 无Playbook → Mode C（完整规划）
        2. Playbook成功率高(>85%) + 上下文匹配 → Mode A（Turbo）
        3. Playbook成功率中(50-85%) → Mode B（检查点验证）
        4. Playbook成功率低(<50%) → Mode C（重新规划）
        """
        if not playbook:
            logger.info("No playbook found → Mode C (Full Planning)")
            return ExecutionMode.FULL_PLANNING

        # 检查成功率
        if playbook.success_rate >= self.turbo_threshold:
            logger.info(f"Playbook success rate {playbook.success_rate:.0%} → Mode A (Turbo)")
            return ExecutionMode.TURBO_REPLAY
        elif playbook.success_rate >= self.checkpoint_threshold:
            logger.info(f"Playbook success rate {playbook.success_rate:.0%} → Mode B (Checkpoint)")
            return ExecutionMode.CHECKPOINT_VALIDATE
        else:
            logger.info(f"Playbook success rate {playbook.success_rate:.0%} too low → Mode C (Re-plan)")
            return ExecutionMode.FULL_PLANNING

    async def _execute_turbo(self, playbook: Playbook, variables: Dict[str, str]) -> Any:
        """Mode A: Turbo Replay — 零感知直接回放。

        最快的模式，零LLM调用，零截图。
        只在步骤失败时才检查是否有恢复策略。

        Args:
            playbook: 操作手册
            variables: 变量替换

        Returns:
            执行结果
        """
        print("\n[Mode A: Turbo Replay — 零感知高速回放]")

        steps = playbook.steps
        success_count = 0

        for i, step_dict in enumerate(steps):
            # 变量替换
            selector = self._replace_vars(step_dict.get("selector", ""), variables)
            value = self._replace_vars(step_dict.get("value", ""), variables)

            step = Step(
                action=step_dict["action"],
                target=step_dict["target"],
                selector=selector,
                value=value,
                timeout=step_dict.get("timeout", 10),
            )

            print(f"  [{i+1}/{len(steps)}] {step.action}: {step.target}")
            result = await self.executor.execute(step, Context())

            if result.success:
                success_count += 1

                # 关键步骤后验证（新增！）
                checkpoint = step_dict.get("checkpoint")
                if checkpoint and self.verifier:
                    await self._run_checkpoint_verification(step_dict, i+1)

                # Agent感知检查：每隔3步检查一次状态
                if i > 0 and i % 3 == 0:
                    status_ok = await self._agent_perceive_and_adjust(i)
                    if not status_ok:
                        print("  [Agent] 建议切换至Checkpoint模式验证")
                        # 切换到Checkpoint模式验证剩余步骤
                        return await self._execute_checkpoint(playbook, variables, start_index=i)
            else:
                print(f"  [!] 步骤失败: {result.message}")

                # 1. 先尝试Playbook内置的恢复策略
                checkpoint = step_dict.get("checkpoint")
                if checkpoint:
                    recovery_actions = checkpoint.get("recovery", {}).get("actions", [])
                    if recovery_actions:
                        print(f"  [*] 尝试Playbook恢复策略...")
                        recovered = await self._execute_recovery_actions(recovery_actions, variables)
                        if recovered:
                            print(f"  [+] Playbook恢复成功")
                            success_count += 1
                            continue

                # 2. Playbook恢复失败 → 调用异常处理器（LLM深度思考）
                if self.exception_handler:
                    print(f"  [*] 调用异常处理器（LLM分析）...")
                    recovery_result = await self.exception_handler.handle(
                        step=step_dict,
                        error=result.message,
                        playbook=playbook,
                        step_index=i,
                    )
                    if recovery_result.recovered:
                        print(f"  [+] LLM恢复成功: {recovery_result.strategy}")
                        success_count += 1
                        continue
                    else:
                        print(f"  [-] LLM恢复也失败")
                else:
                    print(f"  [-] 恢复失败，继续下一步")

        # 更新Playbook统计
        success = success_count >= len(steps) * 0.8  # 80%步骤成功算整体成功
        self.playbooks.update_stats(playbook.id, success, time.time())

        return type('Result', (), {
            'success': success,
            'message': f"Turbo完成: {success_count}/{len(steps)} 步成功",
            'steps_executed': len(steps),
            'llm_calls': 0,  # 零LLM调用！
        })()

    async def _execute_checkpoint(self, playbook: Playbook, variables: Dict[str, str], start_index: int = 0) -> Any:
        """Mode B: Checkpoint Validate — 检查点验证。

        在关键步骤进行验证，其他步骤直接执行。

        Args:
            playbook: 操作手册
            variables: 变量替换
            start_index: 起始步骤索引（从Agent切换时使用）

        Returns:
            执行结果
        """
        if start_index > 0:
            print(f"\n[Mode B: Checkpoint Validate — 从步骤{start_index}开始验证]")
        else:
            print("\n[Mode B: Checkpoint Validate — 检查点验证模式]")

        steps = playbook.steps
        success_count = 0
        llm_calls = 0

        for i, step_dict in enumerate(steps[start_index:], start=start_index):
            selector = self._replace_vars(step_dict.get("selector", ""), variables)
            value = self._replace_vars(step_dict.get("value", ""), variables)

            step = Step(
                action=step_dict["action"],
                target=step_dict["target"],
                selector=selector,
                value=value,
                timeout=step_dict.get("timeout", 10),
            )

            # 检查点验证
            checkpoint = step_dict.get("checkpoint")
            if checkpoint:
                print(f"  [{i+1}/{len(steps)}] {step.action}: {step.target} [检查点]")
                verified = await self._verify_checkpoint(checkpoint)
                if not verified:
                    print(f"  [!] 检查点未通过，尝试恢复...")
                    recovery = checkpoint.get("recovery")
                    if recovery:
                        await self._execute_recovery_actions(recovery, variables)
                        llm_calls += 1
            else:
                print(f"  [{i+1}/{len(steps)}] {step.action}: {step.target}")

            result = await self.executor.execute(step, Context())
            if result.success:
                success_count += 1

        success = success_count >= len(steps) * 0.8
        self.playbooks.update_stats(playbook.id, success, time.time())

        return type('Result', (), {
            'success': success,
            'message': f"Checkpoint完成: {success_count}/{len(steps)} 步成功",
            'steps_executed': len(steps),
            'llm_calls': llm_calls,
        })()

    async def _execute_planning(self, task: str, stage: str, variables: Dict[str, str]) -> Any:
        """Mode C: Full Planning — 完整LLM规划。

        新任务或Playbook成功率太低时，调用LLM完整规划。
        规划完成后自动记录为新的Playbook。

        Args:
            task: 任务描述
            stage: 阶段
            variables: 变量替换

        Returns:
            执行结果
        """
        print("\n[Mode C: Full Planning — 完整LLM规划模式]")
        print(f"  [*] LLM分析任务: {task}")

        # 调用LLM规划
        plan = await self.task_analyzer.analyze(task, {"stage": stage})
        llm_calls = 1

        print(f"  [+] LLM规划完成: {len(plan.steps)} 步")
        for i, step in enumerate(plan.steps):
            print(f"    {i+1}. {step.action}: {step.target}")

        # 执行步骤
        success_count = 0
        for i, step in enumerate(plan.steps):
            # 变量替换
            step.selector = self._replace_vars(step.selector, variables)
            step.value = self._replace_vars(step.value, variables)

            print(f"  [{i+1}/{len(plan.steps)}] {step.action}: {step.target}")
            result = await self.executor.execute(step, Context())
            if result.success:
                success_count += 1

        success = success_count >= len(plan.steps) * 0.8

        # 记录为新的Playbook（关键！）
        steps_dict = []
        for s in plan.steps:
            steps_dict.append({
                "action": s.action,
                "target": s.target,
                "selector": s.selector,
                "value": s.value,
                "timeout": s.timeout,
                "retry": s.retry,
            })

        playbook = self.playbooks.record(task, stage, steps_dict, success=success)
        print(f"  [+] 已记录为新Playbook: {playbook.id}")

        return type('Result', (), {
            'success': success,
            'message': f"Planning完成: {success_count}/{len(plan.steps)} 步成功",
            'steps_executed': len(plan.steps),
            'llm_calls': llm_calls,
        })()

    async def _verify_checkpoint(self, checkpoint: Dict) -> bool:
        """验证检查点。

        轻量级验证，不使用LLM：
        - url_contains: 检查URL
        - element_exists: 检查元素存在
        - text_visible: OCR检查文字
        """
        verify_type = checkpoint.get("verify_type", "")
        verify_value = checkpoint.get("verify_value", "")

        try:
            if verify_type == "url_contains":
                if hasattr(self.executor, 'page'):
                    current_url = self.executor.page.url
                    return verify_value in current_url
                return True  # 桌面应用无法检查URL

            elif verify_type == "element_exists":
                if hasattr(self.executor, 'page'):
                    locator = self.executor.page.locator(verify_value)
                    return await locator.count() > 0
                return True

            elif verify_type == "text_visible":
                # 轻量OCR或文本搜索
                if hasattr(self.executor, 'page'):
                    content = await self.executor.page.content()
                    return verify_value in content
                return True

            return True  # 默认通过

        except Exception as e:
            logger.warning(f"Checkpoint verification failed: {e}")
            return False

    async def _run_checkpoint_verification(self, step_dict: Dict, step_num: int):
        """运行检查点验证（轻量，零LLM调用）"""
        checkpoint = step_dict.get("checkpoint", {})
        verify_type_str = checkpoint.get("verify_type", "")
        verify_value = checkpoint.get("verify_value", "")

        if not verify_type_str or not verify_value:
            return

        # 映射verify_type字符串到VerifyType枚举
        type_mapping = {
            "url_contains": VerifyType.URL_CONTAINS,
            "element_exists": VerifyType.ELEMENT_EXISTS,
            "text_present": VerifyType.TEXT_PRESENT,
            "modal_absent": VerifyType.MODAL_ABSENT,
        }

        vtype = type_mapping.get(verify_type_str)
        if vtype is None:
            return

        print(f"      [验证] {verify_type_str}: '{verify_value[:50]}...' ")
        result = await self.verifier.verify(vtype, verify_value)

        if result.success:
            print(f"      [✓] 验证通过")
        else:
            print(f"      [✗] 验证失败: {result.actual[:100]}")

    async def _execute_recovery_actions(self, actions: List[Dict], variables: Dict) -> bool:
        """执行恢复操作序列。

        Args:
            actions: 恢复动作列表，每个动作是 dict 格式。
            variables: 变量替换映射。

        Returns:
            是否全部恢复成功。
        """
        if not actions:
            return False

        print(f"  [*] 执行恢复策略 ({len(actions)} 个动作)")

        for action in actions:
            step = Step(
                action=action.get("action", "wait"),
                target=action.get("target", "recovery"),
                selector=self._replace_vars(action.get("selector", ""), variables),
                value=self._replace_vars(action.get("value", ""), variables),
                timeout=action.get("timeout", 5),
            )

            try:
                result = await self.executor.execute(step, Context())
                if not result.success:
                    print(f"  [-] 恢复动作失败: {step.target}")
                    return False
                await asyncio.sleep(0.5)
            except Exception as e:
                print(f"  [-] 恢复动作异常: {e}")
                return False

        print(f"  [+] 恢复成功")
        return True

    async def _execute_recovery(self, checkpoint: Dict, variables: Dict) -> bool:
        """执行恢复策略（兼容旧方法）。"""
        recovery = checkpoint.get("recovery")
        if not recovery:
            return False
        actions = recovery.get("actions", []) if isinstance(recovery, dict) else []
        return await self._execute_recovery_actions(actions, variables)

    async def _capture_screenshot(self) -> Optional[bytes]:
        """捕获当前屏幕截图"""
        try:
            if hasattr(self.executor, 'page') and self.executor.page:
                return await self.executor.page.screenshot()
        except Exception:
            pass
        return None

    async def _agent_perceive_and_adjust(self, step_index: int) -> bool:
        """Agent感知当前状态，预判问题

        每隔3步调用Agent感知屏幕，如果Agent检测到异常，
        切换到Checkpoint模式进行验证。

        Returns:
            True: 状态正常，继续Turbo
            False: 检测到异常，建议切换模式
        """
        if not self.agent_manager or not self.agent_manager.is_available():
            return True  # Agent不可用，继续Turbo

        if step_index % 3 != 0:  # 每3步检查一次
            return True

        try:
            # 截图当前状态
            screenshot = await self._capture_screenshot()
            if not screenshot:
                return True

            # Agent感知
            result = await self.agent_manager.perceive(
                screenshot,
                f"执行Playbook步骤 {step_index}，检查页面状态是否正常"
            )

            if result.get("status") == "ok":
                description = result.get("description", "")
                # 如果Agent检测到弹窗、错误提示等，建议切换模式
                alert_keywords = ["弹窗", "错误", "提示", "警告", "alert", "error", "popup"]
                if any(kw in description.lower() for kw in alert_keywords):
                    print(f"  [Agent] 检测到异常: {description[:60]}")
                    return False

            return True
        except Exception as e:
            print(f"  [Agent] 感知失败: {e}")
            return True  # 感知失败不阻断执行

    def _replace_vars(self, text: str, variables: Dict[str, str]) -> str:
        """替换变量占位符。"""
        if not text:
            return text
        result = text
        for key, value in variables.items():
            result = result.replace(f"{{{{{key}}}}}", value)
        return result
