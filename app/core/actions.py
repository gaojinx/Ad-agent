"""对话指令解析：从自然语言里识别“生成技能”“创建定时任务”。

只做规则解析，不调用模型；执行动作由 nodes.action_node 完成。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_WEEKDAYS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}

_TIME_RE = re.compile(
    r"(?<!\d)(\d{1,2}|[零〇一二两三四五六七八九十]{1,3})\s*[点:：时]\s*"
    r"(\d{1,2}|[零〇一二两三四五六七八九十]{1,3})?\s*(半|分)?"
)
_SKILL_RE = re.compile(
    r"(做成|生成|创建|保存|存成|沉淀|学习|固化|整理成).{0,6}技能"
    r"|记住(这个|该)?问题"
    r"|以后(都|类似|就)"
)
_TASK_HINT_RE = re.compile(r"(发|推送|生成|提醒|自动|定时|任务|日报)")
_PRONOUN_RE = re.compile(r"^(把|将)?\s*(这个|刚才|上面|它|该问题|这个查询|刚才的查询|上面的查询)")
_QUOTE_RE = re.compile(r"[「“\"']([^」”\"']{2,80})[」”\"']")


@dataclass(frozen=True)
class Action:
    type: str  # create_skill / create_task
    question: str = ""  # 需要固化的数据问题；空表示沿用上一轮
    frequency: str = "daily"
    time: str = "09:00"
    weekday: int = 0


def _to_int(text: str) -> int | None:
    text = (text or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text == "十":
        return 10
    if "十" in text:
        tens, _, ones = text.partition("十")
        tens_value = _CN_DIGITS.get(tens, 1 if not tens else 0)
        ones_value = _CN_DIGITS.get(ones, 0) if ones else 0
        return tens_value * 10 + ones_value
    return _CN_DIGITS.get(text)


def parse_time(text: str) -> str | None:
    match = _TIME_RE.search(text)
    if not match:
        return None
    hour = _to_int(match.group(1))
    minute = _to_int(match.group(2)) if match.group(2) else 0
    if match.group(3) == "半":
        minute = 30
    # 下午/晚上六点 → 18:00
    prefix = text[max(0, match.start() - 2) : match.start()]
    if any(word in prefix for word in ("下午", "晚上", "傍晚")) and hour is not None and hour < 12:
        hour += 12
    if hour is None or minute is None or not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return f"{hour:02d}:{minute:02d}"


def parse_schedule(text: str) -> dict[str, object] | None:
    """解析频率与时间；没有周期表达返回 None。"""
    weekly = re.search(r"每周([一二三四五六日天])", text)
    weekdays = "工作日" in text
    daily = bool(re.search(r"每[天日]", text))
    if not (weekly or weekdays or daily or "定时" in text):
        return None

    if weekly:
        frequency = "weekly"
        weekday = _WEEKDAYS.get(weekly.group(1), 0)
    elif weekdays:
        frequency = "weekdays"
        weekday = 0
    else:
        frequency = "daily"
        weekday = 0

    return {
        "frequency": frequency,
        "time": parse_time(text) or "09:00",
        "weekday": weekday,
    }


def _clean_question(text: str) -> str:
    cleaned = re.sub(r"(请|麻烦|帮我|帮忙)", "", text)
    cleaned = re.sub(r"(每天|每日|每周[一二三四五六日天]?|工作日|定时|自动)", "", cleaned)
    cleaned = re.sub(r"(凌晨|早上|上午|中午|下午|晚上|傍晚)", "", cleaned)
    cleaned = _TIME_RE.sub("", cleaned)
    cleaned = re.sub(
        r"(发给?我|推送给我|提醒我|发送|推送|生成|执行|做成|保存成?|存成|创建|"
        r"定时任务|任务|技能|记住|类似的问题|类似|这样|这种|一样)",
        "",
        cleaned,
    )
    return cleaned.strip(" ，,。.、:：!！?？")


def _base_question(text: str) -> str:
    quoted = _QUOTE_RE.search(text)
    if quoted:
        return quoted.group(1).strip()
    cleaned = _clean_question(text)
    if not cleaned or _PRONOUN_RE.match(cleaned) or len(cleaned) < 3:
        return ""
    return cleaned


def detect_action(question: str) -> Action | None:
    text = (question or "").strip()
    if not text:
        return None

    if _SKILL_RE.search(text):
        return Action("create_skill", _base_question(text))

    schedule = parse_schedule(text)
    if schedule and _TASK_HINT_RE.search(text):
        return Action("create_task", _base_question(text), **schedule)

    return None
