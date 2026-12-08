from typing import Any, TypedDict


class AgentState(TypedDict, total=False):
    """LangGraph 状态。

    total=False 便于节点只返回增量字段；缺失键由各节点用 get 兜底。
    """

    request_id: str
    session_id: str | None
    question: str
    # 本轮用户原句；多轮补全只用于提示词，时间/维度/异常解析一律看原句
    original_question: str
    # 命中的技能名（app/skills/library/*/SKILL.md），未命中为空
    skill_name: str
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
    # 用户本轮显式指定的阈值：{metric: {"op": "gt"/"lt", "value": float}}
    user_thresholds: dict[str, dict[str, Any]]
    period_changes: list[dict[str, Any]]
    time_matched: bool  # 时间表达是否被明确识别
    truncated: bool  # 结果是否因 LIMIT/fetchmany 截断
    boundary_message: str  # 模板能力边界文案（对比类问题）
    report: str
    trace: list[dict[str, Any]]
