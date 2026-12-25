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

from app.config import get_settings, update_runtime_settings

logger = logging.getLogger(__name__)

KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent.parent / "config" / "knowledge"
# 自动学习先写入待审核区，审核通过后才进入正式知识库，避免模型结论直接生效
PENDING_DIR = KNOWLEDGE_DIR / "_pending"
# 自动知识版本归档（M11 回滚）：删除 / 变更前的原文留档，可查看列表并回滚
VERSIONS_DIR = KNOWLEDGE_DIR.parent / "knowledge_versions"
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
    """本轮回答引用的知识摘要，随响应返回前端展示（含来源与创建时间/版本，M11）。"""
    return [
        {
            "name": doc.name,
            "title": doc.title,
            "auto": bool(doc.auto),
            "sources": list(doc.sources),
            "created_at": doc.created_at,
            "version": doc.created_at or doc.name,
        }
        for doc in docs
    ]


def _archive_auto_doc(name: str, raw: str) -> None:
    """归档自动知识原文（M11 回滚）：在同名版本目录写入带时间戳的快照。"""
    if not _AUTO_NAME_RE.match(name) or not raw.strip():
        return
    folder = VERSIONS_DIR / name
    try:
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        (folder / f"{stamp}.md").write_text(raw, encoding="utf-8")
        # 单条最多保留 20 个版本
        files = sorted(folder.glob("*.md"))
        for old in files[:-20]:
            old.unlink(missing_ok=True)
    except OSError as exc:  # 归档失败不阻断删除
        logger.warning("归档自动知识版本失败 %s：%s", name, exc)


def list_auto_versions(name: str) -> list[dict[str, Any]]:
    """自动知识的历史版本（最新在前）；静态知识返回空列表。"""
    clean = str(name or "").strip()
    if not _AUTO_NAME_RE.match(clean):
        return []
    folder = VERSIONS_DIR / clean
    if not folder.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for path in sorted(folder.glob("*.md"), reverse=True):
        try:
            stat = path.stat()
            raw = path.read_text(encoding="utf-8")
        except OSError:
            continue
        items.append(
            {
                "version": path.stem,
                "size": stat.st_size,
                "created_at": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                "preview": " ".join(raw.split())[:160],
            }
        )
    return items


def restore_auto_version(name: str, version: str) -> KnowledgeDoc:
    """回滚自动知识到指定历史版本（M11）：当前内容先归档，再写回目标版本。"""
    clean = str(name or "").strip()
    if not _AUTO_NAME_RE.match(clean):
        raise ValueError("只能回滚自动学习的知识")
    if not re.match(r"^[0-9_]+$", str(version or "")):
        raise ValueError("版本号格式不正确")
    source = VERSIONS_DIR / clean / f"{version}.md"
    if not source.is_file():
        raise FileNotFoundError("历史版本不存在")
    target = KNOWLEDGE_DIR / f"{clean}.md"
    if target.is_file():
        try:
            _archive_auto_doc(clean, target.read_text(encoding="utf-8"))
        except OSError:
            pass
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    reload_knowledge()
    doc = next((item for item in load_knowledge() if item.name == clean), None)
    if doc is None:
        raise ValueError("回滚后的知识文件格式不合法")
    return doc


def delete_auto(name: str) -> None:
    """删除已启用的自动知识；静态知识不允许通过此接口删除。删除前归档，可回滚。"""
    if not _AUTO_NAME_RE.match(name):
        raise ValueError("只能删除自动学习的知识")
    matched = next((doc for doc in load_knowledge() if doc.name == name and doc.auto), None)
    if matched is None:
        raise FileNotFoundError("自动知识不存在")
    path = KNOWLEDGE_DIR / matched.source
    try:
        _archive_auto_doc(name, path.read_text(encoding="utf-8"))
    except OSError:
        pass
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


def disabled_names() -> set[str]:
    """被停用的知识条目名（M11：停用后保留在库中但不参与引用）。"""
    try:
        return {str(item) for item in (get_settings().disabled_knowledge or [])}
    except Exception:  # pragma: no cover - 配置异常时视为全部启用
        return set()


def set_enabled(name: str, enabled: bool) -> KnowledgeDoc:
    """启用 / 停用一条自动知识（知识库页开关）；静态行业知识不允许停用。"""
    clean = str(name or "").strip()
    doc = next((item for item in load_knowledge() if item.name == clean), None)
    if doc is None:
        raise FileNotFoundError("知识条目不存在")
    if not doc.auto:
        raise ValueError("内置知识不允许停用")
    disabled = disabled_names()
    if enabled:
        disabled.discard(clean)
    else:
        disabled.add(clean)
    update_runtime_settings({"disabled_knowledge": sorted(disabled)})
    return doc


def select_knowledge(question: str, top_k: int | None = None) -> list[KnowledgeDoc]:
    """按问句关键词命中计分（越长越具体权重越高；同分时优先新学习的自动知识）。"""
    settings = get_settings()
    if not settings.knowledge_enabled:
        return []
    text = (question or "").lower()
    if not text:
        return []
    disabled = disabled_names()
    scored: list[tuple[int, KnowledgeDoc]] = []
    for doc in load_knowledge():
        if doc.name in disabled:
            continue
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
