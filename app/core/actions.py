"""对话指令解析：从自然语言里识别“生成技能”“创建定时任务”。

只做规则解析，不调用模型；执行动作由 nodes.action_node 完成。
"""

from __future__ import annotations

import datetime as dt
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

# ---------------- 自定义流程（playbook）指令 ----------------
# 教学：「记住流程：异常检查，第一步…第二步…」「以后遇到 X 就：1. … 2. …」
_PLAYBOOK_CREATE_RE = re.compile(
    r"(记住|保存|创建|设置|定义|添加|固化|沉淀)(一个|这个|一套|自定义)?流程"
    r"|以后(遇到|每次|再来|就).{0,24}(就|都|按|照|这样)"
    r"|(按照?|按一下|用)下面的流程"
)
# 执行：「执行异常检查流程」「按上次的流程查」「走一遍 XX 流程」
_PLAYBOOK_RUN_RE = re.compile(
    r"(执行|运行|跑一遍|走一遍|走一下|按|按照|用)(上次的?|刚才的?|这个|该|之前的?)?(的)?流程"
    r"|(执行|运行|跑|走).{0,20}流程"
)
_PLAYBOOK_LIST_RE = re.compile(r"(流程列表|列出流程|我(有|的)哪些流程|有哪些流程|看看流程)")
_PLAYBOOK_DELETE_RE = re.compile(r"(删除|删掉|移除|去掉)(自定义)?流程|(?<!不)(删除|删掉|移除|去掉).{0,24}流程")
# 从最近会话沉淀：「把刚才的问答保存为流程」
_PLAYBOOK_FROM_SESSION_RE = re.compile(
    r"(把|将)?(刚才|最近|上面|这次|当前)?的?(问答|对话|步骤|过程|问题)(保存|存|沉淀|固化)为?(自定义)?流程"
    r"|(保存|存|沉淀|固化)为流程"
)
# 步骤切分：第一步/步骤1/1./1、/先…然后…/分号/换行
_STEP_MARK_RE = re.compile(
    r"第[一二三四五六七八九十\d]+\s*步[，,、:：]?"
    r"|步骤\s*[一二三四五六七八九十\d]+\s*[，,、:：]?"
    r"|(?<![\d.])(?<![一二三四五六七八九十])(\d{1,2})\s*[.、)．]"
)
_SEQ_CONN_RE = re.compile(r"(?:然后|接着|其次|最后|再然后|下一步)")
_SEMICOLON_RE = re.compile(r"[;；]")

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

# ---------------- 预算建议 / 素材健康（确定性模块）指令 ----------------
# 「预算建议」「预算怎么调」「哪些计划该加预算」→ 走 budget_advice 规则卡，不进 NL2SQL
_BUDGET_REVIEW_RE = re.compile(
    r"预算(建议|复盘|体检|诊断)"
    r"|预算(该不该|要不要|怎么|如何)(调|加|降|减|分配)"
    r"|(哪些|哪个|什么)(计划|渠道)?的?.{0,8}(该不该|要不要|可以|值得)?(加|升|增|降|减|砍|停)预算"
    r"|(该不该|要不要|建议|可以)(给|为)?.{0,8}(计划|渠道)?(加|降|增|减)预算"
)
# 「有没有素材该换了」「素材疲劳」「素材健康度」→ 走 material_lifecycle，不进 NL2SQL
_MATERIAL_HEALTH_RE = re.compile(
    r"(素材|创意|视频).{0,8}(该不该换|要不要换|该换|要换新|需要换|衰退|衰减|疲劳|老化)"
    r"|(该|要|可以|能)换(新)?素材了吗"
    r"|素材(健康|生命周期|寿命)"
    r"|(素材|创意).{0,6}什么时候(该)?换"
    r"|换新(建议|提醒|需求|队列)"
)


@dataclass(frozen=True)
class Action:
    type: str  # create_skill / create_task / ... / set_target / create_playbook / run_playbook
    question: str = ""  # 需要固化的数据问题；空表示沿用上一轮
    frequency: str = "daily"
    time: str = "09:00"
    weekday: int = 0
    task_id: str = ""
    task_code: str = ""
    # set_target / create_alert_rule 参数
    metric: str = ""
    op: str = ""
    value: float = 0.0
    period_type: str = ""
    start_date: str = ""
    end_date: str = ""
    scope_type: str = ""
    scope_value: str = ""
    consecutive: int = 0
    # 流程（playbook）参数：名称 / 步骤列表 / 点名的流程名
    playbook_name: str = ""
    playbook_steps: tuple[str, ...] = ()

    def params(self) -> dict[str, object]:
        return {
            "metric": self.metric,
            "op": self.op,
            "value": self.value,
            "period_type": self.period_type,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "scope_type": self.scope_type,
            "scope_value": self.scope_value,
            "consecutive": self.consecutive,
        }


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
    # 「以后都按这个模板出日报」是指向上一轮/既有套路的指令，不是一个新的查询问题；
    # 返回空串，交给 action 节点沿用上一轮的 SQL 与问题。
    if re.match(r"^(以后|今后|后续)", cleaned):
        return ""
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


# ------------------------------------------------- 目标 / 巡检规则指令（P1）
# 例：「本月线索成本目标不超过 80」「把本周抖音 ROI 目标改成 2」
#     「加一条预警：线索成本连续 3 天超过 120」「抖音 ROI 低于 1.2 连续 2 天提醒我」
_METRIC_ALIASES: tuple[tuple[str, str], ...] = (
    ("千次曝光成本", "cpm"),
    ("千次展示成本", "cpm"),
    ("线索成本", "cpl"),
    ("线索单价", "cpl"),
    ("投入产出比", "roi"),
    ("投产比", "roi"),
    ("点击率", "ctr"),
    ("转化率", "cvr"),
    ("成交金额", "revenue"),
    ("成交额", "revenue"),
    ("线索数", "leads"),
    ("线索量", "leads"),
    ("转化数", "conversion"),
    ("转化量", "conversion"),
    ("千展", "cpm"),
    ("花费", "cost"),
    ("消耗", "cost"),
    ("收入", "revenue"),
    ("cpl", "cpl"),
    ("roi", "roi"),
    ("ctr", "ctr"),
    ("cvr", "cvr"),
    ("cpm", "cpm"),
    ("leads", "leads"),
    ("cost", "cost"),
    ("conversion", "conversion"),
    ("revenue", "revenue"),
)
_SORTED_METRIC_ALIASES = tuple(
    sorted(_METRIC_ALIASES, key=lambda item: len(item[0]), reverse=True)
)
_DEFAULT_METRIC_OPS = {
    "cpl": "lte",
    "cpm": "lte",
    "roi": "gte",
    "ctr": "gte",
    "cvr": "gte",
    "cost": "gte",
    "leads": "gte",
    "conversion": "gte",
    "revenue": "gte",
}
# 目标：方向词（lte / gte）
_TARGET_OP_WORDS: tuple[tuple[str, str], ...] = (
    ("不超过", "lte"),
    ("不高于", "lte"),
    ("不大于", "lte"),
    ("不超出", "lte"),
    ("小于等于", "lte"),
    ("小于", "lte"),
    ("低于", "lte"),
    ("不到", "lte"),
    ("最多", "lte"),
    ("上限", "lte"),
    ("控制在", "lte"),
    ("≤", "lte"),
    ("<=", "lte"),
    ("不低于", "gte"),
    ("不少于", "gte"),
    ("不小于", "gte"),
    ("大于等于", "gte"),
    ("至少", "gte"),
    ("达到", "gte"),
    ("做到", "gte"),
    ("冲刺", "gte"),
    ("高于", "gte"),
    ("超过", "gte"),
    ("大于", "gte"),
    ("≥", "gte"),
    (">=", "gte"),
)
# 目标：只表达“设成某个值”，方向沿用指标默认方向
_TARGET_FILLER_WORDS: tuple[str, ...] = (
    "调整到",
    "调整为",
    "目标为",
    "调到",
    "设为",
    "改为",
    "改成",
    "定为",
    "定在",
    "定到",
    "目标",
    "预算",
    "是",
    "为",
)
# 巡检规则：比较词（gt / gte / lt / lte）
_ALERT_OP_WORDS: tuple[tuple[str, str], ...] = (
    ("不超过", "lte"),
    ("不高于", "lte"),
    ("不大于", "lte"),
    ("小于等于", "lte"),
    ("≤", "lte"),
    ("<=", "lte"),
    ("不低于", "gte"),
    ("不少于", "gte"),
    ("不小于", "gte"),
    ("大于等于", "gte"),
    ("至少", "gte"),
    ("≥", "gte"),
    (">=", "gte"),
    ("超过", "gt"),
    ("高于", "gt"),
    ("大于", "gt"),
    ("超出", "gt"),
    ("突破", "gt"),
    (">", "gt"),
    ("低于", "lt"),
    ("小于", "lt"),
    ("跌破", "lt"),
    ("不足", "lt"),
    ("不到", "lt"),
    ("<", "lt"),
)
_TARGET_WORD_RE = re.compile(r"(目标|预算|kpi)", re.IGNORECASE)
_ALERT_WORD_RE = re.compile(r"(预警|告警|巡检|监控|阈值|超标|报警)")
_REMIND_RE = re.compile(r"(提醒|通知)")
_QUESTION_RE = re.compile(r"[？?]|吗|是否|多少|怎么样|如何|达标了|完成得|几号")
_ASK_RE = re.compile(r"(怎么|如何|怎样|哪些|哪个|为什么|能不能|可不可以)")
_TARGET_IMPERATIVE_RE = re.compile(
    r"(设|设定|设置|定个|制定|添加|新增|加一?[条个]|改|调整|修改|更新|创建|立个|把|将)"
)
_ALERT_IMPERATIVE_RE = re.compile(
    r"(添加|新增|加一?[条个]|设|设定|设置|建立|创建|新建|定一?[条个]|加|帮我|给我)"
)
# 明确“新建规则”的祈使表达：只有带这类表达（或“连续 N 天 + 提醒/就预警”句式）才算添加规则，
# 避免把异常分析问句（「…超过阈值 1.50%，请分析原因，并给出修复建议…」）误判成添加巡检规则
_ALERT_CREATE_RE = re.compile(
    r"(添加|新增|加一?[条个项]|加上|加个|加条|创建|新建|建立|设立|"
    r"设[定置]|设一?[条个]|定一?[条个]|开一?[条个])"
)
_ALERT_TRIGGER_RE = re.compile(r"(就|时|自动)\s*(提醒|通知|预警|告警|报警)")
# 分析 / 咨询 / 进展 / 叙述类句子：要的是原因、建议或当前状态，不是执行写操作。
# 统一用于目标、巡检规则等对话指令的拦截，避免异常追问、复盘、进度询问被误判成动作。
_ANALYSIS_RE = re.compile(
    r"(分析|原因|建议|决策|诊断|排查|优化|评估|修复|怎么办|如何处理|如何改善|"
    r"为什么|怎么回事|怎么还|怎么没|怎么样)"
)
_PROGRESS_RE = re.compile(r"(达标|达成|完成度|完成情况|完成得|进度|实际情况|完成率)")
_NARRATIVE_RE = re.compile(r"(反而|但是|可是|不过|却|涨到|跌到|降到|升到|变成|已经)")


def _is_analysis_like(text: str) -> bool:
    """数据陈述 / 分析追问 / 进度咨询句：不应被当成设置目标、删除规则或创建任务。"""
    return bool(
        _ANALYSIS_RE.search(text) or _PROGRESS_RE.search(text) or _NARRATIVE_RE.search(text)
    )
_RANGE_RE = re.compile(
    r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?\s*(?:到|至|~|—|-)\s*(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*[日号]?"
)
_QUOTED_PLAN_RE = re.compile(r"计划\s*[「“\"']([^」”\"']{1,40})[」”\"']")
_CHANNEL_ALIASES: tuple[tuple[str, str], ...] = (
    ("抖音", "douyin"),
    ("douyin", "douyin"),
    ("巨量", "douyin"),
    ("快手", "kuaishou"),
    ("kuaishou", "kuaishou"),
    ("小红书", "xiaohongshu"),
    ("xiaohongshu", "xiaohongshu"),
)


def _detect_metric(text: str) -> str:
    lowered = text.lower()
    for alias, key in _SORTED_METRIC_ALIASES:
        if alias.isascii():
            if re.search(rf"(?<![a-z]){re.escape(alias)}(?![a-z])", lowered):
                return key
        elif alias in text:
            return key
    return ""


def _scale_metric_value(metric: str, value: float, percent: bool) -> float:
    if metric in ("ctr", "cvr"):
        if percent or value > 1.5:
            return round(value / 100.0, 6)
    return round(value, 6)


def _earliest_op(
    text: str, words: tuple[tuple[str, str], ...]
) -> tuple[int, str] | None:
    """按「出现位置最早、同位置取最长词」选出比较词，避免「不超过」被「超过」抢先。"""
    best: tuple[tuple[int, int], int, str] | None = None
    for word, op in words:
        idx = text.find(word)
        if idx < 0:
            continue
        key = (idx, -len(word))
        if best is None or key < best[0]:
            best = (key, idx + len(word), op)
    if best is None:
        return None
    return best[1], best[2]


def _earliest_filler(text: str) -> int | None:
    best: tuple[tuple[int, int], int] | None = None
    for word in _TARGET_FILLER_WORDS:
        idx = text.find(word)
        if idx < 0:
            continue
        key = (idx, -len(word))
        if best is None or key < best[0]:
            best = (key, idx + len(word))
    return best[1] if best else None


def _extract_value_and_op(
    text: str, metric: str, *, alert: bool
) -> tuple[float, str] | None:
    value_re = re.compile(r"[^\d]{0,8}?(\d+(?:\.\d+)?)\s*(%|％)?")
    if alert:
        hit = _earliest_op(text, _ALERT_OP_WORDS)
        if hit is not None:
            tail, op = hit
            match = value_re.match(text[tail:])
            if match:
                value = _scale_metric_value(metric, float(match.group(1)), bool(match.group(2)))
                return value, op
    else:
        hit = _earliest_op(text, _TARGET_OP_WORDS)
        if hit is not None:
            tail, op = hit
            match = value_re.match(text[tail:])
            if match:
                value = _scale_metric_value(metric, float(match.group(1)), bool(match.group(2)))
                return value, op
        filler = _earliest_filler(text)
        if filler is not None:
            match = value_re.match(text[filler:])
            if match:
                value = _scale_metric_value(metric, float(match.group(1)), bool(match.group(2)))
                return value, ""
    # 兜底：去掉「连续 N 天」「N 月 N 日」后取第一个数字
    cleaned = re.sub(r"连续\s*\d+\s*天", " ", text)
    cleaned = re.sub(r"\d{1,2}\s*月\s*\d{1,2}\s*[日号]?", " ", cleaned)
    match = re.search(r"(\d+(?:\.\d+)?)\s*(%|％)?", cleaned)
    if match:
        return _scale_metric_value(metric, float(match.group(1)), bool(match.group(2))), ""
    return None


def _detect_period(text: str) -> tuple[str, str, str]:
    if any(word in text for word in ("本周", "这周", "周度", "每周", "这一周")):
        return "weekly", "", ""
    match = _RANGE_RE.search(text)
    if match:
        year = dt.date.today().year
        try:
            start = dt.date(year, int(match.group(1)), int(match.group(2)))
            end_month = int(match.group(3)) if match.group(3) else int(match.group(1))
            end = dt.date(year, end_month, int(match.group(4)))
            if end < start:
                end = dt.date(year + 1, end_month, int(match.group(4)))
            return "custom", start.isoformat(), end.isoformat()
        except ValueError:
            return "", "", ""
    if any(word in text for word in ("本月", "这个月", "当月", "每月", "月度", "这月")):
        return "monthly", "", ""
    return "", "", ""


def _detect_scope(text: str) -> tuple[str, str]:
    plan = _QUOTED_PLAN_RE.search(text)
    if plan:
        return "plan", plan.group(1).strip()
    lowered = text.lower()
    for alias, code in _CHANNEL_ALIASES:
        if alias.isascii():
            if re.search(rf"(?<![a-z]){re.escape(alias)}(?![a-z])", lowered):
                return "channel", code
        elif alias in text:
            return "channel", code
    return "all", ""


def detect_target_command(text: str) -> Action | None:
    """识别「设置 / 修改投放目标」：需要同时出现目标词、指标、数值。"""
    if not _TARGET_WORD_RE.search(text) or _ASK_RE.search(text) or _is_analysis_like(text):
        return None
    if _QUESTION_RE.search(text) and not _TARGET_IMPERATIVE_RE.search(text):
        return None
    metric = _detect_metric(text)
    if not metric:
        return None
    parsed = _extract_value_and_op(text, metric, alert=False)
    if parsed is None:
        return None
    value, op = parsed
    if value <= 0:
        return None
    op = op or _DEFAULT_METRIC_OPS.get(metric, "gte")
    period_type, start_date, end_date = _detect_period(text)
    scope_type, scope_value = _detect_scope(text)
    return Action(
        "set_target",
        metric=metric,
        op=op,
        value=value,
        period_type=period_type,
        start_date=start_date,
        end_date=end_date,
        scope_type=scope_type,
        scope_value=scope_value,
    )


def detect_alert_rule_command(text: str) -> Action | None:
    """识别「添加指标巡检规则」：需要预警词（或“连续 N 天 + 提醒”）、指标、比较词与阈值。"""
    if _is_analysis_like(text):
        return None
    explicit = bool(_ALERT_WORD_RE.search(text))
    remind = bool(_REMIND_RE.search(text)) and "连续" in text
    create = bool(_ALERT_CREATE_RE.search(text) or _ALERT_TRIGGER_RE.search(text))
    # 含“阈值/超标”等描述词的句子很常见（异常提醒、数据解读），必须是明确的创建指令才接管
    if not (remind or (explicit and create)) or _ASK_RE.search(text):
        return None
    if _QUESTION_RE.search(text) and not _ALERT_IMPERATIVE_RE.search(text):
        return None
    metric = _detect_metric(text)
    if not metric:
        return None
    parsed = _extract_value_and_op(text, metric, alert=True)
    if parsed is None:
        return None
    value, op = parsed
    if value <= 0 or not op:
        return None
    days = 1
    match = re.search(r"连续\s*(\d+|[零〇一二两三四五六七八九十]{1,3})\s*天", text)
    if match:
        parsed_days = _to_int(match.group(1))
        if parsed_days:
            days = max(1, min(parsed_days, 14))
    scope_type, scope_value = _detect_scope(text)
    return Action(
        "create_alert_rule",
        metric=metric,
        op=op,
        value=value,
        scope_type=scope_type,
        scope_value=scope_value,
        consecutive=days,
    )


_DELETE_RE = re.compile(r"(删除|删掉|删了|删去|取消|移除|去掉|撤销|清除|清空)")
_DELETE_NEGATE_RE = re.compile(r"(不要|别|不用|无需|不需要)\s*(删除|删掉|删了|取消|移除|去掉|撤销|清除|清空)")
_DELETE_IMPERATIVE_RE = re.compile(r"(帮我|请|麻烦|把|将|给我|直接|一下)")


def _delete_question_blocked(text: str) -> bool:
    """「线索成本目标取消了吗」这类带疑问语气的句子只是在问，不是让删除。"""
    return bool(_QUESTION_RE.search(text)) and not bool(_DELETE_IMPERATIVE_RE.search(text))


def detect_delete_target_command(text: str) -> Action | None:
    """识别「删除 / 取消投放目标」：删除词 + 目标词 + 指标（可选范围与周期）。"""
    if (
        not _DELETE_RE.search(text)
        or not _TARGET_WORD_RE.search(text)
        or _DELETE_NEGATE_RE.search(text)
        or _is_analysis_like(text)
    ):
        return None
    if _ASK_RE.search(text) or _delete_question_blocked(text) or _ALERT_WORD_RE.search(text) or "任务" in text:
        return None
    metric = _detect_metric(text)
    if not metric:
        return None
    period_type, start_date, end_date = _detect_period(text)
    scope_type, scope_value = _detect_scope(text)
    return Action(
        "delete_target",
        metric=metric,
        period_type=period_type,
        start_date=start_date,
        end_date=end_date,
        scope_type=scope_type,
        scope_value=scope_value,
    )


def detect_delete_alert_rule_command(text: str) -> Action | None:
    """识别「删除 / 取消指标巡检规则」：删除词 + 预警词 + 指标（可选范围/阈值/连续天数）。"""
    if (
        not _DELETE_RE.search(text)
        or not _ALERT_WORD_RE.search(text)
        or _DELETE_NEGATE_RE.search(text)
        or _is_analysis_like(text)
    ):
        return None
    if _ASK_RE.search(text) or _delete_question_blocked(text) or _TARGET_WORD_RE.search(text) or "任务" in text:
        return None
    metric = _detect_metric(text)
    if not metric:
        return None
    scope_type, scope_value = _detect_scope(text)
    op = ""
    value = 0.0
    hit = _earliest_op(text, _ALERT_OP_WORDS)
    if hit is not None:
        tail, op_hit = hit
        match = re.compile(r"[^\d]{0,8}?(\d+(?:\.\d+)?)\s*(%|％)?").match(text[tail:])
        if match:
            parsed_value = _scale_metric_value(metric, float(match.group(1)), bool(match.group(2)))
            if parsed_value > 0:
                op, value = op_hit, parsed_value
    days = 0
    match_days = re.search(r"连续\s*(\d+|[零〇一二两三四五六七八九十]{1,3})\s*天", text)
    if match_days:
        parsed_days = _to_int(match_days.group(1))
        if parsed_days:
            days = max(1, min(parsed_days, 14))
    return Action(
        "delete_alert_rule",
        metric=metric,
        op=op,
        value=value,
        scope_type=scope_type,
        scope_value=scope_value,
        consecutive=days,
    )


def _extract_playbook_steps(text: str) -> list[str]:
    """从教学文本里切出步骤序列。

    优先按显式步骤标记（第一步/步骤1/1.）切分；没有标记时按顺序连接词
    （先…然后…最后…）切；再不行按分号/换行切。切完清洗空项与超短项。
    """
    import re as _re

    cleaned = _re.sub(r"\s+", " ", str(text or "")).strip()
    if not cleaned:
        return []
    parts = _STEP_MARK_RE.split(cleaned)
    # 带捕获组的 split 会在没有命中该分支时插入 None：统一按空串处理
    segments = [(part or "").strip(" ，,、:：") for part in parts]
    segments = [seg for seg in segments if seg and not seg.isdigit()]
    if len(segments) >= 2:
        # 第一段通常是教学引导语（「记住流程：名字」/「以后遇到 X 就」）：含流程教学词时丢弃
        head = segments[0]
        if re.search(r"(流程|记住|保存|创建|以后|遇到|如下|这样)", head):
            segments = segments[1:]
    if len(segments) < 2:
        pieces = _SEQ_CONN_RE.split(cleaned)
        segments = [piece.strip(" ，,、:：") for piece in pieces]
        segments = [seg for seg in segments if seg]
    if len(segments) < 2:
        segments = [seg.strip(" ，,、:：") for seg in _SEMICOLON_RE.split(cleaned)]
        segments = [seg for seg in segments if seg]
    steps: list[str] = []
    for seg in segments:
        seg = seg.strip()
        # 去掉粘在最后一步尾部的教学套话（「…，记住这个流程」）
        seg = re.sub(r"[，,。；;]?\s*(就)?(记住|保存|固化|沉淀)(这个|该|一套)?(自定义)?流程$", "", seg).strip()
        if len(seg) >= 2 and seg not in steps:
            steps.append(seg[:300])
    return steps[:10]


def _extract_playbook_name(text: str) -> str:
    """流程名：引导词后到冒号前的短语，或引号里的短语；没有就留空由执行端兜底。"""
    import re as _re

    quoted = _QUOTE_RE.search(text)
    if quoted:
        return quoted.group(1).strip()
    colon = _re.search(
        r"(?:流程|过程|这样|如下)\s*[：:]\s*([^，,。；;\n]{2,20})\s*[，,。；;\n]", text
    )
    if colon:
        return colon.group(1).strip()
    # 「以后遇到投放异常就…」：把触发情境当流程名，下次说同样的话能自动匹配
    trigger = _re.search(r"(?:以后|下次)(?:遇到|每次|再来)?(.{2,16}?)就", text)
    if trigger:
        return trigger.group(1).strip()
    named = _re.search(r"(?:流程)(?:名叫?|名称?是?|叫)?\s*[「「\"']?([^：:，,。；;\n]{2,20})", text)
    if named:
        return named.group(1).strip("「」\"' ")
    return ""


def _extract_playbook_target(text: str) -> str:
    """执行/删除指令里点名的流程名：「执行异常检查流程」→「异常检查」。"""
    import re as _re

    match = _re.search(
        r"(?:执行|运行|跑一遍|走一遍|走一下|按照?|用|删除|删掉|移除|去掉)"
        r"(?:上次的?|刚才的?|这个|该|之前的?|自定义)?"
        r"的?\s*([^，,。；;！？\n]{1,24}?)\s*流程",
        text,
    )
    if match:
        target = match.group(1).strip()
        # 「执行流程」本身没点名 → 空串表示「最近使用的流程」
        if target and _re.fullmatch(r"[的跑一]?下?遍?", target):
            return ""
        return target
    return ""


def detect_playbook_command(question: str) -> Action | None:
    """识别流程相关指令：教学 / 执行 / 列表 / 删除 / 从最近会话沉淀。

    教学分支额外要求句中出现「流程/过程/步骤」字样：「以后就这样分析」这类
    没点名流程的 habitual 表达仍走技能沉淀，不抢话。
    """
    text = (question or "").strip()
    if not text:
        return None
    mentions_flow = any(word in text for word in ("流程", "过程", "步骤"))
    # 「以后遇到 X 就：1.…2.…」式教学可能不出现「流程」字样：
    # 能切出 ≥2 个步骤就视为流程教学；「以后就这样分析」这类单步习惯仍归技能
    flow_intent = mentions_flow or len(_extract_playbook_steps(text)) >= 2

    if _PLAYBOOK_FROM_SESSION_RE.search(text):
        quoted = _QUOTE_RE.search(text)
        name = quoted.group(1).strip() if quoted else ""
        return Action("save_playbook_from_session", question=name or "最近对话")

    if _PLAYBOOK_LIST_RE.search(text):
        return Action("list_playbooks", question=text)

    if _PLAYBOOK_DELETE_RE.search(text):
        target = _extract_playbook_target(text) or _extract_playbook_name(text)
        return Action("delete_playbook", question=target)

    if flow_intent and _PLAYBOOK_CREATE_RE.search(text):
        steps = _extract_playbook_steps(text)
        if len(steps) >= 2:
            name = _extract_playbook_name(text) or steps[0][:16]
            return Action("create_playbook", question=name, playbook_name=name, playbook_steps=tuple(steps))
        # 教学意图明确但步骤不足：交给执行端反问补充，而不是误当普通问题
        return Action("create_playbook", question=_extract_playbook_name(text))

    if mentions_flow and _PLAYBOOK_RUN_RE.search(text):
        target = _extract_playbook_target(text)
        return Action("run_playbook", question=target)
    return None


def detect_budget_review_command(text: str) -> Action | None:
    """预算建议类问句：四档建议（降/观察/稳/加）走确定性规则卡，不进 NL2SQL。"""
    if _BUDGET_REVIEW_RE.search(text):
        return Action("budget_review", _base_question(text))
    return None


def detect_material_health_command(text: str) -> Action | None:
    """素材健康类问句：生命周期四阶段与换新队列走确定性模块，不进 NL2SQL。"""
    if _MATERIAL_HEALTH_RE.search(text):
        return Action("material_health", _base_question(text))
    return None


def detect_action(question: str, task_id: str = "") -> Action | None:
    text = (question or "").strip()
    if not text:
        return None

    task_action = detect_task_command(text, task_id=task_id)
    if task_action is not None:
        return task_action

    delete_target = detect_delete_target_command(text)
    if delete_target is not None:
        return delete_target

    delete_alert = detect_delete_alert_rule_command(text)
    if delete_alert is not None:
        return delete_alert

    target_action = detect_target_command(text)
    if target_action is not None:
        return target_action

    alert_action = detect_alert_rule_command(text)
    if alert_action is not None:
        return alert_action

    playbook_action = detect_playbook_command(text)
    if playbook_action is not None:
        return playbook_action

    # 预算建议 / 素材健康：确定性模块问句，优先于取数 SQL 链（放在流程/技能之后，
    # 避免「预算复盘流程」这类教学话术被截走）
    budget_review = detect_budget_review_command(text)
    if budget_review is not None:
        return budget_review

    material_health = detect_material_health_command(text)
    if material_health is not None:
        return material_health

    if _SKILL_RE.search(text):
        return Action("create_skill", _base_question(text))

    schedule = parse_schedule(text)
    # 带时间词的复盘 / 追问（「删除预警后为什么还是每天提醒」）不是创建定时任务
    if (
        schedule
        and _TASK_HINT_RE.search(text)
        and not _ASK_RE.search(text)
        and not _PROGRESS_RE.search(text)
    ):
        return Action("create_task", _base_question(text), **schedule)

    return None
