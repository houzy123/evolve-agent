"""认知层 (Cognitive Layer)

提供Agent驱动的视觉推理能力，包括：
- CognitivePlanner: 任务规划器（Agent看屏幕 -> 分解任务 -> 生成Playbook）
- RecoveryAnalyzer: 恢复分析器（Agent看错误 -> 分析原因 -> 输出恢复策略）

使用示例：
    from project.core.cognitive import CognitivePlanner, RecoveryAnalyzer

    planner = CognitivePlanner(agent_manager)
    playbook = await planner.plan_task(goal, screenshot, stage)

    analyzer = RecoveryAnalyzer(agent_manager)
    recovery = await analyzer.analyze(error_info, screenshot, failed_step, history)
"""

from .planner import CognitivePlanner
from .recovery_analyzer import RecoveryAnalyzer

__all__ = [
    "CognitivePlanner",
    "RecoveryAnalyzer",
]
