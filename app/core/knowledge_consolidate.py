"""已启用自动知识的 AI 整合：调用大模型合并重复/重叠条目，减少冗余。

分两步：
- preview：把当前已启用的自动知识（auto=True）交给模型，要求输出去重后的知识卡，
  后端做覆盖校验（每条原知识必须且只能归属一条结果，模型漏掉的自动保留），不落盘；
- apply：用户确认后，按方案改写被优化的条目、删除被合并掉的冗余条目，改动前
  先把受影响文件备份到 config/knowledge/_backup/consolidate_<时间>/。

内置静态知识（auto=False）只作为去重参考，永远不会被修改或删除。
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from app.core import knowledge
from app.core.knowledge import KnowledgeDoc
from app.core.llm import extract_json, llm_client, render_prompt

logger = logging.getLogger(__name__)

_NAME_RE = re.compile(r"^auto_[a-z0-9_]{1,64}$")
_MAX_TITLE_CHARS = 24
_MAX_KEYWORDS = 6
_MIN_KEYWORDS = 2
_MAX_BODY_CHARS = 1200
_MIN_BODY_CHARS = 40
_INPUT_BODY_CHARS = 900

_lock = threading.Lock()


class ConsolidateError(Exception):
    """面向用户的整合失败原因（文案可直接展示）。"""


def is_running() -> bool:
    """AI 整合（生成方案/应用方案）是否正在进行。"""
    return _lock.locked()


def _auto_docs(docs: tuple[KnowledgeDoc, ...] | list[KnowledgeDoc]) -> list[KnowledgeDoc]:
    return [doc for doc in docs if doc.auto and _NAME_RE.match(doc.name)]


def _norm_keywords(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    words: list[str] = []
    for item in raw:
        word = " ".join(str(item or "").split()).lower()
        if len(word) >= 2 and word not in words:
            words.append(word)
    return words[:_MAX_KEYWORDS]


def _norm_body(raw: Any) -> str:
    body = str(raw or "").strip()
    if body.startswith("---"):
        body = body[3:].lstrip()
    return body.replace("\r\n", "\n").strip()[:_MAX_BODY_CHARS]


def _norm_title(raw: Any) -> str:
    return " ".join(str(raw or "").split())[:_MAX_TITLE_CHARS]


def _body_key(text: str) -> str:
    return "\n".join(line.strip() for line in text.strip().splitlines() if line.strip())


def _summary(body: str) -> str:
    return " ".join(body.split())[:80]


def _differs(origin: KnowledgeDoc, title: str, keywords: list[str], body: str) -> bool:
    return (
        title != origin.title
        or keywords != list(origin.keywords)
        or _body_key(body) != _body_key(origin.body)
    )


def build_plan(raw_text: str, docs: tuple[KnowledgeDoc, ...] | list[KnowledgeDoc]) -> dict[str, Any]:
    """把模型输出整理成可预览、可应用的整合方案（纯函数，便于测试）。"""
    auto_docs = _auto_docs(docs)
    by_name = {doc.name: doc for doc in auto_docs}
    try:
        parsed = extract_json(raw_text)
    except Exception as exc:  # noqa: BLE001 - 模型输出非法/被截断都归为格式错误
        raise ConsolidateError("模型返回内容无法解析，请重试") from exc
    raw_items = parsed.get("items") if isinstance(parsed, dict) else None
    if not isinstance(raw_items, list):
        raise ConsolidateError("模型返回格式不正确，请重试")

    claimed: set[str] = set()
    out_items: list[dict[str, Any]] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        title = _norm_title(raw.get("title"))
        keywords = _norm_keywords(raw.get("keywords"))
        body = _norm_body(raw.get("body"))
        source_names = [
            str(name).strip()
            for name in (raw.get("source_names") or [])
            if isinstance(name, str)
        ]
        kept = [name for name in dict.fromkeys(source_names) if name in by_name and name not in claimed]
        if not title or len(keywords) < _MIN_KEYWORDS or len(body) < _MIN_BODY_CHARS or not kept:
            continue
        claimed.update(kept)
        origin = by_name[kept[0]]
        changed = len(kept) > 1 or _differs(origin, title, keywords, body)
        out_items.append(
            {
                "name": origin.name,
                "title": title,
                "keywords": keywords,
                "body": body,
                "summary": _summary(body),
                "source_names": kept,
                "from_titles": [by_name[name].title for name in kept],
                "changed": changed,
            }
        )

    # 模型漏掉或输出不合法的条目原样保留，避免整合丢知识
    for doc in auto_docs:
        if doc.name in claimed:
            continue
        out_items.append(
            {
                "name": doc.name,
                "title": doc.title,
                "keywords": list(doc.keywords),
                "body": doc.body,
                "summary": _summary(doc.body),
                "source_names": [doc.name],
                "from_titles": [doc.title],
                "changed": False,
            }
        )

    before = len(auto_docs)
    after = len(out_items)
    merged = sum(1 for item in out_items if len(item["source_names"]) > 1)
    updated = sum(1 for item in out_items if item["changed"] and len(item["source_names"]) == 1)
    unchanged = sum(1 for item in out_items if not item["changed"])
    return {
        "items": out_items,
        "before_count": before,
        "after_count": after,
        "merged_groups": merged,
        "removed_count": before - after,
        "updated_count": updated,
        "unchanged_count": unchanged,
        "changed": any(item["changed"] for item in out_items),
    }


def _format_docs_for_prompt(docs: list[KnowledgeDoc]) -> str:
    blocks = []
    for doc in docs:
        body = doc.body[:_INPUT_BODY_CHARS]
        blocks.append(
            f"### {doc.name}\n标题：{doc.title}\n关键词：{'、'.join(doc.keywords)}\n正文：\n{body}"
        )
    return "\n\n".join(blocks)


def preview(owner: str = "") -> dict[str, Any]:
    """调用大模型生成整合方案（不修改任何文件）。"""
    docs = knowledge.load_knowledge()
    auto_docs = _auto_docs(docs)
    if len(auto_docs) < 2:
        raise ConsolidateError("自动知识不足 2 条，暂无需整合")
    if not llm_client.available:
        raise ConsolidateError("尚未配置可用模型，无法执行 AI 整合")
    if not _lock.acquire(blocking=False):
        raise ConsolidateError("已有 AI 整合任务正在进行，请稍候再试")
    try:
        builtin = [doc for doc in docs if not doc.auto]
        builtin_text = (
            "\n".join(f"- {doc.title}（{'、'.join(doc.keywords)}）" for doc in builtin) or "暂无"
        )
        prompt = render_prompt(
            "consolidate_knowledge",
            builtin_docs=builtin_text,
            auto_docs=_format_docs_for_prompt(auto_docs),
        )
        try:
            raw = llm_client.chat(
                "你是新媒体投放行业知识库维护者，只输出 JSON。",
                prompt,
                json_mode=True,
                temperature=0,
                max_tokens=4500,
            )
        except Exception as exc:  # noqa: BLE001 - 模型调用失败统一转成用户可读提示
            logger.warning("AI 整合知识调用模型失败：%s", exc)
            raise ConsolidateError("AI 整合失败，模型暂时不可用，请稍后重试") from exc
        if owner:
            try:
                from app.core import credits

                credits.bill_ai_usage(
                    owner,
                    getattr(llm_client, "last_usage", None),
                    model_info=getattr(llm_client, "last_call_model", None),
                    note="AI 整合行业知识",
                )
            except Exception as exc:  # noqa: BLE001 - 计费失败不打断整合结果
                logger.warning("AI 整合行业知识计费失败 user=%s：%s", owner, exc)
        plan = build_plan(raw, docs)
        plan["model"] = str((getattr(llm_client, "last_call_model", None) or {}).get("name") or "")
        return plan
    finally:
        _lock.release()


def _validate_apply_item(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ConsolidateError("整合方案格式不正确，请重新执行 AI 整合")
    name = str(raw.get("name") or "").strip()
    source_names = [
        str(item).strip() for item in (raw.get("source_names") or []) if isinstance(item, str)
    ]
    source_names = list(dict.fromkeys(source_names))
    if not _NAME_RE.match(name) or not source_names or source_names[0] != name:
        raise ConsolidateError("整合方案条目标识不合法，请重新执行 AI 整合")
    if any(not _NAME_RE.match(item) for item in source_names):
        raise ConsolidateError("整合方案条目标识不合法，请重新执行 AI 整合")
    title = _norm_title(raw.get("title"))
    keywords = _norm_keywords(raw.get("keywords"))
    body = _norm_body(raw.get("body"))
    if not title or len(keywords) < _MIN_KEYWORDS or len(body) < _MIN_BODY_CHARS:
        raise ConsolidateError("整合方案存在不合法的知识内容，请重新执行 AI 整合")
    return {
        "name": name,
        "title": title,
        "keywords": keywords,
        "body": body,
        "source_names": source_names,
    }


def apply(items: list[dict[str, Any]]) -> dict[str, Any]:
    """应用确认后的整合方案：改写保留条目，删除被合并掉的冗余条目。"""
    if not _lock.acquire(blocking=False):
        raise ConsolidateError("已有 AI 整合任务正在进行，请稍候再试")
    try:
        docs = knowledge.load_knowledge()
        auto_docs = _auto_docs(docs)
        by_name = {doc.name: doc for doc in auto_docs}
        if not auto_docs:
            raise ConsolidateError("暂无可整合的自动知识")

        normalized: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in items or []:
            item = _validate_apply_item(raw)
            for source in item["source_names"]:
                if source not in by_name:
                    raise ConsolidateError("知识库已发生变化，请重新执行 AI 整合")
                if source in seen:
                    raise ConsolidateError("整合方案存在重复条目，请重新执行 AI 整合")
                seen.add(source)
            normalized.append(item)
        if seen != set(by_name):
            raise ConsolidateError("知识库已发生变化，请重新执行 AI 整合")

        base = knowledge.KNOWLEDGE_DIR
        writes: list[tuple[Path, str]] = []
        deletes: list[Path] = []
        updated: list[str] = []
        removed: list[str] = []
        unchanged: list[str] = []
        for item in normalized:
            sources = item["source_names"]
            origin = by_name[sources[0]]
            if len(sources) == 1 and not _differs(origin, item["title"], item["keywords"], item["body"]):
                unchanged.append(origin.name)
                continue
            group = [by_name[name] for name in sources]
            created_at = min(
                (doc.created_at for doc in group if doc.created_at),
                default=datetime.now().isoformat(timespec="seconds"),
            )
            merged_sources = list(
                dict.fromkeys(source for doc in group for source in doc.sources)
            )[:8]
            meta = {
                "name": origin.name,
                "title": item["title"],
                "keywords": list(item["keywords"]),
                "auto": True,
                "created_at": created_at,
                "sources": merged_sources,
            }
            front = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False)
            content = f"---\n{front}---\n\n{item['body']}\n"
            writes.append((base / origin.source, content))
            updated.append(origin.name)
            for extra in sources[1:]:
                deletes.append(base / by_name[extra].source)
                removed.append(extra)

        backup_label = ""
        if writes or deletes:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_dir = base / "_backup" / f"consolidate_{stamp}"
            backup_dir.mkdir(parents=True, exist_ok=True)
            for path in [path for path, _ in writes] + deletes:
                if path.exists():
                    shutil.copy2(path, backup_dir / path.name)
            backup_label = f"_backup/{backup_dir.name}"
            for path, content in writes:
                path.write_text(content, encoding="utf-8")
            for path in deletes:
                if path.exists():
                    path.unlink()
            knowledge.reload_knowledge()

        logger.info(
            "AI 整合行业知识完成：%d → %d 条，删除 %s，更新 %s，备份 %s",
            len(auto_docs),
            len(auto_docs) - len(removed),
            json.dumps(removed, ensure_ascii=False),
            json.dumps(updated, ensure_ascii=False),
            backup_label or "无",
        )
        return {
            "ok": True,
            "before_count": len(auto_docs),
            "after_count": len(auto_docs) - len(removed),
            "removed": removed,
            "updated": updated,
            "unchanged": unchanged,
            "backup": backup_label,
        }
    finally:
        _lock.release()
