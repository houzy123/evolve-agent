"""视觉驱动 AI Agent (VLM Agent)

真正的 AI Agent 架构：看屏幕 → 理解 → 决策 → 执行 → 验证 → 循环

不再是预定义步骤，而是让 LLM 自己看截图决定下一步操作。

Usage::

    agent = VLMAgent(llm_client)
    await agent.run("在知乎写一篇文章关于AI发展，配图发布")
"""

import asyncio
import base64
import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.executor import BrowserExecutor, DesktopExecutor, ExecutionResult
from core.llm import LLMClient
from core.metrics import MetricsTracker


@dataclass
class AgentAction:
    """LLM 决策的下一步动作"""
    action: str           # click / input / hotkey / scroll / wait / screenshot / done
    target: str           # 目标描述（自然语言）
    selector: str = ""    # CSS选择器 或 坐标 或 快捷键
    value: str = ""       # 输入值
    reason: str = ""      # LLM 的决策理由


@dataclass
class AgentObservation:
    """Agent 对当前环境的观察"""
    screenshot_path: str
    page_url: str = ""
    page_title: str = ""
    previous_action_result: str = ""


class VLMAgent:
    """视觉驱动 AI Agent

    核心循环（ReAct 模式）：

    1. **观察 (Observe)**：截图当前屏幕
    2. **思考 (Think)**：将截图传给 LLM，让它理解当前状态
    3. **行动 (Act)**：LLM 返回下一步操作，Agent 执行
    4. **验证 (Verify)**：执行后截图验证，看操作是否成功
    5. **循环 (Loop)**：重复直到任务完成

    这样 Agent 可以：
    - 自己找到按钮在哪里（不用人告诉坐标）
    - 遇到弹窗自己处理
    - 操作失败自己重试不同策略
    - 适应不同页面布局
    """

    SYSTEM_PROMPT = """你是一个 AI 桌面操控 Agent。你会收到当前屏幕的截图，需要根据任务目标决定下一步操作。

可用操作：
- click: 点击元素（需要提供 selector，如 CSS 选择器或坐标）
- input: 输入文本（selector + value）
- hotkey: 快捷键（如 ctrl+v, return 等）
- scroll: 滚动页面
- wait: 等待几秒
- screenshot: 截图（用于验证）
- done: 任务完成

决策规则：
1. 先看截图理解当前页面状态
2. 根据任务目标决定下一步最合理的操作
3. 如果上一步失败了，换个策略重试
4. 遇到弹窗/遮挡，先关闭再操作
5. 不确定时，先截图观察

输出格式（严格 JSON）：
{
    "action": "click",
    "target": "发布按钮",
    "selector": "button:has-text('发布')",
    "value": "",
    "reason": "我看到页面右上角有发布按钮，需要点击它来发布文章"
}
"""

    def __init__(
        self,
        llm_client: LLMClient,
        executor,
        metrics_tracker: Optional[MetricsTracker] = None,
        max_steps: int = 50,
    ):
        self.llm = llm_client
        self.executor = executor
        self.metrics = metrics_tracker
        self.max_steps = max_steps
        self.step_count = 0
        self.action_history: List[Dict] = []

    async def run(self, task: str) -> bool:
        """执行任务的主循环

        Args:
            task: 自然语言描述的任务目标

        Returns:
            任务是否成功完成
        """
        print(f"\n{'='*60}")
        print(f"  VLM Agent 启动")
        print(f"  任务: {task}")
        print(f"{'='*60}\n")

        if self.metrics:
            self.metrics.start_task(task, "vlm_agent")

        # 初始截图
        obs = await self._observe("任务开始")

        for step in range(self.max_steps):
            self.step_count = step + 1
            print(f"\n--- Step {self.step_count}/{self.max_steps} ---")

            # 1. Think: 让 LLM 看截图并决策
            action = await self._think(task, obs)
            print(f"  [思考] {action.reason}")
            print(f"  [决策] {action.action}: {action.target}")

            # 如果是 done，任务完成
            if action.action == "done":
                print(f"\n  [✓] 任务完成！")
                if self.metrics:
                    self.metrics.finish_task(success=True)
                return True

            # 2. Act: 执行操作
            result = await self._act(action)
            status = "✓" if result.success else "✗"
            print(f"  [{status}] {result.message}")

            # 记录历史
            self.action_history.append({
                "step": self.step_count,
                "action": action.action,
                "target": action.target,
                "reason": action.reason,
                "success": result.success,
            })

            # 3. Observe: 执行后截图
            obs = await self._observe(f"After {action.action} on {action.target}")

            # 小延迟让人能看清
            await asyncio.sleep(1)

        print(f"\n  [!] 达到最大步数限制 ({self.max_steps})，任务未完成")
        if self.metrics:
            self.metrics.finish_task(success=False)
        return False

    async def _observe(self, context: str) -> AgentObservation:
        """观察当前环境：截图

        Args:
            context: 观察上下文说明

        Returns:
            AgentObservation 对象
        """
        # 截图保存
        screenshot_path = f"./output/screenshots/step_{self.step_count:03d}.png"

        if isinstance(self.executor, BrowserExecutor):
            await self.executor.page.screenshot(path=screenshot_path)
            url = self.executor.page.url
            title = await self.executor.page.title()
        else:
            # DesktopExecutor 截图
            import pyautogui
            pyautogui.screenshot(screenshot_path)
            url = "desktop"
            title = "desktop"

        return AgentObservation(
            screenshot_path=screenshot_path,
            page_url=url,
            page_title=title,
        )

    async def _think(self, task: str, obs: AgentObservation) -> AgentAction:
        """思考：将截图传给 LLM，让它决定下一步

        Args:
            task: 任务目标
            obs: 当前环境观察

        Returns:
            LLM 决策的下一步动作
        """
        # 将截图转为 base64
        with open(obs.screenshot_path, "rb") as f:
            image_base64 = base64.b64encode(f.read()).decode("utf-8")

        # 构建 prompt
        history_text = ""
        if self.action_history:
            history_text = "\n已执行的操作历史：\n"
            for h in self.action_history[-5:]:  # 最近5步
                history_text += f"  Step {h['step']}: {h['action']} '{h['target']}' -> {'成功' if h['success'] else '失败'}\n"

        prompt = f"""任务目标: {task}

当前页面: {obs.page_title} ({obs.page_url})
{history_text}

请查看截图，决定下一步操作。输出严格 JSON 格式。
"""

        # 调用 LLM（带图片）
        try:
            messages = [
                {"role": "system", "content": self.SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/png;base64,{image_base64}"
                            },
                        },
                    ],
                },
            ]

            response = await self.llm.chat(messages, temperature=0.3)
            content = response.content if hasattr(response, "content") else str(response)

            # 解析 JSON
            action = self._parse_action(content)
            return action

        except Exception as e:
            print(f"  [!] LLM 决策失败: {e}")
            # 降级：截图观察
            return AgentAction(
                action="screenshot",
                target="重新观察",
                reason=f"LLM 调用失败，先截图观察: {e}",
            )

    async def _act(self, action: AgentAction) -> ExecutionResult:
        """执行 LLM 决策的操作

        Args:
            action: 要执行的动作

        Returns:
            执行结果
        """
        from core.task_analyzer import Step

        step = Step(
            action=action.action,
            target=action.target,
            selector=action.selector,
            value=action.value,
            timeout=10,
        )

        from core.executor import Context
        return await self.executor.execute(step, Context())

    def _parse_action(self, content: str) -> AgentAction:
        """解析 LLM 返回的 JSON 动作

        Args:
            content: LLM 返回的文本内容

        Returns:
            解析后的 AgentAction
        """
        # 尝试提取 JSON
        content = content.strip()

        # 去掉可能的 markdown 代码块
        if content.startswith("```json"):
            content = content[7:]
        if content.startswith("```"):
            content = content[3:]
        if content.endswith("```"):
            content = content[:-3]
        content = content.strip()

        try:
            data = json.loads(content)
            return AgentAction(
                action=data.get("action", "wait"),
                target=data.get("target", ""),
                selector=data.get("selector", ""),
                value=data.get("value", ""),
                reason=data.get("reason", ""),
            )
        except json.JSONDecodeError:
            # 如果解析失败，返回 wait
            print(f"  [!] JSON 解析失败，返回 wait。原始内容: {content[:200]}")
            return AgentAction(
                action="wait",
                target="解析失败",
                reason="LLM 返回格式不正确，等待后重试",
            )
