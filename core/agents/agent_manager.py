"""Agent管理器

统一管理多个开源Agent工具的注册、调度和降级策略。
支持优先级策略：主Agent失败时自动切换到备用Agent。

使用示例:
    from project.core.agents import AgentManager

    config = {
        "UITARS_MODE": "http",
        "UITARS_HTTP_BASE_URL": "http://localhost:8000/v1",
        "UITARS_HTTP_MODEL": "ui-tars-1.5-7b",
        "UITARS_API_KEY": "your-api-key"
    }

    manager = AgentManager(config)
    await manager.setup()

    # 感知屏幕
    result = await manager.perceive(screenshot_bytes, "知乎登录页面")
    print(result["description"])

    # 决策动作
    action = await manager.decide_action("点击登录按钮", screenshot_bytes)
    print(f"下一步: {action['action']} at {action['params']}")

    # 分析错误
    recovery = await manager.analyze_error(screenshot_bytes, "元素未找到", history)
    print(f"恢复建议: {recovery['recovery_actions']}")
"""

from typing import Dict, Any, Optional, List

from .base_agent import BaseAgent
from .uitars_agent import UITarsAgent
from .opencode_agent import OpenCodeAgent
from .hermes_agent import HermesAgent


class AgentManager:
    """Agent管理器

    统一管理多个Agent的注册、调度和降级。

    支持以下功能：
        - 自动注册多个Agent
        - 按优先级选择主Agent
        - 自动健康检查
        - 统一调用接口（感知/决策/错误分析）
        - 降级模式（无Agent时返回降级响应）

    优先级策略:
        1. UI-TARS Agent（优先）
        2. OpenCode Agent（备选）
        3. Hermes Agent（备选）

    属性:
        config: 配置字典
        agents: 已注册的Agent列表
        primary_agent: 当前主Agent
    """

    def __init__(self, config: Dict[str, Any]):
        """初始化Agent管理器

        Args:
            config: 配置字典，包含各Agent的配置项
        """
        self.config = config
        self.agents: List[BaseAgent] = []
        self.primary_agent: Optional[BaseAgent] = None
        self._register_default_agents()

    def _register_default_agents(self):
        """注册默认Agent

        按优先级顺序尝试注册Agent：
        UI-TARS > OpenCode > Hermes
        第一个可用的Agent被设为主Agent。
        """
        agents_to_try = [
            ("UI-TARS", UITarsAgent),
            ("OpenCode", OpenCodeAgent),
            ("Hermes", HermesAgent),
        ]

        for name, agent_cls in agents_to_try:
            try:
                agent = agent_cls(self.config)
                self.agents.append(agent)
                if agent.available and self.primary_agent is None:
                    self.primary_agent = agent
                    print(f"[AgentManager] 主Agent: {agent.name}")
            except Exception as e:
                print(f"[AgentManager] 注册{name}Agent失败: {e}")

        if not self.primary_agent:
            print("[AgentManager] 初始化时未找到可用Agent，将在setup时重试")

    async def setup(self):
        """初始化：检测可用Agent

        对所有已注册的Agent进行健康检查，
        选择第一个健康的Agent作为主Agent。

        如果没有可用Agent，将使用降级模式。
        """
        available_count = 0
        self.primary_agent = None

        for agent in self.agents:
            try:
                if await agent.health_check():
                    agent.available = True
                    available_count += 1
                    if self.primary_agent is None:
                        self.primary_agent = agent
                else:
                    agent.available = False
            except Exception as e:
                print(f"[AgentManager] {agent.name} 健康检查失败: {e}")
                agent.available = False

        if self.primary_agent:
            print(
                f"[AgentManager] {available_count}个Agent可用，"
                f"主Agent: {self.primary_agent.name}"
            )
        else:
            print("[AgentManager] 警告: 没有可用的Agent，将使用降级模式")

    def add_agent(self, agent: BaseAgent) -> None:
        """动态添加Agent

        Args:
            agent: 要添加的Agent实例
        """
        self.agents.append(agent)
        print(f"[AgentManager] 已添加Agent: {agent.name}")

    def get_agent(self, name: str) -> Optional[BaseAgent]:
        """按名称获取Agent

        Args:
            name: Agent名称

        Returns:
            Agent实例，未找到返回None
        """
        for agent in self.agents:
            if agent.name == name:
                return agent
        return None

    def list_agents(self) -> List[Dict[str, Any]]:
        """列出所有已注册的Agent

        Returns:
            Agent信息列表，每项包含名称和可用状态
        """
        return [
            {"name": agent.name, "available": agent.available}
            for agent in self.agents
        ]

    async def perceive(self, screenshot: bytes, context: str = "") -> Dict[str, Any]:
        """感知屏幕（带降级策略）

        优先使用主Agent，如果主Agent失败则尝试其他Agent。

        Args:
            screenshot: 屏幕截图（PNG bytes）
            context: 上下文描述

        Returns:
            感知结果，降级时返回降级响应
        """
        # 尝试主Agent
        if self.primary_agent and self.primary_agent.available:
            try:
                result = await self.primary_agent.perceive(screenshot, context)
                if result.get("status") != "error":
                    return result
                print(f"[AgentManager] 主Agent感知失败: {result.get('message')}")
            except Exception as e:
                print(f"[AgentManager] 主Agent感知异常: {e}")

        # 尝试其他Agent
        for agent in self.agents:
            if agent != self.primary_agent and agent.available:
                try:
                    result = await agent.perceive(screenshot, context)
                    if result.get("status") != "error":
                        print(f"[AgentManager] 使用备用Agent: {agent.name}")
                        return result
                except Exception as e:
                    print(f"[AgentManager] {agent.name}感知异常: {e}")

        # 降级响应
        return {
            "status": "degraded",
            "message": "无可用Agent进行感知",
            "elements": [],
            "description": ""
        }

    async def decide_action(
        self,
        goal: str,
        screenshot: bytes,
        history: Optional[List[Dict]] = None
    ) -> Dict[str, Any]:
        """决策动作（带降级策略）

        优先使用主Agent，如果主Agent失败则尝试其他Agent。

        Args:
            goal: 目标描述
            screenshot: 屏幕截图（PNG bytes）
            history: 历史动作记录

        Returns:
            决策结果，降级时返回降级响应
        """
        # 尝试主Agent
        if self.primary_agent and self.primary_agent.available:
            try:
                result = await self.primary_agent.decide_action(
                    goal, screenshot, history
                )
                if result.get("status") != "error":
                    return result
                print(f"[AgentManager] 主Agent决策失败: {result.get('message')}")
            except Exception as e:
                print(f"[AgentManager] 主Agent决策异常: {e}")

        # 尝试其他Agent
        for agent in self.agents:
            if agent != self.primary_agent and agent.available:
                try:
                    result = await agent.decide_action(goal, screenshot, history)
                    if result.get("status") != "error":
                        print(f"[AgentManager] 使用备用Agent: {agent.name}")
                        return result
                except Exception as e:
                    print(f"[AgentManager] {agent.name}决策异常: {e}")

        # 降级响应
        return {
            "status": "degraded",
            "message": "无可用Agent进行决策",
            "action": "unknown",
            "params": {},
            "confidence": 0.0
        }

    async def analyze_error(
        self,
        screenshot: bytes,
        error_info: str,
        history: Optional[List[Dict]] = None
    ) -> Dict[str, Any]:
        """分析错误（带降级策略）

        优先使用主Agent，如果主Agent失败则尝试其他Agent。

        Args:
            screenshot: 错误时的屏幕截图（PNG bytes）
            error_info: 错误信息
            history: 历史动作记录

        Returns:
            错误分析结果，降级时返回降级响应
        """
        # 尝试主Agent
        if self.primary_agent and self.primary_agent.available:
            try:
                result = await self.primary_agent.analyze_error(
                    screenshot, error_info, history
                )
                if result.get("status") != "error":
                    return result
                print(f"[AgentManager] 主Agent错误分析失败: {result.get('message')}")
            except Exception as e:
                print(f"[AgentManager] 主Agent错误分析异常: {e}")

        # 尝试其他Agent
        for agent in self.agents:
            if agent != self.primary_agent and agent.available:
                try:
                    result = await agent.analyze_error(screenshot, error_info, history)
                    if result.get("status") != "error":
                        print(f"[AgentManager] 使用备用Agent: {agent.name}")
                        return result
                except Exception as e:
                    print(f"[AgentManager] {agent.name}错误分析异常: {e}")

        # 降级响应
        return {
            "status": "degraded",
            "message": "无可用Agent进行错误分析",
            "cause": "unknown",
            "recovery_actions": [
                {"action": "wait", "params": {"seconds": 2}},
                {"action": "screenshot", "params": {}}
            ],
            "confidence": 0.0
        }

    def is_available(self) -> bool:
        """是否有可用的Agent

        Returns:
            True: 至少有一个Agent可用
            False: 没有可用Agent
        """
        if self.primary_agent and self.primary_agent.available:
            return True
        # 检查是否有任何可用的Agent
        return any(agent.available for agent in self.agents)

    def get_status(self) -> Dict[str, Any]:
        """获取管理器状态

        Returns:
            包含Agent状态和主Agent信息的字典
        """
        return {
            "total_agents": len(self.agents),
            "available_agents": sum(1 for a in self.agents if a.available),
            "primary_agent": self.primary_agent.name if self.primary_agent else None,
            "agents": self.list_agents()
        }
