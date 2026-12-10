"""本地演示用 MCP server（stdio）。

提供 2 个模拟外部工具，用于验证 ad-agent 的 MCP 接入链路与作品集演示：
- list_rooms：返回会议室清单（模拟“行政数据不在投放数仓里、由外部系统管理”的场景）
- query_room：按会议室名查容量、设备与今日预订情况

用法（数据源页添加 stdio 类型 MCP 服务）：
    command: <项目 .venv 的 python 绝对路径>
    args:    <项目根>/scripts/mcp_demo_server.py

飞书真实接入模板（拿到 App ID/Secret 后替换）：
    command: npx
    args:    -y @larksuiteoapi/lark-mcp mcp -a <App ID> -s <App Secret>
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp.server.mcpserver import MCPServer

server = MCPServer(
    name="demo-tools",
    title="演示外部工具",
    description="模拟企业会议室预订系统：行政数据不在 ad_agent 数仓里，需经 MCP 查询",
)

_ROOMS = [
    {"room": "梦想大会议室", "capacity": 20, "equipment": "投屏/白板/视频会议", "today": "14:00-16:00 已订"},
    {"room": "启航中会议室", "capacity": 10, "equipment": "投屏/白板", "today": "全天空闲"},
    {"room": "蜂鸟小会议室", "capacity": 4, "equipment": "白板", "today": "10:00-11:00 已订"},
    {"room": "远航培训室", "capacity": 40, "equipment": "投屏/音响/直播", "today": "全天空闲"},
]


@server.tool(name="list_rooms", description="列出全部会议室：名称、容纳人数、设备、今日预订情况")
def list_rooms() -> str:
    lines = ["| 会议室 | 容纳 | 设备 | 今日 |", "| --- | ---: | --- | --- |"]
    for item in _ROOMS:
        lines.append(
            f"| {item['room']} | {item['capacity']} 人 | {item['equipment']} | {item['today']} |"
        )
    return "\n".join(lines)


@server.tool(name="query_room", description="按会议室名称查询容量、设备与今日预订；room 为名称关键词，支持部分匹配")
def query_room(room: str) -> str:
    keyword = (room or "").strip().lower()
    matched = [item for item in _ROOMS if keyword in item["room"].lower()]
    if not matched:
        return f"会议室系统中没有找到包含「{room}」的会议室。"
    parts = []
    for item in matched:
        parts.append(
            f"- {item['room']}：容纳 {item['capacity']} 人，设备 {item['equipment']}，"
            f"今日 {item['today']}"
        )
    return "\n".join(parts)


if __name__ == "__main__":
    server.run("stdio")
