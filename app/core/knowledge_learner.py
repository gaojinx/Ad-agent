"""从成功对话中提炼可复用的新媒体行业知识。

与技能学习（取数套路）不同，这里沉淀的是报告阶段可引用的行业知识：
平台机制、指标基准、归因顺序、优化动作等。为了避免把单账户结论写成行业规律，
只用「有效 SQL + 有数据结果」的回答，并让模型先判断是否真的可迁移。
生成结果先进入 config/knowledge/_pending，人工审核通过后才生效。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from app.config import get_settings
from app.core.knowledge import KNOWLEDGE_DIR, PENDING_DIR, list_pending, load_knowledge
from app.core.llm import extract_json_any, llm_client, render_prompt

logger = logging.getLogger(__name__)

MAX_AUTO_KNOWLEDGE = 20
MIN_INTERVAL_SEC = 600
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,39}$")
_INDUSTRY_TERMS = (
    "投放", "投流", "广告", "计划", "素材", "创意", "定向", "人群", "渠道",
    "消耗", "预算", "成本", "线索", "转化", "点击", "曝光", "成交", "roi",
    "cpl", "ctr", "cvr", "cpm", "抖音", "快手", "小红书", "巨量", "千川",
)

_lock = threading.Lock()
_last_run = 0.0
_seen_questions: set[str] = set()


@dataclass(frozen=True)
class LearnedKnowledge:
    name: str
    title: str
    keywords: tuple[str, ...]
    body: str
    question: str


def _auto_knowledge_count() -> int:
    approved = len(list(KNOWLEDGE_DIR.glob("auto_*.md")))
    pending = len(list(PENDING_DIR.glob("auto_*.md"))) if PENDING_DIR.exists() else 0
    return approved + pending


def _summary(rows: list[dict[str, Any]]) -> str:
    try:
        return json.dumps(rows[:5], ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(rows[:5])


def _build_knowledge(insight: dict[str, Any], question: str) -> LearnedKnowledge | None:
    if not insight.get("should_learn"):
        return None

    name = str(insight.get("name", "")).strip().lower()
    if name.startswith("auto_"):
        name = name[5:]
    if not _NAME_RE.match(name):
        return None
    existing = (*load_knowledge(), *list_pending())
    if any(doc.name == name for doc in existing):
        return None

    keywords = tuple(
        dict.fromkeys(
            str(item).strip().lower()
            for item in (insight.get("keywords") or [])
            if str(item).strip()
        )
    )[:6]
    if len(keywords) < 3 or any(len(word) < 2 for word in keywords):
        return None

    # 与已有文档关键词高度重合时视为重复，避免知识库被同义条目淹没。
    for doc in existing:
        if len(set(keywords) & set(doc.keywords)) >= 3:
            return None

    body = str(insight.get("body") or "").strip()
    if body.startswith("---"):
        body = body[3:].lstrip()
    if len(body) < 80:
        return None
    body = body[:1200]
    title = " ".join(str(insight.get("title") or name).split())[:20]
    return LearnedKnowledge(
        name=name,
        title=title or name,
        keywords=keywords,
        body=body,
        question=question,
    )


def _write_knowledge(item: LearnedKnowledge, root: Path | None = None) -> Path:
    base = root or PENDING_DIR
    base.mkdir(parents=True, exist_ok=True)
    path = base / f"auto_{item.name}.md"
    meta = {
        "name": f"auto_{item.name}",
        "title": item.title,
        "keywords": list(item.keywords),
        "auto": True,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "sources": [item.question[:120]],
    }
    front = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False)
    path.write_text(f"---\n{front}---\n\n{item.body}\n", encoding="utf-8")
    return path


def _learn(
    question: str,
    report: str,
    rows: list[dict[str, Any]],
    user_id: str = "",
) -> None:
    global _last_run
    if _auto_knowledge_count() >= MAX_AUTO_KNOWLEDGE:
        return

    with _lock:
        now = time.time()
        if now - _last_run < MIN_INTERVAL_SEC:
            return
        _last_run = now

    owner = (user_id or "").strip()
    if owner:
        try:
            from app.core import credits

            credits.ensure_can_use(owner)
        except Exception as exc:  # noqa: BLE001 - 余额不足/记账不可用时跳过后台学习，不调用模型
            logger.info("跳过自动学习行业知识：用户 %s 当前不可用 AI 额度（%s）", owner, exc)
            return

    try:
        existing = "\n".join(
            f"- {doc.name}：{doc.title}（{'、'.join(doc.keywords)}）"
            for doc in load_knowledge()
        )
        raw = llm_client.chat(
            "你是新媒体投放行业知识库维护者，只输出 JSON。",
            render_prompt(
                "learn_knowledge",
                existing=existing or "暂无",
                question=question,
                summary=_summary(rows),
                report=report[:1800],
            ),
            json_mode=True,
            temperature=0,
            max_tokens=1200,
        )
        if owner:
            try:
                from app.core import credits

                credits.bill_ai_usage(
                    owner,
                    getattr(llm_client, "last_usage", None),
                    model_info=getattr(llm_client, "last_call_model", None),
                    note="后台自动沉淀行业知识",
                )
            except Exception as exc:  # noqa: BLE001 - 计费失败不打断知识沉淀
                logger.warning("后台自动沉淀行业知识计费失败 user=%s：%s", owner, exc)
        item = _build_knowledge(extract_json_any(raw), question)
        if item is None:
            return
        path = _write_knowledge(item)
        logger.info("已从对话学习行业知识，待审核 %s（%s）", item.name, path)
    except Exception as exc:  # 学习失败不影响主流程
        logger.warning("自动学习行业知识失败：%s", exc)


def schedule_learn(
    *,
    question: str,
    sql: str,
    report: str,
    rows: list[dict[str, Any]],
    user_id: str = "",
) -> None:
    """按条件异步学习，调用方不需要等待结果。"""
    settings = get_settings()
    if not settings.knowledge_enabled or not settings.knowledge_autolearn:
        return
    if os.getenv("KNOWLEDGE_AUTOLEARN", "1") != "1":
        return
    if os.getenv("EVAL_MODE") or os.getenv("EVAL_FAST") == "1":
        return
    if not llm_client.available:
        return

    text = (question or "").strip()
    if len(text) < 8 or not sql or not rows:
        return
    if not any(term in text.lower() for term in _INDUSTRY_TERMS):
        return

    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()
    if digest in _seen_questions:
        return
    if len(_seen_questions) > 500:
        _seen_questions.clear()
    _seen_questions.add(digest)

    thread = threading.Thread(
        target=_learn,
        args=(text, report, rows, (user_id or "").strip()),
        name="knowledge-learn",
        daemon=True,
    )
    thread.start()
