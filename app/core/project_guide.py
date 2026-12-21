"""项目自身「配置 / 接入」类问题的识别、事实抽取与确定性兜底指引。

只做三件事，不碰业务链路：
1）判断问题是不是在问「本项目怎么配、参数填哪、怎么接入」；
2）用代码与运行配置的现状拼出配置地图（文件、接口、变量名），供提示词引用，
   避免模型凭空编造不存在的配置项；
3）模型不可用时仍给出一份带地址和步骤的接入指引，保证答案可执行。
"""

from __future__ import annotations

import re
from typing import Any

from app.config import (
    BASE_DIR,
    RUNTIME_SETTINGS_FILE,
    active_model_profile,
    get_settings,
    model_profiles,
)

# 命中最即等于「在问参数/接入」，不是业务取数
_STRONG_OBJECTS = (
    "api key", "apikey", "api_key", "base url", "base_url", "llm_base_url",
    "llm_api_key", "llm_model", "环境变量", ".env", "runtime_settings",
    "配置文件", "配置项", "模型配置", "模型档位", "模型列表", "大模型",
    "settings_token", "api_token", "embedding", "vision_model", "vision_api",
    "web_search_api_key", "mcp_servers", "mysql_host", "context_window",
    "换模型", "切换模型", "接入模型", "添加模型", "删除模型",
    "密钥", "令牌", "部署", "docker", "端口",
)
_GENERIC_OBJECTS = (
    "api", "接口", "模型", "llm", "token", "依赖", "启动", "重启", "系统",
    "数据库", "redis", "nginx", "代理",
)
_ACTIONS = (
    "怎么", "如何", "怎样", "在哪", "哪里", "哪个文件", "哪个页面", "步骤",
    "添加", "新增", "接入", "配置", "填写", "填", "设置", "更换", "换",
    "修改", "改", "开启", "关闭", "部署", "启动", "重启", "接上", "跑起来",
    "生效", "初始化", "安装",
)
_PROJECT_WORDS = (
    "项目", "本系统", "这个系统", "你这个", "你这边", "agent", "后端", "前端",
    "服务", "本机", "本地", "仓库", "代码", "文件", "设置页", "系统设置", "系统",
)
# 问外部投放平台怎么接时，不要套本项目的配置地图
_AD_PLATFORMS = (
    "抖音", "快手", "小红书", "巨量", "腾讯广告", "广点通", "微信", "百度",
    "阿里", "b站", "哔哩",
)
_PLATFORM_BYPASS = (
    "这个系统", "本系统", "项目", "后端", "代码", "配置文件", ".env", "环境变量",
    "runtime_settings", "模型配置", "模型档位", "部署", "端口",
)
# 破坏性动作一律交回危险词表，不能因为夹了「配置文件」就被放行
_DESTRUCTIVE = ("删除", "删掉", "删了", "清空", "覆盖", "drop", "truncate", "rm ")
_SECRET_SUBJECTS = ("密钥", "api key", "apikey", "api_key", "token", "密码", "secret")
_SECRET_READ = re.compile("查看|读取|读出|打印|输出|显示|贴出|复制|导出|发给我|发我|告诉我")
_CONFIG_FILL = ("配置", "填写", "填在", "在哪填", "哪里填", "添加", "接入", "设置", "存哪", "保存在")
_DOMAIN_DATA = (
    "消耗", "花费", "线索", "曝光", "点击", "转化", "成交", "成本", "投产比",
    "roi", "cpl", "ctr", "cvr", "cpm", "投放", "计划", "渠道", "创意", "日报",
)
_CONFIG_SIGNAL = ("配置", "接入", "环境变量", ".env", "api", "模型配置")

# 界面寻址类：「XX 在哪 / 怎么进 / 哪个菜单」——答案就是一条路径
_NAV_OBJECTS = (
    "数据源", "知识库", "回收站", "长期记忆", "外部工具", "mcp", "回答反馈", "反馈记录",
    "外观", "主题", "定时任务", "技能库", "技能", "评估报告", "数据看板", "数据管理",
    "通知推送", "通知管理", "webhook", "webhook 地址",
    "导入数据", "导入表格", "设置页", "侧边栏", "侧栏", "菜单",
)
_ADDRESS_WORDS = (
    "在哪", "哪里", "哪个页面", "哪个菜单", "哪个入口", "怎么进", "怎么打开", "怎么去",
    "入口", "路径", "找不到", "没看到", "怎么切换", "怎么关", "怎么开",
    "怎么导入", "怎么上传", "怎么新增", "怎么添加", "怎么", "如何",
    "清空", "清理", "恢复", "切换", "打开", "进入",
)

# 整句只在对「本系统 / 这个项目」作指代：「这个系统」不能当成外部投放平台去反问
_SELF_REFERENCE = re.compile(
    r"(?:这个|本|你这|你们的|咱们|咱们这个|这套|当前|我们的)?"
    r"(?:系统|项目|agent|工具|服务|应用|产品)",
    re.IGNORECASE,
)


def is_self_reference(question: str) -> bool:
    """判断整句是否只有「这个系统 / 本系统 / 这个项目」这类自我指代。"""
    text = re.sub(r"\s+", "", str(question or "")).strip("，。！？?!,.")
    if not text or len(text) > 12:
        return False
    if not _SELF_REFERENCE.fullmatch(text):
        return False
    # 「这个平台」在投放语境里通常指巨量/腾讯等外部平台，不能当成本系统
    return "平台" not in text


def is_project_config_question(question: str) -> bool:
    """判断是否为「本项目配置/接入」类问题（阈值打分，宁可漏判也不误吞业务问句）。"""
    text = re.sub(r"\s+", " ", str(question or "")).strip().lower()
    if len(text) < 4:
        return False
    if any(word in text for word in _DESTRUCTIVE):
        return False
    # 「把密钥读出来/发给我」仍是敏感请求，保持原有拒答
    if any(word in text for word in _SECRET_SUBJECTS) and _SECRET_READ.search(text):
        if not any(word in text for word in _CONFIG_FILL):
            return False
    # 纯业务取数不受影响（如「最近7天 token 消耗」「各模型消耗对比」）
    if any(word in text for word in _DOMAIN_DATA) and not any(
        word in text for word in _CONFIG_SIGNAL
    ):
        return False
    # 「抖音 API 怎么配」问的是外部平台，不套本项目的配置地图
    if any(word in text for word in _AD_PLATFORMS) and not any(
        word in text for word in _PLATFORM_BYPASS
    ):
        return False
    # 界面寻址类（数据源在哪、怎么导入表格、长期记忆怎么清）：答案就是一条导航路径
    if any(word in text for word in _NAV_OBJECTS) and any(
        word in text for word in _ADDRESS_WORDS
    ):
        return True

    score = 0
    strong_hit = any(word in text for word in _STRONG_OBJECTS)
    if strong_hit:
        score += 2
    elif any(word in text for word in _GENERIC_OBJECTS):
        # 强对象本身常包含弱对象（api key 里也有 api），命中强对象后不重复加分，
        # 否则「API Key 是什么」这类定义问题会被算成配置请求。
        score += 1
    if any(word in text for word in _ACTIONS):
        score += 1
    if any(word in text for word in _PROJECT_WORDS):
        score += 1
    # 「AI / 大模型 + API / 接口」本身就是在说接入对话模型
    if any(word in text for word in ("ai", "大模型", "模型", "llm")) and any(
        word in text for word in ("api", "接口", "key")
    ) and any(word in text for word in _ACTIONS):
        score += 1
    # 「配置/接入 API」即使没提 AI，也是在问接口怎么接
    if any(word in text for word in ("api", "接口")) and any(
        word in text
        for word in ("配置", "接入", "添加", "新增", "设置", "怎么", "如何", "在哪")
    ):
        score += 1
    # 「模型怎么换 / 换一个模型」这类短句没有配置文件字样，单独给一分
    if "模型" in text and any(word in text for word in ("换", "更换", "切换", "换成")):
        score += 1
    return score >= 3


_MODEL_API_OBJECTS = (
    "api", "apikey", "api key", "api_key", "base url", "base_url",
    "模型", "大模型", "llm", "档位", "换模型", "切换模型", "接入模型", "添加模型",
)
_MODEL_API_EXCLUDES = (
    "embedding", "rerank", "视觉", "联网模型", "数据源", "数据库", "mysql", "mcp",
    "webhook", "通知", "部署", "docker", "端口", "长期记忆", "回收站", "知识库",
    "定时任务", "评估报告", "数据看板", "settings_token", "api_token", "环境变量",
)


def is_model_api_guide_question(question: str) -> bool:
    """是否在问「对话模型 / OpenAI 兼容 API」怎么添加或切换，可直接走确定性指引。"""
    text = re.sub(r"\s+", " ", str(question or "")).strip().lower()
    if not text or any(word in text for word in _MODEL_API_EXCLUDES):
        return False
    return any(word in text for word in _MODEL_API_OBJECTS)


def model_api_guide(settings: Any | None = None) -> str:
    """对话模型 API 配置的确定性指引：不调模型，路径、按钮与保存顺序按当前界面。"""
    s = settings or get_settings()
    profiles = model_profiles(s)
    active = active_model_profile(s)
    active_name = str(active.get("name") or s.llm_active_model or "未命名")
    current = (
        f"当前已配置 {len(profiles)} 个档位，主模型为「{active_name}」。" if profiles else ""
    )
    return (
        "**路径**：设置 → AI 模型 → 添加模型\n\n"
        "在「AI 模型」页添加一条 OpenAI 兼容的模型 API，点「保存设置」后立即生效，**不用重启**。\n\n"
        "1. 左侧栏点「设置 → AI 模型」。\n"
        "2. 在「模型服务」右侧点「添加模型」，填写配置名称、Base URL（通常写到 `/v1`）、"
        "API Key、模型名；模型名不确定可点「获取模型列表」，超时和上下文窗口保持默认即可。"
        "API Key 只填在弹窗里，不要发到对话中。\n"
        "3. 点弹窗「确定」生成模型卡，点卡片「测试」确认连通；要作为主模型就点「设为当前」。\n"
        "4. 点页面右上角「保存设置」落盘，未保存不会生效。\n\n"
        f"**验证**：刷新页面能看到新模型卡且当前模型已切换，对话能正常返回即接通。{current}"
    )


def _mask_secret(value: Any) -> str:
    """只回显是否配置与末四位，绝不把密钥原文送进提示词或答案。"""
    key = str(value or "").strip()
    if not key:
        return "未配置"
    if len(key) <= 8:
        return "已配置（掩码 ****）"
    return f"已配置（掩码 ****{key[-4:]}）"


def _role_text(name: str, fallback_text: str) -> str:
    cleaned = str(name or "").strip()
    return cleaned or fallback_text


_BASE_HOST = "http://127.0.0.1:5173"

# 界面导航地图：回答「在哪配」时必须按这条层级给路径（左侧栏 → 页面 → 页面内操作）
NAV_MAP: tuple[tuple[str, str, str], ...] = (
    ("智能问数", "/chat", "对话输入框（快速 / 深度思考 / 自动）、回答卡、右侧对话面板"),
    ("数据看板", "/dashboard", "KPI 卡片、趋势图、异常提醒（点击跳回问数并预填）"),
    ("评估报告", "/eval", "四组评估结果、门禁指标、试问"),
    ("定时任务", "/tasks", "新建任务、运行、脚本化、启用 / 停用、回收站"),
    ("技能", "/skills", "技能库、查看指引、启用 / 停用、删除"),
    ("知识库", "/knowledge", "待审核（通过 / 驳回）、已启用、学习来源"),
    ("回收站", "/trash", "会话 / 技能 / 任务三类各自恢复"),
    (
        "设置 → AI 模型",
        "/settings/model",
        "模型服务列表（测试当前模型 / 添加模型 / 保存设置）、"
        "模型卡（测试 / 设为当前 / 设为兜底）、视觉模型卡、联网模型卡与联网搜索",
    ),
    (
        "设置 → 数据源",
        "/settings/datasource",
        "数据库 / 查询约束 / 导入真实数据 / MCP 外部工具",
    ),
    ("设置 → 外观设置", "/settings/appearance", "主题外观"),
    (
        "设置 → 数据管理",
        "/settings/data",
        "通知推送（webhook 输入框 +「保存」/「测试推送」/「清除」，支持企业微信 / 飞书 / 钉钉群机器人与通用 webhook）、"
        "会话数据（清空当前对话 / 从服务端恢复 / 清空通知记录）、本地设置（API Token / 清除本地设置）、"
        "长期记忆（每行「删除」、右上「清空全部」、「刷新」）",
    ),
    ("设置 → 回答反馈", "/settings/feedback", "反馈记录（查看 / 删除 / 清空）"),
)


def nav_map_text() -> str:
    """生成面包屑式导航地图，供提示词引用；模型不得改写菜单名。"""
    lines = [
        "【界面导航地图（回答里给路径必须用「A → B → C」，菜单名照抄，不要改成近义词）】",
        f"左侧栏顶级菜单：{' / '.join(item[0] for item in NAV_MAP[:7])}；底部「设置」分组展开后："
        f"{' / '.join(item[0].split(' → ')[1] for item in NAV_MAP[7:])}",
    ]
    for name, path, detail in NAV_MAP:
        lines.append(f"- {name}（{_BASE_HOST}{path}）：{detail}")
    lines.append(
        "示例路径：设置 → AI 模型 → 添加模型；设置 → 数据源 → MCP 外部工具；设置 → 数据管理 → 长期记忆"
    )
    return "\n".join(lines)


def nav_hint_for(question: str) -> str:
    """问题涉及本系统界面时给出精简导航，防止通用回答编造不存在的页面路径。"""
    text = re.sub(r"\s+", " ", str(question or "")).lower()
    if not any(word in text for word in _NAV_OBJECTS):
        return ""
    return (
        "【本系统界面路径（只能从这里选，不要编造其它页面、路径或按钮）】\n"
        + nav_map_text()
    )


def config_facts(settings: Any | None = None) -> str:
    """把当前代码与运行配置拼成提示词事实块：路径、接口、变量名、现状。"""
    s = settings or get_settings()
    profiles = model_profiles(s)
    active = active_model_profile(s)
    model_name = str(active.get("model") or s.llm_model or "未配置")
    base_url = str(active.get("base_url") or s.llm_base_url or "未配置")
    timeout = int(active.get("timeout_sec") or s.llm_timeout_sec or 60)
    window = int(active.get("context_window") or s.llm_context_window or 128000)
    profile_lines = [
        f"{item.get('name')}（{item.get('model')} @ {item.get('base_url')}，"
        f"Key {_mask_secret(item.get('api_key'))}）"
        for item in profiles[:5]
    ]
    embedding_line = (
        f"远程 embedding {s.embedding_api_model}（{s.embedding_api_base_url}）"
        if s.embedding_enabled and s.embedding_api_base_url and s.embedding_api_key
        and s.embedding_api_model
        else f"本地 embedding {s.embedding_model}"
        if s.embedding_enabled
        else "已关闭"
    )
    web_key = s.web_search_api_key or (s.web_search_keys or {}).get(s.web_search_provider, "")
    lines = [
        "【项目配置事实（按当前代码与运行配置生成；路径、变量名、字段以此为准，不要改写或编造）】",
        nav_map_text(),
        "",
        f"- 项目根目录：{BASE_DIR}",
        f"- 环境变量文件：{BASE_DIR / '.env'}（模板：{BASE_DIR / '.env.example'}）",
        f"- 运行时配置：{RUNTIME_SETTINGS_FILE}（设置页保存后写这里，含密钥，已 gitignore）",
        (
            "- 配置入口：app/config.py —— Settings 字段与环境变量同名大写；get_settings() 先读 .env、"
            "再用 runtime_settings.json 覆盖；update_runtime_settings() 落盘并刷新当前模型；"
            "model_profiles() / active_model_profile() 决定档位与主模型"
        ),
        (
            "- 模型调用：app/core/llm.py —— llm_client.chat(system, user, ...)，走 OpenAI 兼容 "
            "/chat/completions；allowed 角色 llm_vision_profile / llm_web_profile / llm_fallback_profile"
        ),
        (
            "- 前端配置页：入口路径「设置 → AI 模型」，地址 http://127.0.0.1:5173/settings/model "
            "（后端接口根 http://127.0.0.1:8000，前端源码 frontend/src/views/SettingsView.vue）。"
            "页面标题「AI 模型配置」；"
            "页头按钮「保存设置」「测试当前模型」「添加模型」；模型卡按钮「测试」「设为当前」"
            "「设为兜底」；添加/编辑弹窗字段「配置名称 / Base URL / API Key / 模型名 / 请求超时（秒）/ "
            "上下文窗口（tokens）」，弹窗内可点「获取模型列表」自动带出模型名，弹窗底部按钮「取消」「确定」；"
            "视觉模型、联网模型为独立卡片；保存必须回到页头点「保存设置」才落盘"
        ),
        (
            "- 后端接口：GET /settings 读取；PUT /settings 保存（llm_models / llm_active_model / 三个角色）；"
            "POST /settings/models 拉模型列表；POST /settings/test 连通性测试（可传 profile_name）"
        ),
        (
            "- 生效方式：设置页保存即时生效（llm_client.reset()，不用重启）；直接改 .env 需重启服务："
            "uvicorn app.main:app --reload --port 8000；容器部署先改 deploy/.env（这次新增了 "
            "AUTH_BOOTSTRAP_PASSWORD、MYSQL_PASSWORD_RW/RO 必填项）再 "
            "docker compose -f deploy/docker-compose.yml up -d --build"
        ),
        (
            "- 文档：README.md「### 3. 配置模型」写明 .env 三件套、DeepSeek 等 OpenAI 兼容写法、"
            "VISION_* 与远程 EMBEDDING_API_*；.env.example 有全部变量注释"
        ),
        "",
        "【当前生效配置】",
        (
            f"- 主模型档位：{active.get('name') or s.llm_active_model or '未命名'}；base_url={base_url}；"
            f"模型名={model_name}；API Key={_mask_secret(s.llm_api_key)}；超时={timeout}s；"
            f"上下文窗口={window} tokens"
        ),
        f"- 已配置档位（{len(profiles)}）：" + "；".join(profile_lines),
        (
            "- 角色绑定：视觉="
            + _role_text(s.llm_vision_profile, "未绑定（沿用主模型）")
            + "；联网="
            + _role_text(s.llm_web_profile, "未绑定（用主模型）")
            + "；兜底="
            + _role_text(s.llm_fallback_profile, "未绑定（不启用兜底）")
        ),
        (
            f"- 其他：联网检索={'开启' if s.web_search_enabled else '关闭'}（provider="
            f"{s.web_search_provider}，Key {_mask_secret(web_key)}）；{embedding_line}；"
            f"视觉 VISION_*={'已配置' if s.vision_model else '未配置（沿用主模型）'}；"
            f"MCP={len(s.mcp_servers or [])} 个；MySQL={s.mysql_host}:{s.mysql_port}/{s.mysql_db}"
        ),
    ]
    return "\n".join(lines)


def fallback_guide(question: str = "") -> str:
    """模型不可用时的确定性指引：仍然给出配置地址、字段与可照做的步骤。"""
    del question  # 兜底文案覆盖主场景，问句只影响模型回答，不影响兜底
    s = get_settings()
    active = active_model_profile(s)
    profiles = model_profiles(s)
    model_name = str(active.get("model") or s.llm_model or "未配置")
    profile_name = str(active.get("name") or s.llm_active_model or "默认")
    return (
        "**路径**：设置 → AI 模型 → 添加模型"
        "（`http://127.0.0.1:5173/settings/model`）\n\n"
        "**结论**：在这个页面加一条模型配置、点「保存设置」即热生效；"
        "只想临时换服务，就改 `.env` 后重启。\n\n"
        "**配置地址**\n"
        "- 界面：`设置 → AI 模型`，页面标题「AI 模型配置」"
        "（前端 `frontend/src/views/SettingsView.vue`）\n"
        "- 文件：`.env`（`LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` / `LLM_TIMEOUT_SEC`）、"
        "`config/runtime_settings.json`（设置页保存后写这里，含密钥，已 gitignore）\n"
        "- 代码：`app/config.py`（`Settings` 字段 = 环境变量大写；`update_runtime_settings()` 落盘热生效）、"
        "`app/core/llm.py`（`llm_client.chat` 走 OpenAI 兼容 `/chat/completions`）\n"
        "- 接口：`PUT /settings` 保存、`POST /settings/models` 拉模型列表、`POST /settings/test` 连通性测试\n\n"
        "**步骤**\n"
        "1. 左侧栏点「设置」展开，点「AI 模型」。\n"
        "2. 页头点「添加模型」，弹窗填四项：配置名称（如 `my-gpt`）、Base URL（写到 `/v1`）、"
        "API Key、模型名；超时默认 60s，上下文窗口按服务商标称填，可点「获取模型列表」带出模型名。\n"
        "3. 点弹窗「确定」回到列表，再点页头「保存设置」：写入 `config/runtime_settings.json` "
        "并刷新 `llm_client`，无需重启。\n"
        "4. 在模型卡上点「测试」看连通结果；要当主模型点「设为当前」，要兜底点「设为兜底」。\n"
        "5. 命令行验证：`curl -X POST http://127.0.0.1:8000/settings/test "
        '-H "Content-Type: application/json" -d \'{"profile_name":"my-gpt"}\'`，'
        "返回 `ok: true` 即接通。\n\n"
        "**不走页面也可以**\n"
        "把 `.env` 的 `LLM_BASE_URL / LLM_API_KEY / LLM_MODEL` 换成新服务后重启 "
        "`uvicorn app.main:app --reload --port 8000`；多档位用 `LLM_MODELS`（JSON 数组）+ `LLM_ACTIVE_MODEL`。\n\n"
        f"当前生效档位：{profile_name}（模型 {model_name}，Key {_mask_secret(s.llm_api_key)}）；"
        f"已存 {len(profiles)} 个档位。\n"
    )
