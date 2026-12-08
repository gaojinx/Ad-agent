"""表结构与指标口径元信息：yaml 加载、入库向量化、检索。

元信息量只有几十条，不引入独立向量库：MySQL 存 JSON 向量，numpy 做余弦相似度；
embedding 不可用时自动降级为关键词匹配。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import yaml
from sqlalchemy import text

from app.config import get_settings
from app.core import db

# 兜底检索时优先补充的核心指标
CORE_METRIC_KEYS = ("cost", "leads", "cpl", "ctr", "cvr", "roi")


@dataclass
class MetaDoc:
    meta_type: str
    meta_key: str
    display_name: str
    definition: str
    formula: str = ""
    threshold: float | None = None
    threshold_op: str = ""
    table_name: str = ""
    aliases: list[str] = field(default_factory=list)
    text: str = ""

    def to_context(self) -> str:
        if self.meta_type == "table":
            return f"[表] {self.text}"
        return f"[指标] {self.text}"


@lru_cache
def load_metrics_config() -> dict[str, dict[str, Any]]:
    path = get_settings().config_dir / "metrics.yaml"
    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}
    return data.get("metrics", {})


@lru_cache
def load_tables_config() -> dict[str, dict[str, Any]]:
    path = get_settings().config_dir / "tables.yaml"
    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}
    return data.get("tables", {})


def schema_from_config() -> dict[str, set[str]]:
    """数据库不可用时，用 yaml 作为字段存在性校验的兜底。"""
    schema: dict[str, set[str]] = {}
    for table_name, table in load_tables_config().items():
        columns = table.get("columns", {}) or {}
        schema[table_name.lower()] = {str(column).lower() for column in columns}
    # 评估表也必须能被识别为非法表；不加入白名单
    return schema


def _metric_text(key: str, metric: dict[str, Any]) -> str:
    parts = [f"{metric.get('display_name', key)}（{key}）：{metric.get('definition', '')}。"]
    if metric.get("formula"):
        parts.append(f"公式：{metric['formula']}。")
    if metric.get("threshold") is not None:
        op = ">" if metric.get("threshold_op") == "gt" else "<"
        unit = metric.get("unit", "")
        try:
            threshold_text = f"{float(metric['threshold']):g}"
        except (TypeError, ValueError):
            threshold_text = str(metric["threshold"])
        parts.append(f"告警阈值：{op} {threshold_text}{unit}。")
    if metric.get("table_name"):
        parts.append(f"所属表：{metric['table_name']}。")
    return "".join(parts)


def _table_text(table_name: str, table: dict[str, Any]) -> str:
    columns = table.get("columns", {}) or {}
    column_text = "；".join(f"{name}（{desc}）" for name, desc in columns.items())
    return (
        f"{table_name}（{table.get('display_name', table_name)}）：{table.get('description', '')}。"
        f"字段：{column_text}。"
    )


def load_docs() -> list[MetaDoc]:
    docs: list[MetaDoc] = []

    for table_name, table in load_tables_config().items():
        docs.append(
            MetaDoc(
                meta_type="table",
                meta_key=table_name,
                display_name=table.get("display_name", table_name),
                definition=table.get("description", ""),
                table_name=table_name,
                aliases=[table_name, table.get("display_name", "")],
                text=_table_text(table_name, table),
            )
        )

    for key, metric in load_metrics_config().items():
        docs.append(
            MetaDoc(
                meta_type="metric",
                meta_key=key,
                display_name=metric.get("display_name", key),
                definition=metric.get("definition", ""),
                formula=metric.get("formula", "") or "",
                threshold=float(metric["threshold"]) if metric.get("threshold") is not None else None,
                threshold_op=metric.get("threshold_op", "") or "",
                table_name=metric.get("table_name", "") or "",
                aliases=[key, metric.get("display_name", ""), *list(metric.get("aliases", []) or [])],
                text=_metric_text(key, metric),
            )
        )
    return docs


class Embedder:
    """懒加载本地 embedding 模型；失败后不再重试，直接走关键词降级。"""

    def __init__(self) -> None:
        self._model: Any = None
        self._failed = False

    @property
    def status(self) -> str:
        settings = get_settings()
        if not settings.embedding_enabled:
            return "disabled"
        if self._failed:
            return "fallback_keyword"
        return "ready" if self._model is not None else "lazy"

    def encode(self, texts: list[str]) -> list[list[float]] | None:
        settings = get_settings()
        if not settings.embedding_enabled or self._failed:
            return None
        try:
            if self._model is None:
                from sentence_transformers import SentenceTransformer

                self._model = SentenceTransformer(settings.embedding_model)
            vectors = self._model.encode(texts, normalize_embeddings=True)
            return [vector.tolist() for vector in vectors]
        except Exception:
            self._failed = True
            return None


embedder = Embedder()


def build_meta_store(engine=None, *, with_embed: bool = True) -> dict[str, Any]:
    """把 yaml 中的表结构与指标口径写入 ad_metric_meta，并可选写入向量。"""
    docs = load_docs()
    vectors: list[list[float]] | None = None
    if with_embed:
        vectors = embedder.encode([doc.text for doc in docs])

    engine = engine or db.get_rw_engine()
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM ad_metric_meta"))
        for index, doc in enumerate(docs):
            conn.execute(
                text(
                    "INSERT INTO ad_metric_meta "
                    "(meta_type, meta_key, display_name, definition, formula, threshold, "
                    " threshold_op, table_name, embedding) "
                    "VALUES (:meta_type, :meta_key, :display_name, :definition, :formula, "
                    " :threshold, :threshold_op, :table_name, :embedding)"
                ),
                {
                    "meta_type": doc.meta_type,
                    "meta_key": doc.meta_key,
                    "display_name": doc.display_name,
                    "definition": doc.definition,
                    "formula": doc.formula,
                    "threshold": doc.threshold,
                    "threshold_op": doc.threshold_op,
                    "table_name": doc.table_name,
                    "embedding": json.dumps(vectors[index]) if vectors else None,
                },
            )
    return {
        "docs": len(docs),
        "embedded": bool(vectors),
        "embedding_status": embedder.status,
    }


def _rows_from_db(engine=None) -> list[dict[str, Any]] | None:
    try:
        engine = engine or db.get_read_engine()
        with engine.connect() as conn:
            result = conn.execute(
                text(
                    "SELECT meta_type, meta_key, display_name, definition, formula, "
                    "threshold, threshold_op, table_name, embedding FROM ad_metric_meta"
                )
            )
            return [dict(row._mapping) for row in result]
    except Exception:
        return None


def _parse_embedding(value: Any) -> list[float] | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None
    if isinstance(value, (list, tuple)) and value:
        try:
            return [float(item) for item in value]
        except (TypeError, ValueError):
            return None
    return None


def _cosine(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    norm_left = math.sqrt(sum(a * a for a in left))
    norm_right = math.sqrt(sum(b * b for b in right))
    if norm_left == 0 or norm_right == 0:
        return 0.0
    return dot / (norm_left * norm_right)


def _keyword_score(question: str, doc: MetaDoc) -> float:
    lowered = question.lower()
    score = 0.0
    for alias in doc.aliases:
        alias = (alias or "").lower()
        if alias and alias in lowered:
            score += 3.0 if len(alias) > 1 else 1.0
    if doc.meta_key.lower() in lowered:
        score += 2.0
    if doc.table_name and doc.table_name.lower() in lowered:
        score += 2.0
    # 中文按字符覆盖率补充，避免口语问题与别名不完全一致
    display_chars = {char for char in doc.display_name if "\u4e00" <= char <= "\u9fff"}
    if display_chars:
        hit = sum(1 for char in display_chars if char in question)
        score += hit / len(display_chars)
    return score


def search_meta(
    question: str, top_k: int | None = None, engine=None
) -> tuple[list[str], str]:
    """返回 (格式化后的元信息上下文, 实际检索模式)。

    表结构无条件全量注入（语料很小，Top-K 截断会让 NL2SQL 缺事实表），
    指标文档按分数补足 top_k；DB 与 embedding 任一不可用都能工作。
    """
    settings = get_settings()
    top_k = top_k or settings.meta_top_k

    db_rows = _rows_from_db(engine)
    if db_rows:
        metrics_cfg = load_metrics_config()
        tables_cfg = load_tables_config()
        docs = []
        vectors = []
        for row in db_rows:
            key = row["meta_key"]
            if row["meta_type"] == "table":
                table_cfg = tables_cfg.get(key, {})
                docs.append(
                    MetaDoc(
                        meta_type="table",
                        meta_key=key,
                        display_name=row["display_name"],
                        definition=row.get("definition") or table_cfg.get("description", ""),
                        table_name=row.get("table_name") or key,
                        aliases=[key, row["display_name"], table_cfg.get("display_name", "")],
                        text=_table_text(key, table_cfg)
                        if table_cfg
                        else f"{key}（{row['display_name']}）：{row.get('definition') or ''}。",
                    )
                )
            else:
                metric_cfg = metrics_cfg.get(key, {})
                merged = {**metric_cfg, **{k: v for k, v in row.items() if v is not None}}
                docs.append(
                    MetaDoc(
                        meta_type="metric",
                        meta_key=key,
                        display_name=row["display_name"],
                        definition=row.get("definition") or metric_cfg.get("definition", ""),
                        formula=row.get("formula") or metric_cfg.get("formula", ""),
                        threshold=float(row["threshold"]) if row.get("threshold") is not None else None,
                        threshold_op=row.get("threshold_op") or metric_cfg.get("threshold_op", ""),
                        table_name=row.get("table_name") or metric_cfg.get("table_name", ""),
                        aliases=[key, row["display_name"], *list(metric_cfg.get("aliases", []))],
                        text=_metric_text(key, merged)
                        if metric_cfg
                        else f"{row['display_name']}（{key}）：{row.get('definition') or ''}。",
                    )
                )
            vectors.append(_parse_embedding(row.get("embedding")))
    else:
        docs = load_docs()
        vectors = [None] * len(docs)

    # 先按关键词打分，保证没有 embedding 时也能命中
    scores = [_keyword_score(question, doc) for doc in docs]

    query_vector = embedder.encode([question])
    used_vector = bool(query_vector) and any(vector is not None for vector in vectors)
    if used_vector:
        query = query_vector[0]
        for index, vector in enumerate(vectors):
            if vector is not None:
                scores[index] += _cosine(query, vector) * 6.0

    ranked = sorted(range(len(docs)), key=lambda i: scores[i], reverse=True)
    table_indices = [index for index, doc in enumerate(docs) if doc.meta_type == "table"]
    metric_ranked = [
        index for index in ranked if docs[index].meta_type == "metric" and scores[index] > 0
    ]
    budget = max(0, top_k - len(table_indices))
    selected = [*table_indices, *metric_ranked[:budget]]

    # 指标命中不足时补核心指标，避免上下文缺少口径
    if len(selected) < top_k:
        for index in ranked:
            if index in selected:
                continue
            if docs[index].meta_type == "metric" and docs[index].meta_key in CORE_METRIC_KEYS:
                selected.append(index)
            if len(selected) >= top_k:
                break

    mode = "vector+keyword" if used_vector else "keyword"
    return [docs[index].to_context() for index in selected], mode
