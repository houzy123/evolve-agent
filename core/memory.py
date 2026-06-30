"""成功案例记忆存储 - 用于RAG检索。

``SuccessMemory`` 提供了轻量级的成功案例记录和检索功能。
当前实现基于文件系统的 JSON 存储和简单的关键词匹配检索；
未来可扩展为向量数据库检索（如 FAISS、ChromaDB）。

每个执行记录以独立 JSON 文件形式存储，文件名包含时间戳以避免冲突。

Usage:
    memory = SuccessMemory("./memory")
    memory.add("知乎写文章", "zhihu", steps, duration=30.5, success=True)
    cases = memory.search("写文章", "zhihu", top_k=5)
"""

import json
import re
import time
from pathlib import Path
from typing import Dict, List, Optional

from loguru import logger


class SuccessMemory:
    """成功案例记忆。

    记录每次任务执行的详情，支持按阶段和关键词检索历史成功案例。

    Args:
        storage_dir: 记忆存储目录，默认 ``./memory``。

    Attributes:
        storage_dir: 持久化存储目录的 ``Path`` 对象。
    """

    def __init__(self, storage_dir: str = "./memory") -> None:
        self.storage_dir = Path(storage_dir)
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        logger.info(f"SuccessMemory initialized: storage_dir={self.storage_dir}")

    def add(
        self,
        task: str,
        stage: str,
        steps: List[dict],
        duration: float,
        success: bool,
    ) -> None:
        """添加一条执行记录。

        将执行详情序列化为 JSON 文件保存到 ``<storage_dir>/<stage>/`` 下。

        Args:
            task: 任务描述。
            stage: 阶段标识，如 "zhihu"。
            steps: 执行步骤列表。
            duration: 执行耗时（秒）。
            success: 是否成功。
        """
        stage_dir = self.storage_dir / stage
        stage_dir.mkdir(parents=True, exist_ok=True)

        timestamp = time.strftime("%Y%m%d_%H%M%S")
        # 任务描述前 20 字作为文件名的一部分
        task_slug = re.sub(r"[^\w\u4e00-\u9fff]", "_", task[:20])
        file_name = f"{timestamp}_{task_slug}.json"
        file_path = stage_dir / file_name

        record = {
            "task": task,
            "stage": stage,
            "steps": steps,
            "duration": duration,
            "success": success,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }

        with open(file_path, "w", encoding="utf-8") as fh:
            json.dump(record, fh, ensure_ascii=False, indent=2)

        logger.info(f"Memory record added: {file_path.name}")

    def search(
        self, query: str, stage: str, top_k: int = 5
    ) -> List[Dict]:
        """搜索相关案例。

        当前使用关键词匹配（任务描述与查询词的分词交集）。
        未来可扩展为向量检索。

        Args:
            query: 搜索查询词，如 "写文章"。
            stage: 阶段标识，限定搜索范围。
            top_k: 返回结果数量上限。

        Returns:
            匹配的记录字典列表，按匹配得分降序排列。
        """
        query_keywords = self._extract_keywords(query)
        stage_dir = self.storage_dir / stage

        if not stage_dir.exists():
            return []

        scored_records: List[tuple[float, Dict]] = []

        for file_path in stage_dir.glob("*.json"):
            try:
                with open(file_path, "r", encoding="utf-8") as fh:
                    record = json.load(fh)

                # 只返回成功的记录
                if not record.get("success", False):
                    continue

                task = record.get("task", "")
                record_keywords = self._extract_keywords(task)
                score = self._match_score(query_keywords, record_keywords, task)

                if score > 0:
                    scored_records.append((score, record))
            except (json.JSONDecodeError, OSError) as exc:
                logger.warning(f"Failed to read memory file {file_path}: {exc}")
                continue

        # 按得分降序排列
        scored_records.sort(key=lambda x: x[0], reverse=True)
        results = [r for _, r in scored_records[:top_k]]

        logger.info(
            f"Memory search: query='{query}' stage='{stage}' -> {len(results)} results"
        )
        return results

    def get_successful_patterns(self, stage: str) -> List[Dict]:
        """获取某阶段的成功模式。

        返回该阶段所有成功的执行记录。

        Args:
            stage: 阶段标识。

        Returns:
            成功记录的字典列表。
        """
        stage_dir = self.storage_dir / stage
        if not stage_dir.exists():
            return []

        records: List[Dict] = []
        for file_path in sorted(stage_dir.glob("*.json"), reverse=True):
            try:
                with open(file_path, "r", encoding="utf-8") as fh:
                    record = json.load(fh)
                if record.get("success", False):
                    records.append(record)
            except (json.JSONDecodeError, OSError) as exc:
                logger.warning(f"Failed to read {file_path}: {exc}")
                continue

        logger.info(
            f"Retrieved {len(records)} successful patterns for stage '{stage}'"
        )
        return records

    @staticmethod
    def _extract_keywords(text: str) -> set[str]:
        """从文本中提取关键词。

        对英文按空白分词，对中文使用 2~4 字滑动窗口提取子串，
        同时保留整句作为一个关键词用于精确匹配。

        Args:
            text: 输入文本。

        Returns:
            关键词集合。
        """
        cleaned = re.sub(r"[^\w\u4e00-\u9fff]", " ", text).strip()
        words: set[str] = set()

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
    def _match_score(query_keywords: set[str], record_keywords: set[str], record_task: str = "") -> float:
        """计算查询与记录的匹配得分。

        采用多策略匹配：集合交集 + 子串包含检查。

        Args:
            query_keywords: 查询关键词集合。
            record_keywords: 记录关键词集合。
            record_task: 记录的任务描述（用于子串匹配）。

        Returns:
            0.0 ~ 1.0 之间的匹配得分。
        """
        if not query_keywords:
            return 0.0

        matched = 0
        for kw in query_keywords:
            if kw in record_keywords:
                matched += 1
            elif record_task and kw in record_task:
                matched += 0.8

        return matched / len(query_keywords)
