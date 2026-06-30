"""AI Desktop Agent - 核心框架模块。

本包提供了构建 AI 桌面操控 Agent 所需的全部核心组件：

- **Agent**: 主控制器，协调所有组件完成任务
- **LLMClient**: LLM API 封装，支持 DeepSeek/Kimi 等 OpenAI 兼容模型
- **TaskAnalyzer**: 任务分析器，将自然语言分解为结构化步骤
- **PlaybookManager**: 操作手册管理器，记录和复用操作流程
- **VisionPerceptor**: 视觉感知器，检测页面状态和 UI 元素
- **ActionExecutor**: 动作执行器基类，含浏览器和桌面两种实现
- **RecoveryStrategy**: 错误恢复策略
- **MetricsTracker**: 性能指标追踪
- **SuccessMemory**: 成功案例记忆存储

Example::

    from core import Agent

    async def main():
        agent = Agent({
            "llm_api_key": "sk-xxxxx",
            "llm_base_url": "https://api.deepseek.com/v1",
            "llm_model": "deepseek-chat",
        })
        metrics = await agent.run("在知乎搜索Python并点赞", stage="zhihu")
        print(metrics.to_dict())
        await agent.close()
"""

from core.agent import Agent
from core.executor import (
    ActionExecutor,
    BrowserExecutor,
    Context,
    DesktopExecutor,
    ExecutionResult,
)
from core.llm import LLMClient, LLMResponse
from core.memory import SuccessMemory
from core.metrics import Metrics, MetricsTracker
from core.playbook import Playbook, PlaybookManager
from core.recovery import ErrorDetector, ErrorType, RecoveryStrategy
from core.task_analyzer import ExecutionPlan, Step, TaskAnalyzer
from core.vision import Element, PageState, VisionPerceptor

__all__ = [
    # 主控制器
    "Agent",
    # LLM
    "LLMClient",
    "LLMResponse",
    # 任务分析
    "TaskAnalyzer",
    "ExecutionPlan",
    "Step",
    # 操作手册
    "PlaybookManager",
    "Playbook",
    # 视觉感知
    "VisionPerceptor",
    "PageState",
    "Element",
    # 执行器
    "ActionExecutor",
    "BrowserExecutor",
    "DesktopExecutor",
    "Context",
    "ExecutionResult",
    # 错误恢复
    "RecoveryStrategy",
    "ErrorDetector",
    "ErrorType",
    # 指标
    "MetricsTracker",
    "Metrics",
    # 记忆
    "SuccessMemory",
]
