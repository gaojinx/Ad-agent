"""语义层：指标 / 维度 / 报表 / 权限规则的声明式定义（带版本号）。

分层位置（自上而下）：
    AI 会话 → MCP 网关（app.gateway） → MCP Server 瘦工具（app.mcp）
    → 语义层（本包） → 数仓只读副本（app.core.db 只读引擎，最小权限账号）

语义层是数据面唯一的「口径与权限」事实源：
- loader  从 config/semantic/*.yaml 加载声明式定义并校验交叉引用；
- compiler 把 query_report_tool 的结构化请求编译成参数化 SQL（标识符白名单 + 值全部绑定）；
- executor 用只读账号执行（root 硬禁用），绝不经手写路径。
"""

from app.semantic.compiler import SemanticError, compile_query
from app.semantic.executor import execute_query
from app.semantic.loader import load_manifest, semantic_version
from app.semantic.models import DimensionDef, MetricDef, QueryRequest, ReportDef, SemanticManifest

__all__ = [
    "DimensionDef",
    "MetricDef",
    "QueryRequest",
    "ReportDef",
    "SemanticError",
    "SemanticManifest",
    "compile_query",
    "execute_query",
    "load_manifest",
    "semantic_version",
]
