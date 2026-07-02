"""操作手册管理器：记录、查询和复用操作流程。

``PlaybookManager`` 提供了完整的操作手册（Playbook）生命周期管理，包括：
创建、查询、更新统计信息、持久化到磁盘等。查询功能基于关键词匹配和
成功率排序，不依赖外部向量数据库，保持轻量。

Usage:
    manager = PlaybookManager("./playbooks")
    playbooks = manager.query("写文章", "zhihu", top_k=3)
    if playbooks:
        best = playbooks[0]
        print(best.steps)
"""

import hashlib
import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from loguru import logger


@dataclass
class Playbook:
    """操作手册数据结构。

    一个 Playbook 记录了完成特定任务的完整操作流程，包括步骤、成功标志、
    失败模式以及使用统计。

    Attributes:
        id: 唯一标识符，格式通常为 ``pb_<stage>_<task_slug>_<version>``。
        stage: 所属阶段，如 ``zhihu``、``wps``、``wechat``。
        task: 任务的自然语言描述。
        task_keywords: 用于匹配的关键词列表。
        steps: 操作步骤列表，每个步骤是字典格式。
        success_markers: 成功标志文本列表，用于验证执行结果。
        failure_patterns: 失败模式文本列表，用于快速识别错误。
        avg_duration: 平均执行耗时（秒）。
        success_rate: 历史成功率（0.0 ~ 1.0）。
        execution_count: 执行次数。
        created_at: 创建时间，ISO 8601 格式。
        updated_at: 最后更新时间，ISO 8601 格式。
    """

    id: str
    stage: str
    task: str
    version: int = 1
    task_keywords: List[str] = field(default_factory=list)
    steps: List[dict] = field(default_factory=list)
    success_markers: List[str] = field(default_factory=list)
    failure_patterns: List[str] = field(default_factory=list)
    avg_duration: float = 0.0
    success_rate: float = 0.0
    execution_count: int = 0
    created_at: str = ""
    updated_at: str = ""
    context: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        """将操作手册序列化为字典。"""
        data = asdict(self)
        # 确保所有集合类型都被序列化为列表
        if isinstance(data.get("task_keywords"), set):
            data["task_keywords"] = list(data["task_keywords"])
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Playbook":
        """从字典反序列化操作手册。

        Args:
            data: 包含 Playbook 字段的字典。

        Returns:
            重建后的 ``Playbook`` 实例。
        """
        return cls(**data)


class PlaybookManager:
    """操作手册管理器。

    负责操作手册的 CRUD、关键词查询和统计更新。所有数据默认以 JSON
    文件形式持久化到磁盘，并在内存中维护一份缓存以加速读取。

    Args:
        storage_dir: 操作手册存储目录路径，默认 ``./playbooks``。

    Attributes:
        storage_dir: 持久化存储目录的 ``Path`` 对象。
        _cache: 内存缓存，key 为 playbook id，value 为 ``Playbook``。
    """

    def __init__(self, storage_dir: str = "./playbooks") -> None:
        self.storage_dir = Path(storage_dir)
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self._cache: Dict[str, Playbook] = {}
        self._load_all_into_cache()
        logger.info(f"PlaybookManager initialized: storage_dir={self.storage_dir}")

    def query(self, task: str, stage: str, top_k: int = 3) -> List[Playbook]:
        """根据任务描述和阶段查询最匹配的操作手册。

        匹配策略：
        1. 阶段过滤：只保留与 ``stage`` 匹配的手册。
        2. 关键词匹配：将 ``task`` 分词后与 ``task_keywords`` 计算交集得分。
        3. 成功率排序：得分相同时，按 ``success_rate`` 降序排列。

        Args:
            task: 用户的自然语言任务描述，例如 "在知乎写文章并发布"。
            stage: 阶段标识，如 "zhihu"。
            top_k: 返回结果数量上限，默认 3。

        Returns:
            按匹配度排序的 ``Playbook`` 列表，可能为空。
        """
        query_keywords = self._extract_keywords(task)
        candidates: List[Playbook] = []

        for pb in self._cache.values():
            if pb.stage != stage:
                continue
            score = self._match_score(query_keywords, pb.task_keywords, pb.task)
            if score > 0:
                candidates.append(pb)

        # 按得分降序，得分相同则按成功率降序
        candidates.sort(key=lambda pb: (self._match_score(query_keywords, pb.task_keywords, pb.task), pb.success_rate), reverse=True)

        result = candidates[:top_k]
        logger.info(
            f"Playbook query: task='{task[:50]}...' stage='{stage}' "
            f"-> {len(result)} results"
        )
        return result

    def record(
        self,
        task: str,
        stage: str,
        steps: List[dict],
        success: bool = True,
        duration: float = 0,
    ) -> Playbook:
        """记录一次执行作为操作手册，或更新现有的。

        如果已存在匹配的手册（相同 stage 且 task 高度相似），则更新其
        统计信息；否则创建新的 Playbook。

        Args:
            task: 任务描述。
            stage: 阶段标识。
            steps: 执行步骤列表。
            success: 本次执行是否成功。
            duration: 本次执行耗时（秒）。

        Returns:
            创建或更新后的 ``Playbook`` 实例。
        """
        existing = self._find_existing(task, stage)
        now = time.strftime("%Y-%m-%dT%H:%M:%S")

        if existing:
            playbook = existing
            playbook.steps = steps
            playbook.updated_at = now
            self.update_stats(playbook.id, success, duration)
            logger.info(f"Updated existing playbook: {playbook.id}")
        else:
            playbook_id = self._generate_id(stage, task)
            playbook = Playbook(
                id=playbook_id,
                stage=stage,
                task=task,
                task_keywords=self._extract_keywords(task),
                steps=steps,
                created_at=now,
                updated_at=now,
            )
            self._cache[playbook_id] = playbook
            self._save_to_disk(playbook)
            logger.info(f"Created new playbook: {playbook_id}")

        return playbook

    def get(self, playbook_id: str) -> Optional[Playbook]:
        """获取指定 ID 的操作手册。

        Args:
            playbook_id: 操作手册唯一标识符。

        Returns:
            对应的 ``Playbook`` 实例，不存在时返回 ``None``。
        """
        return self._cache.get(playbook_id)

    def update_stats(self, playbook_id: str, success: bool, duration: float) -> None:
        """更新操作手册的统计信息。

        使用增量更新公式重新计算平均耗时和成功率。

        Args:
            playbook_id: 操作手册唯一标识符。
            success: 本次执行是否成功。
            duration: 本次执行耗时（秒）。

        Raises:
            KeyError: 当指定的 playbook_id 不存在时抛出。
        """
        playbook = self._cache.get(playbook_id)
        if playbook is None:
            raise KeyError(f"Playbook not found: {playbook_id}")

        count = playbook.execution_count
        new_count = count + 1

        # 增量更新平均值
        if count == 0:
            playbook.avg_duration = duration
            playbook.success_rate = 1.0 if success else 0.0
        else:
            playbook.avg_duration = (
                playbook.avg_duration * count + duration
            ) / new_count
            success_count = playbook.success_rate * count + (1.0 if success else 0.0)
            playbook.success_rate = success_count / new_count

        playbook.execution_count = new_count
        playbook.updated_at = time.strftime("%Y-%m-%dT%H:%M:%S")

        self._save_to_disk(playbook)
        logger.debug(
            f"Updated stats for {playbook_id}: count={new_count}, "
            f"success_rate={playbook.success_rate:.2%}"
        )

    def list_by_stage(self, stage: str) -> List[Playbook]:
        """列出某个阶段的所有操作手册。

        Args:
            stage: 阶段标识，如 "zhihu"。

        Returns:
            该阶段下所有 ``Playbook`` 的列表，按成功率降序排列。
        """
        results = [pb for pb in self._cache.values() if pb.stage == stage]
        results.sort(key=lambda pb: pb.success_rate, reverse=True)
        return results

    def _save_to_disk(self, playbook: Playbook) -> None:
        """将单个 Playbook 持久化为 JSON 文件。

        文件存储路径为 ``<storage_dir>/<stage>/<playbook_id>.json``。

        Args:
            playbook: 要保存的 ``Playbook`` 实例。
        """
        stage_dir = self.storage_dir / playbook.stage
        stage_dir.mkdir(parents=True, exist_ok=True)
        file_path = stage_dir / f"{playbook.id}.json"
        with open(file_path, "w", encoding="utf-8") as fh:
            json.dump(playbook.to_dict(), fh, ensure_ascii=False, indent=2)

    def _load_from_disk(self, playbook_id: str) -> Optional[Playbook]:
        """从磁盘加载单个 Playbook。

        遍历所有阶段子目录查找匹配的文件。

        Args:
            playbook_id: 操作手册唯一标识符。

        Returns:
            加载成功的 ``Playbook`` 实例，未找到时返回 ``None``。
        """
        for stage_dir in self.storage_dir.iterdir():
            if not stage_dir.is_dir():
                continue
            file_path = stage_dir / f"{playbook_id}.json"
            if file_path.exists():
                with open(file_path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                return Playbook.from_dict(data)
        return None

    def _load_all_into_cache(self) -> None:
        """启动时将所有 Playbook 加载到内存缓存。"""
        if not self.storage_dir.exists():
            return
        for stage_dir in self.storage_dir.iterdir():
            if not stage_dir.is_dir():
                continue
            for file_path in stage_dir.glob("*.json"):
                # 跳过 session.json 等非 Playbook 文件
                if file_path.name in ("session.json",):
                    continue
                try:
                    with open(file_path, "r", encoding="utf-8") as fh:
                        data = json.load(fh)
                    # 验证是否为 Playbook 格式（必须包含 id 和 stage 字段）
                    if not isinstance(data, dict) or "id" not in data or "stage" not in data:
                        continue
                    pb = Playbook.from_dict(data)
                    self._cache[pb.id] = pb
                except (json.JSONDecodeError, TypeError, KeyError, ValueError) as exc:
                    logger.warning(f"Failed to load playbook from {file_path}: {exc}")
        logger.info(f"Loaded {len(self._cache)} playbooks into cache")

    def _generate_id(self, stage: str, task: str) -> str:
        """生成操作手册的唯一 ID。

        格式为 ``pb_<stage>_<md5_prefix>_<timestamp>``。

        Args:
            stage: 阶段标识。
            task: 任务描述。

        Returns:
            唯一标识符字符串。
        """
        task_slug = task[:20].replace(" ", "_").replace("/", "_")
        hash_prefix = hashlib.md5(task.encode()).hexdigest()[:8]
        timestamp = time.strftime("%Y%m%d%H%M%S")
        return f"pb_{stage}_{task_slug}_{hash_prefix}_{timestamp}"

    @staticmethod
    def _extract_keywords(text: str) -> set[str]:
        """从文本中提取关键词。

        对英文按空白分词，对中文使用 2~4 字滑动窗口提取子串，
        同时保留整句作为一个关键词用于精确匹配。
        未来可扩展为使用 jieba 等中文分词库。

        Args:
            text: 输入文本。

        Returns:
            关键词集合。
        """
        import re

        cleaned = re.sub(r"[^\w\u4e00-\u9fff]", " ", text).strip()
        words: set[str] = set()

        # 按空白分割（处理英文/混合文本）
        for token in cleaned.split():
            if len(token) >= 2:
                words.add(token)

            # 对中文长词使用滑动窗口提取 2~4 字子串
            if len(token) >= 2 and any("\u4e00" <= c <= "\u9fff" for c in token):
                for win_size in range(2, min(5, len(token) + 1)):
                    for i in range(len(token) - win_size + 1):
                        words.add(token[i : i + win_size])

        return words

    @staticmethod
    def _match_score(query_keywords: set[str], pb_keywords: list[str], pb_task: str) -> float:
        """计算查询与 Playbook 的匹配得分。

        采用多策略匹配：
        1. 关键词集合交集。
        2. 子串包含检查（query 词被包含在 pb_task 中）。
        最终得分归一化到 0~1。

        Args:
            query_keywords: 查询提取的关键词集合。
            pb_keywords: Playbook 的关键词列表。
            pb_task: Playbook 的任务描述。

        Returns:
            0.0 ~ 1.0 之间的匹配得分。
        """
        if not query_keywords:
            return 0.0

        pb_kw_set = set(pb_keywords)
        pb_kw_set.update(PlaybookManager._extract_keywords(pb_task))

        matched = 0
        for kw in query_keywords:
            # 策略1: 精确匹配
            if kw in pb_kw_set:
                matched += 1
            # 策略2: 子串包含
            elif kw in pb_task:
                matched += 0.8

        return matched / len(query_keywords)

    def _find_existing(self, task: str, stage: str) -> Optional[Playbook]:
        """查找是否已有高度相似的操作手册。

        匹配条件：同一 stage 且任务描述相似度超过 0.8。

        Args:
            task: 任务描述。
            stage: 阶段标识。

        Returns:
            匹配到的 ``Playbook``，未找到返回 ``None``。
        """
        query_kw = self._extract_keywords(task)
        best_match: Optional[Playbook] = None
        best_score = 0.0

        for pb in self._cache.values():
            if pb.stage != stage:
                continue
            score = self._match_score(query_kw, pb.task_keywords, pb.task)
            if score > best_score and score >= 0.8:
                best_score = score
                best_match = pb

        return best_match
