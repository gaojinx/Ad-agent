"""根据本轮问句和结果生成上下文追问与下一步问题。

这里只做轻量、可解释的关键词与结果路由，不额外调用 LLM：
- 有异常对象时，优先围绕该对象拆素材 / 定向 / 转化链路；
- 没有异常时，按素材、定向、渠道、转化、成本等主题给下一步动作；
- 与投放无关的通用问题不强行追问，避免每轮都塞同一组示例。
"""

from __future__ import annotations

import re
from typing import Any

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


def _display_object(obj: str) -> tuple[str, bool]:
    """把库里的英文渠道码显示成中文；返回 (展示名, 是否为渠道)。"""
    parts = obj.split("-")
    key = parts[0].strip().lower()
    if key in _CHANNEL_NAMES:
        parts[0] = _CHANNEL_NAMES[key]
        return "-".join(parts), len(parts) == 1
    return obj, False


def _item(label: str, question: str) -> dict[str, str]:
    return {"label": label, "question": question}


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
        result.append({"label": item["label"].strip(), "question": question})
    return result[:3]


def _anomaly_follow_up(anomaly: dict[str, Any]) -> dict[str, Any] | None:
    raw_obj = str(anomaly.get("object") or "").strip()
    if not raw_obj:
        return None
    obj, is_channel = _display_object(raw_obj)
    metric = str(
        anomaly.get("metric_label")
        or anomaly.get("metric_name")
        or anomaly.get("metric")
        or "指标"
    ).strip()
    if is_channel:
        suggestions = [
            _item("渠道素材", f"{obj} 最近 7 天的素材点击率和线索成本"),
            _item("渠道内计划", f"{obj} 最近 7 天各计划的点击率和消耗"),
            _item("查转化链路", f"{obj} 最近 7 天的转化率和线索成本"),
        ]
    else:
        channel = obj.split("-", 1)[0] if "-" in obj else ""
        suggestions = [
            _item("继续拆解", f"{obj} 最近 7 天的素材消耗和线索成本"),
            _item("查转化链路", f"{obj} 最近 7 天的转化率和线索成本"),
        ]
        if channel:
            suggestions.insert(1, _item("看同渠道计划", f"{channel} 最近 7 天各计划的线索成本"))
        else:
            suggestions.insert(1, _item("看同类计划", "最近 7 天各计划的线索成本排名"))
    return {
        "prompt": f"需要我继续拆解「{obj}」的素材、定向和转化链路，定位{metric}异常的原因吗？",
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


def build(
    question: str,
    *,
    intent: str = "in_scope",
    report: str = "",
    anomalies: list[dict[str, Any]] | None = None,
    action_type: str = "",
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
        payload = _anomaly_follow_up(anomalies[0])
        if payload:
            return payload

    # 只有平台名、没有投放语义的问题（如“抖音明天天气”）不拉回投放。
    if not _has(text, _MARKETING_TERMS):
        return {"prompt": "", "suggestions": []}

    if _has(text, _CREATIVE_TERMS):
        return {
            "prompt": "需要我基于你账户的实际数据进一步定位是素材、定向还是转化链路的问题吗？",
            "suggestions": _unique([
                _item("素材点击率排名", "最近 7 天各创意的点击率排名"),
                _item("低点击率素材", "最近 7 天点击率最低的创意有哪些"),
                _item("素材线索成本对比", "最近 7 天各创意的线索成本对比"),
            ]),
        }

    if _has(text, _TARGETING_TERMS):
        return {
            "prompt": "需要我基于你账户的实际数据，继续看是定向、素材还是转化链路拖累了成本吗？",
            "suggestions": _unique([
                _item("渠道线索成本", "最近 7 天各渠道的线索成本对比"),
                _item("高成本计划", "最近 7 天线索成本最高的计划有哪些"),
                _item("渠道转化率", "最近 7 天各渠道的转化率对比"),
            ]),
        }

    if _has(text, _CHANNEL_TERMS):
        return {
            "prompt": "需要我继续拆到计划和素材，看看渠道差距出在哪一环吗？",
            "suggestions": _unique([
                _item("渠道线索成本", "最近 7 天各渠道的线索成本对比"),
                _item("渠道转化率", "最近 7 天各渠道的转化率对比"),
                _item("渠道消耗对比", "最近 7 天各渠道的消耗对比"),
            ]),
        }

    if _has(text, _CONVERSION_TERMS):
        return {
            "prompt": "需要我继续看落地页、表单和私信链路，定位转化流失在哪一步吗？",
            "suggestions": _unique([
                _item("有消耗无线索", "最近 7 天哪些计划有消耗但没有线索"),
                _item("转化率最低计划", "最近 7 天转化率最低的计划有哪些"),
                _item("渠道线索成本", "最近 7 天各渠道的线索成本对比"),
            ]),
        }

    if _has(text, _REPORT_TERMS):
        return {
            "prompt": "需要我继续看异常计划和渠道变化，帮你补上下一步动作吗？",
            "suggestions": _unique([
                _item("昨日投放日报", "生成昨日投放日报"),
                _item("线索成本异常", "最近 7 天有没有线索成本异常的计划"),
                _item("消耗环比上周", "本周各渠道消耗和上周比变化如何"),
            ]),
        }

    if _has(text, _ANOMALY_TERMS):
        return {
            "prompt": "需要我继续拆到计划、素材和转化链路，定位这次波动的来源吗？",
            "suggestions": _unique([
                _item("线索成本异常", "最近 7 天有没有线索成本异常的计划"),
                _item("高消耗低转化", "最近 7 天哪些计划消耗高但转化率低"),
                _item("消耗环比上周", "本周各渠道消耗和上周比变化如何"),
            ]),
        }

    if _has(text, _COST_TERMS):
        return {
            "prompt": "需要我按计划、素材和渠道继续拆解，看看成本差异来自哪里吗？",
            "suggestions": _unique([
                _item("计划消耗与线索成本", "上周各计划的消耗和线索成本是多少"),
                _item("线索成本异常", "最近 7 天有没有线索成本异常的计划"),
                _item("投产比最差计划", "上周投产比最差的三个计划是哪些"),
            ]),
        }

    if _has(text, _PLAN_TERMS):
        return {
            "prompt": "需要我继续拆到素材和渠道，看看计划之间的差距来自哪里吗？",
            "suggestions": _unique([
                _item("计划消耗与线索成本", "上周各计划的消耗和线索成本是多少"),
                _item("低效计划", "最近 7 天哪些计划有消耗但没有线索"),
                _item("计划投产比排名", "上周各计划的投产比排名"),
            ]),
        }

    if _has(text, _MARKETING_TERMS):
        return {
            "prompt": "需要我基于你账户的实际数据进一步定位是素材、定向还是转化链路的问题吗？",
            "suggestions": _unique([
                _item("计划消耗与线索成本", "上周各计划的消耗和线索成本是多少"),
                _item("线索成本异常", "最近 7 天有没有线索成本异常的计划"),
                _item("渠道点击率对比", "最近 7 天各渠道的点击率对比怎么样"),
            ]),
        }

    # 与投放无关的通用问题不强行把话题拉回投放。
    return {"prompt": "", "suggestions": []}
