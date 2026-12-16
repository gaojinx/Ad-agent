"""Prometheus 指标：请求计数/延迟直方图/LLM token 消耗/SQL 执行/Agent 意图分布。

设计原则：
- 指标注册在模块级（Prometheus 客户端全局单例）；
- path 用路由模板（非原始 URL）避免高基数；
- /metrics 输出走独立端点（业务 /metrics 已占用，改用 /prometheus/metrics）。
"""

from __future__ import annotations

import time

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

REGISTRY = CollectorRegistry()

HTTP_REQUESTS = Counter(
    "http_requests_total",
    "HTTP 请求总数",
    labelnames=["method", "path", "status"],
    registry=REGISTRY,
)

HTTP_DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP 请求延迟（秒）",
    labelnames=["method", "path"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0),
    registry=REGISTRY,
)

LLM_TOKENS = Counter(
    "llm_tokens_total",
    "LLM token 消耗",
    labelnames=["type"],  # prompt / completion
    registry=REGISTRY,
)

SQL_EXECUTIONS = Counter(
    "sql_executions_total",
    "SQL 执行结果",
    labelnames=["result"],  # valid / invalid / error
    registry=REGISTRY,
)

AGENT_REQUESTS = Counter(
    "agent_requests_total",
    "Agent 请求意图分布",
    labelnames=["intent"],
    registry=REGISTRY,
)

ACTIVE_SESSIONS = Gauge(
    "active_sessions",
    "当前活跃会话数（内存 L1）",
    registry=REGISTRY,
)


def get_metrics() -> bytes:
    """输出 Prometheus 文本格式指标。"""
    return generate_latest(REGISTRY)


def record_http(method: str, path: str, status: int, duration_sec: float) -> None:
    """中间件调用：记录单次请求。path 传路由模板（如 /chat）非原始 URL。"""
    HTTP_REQUESTS.labels(method=method, path=path, status=str(status)).inc()
    HTTP_DURATION.labels(method=method, path=path).observe(duration_sec)


def record_llm_tokens(prompt: int, completion: int) -> None:
    """trace_log 时点采集：累计本请求 token 消耗。"""
    if prompt > 0:
        LLM_TOKENS.labels(type="prompt").inc(prompt)
    if completion > 0:
        LLM_TOKENS.labels(type="completion").inc(completion)


def record_sql(result: str) -> None:
    """SQL 校验/执行结果。result: valid / invalid / error。"""
    SQL_EXECUTIONS.labels(result=result).inc()


def record_agent(intent: str) -> None:
    """Agent 意图分布（in_scope / out_of_scope / unsafe）。"""
    AGENT_REQUESTS.labels(intent=intent or "unknown").inc()


def route_path(request) -> str:
    """取路由模板路径（避免高基数）；无路由时退化为原始 path 前缀。"""
    route = request.scope.get("route")
    if route and hasattr(route, "path"):
        return str(route.path)
    # 未匹配路由（404 等）：截原始 path 到前 60 字符
    return request.url.path[:60]
