"""用户自定义流程（Playbook）：把用户口述的多步骤过程固化为可复用执行单元。

定位与既有通道的分工：
- 技能（skills）：单问题的口径沉淀（问句 → SQL + 指引），命中后仍走单轮取数；
- 任务脚本（task script）：定时任务的取数固化，只服务于任务通道；
- 流程（playbook）：**多步骤编排**——用户说「记住流程：第一步…第二步…」后，
  之后再说同样的指令（或点名流程名）就按这套步骤逐步执行并汇总成一份报告。

存储：JSON 文件 ``config/playbooks.json``（按账号归属隔离，与管理类配置一致）。
执行：每个步骤是一次完整的 Agent 轮（自带取数/校验/计费），
      ``run_playbook`` 顺序执行并合成总报告；步骤内部不会再触发流程匹配（防递归）。
"""

from __future__ import annotations

import logging
import os
import re
import threading
import uuid
from datetime import datetime
from typing import Any

from app.config import BASE_DIR

logger = logging.getLogger(__name__)

PLAYBOOKS_FILE = BASE_DIR / "config" / "playbooks.json"
MAX_PLAYBOOKS = 200
MAX_STEPS = 10
MIN_STEP_CHARS = 2
MAX_STEP_CHARS = 300
MAX_NAME_CHARS = 40
# 命中阈值：问句里出现的名字/关键词总长度不低于该值才自动触发，防止「流程」两个字误触发
MIN_MATCH_SCORE = 3

_LOCK = threading.Lock()

_STOPWORDS = {
    "流程", "一个", "这个", "一下", "执行", "运行", "按照", "按", "帮我", "请",
    "上次", "刚才", "保存", "记住", "创建", "设置", "定义", "添加", "删除", "列表",
}


class PlaybookError(ValueError):
    """流程参数/状态不合法（可直接作为 400 响应文案）。"""


# ---------------------------------------------------------------- 存储
def _load() -> list[dict[str, Any]]:
    try:
        import json

        raw = json.loads(PLAYBOOKS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict):
        raw = raw.get("items")
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _save(items: list[dict[str, Any]]) -> None:
    import json

    PLAYBOOKS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PLAYBOOKS_FILE.with_name(f"{PLAYBOOKS_FILE.name}.{os.getpid()}.tmp")
    tmp.write_text(
        json.dumps({"items": items}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    os.replace(tmp, PLAYBOOKS_FILE)


def _public(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(item.get("id") or ""),
        "name": str(item.get("name") or ""),
        "steps": [str(step) for step in (item.get("steps") or [])],
        "keywords": [str(word) for word in (item.get("keywords") or [])],
        "owner_id": str(item.get("owner_id") or ""),
        "enabled": bool(item.get("enabled", True)),
        "use_count": int(item.get("use_count") or 0),
        "last_used_at": str(item.get("last_used_at") or ""),
        "created_at": str(item.get("created_at") or ""),
        "source": str(item.get("source") or ""),
    }


def clear() -> None:
    """测试辅助：清空流程存储。"""
    with _LOCK:
        _save([])


# ---------------------------------------------------------------- 校验与清洗
def _clean_steps(steps: list[Any]) -> list[str]:
    cleaned: list[str] = []
    for raw in steps:
        text = re.sub(r"\s+", " ", str(raw or "")).strip()
        if len(text) < MIN_STEP_CHARS:
            continue
        cleaned.append(text[:MAX_STEP_CHARS])
    if not cleaned:
        raise PlaybookError("流程至少要有一个有效步骤（每步至少 2 个字）")
    if len(cleaned) > MAX_STEPS:
        cleaned = cleaned[:MAX_STEPS]
    return cleaned


def _clean_keywords(keywords: list[Any], *, extra: list[str] = ()) -> list[str]:
    merged: list[str] = []
    for raw in [*keywords, *extra]:
        word = str(raw or "").strip().lower()
        if not word or word in _STOPWORDS or word in merged:
            continue
        merged.append(word[:24])
    return merged[:12]


# ---------------------------------------------------------------- CRUD
def create_playbook(
    name: str,
    steps: list[str],
    *,
    keywords: list[str] | None = None,
    owner_id: str = "",
    source: str = "chat",
) -> dict[str, Any]:
    clean_name = re.sub(r"\s+", " ", str(name or "")).strip()[:MAX_NAME_CHARS]
    if not clean_name:
        raise PlaybookError("流程名称不能为空")
    clean_steps = _clean_steps(steps)
    now = datetime.now().isoformat(timespec="seconds")
    record = {
        "id": f"pb_{uuid.uuid4().hex[:10]}",
        "name": clean_name,
        "steps": clean_steps,
        "keywords": _clean_keywords(keywords or [], extra=[clean_name]),
        "owner_id": (owner_id or "").strip()[:64],
        "enabled": True,
        "use_count": 0,
        "last_used_at": "",
        "created_at": now,
        "source": source,
    }
    with _LOCK:
        items = _load()
        mine = [item for item in items if item.get("owner_id") == record["owner_id"]]
        if len(mine) >= MAX_PLAYBOOKS:
            raise PlaybookError(f"每个账号最多保留 {MAX_PLAYBOOKS} 个流程，请先删除不再使用的")
        # 同名覆盖：教学说的是同一件事时更新而不是堆一条
        for item in mine:
            if str(item.get("name") or "") == clean_name:
                item.update(
                    {
                        "steps": record["steps"],
                        "keywords": record["keywords"],
                        "enabled": True,
                        "source": source,
                    }
                )
                _save(items)
                return _public(item)
        items.append(record)
        _save(items)
    return _public(record)


def update_playbook(
    playbook_id: str,
    *,
    name: str | None = None,
    steps: list[str] | None = None,
    keywords: list[str] | None = None,
    enabled: bool | None = None,
    owner_id: str = "",
) -> dict[str, Any] | None:
    with _LOCK:
        items = _load()
        for item in items:
            if str(item.get("id") or "") != str(playbook_id or "").strip():
                continue
            owner = (owner_id or "").strip()
            stored_owner = str(item.get("owner_id") or "")
            if owner and stored_owner and stored_owner != owner:
                return None
            if name is not None:
                clean_name = re.sub(r"\s+", " ", str(name or "")).strip()[:MAX_NAME_CHARS]
                if not clean_name:
                    raise PlaybookError("流程名称不能为空")
                item["name"] = clean_name
            if steps is not None:
                item["steps"] = _clean_steps(steps)
            if keywords is not None:
                item["keywords"] = _clean_keywords(keywords, extra=[item["name"]])
            if enabled is not None:
                item["enabled"] = bool(enabled)
            _save(items)
            return _public(item)
    return None


def delete_playbook(playbook_id: str, *, owner_id: str = "") -> bool:
    with _LOCK:
        items = _load()
        owner = (owner_id or "").strip()
        kept = []
        removed = False
        for item in items:
            if str(item.get("id") or "") == str(playbook_id or "").strip():
                stored_owner = str(item.get("owner_id") or "")
                if owner and stored_owner and stored_owner != owner:
                    return False
                removed = True
                continue
            kept.append(item)
        if removed:
            _save(kept)
        return removed


def get_playbook(playbook_id: str, *, owner_id: str = "") -> dict[str, Any] | None:
    owner = (owner_id or "").strip()
    for item in _load():
        if str(item.get("id") or "") != str(playbook_id or "").strip():
            continue
        stored_owner = str(item.get("owner_id") or "")
        if owner and stored_owner and stored_owner != owner:
            return None
        return _public(item)
    return None


def list_playbooks(owner_id: str = "", *, include_all: bool = False) -> list[dict[str, Any]]:
    owner = (owner_id or "").strip()
    items = _load()
    if owner and not include_all:
        items = [item for item in items if str(item.get("owner_id") or "") == owner]
    items = sorted(items, key=lambda item: -int(item.get("use_count") or 0))
    return [_public(item) for item in items]


# ---------------------------------------------------------------- 匹配
def _match_score(question: str, item: dict[str, Any]) -> int:
    text = str(question or "").strip().lower()
    if not text:
        return 0
    score = 0
    for word in [str(item.get("name") or "").lower(), *(item.get("keywords") or [])]:
        word = str(word or "").strip().lower()
        if not word or word in _STOPWORDS:
            continue
        if word in text:
            score += max(len(word), 2)
    return score


def find_by_name(name: str, owner_id: str = "") -> dict[str, Any] | None:
    """按名称精确找人（执行/删除指令里点名流程名时用）。"""
    target = str(name or "").strip().lower()
    if not target:
        return None
    owner = (owner_id or "").strip()
    for item in _load():
        if str(item.get("name") or "").strip().lower() != target:
            continue
        stored_owner = str(item.get("owner_id") or "")
        if owner and stored_owner and stored_owner != owner:
            continue
        return _public(item)
    return None


def match_playbook(question: str, owner_id: str = "") -> dict[str, Any] | None:
    """自动触发匹配：问句命中某个已启用流程的名字/关键词到足够强度时返回它。

    只在阈值之上才触发——「按上次流程查一下」这类弱指令交给显式执行解析，
    避免用户随口一句话就套错流程。
    """
    best: tuple[int, dict[str, Any]] | None = None
    owner = (owner_id or "").strip()
    for item in _load():
        if not item.get("enabled", True):
            continue
        stored_owner = str(item.get("owner_id") or "")
        if owner and stored_owner and stored_owner != owner:
            continue
        score = _match_score(question, item)
        if score < MIN_MATCH_SCORE:
            continue
        if best is None or score > best[0]:
            best = (score, item)
    return _public(best[1]) if best else None


# ---------------------------------------------------------------- 执行
def _step_prefix(index: int) -> str:
    digits = "一二三四五六七八九十"
    return digits[index] if index < 10 else str(index + 1)


def run_playbook(
    playbook: dict[str, Any],
    *,
    user_id: str = "",
    playbook_depth: int = 0,
    on_step: Any = None,
) -> dict[str, Any]:
    """顺序执行流程的每个步骤并合成总报告。

    - 每步是一次完整 Agent 轮（独立取数/校验/计费），步骤问题不再触发流程匹配；
    - ``on_step(step_index, total, step_text, done)`` 供流式入口推送步骤进度；
    - 单步失败不中断整体：报告里如实标注失败步骤与原因。
    """
    from app.core import graph

    name = str(playbook.get("name") or "").strip() or "自定义流程"
    steps = [str(step) for step in (playbook.get("steps") or [])]
    total = len(steps)
    sections: list[str] = []
    failed = 0
    rows_total = 0
    playbook_id = str(playbook.get("id") or "")

    for index, step in enumerate(steps):
        if on_step is not None:
            try:
                on_step(index, total, step, False)
            except Exception:  # noqa: BLE001 - 进度回调不能影响执行
                pass
        try:
            result = graph.run_agent(
                step,
                user_id=user_id,
                playbook_depth=playbook_depth + 1,
            )
            report = str(result.get("report") or "").strip()
            row_count = len(result.get("rows") or [])
            rows_total += row_count
            if not report:
                report = f"（步骤 {_step_prefix(index)} 未产生结论）"
            sections.append(f"### 步骤{_step_prefix(index)}：{step}\n\n{report}")
        except Exception as exc:  # noqa: BLE001 - 单步失败不拖垮整个流程
            failed += 1
            logger.warning("playbook step failed name=%s step=%s：%s", name, step, exc)
            sections.append(
                f"### 步骤{_step_prefix(index)}：{step}\n\n执行失败：{str(exc)[:200]}"
            )
        finally:
            if on_step is not None:
                try:
                    on_step(index, total, step, True)
                except Exception:  # noqa: BLE001
                    pass

    if failed:
        headline = f"流程「{name}」执行完成：{total - failed}/{total} 步成功"
    else:
        headline = f"流程「{name}」执行完成（共 {total} 步）"
    summary = [f"- 执行步骤：{total} 步，合计返回 {rows_total} 行数据"]
    if failed:
        summary.append(f"- 失败步骤：{failed} 步，可单独重问该步骤的问题")
    report = f"# {headline}\n\n" + "\n\n".join(sections) + "\n\n---\n" + "\n".join(summary)

    _record_use(playbook_id)
    return {
        "report": report,
        "intent": "in_scope",
        "intent_title": headline,
        "intent_reason": f"命中自定义流程「{name}」",
        "playbook": {"id": playbook_id, "name": name, "steps": steps, "failed": failed},
        "rows": [],
        "columns": [],
    }


def _record_use(playbook_id: str) -> None:
    if not playbook_id:
        return
    with _LOCK:
        items = _load()
        for item in items:
            if str(item.get("id") or "") == playbook_id:
                item["use_count"] = int(item.get("use_count") or 0) + 1
                item["last_used_at"] = datetime.now().isoformat(timespec="seconds")
                break
        _save(items)


# ---------------------------------------------------------------- 从会话沉淀
def save_recent_as_playbook(
    session_id: str,
    owner_id: str = "",
    *,
    name: str = "",
    max_steps: int = MAX_STEPS,
) -> dict[str, Any]:
    """把当前会话最近几轮的用户问题固化为流程步骤（自动学习的入口之一）。

    取最近 max_steps 轮有回答的用户问题作为步骤；不足 2 步时拒绝——
    单问题应该走技能沉淀而不是流程。
    """
    from app.core import context as context_store

    turns = context_store.load_turns(session_id, limit=50, owner_id=owner_id or None)
    if not turns:
        raise PlaybookError("当前会话还没有可沉淀的问答记录")
    questions: list[str] = []
    for turn in turns:
        question = str(turn.get("question") or "").strip()
        answer = str(turn.get("answer") or "").strip()
        if question and answer:
            questions.append(question)
    questions = questions[-max_steps:]
    if len(questions) < 2:
        raise PlaybookError("至少需要两轮问答才能沉淀为流程；单个问题更适合做成技能")

    clean_name = re.sub(r"\s+", " ", str(name or "")).strip()
    if not clean_name:
        clean_name = questions[0][:16]
    return create_playbook(
        clean_name,
        questions,
        keywords=[clean_name],
        owner_id=owner_id,
        source="session",
    )
