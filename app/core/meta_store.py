"""表结构与指标口径元信息：yaml 加载、入库向量化、检索。

元信息量只有几十条，不引入独立向量库：MySQL 存 JSON 向量，numpy 做余弦相似度；
向量化优先 sentence-transformers，模型不可用时使用内置字符 n-gram 哈希向量，
不会退化成纯关键词检索。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import math
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import yaml
from sqlalchemy import text

from app.config import get_settings
from app.core import db

logger = logging.getLogger(__name__)

# 兜底检索时优先补充的核心指标
CORE_METRIC_KEYS = ("cost", "leads", "cpl", "ctr", "cvr", "roi")
# 向量维度不一致的提示只打印一次，避免刷日志
_dim_warning_emitted = False


@dataclass
class MetaDoc:
    meta_type: str
    meta_key: str
    display_name: str
    definition: str
    formula: str = ""
    threshold: float | None = None
    threshold_op: str = ""
    table_name: str = ""
    aliases: list[str] = field(default_factory=list)
    text: str = ""
    imported_at: str = ""
    source_file: str = ""
    columns_json: str = ""

    def to_context(self) -> str:
        if self.meta_type == "table":
            return f"[表] {self.text}"
        return f"[指标] {self.text}"


@lru_cache
def load_metrics_config() -> dict[str, dict[str, Any]]:
    path = get_settings().config_dir / "metrics.yaml"
    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}
    return data.get("metrics", {})


def platform_threshold(metric_key: str, channel: str) -> float | None:
    """按渠道取指标阈值覆盖（metrics.yaml 的 platforms 节），缺省回全局 threshold。

    不同投放平台的流量质量与竞争强度不同，CPL / ROI 盈亏线常有差异。
    metrics.yaml 里这样配（不配则全局生效，行为不变）::

        roi:
          threshold: 1.2
          platforms:
            douyin: {threshold: 1.3}
            kuaishou: {threshold: 1.1}
    """
    try:
        metric = load_metrics_config().get(metric_key) or {}
        override = (metric.get("platforms") or {}).get(str(channel or "").strip().lower()) or {}
        value = override.get("threshold")
        return float(value) if value is not None else None
    except Exception:  # noqa: BLE001 - 配置异常回退调用方的全局阈值
        return None


@lru_cache
def load_tables_config() -> dict[str, dict[str, Any]]:
    path = get_settings().config_dir / "tables.yaml"
    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}
    return data.get("tables", {})


@lru_cache
def load_column_meta_config() -> dict[str, dict[str, Any]]:
    path = get_settings().config_dir / "column_meta.yaml"
    try:
        with path.open("r", encoding="utf-8") as file:
            data = yaml.safe_load(file) or {}
    except OSError:
        return {}
    return data.get("columns", {}) or {}


def build_column_meta(columns: list[str]) -> list[dict[str, Any]]:
    """按「指标口径优先 → 非指标列 yaml → 兜底原样」生成前端列头元数据。"""
    metrics = load_metrics_config()
    tables_meta = load_column_meta_config()
    items: list[dict[str, Any]] = []
    for column in columns:
        key = str(column).lower()
        metric = metrics.get(key)
        if metric:
            unit = metric.get("unit", "")
            if unit == "%":
                col_type, precision = "percent", 2
            elif unit == "元":
                col_type, precision = "currency", 2
            else:
                col_type, precision = "number", 2 if key == "roi" else 0
            items.append(
                {
                    "key": key,
                    "label": metric.get("display_name", key),
                    "type": col_type,
                    "precision": precision,
                }
            )
        elif key in tables_meta:
            items.append({"key": key, **tables_meta[key]})
        else:
            items.append({"key": key, "label": key, "type": "string"})
    return items


def schema_from_config() -> dict[str, set[str]]:
    """数据库不可用时，用 yaml 作为字段存在性校验的兜底。"""
    schema: dict[str, set[str]] = {}
    for table_name, table in load_tables_config().items():
        columns = table.get("columns", {}) or {}
        schema[table_name.lower()] = {str(column).lower() for column in columns}
    # 评估表也必须能被识别为非法表；不加入白名单
    return schema


def _metric_text(key: str, metric: dict[str, Any]) -> str:
    parts = [f"{metric.get('display_name', key)}（{key}）：{metric.get('definition', '')}。"]
    if metric.get("formula"):
        parts.append(f"公式：{metric['formula']}。")
    if metric.get("threshold") is not None:
        op = ">" if metric.get("threshold_op") == "gt" else "<"
        unit = metric.get("unit", "")
        try:
            threshold_text = f"{float(metric['threshold']):g}"
        except (TypeError, ValueError):
            threshold_text = str(metric["threshold"])
        parts.append(f"告警阈值：{op} {threshold_text}{unit}。")
    if metric.get("table_name"):
        parts.append(f"所属表：{metric['table_name']}。")
    return "".join(parts)


def _table_text(table_name: str, table: dict[str, Any]) -> str:
    columns = table.get("columns", {}) or {}
    column_text = "；".join(f"{name}（{desc}）" for name, desc in columns.items())
    return (
        f"{table_name}（{table.get('display_name', table_name)}）：{table.get('description', '')}。"
        f"字段：{column_text}。"
    )


def _format_import_time(value: Any) -> str:
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d %H:%M")
    return str(value or "")


# ---------------------------------------------------------------- 导入表实体/元数据兜底
# 问句里显式点名的业务对象名词（“XX品牌/客户/公司/产品…”）
_SUBJECT_WORDS = (
    "品牌",
    "牌子",
    "客户",
    "公司",
    "产品",
    "商品",
    "店铺",
    "门店",
    "商家",
    "企业",
    "厂商",
    "广告主",
)
_SUBJECT_QUERY_PREFIXES = (
    "帮我查一下",
    "帮我看看",
    "帮忙查一下",
    "麻烦查一下",
    "麻烦看下",
    "请查一下",
    "我想看一下",
    "我想查一下",
    "我想看看",
    "想知道",
    "查询一下",
    "分析一下",
    "统计一下",
    "汇总一下",
    "了解一下",
    "查一下",
    "查一查",
    "查下",
    "查查",
    "查询",
    "查看一下",
    "查看",
    "看一下",
    "看下",
    "看看",
    "分析下",
    "分析",
    "统计下",
    "统计",
    "汇总下",
    "汇总",
    "了解下",
    "了解",
    "发一下",
    "发下",
    "找一下",
    "找找",
    "拉一下",
    "拉取",
    "整理一下",
    "整理",
    "对比一下",
    "对比下",
    "对比",
    "盘一下",
    "盘盘",
    "说说",
    "说下",
    "讲一下",
    "讲讲",
    "给我",
    "帮我",
    "帮忙",
    "请",
    "关于",
    "针对",
    "对于",
    "把",
    "给",
    "帮",
)
# 口语查询前缀可能有组合（“请帮我查一下”），用正则在循环里反复剥
_SUBJECT_QUERY_PREFIX_RE = re.compile(
    r"^(?:(?:麻烦|请|帮我|帮忙|给我|我想|想要|想|要|可以|能否|能不能|能)\s*)*"
    r"(?:查询一下|查询下|查询|查看一下|查看下|查看|查一下|查一查|查下|查查|"
    r"看一下|看下|看看|分析一下|分析下|分析|统计一下|统计下|统计|汇总一下|汇总下|汇总|"
    r"了解一下|了解下|了解|拉一下|拉取|找一下|找找|找|发一下|发下|整理一下|整理|"
    r"对比一下|对比下|对比|盘一下|盘盘|说说|说下|讲一下|讲下|讲讲)"
)
# 时间词不是业务对象；提取实体前先剥掉，避免“小米最近7天消耗”被当成一个整体
_QUERY_TIME_RE = re.compile(
    r"(?:最近|近|过去|这)\s*(?:\d+|[一二两三四五六七八九十百]+)\s*(?:天|日|周|个月|月)"
    r"|(?:最近|近|过去)\s*(?:一周|1\s*周|七天|30\s*天|半个月)"
    r"|(?:本周|上周|这周|下周|本月|上月|这个月|上个月|今年|去年|明年|今天|今日|昨天|昨日|前天|明天|当天"
    r"|前几天|前两天|这几天|这些天|前阵子|最近|近期|每天|每日|逐日|按天|按日|一周)"
    r"|\d{4}\s*[-/年]\s*\d{1,2}\s*(?:月|[-/]\s*\d{1,2}\s*[日号]?)?"
    r"|\d{1,2}\s*(?:月|[/\-])\s*\d{1,2}\s*[日号]?"
)
_SUBJECT_STOPWORDS = {
    "这个",
    "那个",
    "这些",
    "那些",
    "这份",
    "那份",
    "这批",
    "那批",
    "这家",
    "那家",
    "所有",
    "全部",
    "各个",
    "不同",
    "某个",
    "一个",
    "品牌",
    "客户",
    "公司",
    "产品",
    "商品",
    "店铺",
    "门店",
    "商家",
    "企业",
    "厂商",
    "广告主",
    "数据",
    "情况",
    "整体",
    "表现",
    "投放",
    "账号",
    "账户",
    "它",
    "它们",
    "我们",
    "你",
    "我",
    "这",
    "那",
}
_SUBJECT_TOKEN_RE = re.compile(r"[A-Za-z0-9\u4e00-\u9fff·\-]{2,20}")
_SUBJECT_DIMENSION_SUFFIXES = (
    "分类",
    "维度",
    "明细",
    "汇总",
    "统计",
    "排名",
    "趋势",
    "对比",
    "列表",
    "指标",
    "数据",
    "情况",
    "表现",
    "消耗",
    "花费",
    "曝光",
    "点击",
    "转化",
    "线索",
    "成交",
    "收入",
    "金额",
    "预算",
    "成本",
    "投产比",
    "点击率",
    "转化率",
    "效果",
    "异常",
    "怎么样",
    "如何",
    "多少",
    "有哪些",
    "最高",
    "最低",
    "最多",
    "最少",
    "最好",
    "最差",
)
# 通用提取时，这些词本身是投放域/渠道/指标词，不是品牌或客户名
_GENERIC_REJECT_WORDS = {
    *_SUBJECT_STOPWORDS,
    "抖音",
    "快手",
    "小红书",
    "哔哩哔哩",
    "b站",
    "视频号",
    "微信",
    "微博",
    "消耗",
    "花费",
    "成本",
    "曝光",
    "点击",
    "转化",
    "线索",
    "成交",
    "收入",
    "金额",
    "预算",
    "投产比",
    "roi",
    "cpl",
    "ctr",
    "cvr",
    "cpm",
    "点击率",
    "转化率",
    "线索成本",
    "渠道",
    "计划",
    "创意",
    "素材",
    "日期",
    "时间",
    "指标",
    "分析",
    "统计",
    "数据",
    "情况",
    "整体",
    "表现",
    "概览",
    "汇总",
    "明细",
    "趋势",
    "排名",
    "对比",
    "报表",
    "报告",
    "异常",
    "超标",
    "变化",
    "日报",
    "周报",
    "月报",
    "最近",
    "近期",
    "今日",
    "昨日",
    "当天",
    "怎么样",
    "如何",
    "多少",
    "哪些",
    "什么",
    "有没有",
    "这份",
    "那份",
    "这批",
    "那批",
    "一下",
}
# 通用提取时从候选尾部逐层剥离的指标/维度/问法词
_GENERIC_STRIP_SUFFIXES = tuple(
    sorted(
        {
            "投放数据",
            "数据情况",
            "数据表现",
            "数据概况",
            "整体情况",
            "数据",
            "情况",
            "表现",
            "整体",
            "概览",
            "汇总",
            "明细",
            "分析",
            "统计",
            "投放",
            "消耗",
            "花费",
            "曝光",
            "点击",
            "转化",
            "线索",
            "成交",
            "收入",
            "金额",
            "预算",
            "成本",
            "投产比",
            "点击率",
            "转化率",
            "线索成本",
            "ROI",
            "roi",
            "cpl",
            "ctr",
            "cvr",
            "cpm",
            "效果",
            "怎么样",
            "如何",
            "多少",
            "有哪些",
            "趋势",
            "排名",
            "对比",
            "报表",
            "报告",
            "账号",
            "账户",
            "计划",
            "创意",
            "素材",
            "渠道",
            "品牌",
            "牌子",
            "客户",
            "公司",
            "产品",
            "商品",
            "店铺",
            "门店",
            "商家",
            "企业",
            "厂商",
            "广告主",
            "最高",
            "最低",
            "最多",
            "最少",
            "最好",
            "最差",
            "异常",
            "利润",
            "毛利",
            "净利润",
            "净利",
            "客单价",
            "复购率",
            "退款率",
            "退货率",
            "是多少",
            "有多少",
            "多少钱",
        },
        key=len,
        reverse=True,
    )
)
_SUBJECT_CONJUNCTION_RE = re.compile(r"(?:和|与|及|跟|、|,|，|/|&|\s+)+")
_ENTITY_TRIM_CHARS = " 的：:，,。.!！?？-—~～、"
_ENTITY_TAIL_QUESTION_RE = re.compile(r"(?:是多少|有多少|多少钱|怎么样|如何|呢|吗|啊|呀|吧|嘛|哦|噢)+$")
_BARE_TIME_TOKEN_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?|[一二两三四五六七八九十]+)\s*(?:天|日|周|个月|月)(?:各|的)?$"
)
# 非投放域通用问题，即使句中地名/名词刚好出现在某条账号名里，也不能当作品牌/客户命中
_NON_BUSINESS_HINTS = (
    "天气",
    "气温",
    "下雨",
    "下雪",
    "空气质量",
    "新闻",
    "笑话",
    "故事",
    "翻译",
    "股票",
    "基金",
    "汇率",
    "机票",
    "火车",
    "酒店",
    "景点",
    "旅游",
    "攻略",
    "美食",
    "菜谱",
    "电影",
    "音乐",
    "星座",
    "运势",
    "症状",
    "医院",
    "挂号",
    "减肥",
    "体重",
)
_AD_BUSINESS_HINTS = (
    "投放",
    "广告",
    "消耗",
    "花费",
    "曝光",
    "点击",
    "转化",
    "线索",
    "成交",
    "成本",
    "预算",
    "roi",
    "cpl",
    "ctr",
    "cvr",
    "cpm",
    "数据",
    "表现",
    "账号",
    "账户",
    "计划",
    "渠道",
    "品牌",
    "牌子",
    "客户",
    "商品",
    "店铺",
    "公司",
    "企业",
    "素材",
    "创意",
)
_IDENT_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_ENTITY_COLUMN_NAMES = {
    "customer_name",
    "account_name",
    "plan_name",
    "brand",
    "brand_name",
    "company_name",
    "company",
    "product_name",
    "product",
    "goods_name",
    "item_name",
    "shop_name",
    "shop",
    "store_name",
    "merchant_name",
    "subject_name",
    "entity_name",
    "advertiser_name",
    "advertiser",
    "client_name",
    "customer",
    "account",
    "owner_name",
}
_ENTITY_ORIGINAL_HINTS = (
    "客户",
    "账号",
    "账户",
    "广告主",
    "计划名称",
    "品牌",
    "公司",
    "产品",
    "商品",
    "店铺",
    "门店",
    "商家",
    "商户",
    "企业",
    "主体",
    "项目名称",
    "系列名称",
    "负责人",
)


def _strip_query_prefixes(text: str) -> str:
    """反复剥掉“请帮我查一下/看看/分析一下”这类口语查询前缀。"""
    cleaned = str(text or "").strip()
    changed = True
    while changed and cleaned:
        changed = False
        for prefix in _SUBJECT_QUERY_PREFIXES:
            if cleaned.startswith(prefix):
                cleaned = cleaned[len(prefix) :].strip()
                changed = True
                break
        match = _SUBJECT_QUERY_PREFIX_RE.match(cleaned)
        if match and match.end() > 0:
            cleaned = cleaned[match.end() :].strip()
            changed = True
    return cleaned


def _strip_entity_decoration(token: str) -> str:
    """清掉实体候选两端的时间/指标/语气尾巴，保留品牌名内部的连字符。"""
    cleaned = (token or "").strip(_ENTITY_TRIM_CHARS)
    previous = None
    while cleaned and cleaned != previous:
        previous = cleaned
        cleaned = _QUERY_TIME_RE.sub(" ", cleaned)
        cleaned = re.sub(r"\s+", "", cleaned)
        cleaned = _ENTITY_TAIL_QUESTION_RE.sub("", cleaned)
        cleaned = re.sub(r"(?:和|与|及|跟|、)+$", "", cleaned)
        cleaned = cleaned.strip(_ENTITY_TRIM_CHARS)
    if _BARE_TIME_TOKEN_RE.fullmatch(cleaned):
        return ""
    return cleaned


def _split_entity_parts(token: str) -> list[str]:
    """把“华为和小米”拆成两个实体词。"""
    return [
        part
        for part in (
            _strip_entity_decoration(item)
            for item in _SUBJECT_CONJUNCTION_RE.split(token)
        )
        if 2 <= len(part) <= 20
    ]


def _generic_subject_terms(question: str) -> list[str]:
    """不依赖“品牌”等关键词，从“查一下华为的数据/小米最近7天消耗”中提取候选实体。

    这里只负责生成候选词，是否真的对应某个品牌/客户由数据库 LIKE 校验兜底，
    因此可以覆盖任意品牌、公司、店铺、商品名称，而不是为某个品牌写死规则。
    """
    text = str(question or "").strip()
    if not text:
        return []
    candidates: list[str] = []
    for clause in re.split(r"[，,。！？!?；;\n]+", text):
        segment = clause.strip()
        if not segment:
            continue
        segment = re.sub(r"[？?。.!！]+$", "", segment).strip()
        segment = re.sub(r"(?:呢|吗|啊|呀|吧|嘛|哦|噢)+$", "", segment).strip()
        segment = re.sub(r"\s+", "", _QUERY_TIME_RE.sub(" ", segment))
        segment = _strip_query_prefixes(segment)
        segment = re.sub(r"^(?:关于|针对|对于|那么|那|这|还有)+", "", segment).strip()
        # 只取“的”之前的主体部分：“华为的投放数据” → 华为
        if "的" in segment:
            segment = segment.split("的", 1)[0].strip()
        # 去掉“鱼跃这个品牌/小米公司”这类同位语后缀
        segment = re.sub(
            r"(?:这个|那个|这家|那家|该|此)?"
            r"(?:品牌|牌子|客户|公司|产品|商品|店铺|门店|商家|企业|厂商|广告主)$",
            "",
            segment,
        ).strip()
        segment = re.sub(
            r"^(?:品牌|牌子|客户|公司|产品|商品|店铺|门店|商家|企业|厂商|广告主)", "", segment
        ).strip()
        segment = re.sub(r"^(?:各个?|每个|每|所有|全部|不同|分|按|哪些|什么|多少|有没有)+", "", segment).strip()
        # 逐层剥掉尾部指标/问法词：“小米最近7天消耗” → 小米；
        # “鱼跃近7天消耗和成交”要先去掉“成交”、尾部连词“和”，再去掉“消耗”
        changed = True
        while changed and segment:
            changed = False
            without_conj = re.sub(r"(?:和|与|及|跟|、)+$", "", segment).strip()
            if without_conj != segment:
                segment = without_conj
                changed = True
            for suffix in _GENERIC_STRIP_SUFFIXES:
                if segment.endswith(suffix) and len(segment) > len(suffix):
                    stripped = segment[: -len(suffix)].strip()
                    stripped = re.sub(
                        r"^(?:各个?|每个|每|所有|全部|不同|分|按|哪些|什么|多少|有没有)+",
                        "",
                        stripped,
                    ).strip()
                    if stripped:
                        segment = stripped
                        changed = True
                        break
        segment = re.sub(r"(?:这个|那个|这家|那家|这些|那些|旗下|下的|里面)+$", "", segment).strip()
        segment = segment.strip(" 的：:，,。.!！?？")
        if not segment:
            continue
        for part in _split_entity_parts(segment):
            candidates.append(part)
    return candidates


def _is_non_business_question(question: str) -> bool:
    text = (question or "").strip().lower()
    if not text:
        return False
    return any(hint in text for hint in _NON_BUSINESS_HINTS) and not any(
        hint in text for hint in _AD_BUSINESS_HINTS
    )


def extract_subject_terms(question: str) -> list[str]:
    """从问句里提取品牌/客户/公司/商品等业务对象名称（自动校验由调用方查库完成）。"""
    text = str(question or "").strip()
    if not text or _is_non_business_question(text):
        return []
    terms: list[str] = []

    def add(raw: str, *, generic: bool = False) -> None:
        for part in _split_entity_parts(raw):
            token = _strip_entity_decoration(part)
            if not token or len(token) < 2 or len(token) > 20:
                continue
            lowered = token.lower()
            if lowered in _SUBJECT_STOPWORDS or lowered in _GENERIC_REJECT_WORDS:
                continue
            if not _SUBJECT_TOKEN_RE.fullmatch(token):
                continue
            if generic and token.endswith(_SUBJECT_DIMENSION_SUFFIXES):
                continue
            if token not in terms:
                terms.append(token)

    for word in _SUBJECT_WORDS:
        start = 0
        while True:
            index = text.find(word, start)
            if index < 0:
                break
            before = re.split(r"[，,。！？!?；;\n]", text[:index].strip())[-1].strip()
            before = re.sub(
                r"(?:这个|那个|这家|那家|该|此|的|旗下|下的|里面)\s*$", "", before
            ).strip()
            changed = True
            while changed and before:
                changed = False
                stripped = re.sub(
                    r"^(?:最近|近期|本周|上周|这周|昨天|今天|近\d+天)+", "", before
                ).strip()
                if stripped != before:
                    before = stripped
                    changed = True
                query_before = _strip_query_prefixes(before)
                if query_before != before:
                    before = query_before
                    changed = True
                if before.endswith("的"):
                    before = before[:-1].strip()
                    changed = True
            match = re.search(r"[A-Za-z0-9\u4e00-\u9fff·\-]{2,20}$", before)
            if match:
                add(match.group(0))
            after = text[index + len(word) :].lstrip(" ：:是为")
            if not after.startswith("的"):
                match_after = re.match(
                    r"([A-Za-z0-9\u4e00-\u9fff·\-]{2,20}?)(?=的|数据|情况|表现|投放|账号|$)",
                    after,
                )
                if match_after:
                    add(match_after.group(1))
            start = index + len(word)

    # 用户没有写“品牌/客户”等词（“查一下华为的数据”）时，靠语义剥离 + 查库校验兜底
    for token in _generic_subject_terms(text):
        if any(token in term or term in token for term in terms):
            continue
        add(token, generic=True)
    return terms


def _imported_columns(value: Any) -> list[tuple[str, str, str]]:
    if not value:
        return []
    try:
        items = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return []
    if not isinstance(items, list):
        return []
    result: list[tuple[str, str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = re.sub(r"\s+", "", str(item.get("name") or ""))
        original = str(item.get("original") or "").strip()
        col_type = str(item.get("type") or "").strip()
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            result.append((name, original, col_type))
    return result


def _is_text_column(name: str, original: str, col_type: str) -> bool:
    """只把字符串类业务字段当作实体匹配列，避免客户ID/数值列被 LIKE 误命中。"""
    lowered = name.lower()
    if lowered == "id" or lowered.endswith("_id"):
        return False
    type_text = (col_type or "").upper()
    if any(
        token in type_text
        for token in ("INT", "DEC", "DOUBLE", "FLOAT", "NUMERIC", "BOOL", "DATE", "TIME", "整数", "小数", "日期")
    ):
        return False
    if "编号" in original or "ID" in original.upper():
        return False
    return True


def _imported_definition(row: dict[str, Any]) -> str:
    """用 imported_table 的字段中文名补全表文档，避免“品牌”无法映射到 customer_name。"""
    description = str(row.get("description") or row.get("definition") or "").strip()
    columns = _imported_columns(row.get("columns_json"))
    pairs: list[str] = []
    names: set[str] = set()
    for name, original, _col_type in columns:
        names.add(name.lower())
        if (
            original
            and original.lower() != name.lower()
            and f"原列名：{original}" not in description
            and f"{name}（{original}）" not in description
        ):
            pairs.append(f"{name}（{original}）")
    if pairs:
        prefix = f"{description}\n" if description else ""
        description = f"{prefix}字段中文名补充：" + "、".join(pairs)
    if names & _ENTITY_COLUMN_NAMES:
        note = (
            "品牌/客户/账号/商品等对象名称可用 customer_name（客户名称）、"
            "account_name（账号名称）、plan_name（计划名称）等文本字段做 LIKE 模糊过滤。"
        )
        if note not in description:
            description = f"{description}\n{note}" if description else note
    return description


def _imported_text_columns(columns_json: Any) -> list[str]:
    columns: list[str] = []
    seen: set[str] = set()
    for name, original, col_type in _imported_columns(columns_json):
        lowered = name.lower()
        if not _is_text_column(name, original, col_type):
            continue
        if lowered not in _ENTITY_COLUMN_NAMES and not any(
            hint in original for hint in _ENTITY_ORIGINAL_HINTS
        ):
            continue
        if lowered not in seen:
            columns.append(name)
            seen.add(lowered)
    order = {"customer_name": 0, "account_name": 1, "plan_name": 2}
    return sorted(columns, key=lambda item: (order.get(item.lower(), 9), item))[:4]


def _escape_like(value: str) -> str:
    return value.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def _subject_term_variants(term: str) -> list[str]:
    """完整词未命中时按前缀回退：“小米手机” → “小米手机” → “小米手” → “小米”。"""
    variants = [term]
    # 前缀逐步缩短到 2 字，覆盖“品牌名 + 品类词/公司后缀”的常见问法
    for end in range(len(term) - 1, 1, -1):
        prefix = term[:end]
        if prefix not in variants:
            variants.append(prefix)
    return variants[:10]


def _find_subject_matched_row(
    question: str,
    candidates: list[dict[str, Any]],
    engine: Any = None,
) -> dict[str, Any] | None:
    """在任意导入表的名称类文本列中查找问题实体（品牌/客户/商品名），不针对具体品牌。"""
    terms = extract_subject_terms(question)
    if not terms or not candidates:
        return None
    conn_engine = engine or db.get_read_engine()
    for row in candidates:
        table = str(row.get("table_name") or row.get("meta_key") or "").strip()
        if not _IDENT_RE.match(table):
            continue
        columns = _imported_text_columns(row.get("columns_json"))
        if not columns:
            continue
        where = " OR ".join(f"`{column}` LIKE :kw ESCAPE '!'" for column in columns)
        try:
            with conn_engine.connect() as conn:
                for term in terms:
                    for variant in _subject_term_variants(term):
                        hit = conn.execute(
                            text(f"SELECT 1 FROM `{table}` WHERE {where} LIMIT 1"),
                            {"kw": f"%{_escape_like(variant)}%"},
                        ).first()
                        if hit:
                            return row
        except Exception:  # noqa: BLE001 - 实体匹配失败退回按表名/最新表
            continue
    return None


# 导入表 display_name / 文件名里常见的通用词，不能拿来做表匹配，否则“数据/投放”会误命中所有表。
_IMPORT_MATCH_STOPWORDS = {
    "数据",
    "历史",
    "投放",
    "仪表盘",
    "仪表",
    "报表",
    "明细",
    "数据表",
    "统计",
    "记录",
    "导入",
    "文件",
    "周报",
    "日报",
    "月报",
    "手工",
    "情况",
    "mock",
    "data",
    "report",
    "export",
    "sheet",
    "file",
    "csv",
    "xlsx",
    "xls",
    "daily",
    "weekly",
    "imp",
    "test",
    "demo",
    "sample",
}


def _import_match_tokens(
    display_name: str, table_name: str = "", source_file: str = ""
) -> set[str]:
    """从导入表名称里提取可用于问题匹配的词（先剥通用词，再取中文片段 + 英文标识）。"""
    labels = [display_name or "", table_name or "", source_file or ""]
    tokens: set[str] = set()
    chinese_stops = sorted(
        (word for word in _IMPORT_MATCH_STOPWORDS if re.fullmatch(r"[\u4e00-\u9fff]+", word)),
        key=len,
        reverse=True,
    )
    for label in labels:
        stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", str(label))
        for chunk in re.findall(r"[\u4e00-\u9fff]+|[A-Za-z][A-Za-z0-9]*", stem):
            if re.fullmatch(r"[\u4e00-\u9fff]+", chunk):
                cleaned = chunk
                for stop in chinese_stops:
                    cleaned = cleaned.replace(stop, " ")
                for piece in cleaned.split():
                    if len(piece) < 2:
                        continue
                    tokens.add(piece)
                    for size in (2, 3, 4):
                        for start in range(0, max(0, len(piece) - size + 1)):
                            gram = piece[start : start + size]
                            if gram not in _IMPORT_MATCH_STOPWORDS:
                                tokens.add(gram)
            else:
                lowered = chunk.lower()
                if len(lowered) >= 3 and lowered not in _IMPORT_MATCH_STOPWORDS:
                    tokens.add(lowered)
    return tokens


_IMPORT_COMPACT_RE = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff]+")
_IMPORT_BRACKET_RE = re.compile(r"[（(][^）)]*[）)]")


def _import_match_score(
    question: str, display_name: str, table_name: str = "", source_file: str = ""
) -> int:
    """问题命中导入表名称的程度：完整表名优先于单个共用词（如“巨量”）。"""
    compact_question = _IMPORT_COMPACT_RE.sub("", (question or "")).lower()
    if not compact_question:
        return 0
    score = 0
    for label in (display_name, table_name, source_file):
        base = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", str(label or ""))
        base = _IMPORT_BRACKET_RE.sub("", base)
        compact = _IMPORT_COMPACT_RE.sub("", base).lower()
        if len(compact) >= 2 and compact in compact_question:
            score = max(score, len(compact) * 10)
    for token in _import_match_tokens(display_name, table_name, source_file):
        lowered = token.lower()
        if lowered and lowered in compact_question:
            score = max(score, len(lowered) * 2 + 1)
    return score


def question_matches_table(
    question: str, display_name: str, table_name: str = "", source_file: str = ""
) -> bool:
    """问题中是否出现了这张导入表的品牌/文件名特征，例如“巨量”“三连”。"""
    return _import_match_score(question, display_name, table_name, source_file) > 0


def _best_named_import_row(
    question: str, rows: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """按匹配度选最具体的导入表；同分保持传入顺序（最新导入优先）。"""
    best: dict[str, Any] | None = None
    best_score = 0
    for row in rows:
        score = _import_match_score(
            question,
            str(row.get("imported_display_name") or row.get("display_name") or ""),
            str(row.get("table_name") or row.get("meta_key") or ""),
            str(row.get("source_file") or ""),
        )
        if score > best_score:
            best, best_score = row, score
    return best


_BRAND_DIMENSION_WORDS = ("品牌", "客户", "公司", "广告主", "企业", "商家", "店铺", "门店", "商品", "产品")
_BRAND_DIMENSION_COLUMNS = {
    "customer_name",
    "brand",
    "brand_name",
    "company_name",
    "company",
    "product_name",
    "product",
    "goods_name",
    "item_name",
    "shop_name",
    "shop",
    "store_name",
    "merchant_name",
    "advertiser_name",
    "advertiser",
    "client_name",
    "customer",
}
_BRAND_ORIGINAL_HINTS = ("品牌", "客户", "公司", "商品", "产品", "店铺", "门店", "商家", "企业", "广告主")
_BRAND_DIMENSION_DATA_HINTS = (
    "消耗",
    "花费",
    "曝光",
    "点击",
    "转化",
    "线索",
    "成交",
    "收入",
    "金额",
    "预算",
    "成本",
    "投产比",
    "roi",
    "cpl",
    "ctr",
    "cvr",
    "cpm",
    "点击率",
    "转化率",
    "数据",
    "表现",
    "情况",
    "效果",
    "排名",
    "排行",
    "趋势",
    "报表",
    "报告",
    "投放",
    "多少",
    "最高",
    "最低",
    "top",
)


def _is_brand_dimension_question(question: str) -> bool:
    """是否在问“各品牌/各客户/各商品”等泛维度数据（未点名具体对象）。"""
    text = str(question or "")
    if not text or not any(word in text for word in _BRAND_DIMENSION_WORDS):
        return False
    lowered = text.lower()
    return any(word in lowered for word in _BRAND_DIMENSION_DATA_HINTS)


def _brand_dimension_columns(row: dict[str, Any]) -> list[str]:
    columns: list[str] = []
    for name, original, _col_type in _imported_columns(row.get("columns_json")):
        lowered = name.lower()
        if lowered in _BRAND_DIMENSION_COLUMNS or any(
            hint in original for hint in _BRAND_ORIGINAL_HINTS
        ):
            if lowered not in columns:
                columns.append(lowered)
    return columns


def _dimension_matched_row(
    question: str, rows: list[dict[str, Any]]
) -> dict[str, Any] | None:
    if not _is_brand_dimension_question(question):
        return None
    for row in rows:
        if _brand_dimension_columns(row):
            return row
    return None


def _imported_table_rows(engine=None) -> list[dict[str, Any]]:
    try:
        conn_engine = engine or db.get_read_engine()
        with conn_engine.connect() as conn:
            return [
                dict(row._mapping)
                for row in conn.execute(
                    text(
                        "SELECT table_name, display_name, source_file, description, "
                        "columns_json, created_at FROM imported_table ORDER BY created_at DESC"
                    )
                )
            ]
    except Exception:
        return []


def _match_imported_row(
    question: str, rows: list[dict[str, Any]], engine=None
) -> dict[str, Any] | None:
    if not rows:
        return None
    named = _best_named_import_row(question, rows)
    if named is not None:
        return named
    subject = _find_subject_matched_row(question, rows, engine)
    if subject is not None:
        return subject
    return _dimension_matched_row(question, rows)


def match_imported_table(question: str, engine=None) -> dict[str, Any] | None:
    """只返回问题明确命中的导入表（表名/文件名/品牌客户等实体值），未命中返回 None。"""
    rows = _imported_table_rows(engine)
    return _match_imported_row(question, rows, engine)


def preferred_imported_table(question: str, engine=None) -> dict[str, Any] | None:
    """优先返回与问题匹配的导入表（表名/文件名/品牌客户值）；否则回退最新导入表。"""
    rows = _imported_table_rows(engine)
    if not rows:
        return None
    return _match_imported_row(question, rows, engine) or rows[0]


def should_use_imported_range(question: str, engine=None) -> bool:
    """没有明确时间时是否应使用导入表实际日期范围：泛数据问法或命中任意导入表对象。"""
    if _is_overview_question(question):
        return True
    return match_imported_table(question, engine) is not None


def _imported_table_context(
    rows: list[dict[str, Any]], question: str = "", engine=None
) -> str:
    """把用户导入表按时间倒序列出，明确告诉模型默认该用哪张表。"""
    imported = [row for row in rows if row.get("imported_at")]
    if not imported:
        return ""
    imported.sort(key=lambda row: str(row.get("imported_at") or ""), reverse=True)
    matched: list[dict[str, Any]] = []
    match_kind = ""
    named_row = _best_named_import_row(question, imported)
    if named_row is not None:
        matched = [named_row]
        match_kind = "name"
    else:
        subject_row = _find_subject_matched_row(question, imported, engine)
        if subject_row is not None:
            matched = [subject_row]
            match_kind = "subject"
        else:
            dimension_row = _dimension_matched_row(question, imported)
            if dimension_row is not None:
                matched = [dimension_row]
                match_kind = "dimension"
    latest = imported[0]
    target = matched[0] if matched else latest
    target_table = target.get("table_name") or target.get("meta_key") or ""
    target_display = target.get("imported_display_name") or target.get("display_name") or target_table
    lines = ["[用户导入表（按导入时间倒序）]"]
    for index, row in enumerate(imported[:8], start=1):
        table_name = row.get("table_name") or row.get("meta_key") or ""
        display_name = row.get("imported_display_name") or row.get("display_name") or table_name
        row_count = row.get("imported_row_count")
        source = row.get("source_file") or "手工导入"
        marker = "  ← 与问题匹配" if row is target and matched else ""
        if not marker and index == 1:
            marker = "  ← 最新导入"
        lines.append(
            f"{index}. {table_name}（{display_name}）："
            f"{row_count if row_count is not None else '?'} 行，"
            f"导入时间 {_format_import_time(row.get('imported_at'))}，来源 {source}{marker}"
        )
    if matched:
        if match_kind == "subject":
            terms = extract_subject_terms(question)
            subject = f"「{'、'.join(terms[:3])}」" if terms else ""
            target_cols = _imported_text_columns(target.get("columns_json"))
            cols_text = "/".join(target_cols) or "customer_name/account_name/plan_name/brand_name"
            lines.append(
                f"问题中的业务对象{subject}命中导入表 {target_table}（{target_display}），"
                f"必须查询该表，并用 {cols_text} 等名称类文本字段按对象关键词 LIKE 模糊过滤（多个字段用 OR）；"
                "没有明确指标时按账号/计划/日期等对象聚合核心指标，按消耗降序；"
                "不能返回全量逐行原始明细，也不能用最新导入表或其他旧表替代这张匹配表。"
            )
        elif match_kind == "dimension":
            dim_cols = _brand_dimension_columns(target) or ["customer_name", "brand_name", "company_name"]
            available = [name for name, _original, _type in _imported_columns(target.get("columns_json"))]
            available_text = "、".join(available[:24])
            lines.append(
                f"问题是在问品牌/客户/商品等对象的整体表现，命中导入表 {target_table}（{target_display}），"
                f"该表有 {('/'.join(dim_cols))} 维度字段；必须查询该表，按维度字段分组聚合核心指标并按消耗降序，"
                f"只使用该表实际存在的字段（{available_text}），不存在的字段不要臆造；"
                "返回覆盖全部对象的结果，不能只取前几个对象就冒充全量结论；"
                "不要用最新导入表或其他旧表替代这张匹配表。"
            )
        else:
            lines.append(
                f"问题与导入表 {target_table}（{target_display}）名称匹配，必须查询该表；"
                "没有明确指标时按账号/计划/日期等对象聚合核心指标；"
                "不能返回全量逐行原始明细，也不能只取前几个对象就冒充全量结论；"
                "不要用最新导入表或其他旧表替代这张匹配表。"
            )
    elif _is_overview_question(question):
        lines.append(
            f"本轮是「数据概况」类泛问，问题没有匹配到具体导入表，"
            f"优先查询最新导入表 {target_table}；"
            "并按账号/计划/日期等对象聚合核心指标；不能返回全量逐行原始明细，"
            "也不能只取前几个对象就冒充全量结论。"
        )
    else:
        lines.append(
            "选择规则：问题中出现的表名/品牌关键词（如“巨量”“三连”）或具体品牌/客户/商品等名称"
            "如果命中某张导入表，优先使用匹配表；"
            "没有命中任何导入表时默认使用核心分析主表 ad_stat（已合并导入/同步数据，字段最全），"
            "不要因为某张导入表是最新导入就默认改用它；"
            "只有问「数据概况」类泛问或明确点名导入表/文件/字段时才使用对应导入表。"
            "用户显式引用的数据表优先；只有明确写出其他表完整名称时才切换。"
        )
    return "\n".join(lines)


def _is_overview_question(question: str) -> bool:
    text = (question or "").strip()
    if any(
        word in text
        for word in ("品牌", "客户", "公司", "产品", "商品", "店铺", "门店", "商家", "企业", "厂商", "广告主")
    ) and any(
        word in text
        for word in ("数据", "情况", "表现", "整体", "概览", "汇总", "怎么样", "如何", "多少", "有哪些")
    ):
        return True
    return any(
        token in text
        for token in (
            "数据情况",
            "整体情况",
            "数据概况",
            "概况",
            "数据怎么样",
            "情况怎么样",
            "数据源导入",
            "刚导入",
            "我导入",
            "导入的",
            "这份数据",
            "这批数据",
        )
    )


def load_docs() -> list[MetaDoc]:
    docs: list[MetaDoc] = []

    for table_name, table in load_tables_config().items():
        docs.append(
            MetaDoc(
                meta_type="table",
                meta_key=table_name,
                display_name=table.get("display_name", table_name),
                definition=table.get("description", ""),
                table_name=table_name,
                aliases=[table_name, table.get("display_name", "")],
                text=_table_text(table_name, table),
            )
        )

    for key, metric in load_metrics_config().items():
        docs.append(
            MetaDoc(
                meta_type="metric",
                meta_key=key,
                display_name=metric.get("display_name", key),
                definition=metric.get("definition", ""),
                formula=metric.get("formula", "") or "",
                threshold=float(metric["threshold"]) if metric.get("threshold") is not None else None,
                threshold_op=metric.get("threshold_op", "") or "",
                table_name=metric.get("table_name", "") or "",
                aliases=[key, metric.get("display_name", ""), *list(metric.get("aliases", []) or [])],
                text=_metric_text(key, metric),
            )
        )
    return docs


_HASH_DIM = 384
_LATIN_TOKEN_RE = re.compile(r"[a-z][a-z0-9_]*|\d+(?:\.\d+)?")


def _hash_text_vector(text: str) -> list[float]:
    """不依赖第三方模型的字符 n-gram 哈希向量。

    Python 3.15 暂无 torch/sentence-transformers 轮子时使用：中文按单字 +
    相邻二元组、英文按词切分，带符号哈希到固定维度后做次线性 TF 与 L2 归一化。
    使用 blake2b 保证确定性和跨进程一致性，入库向量与查询向量可直接比较。
    """
    lowered = (text or "").lower()
    chinese = [char for char in lowered if "\u4e00" <= char <= "\u9fff"]
    tokens: list[str] = [*chinese, *(left + right for left, right in zip(chinese, chinese[1:]))]
    tokens.extend(_LATIN_TOKEN_RE.findall(lowered))
    if not tokens:
        return [0.0] * _HASH_DIM

    counts: dict[int, float] = {}
    for token in tokens:
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "big")
        index = value % _HASH_DIM
        sign = 1.0 if (value >> 63) & 1 else -1.0
        counts[index] = counts.get(index, 0.0) + sign

    vector = [0.0] * _HASH_DIM
    for index, value in counts.items():
        if value:
            vector[index] = math.copysign(math.log1p(abs(value)), value)
    norm = math.sqrt(sum(item * item for item in vector))
    return [item / norm for item in vector] if norm else vector


class Embedder:
    """向量化优先级：远程 embedding API > sentence-transformers > 内置哈希向量。"""

    def __init__(self) -> None:
        self._client: Any = None
        self._model: Any = None
        self._api_failed = False
        # 启动时先判断依赖是否可用，健康检查可立即显示真实模式
        try:
            self._local_missing = importlib.util.find_spec("sentence_transformers") is None
        except Exception:
            self._local_missing = True

    def reset(self) -> None:
        """运行时切换 embedding 配置后释放旧客户端与模型。"""
        self._client = None
        self._model = None
        self._api_failed = False

    def _api_configured(self) -> bool:
        settings = get_settings()
        return bool(
            settings.embedding_api_base_url
            and settings.embedding_api_key
            and settings.embedding_api_model
        )

    @property
    def status(self) -> str:
        settings = get_settings()
        if not settings.embedding_enabled:
            return "disabled"
        if self._api_configured() and not self._api_failed:
            return "api"
        if self._model is not None:
            return "ready"
        return "hashing" if self._local_missing else "lazy"

    def _get_api_client(self) -> Any:
        if self._client is None:
            from openai import OpenAI

            settings = get_settings()
            self._client = OpenAI(
                base_url=settings.embedding_api_base_url,
                api_key=settings.embedding_api_key,
                timeout=settings.embedding_api_timeout_sec,
                max_retries=0,
            )
        return self._client

    def _encode_api(self, texts: list[str]) -> list[list[float]]:
        settings = get_settings()
        response = self._get_api_client().embeddings.create(
            model=settings.embedding_api_model, input=texts
        )
        # 部分网关不保证返回顺序，按 index 还原
        data = sorted(response.data, key=lambda item: item.index)
        return [[float(value) for value in item.embedding] for item in data]

    def encode(self, texts: list[str]) -> list[list[float]] | None:
        settings = get_settings()
        if not settings.embedding_enabled:
            return None

        if self._api_configured() and not self._api_failed:
            try:
                vectors = self._encode_api(texts)
                if len(vectors) == len(texts):
                    return vectors
                logger.warning("embedding API 返回数量不匹配，降级本地向量")
            except Exception as exc:
                self._api_failed = True
                logger.warning("embedding API 不可用，降级本地向量：%s", exc)

        if self._model is None and not self._local_missing:
            try:
                from sentence_transformers import SentenceTransformer

                # 模型已缓存在本地：禁用 HF Hub 在线检查，
                # 避免网络抖动时的重试把首个请求拖慢数十秒
                os.environ.setdefault("HF_HUB_OFFLINE", "1")
                self._model = SentenceTransformer(settings.embedding_model)
            except Exception:
                # 没有 torch/模型权重时改用内置哈希向量，不阻断检索
                self._local_missing = True
        if self._model is not None:
            try:
                vectors = self._model.encode(texts, normalize_embeddings=True)
                return [vector.tolist() for vector in vectors]
            except Exception:
                self._model = None
                self._local_missing = True
        return [_hash_text_vector(text) for text in texts]


embedder = Embedder()


def build_meta_store(engine=None, *, with_embed: bool = True) -> dict[str, Any]:
    """把 yaml 中的表结构与指标口径写入 ad_metric_meta，并可选写入向量。"""
    docs = load_docs()
    vectors: list[list[float]] | None = None
    if with_embed:
        vectors = embedder.encode([doc.text for doc in docs])

    engine = engine or db.get_rw_engine()
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM ad_metric_meta"))
        for index, doc in enumerate(docs):
            conn.execute(
                text(
                    "INSERT INTO ad_metric_meta "
                    "(meta_type, meta_key, display_name, definition, formula, threshold, "
                    " threshold_op, table_name, embedding) "
                    "VALUES (:meta_type, :meta_key, :display_name, :definition, :formula, "
                    " :threshold, :threshold_op, :table_name, :embedding)"
                ),
                {
                    "meta_type": doc.meta_type,
                    "meta_key": doc.meta_key,
                    "display_name": doc.display_name,
                    "definition": doc.definition,
                    "formula": doc.formula,
                    "threshold": doc.threshold,
                    "threshold_op": doc.threshold_op,
                    "table_name": doc.table_name,
                    "embedding": json.dumps(vectors[index]) if vectors else None,
                },
            )
    return {
        "docs": len(docs),
        "embedded": bool(vectors),
        "embedding_status": embedder.status,
    }


def _rows_from_db(engine=None) -> list[dict[str, Any]] | None:
    try:
        engine = engine or db.get_read_engine()
        with engine.connect() as conn:
            result = conn.execute(
                text(
                    "SELECT meta_type, meta_key, display_name, definition, formula, "
                    "threshold, threshold_op, table_name, embedding FROM ad_metric_meta"
                )
            )
            rows = [dict(row._mapping) for row in result]
            # 导入表补上导入时间和来源，供检索时区分“用户最新导入”和旧表。
            # 老库/测试库可能还没有 imported_table，失败时保留基础元信息即可。
            try:
                imported = conn.execute(
                    text(
                        "SELECT table_name, display_name AS imported_display_name, "
                        "source_file, row_count AS imported_row_count, description, "
                        "columns_json, created_at AS imported_at "
                        "FROM imported_table ORDER BY created_at DESC"
                    )
                ).mappings()
                imported_by_table = {str(row["table_name"]).lower(): dict(row) for row in imported}
                existing_keys: set[str] = set()
                for row in rows:
                    key = str(row.get("table_name") or row.get("meta_key") or "").lower()
                    existing_keys.add(key)
                    extra = imported_by_table.get(key)
                    if extra:
                        row.update(extra)
                # build_meta 等重建动作可能只保留核心表文档；导入表登记仍在，
                # 这里按登记补回缺的表文档，避免“鱼跃”等导入表在检索里完全消失。
                for table_name, extra in imported_by_table.items():
                    if table_name in existing_keys or not _IDENT_RE.match(table_name):
                        continue
                    display_name = str(extra.get("imported_display_name") or table_name)
                    rows.append(
                        {
                            "meta_type": "table",
                            "meta_key": table_name,
                            "display_name": display_name,
                            "definition": _imported_definition(extra),
                            "formula": "",
                            "threshold": None,
                            "threshold_op": "",
                            "table_name": table_name,
                            "embedding": None,
                            **extra,
                        }
                    )
            except Exception:
                pass
            return rows
    except Exception:
        return None


def _parse_embedding(value: Any) -> list[float] | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None
    if isinstance(value, (list, tuple)) and value:
        try:
            return [float(item) for item in value]
        except (TypeError, ValueError):
            return None
    return None


def _cosine(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    norm_left = math.sqrt(sum(a * a for a in left))
    norm_right = math.sqrt(sum(b * b for b in right))
    if norm_left == 0 or norm_right == 0:
        return 0.0
    return dot / (norm_left * norm_right)


def _keyword_score(question: str, doc: MetaDoc) -> float:
    lowered = question.lower()
    score = 0.0
    for alias in doc.aliases:
        alias = (alias or "").lower()
        if alias and alias in lowered:
            score += 3.0 if len(alias) > 1 else 1.0
    if doc.meta_key.lower() in lowered:
        score += 2.0
    if doc.table_name and doc.table_name.lower() in lowered:
        score += 2.0
    # 中文按字符覆盖率补充，避免口语问题与别名不完全一致
    display_chars = {char for char in doc.display_name if "\u4e00" <= char <= "\u9fff"}
    if display_chars:
        hit = sum(1 for char in display_chars if char in question)
        score += hit / len(display_chars)
    return score


def search_meta(
    question: str, top_k: int | None = None, engine=None
) -> tuple[list[str], str]:
    """返回 (格式化后的元信息上下文, 实际检索模式)。

    表结构无条件全量注入（语料很小，Top-K 截断会让 NL2SQL 缺事实表），
    指标文档按分数补足 top_k；DB 与 embedding 任一不可用都能工作。
    """
    settings = get_settings()
    top_k = top_k or settings.meta_top_k
    global _dim_warning_emitted

    db_rows = _rows_from_db(engine)
    if db_rows:
        metrics_cfg = load_metrics_config()
        tables_cfg = load_tables_config()
        docs = []
        vectors = []
        for row in db_rows:
            key = row["meta_key"]
            if row["meta_type"] == "table":
                table_cfg = tables_cfg.get(key, {})
                definition = (
                    _imported_definition(row)
                    if row.get("imported_at")
                    else row.get("definition") or table_cfg.get("description", "")
                )
                table_text = (
                    _table_text(key, table_cfg)
                    if table_cfg
                    else f"{key}（{row['display_name']}）：{definition.rstrip('。')}。"
                )
                if row.get("imported_at"):
                    table_text += (
                        f"（用户导入表，导入时间 {_format_import_time(row['imported_at'])}，"
                        f"来源 {row.get('source_file') or '手工导入'}，"
                        f"共 {row.get('imported_row_count', '?')} 行）"
                    )
                docs.append(
                    MetaDoc(
                        meta_type="table",
                        meta_key=key,
                        display_name=row["display_name"],
                        definition=definition,
                        table_name=row.get("table_name") or key,
                        aliases=[key, row["display_name"], table_cfg.get("display_name", "")],
                        text=table_text,
                        imported_at=_format_import_time(row["imported_at"])
                        if row.get("imported_at")
                        else "",
                        source_file=str(row.get("source_file") or ""),
                        columns_json=str(row.get("columns_json") or ""),
                    )
                )
            else:
                metric_cfg = metrics_cfg.get(key, {})
                merged = {**metric_cfg, **{k: v for k, v in row.items() if v is not None}}
                docs.append(
                    MetaDoc(
                        meta_type="metric",
                        meta_key=key,
                        display_name=row["display_name"],
                        definition=row.get("definition") or metric_cfg.get("definition", ""),
                        formula=row.get("formula") or metric_cfg.get("formula", ""),
                        threshold=float(row["threshold"]) if row.get("threshold") is not None else None,
                        threshold_op=row.get("threshold_op") or metric_cfg.get("threshold_op", ""),
                        table_name=row.get("table_name") or metric_cfg.get("table_name", ""),
                        aliases=[key, row["display_name"], *list(metric_cfg.get("aliases", []))],
                        text=_metric_text(key, merged)
                        if metric_cfg
                        else f"{row['display_name']}（{key}）：{row.get('definition') or ''}。",
                    )
                )
            vectors.append(_parse_embedding(row.get("embedding")))
    else:
        docs = load_docs()
        vectors = [None] * len(docs)

    # 先按关键词打分，保证没有 embedding 时也能命中
    scores = [_keyword_score(question, doc) for doc in docs]

    query_vector = embedder.encode([question])
    used_vector = False
    if query_vector:
        query = query_vector[0]
        matched = 0
        for index, vector in enumerate(vectors):
            # 维度不一致说明库里是旧模型向量，跳过而不是按 0 分计入
            if vector is not None and len(vector) == len(query):
                scores[index] += _cosine(query, vector) * 6.0
                matched += 1
        used_vector = matched > 0
        if not matched and any(vector is not None for vector in vectors):
            if not _dim_warning_emitted:
                _dim_warning_emitted = True
                logger.warning(
                    "库中向量维度与当前 embedding 不一致，请运行 python scripts/build_meta.py 重建"
                )

    ranked = sorted(range(len(docs)), key=lambda i: scores[i], reverse=True)
    table_indices = [index for index, doc in enumerate(docs) if doc.meta_type == "table"]
    imported_tables = [
        (index, docs[index])
        for index in table_indices
        if docs[index].imported_at
    ]
    if imported_tables:
        imported_sorted = sorted(
            imported_tables,
            key=lambda item: str(item[1].imported_at or ""),
            reverse=True,
        )
        hit = _match_imported_row(
            question,
            [
                {
                    "table_name": doc.table_name,
                    "display_name": doc.display_name,
                    "source_file": doc.source_file,
                    "columns_json": doc.columns_json,
                }
                for _index, doc in imported_sorted
            ],
            engine,
        )
        target_name = str((hit or {}).get("table_name") or "")
        matched_tables = [
            (index, doc)
            for index, doc in imported_tables
            if target_name and doc.table_name == target_name
        ]
        # 命中某个导入表对象时无论问法是否是“数据概况”都只注入目标表；
        # 没有命中时只有概览类泛问才收敛到最新导入表，其他问题保留全部表结构。
        if matched_tables or _is_overview_question(question):
            target_index = (
                matched_tables[0][0]
                if matched_tables
                else imported_sorted[0][0]
            )
            table_indices = [
                index
                for index in table_indices
                if index == target_index
                or not docs[index].imported_at
                or docs[index].display_name in question
                or docs[index].table_name in question
            ]
    metric_ranked = [
        index for index in ranked if docs[index].meta_type == "metric" and scores[index] > 0
    ]
    budget = max(0, top_k - len(table_indices))
    selected = [*table_indices, *metric_ranked[:budget]]

    # 指标命中不足时补核心指标，避免上下文缺少口径
    if len(selected) < top_k:
        for index in ranked:
            if index in selected:
                continue
            if docs[index].meta_type == "metric" and docs[index].meta_key in CORE_METRIC_KEYS:
                selected.append(index)
            if len(selected) >= top_k:
                break

    mode = "vector+keyword" if used_vector else "keyword"
    context = [docs[index].to_context() for index in selected]
    import_context = (
        _imported_table_context(db_rows, question, engine) if db_rows else ""
    )
    if import_context:
        context.insert(0, import_context)
    return context, mode
