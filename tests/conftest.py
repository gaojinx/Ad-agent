import pytest

from app.config import get_settings
from app.core import attachments, mcp_hub, ratelimit, shared_state, sql_guard
from app.core import auth as auth_store
from app.core import context as context_store
from app.core import corrections as correction_store
from app.core import credits as credit_store
from app.core import memory as memory_store
from app.skills.registry import reload_skills


@pytest.fixture(autouse=True)
def _stub_notifier_target_validation(monkeypatch):
    """单元测试不依赖外网 DNS：默认放行通知外发校验。

    webhook SSRF 校验本身在 tests/test_hardening.py 里直接调用
    security.validate_webhook_url / 恢复真实校验后单独测。
    """
    from app.core import notifier

    monkeypatch.setattr(notifier, "_validate_target", lambda url: None)


@pytest.fixture(autouse=True)
def isolate_log_dir(tmp_path, monkeypatch, request):
    """测试 trace 只写临时目录，避免污染生产 logs/。"""
    monkeypatch.setenv("LOG_DIR", str(tmp_path))
    # 自动学习会写 app/skills/library，测试期间必须关闭
    monkeypatch.setenv("SKILL_AUTOLEARN", "0")
    # 行业知识自动学习会写 config/knowledge，测试期间必须关闭
    monkeypatch.setenv("KNOWLEDGE_AUTOLEARN", "0")
    # 不加载运行期自动学习的技能，保证路由测试与真实技能库无关
    monkeypatch.setenv("SKILL_LOAD_AUTO", "0")
    # 测试不启用账号体系，避免所有接口都要求登录
    monkeypatch.setenv("AUTH_ENABLED", "false")
    # 既有用例按 NL2SQL 通道断言；数据 MCP 通道用例自行覆写 DATA_CHANNEL=mcp
    monkeypatch.setenv("DATA_CHANNEL", "nl2sql")
    # 积分账本：测试显式允许 DB 不可用时走进程内存（生产默认 false，直接 503）
    monkeypatch.setenv("CREDIT_MEMORY_FALLBACK", "true")

    # 共享状态后端：默认强制进程内存（不探测外部 Redis），需要测 Redis 路径的用例自行注入假客户端
    shared_state.reset_for_tests(None, initialized=True)

    # 限流桶按测试清零：全量跑到后面的文件时，前面文件对 /chat 的累计
    # POST 会把桶打满，让本应 422/400 的用例吃到 429（test_error_envelope 实测踩中）
    ratelimit.rate_limiter.reset()

    # 附件落盘目录指到临时目录，避免测试写进 config/attachments/
    monkeypatch.setattr(attachments, "STORE_DIR", tmp_path / "attachments")

    # MCP 默认关闭：域外路由行为不受运行机 runtime_settings.json 里
    # 已配置的 MCP server 影响（test_mcp.py 自行 monkeypatch 打开）
    monkeypatch.setattr(mcp_hub, "list_servers", lambda **_kw: [])
    mcp_hub.invalidate_tool_cache()

    # 会话上下文：隔离内存并切断数据库访问（DAO 单测自行注入假引擎）
    context_store.clear_memory()
    # 长期记忆：同样切断 MySQL，走进程内降级存储
    memory_store.clear()
    # 纠错规则：切断 MySQL，走进程内降级存储并清空命中缓冲
    correction_store.clear()
    monkeypatch.setattr(correction_store, "_ensured", False)
    # 账号体系：切断 MySQL，走进程内用户表
    auth_store.clear()
    monkeypatch.setattr(auth_store, "_ensured", False)
    # 积分：同样切断 MySQL，走进程内存储
    credit_store.clear()
    monkeypatch.setattr(credit_store, "_ensured", False)

    # 集成测试（-m integration）连真库，不切断 DAO 引擎
    if request.node.get_closest_marker("integration"):
        yield
        get_settings.cache_clear()
        reload_skills()
        context_store.clear_memory()
        return

    def _no_db(*_args, **_kwargs):
        raise RuntimeError("database disabled in tests")

    monkeypatch.setattr(context_store, "_ro_engine", _no_db)
    monkeypatch.setattr(context_store, "_rw_engine", _no_db)
    monkeypatch.setattr(memory_store, "_ro_engine", _no_db)
    monkeypatch.setattr(memory_store, "_rw_engine", _no_db)
    monkeypatch.setattr(correction_store, "_ro_engine", _no_db)
    monkeypatch.setattr(correction_store, "_rw_engine", _no_db)
    monkeypatch.setattr(auth_store, "_ro_engine", _no_db)
    monkeypatch.setattr(auth_store, "_rw_engine", _no_db)
    monkeypatch.setattr(credit_store, "_ro_engine", _no_db)
    monkeypatch.setattr(credit_store, "_rw_engine", _no_db)

    # 动态表白名单冻结为静态核心表：测试不连 imported_table
    # （test_data_import / test_sql_guard 按需覆写 allowed_tables）
    monkeypatch.setattr(
        sql_guard, "allowed_tables", lambda: frozenset(sql_guard.BASE_ALLOWED_TABLES)
    )

    reload_skills()
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
    reload_skills()
    context_store.clear_memory()
    memory_store.clear()
    correction_store.clear()
    auth_store.clear()
    credit_store.clear()
