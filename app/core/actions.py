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

# 定时任务在对话里的短标识：#1 / 任务1 / T-8F3A2C（兼容旧标识）
_TASK_NUM_RE = re.compile(r"(?:#|＃|任务\s*(?:编号|标识|码)?\s*[:：]?)\s*(\d{1,3})(?!\d)")
_TASK_CODE_RE = re.compile(r"(?i)(?<![0-9a-z])t\s*[-－—]?\s*([0-9a-f]{6})(?![0-9a-f])")
_TASK_CREATE_RE = re.compile(r"(创建|新建|添加|再来一个|再建|设一个)")
_TASK_RUN_RE = re.compile(r"(运行|执行|跑一下|跑一遍|立即跑|马上跑|现在跑|手动跑|触发)")
_TASK_DISABLE_RE = re.compile(r"(停用|暂停|关闭|禁用|关掉|停下|停止|停掉)")
_TASK_ENABLE_RE = re.compile(r"(启用|开启|恢复|启动)")
_TASK_SCRIPT_RE = re.compile(
    r"(脚本化|转成脚本|变成脚本|改成脚本|固化成脚本|生成脚本|做成脚本|脚本通道)"
)
_TASK_VIEW_RE = re.compile(
    r"(查看|看一下|看下|看看|报告|结果|状态|详情|进度|怎么样|多久|几点|频率|下次)"
)
_TASK_UPDATE_RE = re.compile(r"(改成|改为|调整为|设置成|设置为|换成|提前|推迟|每次)")
_TASK_META_RE = re.compile(r"(任务|定时|频率|几点|多久|状态|报告|结果|详情)")
_TASK_INFO_RE = re.compile(
    r"(是什么|干什么|状态|几点|多久|频率|报告|结果|详情|进度|执行时间|下次|上次|怎么设置)"
)
_TASK_ONLY_RE = re.compile(r"^(这个|该|这条|当前)?(定时)?任务[？?。.!！]?$")


@dataclass(frozen=True)
class Action:
    type: str  # create_skill / create_task / run_task / enable_task / disable_task / view_task / update_task / scriptize_task
    question: str = ""  # 需要固化的数据问题；空表示沿用上一轮
    frequency: str = "daily"
    time: str = "09:00"
    weekday: int = 0
    task_id: str = ""
    task_code: str = ""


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
    # “创建一个定时任务”被去掉“创建”后会残留“一个，”，它不是用户要查询的内容
    cleaned = re.sub(r"^一个\s*[，,、:：]\s*", "", cleaned)
    # “生成一个笑话/一段文案”中的“生成”是内容动作，不能像“生成昨日日报”那样省掉
    generated = re.search(
        r"生成\s*((?:一个|一首|一段|一篇|一条|一份|一张).{1,50}?)(?:[，,。；;]|$)",
        text,
    )
    if generated:
        cleaned = f"生成{generated.group(1).strip()}"
    if not cleaned or _PRONOUN_RE.match(cleaned) or len(cleaned) < 3:
        return ""
    return cleaned


def task_name(question: str) -> str:
    """从任务问题生成短名称，避免把“创建一个”残留的“一个”带进任务名。"""
    name = (question or "").strip()
    name = re.sub(r"^(?:请|帮我|帮忙|给我|生成|讲|写|来|再讲|再来)\s*", "", name)
    name = re.sub(r"^(?:一个|一首|一段|一篇|一条|一份|一张)\s*", "", name)
    name = name.strip(" ，,。.、:：!！?？")
    return (name or question or "定时任务")[:20]


def detect_task_command(text: str, task_id: str = "") -> Action | None:
    """识别“运行 / 停用 / 启用 / 查看 / 改时间 + 任务标识”的对话指令。

    task_id 来自输入框的任务引用；没有引用时从文本里的 T-XXXXXX 识别。
    只有出现明确动作或任务元信息时才接管，避免把普通取数问题误判成任务操作。
    """
    source = (text or "").strip()
    if not source:
        return None

    num_match = _TASK_NUM_RE.search(source)
    code_match = _TASK_CODE_RE.search(source)
    if num_match:
        code = f"#{int(num_match.group(1))}"
    elif code_match:
        code = code_match.group(1).upper()
    else:
        code = ""
    has_context = bool(task_id.strip() or code)
    if not has_context:
        return None

    # “再建一个每天 9 点的任务”仍走创建流程，不落到当前任务上
    if _TASK_CREATE_RE.search(source) and not code:
        return None

    schedule = parse_schedule(source)
    action_type = ""
    if _TASK_SCRIPT_RE.search(source):
        action_type = "scriptize_task"
    elif schedule and _TASK_UPDATE_RE.search(source):
        action_type = "update_task"
    elif _TASK_DISABLE_RE.search(source):
        action_type = "disable_task"
    elif _TASK_ENABLE_RE.search(source):
        action_type = "enable_task"
    elif _TASK_RUN_RE.search(source) and (
        not schedule or re.search(r"(现在|立即|马上|立刻|手动|直接|跑一下|执行一下|运行一下)", source)
    ):
        action_type = "run_task"
    elif _TASK_VIEW_RE.search(source):
        action_type = "view_task"
    elif schedule:
        action_type = "update_task"

    if not action_type:
        # 只发了标识，或问“这个任务是什么/多久跑一次”，默认看任务详情
        bare = _TASK_NUM_RE.sub("", source)
        bare = _TASK_CODE_RE.sub("", bare)
        bare = re.sub(r"[\s，,。.、:：#＃]+", "", bare)
        if code and (not bare or _TASK_META_RE.search(bare)):
            action_type = "view_task"
        elif not code and (_TASK_INFO_RE.search(source) or _TASK_ONLY_RE.match(source)):
            action_type = "view_task"
        else:
            return None

    parsed = schedule or {}
    return Action(
        action_type,
        frequency=str(parsed.get("frequency", "daily")),
        time=str(parsed.get("time", "09:00")),
        weekday=int(parsed.get("weekday", 0) or 0),
        task_id=task_id.strip(),
        task_code=code,
    )


def detect_action(question: str, task_id: str = "") -> Action | None:
    text = (question or "").strip()
    if not text:
        return None

    task_action = detect_task_command(text, task_id=task_id)
    if task_action is not None:
        return task_action

    if _SKILL_RE.search(text):
        return Action("create_skill", _base_question(text))

    schedule = parse_schedule(text)
    if schedule and _TASK_HINT_RE.search(text):
        return Action("create_task", _base_question(text), **schedule)

    return None
