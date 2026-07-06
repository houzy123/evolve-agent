"""Agent桥接层 - 开源Agent工具集成

统一封装多个开源Agent工具，提供一致的调用接口：
- UI-TARS: 字节跳动开源多模态GUI Agent
- OpenCode: 开源代码生成Agent（预留）
- Hermes: 开源Agent框架（预留）

使用示例:
    from project.core.agents import AgentManager, BaseAgent, UITarsAgent

    manager = AgentManager(config)
    await manager.setup()

    result = await manager.perceive(screenshot, "登录页面")
    action = await manager.decide_action("点击登录按钮", screenshot)
"""

from .base_agent import BaseAgent
from .uitars_agent import UITarsAgent
from .opencode_agent import OpenCodeAgent
from .hermes_agent import HermesAgent
from .agent_manager import AgentManager

__all__ = [
    "BaseAgent",
    "UITarsAgent",
    "OpenCodeAgent",
    "HermesAgent",
    "AgentManager",
]
