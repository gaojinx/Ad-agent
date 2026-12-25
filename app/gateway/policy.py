"""网关策略：角色 → 工具白名单 + 语义层版本管理。

白名单是「每个会话/角色只看到被允许的工具」的落点：
- analyst  分析师（外部会话默认）：全部瘦工具
- agent    站内 Agent 会话：全部瘦工具（行级权限由语义层 role_filters 收敛）
- viewer   只读访客：只能看目录与元数据，不能取数
- admin    管理员：全部工具（Key 管理另走设置令牌的 HTTP 接口）
"""

from __future__ import annotations

from collections.abc import Iterable

from app.config import get_settings, update_runtime_settings
from app.mcp import data_tools, report_tools
from app.semantic.loader import semantic_version

REPORT_TOOLS = tuple(report_tools.TOOL_NAMES)
DATA_TOOLS = tuple(data_tools.TOOL_NAMES)
ALL_TOOLS = REPORT_TOOLS + DATA_TOOLS
_DATA_READ_TOOLS = ("list_data_sources_tool", "get_data_schema_tool", "get_metric_definitions_tool")
_QUERY_TOOLS = (
    "query_ad_stat_tool",
    "query_ad_plan_tool",
    "query_ad_creative_tool",
    "query_imported_data_tool",
)

ROLE_TOOLS: dict[str, tuple[str, ...]] = {
    "admin": ALL_TOOLS,
    "analyst": ALL_TOOLS,
    "agent": ALL_TOOLS,
    "viewer": ("list_reports_tool", "get_report_schema_tool", "get_semantic_version_tool") + _DATA_READ_TOOLS,
}

# 设置页工具管理分组：(key, 展示名, 工具名)
TOOL_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("report", "语义报表", REPORT_TOOLS),
    ("query", "数据域查询", _QUERY_TOOLS),
    ("catalog", "目录与口径", _DATA_READ_TOOLS),
)
_TOOL_GROUP_META: dict[str, tuple[str, str]] = {
    name: (key, label) for key, label, names in TOOL_GROUPS for name in names
}


class PolicyError(Exception):
    """网关策略拒绝（白名单 / 角色未知 / 版本不匹配）。"""


def known_roles() -> list[str]:
    return list(ROLE_TOOLS)


def disabled_tools() -> set[str]:
    """当前被管理员停用的内置工具名（忽略配置里的未知名称）。"""
    names = get_settings().mcp_disabled_tools or []
    return {str(name) for name in names if str(name) in ALL_TOOLS}


def is_tool_enabled(tool: str) -> bool:
    return tool in ALL_TOOLS and tool not in disabled_tools()


def role_tools(role: str) -> list[str]:
    """角色原始工具白名单（含已停用工具，用于设置页管理展示）。"""
    tools = ROLE_TOOLS.get(str(role or "").strip())
    if tools is None:
        return []
    return list(tools)


def allowed_tools(role: str) -> list[str]:
    """角色当前可见的工具清单：白名单 ∩ 未停用工具。"""
    disabled = disabled_tools()
    return [name for name in role_tools(role) if name not in disabled]


def normalize_disabled_tools(values: Iterable[object]) -> list[str]:
    """校验并归一化停用工具清单（拒绝未知工具名，保持 ALL_TOOLS 顺序）。"""
    requested = [str(item).strip() for item in values if str(item).strip()]
    invalid = sorted({name for name in requested if name not in ALL_TOOLS})
    if invalid:
        raise PolicyError(f"未知工具：{'、'.join(invalid)}")
    wanted = set(requested)
    return [name for name in ALL_TOOLS if name in wanted]


def set_disabled_tools(values: Iterable[object]) -> list[str]:
    """持久化停用工具清单；热生效于白名单、目录、MCP 协议与站内 Agent。"""
    normalized = normalize_disabled_tools(values)
    update_runtime_settings({"mcp_disabled_tools": normalized})
    return normalized


def tool_group(tool: str) -> tuple[str, str]:
    """返回工具所属分组 (key, 展示名)。"""
    return _TOOL_GROUP_META.get(tool, ("other", "其他"))


def check_tool(role: str, tool: str) -> None:
    """校验角色可调用该工具且工具未停用，否则抛 PolicyError。"""
    role = str(role or "").strip()
    if role not in ROLE_TOOLS:
        raise PolicyError(f"未知角色：{role!r}")
    if tool not in ROLE_TOOLS[role]:
        raise PolicyError(f"角色 {role} 不在工具 {tool} 的白名单内，可用：{ROLE_TOOLS[role]}")
    if tool in disabled_tools():
        raise PolicyError(f"工具 {tool} 已停用，可在设置页「内置 MCP 工具管理」中重新启用")


def check_version(required: int | None) -> int:
    """版本管理：调用方锁定的语义层版本与当前不一致时拒绝，返回当前版本。"""
    current = semantic_version()
    if required is not None and int(required) != current:
        raise PolicyError(
            f"语义层版本不匹配：调用方锁定 v{required}，当前 v{current}；"
            "请通过 get_semantic_version_tool 对齐后再试"
        )
    return current


def semantic_version_safe() -> int | None:
    """读当前语义层版本；声明文件异常时返回 None（审计里记 unknown，不阻断调用）。"""
    try:
        return semantic_version()
    except Exception:
        return None
