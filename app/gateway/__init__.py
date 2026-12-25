"""MCP 网关：AI 会话与 MCP Server 之间唯一的管控平面。

职责（对应架构图）：
- 鉴权        keys.py     API Key → 会话/角色，外部会话走 HTTP Authorization，
                          站内 Agent 走进程内 facade（角色由服务端指定）
- 工具白名单  policy.py   每个角色只看到被允许的工具（viewer 不能 query_report_tool）
- 限流        复用 app.core.ratelimit，按会话每分钟限额
- 审计日志    audit.py    每次工具调用落 JSONL（谁/何时/什么工具/是否成功/耗时/语义层版本）
- 版本管理    policy.py   调用方可 require_version 锁定语义层版本，版本漂移即拒绝

模块（按需导入，保持包初始化零依赖以避免与 MCP server 的循环引用）：
- app.gateway.facade    进程内统一调用入口（站内 Agent / IM 机器人）
- app.gateway.router    HTTP 托管（streamable-http MCP 端点 + Key/审计管理接口）
"""
