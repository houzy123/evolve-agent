"""进化引擎 (Evolution Engine)

职责：每次Agent（认知层）干预后，将学到的知识沉淀到Playbook（记忆层），
实现"教一次，记永远"的闭环学习。

工作流程：
1. Playbook执行失败
2. Cognitive层（Agent）分析并修复
3. Evolution层将修复策略写入Playbook的recovery
4. 下次遇到同样问题，Playbook自己就能处理，不需要Agent

进化类型：
- recovery_evolution: 恢复策略进化（新增/更新recovery）
- checkpoint_evolution: 检查点进化（新增验证点）
- step_evolution: 步骤优化（调整selector/timeout等）

使用示例：
    from core.evolution import EvolutionEngine

    engine = EvolutionEngine(playbook_manager)
    await engine.record_intervention(
        playbook_id="pb_zhihu_login_xxx",
        intervention_type="recovery",
        failed_step_index=2,
        agent_recovery={"cause": "弹窗遮挡", "actions": [...]},
        success=True,
    )
    # Playbook自动更新，下次遇到弹窗自动处理
"""

import time
from typing import Any, Dict, Optional

from core.playbook import Playbook, PlaybookManager


class EvolutionEngine:
    """进化引擎

    负责将Agent（认知层）的干预结果沉淀到Playbook（记忆层）。
    每次Agent修复成功后，学到的策略被记录下来，
    下次遇到同样问题时Playbook可以自主处理。

    Attributes:
        playbook_manager: PlaybookManager实例，用于读写Playbook
    """

    def __init__(self, playbook_manager: PlaybookManager):
        """初始化进化引擎

        Args:
            playbook_manager: PlaybookManager实例
        """
        self.playbook_manager = playbook_manager

    async def record_intervention(
        self,
        playbook_id: str,
        intervention_type: str,
        failed_step_index: int,
        agent_recovery: Dict[str, Any],
        success: bool = True,
    ) -> bool:
        """记录Agent干预结果，进化Playbook

        根据干预类型调用对应的进化方法，将Agent学到的知识
        写入Playbook，实现知识的持久化。

        Args:
            playbook_id: Playbook唯一标识符（Playbook.id）
            intervention_type: 干预类型（recovery/checkpoint/step）
            failed_step_index: 失败发生的步骤索引
            agent_recovery: Agent输出的恢复策略，包含cause和actions等
            success: 修复是否成功，只有成功的修复才值得记录

        Returns:
            是否成功完成进化
        """
        if not success:
            print(f"[EvolutionEngine] 修复未成功，不记录进化")
            return False

        playbook = self.playbook_manager.get(playbook_id)
        if playbook is None:
            print(f"[EvolutionEngine] Playbook未找到: {playbook_id}")
            return False

        print(
            f"[EvolutionEngine] 记录进化: {intervention_type} @ 步骤{failed_step_index}"
        )

        if intervention_type == "recovery":
            return await self._evolve_recovery(playbook, failed_step_index, agent_recovery)
        elif intervention_type == "checkpoint":
            return await self._evolve_checkpoint(playbook, failed_step_index, agent_recovery)
        elif intervention_type == "step":
            return await self._evolve_step(playbook, failed_step_index, agent_recovery)

        print(f"[EvolutionEngine] 未知干预类型: {intervention_type}")
        return False

    def _save_playbook(self, playbook: Playbook) -> None:
        """将修改后的Playbook持久化到存储

        PlaybookManager没有直接的update方法，使用内部_save_to_disk
        将修改后的Playbook对象写回磁盘。

        Args:
            playbook: 修改后的Playbook对象
        """
        # 更新时间戳
        playbook.updated_at = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.playbook_manager._save_to_disk(playbook)

    async def _evolve_recovery(
        self, playbook: Playbook, step_index: int, recovery: Dict[str, Any]
    ) -> bool:
        """进化恢复策略

        为失败的步骤添加recovery配置，包含失败原因和恢复动作。
        下次执行到该步骤时，如果检测到相同的失败条件，
        Playbook可以自动执行恢复动作。

        Args:
            playbook: Playbook对象
            step_index: 失败步骤索引
            recovery: Agent恢复策略，需包含cause和actions字段

        Returns:
            是否成功进化
        """
        cause = recovery.get("cause", "unknown")
        actions = recovery.get("actions", [])

        if not actions:
            print(f"[EvolutionEngine] 恢复动作空，跳过进化")
            return False

        steps = playbook.steps
        if step_index >= len(steps):
            print(f"[EvolutionEngine] 步骤索引越界: {step_index} >= {len(steps)}")
            return False

        step = steps[step_index]
        # 确保step是dict格式（Playbook的steps是List[dict]）
        if not isinstance(step, dict):
            step = {
                "action": getattr(step, "action", ""),
                "target": getattr(step, "target", ""),
                "selector": getattr(step, "selector", ""),
                "value": getattr(step, "value", ""),
                "timeout": getattr(step, "timeout", 10),
            }
            steps[step_index] = step

        # 为步骤添加recovery配置
        step["recovery"] = {
            "condition": cause,
            "actions": actions,
            "learned_from": "agent",
            "success_count": 1,
            "total_count": 1,
        }

        # 记录进化日志
        self._add_evolution_log(playbook, "recovery", step_index, cause)

        # 持久化
        self._save_playbook(playbook)
        print(f"[EvolutionEngine] 恢复策略已进化: 步骤{step_index} -> {cause}")
        return True

    async def _evolve_checkpoint(
        self, playbook: Playbook, step_index: int, recovery: Dict[str, Any]
    ) -> bool:
        """进化检查点

        如果Agent发现新的验证需求（如需要确认某个元素存在），
        为该步骤添加checkpoint配置。

        Args:
            playbook: Playbook对象
            step_index: 需要添加检查点的步骤索引
            recovery: Agent恢复策略，从中提取验证需求

        Returns:
            是否成功进化
        """
        # 确保playbook有checkpoints属性
        if not hasattr(playbook, "checkpoints") or playbook.checkpoints is None:
            playbook.checkpoints = []

        checkpoints = playbook.checkpoints

        # 检查是否已有该步骤的checkpoint
        existing = [c for c in checkpoints if c.get("step_index") == step_index]
        if existing:
            print(f"[EvolutionEngine] 步骤{step_index}已有checkpoint，跳过")
            return False

        # 添加新的checkpoint
        checkpoints.append({
            "step_index": step_index,
            "verify_type": "element_exists",
            "verify_value": recovery.get("cause", ""),
            "learned_from": "agent",
        })

        self._add_evolution_log(playbook, "checkpoint", step_index, "新增验证点")
        self._save_playbook(playbook)
        print(f"[EvolutionEngine] 检查点已进化: 步骤{step_index}")
        return True

    async def _evolve_step(
        self, playbook: Playbook, step_index: int, recovery: Dict[str, Any]
    ) -> bool:
        """进化步骤参数

        根据Agent的建议优化步骤参数，如：
        - 更换更稳定的选择器（better_selector）
        - 调整超时时间（suggested_timeout）

        Args:
            playbook: Playbook对象
            step_index: 需要优化的步骤索引
            recovery: Agent恢复策略，可能包含better_selector或suggested_timeout

        Returns:
            是否成功进化
        """
        steps = playbook.steps
        if step_index >= len(steps):
            return False

        step = steps[step_index]
        # 确保step是dict格式
        if not isinstance(step, dict):
            step = {
                "action": getattr(step, "action", ""),
                "target": getattr(step, "target", ""),
                "selector": getattr(step, "selector", ""),
                "value": getattr(step, "value", ""),
                "timeout": getattr(step, "timeout", 10),
            }
            steps[step_index] = step

        evolved = False

        # 如果Agent建议了更好的selector
        if "better_selector" in recovery:
            old_selector = step.get("selector", "")
            step["selector"] = recovery["better_selector"]

            self._add_evolution_log(
                playbook,
                "step",
                step_index,
                f"selector: {old_selector} -> {recovery['better_selector']}",
            )
            evolved = True

        # 如果Agent建议增加timeout
        if "suggested_timeout" in recovery:
            old_timeout = step.get("timeout", 10)
            step["timeout"] = recovery["suggested_timeout"]

            self._add_evolution_log(
                playbook,
                "step",
                step_index,
                f"timeout: {old_timeout} -> {recovery['suggested_timeout']}",
            )
            evolved = True

        if evolved:
            self._save_playbook(playbook)
            print(f"[EvolutionEngine] 步骤已进化: 步骤{step_index}")

        return evolved

    def _add_evolution_log(
        self, playbook: Playbook, evo_type: str, step_index: int, detail: str
    ) -> None:
        """添加进化日志到Playbook

        每次进化操作都记录日志，便于追踪Playbook的演化历史。
        同时递增版本号。

        Args:
            playbook: Playbook对象
            evo_type: 进化类型（recovery/checkpoint/step）
            step_index: 相关步骤索引
            detail: 进化详情描述
        """
        if not hasattr(playbook, "evolution_log") or playbook.evolution_log is None:
            playbook.evolution_log = []

        current_version = getattr(playbook, "version", 1)
        playbook.evolution_log.append({
            "type": evo_type,
            "step_index": step_index,
            "detail": detail,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "version": current_version,
        })

        # 版本号+1
        playbook.version = current_version + 1
