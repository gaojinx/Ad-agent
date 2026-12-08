from typing import Any, TypedDict


class AgentState(TypedDict, total=False):
    """LangGraph 状态。

    total=False 便于节点只返回增量字段；缺失键由各节点用 get 兜底。
    """

    request_id: str
    session_id: str | None
    question: str
    started_at: float
    attachment_context: str
    attachment_names: list[str]
    intent: str  # in_scope / out_of_scope / unsafe
    intent_reason: str
    meta_context: list[str]
    sql: str
    sql_valid: bool
    validate_msg: str
    retry_count: int
    exec_error: bool
    result_ok: bool
    rows: list[dict[str, Any]]
    columns: list[str]
    anomalies: list[dict[str, Any]]
    period_changes: list[dict[str, Any]]
    report: str
    trace: list[dict[str, Any]]
