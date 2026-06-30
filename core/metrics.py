"""性能指标追踪器，自动记录每个任务的耗时、Token、成功率等。

该模块提供了 Metrics 数据类和 MetricsTracker 追踪器，用于收集和持久化
AI Desktop Agent 执行过程中的各项性能指标，包括时间、Token 消耗、
重试次数、成功率等。

Usage:
    tracker = MetricsTracker()
    tracker.start_task("知乎写文章", "zhihu", playbook_hit=True)
    # ... 执行步骤 ...
    tracker.record_step(duration=2.5, success=True)
    tracker.record_llm_usage(512, 256, 0.008)
    metrics = tracker.finish_task(success=True)
    print(metrics.to_dict())
"""

import json
import time
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional

from loguru import logger


@dataclass
class Metrics:
    """单次任务执行的完整性能指标。

    Attributes:
        task: 任务描述。
        stage: 所属阶段，如 "zhihu"、"wps"、"wechat"。
        duration_total: 任务总耗时（秒）。
        duration_per_step: 每一步的耗时列表（秒）。
        llm_tokens_input: LLM 输入 Token 数量。
        llm_tokens_output: LLM 输出 Token 数量。
        llm_cost_cny: LLM 调用估算费用（人民币元）。
        steps_total: 总执行步数。
        steps_success: 成功步数。
        retries: 重试次数。
        playbook_hit: 是否命中操作手册（Playbook）。
        success: 任务整体是否成功。
    """

    task: str = ""
    stage: str = ""
    duration_total: float = 0.0
    duration_per_step: List[float] = field(default_factory=list)
    llm_tokens_input: int = 0
    llm_tokens_output: int = 0
    llm_cost_cny: float = 0.0
    steps_total: int = 0
    steps_success: int = 0
    retries: int = 0
    playbook_hit: bool = False
    success: bool = False

    def to_dict(self) -> Dict[str, object]:
        """将指标对象序列化为字典。

        Returns:
            包含所有指标字段的字典，duration_per_step 被保留为列表。
        """
        return asdict(self)

    def save(self, path: str) -> None:
        """将指标持久化为 JSON 文件。

        Args:
            path: 目标 JSON 文件路径，如 "./metrics/zhihu_write_20250630.json"。

        Raises:
            OSError: 当文件写入失败时抛出。
        """
        data = self.to_dict()
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        logger.info(f"Metrics saved to {path}")


class MetricsTracker:
    """装饰器风格的性能指标追踪器。

    每个 ``MetricsTracker`` 实例在同一时间只追踪一个任务。调用方通过
    ``start_task`` / ``finish_task`` 划定任务边界，中间穿插
    ``record_step``、``record_llm_usage``、``record_retry`` 来补充细节。

    Example:
        >>> tracker = MetricsTracker()
        >>> tracker.start_task("知乎写文章", "zhihu")
        >>> tracker.record_step(1.2, True)
        >>> tracker.record_llm_usage(100, 50, 0.002)
        >>> metrics = tracker.finish_task(True)
    """

    def __init__(self) -> None:
        self.current_metrics: Optional[Metrics] = None
        self._task_start_time: float = 0.0
        self._step_start_time: float = 0.0

    def start_task(self, task: str, stage: str, playbook_hit: bool = False) -> None:
        """开始追踪一个新任务。

        会重置内部计时器并创建新的 ``Metrics`` 实例。如果之前有未结束的任务，
        会发出警告并丢弃。

        Args:
            task: 任务描述，例如 "在知乎写文章并发布"。
            stage: 阶段标识，如 "zhihu"、"wps"、"wechat"。
            playbook_hit: 是否命中已有操作手册。
        """
        if self.current_metrics is not None:
            logger.warning(
                f"Previous task '{self.current_metrics.task}' was not finished. "
                "Starting a new task will discard the old one."
            )
        self.current_metrics = Metrics(
            task=task,
            stage=stage,
            playbook_hit=playbook_hit,
        )
        self._task_start_time = time.perf_counter()
        self._step_start_time = self._task_start_time
        logger.info(f"Metrics tracking started: task='{task}' stage='{stage}'")

    def record_step(self, duration: float, success: bool) -> None:
        """记录单步执行结果。

        Args:
            duration: 该步骤耗时（秒）。
            success: 该步骤是否成功。

        Raises:
            RuntimeError: 当没有活动任务时调用。
        """
        if self.current_metrics is None:
            raise RuntimeError("No active task. Call start_task() first.")
        self.current_metrics.duration_per_step.append(duration)
        self.current_metrics.steps_total += 1
        if success:
            self.current_metrics.steps_success += 1
        logger.debug(
            f"Step recorded: duration={duration:.2f}s, success={success}"
        )

    def record_llm_usage(self, input_tokens: int, output_tokens: int, cost: float) -> None:
        """记录 LLM 调用消耗。

        Args:
            input_tokens: LLM 输入 Token 数量。
            output_tokens: LLM 输出 Token 数量。
            cost: 估算费用（人民币元）。

        Raises:
            RuntimeError: 当没有活动任务时调用。
        """
        if self.current_metrics is None:
            raise RuntimeError("No active task. Call start_task() first.")
        self.current_metrics.llm_tokens_input += input_tokens
        self.current_metrics.llm_tokens_output += output_tokens
        self.current_metrics.llm_cost_cny += cost
        logger.debug(
            f"LLM usage recorded: input={input_tokens}, output={output_tokens}, "
            f"cost={cost:.4f} CNY"
        )

    def record_retry(self) -> None:
        """记录一次重试。

        Raises:
            RuntimeError: 当没有活动任务时调用。
        """
        if self.current_metrics is None:
            raise RuntimeError("No active task. Call start_task() first.")
        self.current_metrics.retries += 1
        logger.debug("Retry recorded")

    def finish_task(self, success: bool) -> Metrics:
        """结束当前任务追踪并返回完整的指标对象。

        Args:
            success: 任务整体是否成功。

        Returns:
            收集完毕的 ``Metrics`` 实例。

        Raises:
            RuntimeError: 当没有活动任务时调用。
        """
        if self.current_metrics is None:
            raise RuntimeError("No active task. Call start_task() first.")
        elapsed = time.perf_counter() - self._task_start_time
        self.current_metrics.duration_total = elapsed
        self.current_metrics.success = success
        metrics = self.current_metrics
        self.current_metrics = None
        logger.info(
            f"Task finished: success={success}, total_duration={elapsed:.2f}s, "
            f"steps={metrics.steps_total}, retries={metrics.retries}"
        )
        return metrics
