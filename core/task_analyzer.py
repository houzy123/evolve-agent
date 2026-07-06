"""任务分析器：将自然语言指令分解为结构化执行步骤。

``TaskAnalyzer`` 封装了任务理解、执行计划生成和失败重规划三个核心能力。
它依赖 ``LLMClient`` 与语言模型交互，并统一将模型输出转换为类型安全的
``ExecutionPlan`` 和 ``Step`` 数据对象。

Usage:
    analyzer = TaskAnalyzer(llm_client)
    plan = await analyzer.analyze("在知乎搜索'Python'并点赞第一个回答")
    for step in plan.steps:
        print(step.action, step.target)
"""

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from loguru import logger

from core.llm import LLMClient


@dataclass
class Step:
    """单个操作步骤。

    Attributes:
        action: 操作类型，可选值为
            ``click`` | ``input`` | ``scroll`` | ``wait`` |
            ``hotkey`` | ``screenshot`` | ``navigate`` | ``upload``。
        target: 目标元素的自然语言描述，例如 "写文章按钮"。
        selector: 目标元素的 CSS 选择器、accessibility id 或坐标，
            例如 ``button[class*='WriteArticle']``。
        value: 输入值，仅当 action 为 ``input`` 或 ``upload`` 时有效。
        timeout: 步骤超时时间（秒），默认 10。
        retry: 失败重试次数，默认 3。
    """

    action: str
    target: str
    selector: str = ""
    value: str = ""
    timeout: int = 10
    retry: int = 3


@dataclass
class ExecutionPlan:
    """任务执行计划。

    Attributes:
        task_summary: 任务摘要，由 LLM 生成的一句话描述。
        steps: 有序的操作步骤列表。
        expected_duration: 预计总耗时（秒）。
        risk_points: 潜在风险点列表。
    """

    task_summary: str = ""
    steps: List[Step] = field(default_factory=list)
    expected_duration: float = 0.0
    risk_points: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """将执行计划序列化为字典。

        Returns:
            可直接 JSON 序列化的字典。
        """
        return {
            "task_summary": self.task_summary,
            "steps": [
                {
                    "action": s.action,
                    "target": s.target,
                    "selector": s.selector,
                    "value": s.value,
                    "timeout": s.timeout,
                    "retry": s.retry,
                }
                for s in self.steps
            ],
            "expected_duration": self.expected_duration,
            "risk_points": self.risk_points,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ExecutionPlan":
        """从字典反序列化执行计划。

        Args:
            data: 包含 ``task_summary``、``steps`` 等字段的字典。

        Returns:
            重建后的 ``ExecutionPlan`` 实例。
        """
        steps = [Step(**s) for s in data.get("steps", [])]
        return cls(
            task_summary=data.get("task_summary", ""),
            steps=steps,
            expected_duration=data.get("expected_duration", 0.0),
            risk_points=data.get("risk_points", []),
        )


class TaskAnalyzer:
    """任务分析器，负责将自然语言指令转化为机器可执行的结构化计划。

    Args:
        llm_client: 已初始化的 ``LLMClient`` 实例。

    Attributes:
        llm: 内部持有的 LLM 客户端引用。
        system_prompt: 用于任务分析的默认 system prompt。
    """

    def __init__(self, llm_client: LLMClient) -> None:
        self.llm = llm_client
        self.system_prompt = (
            "你是一个专业的任务分析器，负责将用户的自然语言指令分解为可执行的操作步骤。\n"
            "你需要以JSON格式返回执行计划，只返回JSON，不要有任何其他文字。\n"
            "JSON格式包含以下字段：\n"
            '- task_summary: 任务摘要（一句话描述）\n'
            '- steps: 步骤列表，每个步骤包含 action, target, selector, value, timeout, retry\n'
            '- expected_duration: 预计耗时（秒）\n'
            '- risk_points: 风险点列表\n\n'
            "action类型说明：\n"
            "- navigate: 导航到某个URL\n"
            "- click: 点击某个元素\n"
            "- input: 在输入框中输入内容\n"
            "- scroll: 滚动页面（direction用target描述，如'向下滚动500px'）\n"
            "- wait: 等待某个条件\n"
            "- hotkey: 按下快捷键（keys用target描述，如'ctrl+a'）\n"
            "- screenshot: 截图用于视觉分析\n"
            "- upload: 上传文件\n\n"
            "selector字段的填写规范：\n"
            "- 优先使用CSS选择器: #id, .class, tag[attr='value']\n"
            "- 次优使用ARIA: [role='button'][name='提交']\n"
            "- 再次使用文本匹配: text='提交', xpath=//button[contains(text(),'提交')]\n"
            "- 如果无法确定，留空字符串，让视觉感知模块辅助定位\n\n"
            "value字段只在 action=input 或 action=upload 时填写。"

            # 关键：知乎网站的具体选择器参考（必须填在selector字段！）
            "知乎网站常用选择器（直接复制使用）：\n"
            "- 写文章按钮: a[href*='zhuanlan.zhihu.com/write']\n"
            "- 标题输入框: textarea[placeholder*='标题']\n"
            "- 正文编辑器: [contenteditable='true']\n"
            "- 发布按钮: button:has-text('发布')\n"
            "- 确认按钮: button:has-text('确定')\n"
            "- 用户头像: .AppHeader-profileAvatar\n"
            "规则：selector字段必须填有效的CSS选择器，不能用描述文字。target字段可以填描述。\n"
        )
        logger.info("TaskAnalyzer initialized")

    async def analyze(
        self, task: str, stage_info: Optional[Dict[str, Any]] = None
    ) -> ExecutionPlan:
        """分析任务并返回执行计划。

        该方法会将用户任务描述发送给 LLM，获取 JSON 格式的执行计划，
        并将其解析为 ``ExecutionPlan`` 对象。

        Args:
            task: 用户的自然语言任务描述。
            stage_info: 阶段上下文信息，如 ``{"stage": "zhihu"}``，
                用于辅助 LLM 生成更精确的计划。

        Returns:
            解析后的 ``ExecutionPlan`` 实例。

        Raises:
            ValueError: 当 LLM 返回无法解析的内容时抛出。
            RuntimeError: 当 LLM 调用失败时抛出。
        """
        logger.info(f"Analyzing task: {task[:100]}...")

        try:
            plan_dict = await self.llm.analyze_task(task, stage_info or {})
        except Exception as exc:
            logger.error(f"LLM analyze_task failed: {exc}")
            raise RuntimeError(f"Task analysis failed: {exc}") from exc

        return self._parse_plan(plan_dict)

    async def replan(
        self,
        failed_step: Step,
        error: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> ExecutionPlan:
        """当步骤失败时，基于失败上下文重新规划。

        Args:
            failed_step: 失败的操作步骤。
            error: 错误信息描述。
            context: 额外上下文，如当前页面 URL、已执行步骤等。

        Returns:
            新的 ``ExecutionPlan``，通常包含从失败点开始修复的步骤。
        """
        logger.info(f"Replanning after failure: {error[:100]}...")

        context = context or {}
        replan_prompt = (
            "之前的任务执行在某个步骤失败了，请重新规划修复方案。\n"
            "只返回JSON格式的执行计划，不要有任何其他文字。\n\n"
            f"失败的步骤: {json.dumps(failed_step.__dict__, ensure_ascii=False)}\n"
            f"错误信息: {error}\n"
        )
        if context:
            replan_prompt += f"上下文信息: {json.dumps(context, ensure_ascii=False)}\n"

        replan_prompt += (
            "\n请返回一个JSON对象，格式与之前相同，包含 task_summary, steps, "
            "expected_duration, risk_points。steps 应该是从失败点开始修复所需的步骤。"
        )

        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": replan_prompt},
        ]

        try:
            response = await self.llm.chat(messages, temperature=0.3, timeout=90)
            plan_dict = json.loads(response.content)
        except Exception as exc:
            logger.error(f"Replanning failed: {exc}")
            # 回退：生成一个简单的重试计划
            plan_dict = self._fallback_replan(failed_step, error)

        return self._parse_plan(plan_dict)

    def _parse_plan(self, plan_dict: Dict[str, Any]) -> ExecutionPlan:
        """将 LLM 返回的字典解析为 ``ExecutionPlan``。

        Args:
            plan_dict: LLM 返回的原始字典。

        Returns:
            解析后的 ``ExecutionPlan``。

        Raises:
            ValueError: 当必要字段缺失时抛出。
        """
        if not isinstance(plan_dict, dict):
            raise ValueError(f"Expected dict, got {type(plan_dict).__name__}")

        steps_raw = plan_dict.get("steps", [])
        if not isinstance(steps_raw, list):
            raise ValueError(f"Expected 'steps' to be a list, got {type(steps_raw).__name__}")

        steps: List[Step] = []
        for i, s in enumerate(steps_raw):
            if not isinstance(s, dict):
                logger.warning(f"Skipping non-dict step at index {i}: {s}")
                continue
            try:
                step = Step(
                    action=s.get("action", "wait"),
                    target=s.get("target", ""),
                    selector=s.get("selector", ""),
                    value=s.get("value", ""),
                    timeout=int(s.get("timeout", 10)),
                    retry=int(s.get("retry", 3)),
                )
                steps.append(step)
            except Exception as exc:
                logger.warning(f"Failed to parse step {i}: {exc}")

        plan = ExecutionPlan(
            task_summary=plan_dict.get("task_summary", ""),
            steps=steps,
            expected_duration=float(plan_dict.get("expected_duration", 0)),
            risk_points=plan_dict.get("risk_points", []) or [],
        )

        logger.info(
            f"Execution plan parsed: {plan.task_summary}, "
            f"steps={len(plan.steps)}, duration={plan.expected_duration:.1f}s"
        )
        return plan

    @staticmethod
    def _fallback_replan(failed_step: Step, error: str) -> Dict[str, Any]:
        """生成一个极简的回退重试计划。

        当 LLM 重规划失败时，生成仅包含等待+重试步骤的计划，
        避免整个任务完全崩溃。
        """
        logger.warning("Using fallback replan: wait + retry original step")
        return {
            "task_summary": f"重试失败的步骤: {failed_step.target}",
            "steps": [
                {
                    "action": "wait",
                    "target": "等待页面稳定",
                    "selector": "",
                    "value": "",
                    "timeout": 5,
                    "retry": 1,
                },
                {
                    "action": failed_step.action,
                    "target": failed_step.target,
                    "selector": failed_step.selector,
                    "value": failed_step.value,
                    "timeout": failed_step.timeout,
                    "retry": max(failed_step.retry - 1, 1),
                },
            ],
            "expected_duration": 15.0,
            "risk_points": [f"原步骤失败原因: {error[:100]}", "使用回退重试策略"],
        }
