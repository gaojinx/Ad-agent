"""MCP Server（瘦工具层）：对外只暴露少量通用查询工具。

工具清单（4 个，控制在 3~8 个）：
- list_reports_tool()                     目录：有哪些报表/指标
- get_report_schema_tool(report)          元数据：维度、指标、参数
- query_report_tool(report, ...)          一个通用查询工具打天下
- get_semantic_version_tool()             语义层版本（调用方对齐口径用）

模块（按需导入，保持包初始化零依赖以避免与网关的循环引用）：
- app.mcp.report_tools    纯函数实现（网关 facade 进程内直接调用，同一份口径）
- app.mcp.report_server   MCP 协议封装（stdio / streamable-http 供外部 AI 会话接入）
"""
