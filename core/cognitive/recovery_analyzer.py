"""Agent驱动的恢复分析器 (Cognitive Recovery Analyzer)

职责：当Playbook执行失败时，调用Agent看错误截图，分析原因并生成恢复策略。

工作流程：
1. Playbook某步骤执行失败
2. 捕获当前屏幕截图
3. Agent分析截图，判断失败原因（弹窗遮挡？元素未找到？页面跳转？）
4. Agent输出恢复策略（关闭弹窗？等待重试？替代选择器？）
5. 将恢复策略写入Playbook，下次遇到同样问题自动处理

与之前LLM异常处理的区别：
- LLM分析：纯文本+截图给LLM，LLM用语言描述恢复策略
- Agent分析：视觉+推理，Agent直接输出结构化恢复动作

使用示例：
    analyzer = RecoveryAnalyzer(agent_manager)
    recovery = await analyzer.analyze(
        error_info="元素未找到: button:has-text('发布')",
        screenshot=screenshot_bytes,
        failed_step=step,
        history=history
    )
    # recovery = {"cause": "弹窗遮挡", "actions": [{"action": "click", "target": "关闭弹窗"}]}
"""

import json
from typing import Dict, Any, List, Optional
from core.agents.agent_manager import AgentManager


class RecoveryAnalyzer:
    """认知恢复分析器

    当Memory层（Playbook）执行失败时，调用Cognitive层分析错误。
    Agent看错误截图，输出结构化的恢复策略。
    """

    def __init__(self, agent_manager: AgentManager):
        self.agent_manager = agent_manager

    async def analyze(self, error_info: str, screenshot: bytes,
                      failed_step: Dict = None, history: List[Dict] = None) -> Dict[str, Any]:
        """Agent分析错误原因并输出恢复策略

        Args:
            error_info: 错误信息（如"元素未找到"）
            screenshot: 错误时的屏幕截图
            failed_step: 失败的步骤
            history: 之前的操作历史

        Returns:
            {
                "cause": "弹窗遮挡",
                "actions": [{"action": "click", "target": "关闭按钮", "selector": "x,y"}],
                "should_update_playbook": True,
                "playbook_update": {"recovery": {...}}
            }
        """
        if not self.agent_manager or not self.agent_manager.is_available():
            return self._fallback_recovery(error_info)

        print(f"[RecoveryAnalyzer] Agent正在分析错误: {error_info[:60]}")

        # Step 1: Agent感知错误截图
        context = self._build_context(error_info, failed_step, history)
        perceive_result = await self.agent_manager.perceive(
            screenshot,
            context
        )

        if perceive_result.get("status") not in ["ok", "success"]:
            print(f"[RecoveryAnalyzer] Agent感知失败")
            return self._fallback_recovery(error_info)

        # Step 2: Agent分析错误原因
        analysis = await self.agent_manager.analyze_error(
            screenshot=screenshot,
            error_info=error_info,
            history=history
        )

        if analysis.get("status") not in ["ok", "success"]:
            return self._fallback_recovery(error_info)

        # Step 3: 解析恢复策略
        result = {
            "cause": analysis.get("cause", "Unknown"),
            "actions": analysis.get("recovery_actions", []),
            "confidence": analysis.get("confidence", 0.5),
            "should_update_playbook": True,
            "playbook_update": {}
        }

        # 转换为标准recovery格式
        if result["actions"]:
            result["playbook_update"] = {
                "recovery": {
                    "condition": result["cause"],
                    "actions": result["actions"]
                }
            }

        print(f"[RecoveryAnalyzer] 分析完成: {result['cause']}, {len(result['actions'])} 个恢复动作")
        return result

    def _build_context(self, error_info: str, failed_step: Dict, history: List[Dict]) -> str:
        """构建Agent分析的上下文"""
        context_parts = [f"操作失败: {error_info}"]

        if failed_step:
            context_parts.append(f"失败步骤: {failed_step.get('action', '?')} {failed_step.get('target', '')}")

        if history:
            context_parts.append(f"历史操作: {len(history)} 步")

        context_parts.append("请分析失败原因并给出具体的恢复策略（如关闭弹窗、等待重试、替代选择器等）。")

        return "\n".join(context_parts)

    def _fallback_recovery(self, error_info: str) -> Dict[str, Any]:
        """Agent不可用时的降级恢复策略"""
        print(f"[RecoveryAnalyzer] 使用降级策略")

        # 根据错误类型匹配通用恢复策略
        error_lower = error_info.lower()

        if "timeout" in error_lower or "等待" in error_info:
            return {
                "cause": "超时",
                "actions": [{"action": "wait", "target": "等待", "value": "3"}],
                "confidence": 0.5,
                "should_update_playbook": False,
                "playbook_update": {}
            }

        elif "not found" in error_lower or "未找到" in error_info:
            return {
                "cause": "元素未找到",
                "actions": [
                    {"action": "wait", "target": "等待", "value": "2"},
                    {"action": "scroll", "target": "向下滚动", "value": "-3"}
                ],
                "confidence": 0.5,
                "should_update_playbook": False,
                "playbook_update": {}
            }

        else:
            return {
                "cause": "unknown",
                "actions": [{"action": "wait", "target": "等待", "value": "3"}],
                "confidence": 0.3,
                "should_update_playbook": False,
                "playbook_update": {}
            }
