"""Agent基类接口

所有开源Agent工具封装都必须继承此类，
确保Agent管理器可以统一调度不同的Agent实现。
"""

from abc import ABC, abstractmethod
from typing import Dict, Any, Optional, List


class BaseAgent(ABC):
    """Agent基类接口

    所有开源Agent工具封装都必须实现此接口，
    确保Agent管理器可以统一调度不同Agent。

    子类必须实现以下方法：
        - perceive: 感知屏幕状态
        - decide_action: 决策下一步动作
        - analyze_error: 分析错误原因
        - health_check: 健康检查

    属性:
        name: Agent名称标识
        available: 是否可用（依赖是否安装/服务是否就绪）
        config: 配置字典
    """

    def __init__(self, config: Dict[str, Any]):
        """初始化Agent

        Args:
            config: 配置字典，包含API密钥、服务端点等
        """
        self.config = config
        self.name = "base"
        self.available = False  # 是否可用（依赖是否安装）

    @abstractmethod
    async def perceive(self, screenshot: bytes, context: str = "") -> Dict[str, Any]:
        """感知当前屏幕状态

        发送屏幕截图给Agent，返回元素识别结果和页面描述。

        Args:
            screenshot: 屏幕截图（PNG bytes）
            context: 上下文描述，帮助Agent理解当前场景

        Returns:
            {
                "elements": [
                    {"type": "button", "text": "登录", "location": "右上角"}
                ],
                "description": "当前页面是登录界面，包含用户名和密码输入框",
                "status": "ok"  # 或 "error"
            }
        """
        pass

    @abstractmethod
    async def decide_action(
        self,
        goal: str,
        screenshot: bytes,
        history: Optional[List[Dict]] = None
    ) -> Dict[str, Any]:
        """根据目标和当前状态决策下一步动作

        Args:
            goal: 目标描述，如"点击登录按钮"
            screenshot: 屏幕截图（PNG bytes）
            history: 历史动作记录，用于上下文决策

        Returns:
            {
                "action": "click",  # click/type/scroll/hotkey/wait/finished
                "params": {"x": 100, "y": 200},
                "confidence": 0.95,
                "reason": "登录按钮在坐标(100, 200)处"
            }
        """
        pass

    @abstractmethod
    async def analyze_error(
        self,
        screenshot: bytes,
        error_info: str,
        history: Optional[List[Dict]] = None
    ) -> Dict[str, Any]:
        """分析错误原因并给出恢复建议

        当操作失败时调用，Agent分析屏幕截图和错误信息，
        提供错误原因和恢复动作建议。

        Args:
            screenshot: 错误时的屏幕截图（PNG bytes）
            error_info: 错误信息描述
            history: 历史动作记录

        Returns:
            {
                "cause": "弹窗遮挡了目标元素",
                "recovery_actions": [
                    {"action": "click", "target": "关闭按钮"},
                    {"action": "wait", "seconds": 1}
                ],
                "confidence": 0.9
            }
        """
        pass

    @abstractmethod
    async def health_check(self) -> bool:
        """检查Agent是否可用

        验证Agent的依赖是否安装、服务是否可达。

        Returns:
            True: Agent可用
            False: Agent不可用
        """
        pass
