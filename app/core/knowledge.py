"""行业知识库：config/knowledge/*.md，关键词路由，注入报告阶段。

与技能库（查询套路）互补：这里放"解读数据用的行业知识"——基准区间、
诊断归因、营销日历。只做轻量关键词路由（语料小，向量检索是负优化），
选中后以 [行业参考] 段进入 gen_report 提示词，不进 gen_sql（避免干扰取数）。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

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


def select_knowledge(question: str, top_k: int | None = None) -> list[KnowledgeDoc]:
    """按问句关键词命中计分（越长越具体权重越高），取前 top_k。"""
    settings = get_settings()
    if not settings.knowledge_enabled:
        return []
    text = (question or "").lower()
    if not text:
        return []
    scored: list[tuple[int, KnowledgeDoc]] = []
    for doc in load_knowledge():
        score = sum(len(word) for word in doc.keywords if word in text)
        if score > 0:
            scored.append((score, doc))
    scored.sort(key=lambda item: (-item[0], item[1].name))
    return [doc for _, doc in scored[: (top_k or settings.knowledge_top_k)]]


def format_knowledge(docs: list[KnowledgeDoc]) -> str:
    """拼成提示词段落，总长受限，超出时截断保留靠前的文档。"""
    if not docs:
        return "无"
    sections: list[str] = []
    used = 0
    for doc in docs:
        block = f"【{doc.title}】\n{doc.body}"
        if used + len(block) > MAX_SECTION_CHARS and sections:
            break
        sections.append(block)
        used += len(block)
    text = "\n\n".join(sections)
    return text[:MAX_SECTION_CHARS]
