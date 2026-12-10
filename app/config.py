import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from pydantic_settings import BaseSettings, SettingsConfigDict

# 本地 BGE 已缓存在 ~/.cache/huggingface：在 huggingface_hub 首次导入前关闭其
# 在线检查（该库导入时读取此常量），网络抖动时的重试曾把首个请求拖慢 85~125s。
# 换新 embedding 模型需临时清掉该变量让其联网下载。
os.environ.setdefault("HF_HUB_OFFLINE", "1")

BASE_DIR = Path(__file__).resolve().parent.parent
RUNTIME_SETTINGS_FILE = BASE_DIR / "config" / "runtime_settings.json"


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
    # 多模型配置：[{name, base_url, model, api_key, timeout_sec, thinking, context_window}]；
    # thinking 取 "enabled"/"disabled" 控制思考模型（如 LongCat），缺省不传该参数
    # context_window 为该模型的上下文窗口（tokens），自动压缩按当前模型预算执行
    llm_models: list[dict[str, Any]] = []
    llm_active_model: str = ""
    # 当前模型未单独配置 context_window 时的兜底窗口（tokens）
    llm_context_window: int = 128000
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
    # 按需问题理解：仅引用续问、短句指代、省略追问等场景触发
    understanding_enabled: bool = True

    # 账户自适应基线：查询区间向前推 N 天的自身分布（叠加在固定阈值之上）
    baseline_days: int = 30
    # 行业知识库（config/knowledge/*.md），注入报告阶段的 [行业参考]
    knowledge_enabled: bool = True
    knowledge_top_k: int = 2
    # 从成功取数对话中自动沉淀行业知识（KNOWLEDGE_AUTOLEARN=0 可关闭）
    knowledge_autolearn: bool = True

    # 可观测
    langfuse_enabled: bool = False
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"
    log_dir: str = "logs"

    # 交付保障
    cors_origins: str = "*"  # 逗号分隔；生产环境请收紧
    rate_limit_per_min: int = 30  # 每客户端每分钟请求上限，0 表示关闭
    data_max_lag_days: int = 2  # 数据截止日落后自然日超过该值即告警
    task_webhook_url: str = ""  # 定时任务结果推送地址（飞书群机器人或通用 webhook）

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key)

    def dsn(self, *, readonly: bool, with_db: bool = True) -> str:
        user = self.mysql_user_ro if readonly else self.mysql_user_rw
        password = self.mysql_password_ro if readonly else self.mysql_password_rw
        db = f"/{self.mysql_db}" if with_db else "/"
        return (
            f"mysql+pymysql://{quote_plus(user)}:{quote_plus(password)}"
            f"@{self.mysql_host}:{self.mysql_port}{db}?charset=utf8mb4"
        )

    @property
    def config_dir(self) -> Path:
        return BASE_DIR / "config"

    @property
    def prompts_dir(self) -> Path:
        return BASE_DIR / "app" / "prompts"


@lru_cache
def get_settings() -> Settings:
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
            }
        ]
    return profiles


def active_model_profile(settings: Settings) -> dict[str, Any]:
    profiles = model_profiles(settings)
    name = settings.llm_active_model
    return next((item for item in profiles if item.get("name") == name), profiles[0])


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
