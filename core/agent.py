"""主Agent类 - 协调所有组件。

``Agent`` 是 AI Desktop Agent 的核心控制器，负责任务执行的完整生命周期：

1. **查询操作手册**（Playbook）→ 2. **快速执行** 或 **LLM 规划执行**
→ 3. **记录结果** → 4. **返回指标**

它将 ``TaskAnalyzer``、``PlaybookManager``、``VisionPerceptor``、
``ActionExecutor``、``RecoveryStrategy``、``MetricsTracker`` 和
``SuccessMemory`` 等组件协调在一起，形成完整的任务执行流水线。

Usage:
    agent = Agent({
        "llm_api_key": "sk-xxxxx",
        "llm_base_url": "https://api.deepseek.com/v1",
        "llm_model": "deepseek-chat",
        "headless": False,
        "slow_mo": 100,
        "playbook_dir": "./playbooks",
        "max_retry": 3,
        "step_timeout": 15,
    })
    metrics = await agent.run("在知乎搜索Python并点赞第一个回答", stage="zhihu")
    print(metrics.to_dict())
"""

import asyncio
import os
import time
from typing import Any, Dict, List, Optional

from loguru import logger

from core.executor import BrowserExecutor, Context, DesktopExecutor, ExecutionResult
from core.llm import LLMClient
from core.memory import SuccessMemory
from core.metrics import Metrics, MetricsTracker
from core.playbook import Playbook, PlaybookManager
from core.recovery import ErrorDetector, RecoveryStrategy
from core.task_analyzer import ExecutionPlan, Step, TaskAnalyzer
from core.vision import PageState, VisionPerceptor


class Agent:
    """AI Desktop Agent 主类。

    协调所有子组件完成任务的规划、执行、恢复和记录。

    Args:
        config: 配置字典，包含以下字段：
            - llm_api_key (str): LLM API 密钥。
            - llm_base_url (str): LLM API 基础 URL。
            - llm_model (str): 模型名称，默认 "deepseek-chat"。
            - headless (bool): 是否无头模式，默认 False。
            - slow_mo (int): 操作延迟（毫秒），默认 100。
            - playbook_dir (str): 操作手册存储目录，默认 "./playbooks"。
            - max_retry (int): 最大重试次数，默认 3。
            - step_timeout (int): 步骤超时（秒），默认 15。

    Attributes:
        config: 原始配置字典。
        llm: ``LLMClient`` 实例。
        task_analyzer: ``TaskAnalyzer`` 实例。
        playbook_manager: ``PlaybookManager`` 实例。
        vision: ``VisionPerceptor`` 实例。
        recovery: ``RecoveryStrategy`` 实例。
        error_detector: ``ErrorDetector`` 实例。
        metrics_tracker: ``MetricsTracker`` 实例。
        memory: ``SuccessMemory`` 实例。
        browser_executor: ``BrowserExecutor`` 实例（延迟初始化）。
        desktop_executor: ``DesktopExecutor`` 实例（延迟初始化）。
        _last_metrics: 最近一次任务的指标。
    """

    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = config

        # 初始化 LLM 客户端
        self.llm = LLMClient(
            api_key=config["llm_api_key"],
            base_url=config["llm_base_url"],
            model=config.get("llm_model", "deepseek-chat"),
        )

        # 初始化各组件
        self.task_analyzer = TaskAnalyzer(self.llm)
        self.playbook_manager = PlaybookManager(
            storage_dir=config.get("playbook_dir", "./playbooks")
        )
        self.vision = VisionPerceptor(use_ocr=False)
        self.recovery = RecoveryStrategy()
        self.error_detector = ErrorDetector()
        self.metrics_tracker = MetricsTracker()
        self.memory = SuccessMemory(
            storage_dir=config.get("memory_dir", "./memory")
        )

        # 执行器延迟初始化
        self.browser_executor: Optional[BrowserExecutor] = None
        self.desktop_executor: Optional[DesktopExecutor] = None

        self._last_metrics: Optional[Metrics] = None

        logger.info("Agent initialized")

    async def run(self, task: str, stage: str = "zhihu") -> Metrics:
        """执行一个任务的主入口。

        完整的执行流程：
        1. 查询操作手册，看是否有匹配的历史记录。
        2. 如果有匹配手册 → 使用 ``_execute_with_playbook`` 快速执行。
        3. 如果没有匹配手册 → 使用 ``_execute_with_planning`` LLM 规划后执行。
        4. 执行结束后，更新操作手册和记忆。
        5. 返回执行指标。

        Args:
            task: 用户的自然语言任务描述。
            stage: 阶段标识，可选 ``zhihu``、``wps``、``wechat``，默认 ``zhihu``。

        Returns:
            ``Metrics`` 实例，包含完整的执行指标。
        """
        logger.info(f"=" * 60)
        logger.info(f"Agent.run: task='{task}' stage='{stage}'")
        logger.info(f"=" * 60)

        # 1. 查询操作手册
        matching_playbooks = self.playbook_manager.query(task, stage, top_k=3)
        best_playbook = matching_playbooks[0] if matching_playbooks else None

        # 2. 根据是否有手册选择执行策略
        success = False
        if best_playbook and best_playbook.success_rate >= 0.7:
            logger.info(f"Playbook hit: {best_playbook.id} (success_rate={best_playbook.success_rate:.2%})")
            self.metrics_tracker.start_task(task, stage, playbook_hit=True)
            try:
                success = await self._execute_with_playbook(best_playbook, {})
            except Exception as exc:
                logger.error(f"Playbook execution failed: {exc}")
                success = False
        else:
            logger.info("No matching playbook found, using LLM planning")
            self.metrics_tracker.start_task(task, stage, playbook_hit=False)
            try:
                success = await self._execute_with_planning(task, stage)
            except Exception as exc:
                logger.error(f"Planned execution failed: {exc}")
                success = False

        # 3. 完成任务并获取指标
        metrics = self.metrics_tracker.finish_task(success)
        self._last_metrics = metrics

        # 4. 保存执行记忆
        self.memory.add(
            task=task,
            stage=stage,
            steps=[],  # 简化：实际应收集执行的步骤
            duration=metrics.duration_total,
            success=success,
        )

        logger.info(f"Task completed: success={success}, duration={metrics.duration_total:.2f}s")
        return metrics

    async def _execute_with_playbook(
        self, playbook: Playbook, variables: Dict[str, Any]
    ) -> bool:
        """使用已有操作手册快速执行。

        按手册中记录的步骤依次执行，如果某步骤失败，则尝试 LLM 重规划。

        Args:
            playbook: 匹配到的操作手册。
            variables: 变量替换映射。

        Returns:
            任务整体是否成功。
        """
        logger.info(f"Executing with playbook: {playbook.id}")

        # 初始化浏览器执行器
        if self.browser_executor is None:
            self.browser_executor = BrowserExecutor(
                headless=self.config.get("headless", False),
                slow_mo=self.config.get("slow_mo", 100),
                metrics_tracker=self.metrics_tracker,
            )
            await self.browser_executor.setup()

        context = Context(
            page=self.browser_executor.page,
            variables=variables,
        )

        all_success = True
        for i, step_dict in enumerate(playbook.steps):
            step = Step(
                action=step_dict.get("action", "wait"),
                target=step_dict.get("target", ""),
                selector=step_dict.get("selector", ""),
                value=step_dict.get("value", ""),
                timeout=step_dict.get("timeout", 10),
                retry=step_dict.get("retry", 3),
            )

            logger.info(f"Playbook step {i + 1}/{len(playbook.steps)}: {step.action} -> {step.target}")
            step_success = await self._execute_step(step, context)

            if step_success:
                self.metrics_tracker.record_step(0.0, True)  # 耗时在 _execute_step 内部记录
            else:
                all_success = False
                logger.error(f"Playbook step {i + 1} failed: {step.target}")
                break

        # 更新手册统计
        self.playbook_manager.update_stats(
            playbook.id, success=all_success, duration=self._get_elapsed()
        )

        return all_success

    async def _execute_with_planning(self, task: str, stage: str) -> bool:
        """使用 LLM 规划执行。

        1. 调用 ``TaskAnalyzer`` 生成执行计划。
        2. 按步骤执行。
        3. 记录新的操作手册。

        Args:
            task: 任务描述。
            stage: 阶段标识。

        Returns:
            任务整体是否成功。
        """
        logger.info(f"Executing with LLM planning")

        # 1. LLM 规划
        try:
            plan = await self.task_analyzer.analyze(
                task, stage_info={"stage": stage}
            )
            # 记录 LLM 使用（通过 task_analyzer 间接使用 LLM）
            # 实际 token 消耗在 llm.chat 内部已记录
        except Exception as exc:
            logger.error(f"Task analysis failed: {exc}")
            return False

        logger.info(f"Execution plan: {plan.task_summary}, steps={len(plan.steps)}")

        # 2. 初始化执行器
        if self.browser_executor is None:
            self.browser_executor = BrowserExecutor(
                headless=self.config.get("headless", False),
                slow_mo=self.config.get("slow_mo", 100),
                metrics_tracker=self.metrics_tracker,
            )
            await self.browser_executor.setup()

        context = Context(page=self.browser_executor.page)

        # 3. 执行步骤
        all_success = True
        executed_steps: List[Dict[str, Any]] = []

        for i, step in enumerate(plan.steps):
            logger.info(f"Step {i + 1}/{len(plan.steps)}: {step.action} -> {step.target}")

            step_success = await self._execute_step(step, context)

            executed_steps.append({
                "action": step.action,
                "target": step.target,
                "selector": step.selector,
                "value": step.value,
                "timeout": step.timeout,
                "retry": step.retry,
                "success": step_success,
            })

            if step_success:
                self.metrics_tracker.record_step(0.0, True)
            else:
                all_success = False
                logger.error(f"Step {i + 1} failed: {step.target}")

                # 尝试重规划
                try:
                    replan = await self.task_analyzer.replan(
                        failed_step=step,
                        error=f"Step {step.action} on {step.target} failed",
                        context={"stage": stage, "executed_steps": executed_steps},
                    )
                    logger.info(f"Replan generated: {len(replan.steps)} recovery steps")

                    # 执行恢复步骤
                    for j, recovery_step in enumerate(replan.steps):
                        recovery_success = await self._execute_step(recovery_step, context)
                        if recovery_success:
                            self.metrics_tracker.record_step(0.0, True)
                        else:
                            logger.error(f"Recovery step {j + 1} also failed")
                            break
                except Exception as exc:
                    logger.error(f"Replanning failed: {exc}")
                break

        # 4. 记录操作手册（即使部分失败也记录，用于后续优化）
        if executed_steps:
            self.playbook_manager.record(
                task=task,
                stage=stage,
                steps=executed_steps,
                success=all_success,
                duration=self._get_elapsed(),
            )

        return all_success

    async def _execute_step(self, step: Step, context: Context) -> bool:
        """执行单个步骤，包含错误恢复逻辑。

        每次执行失败时，会：
        1. 检测错误类型。
        2. 尝试恢复策略。
        3. 恢复成功后重试步骤。
        4. 超过最大重试次数后放弃。

        Args:
            step: 操作步骤。
            context: 执行上下文。

        Returns:
            步骤是否成功执行。
        """
        max_retry = self.config.get("max_retry", 3)
        step_timeout = self.config.get("step_timeout", 15)

        for attempt in range(max_retry):
            step_start = time.perf_counter()
            try:
                result = await self.browser_executor.execute(step, context)
                elapsed = time.perf_counter() - step_start

                if result.success:
                    self.metrics_tracker.record_step(elapsed, True)
                    logger.debug(f"Step succeeded in {elapsed:.2f}s: {step.target}")
                    return True
                else:
                    raise RuntimeError(result.message)

            except Exception as exc:
                elapsed = time.perf_counter() - step_start
                self.metrics_tracker.record_step(elapsed, False)

                # 检测错误类型
                try:
                    page_state = await self.vision.detect_state(context.page)
                except Exception:
                    page_state = PageState.UNKNOWN

                error_info = self.error_detector.detect(exc, page_state)
                logger.warning(
                    f"Step failed (attempt {attempt + 1}/{max_retry}): "
                    f"{error_info.error_type.value} - {error_info.message[:100]}"
                )

                # 尝试恢复
                if attempt < max_retry - 1:
                    self.metrics_tracker.record_retry()
                    recovered = await self.recovery.recover(
                        error_info, self.browser_executor, context
                    )
                    if recovered:
                        logger.info(f"Recovery succeeded, retrying step")
                        continue
                    else:
                        logger.warning("Recovery failed")

        return False

    def get_metrics(self) -> Optional[Metrics]:
        """获取最近一次任务的指标。

        Returns:
            ``Metrics`` 实例，或 ``None``（尚未执行过任务）。
        """
        return self._last_metrics

    def get_playbook_stats(self) -> Dict[str, Any]:
        """获取操作手册统计。

        Returns:
            包含各阶段操作手册数量和总体成功率的字典。
        """
        stats = {
            "total_playbooks": 0,
            "by_stage": {},
            "overall_success_rate": 0.0,
        }

        for stage in ["zhihu", "wps", "wechat"]:
            pbs = self.playbook_manager.list_by_stage(stage)
            count = len(pbs)
            if count > 0:
                avg_rate = sum(pb.success_rate for pb in pbs) / count
                stats["by_stage"][stage] = {
                    "count": count,
                    "avg_success_rate": round(avg_rate, 4),
                }
                stats["total_playbooks"] += count

        if stats["total_playbooks"] > 0:
            total_rate = sum(
                s["avg_success_rate"] * s["count"]
                for s in stats["by_stage"].values()
            ) / stats["total_playbooks"]
            stats["overall_success_rate"] = round(total_rate, 4)

        return stats

    async def close(self) -> None:
        """关闭 Agent，释放所有资源。

        应在使用完毕后显式调用，或在异步上下文管理器中使用。
        """
        logger.info("Closing Agent...")
        if self.browser_executor:
            await self.browser_executor.teardown()
            self.browser_executor = None
        if self.desktop_executor:
            await self.desktop_executor.teardown()
            self.desktop_executor = None
        await self.llm.close()
        logger.info("Agent closed")

    async def __aenter__(self) -> "Agent":
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()

    def _get_elapsed(self) -> float:
        """获取当前任务已执行的时间（近似值）。

        Returns:
            已执行时间（秒）。
        """
        if self.metrics_tracker.current_metrics is not None:
            # 简单估计：用步骤耗时之和
            return sum(self.metrics_tracker.current_metrics.duration_per_step)
        return 0.0
