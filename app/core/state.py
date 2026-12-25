from typing import Any, TypedDict


class AgentState(TypedDict, total=False):
    """LangGraph 状态。

    total=False 便于节点只返回增量字段；缺失键由各节点用 get 兜底。
    """

    request_id: str
    session_id: str | None
    # 发起本轮的用户 id（账号体系下为 app_user.id）；积分扣减按它记账
    user_id: str
    question: str
    # 本轮用户原句；多轮补全只用于提示词，时间/维度/异常解析一律看原句
    original_question: str
    # 按需理解节点产出的独立问句；为空表示未触发/未改写
    normalized_question: str
    understanding_applied: bool
    understanding_reason: str
    needs_clarification: bool
    clarification_question: str
    # 问题来源：app 表示由软件内跳转/下钻产生（看板 KPI、评估试问等），
    # 通用回答不附加投放域引导语；空表示用户手输
    question_source: str
    # 命中的技能名（app/skills/library/*/SKILL.md），未命中为空
    skill_name: str
    # 用户输入框显式引用的技能名，优先于关键词自动路由；空表示自动
    skill_override: str
    # 用户显式引用的指标 / 数据表：[{type,label,value}]
    user_references: list[dict[str, Any]]
    started_at: float
    # 本轮回复的硬截止时间戳（秒）；到时未完成由外层超时收口，节点边界据此提前止损
    deadline: float
    attachment_context: str
    attachment_names: list[str]
    # 本轮附件 ID 列表（相邻追问沿用上一轮附件），视频读取等按原始附件内容解析
    attachment_ids: list[str]
    intent: str  # in_scope / out_of_scope / unsafe
    intent_reason: str
    invalid_question: bool  # 无意义输入（纯数字/符号/单字重复），用于给出“没看懂”而非“超出范围”
    intent_uncertain: bool  # 未命中关键词但像正常提问：范围判定交给模型，模板兜底不得直接出 SQL
    clarify_question: bool  # 只给了时间/数字、没给指标，需要反问澄清
    clarify_message: str  # 反问澄清的完整文案（reject 直接使用）
    reply_title: str  # 拒答/澄清场景的用户可见标题，优先于默认标题
    general_answer: bool  # 域外问题已由模型正常回答（末尾附投放分析引导）
    project_help: bool  # 项目配置/接入类问题，走 config_answer 按代码现状给地址与步骤
    data_status: bool  # 数据覆盖情况（最新到几号/有哪些数据源），查库直答
    metric_definition: bool  # 指标口径问题（含显式引用指标），直接按 metrics 配置回答
    mcp_server: str  # 域外问题命中的 MCP server 名（外部工具链路，空表示未走该链路）
    mcp_tool: str  # 实际调用的工具名
    action_type: str  # 对话动作：create_skill / create_task / run_task / ... / set_target / create_alert_rule
    action_question: str  # 动作要求固化的数据问题（空表示沿用上一轮）
    action_frequency: str
    action_time: str
    action_weekday: int
    action_task_id: str  # 任务操作的目标任务 id
    action_task_code: str  # 用户在对话里使用的任务短标识，例如 T-8F3A2C
    action_name: str  # 已创建的技能名/任务名，供前端标识
    # set_target / create_alert_rule 的结构化参数（metric/op/value/period/scope/consecutive）
    action_params: dict[str, Any]
    meta_context: list[str]
    sql: str
    # 语义通道（DATA_CHANNEL=semantic）：query_report_tool 查询规格
    # {report, metrics, dimensions, filters, order_by, limit, date_start, date_end}
    # 数据 MCP 通道（DATA_CHANNEL=mcp）：{tool, args}，tool 为数据域工具名
    query_spec: dict[str, Any]
    sql_valid: bool
    # SQL 校验后实际引用的表（小写），用于按查询数据源判断新鲜度
    sql_tables: list[str]
    validate_msg: str
    retry_count: int
    # 数字ID归属识别（账号ID/客户ID）与面向用户的解释；客户ID时按名下账号拆分
    entity_note: str
    entity_kind: str
    entity_accounts: list[dict[str, str]]
    identity_only: bool  # 只问“这个ID是什么”，不取数
    exec_error: bool
    result_ok: bool
    rows: list[dict[str, Any]]
    columns: list[str]
    anomalies: list[dict[str, Any]]
    # 用户本轮显式指定的阈值：{metric: {"op": "gt"/"lt", "value": float}}
    user_thresholds: dict[str, dict[str, Any]]
    period_changes: list[dict[str, Any]]
    # 账户自适应基线（baselines.compute_baselines 产物）：by_object/account/window
    baselines: dict[str, Any]
    time_matched: bool  # 时间表达是否被明确识别
    date_start: str  # 实际解析出的统计区间（ISO 日期），供前端展示
    date_end: str
    # 追问可继承的上一轮时间范围 ["YYYY-MM-DD", "YYYY-MM-DD"]，本轮带时间时不生效
    inherited_date_range: list[str]
    # 看板下钻等场景携带的分析上下文：{date_start, date_end, data_source, channel, plan}
    # 问题本身不带时间表达时优先按该区间统计；channel/plan 作为提示词上下文注入
    analysis_context: dict[str, Any]
    truncated: bool  # 结果是否因 LIMIT/fetchmany 截断
    data_warning: str  # 数据新鲜度提醒（滞后或区间超出截止日）
    data_latest: str  # 本次 SQL 引用事实表的最早数据截止日（ISO 日期）
    range_note: str  # 滚动窗口被对齐到最后可用日时的口径说明
    metric_boundary_note: str  # 问到库内没有的指标（如利润）时的口径限制说明
    boundary_message: str  # 模板能力边界文案（对比类问题）
    # 多轮上下文：最近几轮 user/assistant 消息与旧轮次摘要，由 app/core/context.py 注入
    history: list[dict[str, Any]]
    context_summary: str  # 旧轮次的模型摘要 + 任务续开摘要（长度随模型窗口缩放）
    context_hint: str  # 追问改写兜底模式的结构化上下文提示（空表示无需提示）
    # 本轮预加载的纠错规则（当前用户 + 全局），按节点 target_node 筛选后注入提示词
    correction_rules: list[dict[str, Any]]
    # 命中工具/纠错等轻量辅助信息（保留扩展位，不影响主状态）
    report: str
    # 实际作答模型（主模型失败由兜底接管时记录真实配置），供前端如实标注
    answer_model: dict[str, Any]
    # 用户消息中包含的链接及抓取结果（供链接内容分析使用）
    link_urls: list[str]
    link_lookup: dict[str, Any]
    # 自定义流程（playbook）嵌套深度：流程步骤执行时 +1，步骤内部不再触发流程匹配
    playbook_depth: int
    # 命中并执行的自定义流程信息（id/name/steps/failed），随响应回传前端
    playbook: dict[str, Any]
    knowledge_refs: list[dict[str, Any]]
    # 联网检索结果 {ok, provider, count, urls, query, reason, source, error}；未触发检索时为空
    web_lookup: dict[str, Any]
    # AI 联网判定 {need_web, query, reason, source}：决定是否检索、检索词与提示词/模型选择
    web_decision: dict[str, Any]
    # 本轮回答模式：fast（默认）/ deep（深度思考）/ auto（模型按难度自行判断）
    thinking_mode: str
    # auto 落地后的实际模式与判断依据（fast/deep 时分别固定为选中的模式）
    thinking_resolved: str
    thinking_reason: str
    # 思考过程 {mode, text, chars, tokens, seconds}：仅深度思考有 text，供前端折叠展示
    reasoning: dict[str, Any]
    # 简单取数直答档：结果极少且无异常无环比，回答 1-3 句直出、不带建议与追问
    direct_answer: bool
    # 本轮作答形态（lookup/rank/compare/trend/diagnose/decide/summary/explain），决定骨架与建议栏
    answer_shape: str
    # 回答末尾的上下文追问与下一步问题（由 followups.build 生成，随响应返回前端）
    follow_up: str
    suggestions: list[dict[str, str]]
    trace: list[dict[str, Any]]
