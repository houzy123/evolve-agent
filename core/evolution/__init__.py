"""进化层 (Evolution Layer)

负责将Agent（认知层）干预后学到的知识沉淀到Playbook（记忆层），
实现"教一次，记永远"的闭环学习。

导出模块:
    EvolutionEngine: 进化引擎，核心类

使用示例:
    from core.evolution import EvolutionEngine

    engine = EvolutionEngine(playbook_manager)
    await engine.record_intervention(
        playbook_id="pb_zhihu_login_xxx",
        intervention_type="recovery",
        failed_step_index=2,
        agent_recovery={"cause": "弹窗遮挡", "actions": [...]},
        success=True,
    )
"""

from .evolution_engine import EvolutionEngine

__all__ = ["EvolutionEngine"]
