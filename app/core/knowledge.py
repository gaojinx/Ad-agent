"""行业知识库：config/knowledge/*.md，关键词路由，注入报告阶段。

与技能库（查询套路）互补：这里放"解读数据用的行业知识"——基准区间、
诊断归因、营销日历。只做轻量关键词路由（语料小，向量检索是负优化），
选中后以 [行业参考] 段进入 gen_report 提示词，不进 gen_sql（避免干扰取数）。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from app.config import get_settings

logger = logging.getLogger(__name__)

KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent.parent / "config" / "knowledge"
# 自动学习先写入待审核区，审核通过后才进入正式知识库，避免模型结论直接生效
PENDING_DIR = KNOWLEDGE_DIR / "_pending"
_AUTO_NAME_RE = re.compile(r"^auto_[a-z0-9_]{1,64}$")
# 报告阶段的参考段上限：控制 gen_report 提示词体积（延迟敏感）
MAX_SECTION_CHARS = 900


@dataclass(frozen=True)
class KnowledgeDoc:
    name: str
    title: str
    keywords: tuple[str, ...]
    body: str
    source: str
    auto: bool = False
    created_at: str = ""
    sources: tuple[str, ...] = ()


def _parse(path: Path) -> KnowledgeDoc | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("读取知识文件失败 %s: %s", path, exc)
        return None
    if not raw.lstrip().startswith("---"):
        logger.warning("知识文件缺少 front matter：%s", path)
        return None
    parts = raw.split("---", 2)
    if len(parts) < 3:
        return None
    try:
        meta = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        return None
    if not isinstance(meta, dict):
        return None
    name = str(meta.get("name") or path.stem).strip()
    keywords = tuple(
        str(item).strip().lower() for item in (meta.get("keywords") or []) if str(item).strip()
    )
    if not name or not keywords:
        logger.warning("知识缺少 name/keywords，已跳过：%s", path)
        return None
    return KnowledgeDoc(
        name=name,
        title=str(meta.get("title") or name),
        keywords=keywords,
        body=parts[2].strip(),
        source=path.name,
        auto=bool(meta.get("auto")),
        created_at=str(meta.get("created_at") or ""),
        sources=tuple(str(item) for item in (meta.get("sources") or []) if str(item).strip()),
    )


@lru_cache(maxsize=1)
def load_knowledge() -> tuple[KnowledgeDoc, ...]:
    if not KNOWLEDGE_DIR.exists():
        return ()
    docs = [
        doc
        for path in sorted(KNOWLEDGE_DIR.glob("*.md"))
        if (doc := _parse(path)) is not None
    ]
    return tuple(docs)


def reload_knowledge() -> None:
    load_knowledge.cache_clear()


def list_pending() -> tuple[KnowledgeDoc, ...]:
    """自动学习生成、尚未审核的知识；不参与 select_knowledge。"""
    if not PENDING_DIR.exists():
        return ()
    docs = [
        doc
        for path in sorted(PENDING_DIR.glob("auto_*.md"))
        if (doc := _parse(path)) is not None
    ]
    return tuple(docs)


def _pending_path(name: str) -> Path:
    if not _AUTO_NAME_RE.match(name):
        raise ValueError("知识条目名称不合法")
    return PENDING_DIR / f"{name}.md"


def approve_pending(name: str) -> KnowledgeDoc:
    """把待审核条目移入正式知识库；同名正式条目存在时拒绝覆盖。"""
    source = _pending_path(name)
    if not source.exists():
        raise FileNotFoundError("待审核知识不存在")
    target = KNOWLEDGE_DIR / source.name
    if target.exists():
        raise FileExistsError("同名知识已存在")
    KNOWLEDGE_DIR.mkdir(parents=True, exist_ok=True)
    source.replace(target)
    reload_knowledge()
    doc = _parse(target)
    if doc is None:
        raise ValueError("知识文件格式不合法")
    return doc


def delete_pending(name: str) -> None:
    path = _pending_path(name)
    if not path.exists():
        raise FileNotFoundError("待审核知识不存在")
    path.unlink()


def write_auto(
    *,
    name: str,
    title: str,
    keywords: list[str] | tuple[str, ...],
    body: str,
    sources: list[str] | tuple[str, ...] = (),
    created_at: str = "",
    learned_by: str = "",
) -> KnowledgeDoc:
    """写入一条已启用的自动知识并立即刷新内存索引（供外部 AI 学习直接反馈到问答）。"""
    normalized = name.strip().lower()
    if not normalized.startswith("auto_"):
        normalized = f"auto_{normalized}"
    if not _AUTO_NAME_RE.match(normalized):
        raise ValueError("知识条目名称不合法")
    target = KNOWLEDGE_DIR / f"{normalized}.md"
    if target.exists() or any(doc.name == normalized for doc in list_pending()):
        raise FileExistsError("同名知识已存在")
    cleaned_title = " ".join(str(title or "").split())[:32]
    cleaned_keywords = [
        str(item).strip().lower() for item in keywords if str(item).strip()
    ]
    cleaned_body = str(body or "").strip()
    if not cleaned_title or not cleaned_keywords or len(cleaned_body) < 40:
        raise ValueError("知识条目缺少标题/关键词/正文")
    meta: dict[str, Any] = {
        "name": normalized,
        "title": cleaned_title,
        "keywords": list(dict.fromkeys(cleaned_keywords)),
        "auto": True,
        "created_at": created_at or datetime.now().isoformat(timespec="seconds"),
        "sources": [str(item).strip() for item in sources if str(item).strip()][:5],
    }
    if learned_by:
        meta["learned_by"] = learned_by
    front = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False)
    KNOWLEDGE_DIR.mkdir(parents=True, exist_ok=True)
    # 原子写入：读取方（reload/_parse）不会看到半个文件；与删除/整合并发时也不会互相截断
    import os

    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    tmp.write_text(f"---\n{front}---\n\n{cleaned_body}\n", encoding="utf-8")
    os.replace(tmp, target)
    reload_knowledge()
    doc = _parse(target)
    if doc is None:
        target.unlink(missing_ok=True)
        reload_knowledge()
        raise ValueError("知识文件格式不合法")
    return doc


def refs(docs: list[KnowledgeDoc] | tuple[KnowledgeDoc, ...]) -> list[dict[str, Any]]:
    """本轮回答引用的知识摘要，随响应返回前端展示。"""
    return [
        {"name": doc.name, "title": doc.title, "auto": bool(doc.auto)}
        for doc in docs
    ]


def delete_auto(name: str) -> None:
    """删除已启用的自动知识；静态知识不允许通过此接口删除。"""
    if not _AUTO_NAME_RE.match(name):
        raise ValueError("只能删除自动学习的知识")
    matched = next((doc for doc in load_knowledge() if doc.name == name and doc.auto), None)
    if matched is None:
        raise FileNotFoundError("自动知识不存在")
    path = KNOWLEDGE_DIR / matched.source
    path.unlink()
    reload_knowledge()


def _keyword_score(text: str, keyword: str) -> int:
    word = keyword.strip().lower()
    if not word:
        return 0
    if word in text:
        return len(word) * 2
    # 长关键词允许按两个不同二元片段部分命中（如问「投放有什么新规」命中「投放+新规」），
    # 单个片段命中不计分，避免只沾到一个通用词就误召回。
    if len(word) >= 4:
        grams = {word[index : index + 2] for index in range(len(word) - 1)}
        hits = sum(1 for gram in grams if gram in text)
        if hits >= 2:
            return hits
    return 0


def select_knowledge(question: str, top_k: int | None = None) -> list[KnowledgeDoc]:
    """按问句关键词命中计分（越长越具体权重越高；同分时优先新学习的自动知识）。"""
    settings = get_settings()
    if not settings.knowledge_enabled:
        return []
    text = (question or "").lower()
    if not text:
        return []
    scored: list[tuple[int, KnowledgeDoc]] = []
    for doc in load_knowledge():
        score = sum(_keyword_score(text, word) for word in doc.keywords)
        if score > 0:
            scored.append((score, doc))
    scored.sort(key=lambda item: (-item[0], 0 if item[1].auto else 1, item[1].name))
    return [doc for _, doc in scored[: (top_k or settings.knowledge_top_k)]]


def format_knowledge(docs: list[KnowledgeDoc]) -> str:
    """拼成提示词段落，总长受限，超出时截断保留靠前的文档。"""
    if not docs:
        return "无"
    sections: list[str] = []
    used = 0
    for doc in docs:
        tag = "（自动学习）" if doc.auto else ""
        block = f"【{doc.title}】{tag}\n{doc.body}"
        if used + len(block) > MAX_SECTION_CHARS and sections:
            break
        sections.append(block)
        used += len(block)
    text = "\n\n".join(sections)
    return text[:MAX_SECTION_CHARS]
