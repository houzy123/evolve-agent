"""异常处理器 (ExceptionHandler) — 异常时LLM分析+恢复

核心设计：
- 只在操作失败时触发（不是每步都调用）
- 截图 → LLM看画面理解 → 分析原因 → 决策恢复策略
- 恢复成功后更新Playbook（记录这次失败和恢复方法）
- 恢复失败时LLM重新规划

Usage::

    handler = ExceptionHandler(llm_client, executor, verifier)
    result = await handler.handle(
        step=failed_step,
        error="click timeout",
        playbook=current_playbook,
    )
    if result.recovered:
        print(f"恢复成功: {result.strategy}")
    else:
        print("恢复失败，需要人工介入")
"""

import asyncio
import base64
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.llm import LLMClient
from core.verifier import Verifier
from loguru import logger

# Agent集成（可选依赖）
try:
    from core.agents.agent_manager import AgentManager
    AGENT_AVAILABLE = True
except ImportError:
    AGENT_AVAILABLE = False


@dataclass
class RecoveryResult:
    """恢复结果"""
    recovered: bool              # 是否恢复成功
    strategy: str = ""           # 使用的恢复策略描述
    actions: List[Dict] = field(default_factory=list)  # 恢复操作序列
    llm_calls: int = 0           # 消耗的LLM调用次数
    tokens_consumed: int = 0     # 消耗的Token数
    duration: float = 0.0        # 恢复耗时
    screenshot_path: str = ""    # 分析时截图路径


@dataclass
class FailureRecord:
    """失败记录（用于Playbook进化）"""
    step_index: int
    step_action: str
    step_target: str
    error: str
    screenshot_path: str
    recovery_actions: List[Dict]
    recovered: bool
    timestamp: str = ""


class ExceptionHandler:
    """异常处理器 — 让Agent在失败时"思考"

    处理流程：
    1. 截图当前状态
    2. 传给LLM分析（截图+错误信息+历史操作）
    3. LLM决策恢复策略（关闭弹窗/重试/换选择器等）
    4. 执行恢复操作
    5. 验证恢复是否成功
    6. 记录到Playbook（用于未来进化）

    Args:
        llm_client: LLM客户端（DeepSeek/Kimi）
        executor: 执行器
        verifier: 验证器（用于恢复后验证）
        max_recovery_attempts: 最大恢复尝试次数
    """

    SYSTEM_PROMPT = """你是一个桌面操作异常恢复专家。你会收到：
1. 当前屏幕截图
2. 失败的操作步骤
3. 错误信息
4. 已经执行的操作历史

你的任务是分析失败原因并给出恢复策略。

恢复策略选项：
- "close_modal": 关闭弹窗/遮罩层 → 重试原操作
- "retry_with_wait": 等待几秒 → 重试原操作
- "alternative_selector": 使用替代选择器
- "scroll_and_retry": 滚动页面 → 重试
- "skip_and_continue": 跳过此步骤，继续下一步
- "full_replan": 重新规划剩余步骤

输出格式（严格JSON）：
{
    "analysis": "失败原因分析...",
    "strategy": "close_modal",
    "actions": [
        {"action": "click", "target": "关闭弹窗", "selector": "[class*='Modal-close']"},
        {"action": "wait", "target": "等待", "value": "2"}
    ],
    "confidence": 0.85
}"""

    def __init__(
        self,
        llm_client: LLMClient,
        executor: Any,
        verifier: Optional[Verifier] = None,
        max_recovery_attempts: int = 3,
        screenshot_dir: str = "./output/exception_screenshots",
        agent_manager=None,
    ):
        self.llm = llm_client
        self.executor = executor
        self.verifier = verifier
        self.agent_manager = agent_manager
        self.max_attempts = max_recovery_attempts
        self.screenshot_dir = Path(screenshot_dir)
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        self._failure_history: List[FailureRecord] = []
        self._llm_calls = 0
        self._tokens_consumed = 0

    async def handle(
        self,
        step: Dict[str, Any],
        error: str,
        playbook: Any = None,
        step_index: int = 0,
        action_history: Optional[List[Dict]] = None,
    ) -> RecoveryResult:
        """处理异常

        Args:
            step: 失败的步骤
            error: 错误信息
            playbook: 当前Playbook（用于更新）
            step_index: 步骤索引
            action_history: 已执行的操作历史

        Returns:
            RecoveryResult
        """
        start_time = time.time()
        self._llm_calls = 0
        self._tokens_consumed = 0

        print(f"\n  [!] 异常处理启动")
        print(f"      失败步骤: {step.get('action', 'unknown')} - {step.get('target', '')}")
        print(f"      错误: {error}")

        # 步骤1: 截图当前状态
        screenshot_path = await self._take_screenshot()
        print(f"      截图: {screenshot_path}")

        # 读取截图bytes供Agent使用
        screenshot_bytes = None
        try:
            with open(screenshot_path, "rb") as f:
                screenshot_bytes = f.read()
        except Exception:
            pass

        # 步骤2: 构建上下文
        context = self._build_context(step, error, action_history, step_index)

        # 步骤3: 先尝试Agent分析（如果有Agent）
        agent_result = None
        if self.agent_manager and self.agent_manager.is_available():
            print("      [*] 尝试Agent智能分析...")
            history = action_history or []
            agent_result = await self._analyze_with_agent(screenshot_bytes, error, history)
            if agent_result:
                print(f"      [+] Agent分析完成: {agent_result.get('cause', 'Unknown')}")

        # 步骤4: 尝试恢复（最多max_attempts次）
        for attempt in range(1, self.max_attempts + 1):
            print(f"\n      [*] 恢复尝试 {attempt}/{self.max_attempts}")

            # 调用LLM分析
            llm_result = await self._call_llm(context, screenshot_path, attempt)
            self._llm_calls += 1

            if not llm_result:
                print(f"      [-] LLM分析失败")
                continue

            strategy = llm_result.get("strategy", "")
            actions = llm_result.get("actions", [])
            analysis = llm_result.get("analysis", "")

            # 合并Agent和LLM的分析结果（优先Agent的具体动作建议）
            if agent_result and agent_result.get("recovery_actions"):
                actions = agent_result["recovery_actions"]
                strategy = agent_result.get("strategy", strategy)
                analysis = f"[Agent+LLM] {agent_result.get('cause', '')}; {analysis}"

            print(f"      [分析] {analysis}")
            print(f"      [策略] {strategy}")

            # 执行恢复操作
            recovery_success = await self._execute_recovery_actions(actions)

            if recovery_success:
                # 验证恢复结果
                if self.verifier:
                    verify_result = await self._verify_recovery(step)
                    if verify_result.success:
                        print(f"      [+] 恢复成功！")

                        # 记录到Playbook
                        if playbook:
                            await self._update_playbook(
                                playbook, step_index, step, error, actions, True
                            )

                        duration = time.time() - start_time
                        return RecoveryResult(
                            recovered=True,
                            strategy=strategy,
                            actions=actions,
                            llm_calls=self._llm_calls,
                            tokens_consumed=self._tokens_consumed,
                            duration=duration,
                            screenshot_path=screenshot_path,
                        )
                    else:
                        print(f"      [!] 恢复操作执行了，但验证未通过")
                else:
                    # 无验证器，假设成功
                    print(f"      [+] 恢复操作执行成功")
                    duration = time.time() - start_time
                    return RecoveryResult(
                        recovered=True,
                        strategy=strategy,
                        actions=actions,
                        llm_calls=self._llm_calls,
                        tokens_consumed=self._tokens_consumed,
                        duration=duration,
                        screenshot_path=screenshot_path,
                    )
            else:
                print(f"      [-] 恢复操作失败")
                # 更新上下文，让LLM知道上次恢复失败了
                context["previous_attempts"].append({
                    "attempt": attempt,
                    "strategy": strategy,
                    "result": "failed",
                })

        # 所有恢复尝试都失败
        print(f"\n      [-] 恢复失败，已尝试{self.max_attempts}次")

        # 仍然记录到Playbook（标记为未恢复）
        if playbook:
            await self._update_playbook(
                playbook, step_index, step, error, [], False
            )

        duration = time.time() - start_time
        return RecoveryResult(
            recovered=False,
            strategy="all_failed",
            actions=[],
            llm_calls=self._llm_calls,
            tokens_consumed=self._tokens_consumed,
            duration=duration,
            screenshot_path=screenshot_path,
        )

    async def _analyze_with_agent(self, screenshot: bytes, error_info: str, history: list) -> Optional[Dict]:
        """使用Agent分析错误

        Args:
            screenshot: 错误时的截图
            error_info: 错误信息
            history: 操作历史

        Returns:
            Agent分析结果，或None如果Agent不可用
        """
        if not self.agent_manager or not self.agent_manager.is_available():
            return None

        try:
            result = await self.agent_manager.analyze_error(screenshot, error_info, history)
            if result.get("status") in ["ok", "success"]:
                return result
        except Exception as e:
            print(f"  [Agent分析] 失败: {e}")

        return None

    async def _call_llm(
        self,
        context: Dict,
        screenshot_path: str,
        attempt: int,
    ) -> Optional[Dict]:
        """调用LLM分析异常并决策恢复策略"""
        try:
            # 读取截图
            with open(screenshot_path, "rb") as f:
                image_base64 = base64.b64encode(f.read()).decode("utf-8")

            # 构建prompt
            history_text = ""
            if context.get("action_history"):
                history_text = "\n已执行的操作:\n"
                for h in context["action_history"][-5:]:
                    status = "✓" if h.get("success") else "✗"
                    history_text += f"  {status} {h['action']}: {h['target']}\n"

            previous_attempts_text = ""
            if context.get("previous_attempts"):
                previous_attempts_text = "\n已尝试的恢复（都失败了）:\n"
                for pa in context["previous_attempts"]:
                    previous_attempts_text += f"  - {pa['strategy']}\n"

            prompt_text = f"""操作失败，请分析原因并给出恢复策略。

失败步骤:
- 动作: {context['step_action']}
- 目标: {context['step_target']}
- 选择器: {context['step_selector']}
- 错误: {context['error']}
{history_text}
{previous_attempts_text}

当前是第{attempt}次恢复尝试。"""

            # 调用LLM（带图片）
            messages = [
                {"role": "system", "content": self.SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt_text},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{image_base64}"},
                        },
                    ],
                },
            ]

            response = await self.llm.chat(messages, temperature=0.3)
            content = response.content if hasattr(response, "content") else str(response)

            # 记录Token消耗
            if hasattr(response, "usage"):
                self._tokens_consumed += response.usage.get("prompt_tokens", 0)
                self._tokens_consumed += response.usage.get("completion_tokens", 0)

            # 解析JSON
            return self._parse_json(content)

        except Exception as e:
            logger.error(f"LLM调用失败: {e}")
            return None

    async def _execute_recovery_actions(self, actions: List[Dict]) -> bool:
        """执行恢复操作序列"""
        if not actions:
            return False

        from core.executor import Context as ExecContext
        from core.task_analyzer import Step

        for i, action in enumerate(actions):
            print(f"        [{i+1}/{len(actions)}] {action.get('action', 'unknown')}: {action.get('target', '')}")

            step = Step(
                action=action.get("action", "wait"),
                target=action.get("target", "recovery"),
                selector=action.get("selector", ""),
                value=action.get("value", ""),
                timeout=action.get("timeout", 5),
            )

            try:
                result = await self.executor.execute(step, ExecContext())
                if not result.success:
                    print(f"        [-] 恢复操作失败: {result.message}")
                    return False
                await asyncio.sleep(0.5)
            except Exception as e:
                print(f"        [-] 恢复操作异常: {e}")
                return False

        return True

    async def _verify_recovery(self, original_step: Dict) -> Any:
        """验证恢复是否成功（重试原操作）"""
        if not self.verifier:
            return type('Result', (), {'success': True})()

        # 根据原操作类型选择验证方式
        action = original_step.get("action", "")

        if action == "navigate":
            # 验证URL
            expected_url = original_step.get("selector", "")
            return await self.verifier.verify(
                self.verifier.verify_type.URL_CONTAINS,
                expected=expected_url,
            )
        elif action in ("click", "input"):
            # 验证目标元素存在
            selector = original_step.get("selector", "")
            return await self.verifier.verify(
                self.verifier.verify_type.ELEMENT_EXISTS,
                expected=selector,
                selector=selector,
            )
        else:
            return type('Result', (), {'success': True})()

    async def _update_playbook(
        self,
        playbook: Any,
        step_index: int,
        step: Dict,
        error: str,
        recovery_actions: List[Dict],
        recovered: bool,
    ):
        """更新Playbook，记录失败和恢复方法"""
        try:
            # 记录失败历史
            record = FailureRecord(
                step_index=step_index,
                step_action=step.get("action", ""),
                step_target=step.get("target", ""),
                error=error,
                screenshot_path="",
                recovery_actions=recovery_actions,
                recovered=recovered,
            )
            self._failure_history.append(record)

            # 如果恢复成功，将恢复策略添加到Playbook对应步骤
            if recovered and recovery_actions:
                if step_index < len(playbook.steps):
                    step_dict = playbook.steps[step_index]
                    if "checkpoint" not in step_dict:
                        step_dict["checkpoint"] = {}
                    if "recovery" not in step_dict["checkpoint"]:
                        step_dict["checkpoint"]["recovery"] = {
                            "condition": error,
                            "actions": recovery_actions,
                            "source": "llm_exception_handler",
                        }
                        print(f"      [+] 已更新Playbook步骤{step_index}的恢复策略")

            # 更新成功率
            playbook.execution_count += 1
            if recovered:
                # 成功恢复不算完全失败
                pass
            else:
                # 更新失败统计
                pass

        except Exception as e:
            logger.warning(f"更新Playbook失败: {e}")

    def _build_context(
        self,
        step: Dict,
        error: str,
        action_history: Optional[List[Dict]],
        step_index: int,
    ) -> Dict:
        """构建LLM分析上下文"""
        return {
            "step_action": step.get("action", "unknown"),
            "step_target": step.get("target", ""),
            "step_selector": step.get("selector", ""),
            "step_value": step.get("value", ""),
            "error": error,
            "step_index": step_index,
            "action_history": action_history or [],
            "previous_attempts": [],
        }

    async def _take_screenshot(self) -> str:
        """截图"""
        timestamp = int(time.time())
        path = str(self.screenshot_dir / f"exception_{timestamp}.png")

        if hasattr(self.executor, "page"):
            await self.executor.page.screenshot(path=path)
        else:
            import pyautogui
            pyautogui.screenshot(path)

        return path

    def _parse_json(self, content: str) -> Optional[Dict]:
        """解析LLM返回的JSON"""
        content = content.strip()

        # 去掉markdown代码块
        if content.startswith("```json"):
            content = content[7:]
        if content.startswith("```"):
            content = content[3:]
        if content.endswith("```"):
            content = content[:-3]
        content = content.strip()

        try:
            return json.loads(content)
        except json.JSONDecodeError:
            # 尝试提取JSON
            try:
                start = content.find("{")
                end = content.rfind("}") + 1
                if start >= 0 and end > start:
                    return json.loads(content[start:end])
            except Exception:
                pass
            logger.warning(f"JSON解析失败: {content[:200]}")
            return None

    @property
    def stats(self) -> Dict[str, Any]:
        """统计信息"""
        recovered_count = sum(1 for f in self._failure_history if f.recovered)
        return {
            "total_failures": len(self._failure_history),
            "recovered": recovered_count,
            "failed": len(self._failure_history) - recovered_count,
            "recovery_rate": recovered_count / len(self._failure_history) if self._failure_history else 0,
            "llm_calls": self._llm_calls,
            "tokens_consumed": self._tokens_consumed,
        }
