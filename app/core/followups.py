"""根据本轮问句和结果生成上下文追问与下一步问题。

这里只做轻量、可解释的关键词与结果路由，不额外调用 LLM：
- 有异常对象时，优先围绕该对象拆素材 / 定向 / 转化链路；
- 有结果行或回答里出现具体对象、时间、指标时，追问必须引用本轮上下文；
- 没有具体对象时，也会结合本轮问句的时间和回答里的关注点变化，避免每轮都给同一组固定问题；
- 与投放无关的通用问题不强行追问，避免每轮都塞同一组示例。
"""

from __future__ import annotations

import re
from typing import Any

from app.core import followup_events

_MARKETING_TERMS = (
    "投放", "投流", "账户", "计划", "广告", "消耗", "花费", "预算", "成本", "线索",
    "曝光", "点击", "转化", "成交", "渠道", "创意", "素材", "定向", "人群", "日报",
    "周报", "异常", "诊断", "跑量", "起量", "roi", "cpl", "ctr", "cvr", "cpm",
)
_CREATIVE_TERMS = ("素材", "创意", "视频", "封面", "点击率", "ctr", "完播", "前3秒")
_TARGETING_TERMS = ("定向", "人群", "受众", "年龄", "性别", "地域", "兴趣", "投放策略")
_CHANNEL_TERMS = ("渠道", "抖音", "快手", "小红书")
_CONVERSION_TERMS = ("转化", "线索", "表单", "落地页", "私信", "成交", "cpl", "线索成本")
_COST_TERMS = ("消耗", "花费", "预算", "成本", "roi", "投产比", "cpm")
_PLAN_TERMS = ("计划", "广告", "campaign")
_REPORT_TERMS = ("日报", "周报", "汇报")
_ANOMALY_TERMS = ("异常", "诊断", "波动", "下降", "飙升", "原因", "排查")

_GREETINGS = {"你好", "您好", "在吗", "嗨", "hi", "hello", "早上好", "晚上好", "谢谢"}

_CHANNEL_NAMES = {
    "douyin": "抖音",
    "kuaishou": "快手",
    "xiaohongshu": "小红书",
    "weixin": "微信",
    "tencent": "腾讯",
    "toutiao": "头条",
}
_CHANNEL_WORDS = ("抖音", "快手", "小红书", "微信", "腾讯", "头条")


def _display_object(obj: str) -> tuple[str, bool]:
    """把库里的英文渠道码显示成中文；返回 (展示名, 是否为渠道)。"""
    parts = obj.split("-")
    key = parts[0].strip().lower()
    if key in _CHANNEL_NAMES:
        parts[0] = _CHANNEL_NAMES[key]
        return "-".join(parts), len(parts) == 1
    return obj, False


def _normalize_question(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    # 中文之间不留模板拼接产生的空格；日期范围里的空格保留
    return re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", cleaned)


def suggestion_id(label: str, question: str) -> str:
    """建议的稳定标识（M02）：由「标签 + 问题」内容哈希生成。

    同一条建议（同标签同问法）在任何回答里都是同一个 id，
    采纳 / 忽略 / 跟踪动作按它归并；换一种表述视为新建议。
    """
    import hashlib

    digest = hashlib.sha256(f"{label}|{question}".encode("utf-8")).hexdigest()[:12]
    return f"sg_{digest}"


def _item(label: str, question: str) -> dict[str, str]:
    normalized = _normalize_question(question)
    return {
        "id": suggestion_id(label, normalized),
        "label": label,
        "question": normalized,
    }


def _has(text: str, terms: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(term in lowered for term in terms)


def _unique(items: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[str] = set()
    result: list[dict[str, str]] = []
    for item in items:
        question = item["question"].strip()
        if not question or question in seen:
            continue
        seen.add(question)
        label = item["label"].strip()
        # 建议明细级的稳定标识（M02）：采纳 / 忽略 / 跟踪任务按它归并
        result.append({"id": suggestion_id(label, question), "label": label, "question": question})
    # 按历史点击率微调排序：点击多的追问标签优先展示，未命中历史点击的保持原顺序（稳定排序）
    weights = followup_events.label_weights()
    if weights:
        result.sort(key=lambda entry: -weights.get(entry["label"], 0))
    return result[:3]


# 追问句式模板：按内容哈希轮换，同一问稳定复现（评估友好），
# 不同问拿到不同开场，避免每轮都是清一色的「需要我……吗？」
_ASK_TEMPLATES = (
    "需要我{body}吗？",
    "要不要让我{body}？",
    "我也可以{body}，说一声就行。",
    "接下来可以让我{body}。",
)


def _ask(body: str) -> str:
    index = sum(body.encode("utf-8")) % len(_ASK_TEMPLATES)
    return _ASK_TEMPLATES[index].format(body=body)


def _ask_prompt(subject: str, active: str, fallback: str) -> str:
    if subject:
        return _ask(f"围绕「{subject}」{active}")
    return _ask(fallback)


def _lbl(subject: str, base: str) -> str:
    """在标签前带上上下文对象，过长时不硬塞，保持标签可读。"""
    if subject and len(subject) <= 6:
        return f"{subject}{base}"
    return base


def _planish(subject: str) -> bool:
    return subject.startswith(("计划", "创意", "素材"))


def _is_channel_subject(subject: str) -> bool:
    return subject in _CHANNEL_WORDS


def _anomaly_follow_up(
    anomaly: dict[str, Any],
    *,
    prefix: str = "最近 7 天 ",
    metric_focus: str = "",
) -> dict[str, Any] | None:
    raw_obj = str(anomaly.get("object") or "").strip()
    if not raw_obj:
        return None
    obj, is_channel = _display_object(raw_obj)
    metric = str(
        anomaly.get("metric_label")
        or anomaly.get("metric_name")
        or anomaly.get("metric")
        or metric_focus
        or "指标"
    ).strip()
    span = prefix.strip()
    if is_channel:
        suggestions = [
            _item("渠道素材", f"{obj} {span}的素材点击率和线索成本"),
            _item("渠道内计划", f"{obj} {span}各计划的点击率和消耗"),
            _item("查转化链路", f"{obj} {span}的转化率和线索成本"),
        ]
    else:
        channel = obj.split("-", 1)[0] if "-" in obj else ""
        suggestions = [
            _item("继续拆解", f"{obj} {span}的素材消耗和线索成本"),
            _item("查转化链路", f"{obj} {span}的转化率和线索成本"),
        ]
        if channel:
            suggestions.insert(1, _item("看同渠道计划", f"{channel} {span}各计划的线索成本"))
        else:
            suggestions.insert(1, _item("看同类计划", f"{span}各计划的线索成本排名"))
    return {
        "prompt": _ask(f"继续拆解「{obj}」的素材、定向和转化链路，定位{metric}异常的原因"),
        "suggestions": _unique(suggestions),
    }


def for_invalid(question: str) -> dict[str, Any]:
    """纯数字/符号/乱码输入：给可点击的澄清方向，而不是一句“没看懂”。"""
    text = (question or "").strip()
    core = re.sub(r"[\s\W_]+", "", text, flags=re.UNICODE)
    if core.isdigit() and len(core) <= 6:
        number = core
        suggestions = [
            _item("按计划 ID", f"计划 {number} 最近 7 天的消耗和线索成本"),
            _item("按线索成本阈值", f"最近 7 天线索成本超过 {number} 元的计划"),
            _item("换个问法", "上周各计划的消耗和线索成本是多少"),
        ]
        if 1 <= int(number) <= 90:
            suggestions[0] = _item(
                f"近 {number} 天",
                f"最近 {number} 天各渠道的消耗和线索成本",
            )
        return {
            "prompt": f"「{number}」我不确定是计划 ID、时间范围还是筛选阈值，你想按哪种方式查？",
            "suggestions": _unique(suggestions),
        }

    return {
        "prompt": "这段内容我没太理解。你是想看消耗、线索成本，还是异常计划？",
        "suggestions": _unique([
            _item("消耗与线索成本", "上周各计划的消耗和线索成本是多少"),
            _item("线索成本异常", "最近 7 天有没有线索成本异常的计划"),
            _item("渠道点击率对比", "最近 7 天各渠道的点击率对比怎么样"),
        ]),
    }


_OBJECT_KEYS = (
    "plan_name", "creative_name", "channel_name", "channel", "ad_name",
    "account_name", "customer_name", "object_name", "name",
)


def _object_names(rows: list[dict[str, Any]] | None, limit: int = 2) -> list[str]:
    """从结果行里提取有代表性的对象名（计划/创意/渠道等），用于生成贴着数据的追问。"""
    names: list[str] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        value = ""
        for key in _OBJECT_KEYS:
            raw = row.get(key)
            if raw is None:
                continue
            text = str(raw).strip()
            if not text or text.lower() in {"none", "null", "nan"}:
                continue
            if len(text) > 28 or text.isdigit():
                continue
            value = text
            break
        if not value and rows:
            # 中文展示列常见为「计划」「创意」「渠道」等列名
            for key, raw in row.items():
                label = str(key)
                if any(tag in label for tag in ("计划", "创意", "素材", "渠道", "账户")):
                    text = str(raw or "").strip()
                    if text and len(text) <= 28 and not text.isdigit():
                        value = text
                        break
        if value and value not in names:
            names.append(value)
        if len(names) >= limit:
            break
    return names


def _range_prefix(date_start: str, date_end: str) -> str:
    start = (date_start or "").strip()
    end = (date_end or "").strip()
    if not start and not end:
        return ""
    if start and end and start != end:
        return f"{start} 到 {end} "
    return f"{start or end} "


_TIME_RE = re.compile(
    r"(最近\s*\d+\s*天|近\s*\d+\s*天|最近\s*(?:一周|1\s*周|一个月|30\s*天)"
    r"|今天|昨天|前天|上周|本周|这周|本月|上月|上个月|今年)"
)
_TIME_DIGIT_RE = re.compile(r"(最近|近)\s*(\d+)\s*天")

_METRIC_TERMS = (
    ("转化率", ("转化率", "cvr")),
    ("线索成本", ("线索成本", "cpl")),
    ("点击率", ("点击率", "ctr")),
    ("投产比", ("投产比", "roi")),
    ("曝光量", ("曝光量", "曝光", "展现")),
    ("消耗", ("消耗", "花费", "预算")),
    ("线索数", ("线索数", "线索量", "leads")),
    ("成交额", ("成交额", "成交", "gmv")),
    ("点击量", ("点击量",)),
)

_QUOTED_RE = re.compile(r"[「“\"《【]([^」”\"》】]{2,24})[」”\"》】]")
_NAMED_OBJ_RE = re.compile(r"(计划|创意|素材)\s*[#＃]?\s*([A-Za-z0-9][A-Za-z0-9_\-]{0,20})")
_NUMBERED_PLAN_RE = re.compile(r"(计划|创意)\s*[#＃]?\s*(\d{1,8})")
_STOP_SUBJECTS = {
    "素材", "创意", "计划", "渠道", "消耗", "线索", "成本", "转化", "点击",
    "排名", "数据", "明细", "整体", "账户", "投放", "优化", "分析", "为什么",
    "怎么", "素材点击率", "转化链路", "定向人群",
}


def _time_prefix(question: str, report: str = "", date_start: str = "", date_end: str = "") -> str:
    prefix = _range_prefix(date_start, date_end)
    if prefix:
        return prefix
    for text in (question or "", report or ""):
        match = _TIME_RE.search(text)
        if match:
            phrase = re.sub(r"\s+", " ", match.group(1)).strip()
            phrase = _TIME_DIGIT_RE.sub(r"\1 \2 天", phrase)
            return f"{phrase} "
    return "最近 7 天 "


def _focus_metric(text: str) -> str:
    lowered = (text or "").lower()
    best_pos = -1
    best_len = -1
    best = ""
    for label, terms in _METRIC_TERMS:
        for term in terms:
            pos = lowered.find(term)
            if pos < 0:
                continue
            if best_pos < 0 or pos < best_pos or (pos == best_pos and len(term) > best_len):
                best_pos = pos
                best_len = len(term)
                best = label
    return best


def _combined_metric(question: str, report: str, default: str = "消耗和线索成本") -> str:
    text = f"{question}\n{report}".lower()
    if ("消耗" in text or "花费" in text) and ("线索" in text or "成本" in text):
        return "消耗和线索成本"
    return _focus_metric(question) or _focus_metric(report) or default


def _answer_focus(question: str, report: str, answer_shape: str = "") -> str:
    shape = (answer_shape or "").strip().lower()
    if shape in {"trend", "rank", "diagnose"}:
        return shape
    text = f"{question or ''}\n{report or ''}"
    if any(term in text for term in ("原因", "为什么", "导致", "由于", "归因", "排查", "诊断", "问题出", "检查")):
        return "diagnose"
    if any(
        term in text
        for term in ("趋势", "走势", "按天", "每天", "逐日", "变化", "波动", "环比", "下降", "上升", "下滑", "增长", "减少", "提升")
    ):
        return "trend"
    if any(term in text for term in ("最高", "最低", "排名", "最差", "最好", "第一", "前三", "top")):
        return "rank"
    return ""


def _subjects_from_text(text: str, limit: int = 4) -> list[str]:
    if not text:
        return []
    candidates: list[tuple[int, str]] = []
    for match in _QUOTED_RE.finditer(text):
        candidates.append((match.start(), match.group(1)))
    for channel in _CHANNEL_WORDS:
        for match in re.finditer(re.escape(channel), text):
            candidates.append((match.start(), channel))
    for match in _NAMED_OBJ_RE.finditer(text):
        candidates.append((match.start(), f"{match.group(1)}{match.group(2)}"))
    for match in _NUMBERED_PLAN_RE.finditer(text):
        candidates.append((match.start(), f"{match.group(1)} {match.group(2)}"))
    candidates.sort(key=lambda pair: pair[0])

    found: list[str] = []
    for _, raw in candidates:
        value = raw.strip().strip("「」“”\"'《》【】")
        if not value or len(value) > 24 or value in _STOP_SUBJECTS or value in found:
            continue
        if any(term in value for term in ("素材点击率",)):
            continue
        found.append(value)
        if len(found) >= limit:
            break
    return found


def _collect_subjects(
    question: str,
    report: str = "",
    *,
    rows: list[dict[str, Any]] | None = None,
    anomalies: list[dict[str, Any]] | None = None,
    limit: int = 4,
) -> list[str]:
    found: list[str] = []

    def add(value: str) -> None:
        cleaned = _display_object(value.strip())[0] if value else ""
        if cleaned and cleaned not in found:
            found.append(cleaned)

    for name in _object_names(rows or [], limit):
        add(name)
    for anomaly in anomalies or []:
        raw = str(anomaly.get("object") or "").strip()
        if raw:
            add(raw)
    for name in _subjects_from_text(report):
        add(name)
    for name in _subjects_from_text(question):
        add(name)
    return found[:limit]


def _context_follow_up(
    question: str,
    report: str,
    *,
    rows: list[dict[str, Any]] | None,
    date_start: str = "",
    date_end: str = "",
    answer_shape: str = "",
    anomalies: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """基于本轮真实结果、时间范围、回答对象给追问，避免每轮都是固定的「最近 7 天」。"""
    if not _object_names(rows or []):
        return None
    names = _collect_subjects(question, report, rows=rows, anomalies=anomalies)
    if not names:
        return None
    top1 = names[0]
    top2 = names[1] if len(names) > 1 else ""
    prefix = _time_prefix(question, report, date_start, date_end)
    metric = _combined_metric(question, report)
    anomaly_metric = "线索成本" if metric == "消耗和线索成本" else metric
    focus = _answer_focus(question, report, answer_shape)
    suggestions: list[dict[str, str]] = []
    if top2:
        suggestions.append(_item("对比前两名", f"{prefix}对比 {top1} 和 {top2} 的{metric}"))

    if metric == "转化率":
        drill_metric = "点击率和转化率"
    elif metric == "线索成本":
        drill_metric = "点击率和线索成本"
    elif metric == "消耗和线索成本":
        drill_metric = "消耗和线索成本"
    else:
        drill_metric = f"点击率和{metric}"
    suggestions.append(
        _item(f"拆解{top1}" if len(top1) <= 8 else "拆解头部对象", f"{prefix}{top1} 的素材{drill_metric}")
    )

    if focus == "trend":
        suggestions.insert(0, _item("看最大波动日", f"{prefix}按天对比各渠道的{metric}变化"))
    elif focus == "diagnose":
        suggestions.insert(0, _item("查同渠道计划", f"{prefix}同渠道各计划的{metric}排名"))
    else:
        suggestions.append(_item("看异常计划", f"{prefix}有没有{anomaly_metric}异常的计划"))
    if len(suggestions) < 3:
        suggestions.append(_item("按天看变化", f"{prefix}{top1} 按天看{metric}变化"))

    gap = "差距" if metric == "消耗和线索成本" else f"{metric}差距"
    action = f"继续拆解「{top1}」的素材、定向和转化链路，定位{gap}来源"
    return {"prompt": _ask(action), "suggestions": _unique(suggestions)}


def _creative_follow_up(question: str, report: str, prefix: str, subjects: list[str]) -> dict[str, Any]:
    subject = subjects[0] if subjects else ""
    metric = _focus_metric(question)
    if not metric:
        if "点击率" in report.lower() or "ctr" in report.lower():
            metric = "点击率"
        else:
            metric = _focus_metric(report) or "点击率"
    labels = [
        f"素材{metric}排名",
        "低点击率素材" if metric == "点击率" else f"低{metric}素材",
        "素材线索成本对比",
    ]
    bodies = [
        f"各创意的{metric}排名",
        f"{metric}最低的创意有哪些",
        "各创意的线索成本对比",
    ]
    items = [
        _item(_lbl(subject, label), f"{prefix}{subject}{body}" if subject else f"{prefix}{body}")
        for label, body in zip(labels, bodies)
    ]
    return {
        "prompt": _ask_prompt(
            subject,
            "继续拆解素材、定向和转化链路，定位问题来源",
            "基于你账户的实际数据进一步定位是素材、定向还是转化链路的问题",
        ),
        "suggestions": _unique(items),
    }


def _targeting_follow_up(question: str, report: str, prefix: str, subjects: list[str]) -> dict[str, Any]:
    subject = subjects[0] if subjects else ""
    metric = _focus_metric(question) or _focus_metric(report) or "线索成本"
    if _planish(subject):
        items = [
            _item(_lbl(subject, "人群转化率"), f"{prefix}{subject} 的定向人群转化率"),
            _item(_lbl(subject, "素材诊断"), f"{prefix}{subject} 的素材点击率和{metric}"),
            _item("同渠道计划", f"{prefix}{subject} 同渠道其他计划的{metric}对比"),
        ]
    else:
        first_label = "渠道线索成本" if metric == "线索成本" else f"渠道{metric}"
        if _is_channel_subject(subject):
            first_q = f"{prefix}{subject}和其他渠道的{metric}对比"
            second_q = f"{prefix}{subject}线索成本最高的计划有哪些"
            third_q = f"{prefix}{subject}各定向人群的转化率对比"
        elif subject:
            first_q = f"{prefix}{subject} 各渠道的{metric}对比"
            second_q = f"{prefix}{subject} 线索成本最高的计划有哪些"
            third_q = f"{prefix}{subject} 各定向人群的转化率对比"
        else:
            first_q = f"{prefix}各渠道的{metric}对比"
            second_q = f"{prefix}线索成本最高的计划有哪些"
            third_q = f"{prefix}各定向人群的转化率对比"
        items = [
            _item(_lbl(subject, first_label), first_q),
            _item(_lbl(subject, "高成本计划"), second_q),
            _item(_lbl(subject, "人群转化率"), third_q),
        ]
    return {
        "prompt": _ask_prompt(
            subject,
            "继续看是定向、素材还是转化链路拖累了成本",
            "基于你账户的实际数据，继续看是定向、素材还是转化链路拖累了成本",
        ),
        "suggestions": _unique(items),
    }


def _channel_follow_up(question: str, report: str, prefix: str, subjects: list[str]) -> dict[str, Any]:
    metric = _focus_metric(question) or _focus_metric(report) or "线索成本"
    first = subjects[0] if subjects else ""
    second = subjects[1] if len(subjects) > 1 else ""
    first_label = "渠道线索成本" if metric == "线索成本" else f"渠道{metric}"
    if second:
        first_q = f"{prefix}对比 {first} 和 {second} 的{metric}"
    elif first:
        first_q = f"{prefix}{first}和其他渠道的{metric}对比"
    else:
        first_q = f"{prefix}各渠道的{metric}对比"
    if first:
        second_q = f"{prefix}{first}各计划的转化率排名"
        third_q = f"{prefix}{first}和其他渠道的消耗对比"
    else:
        second_q = f"{prefix}各渠道的转化率对比"
        third_q = f"{prefix}各渠道的消耗对比"
    second_label = "渠道转化率" if metric != "转化率" else "渠道线索成本"
    third_label = "渠道消耗对比" if metric != "消耗" else "渠道投产比"
    items = [
        _item(first_label, first_q),
        _item(second_label, second_q),
        _item(third_label, third_q),
    ]
    return {
        "prompt": _ask_prompt(first, "继续拆到计划和素材，看看渠道差距出在哪一环", "继续拆到计划和素材，看看渠道差距出在哪一环"),
        "suggestions": _unique(items),
    }


def _conversion_follow_up(question: str, report: str, prefix: str, subjects: list[str]) -> dict[str, Any]:
    subject = subjects[0] if subjects else ""
    metric = _focus_metric(question) or _focus_metric(report)
    if not metric or metric == "消耗":
        metric = "转化率"
    rank_word = "最高" if metric == "线索成本" else "最低"
    focus = _answer_focus(question, report)
    report_lower = report.lower()
    if subject and _planish(subject):
        items = [
            _item(_lbl(subject, "素材拆解"), f"{prefix}{subject} 的素材点击率和{metric}"),
            _item(_lbl(subject, "按天趋势"), f"{prefix}{subject} 按天看{metric}变化"),
            _item("同渠道对比", f"{prefix}{subject} 同渠道其他计划的{metric}对比"),
        ]
    elif subject and _is_channel_subject(subject):
        items = [
            _item(_lbl(subject, "有消耗无线索"), f"{prefix}{subject}哪些计划有消耗但没有线索"),
            _item(_lbl(subject, f"{metric}{rank_word}计划"), f"{prefix}{subject}{metric}{rank_word}的计划有哪些"),
            _item(_lbl(subject, f"渠道{metric}"), f"{prefix}{subject}和其他渠道的{metric}对比"),
        ]
    elif subject:
        items = [
            _item(_lbl(subject, "相关计划"), f"{prefix}{subject} 相关计划里哪些有消耗但没有线索"),
            _item(_lbl(subject, f"{metric}{rank_word}计划"), f"{prefix}{subject} {metric}{rank_word}的计划有哪些"),
            _item(_lbl(subject, f"渠道{metric}"), f"{prefix}{subject} 和其他渠道的{metric}对比"),
        ]
    elif focus == "trend":
        items = [
            _item(f"按天看{metric}", f"{prefix}按天看{metric}变化"),
            _item(f"{metric}{rank_word}计划", f"{prefix}{metric}{rank_word}的计划有哪些"),
            _item("有消耗无线索", f"{prefix}哪些计划有消耗但没有线索"),
        ]
    elif focus == "diagnose" or any(term in report_lower for term in ("落地页", "表单", "私信", "检查", "拆解")):
        items = [
            _item(f"{metric}{rank_word}计划", f"{prefix}{metric}{rank_word}的计划有哪些"),
            _item("拆解转化链路", f"{prefix}{metric}{rank_word}计划的落地页、表单和私信拆解"),
            _item("有消耗无线索", f"{prefix}哪些计划有消耗但没有线索"),
        ]
    else:
        items = [
            _item("有消耗无线索", f"{prefix}哪些计划有消耗但没有线索"),
            _item(f"{metric}{rank_word}计划", f"{prefix}{metric}{rank_word}的计划有哪些"),
            _item("渠道线索成本" if metric == "线索成本" else f"渠道{metric}", f"{prefix}各渠道的{metric}对比"),
        ]
    if metric == "线索成本":
        active = "继续拆到计划和渠道，看看线索成本差距出在哪一环"
        fallback = active
    else:
        active = "继续看落地页、表单和私信链路，定位转化流失在哪一步"
        fallback = active
    return {
        "prompt": _ask_prompt(subject, active, fallback),
        "suggestions": _unique(items),
    }


def _report_follow_up(question: str, report: str, prefix: str, subjects: list[str]) -> dict[str, Any]:
    subject = subjects[0] if subjects else ""
    metric = _focus_metric(question) or _focus_metric(report) or "线索成本"
    span = prefix.strip()
    first = (
        f"{prefix}{subject} 的投放日报"
        if subject
        else ("生成昨日投放日报" if span == "最近 7 天" else f"生成{span}投放日报")
    )
    second = (
        f"{prefix}{subject}有没有{metric}异常的计划"
        if subject
        else f"{prefix}有没有{metric}异常的计划"
    )
    third = (
        f"{prefix}{subject}的消耗环比变化"
        if subject
        else f"{prefix}各渠道的消耗环比变化"
    )
    items = [
        _item(_lbl(subject, "投放日报" if subject else "昨日投放日报"), first),
        _item(_lbl(subject, f"{metric}异常"), second),
        _item(_lbl(subject, "消耗环比上周"), third),
    ]
    return {
        "prompt": _ask_prompt(
            subject,
            "继续看异常计划和渠道变化，帮你补上下一步动作",
            "继续看异常计划和渠道变化，帮你补上下一步动作",
        ),
        "suggestions": _unique(items),
    }


def _anomaly_topic_follow_up(question: str, report: str, prefix: str, subjects: list[str]) -> dict[str, Any]:
    subject = subjects[0] if subjects else ""
    metric = _focus_metric(question) or _focus_metric(report) or "线索成本"
    focus = _answer_focus(question, report)
    first = (
        f"{prefix}{subject}有没有{metric}异常的计划"
        if subject
        else f"{prefix}有没有{metric}异常的计划"
    )
    second = (
        f"{prefix}{subject}哪些计划消耗高但转化率低"
        if subject
        else f"{prefix}哪些计划消耗高但转化率低"
    )
    third = (
        f"{prefix}{subject}按天看{metric}变化"
        if subject
        else f"{prefix}按天看{metric}变化"
    )
    items = [
        _item(_lbl(subject, f"{metric}异常"), first),
        _item(_lbl(subject, "高消耗低转化"), second),
        _item(_lbl(subject, "波动趋势"), third),
    ]
    if focus == "trend":
        items.insert(0, items.pop())
    return {
        "prompt": _ask_prompt(
            subject,
            "继续拆到计划、素材和转化链路，定位这次波动的来源",
            "继续拆到计划、素材和转化链路，定位这次波动的来源",
        ),
        "suggestions": _unique(items),
    }


def _cost_follow_up(question: str, report: str, prefix: str, subjects: list[str]) -> dict[str, Any]:
    subject = subjects[0] if subjects else ""
    metric = _combined_metric(question, report, "消耗和线索成本")
    anomaly_metric = "线索成本" if metric == "消耗和线索成本" else metric
    if _planish(subject):
        items = [
            _item(_lbl(subject, "素材拆解"), f"{prefix}{subject} 的素材点击率和{metric}"),
            _item(_lbl(subject, "按天看变化"), f"{prefix}{subject} 按天看{metric}变化"),
            _item("同渠道对比", f"{prefix}{subject} 同渠道其他计划的{metric}对比"),
        ]
    else:
        first_label = "计划消耗与线索成本" if metric == "消耗和线索成本" else f"计划{metric}"
        if subject:
            first_q = f"{prefix}{subject}各计划的{metric}"
            second_q = f"{prefix}{subject}有没有{anomaly_metric}异常的计划"
            third_q = f"{prefix}{subject}投产比最差的三个计划"
        else:
            first_q = f"{prefix}各计划的{metric}"
            second_q = f"{prefix}有没有{anomaly_metric}异常的计划"
            third_q = f"{prefix}投产比最差的三个计划"
        items = [
            _item(_lbl(subject, first_label), first_q),
            _item(_lbl(subject, f"{anomaly_metric}异常"), second_q),
            _item(_lbl(subject, "投产比最差计划"), third_q),
        ]
    return {
        "prompt": _ask_prompt(
            subject,
            "按计划、素材和渠道继续拆解，看看成本差异来自哪里",
            "按计划、素材和渠道继续拆解，看看成本差异来自哪里",
        ),
        "suggestions": _unique(items),
    }


def _plan_follow_up(question: str, report: str, prefix: str, subjects: list[str]) -> dict[str, Any]:
    subject = subjects[0] if subjects else ""
    metric = _combined_metric(question, report, "消耗和线索成本")
    if _planish(subject):
        items = [
            _item(_lbl(subject, "素材拆解"), f"{prefix}{subject} 的素材点击率和{metric}"),
            _item(_lbl(subject, "按天看变化"), f"{prefix}{subject} 按天看{metric}变化"),
            _item("同渠道对比", f"{prefix}{subject} 同渠道其他计划的{metric}对比"),
        ]
    else:
        first_label = "计划消耗与线索成本" if metric == "消耗和线索成本" else f"计划{metric}"
        first_q = f"{prefix}{subject}各计划的{metric}" if subject else f"{prefix}各计划的{metric}"
        second_q = (
            f"{prefix}{subject}哪些计划有消耗但没有线索"
            if subject
            else f"{prefix}哪些计划有消耗但没有线索"
        )
        third_q = f"{prefix}{subject}各计划的投产比排名" if subject else f"{prefix}各计划的投产比排名"
        items = [
            _item(_lbl(subject, first_label), first_q),
            _item(_lbl(subject, "低效计划"), second_q),
            _item(_lbl(subject, "计划投产比排名"), third_q),
        ]
    return {
        "prompt": _ask_prompt(
            subject,
            "继续拆到素材和渠道，看看计划之间的差距来自哪里",
            "继续拆到素材和渠道，看看计划之间的差距来自哪里",
        ),
        "suggestions": _unique(items),
    }


def _marketing_follow_up(question: str, report: str, prefix: str, subjects: list[str]) -> dict[str, Any]:
    subject = subjects[0] if subjects else ""
    metric = _combined_metric(question, report, "消耗和线索成本")
    anomaly_metric = "线索成本" if metric == "消耗和线索成本" else metric
    if _planish(subject):
        items = [
            _item(_lbl(subject, "素材拆解"), f"{prefix}{subject} 的素材点击率和{metric}"),
            _item(_lbl(subject, "按天看变化"), f"{prefix}{subject} 按天看{metric}变化"),
            _item("同渠道对比", f"{prefix}{subject} 同渠道其他计划的{metric}对比"),
        ]
    else:
        first_q = f"{prefix}{subject}各计划的{metric}" if subject else f"{prefix}各计划的{metric}"
        second_q = (
            f"{prefix}{subject}有没有{anomaly_metric}异常的计划"
            if subject
            else f"{prefix}有没有{anomaly_metric}异常的计划"
        )
        third_q = (
            f"{prefix}{subject}的点击率对比"
            if subject
            else f"{prefix}各渠道的点击率对比"
        )
        items = [
            _item(_lbl(subject, "计划消耗与线索成本" if metric == "消耗和线索成本" else f"计划{metric}"), first_q),
            _item(_lbl(subject, f"{anomaly_metric}异常"), second_q),
            _item(_lbl(subject, "渠道点击率对比"), third_q),
        ]
    return {
        "prompt": _ask_prompt(
            subject,
            "继续拆解素材、定向和转化链路，定位问题来源",
            "基于你账户的实际数据进一步定位是素材、定向还是转化链路的问题",
        ),
        "suggestions": _unique(items),
    }


def build(
    question: str,
    *,
    intent: str = "in_scope",
    report: str = "",
    anomalies: list[dict[str, Any]] | None = None,
    action_type: str = "",
    rows: list[dict[str, Any]] | None = None,
    columns: list[str] | None = None,
    date_start: str = "",
    date_end: str = "",
    answer_shape: str = "",
) -> dict[str, Any]:
    """返回 ``{"prompt": str, "suggestions": [{"label", "question"}]}``。"""
    question = (question or "").strip()
    report = (report or "").strip()
    text = f"{question}\n{report}"

    if action_type or intent == "unsafe":
        return {"prompt": "", "suggestions": []}
    if question.lower() in _GREETINGS:
        return {"prompt": "", "suggestions": []}

    if anomalies:
        payload = _anomaly_follow_up(
            anomalies[0],
            prefix=_time_prefix(question, report, date_start, date_end),
            metric_focus=_focus_metric(question) or _focus_metric(report),
        )
        if payload:
            return payload

    # 只有平台名、没有投放语义的问题（如“抖音明天天气”）不拉回投放。
    if not _has(text, _MARKETING_TERMS):
        return {"prompt": "", "suggestions": []}

    # 本轮有真实结果对象时：追问直接引用实际时间范围和头部对象，点一下就能接着分析
    contextual = _context_follow_up(
        question,
        report,
        rows=rows,
        date_start=date_start,
        date_end=date_end,
        answer_shape=answer_shape,
        anomalies=anomalies,
    )
    if contextual:
        return contextual

    prefix = _time_prefix(question, report, date_start, date_end)
    subjects = _collect_subjects(question, report, rows=rows, anomalies=anomalies)

    if _has(text, _CREATIVE_TERMS):
        return _creative_follow_up(question, report, prefix, subjects)

    if _has(text, _TARGETING_TERMS):
        return _targeting_follow_up(question, report, prefix, subjects)

    if _has(text, _CONVERSION_TERMS):
        return _conversion_follow_up(question, report, prefix, subjects)

    if _has(text, _CHANNEL_TERMS):
        return _channel_follow_up(question, report, prefix, subjects)

    if _has(text, _REPORT_TERMS):
        return _report_follow_up(question, report, prefix, subjects)

    if _has(text, _ANOMALY_TERMS):
        return _anomaly_topic_follow_up(question, report, prefix, subjects)

    if _has(text, _COST_TERMS):
        return _cost_follow_up(question, report, prefix, subjects)

    if _has(text, _PLAN_TERMS):
        return _plan_follow_up(question, report, prefix, subjects)

    if _has(text, _MARKETING_TERMS):
        return _marketing_follow_up(question, report, prefix, subjects)

    # 与投放无关的通用问题不强行把话题拉回投放。
    return {"prompt": "", "suggestions": []}
