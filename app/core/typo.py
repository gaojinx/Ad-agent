"""投放域短问句错别字 / 同音字容错。

两条保守规则，只改投放领域词表和常见日期词，避免把正常中文改坏：

1. 高频错别字映射（人工整理，如「销耗→消耗」「点机率→点击率」「前台→前天」）；
2. 极短输入（去标点后不超过 6 个字）与领域词表长度相同、仅差 1 个字且唯一匹配时纠正
   （如「前台→前天」「投厂比→投产比」）。

任何一步都跳过 URL / 英文 / 数字片段；"前台" 只有不作为「前台业务/部门」等词出现时才纠正。
"""

from __future__ import annotations

import re
from functools import lru_cache

# 高频错别字 / 同音字 / 形近字 → 标准投放词
_TYPO_MAP: tuple[tuple[str, str], ...] = (
    # 时间词
    ("前台", "前天"),
    ("作天", "昨天"),
    ("昨夭", "昨天"),
    ("左天", "昨天"),
    ("今夭", "今天"),
    ("前夭", "前天"),
    ("上洲", "上周"),
    ("本洲", "本周"),
    # 平台渠道
    ("抖阴", "抖音"),
    ("斗音", "抖音"),
    ("抖英", "抖音"),
    ("块手", "快手"),
    ("快首", "快手"),
    ("小红数", "小红书"),
    ("小虹书", "小红书"),
    # 指标与字段
    ("销耗", "消耗"),
    ("消毫", "消耗"),
    ("小耗", "消耗"),
    ("肖耗", "消耗"),
    ("花废", "花费"),
    ("成笨", "成本"),
    ("城本", "成本"),
    ("线锁", "线索"),
    ("先索", "线索"),
    ("县索", "线索"),
    ("点机率", "点击率"),
    ("点击律", "点击率"),
    ("点率", "点击率"),
    ("点机", "点击"),
    ("暴光", "曝光"),
    ("曝广", "曝光"),
    ("展先", "展现"),
    ("转画率", "转化率"),
    ("转画律", "转化率"),
    ("转化律", "转化率"),
    ("转化绿", "转化率"),
    ("转画", "转化"),
    ("投厂比", "投产比"),
    ("头产比", "投产比"),
    ("投产笔", "投产比"),
    ("投产毕", "投产比"),
    ("千次暴光成本", "千次曝光成本"),
    ("千次展先成本", "千次曝光成本"),
    # 投放业务词
    ("计画", "计划"),
    ("记划", "计划"),
    ("去道", "渠道"),
    ("曲道", "渠道"),
    ("渠到", "渠道"),
    ("预蒜", "预算"),
    ("玉算", "预算"),
    ("预箅", "预算"),
    ("目表", "目标"),
    ("木标", "目标"),
    ("日抱", "日报"),
    ("周抱", "周报"),
    ("月抱", "月报"),
    ("欲警", "预警"),
    ("预井", "预警"),
    ("玉警", "预警"),
    ("寻检", "巡检"),
    ("巡捡", "巡检"),
    ("监空", "监控"),
    ("阈直", "阈值"),
    ("阀值", "阈值"),
    ("超表", "超标"),
    ("异长", "异常"),
    ("异尝", "异常"),
    ("调正", "调整"),
    ("设制", "设置"),
    ("察看", "查看"),
    ("运型", "运行"),
    ("光告", "广告"),
    ("投房", "投放"),
    ("创艺", "创意"),
)

# 这些常见词不参与“差一个字”的模糊纠正，防止「计算→计划」之类误改
_PROTECTED_SHORT_WORDS = frozenset(
    {
        "计算", "合计", "统计", "汇总", "日期", "时间", "多少", "哪些", "什么",
        "怎么", "如何", "为何", "请问", "帮我", "帮忙", "现在", "目前", "今天",
        "明天", "后天", "昨天", "前天", "整体", "其他", "所有", "全部", "没有",
        "因为", "所以", "但是", "不过", "如果", "然后", "可以", "需要", "知道",
        "告诉", "一下", "一个", "两个", "三个", "几个", "最近", "本月", "本周",
        "上周", "这周", "本月", "上月", "直接", "继续", "重新", "分析", "数据",
    }
)

# "前台" 作为普通词（前厅/前台业务）出现时不纠正
_FRONT_DESK_GUARD = ("业务", "部门", "人员", "客服", "接待", "前厅")

_BASE_LEXICON: tuple[str, ...] = (
    "投放", "计划", "消耗", "花费", "成本", "线索", "曝光", "展现", "点击", "转化",
    "成交", "渠道", "创意", "素材", "预算", "日报", "周报", "月报", "异常", "超标",
    "广告", "抖音", "快手", "小红书", "投产比", "点击率", "转化率", "线索成本",
    "千次曝光成本", "千次展现成本", "目标", "预警", "巡检", "监控", "阈值", "分析",
    "诊断", "优化", "趋势", "对比", "排名", "明细", "汇总", "脚本", "任务", "定时",
    "提醒", "规则", "数据表", "指标", "技能", "知识", "报表", "报告", "账户",
    "今天", "昨天", "前天", "今日", "昨日", "前日", "上周", "本周", "这周", "本月",
    "上月", "最近",
)

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_PUNCT_RE = re.compile(r"[\s，,。.？?！!~～、;；:：\"'“”‘’()（）\[\]【】]+")


def _edit_distance_one(left: str, right: str) -> bool:
    """两个等长字符串是否只差一个字符。"""
    if len(left) != len(right):
        return False
    diff = 0
    for a, b in zip(left, right):
        if a != b:
            diff += 1
            if diff > 1:
                return False
    return diff == 1


@lru_cache(maxsize=1)
def _lexicon() -> frozenset[str]:
    words = {word.lower() for word in _BASE_LEXICON}
    try:
        from app.core.meta_store import load_metrics_config

        for key, metric in load_metrics_config().items():
            words.add(str(key).lower())
            names = [metric.get("display_name") or ""]
            names.extend(metric.get("aliases") or [])
            for name in names:
                text = str(name or "").strip().lower()
                if len(text) >= 2:
                    words.add(text)
    except Exception:  # noqa: BLE001 - 词表加载失败不影响主流程
        pass
    # 只保留中文/英文短词，避免把整句当词
    return frozenset(word for word in words if 2 <= len(word) <= 6)


def _apply_typo_map(text: str) -> tuple[str, list[tuple[str, str]]]:
    fixes: list[tuple[str, str]] = []
    # 长词优先，避免「点机率」先被「点机」截断
    for wrong, right in sorted(_TYPO_MAP, key=lambda pair: len(pair[0]), reverse=True):
        if wrong not in text:
            continue
        if wrong == "前台" and any(guard in text for guard in _FRONT_DESK_GUARD):
            continue
        text = text.replace(wrong, right)
        fixes.append((wrong, right))
    return text, fixes


def _apply_short_fuzzy(text: str) -> tuple[str, list[tuple[str, str]]]:
    compact = _PUNCT_RE.sub("", text).lower()
    if not compact or len(compact) > 6:
        return text, []
    lexicon = _lexicon()
    if compact in lexicon or compact in _PROTECTED_SHORT_WORDS:
        return text, []
    # 只做整句等长差一字、唯一候选的模糊纠正
    candidates = [word for word in lexicon if _edit_distance_one(compact, word)]
    if len(candidates) != 1:
        return text, []
    target = candidates[0]
    # 保留原句标点/大小写结构，只替换紧凑内容
    pattern = re.compile(r"[\s，,。.？?！!~～、;；:：\"'“”‘’()（）\[\]【】]*".join(map(re.escape, text.strip())))
    replaced = pattern.sub(target, text, count=1)
    if replaced == text:
        replaced = target
    return replaced, [(text.strip(), target)]


def correct(text: str) -> tuple[str, list[tuple[str, str]]]:
    """纠正投放域常见错别字，返回 (纠正后的文本, [(原词, 纠正词), ...])。"""
    raw = (text or "").strip()
    if not raw:
        return text, []
    # 含链接的整句不纠正，保留 URL 原样
    if _URL_RE.search(raw):
        return text, []
    fixed, fixes = _apply_typo_map(raw)
    if fixes:
        return fixed, fixes
    fixed, fuzzy_fixes = _apply_short_fuzzy(fixed)
    return fixed, fuzzy_fixes
