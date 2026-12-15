"""表结构与指标口径元信息：yaml 加载、入库向量化、检索。

元信息量只有几十条，不引入独立向量库：MySQL 存 JSON 向量，numpy 做余弦相似度；
向量化优先 sentence-transformers，模型不可用时使用内置字符 n-gram 哈希向量，
不会退化成纯关键词检索。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import math
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import yaml
from sqlalchemy import text

from app.config import get_settings
from app.core import db

logger = logging.getLogger(__name__)

# 兜底检索时优先补充的核心指标
CORE_METRIC_KEYS = ("cost", "leads", "cpl", "ctr", "cvr", "roi")
# 向量维度不一致的提示只打印一次，避免刷日志
_dim_warning_emitted = False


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
    imported_at: str = ""
    source_file: str = ""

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


@lru_cache
def load_column_meta_config() -> dict[str, dict[str, Any]]:
    path = get_settings().config_dir / "column_meta.yaml"
    try:
        with path.open("r", encoding="utf-8") as file:
            data = yaml.safe_load(file) or {}
    except OSError:
        return {}
    return data.get("columns", {}) or {}


def build_column_meta(columns: list[str]) -> list[dict[str, Any]]:
    """按「指标口径优先 → 非指标列 yaml → 兜底原样」生成前端列头元数据。"""
    metrics = load_metrics_config()
    tables_meta = load_column_meta_config()
    items: list[dict[str, Any]] = []
    for column in columns:
        key = str(column).lower()
        metric = metrics.get(key)
        if metric:
            unit = metric.get("unit", "")
            if unit == "%":
                col_type, precision = "percent", 2
            elif unit == "元":
                col_type, precision = "currency", 2
            else:
                col_type, precision = "number", 2 if key == "roi" else 0
            items.append(
                {
                    "key": key,
                    "label": metric.get("display_name", key),
                    "type": col_type,
                    "precision": precision,
                }
            )
        elif key in tables_meta:
            items.append({"key": key, **tables_meta[key]})
        else:
            items.append({"key": key, "label": key, "type": "string"})
    return items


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


def _format_import_time(value: Any) -> str:
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d %H:%M")
    return str(value or "")


# 导入表 display_name 里常见的通用词，不能拿来做表匹配，否则“数据/投放”会误命中所有表。
_IMPORT_MATCH_STOPWORDS = {
    "数据",
    "历史",
    "投放",
    "仪表盘",
    "仪表",
    "报表",
    "明细",
    "数据表",
    "统计",
    "记录",
    "导入",
    "文件",
    "周报",
    "情况",
}


def _import_match_tokens(
    display_name: str, table_name: str = "", source_file: str = ""
) -> set[str]:
    """从导入表名称里提取可用于问题匹配的词（中文 2-4 字片段 + 英文标识）。"""
    labels = [display_name or "", table_name or "", source_file or ""]
    tokens: set[str] = set()
    for label in labels:
        stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", str(label))
        for chunk in re.findall(r"[\u4e00-\u9fff]+|[A-Za-z][A-Za-z0-9_]*|\d{4,}", stem):
            lowered = chunk.lower()
            if len(chunk) >= 2 and lowered not in _IMPORT_MATCH_STOPWORDS:
                tokens.add(lowered)
            if re.fullmatch(r"[\u4e00-\u9fff]+", chunk):
                for size in (2, 3, 4):
                    for start in range(0, max(0, len(chunk) - size + 1)):
                        gram = chunk[start : start + size]
                        if gram not in _IMPORT_MATCH_STOPWORDS:
                            tokens.add(gram)
    return tokens


def question_matches_table(
    question: str, display_name: str, table_name: str = "", source_file: str = ""
) -> bool:
    """问题中是否出现了这张导入表的品牌/文件名特征，例如“巨量”“三连”。"""
    text = (question or "").lower()
    if not text:
        return False
    return any(token in text for token in _import_match_tokens(display_name, table_name, source_file))


def preferred_imported_table(question: str, engine=None) -> dict[str, Any] | None:
    """优先返回问题名称匹配的导入表；没有匹配时回退最新导入表。"""
    try:
        engine = engine or db.get_read_engine()
        with engine.connect() as conn:
            rows = [
                dict(row._mapping)
                for row in conn.execute(
                    text(
                        "SELECT table_name, display_name, source_file, created_at "
                        "FROM imported_table ORDER BY created_at DESC"
                    )
                )
            ]
    except Exception:
        return None
    if not rows:
        return None
    matched = [
        row
        for row in rows
        if question_matches_table(
            question,
            str(row.get("display_name") or ""),
            str(row.get("table_name") or ""),
            str(row.get("source_file") or ""),
        )
    ]
    return (matched or rows)[0]


def _imported_table_context(rows: list[dict[str, Any]], question: str = "") -> str:
    """把用户导入表按时间倒序列出，明确告诉模型默认该用哪张表。"""
    imported = [row for row in rows if row.get("imported_at")]
    if not imported:
        return ""
    imported.sort(key=lambda row: str(row.get("imported_at") or ""), reverse=True)
    matched = [
        row
        for row in imported
        if question_matches_table(
            question,
            str(row.get("imported_display_name") or row.get("display_name") or ""),
            str(row.get("table_name") or row.get("meta_key") or ""),
            str(row.get("source_file") or ""),
        )
    ]
    latest = imported[0]
    target = matched[0] if matched else latest
    target_table = target.get("table_name") or target.get("meta_key") or ""
    target_display = target.get("imported_display_name") or target.get("display_name") or target_table
    lines = ["[用户导入表（按导入时间倒序）]"]
    for index, row in enumerate(imported[:8], start=1):
        table_name = row.get("table_name") or row.get("meta_key") or ""
        display_name = row.get("imported_display_name") or row.get("display_name") or table_name
        row_count = row.get("imported_row_count")
        source = row.get("source_file") or "手工导入"
        marker = "  ← 与问题匹配" if row is target and matched else ""
        if not marker and index == 1:
            marker = "  ← 最新导入"
        lines.append(
            f"{index}. {table_name}（{display_name}）："
            f"{row_count if row_count is not None else '?'} 行，"
            f"导入时间 {_format_import_time(row.get('imported_at'))}，来源 {source}{marker}"
        )
    if _is_overview_question(question):
        if matched:
            lines.append(
                f"问题与导入表 {target_table}（{target_display}）名称匹配，必须查询该表，"
                "并按账号/计划/日期等对象聚合核心指标；不能返回全量逐行原始明细，"
                "也不能只取前几个对象就冒充全量结论。"
                "不要用最新导入表或其他旧表替代这张匹配表。"
            )
        else:
            lines.append(
                f"本轮是「数据概况」类泛问，问题没有匹配到具体导入表，"
                f"优先查询最新导入表 {target_table}；"
                "并按账号/计划/日期等对象聚合核心指标；不能返回全量逐行原始明细，"
                "也不能只取前几个对象就冒充全量结论。"
            )
    else:
        lines.append(
            "选择规则：问题中出现的品牌/表名（如“巨量”“三连”）如果匹配某张导入表，"
            "优先使用匹配表；没有匹配时再使用最新导入表。"
            "用户显式引用的数据表优先；只有明确写出其他表完整名称时才切换。"
        )
    return "\n".join(lines)


def _is_overview_question(question: str) -> bool:
    text = (question or "").strip()
    return any(
        token in text
        for token in (
            "数据情况",
            "整体情况",
            "数据概况",
            "概况",
            "数据怎么样",
            "情况怎么样",
            "数据源导入",
            "刚导入",
            "我导入",
            "导入的",
            "这份数据",
            "这批数据",
        )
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


_HASH_DIM = 384
_LATIN_TOKEN_RE = re.compile(r"[a-z][a-z0-9_]*|\d+(?:\.\d+)?")


def _hash_text_vector(text: str) -> list[float]:
    """不依赖第三方模型的字符 n-gram 哈希向量。

    Python 3.15 暂无 torch/sentence-transformers 轮子时使用：中文按单字 +
    相邻二元组、英文按词切分，带符号哈希到固定维度后做次线性 TF 与 L2 归一化。
    使用 blake2b 保证确定性和跨进程一致性，入库向量与查询向量可直接比较。
    """
    lowered = (text or "").lower()
    chinese = [char for char in lowered if "\u4e00" <= char <= "\u9fff"]
    tokens: list[str] = [*chinese, *(left + right for left, right in zip(chinese, chinese[1:]))]
    tokens.extend(_LATIN_TOKEN_RE.findall(lowered))
    if not tokens:
        return [0.0] * _HASH_DIM

    counts: dict[int, float] = {}
    for token in tokens:
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "big")
        index = value % _HASH_DIM
        sign = 1.0 if (value >> 63) & 1 else -1.0
        counts[index] = counts.get(index, 0.0) + sign

    vector = [0.0] * _HASH_DIM
    for index, value in counts.items():
        if value:
            vector[index] = math.copysign(math.log1p(abs(value)), value)
    norm = math.sqrt(sum(item * item for item in vector))
    return [item / norm for item in vector] if norm else vector


class Embedder:
    """向量化优先级：远程 embedding API > sentence-transformers > 内置哈希向量。"""

    def __init__(self) -> None:
        self._client: Any = None
        self._model: Any = None
        self._api_failed = False
        # 启动时先判断依赖是否可用，健康检查可立即显示真实模式
        try:
            self._local_missing = importlib.util.find_spec("sentence_transformers") is None
        except Exception:
            self._local_missing = True

    def reset(self) -> None:
        """运行时切换 embedding 配置后释放旧客户端与模型。"""
        self._client = None
        self._model = None
        self._api_failed = False

    def _api_configured(self) -> bool:
        settings = get_settings()
        return bool(
            settings.embedding_api_base_url
            and settings.embedding_api_key
            and settings.embedding_api_model
        )

    @property
    def status(self) -> str:
        settings = get_settings()
        if not settings.embedding_enabled:
            return "disabled"
        if self._api_configured() and not self._api_failed:
            return "api"
        if self._model is not None:
            return "ready"
        return "hashing" if self._local_missing else "lazy"

    def _get_api_client(self) -> Any:
        if self._client is None:
            from openai import OpenAI

            settings = get_settings()
            self._client = OpenAI(
                base_url=settings.embedding_api_base_url,
                api_key=settings.embedding_api_key,
                timeout=settings.embedding_api_timeout_sec,
                max_retries=0,
            )
        return self._client

    def _encode_api(self, texts: list[str]) -> list[list[float]]:
        settings = get_settings()
        response = self._get_api_client().embeddings.create(
            model=settings.embedding_api_model, input=texts
        )
        # 部分网关不保证返回顺序，按 index 还原
        data = sorted(response.data, key=lambda item: item.index)
        return [[float(value) for value in item.embedding] for item in data]

    def encode(self, texts: list[str]) -> list[list[float]] | None:
        settings = get_settings()
        if not settings.embedding_enabled:
            return None

        if self._api_configured() and not self._api_failed:
            try:
                vectors = self._encode_api(texts)
                if len(vectors) == len(texts):
                    return vectors
                logger.warning("embedding API 返回数量不匹配，降级本地向量")
            except Exception as exc:
                self._api_failed = True
                logger.warning("embedding API 不可用，降级本地向量：%s", exc)

        if self._model is None and not self._local_missing:
            try:
                from sentence_transformers import SentenceTransformer

                # 模型已缓存在本地：禁用 HF Hub 在线检查，
                # 避免网络抖动时的重试把首个请求拖慢数十秒
                os.environ.setdefault("HF_HUB_OFFLINE", "1")
                self._model = SentenceTransformer(settings.embedding_model)
            except Exception:
                # 没有 torch/模型权重时改用内置哈希向量，不阻断检索
                self._local_missing = True
        if self._model is not None:
            try:
                vectors = self._model.encode(texts, normalize_embeddings=True)
                return [vector.tolist() for vector in vectors]
            except Exception:
                self._model = None
                self._local_missing = True
        return [_hash_text_vector(text) for text in texts]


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
            rows = [dict(row._mapping) for row in result]
            # 导入表补上导入时间和来源，供检索时区分“用户最新导入”和旧表。
            # 老库/测试库可能还没有 imported_table，失败时保留基础元信息即可。
            try:
                imported = conn.execute(
                    text(
                        "SELECT table_name, display_name AS imported_display_name, "
                        "source_file, row_count AS imported_row_count, created_at AS imported_at "
                        "FROM imported_table"
                    )
                ).mappings()
                imported_by_table = {str(row["table_name"]).lower(): dict(row) for row in imported}
                for row in rows:
                    key = str(row.get("table_name") or row.get("meta_key") or "").lower()
                    extra = imported_by_table.get(key)
                    if extra:
                        row.update(extra)
            except Exception:
                pass
            return rows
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
    global _dim_warning_emitted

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
                table_text = (
                    _table_text(key, table_cfg)
                    if table_cfg
                    else f"{key}（{row['display_name']}）：{row.get('definition') or ''}。"
                )
                if row.get("imported_at"):
                    table_text += (
                        f"（用户导入表，导入时间 {_format_import_time(row['imported_at'])}，"
                        f"来源 {row.get('source_file') or '手工导入'}，"
                        f"共 {row.get('imported_row_count', '?')} 行）"
                    )
                docs.append(
                    MetaDoc(
                        meta_type="table",
                        meta_key=key,
                        display_name=row["display_name"],
                        definition=row.get("definition") or table_cfg.get("description", ""),
                        table_name=row.get("table_name") or key,
                        aliases=[key, row["display_name"], table_cfg.get("display_name", "")],
                        text=table_text,
                        imported_at=_format_import_time(row["imported_at"])
                        if row.get("imported_at")
                        else "",
                        source_file=str(row.get("source_file") or ""),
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
    used_vector = False
    if query_vector:
        query = query_vector[0]
        matched = 0
        for index, vector in enumerate(vectors):
            # 维度不一致说明库里是旧模型向量，跳过而不是按 0 分计入
            if vector is not None and len(vector) == len(query):
                scores[index] += _cosine(query, vector) * 6.0
                matched += 1
        used_vector = matched > 0
        if not matched and any(vector is not None for vector in vectors):
            if not _dim_warning_emitted:
                _dim_warning_emitted = True
                logger.warning(
                    "库中向量维度与当前 embedding 不一致，请运行 python scripts/build_meta.py 重建"
                )

    ranked = sorted(range(len(docs)), key=lambda i: scores[i], reverse=True)
    table_indices = [index for index, doc in enumerate(docs) if doc.meta_type == "table"]
    if _is_overview_question(question):
        imported_tables = [
            (index, docs[index])
            for index in table_indices
            if docs[index].imported_at
        ]
        if imported_tables:
            matched_tables = [
                (index, doc)
                for index, doc in imported_tables
                if question_matches_table(
                    question, doc.display_name, doc.table_name, doc.source_file
                )
            ]
            target_index, _target_doc = max(
                matched_tables or imported_tables,
                key=lambda item: item[1].imported_at,
            )
            table_indices = [
                index
                for index in table_indices
                if index == target_index
                or not docs[index].imported_at
                or docs[index].display_name in question
                or docs[index].table_name in question
            ]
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
    context = [docs[index].to_context() for index in selected]
    import_context = _imported_table_context(db_rows, question) if db_rows else ""
    if import_context:
        context.insert(0, import_context)
    return context, mode
