import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# 本地 BGE 已缓存在 ~/.cache/huggingface：在 huggingface_hub 首次导入前关闭其
# 在线检查（该库导入时读取此常量），网络抖动时的重试曾把首个请求拖慢 85~125s。
# 换新 embedding 模型需临时清掉该变量让其联网下载。
os.environ.setdefault("HF_HUB_OFFLINE", "1")

BASE_DIR = Path(__file__).resolve().parent.parent
RUNTIME_SETTINGS_FILE = BASE_DIR / "config" / "runtime_settings.json"

# 模型能力标识：text=文本对话，vision=图片/视觉理解，video=视频理解（关键帧按图片发送，因此同时包含 vision）
MODEL_CAPABILITIES: tuple[str, ...] = ("text", "vision", "video")
MODEL_CAPABILITY_LABELS: dict[str, str] = {
    "text": "文本对话",
    "vision": "视觉",
    "video": "视频",
}
# 角色 → 所需能力：主模型/联网/兜底需文本，视觉模型需视觉，视频读取模型需视频
ROLE_CAPABILITY_RULES: tuple[tuple[str, str, str], ...] = (
    ("llm_active_model", "text", "当前使用模型"),
    ("llm_vision_profile", "vision", "视觉模型"),
    ("llm_video_profile", "video", "视频读取模型"),
    ("llm_web_profile", "text", "联网模型"),
    ("llm_fallback_profile", "text", "兜底模型"),
)
# 与前端 SettingsView 的推断规则保持一致
_VISION_MODEL_PATTERN = re.compile(
    r"(^|[-_/])vl([-_]|$)|vision|omni|gpt-4o|gpt-4\.1|gpt-4\.5|gpt-4-turbo|gpt-5"
    r"|(^|[-_/])o[134](-|$)|gemini|claude|doubao-seed|glm-4(?:\.\d+)?v|step-1[vo]"
    r"|llava|pixtral|internvl|minicpm-v|kimi-latest|flash",
    re.IGNORECASE,
)
_VIDEO_MODEL_PATTERN = re.compile(r"gemini|omni|video", re.IGNORECASE)


def normalize_model_capabilities(value: Any) -> list[str]:
    """把能力字段规整为去重、固定顺序的合法列表；缺失或空值回退为 text。"""
    raw: list[str] = []
    if isinstance(value, str):
        raw = [part.strip().lower() for part in value.split(",")]
    elif isinstance(value, (list, tuple, set)):
        raw = [str(part).strip().lower() for part in value]
    picked = {item for item in raw if item in MODEL_CAPABILITIES}
    if not picked:
        picked.add("text")
    if "video" in picked:
        picked.add("vision")
    return [key for key in MODEL_CAPABILITIES if key in picked]


def infer_model_capabilities(model_name: str) -> list[str]:
    """按常见模型名推断能力，仅用于历史配置缺省能力时的兜底，用户可在设置页手动修正。"""
    value = str(model_name or "").strip()
    picked = {"text"}
    if value and _VISION_MODEL_PATTERN.search(value):
        picked.add("vision")
    if value and _VIDEO_MODEL_PATTERN.search(value):
        picked.update(("vision", "video"))
    return [key for key in MODEL_CAPABILITIES if key in picked]


def model_has_capability(profile: dict[str, Any] | None, capability: str) -> bool:
    if not profile:
        return False
    raw = profile.get("capabilities")
    if raw is None or raw == [] or raw == "":
        # 只按模型名（model 字段）推断，不按配置名称（name 字段）
        raw = infer_model_capabilities(str(profile.get("model") or ""))
    return capability in normalize_model_capabilities(raw)


def role_capability_error(
    profiles: list[dict[str, Any]], roles: dict[str, str | None]
) -> str | None:
    """校验角色指定的模型是否具备对应能力；不通过时返回可读错误。"""
    by_name = {str(item.get("name") or ""): item for item in profiles if isinstance(item, dict)}
    for role_key, capability, label in ROLE_CAPABILITY_RULES:
        name = str(roles.get(role_key) or "").strip()
        if not name:
            continue
        profile = by_name.get(name)
        if not profile:
            continue
        if not model_has_capability(profile, capability):
            capability_label = MODEL_CAPABILITY_LABELS.get(capability, capability)
            return (
                f"{label}「{name}」未标识支持「{capability_label}」能力，"
                "请更换模型或在模型编辑中勾选对应支持能力"
            )
    return None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # LLM（默认 LongCat，OpenAI 兼容协议）
    llm_base_url: str = "https://api.longcat.chat/openai/v1"
    llm_api_key: str = ""
    llm_model: str = "LongCat-2.5"
    llm_timeout_sec: int = 60
    # 多模型配置：[{name, base_url, model, api_key, timeout_sec, thinking, context_window, credit_weight}]；
    # thinking 取 "enabled"/"disabled" 控制思考模型（如 LongCat），缺省不传该参数
    # context_window 为该模型的上下文窗口（tokens），自动压缩按当前模型预算执行
    # credit_weight 为计费权重（默认 1.0，越高同样 tokens 扣的积分越多）
    llm_models: list[dict[str, Any]] = []
    llm_active_model: str = ""
    # 当前模型未单独配置 context_window 时的兜底窗口（tokens）
    llm_context_window: int = 128000
    # 模型角色：引用 llm_models 中的配置名；留空表示沿用主模型 / 不启用
    # 视觉模型留空时沿用 LLM 配置；联网模型留空时通用问答仍用主模型
    # fallback 仅主模型失败后使用
    llm_vision_profile: str = ""
    # 视频读取模型留空时沿用视觉模型 / 主模型
    llm_video_profile: str = ""
    llm_web_profile: str = ""
    llm_fallback_profile: str = ""

    # 联网检索：开关打开后，需要实时信息的问题会先检索外部资料再作答。
    # provider=bocha 需配 Key；无 Key 时自动退化为维基百科检索（无需密钥）。
    web_search_enabled: bool = True
    web_search_provider: str = "bocha"
    web_search_api_key: str = ""
    # 按搜索源分别保存密钥：{"bocha": "...", "doubao": "..."}
    web_search_keys: dict[str, str] = Field(default_factory=dict)
    web_search_max_results: int = 8
    web_search_recency: str = "oneMonth"
    # 火山方舟（豆包）源使用的模型，联网搜索通过它发起
    web_search_doubao_model: str = "doubao-seed-2-1-pro-260915"

    # 环境级思考开关兜底：模型档位未配置 thinking 时生效；
    # 留空则 LongCat 系模型默认 disabled（其 API 默认开思考，reasoning 计入 max_tokens）
    llm_thinking: str = ""

    # MySQL
    mysql_host: str = "127.0.0.1"
    mysql_port: int = 3306
    mysql_db: str = "ad_agent"
    mysql_user_ro: str = "ad_ro"
    mysql_password_ro: str = "ro_pass_123"
    mysql_user_rw: str = "root"
    mysql_password_rw: str = "root_pass_123"

    # 设置接口访问令牌（空字符串表示关闭鉴权）
    settings_token: str = ""
    # 业务接口访问令牌（空字符串表示关闭鉴权）
    api_token: str = ""

    # 账号体系：用户名密码 + 图形验证码登录，按用户隔离数据
    auth_enabled: bool = True
    # 令牌签名密钥；留空会自动生成并保存到 config/.auth_secret
    auth_secret: str = ""
    # 登录态缓存：令牌 / Cookie 有效期（滑动窗口）。默认 30 天，超过一个月未使用才需重新登录
    auth_token_ttl_hours: int = 720
    # 使用中自动续期周期：登录态有效期间被访问时，每隔 7 天重新签发一次令牌并顺延 Cookie（滑动续期）
    auth_token_renew_hours: int = 168
    auth_captcha_ttl_sec: int = 180
    auth_max_login_fail: int = 5
    # 连续失败达到上限后首次锁定分钟数；之后每再失败一次，锁定时间额外增加 auth_lock_extra_minutes
    auth_lock_minutes: int = 5
    auth_lock_extra_minutes: int = 10
    # 空库时自动创建的管理员（生产环境请改密码）
    auth_bootstrap_admin: str = "admin"
    auth_bootstrap_password: str = "admin123456"
    # 是否开放登录页自助注册（注册即普通用户，赠送注册积分）
    auth_register_enabled: bool = True
    # 强制改密：带 must_change_password 标记（初始弱口令/超管重置）的账号在改密前
    # 只能访问 /auth/* 与公开路径；false 退回「仅提醒不拦截」的旧行为
    auth_force_password_change: bool = True
    # 注册赠送积分（0 表示不赠送；1 积分 = 10,000 tokens）
    auth_register_bonus_credits: float = 10.0
    # 注册邀请码：非空时注册必须填写正确邀请码（对外部署建议设置，防止批量注册刷积分）
    auth_register_invite_code: str = ""
    # 同一 IP 每日最多成功注册账号数（0 表示不限制）
    auth_register_daily_limit_per_ip: int = 5
    # 密码策略：最小长度（至少 6）；开启复杂度后要求同时包含字母与数字
    auth_password_min_length: int = 6
    auth_password_require_complexity: bool = False
    # 每轮 AI 对话开工前预扣（冻结）的 token 预算基数：按激活模型权重/思考模式估算单轮预算上限，
    # 结束时按实际用量多退少补；余额不足时按余额截断本轮 LLM max_tokens，杜绝超额白用
    credit_turn_reserve_tokens: int = 20_000
    # 数据库不可用时是否允许积分账本降级到进程内存：仅测试/显式单机模式可置 true；
    # 生产默认 false（直接返回 503，避免多 worker 账实分裂）
    credit_memory_fallback: bool = False
    # 历史已结算/已释放预扣记录的保留天数（定期清理）
    credit_hold_retention_days: int = 7
    # 低余额提醒阈值（积分）：低于该值时在余额接口标记 low_balance
    credit_low_balance_threshold_credits: float = 2.0

    # 图片解析视觉模型（OpenAI 兼容，留空表示未启用）
    vision_base_url: str = ""
    vision_api_key: str = ""
    vision_model: str = ""
    vision_timeout_sec: int = 60

    # SQL 约束
    sql_timeout_sec: int = 10
    sql_max_rows: int = 500
    sql_max_retry: int = 2

    # 技能：被停用的技能名列表（仍保留在注册表中，仅不参与路由）
    disabled_skills: list[str] = []

    # MCP 外部工具服务：[{name, transport: "stdio"|"http", command, args, env,
    #   url, headers, enabled, timeout_sec, allowed_tools}]
    # 密钥（如飞书 App Secret）存 env/headers，随 runtime_settings.json 持久化（已 gitignore）
    mcp_servers: list[dict[str, Any]] = []

    # ---- 语义层 / MCP 数据面（AI 会话 → MCP 网关 → 瘦工具 → 语义层 → 只读数仓）----
    # Agent 取数通道：mcp（默认，经网关按数据域调用数据库工具）| semantic（语义报表工具）| nl2sql（直连生成 SQL）
    data_channel: str = "mcp"
    # 语义层声明文件目录（指标/维度/报表/权限，声明式定义并带版本号）
    semantic_manifest_dir: str = "config/semantic"
    # 只读副本地址：数仓查询一律走只读副本；留空回退 mysql_host（最小权限账号 ad_ro，绝不用 root）
    mysql_ro_host: str = ""
    mysql_ro_port: int = 0
    # MCP 网关：鉴权（API Key → 会话/角色）、限流、审计、工具白名单、语义层版本管理
    mcp_gateway_enabled: bool = True
    # 每个网关 Key 每分钟最多工具调用次数（0 表示关闭）
    mcp_gateway_rate_per_min: int = 60
    # MCP 协议端点允许的 Host 头（逗号分隔，* 放行全部）。网关自身有 Key 鉴权，
    # 默认放行以免域名/反代部署被 SDK 的 DNS 重绑定防护误拦（421）；收紧则填具体域名
    mcp_gateway_allowed_hosts: str = "*"
    # 已停用的内置 MCP 工具名清单（设置页管理；热生效，所有入口统一不可见/不可调用）
    mcp_disabled_tools: list[str] = []
    # 网关 Key 清单：[{key, name, role, enabled, created_at}]，role ∈ analyst/viewer/agent
    # 随 runtime_settings.json 持久化（已 gitignore），经设置令牌的管理接口增删
    mcp_gateway_keys: list[dict[str, Any]] = []

    # 元信息
    embedding_enabled: bool = True
    embedding_model: str = "BAAI/bge-small-zh-v1.5"
    # 远程 embedding（OpenAI 兼容 /embeddings）；配置齐全时优先于本地模型
    embedding_api_base_url: str = ""
    embedding_api_key: str = ""
    embedding_api_model: str = ""
    embedding_api_timeout_sec: int = 30
    meta_top_k: int = 6

    # 上下文管理（结构化多轮 + 历史注入 + 摘要）
    context_enabled: bool = True
    context_history_turns: int = 200  # 注入 LLM 的最近轮数上限（实际由模型 token 预算裁剪）
    context_history_chars: int = 60000  # 历史消息的字符安全上限（默认由模型窗口决定）
    context_summary_turns: int = 12  # 旧版按轮数触发摘要；保留兼容，现优先按模型预算
    context_memory_turns: int = 200  # 内存/DB 读取保留的最近轮数

    # 长期记忆（跨会话、按用户隔离；与会话上下文是两层数据）
    memory_enabled: bool = True
    memory_min_importance: float = 0.65
    memory_ttl_days: int = 180
    memory_max_items_per_user: int = 500
    memory_top_k: int = 6
    memory_max_prompt_chars: int = 900
    # 生产多租户建议设为 true：缺少认证用户标识时拒绝记忆读写
    memory_require_user: bool = False

    # 纠错规则库（用户纠错持久化 → 按节点注入提示词）
    corrections_enabled: bool = True
    corrections_top_k: int = 5
    corrections_max_prompt_chars: int = 900
    corrections_max_items_per_user: int = 200
    # 按需问题理解：仅引用续问、短句指代、省略追问等场景触发
    understanding_enabled: bool = True

    # 账户自适应基线：查询区间向前推 N 天的自身分布（叠加在固定阈值之上）
    baseline_days: int = 30
    # 行业知识库（config/knowledge/*.md），注入报告阶段的 [行业参考]
    knowledge_enabled: bool = True
    knowledge_top_k: int = 2
    # 从成功取数对话中自动沉淀行业知识（KNOWLEDGE_AUTOLEARN=0 可关闭）
    knowledge_autolearn: bool = True
    # 自动学习生成的技能是否直接启用（False=先落待审核区，管理员在技能页通过后才参与路由）
    skill_autolearn_auto_enable: bool = False
    # 被停用的知识条目名（仍保留在库中，仅不参与 select_knowledge 引用）
    disabled_knowledge: list[str] = []
    # AI 外部学习结果是否直接启用（True=学习完成即参与回答引用；False=先落待审核区人工通过。
    # 外部网页内容不可信，公网/多用户部署建议设 False，防提示注入内容被持久化进提示词）
    knowledge_web_learn_auto_enable: bool = True
    # 导入表保留天数：超过后删表+登记（列表加载时机会性清理）；0 = 永久保留
    imported_table_retention_days: int = 0

    # 数据源同步（拉式通道）：模拟巨量引擎契约服务的地址与令牌
    mock_oe_base_url: str = "http://127.0.0.1:8021"
    mock_oe_token: str = "demo-token"
    # 真实巨量引擎 Marketing API（OAuth 访问令牌 + 广告主 ID；申请到企业资质后填入 .env 即可切真）
    oceanengine_base_url: str = "https://ad.oceanengine.com"
    oceanengine_access_token: str = ""
    oceanengine_advertiser_id: str = ""
    oceanengine_timeout_sec: int = 30
    # 哔哩哔哩商业化 MAPI（三连竞价推广）：OAuth 2.0 授权码模式 + 自定义报表 v3
    bilibili_base_url: str = "https://cm.bilibili.com"
    bilibili_client_id: str = ""
    bilibili_client_secret: str = ""
    bilibili_redirect_uri: str = ""
    bilibili_access_token: str = ""
    bilibili_refresh_token: str = ""
    bilibili_token_expires_at: str = ""
    bilibili_refresh_expires_at: str = ""
    bilibili_account_ids: str = ""
    bilibili_subject_type: str = ""
    bilibili_subject_id: str = ""
    bilibili_scope: str = ""
    bilibili_timeout_sec: int = 30

    # 文件夹半自动通道（推式）：后台导出的 CSV 丢进目录即自动入库
    folder_watch_enabled: bool = True
    folder_watch_dir: str = "config/import_drop"
    folder_watch_interval_sec: int = 30

    # 可观测
    langfuse_enabled: bool = False
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"
    log_dir: str = "logs"
    # trace-*.jsonl 保留天数，超过的启动时清理；0 = 不清理
    log_retention_days: int = 30
    # 结构化 JSON 日志（生产集中采集建议开启）；默认纯文本
    log_json: bool = False

    # 交付保障
    # 默认只放行本地开发前端；跨域部署时在 .env 里显式列出来源，生产不要写 *
    cors_origins: str = "http://127.0.0.1:5173,http://localhost:5173"
    rate_limit_per_min: int = 30  # 敏感接口每客户端每分钟请求上限，0 表示关闭
    # 登录/验证码专用的每 IP 每分钟上限（防爆破与验证码刷取），0 表示关闭
    auth_login_rate_per_min: int = 12
    # 其余写操作（非 GET）每 IP 每分钟上限，防止批量刷接口；0 表示关闭
    write_rate_limit_per_min: int = 240
    # 全局同时运行的 Agent 轮数上限（超出返回 429），控制线程池占用与 LLM 并发成本
    agent_max_concurrency: int = 8
    # 是否开放 /docs、/redoc、/openapi.json（默认关闭，公网部署不暴露接口文档）
    docs_enabled: bool = False
    # /prometheus/metrics 是否允许匿名抓取；默认 false，需登录或携带 API_TOKEN
    metrics_public: bool = False
    # 可选 Redis（如 redis://redis:6379/0）：配置后限流、登录锁定、验证码、通知去重、
    # Agent 并发计数改走 Redis，支持跨进程/跨 worker 共享；留空则使用进程内实现
    redis_url: str = ""
    # 报告结果缓存：归一化问句 + 数据指纹 + 模型一致时复用上一次 LLM 报告（数据查询仍实时执行）
    report_cache_enabled: bool = True
    report_cache_ttl_sec: int = 600
    report_cache_max: int = 256
    # 定时任务调度是否随 Web 进程启动；false 时由独立调度进程（scripts/run_scheduler.py）负责
    scheduler_in_web: bool = True
    # 仅在反向代理（Nginx/Traefik）已覆盖 X-Real-IP / X-Forwarded-For 时开启；
    # 直连暴露时开启会让客户端伪造该头绕过限流
    trust_proxy_headers: bool = False
    # 未配置 API_TOKEN / SETTINGS_TOKEN 时，业务与设置接口只允许本机回环访问，
    # 防止本机服务被同网段其他设备直接调用；确需局域网免鉴权访问时置 false
    unauth_local_only: bool = True
    # 统一安全响应头（nosniff / DENY / no-referrer 等）
    security_headers_enabled: bool = True
    # 请求体上限（字节）：挡住超大的 JSON 导出/反馈请求，附件导入本身限 10MB
    max_request_bytes: int = 12 * 1024 * 1024
    data_max_lag_days: int = 2  # 数据截止日落后自然日超过该值即告警
    # 单轮回复硬超时（秒）：到时未完成则停止等待，返回已完成/未完成/预计耗时说明，
    # 并在回复末尾引导用户回复「继续」在下一轮接着处理
    reply_timeout_sec: int = 1800
    task_webhook_url: str = ""  # 定时任务结果推送地址（飞书群机器人或通用 webhook）
    # 通知中心外发地址：站内通知写库后同步推一份（企业微信/飞书/钉钉群机器人或通用 webhook）
    notify_webhook_url: str = ""
    # 通知外发总开关：关闭后站内通知照常落库，仅停止向 webhook 外发（地址保留，可随时重新启用）
    notify_webhook_enabled: bool = True
    # IM 双向机器人（设置 → 数据管理 → 通知推送 中配置，也可用 env 初始化）
    im_bot_enabled: bool = False
    im_bot_verify_token: str = ""
    im_bot_reply_webhook: str = ""
    im_bot_allowed_users: str = ""
    im_bot_account_username: str = ""

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key)

    def dsn(self, *, readonly: bool, with_db: bool = True) -> str:
        user = self.mysql_user_ro if readonly else self.mysql_user_rw
        password = self.mysql_password_ro if readonly else self.mysql_password_rw
        # 数仓查询走只读副本（配置了 mysql_ro_host 时），读写仍走主库
        if readonly:
            host = self.mysql_ro_host or self.mysql_host
            port = self.mysql_ro_port or self.mysql_port
        else:
            host, port = self.mysql_host, self.mysql_port
        db = f"/{self.mysql_db}" if with_db else "/"
        return (
            f"mysql+pymysql://{quote_plus(user)}:{quote_plus(password)}"
            f"@{host}:{port}{db}?charset=utf8mb4"
        )

    @property
    def config_dir(self) -> Path:
        return BASE_DIR / "config"

    @property
    def prompts_dir(self) -> Path:
        return BASE_DIR / "app" / "prompts"


@lru_cache
def get_settings() -> Settings:
    if os.environ.get("AD_AGENT_SCRIPT_CHILD") == "1":
        # 定时任务脚本子进程：只认父进程显式传入的最小环境变量，不读 .env 与
        # runtime_settings.json，避免 LLM Key / 写库密码 / 签名密钥进入脚本沙箱
        return Settings(_env_file=None)
    settings = Settings()
    try:
        runtime = json.loads(RUNTIME_SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return settings
    if not isinstance(runtime, dict):
        return settings
    allowed = set(Settings.model_fields)
    for key, value in runtime.items():
        if key in allowed and value is not None:
            setattr(settings, key, value)
    sync_active_profile(settings)
    return settings


def model_profiles(settings: Settings) -> list[dict[str, Any]]:
    """返回模型列表；未显式配置时把当前单模型配置包装成唯一一项。"""
    profiles = [
        dict(item)
        for item in (settings.llm_models or [])
        if isinstance(item, dict) and item.get("name")
    ]
    if not profiles:
        profiles = [
            {
                "name": settings.llm_model or "默认模型",
                "base_url": settings.llm_base_url,
                "model": settings.llm_model,
                "api_key": settings.llm_api_key,
                "timeout_sec": settings.llm_timeout_sec,
                "context_window": settings.llm_context_window,
                "credit_weight": 1.0,
            }
        ]
    for item in profiles:
        try:
            weight = float(item.get("credit_weight", 1.0))
        except (TypeError, ValueError):
            weight = 1.0
        if weight != weight:  # NaN
            weight = 1.0
        item["credit_weight"] = round(max(0.1, min(weight, 20.0)), 2)
        raw_capabilities = item.get("capabilities")
        if raw_capabilities is None or raw_capabilities == [] or raw_capabilities == "":
            # 历史配置未记录能力时按模型名（model 字段）推断，不按配置名称（name 字段）
            raw_capabilities = infer_model_capabilities(str(item.get("model") or ""))
        item["capabilities"] = normalize_model_capabilities(raw_capabilities)
    return profiles


def active_model_profile(settings: Settings) -> dict[str, Any]:
    profiles = model_profiles(settings)
    name = settings.llm_active_model
    return next((item for item in profiles if item.get("name") == name), profiles[0])


def model_profile_by_name(settings: Settings, name: str | None) -> dict[str, Any] | None:
    target = str(name or "").strip()
    if not target:
        return None
    return next(
        (item for item in model_profiles(settings) if str(item.get("name")) == target),
        None,
    )


def vision_model_profile(settings: Settings) -> dict[str, Any] | None:
    """视觉模型解析顺序：角色指定配置 → 旧 VISION_* 环境配置 → 当前主模型。"""
    role_name = str(getattr(settings, "llm_vision_profile", "") or "").strip()
    selected = model_profile_by_name(settings, role_name) if role_name else None
    if selected:
        return selected

    model = str(getattr(settings, "vision_model", "") or "").strip()
    if model:
        return {
            "name": "vision-env",
            "base_url": getattr(settings, "vision_base_url", "") or settings.llm_base_url,
            "api_key": getattr(settings, "vision_api_key", "") or settings.llm_api_key,
            "model": model,
            "timeout_sec": getattr(settings, "vision_timeout_sec", None)
            or getattr(settings, "llm_timeout_sec", 60),
            "credit_weight": 1.0,
        }

    if not getattr(settings, "llm_configured", False):
        return None
    return active_model_profile(settings)


def video_model_profile(settings: Settings) -> dict[str, Any] | None:
    """视频读取模型解析顺序：角色指定配置 → 视觉模型 → 当前主模型。"""
    role_name = str(getattr(settings, "llm_video_profile", "") or "").strip()
    selected = model_profile_by_name(settings, role_name) if role_name else None
    if selected:
        return selected
    return vision_model_profile(settings)


def web_model_profile(settings: Settings) -> dict[str, Any] | None:
    return model_profile_by_name(
        settings, str(getattr(settings, "llm_web_profile", "") or "")
    )


def fallback_model_profile(settings: Settings) -> dict[str, Any] | None:
    return model_profile_by_name(
        settings, str(getattr(settings, "llm_fallback_profile", "") or "")
    )


def _positive_int(value: Any, default: int) -> int:
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def active_context_window(settings: Settings | None = None) -> int:
    """当前模型的上下文窗口（tokens）：模型档位优先，其次全局兜底。"""
    settings = settings or get_settings()
    profile = active_model_profile(settings)
    return _positive_int(
        profile.get("context_window") or settings.llm_context_window,
        128000,
    )


def context_budget(settings: Settings | None = None) -> dict[str, int]:
    """按当前模型窗口计算上下文预算，历史与摘要都随模型一起缩放。"""
    settings = settings or get_settings()
    window = max(active_context_window(settings), 2048)
    # 给系统提示、SQL 表结构、本轮问题与输出留出固定余量；小窗口按比例收缩。
    reserve = min(12000, max(1024, int(window * 0.25)))
    available = max(window - reserve, 1024)
    history_tokens = min(30000, max(600, int(available * 0.35)))
    summary_tokens = min(3000, max(220, int(available * 0.08)))
    return {
        "window": window,
        "reserve": reserve,
        "history_tokens": history_tokens,
        "summary_tokens": summary_tokens,
        "history_chars": max(1200, int(history_tokens * 1.25)),
        "summary_chars": max(400, int(summary_tokens * 1.25)),
    }


def sync_active_profile(settings: Settings) -> None:
    """把当前选中的模型配置写回 llm_* 字段，保证旧代码路径无需改动。"""
    profile = active_model_profile(settings)
    settings.llm_active_model = str(profile.get("name") or "")
    settings.llm_base_url = str(profile.get("base_url") or settings.llm_base_url)
    settings.llm_model = str(profile.get("model") or settings.llm_model)
    settings.llm_timeout_sec = int(profile.get("timeout_sec") or settings.llm_timeout_sec)
    settings.llm_api_key = str(profile.get("api_key") or "")


def update_runtime_settings(values: dict[str, Any]) -> Settings:
    """更新运行时配置并持久化到 config/runtime_settings.json（含密钥，已在 .gitignore 排除）。"""
    settings = get_settings()
    allowed = set(Settings.model_fields)
    clean = {key: value for key, value in values.items() if key in allowed and value is not None}
    if not clean:
        return settings

    for key, value in clean.items():
        setattr(settings, key, value)
    sync_active_profile(settings)

    runtime: dict[str, Any] = {}
    if RUNTIME_SETTINGS_FILE.exists():
        try:
            loaded = json.loads(RUNTIME_SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                runtime = loaded
        except (OSError, json.JSONDecodeError):
            runtime = {}
    runtime.update(clean)
    # 同步当前生效模型，兼容只读取 llm_* 的旧配置路径
    runtime.update(
        {
            "llm_base_url": settings.llm_base_url,
            "llm_api_key": settings.llm_api_key,
            "llm_model": settings.llm_model,
            "llm_timeout_sec": settings.llm_timeout_sec,
            "llm_active_model": settings.llm_active_model,
        }
    )
    RUNTIME_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp_path = RUNTIME_SETTINGS_FILE.with_suffix(".tmp")
    temp_path.write_text(json.dumps(runtime, ensure_ascii=False, indent=2), encoding="utf-8")
    temp_path.replace(RUNTIME_SETTINGS_FILE)
    return settings
