"""积分（AI token 额度）单元测试：换算、分配、扣减、拦截。"""

from __future__ import annotations

import pytest

from app.config import get_settings
from app.core import auth, credits
from app.core.credits import InsufficientCreditsError


@pytest.fixture(autouse=True)
def enabled_auth(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    get_settings.cache_clear()
    auth.clear()
    credits.clear()
    yield
    auth.clear()
    credits.clear()
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    get_settings.cache_clear()


def _make_user(name: str, role: str = "user"):
    return auth.create_user(name, "abc12345", role)


def test_conversion_rule_100w_tokens_equals_100_credits():
    assert credits.TOKENS_PER_CREDIT == 10_000
    assert credits.tokens_from_credits(100) == 1_000_000
    assert credits.credits_from_tokens(1_000_000) == 100
    assert credits.credits_from_tokens(15_000) == 1.5
    assert credits.REGISTER_BONUS_CREDITS == 10


def test_register_bonus_and_grant():
    user = _make_user("credit_user")
    # 新用户注册赠送 10 积分
    credits.grant(user.id, 10, operator_id="system", operator_name="系统", note="注册赠送", kind="register")
    info = credits.balance_info(user.id)
    assert info["credits"] == 10
    assert info["balance_tokens"] == 100_000
    assert info["exempt"] is False

    # 超级管理员分配 100 积分 = 100 万 token
    result = credits.grant(user.id, 100, operator_id="boss", operator_name="boss", note="充值")
    assert result["credits"] == 110
    assert result["balance_tokens"] == 1_100_000
    logs = credits.list_logs(user.id)
    assert logs[0]["delta_credits"] == 100
    assert logs[0]["operator_name"] == "boss"
    assert logs[0]["kind"] == "grant"


def test_grant_validation_and_negative_clamp():
    user = _make_user("clamp_user")
    with pytest.raises(ValueError):
        credits.grant(user.id, 0, operator_id="boss", operator_name="boss")
    with pytest.raises(ValueError):
        credits.grant(user.id, credits.MAX_GRANT_CREDITS + 1, operator_id="boss", operator_name="boss")
    with pytest.raises(ValueError):
        credits.grant(user.id, -5, operator_id="boss", operator_name="boss")

    credits.grant(user.id, 20, operator_id="boss", operator_name="boss")
    result = credits.grant(user.id, -500, operator_id="boss", operator_name="boss", note="清零")
    assert result["credits"] == 0
    assert result["balance_tokens"] == 0


def test_consume_and_exhaustion():
    user = _make_user("consume_user")
    credits.grant(user.id, 1, operator_id="boss", operator_name="boss")  # 1 积分 = 10,000 tokens

    # 消耗 3,000 tokens = 0.3 积分
    charge = credits.consume(user.id, 3_000, request_id="req-1")
    assert charge["charged_tokens"] == 3_000
    assert charge["charged_credits"] == 0.3
    assert charge["balance_tokens"] == 7_000
    assert charge["credits"] == 0.7

    logs = credits.list_logs(user.id)
    assert logs[0]["kind"] == "deduct"
    assert logs[0]["delta_tokens"] == -3_000
    assert logs[0]["request_id"] == "req-1"

    # 余额还可以继续使用
    credits.ensure_can_use(user.id)

    # 一次消耗超过余额：扣到 0 为止，不出现负数
    charge = credits.consume(user.id, 50_000, request_id="req-2")
    assert charge["balance_tokens"] == 0
    with pytest.raises(InsufficientCreditsError):
        credits.ensure_can_use(user.id)


def test_super_admin_unlimited_but_usage_still_recorded():
    boss = _make_user("boss_exempt", "super_admin")
    # 超级管理员不拦截、不限额度，但照常写流水与累计用量（余额允许为负）
    credits.ensure_can_use(boss.id)
    charge = credits.consume(boss.id, 20_000)
    assert charge["exempt"] is True
    assert charge["unlimited"] is True
    assert charge["charged_tokens"] == 20_000
    assert charge["balance_tokens"] == -20_000
    account = credits.get_account(boss.id)
    assert account["balance_tokens"] == -20_000
    assert account["total_used_tokens"] == 20_000
    logs = credits.list_logs(boss.id)
    assert logs[0]["kind"] == "deduct"
    assert logs[0]["delta_tokens"] == -20_000
    assert credits.balance_info(boss.id)["exempt"] is True
    assert credits.balance_info(boss.id)["total_used_credits"] == 2.0

    # 余额为负仍然放行，继续照常记账
    credits.ensure_can_use(boss.id)
    hold = credits.reserve_turn(boss.id, "req-boss")
    assert hold["exempt"] is True and hold["reserved_tokens"] == 0
    settled = credits.settle_turn(boss.id, 5_000, request_id="req-boss")
    assert settled is not None and settled["charged_tokens"] == 5_000
    assert settled["balance_tokens"] == -25_000
    assert credits.settle_turn(boss.id, 5_000, request_id="req-boss") is None
    assert credits.get_account(boss.id)["total_used_tokens"] == 25_000

    # 未启用账号体系（单机模式）既不拦截也不记账
    assert credits.is_exempt("local") is True
    local_charge = credits.consume("local", 20_000)
    assert local_charge["charged_tokens"] == 0
    assert credits.get_account("local")["total_used_tokens"] == 0


def test_admin_role_is_charged_like_normal_user():
    admin = _make_user("middle_credit", "admin")
    assert credits.is_exempt(admin.id) is False
    with pytest.raises(InsufficientCreditsError):
        credits.ensure_can_use(admin.id)


def test_reserve_settle_prevents_concurrent_overdraw():
    user = _make_user("reserve_user")
    credits.grant(user.id, 1, operator_id="boss", operator_name="boss")  # 10,000 tokens

    # 第 1 个请求开工：预扣 min(余额, 每轮预扣额度) = 10,000 tokens，可用余额立刻归 0
    hold_a = credits.reserve_turn(user.id, "req-a")
    assert hold_a["reserved_tokens"] == 10_000
    assert credits.balance_info(user.id)["balance_tokens"] == 0

    # 并发第 2 个请求直接被拒：不会出现多个请求同时放行、超额白嫖
    with pytest.raises(InsufficientCreditsError):
        credits.reserve_turn(user.id, "req-b")

    # 第 1 个请求实际只用了 3,000 tokens：结算后退回 7,000 tokens
    settled = credits.settle_turn(user.id, 3_000, request_id="req-a")
    assert settled["charged_tokens"] == 3_000
    assert settled["balance_tokens"] == 7_000
    assert credits.balance_info(user.id)["balance_tokens"] == 7_000

    # 余额恢复后可以开始下一轮，且预扣不超过现有余额
    hold_b = credits.reserve_turn(user.id, "req-b")
    assert hold_b["reserved_tokens"] == 7_000
    assert credits.balance_info(user.id)["balance_tokens"] == 0


def test_settle_idempotent_and_release_refunds():
    user = _make_user("idem_user")
    credits.grant(user.id, 2, operator_id="boss", operator_name="boss")  # 20,000 tokens

    credits.reserve_turn(user.id, "req-once")
    first = credits.settle_turn(user.id, 4_000, request_id="req-once")
    assert first["charged_tokens"] == 4_000
    # 同一请求重复结算（如超时收口与后台线程同时收尾）幂等，不会二次扣费
    assert credits.settle_turn(user.id, 4_000, request_id="req-once") is None
    assert credits.balance_info(user.id)["balance_tokens"] == 16_000

    # 未结算的预扣在流程异常/取消时全额退回
    hold = credits.reserve_turn(user.id, "req-abort")
    assert hold["reserved_tokens"] == 16_000
    assert credits.balance_info(user.id)["balance_tokens"] == 0
    assert credits.release_turn(user.id, request_id="req-abort") is True
    assert credits.balance_info(user.id)["balance_tokens"] == 16_000
    # 已结算/已释放的再次释放不生效，也不会重复退款
    assert credits.release_turn(user.id, request_id="req-once") is False
    assert credits.balance_info(user.id)["balance_tokens"] == 16_000


def test_ledger_records_actual_deduction_when_balance_insufficient():
    user = _make_user("ledger_user")
    credits.grant(user.id, 1, operator_id="boss", operator_name="boss")  # 10,000 tokens
    charge = credits.consume(user.id, 50_000, request_id="req-over")
    assert charge["charged_tokens"] == 10_000
    assert charge["used_tokens"] == 50_000
    assert charge["unbilled_tokens"] == 40_000
    assert charge["balance_tokens"] == 0
    account = credits.get_account(user.id)
    # 流水/累计消耗只记实际扣到的 10,000，不再出现「流水比余额多扣」的账实不符
    assert account["total_used_tokens"] == 10_000
    logs = credits.list_logs(user.id)
    deducts = [item for item in logs if item["kind"] == "deduct"]
    assert deducts[0]["delta_tokens"] == -10_000
    assert deducts[0]["balance_after"] == 0
    assert "实扣 10,000 tokens" in deducts[0]["note"]


def test_settlement_failure_queues_pending_and_flushes(monkeypatch):
    user = _make_user("pending_user")
    credits.grant(user.id, 1, operator_id="boss", operator_name="boss")  # 10,000 tokens
    credits.record_pending(
        user.id, 3_000, request_id="req-lost", note="AI 对话消耗 3,000 tokens"
    )
    assert len(credits.pending_entries()) == 1

    # 补扣成功：余额扣减、队列清空
    assert credits.flush_pending() == 1
    assert credits.balance_info(user.id)["balance_tokens"] == 7_000
    assert credits.pending_entries() == []

    # 补扣仍失败（存储异常）：记录保留在队列，等待下次重试
    credits.record_pending(user.id, 2_000, request_id="req-lost-2")

    def _boom(*_args, **_kwargs):
        raise credits.CreditStorageError()

    monkeypatch.setattr(credits, "consume", _boom)
    assert credits.flush_pending() == 0
    assert len(credits.pending_entries()) == 1


def test_graph_reserves_and_settles_by_trace_tokens():
    from app.core import graph

    user = _make_user("graph_credit")
    credits.grant(user.id, 1, operator_id="boss", operator_name="boss")  # 10,000 tokens

    graph._ensure_credits(user.id, "req-graph")
    # 开工即冻结，余额立即可用额度归 0
    assert credits.balance_info(user.id)["balance_tokens"] == 0

    trace = [
        {"tokens": {"total_tokens": 2_500}},
        {"tokens": {"prompt_tokens": 500, "completion_tokens": 500}},
    ]
    charge = graph._charge_turn_credits(user.id, trace, "req-graph")
    assert charge is not None
    assert charge["charged_tokens"] == 3_500
    assert charge["balance_tokens"] == 6_500
    assert credits.balance_info(user.id)["balance_tokens"] == 6_500

    # 无用量：释放预扣、不扣费
    graph._ensure_credits(user.id, "req-zero")
    assert credits.balance_info(user.id)["balance_tokens"] == 0
    assert graph._charge_turn_credits(user.id, [], "req-zero") is None
    assert credits.balance_info(user.id)["balance_tokens"] == 6_500


def test_graph_charge_failure_queues_pending(monkeypatch):
    from app.core import graph

    user = _make_user("graph_pending")
    credits.grant(user.id, 1, operator_id="boss", operator_name="boss")
    graph._ensure_credits(user.id, "req-fail")

    def _boom(*_args, **_kwargs):
        raise credits.CreditStorageError()

    monkeypatch.setattr(credits, "settle_turn", _boom)
    monkeypatch.setattr(graph.time, "sleep", lambda _seconds: None)
    assert (
        graph._charge_turn_credits(user.id, [{"tokens": {"total_tokens": 2_000}}], "req-fail")
        is None
    )
    entries = credits.pending_entries()
    assert len(entries) == 1
    assert entries[0]["tokens"] == 2_000
    assert entries[0]["request_id"] == "req-fail"


def test_model_credit_weight_scales_trace_tokens_and_charge(monkeypatch):
    from app.core import graph, nodes
    from app.core.llm import llm_client as client_singleton

    settings = get_settings()
    monkeypatch.setattr(
        settings,
        "llm_models",
        [
            {
                "name": "标准模型",
                "base_url": "https://example.com/v1",
                "model": "std",
                "api_key": "k",
                "timeout_sec": 60,
                "context_window": 128000,
                "credit_weight": 1.0,
            },
            {
                "name": "高阶模型",
                "base_url": "https://example.com/v1",
                "model": "pro",
                "api_key": "k",
                "timeout_sec": 60,
                "context_window": 128000,
                "credit_weight": 2.5,
            },
        ],
    )
    assert credits.model_credit_weight("标准模型") == 1.0
    assert credits.model_credit_weight("高阶模型") == 2.5
    assert credits.model_credit_weight("不存在") == 1.0
    # 权重越界会被夹取到 0.1~20
    assert credits.clamp_credit_weight(99) == 20.0
    assert credits.clamp_credit_weight(-1) == 0.1

    trace = [
        {"tokens": {"total_tokens": 1_000}, "model_name": "标准模型"},
        {"tokens": {"total_tokens": 2_000}, "model_name": "高阶模型"},
        # 旧格式没有模型名时按 1.0 计
        {"tokens": {"prompt_tokens": 300, "completion_tokens": 200}},
    ]
    billed, raw = graph._trace_charge_tokens(trace)
    assert raw == 3_500
    assert billed == 1_000 + 5_000 + 500

    # 节点生成 trace 时自动带上当前命中的模型配置名
    monkeypatch.setattr(client_singleton, "last_call_model", {"name": "高阶模型"})
    appended = nodes._append_trace(
        {"trace": []}, "gen_sql", 0.0, "ok", tokens={"total_tokens": 100}
    )
    assert appended[0]["model_name"] == "高阶模型"

    # 端到端按加权 tokens 结算：2,000 tokens × 2.5 = 5,000 tokens
    user = _make_user("weighted_user")
    credits.grant(user.id, 1, operator_id="boss", operator_name="boss")  # 10,000 tokens
    graph._ensure_credits(user.id, "req-weight")
    charge = graph._charge_turn_credits(
        user.id,
        [{"tokens": {"total_tokens": 2_000}, "model_name": "高阶模型"}],
        "req-weight",
    )
    assert charge is not None
    assert charge["charged_tokens"] == 5_000
    assert charge["balance_tokens"] == 5_000
    logs = credits.list_logs(user.id)
    assert "原始 2,000 tokens" in logs[0]["note"]
    # 流水补全模型维度字段与 prompt/completion 明细
    assert logs[0]["model"] == "高阶模型"
    assert logs[0]["weight"] == 2.5
    assert logs[0]["prompt_tokens"] == 0
    assert logs[0]["completion_tokens"] == 2_000


def test_turn_budget_scales_with_weight_and_thinking_mode(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(
        settings,
        "llm_models",
        [
            {
                "name": "贵模型",
                "base_url": "https://example.com/v1",
                "model": "pro",
                "api_key": "k",
                "timeout_sec": 60,
                "context_window": 128000,
                "credit_weight": 2.5,
            }
        ],
    )
    monkeypatch.setattr(settings, "llm_active_model", "贵模型")
    # 20,000 基数 × 2.5 权重 = 50,000 计费 tokens；思考模式再乘倍率
    assert credits.turn_budget_tokens(None, "fast") == 50_000
    assert credits.turn_budget_tokens(None, "auto") == 75_000
    assert credits.turn_budget_tokens(None, "deep") == 100_000
    # 显式传入预算不再乘权重
    assert credits.turn_budget_tokens(1234, "deep") == 1234


def test_low_balance_truncates_turn_budget_and_rejects_tiny_remaining():
    user = _make_user("low_balance_user")
    # 赠送 0.5 积分 = 5,000 tokens，申请 20,000 预算时按余额截断
    credits.grant(user.id, 0.5, operator_id="boss", operator_name="boss")
    info = credits.balance_info(user.id)
    assert info["low_balance"] is True
    hold = credits.reserve_turn(user.id, "req-low", thinking_mode="fast")
    assert hold["reserved_tokens"] == 5_000
    assert hold["budget_tokens"] == 5_000
    assert credits.balance_info(user.id)["balance_tokens"] == 0
    settled = credits.settle_turn(user.id, 4_200, request_id="req-low")
    assert settled is not None
    assert settled["charged_tokens"] == 4_200
    assert settled["balance_tokens"] == 800

    # 余额高于阈值后不再标记低余额
    rich = _make_user("rich_user")
    credits.grant(rich.id, 10, operator_id="boss", operator_name="boss")
    assert credits.balance_info(rich.id)["low_balance"] is False

    # 余额低到不足以发起一次最小调用时直接拒绝，而不是冻结后白用
    tiny = _make_user("tiny_user")
    credits.grant(tiny.id, 0.01, operator_id="boss", operator_name="boss")  # 100 tokens
    with pytest.raises(credits.InsufficientCreditsError):
        credits.reserve_turn(tiny.id, "req-tiny")


def test_llm_budget_caps_max_tokens_and_rejects_exhausted(monkeypatch):
    import types

    from app.core import llm_budget
    from app.core.llm import llm_client

    messages = [{"role": "user", "content": "你好"}]
    prompt_est = llm_budget.estimate_messages_tokens(messages)
    with llm_budget.turn_budget(1_000):
        # 权重 2.0：prompt 约 2×prompt_est，剩余约 1000-2*prompt_est，输出上限按权重反算
        allowed_raw = int((1_000 - 2 * prompt_est) / 2.0)
        assert llm_budget.cap_max_tokens(messages, 2.0, 500) == allowed_raw
        llm_budget.record_turn_usage({"total_tokens": 100}, 2.0)
        assert llm_budget.current_turn_budget().remaining() == 800

    # 预算耗尽：后续 LLM 调用直接拒绝
    with llm_budget.turn_budget(100):
        llm_budget.record_turn_usage({"total_tokens": 100}, 1.0)
        with pytest.raises(llm_budget.TurnBudgetExceeded):
            llm_budget.cap_max_tokens(messages, 1.0, 100)

    # 通过 LLMClient._call_profile 验证请求里的 max_tokens 确实被截断且 usage 扣减预算
    captured: dict = {}

    class _FakeCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            usage = types.SimpleNamespace(prompt_tokens=10, completion_tokens=20, total_tokens=30)
            msg = types.SimpleNamespace(content="ok")
            choice = types.SimpleNamespace(message=msg, finish_reason="stop")
            return types.SimpleNamespace(usage=usage, choices=[choice])

    class _FakeClient:
        chat = types.SimpleNamespace(completions=_FakeCompletions())

    profile = {
        "name": "预算模型",
        "base_url": "https://example.com/v1",
        "model": "budget-model",
        "api_key": "k",
        "timeout_sec": 60,
        "context_window": 128000,
        "credit_weight": 2.0,
    }
    monkeypatch.setattr(llm_client, "_get_client", lambda _profile: _FakeClient())
    with llm_budget.turn_budget(400):
        content = llm_client._call_profile(
            profile, messages, json_mode=False, temperature=0.1, max_tokens=500, attempts=1
        )
        assert content == "ok"
        assert captured["max_tokens"] < 500
        # 30 tokens × 2.0 = 60 被从 400 预算里扣掉
        assert llm_budget.current_turn_budget().remaining() == 340


def test_monthly_summary_groups_by_model_and_cleanup_holds(monkeypatch):
    from datetime import datetime, timedelta

    user = _make_user("monthly_user")
    credits.grant(user.id, 5, operator_id="boss", operator_name="boss")  # 50,000 tokens
    credits.consume(
        user.id,
        3_000,
        request_id="req-m1",
        note="普通模型消耗",
        model="标准模型",
        prompt_tokens=1_800,
        completion_tokens=1_200,
        weight=1.0,
    )
    credits.consume(
        user.id,
        5_000,
        request_id="req-m2",
        note="高阶模型消耗",
        model="高阶模型",
        prompt_tokens=1_000,
        completion_tokens=1_000,
        weight=2.5,
    )
    summary = credits.monthly_summary(user.id)
    assert summary["spent_tokens"] == 8_000
    assert summary["spent_credits"] == 0.8
    assert summary["prompt_tokens"] == 2_800
    assert summary["completion_tokens"] == 2_200
    assert summary["by_model"][0]["model"] == "高阶模型"
    assert summary["by_model"][0]["spent_credits"] == 0.5
    assert summary["by_model"][0]["count"] == 1
    with pytest.raises(ValueError):
        credits.monthly_summary(user.id, "2026/12")

    # 已结算/已释放的历史 hold 会被清理；仍在 held 的不动
    hold = credits.reserve_turn(user.id, "req-clean")
    settled_hold_id = hold["hold_id"]
    credits.settle_turn(user.id, 1_000, request_id="req-clean")
    old = datetime.now() - timedelta(days=10)
    credits._mem_holds[settled_hold_id]["updated_at"] = old
    active = credits.reserve_turn(user.id, "req-active")
    assert credits.cleanup_holds(7) == 1
    assert settled_hold_id not in credits._mem_holds
    assert active["hold_id"] in credits._mem_holds
    credits.release_turn(user.id, request_id="req-active")


def test_ensure_schema_refuses_memory_fallback_by_default(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "credit_memory_fallback", False)
    monkeypatch.setattr(credits, "_ensured", False)

    def _no_db(*_args, **_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(credits, "_rw_engine", _no_db)
    with pytest.raises(credits.CreditStorageError):
        credits.ensure_schema()


def test_settle_usage_records_meta_and_queues_pending_on_failure(monkeypatch):
    user = _make_user("vision_settle")
    credits.grant(user.id, 1, operator_id="boss", operator_name="boss")  # 10,000 tokens
    credits.reserve_turn(user.id, "vision_req_1", tokens=5_000)
    charge = credits.settle_usage(
        user.id,
        3_000,
        request_id="vision_req_1",
        note="图片解析消耗 3,000 tokens",
        model="视觉模型",
        prompt_tokens=1_200,
        completion_tokens=300,
        weight=2.0,
    )
    assert charge is not None
    assert charge["charged_tokens"] == 3_000
    assert charge["balance_tokens"] == 7_000
    logs = credits.list_logs(user.id)
    assert logs[0]["kind"] == "deduct"
    assert logs[0]["model"] == "视觉模型"
    assert logs[0]["prompt_tokens"] == 1_200
    assert logs[0]["completion_tokens"] == 300
    assert logs[0]["weight"] == 2.0
    assert logs[0]["request_id"] == "vision_req_1"

    # 结算连续失败：重试 3 次后转待结算队列，且不向外抛异常
    credits.reserve_turn(user.id, "vision_req_2", tokens=2_000)
    attempts = {"n": 0}

    def _boom(*_args, **_kwargs):
        attempts["n"] += 1
        raise RuntimeError("db down")

    queued: dict = {}

    def _record_pending(*args, **kwargs):
        queued["args"] = args
        queued["kwargs"] = kwargs
        return True

    monkeypatch.setattr(credits, "settle_turn", _boom)
    monkeypatch.setattr(credits, "record_pending", _record_pending)
    assert (
        credits.settle_usage(
            user.id,
            1_000,
            request_id="vision_req_2",
            note="图片解析消耗 1,000 tokens",
            model="视觉模型",
            prompt_tokens=400,
            completion_tokens=100,
            weight=2.0,
        )
        is None
    )
    assert attempts["n"] == 3
    assert queued["args"] == (user.id, 1_000)
    assert queued["kwargs"]["request_id"] == "vision_req_2"
    assert queued["kwargs"]["model"] == "视觉模型"
    assert queued["kwargs"]["weight"] == 2.0
    credits.release_turn(user.id, request_id="vision_req_2")


def test_bill_ai_usage_weighted_for_user_and_super_admin():
    user = _make_user("bg_bill_user")
    credits.grant(user.id, 2, operator_id="boss", operator_name="boss")  # 20,000 tokens
    charge = credits.bill_ai_usage(
        user.id,
        {"prompt_tokens": 600, "completion_tokens": 400, "total_tokens": 1_000},
        model_info={"name": "后台模型", "model": "bg-model"},
        note="后台会话摘要压缩",
        request_id="bg_req_1",
        weight=2.0,
    )
    assert charge is not None
    assert charge["charged_tokens"] == 2_000
    assert credits.balance_info(user.id)["balance_tokens"] == 18_000
    log = credits.list_logs(user.id)[0]
    assert log["kind"] == "deduct"
    assert log["model"] == "后台模型"
    assert log["weight"] == 2.0
    assert log["prompt_tokens"] == 600
    assert log["completion_tokens"] == 400
    assert "后台会话摘要压缩" in log["note"]
    # 幂等：同一 request_id 不会重复扣
    assert (
        credits.bill_ai_usage(
            user.id,
            {"total_tokens": 1_000},
            model_info={"name": "后台模型"},
            request_id="bg_req_1",
            weight=2.0,
        )
        is None
    )
    assert credits.balance_info(user.id)["balance_tokens"] == 18_000

    # 超级管理员不限额度但照常写流水（余额允许为负）
    admin = _make_user("bg_bill_admin", role="super_admin")
    credits.bill_ai_usage(
        admin.id,
        {"prompt_tokens": 300, "completion_tokens": 200, "total_tokens": 500},
        model_info={"name": "高阶模型"},
        note="模型连通性测试",
        weight=1.5,
    )
    admin_logs = credits.list_logs(admin.id)
    assert admin_logs and admin_logs[0]["kind"] == "deduct"
    assert admin_logs[0]["delta_tokens"] == -750
    assert admin_logs[0]["model"] == "高阶模型"
    assert "模型连通性测试" in admin_logs[0]["note"]

    # 无 usage 或空用户直接跳过
    assert credits.bill_ai_usage(user.id, {"total_tokens": 0}) is None
    assert credits.bill_ai_usage("", {"total_tokens": 1_000}) is None


def test_monthly_summary_site_wide_includes_users_weight_and_calls():
    first = _make_user("report_first")
    second = _make_user("report_second")
    credits.grant(first.id, 5, operator_id="boss", operator_name="boss")
    credits.grant(second.id, 5, operator_id="boss", operator_name="boss")
    credits.consume(
        first.id,
        2_000,
        request_id="report_req_1",
        note="对话消耗",
        model="标准模型",
        prompt_tokens=1_200,
        completion_tokens=800,
        weight=2.0,
    )
    credits.consume(
        second.id,
        3_000,
        request_id="report_req_2",
        note="对话消耗",
        model="高阶模型",
        prompt_tokens=2_000,
        completion_tokens=1_000,
        weight=1.5,
    )
    summary = credits.monthly_summary(None)
    assert summary["calls"] == 2
    assert summary["spent_tokens"] == 5_000
    models = {item["model"]: item for item in summary["by_model"]}
    assert models["标准模型"]["avg_weight"] == 2.0
    assert models["高阶模型"]["count"] == 1
    users = summary["by_user"]
    assert [item["user_id"] for item in users] == [second.id, first.id]
    assert users[0]["username"] == "report_second"
    assert users[0]["spent_credits"] == 0.3
    assert users[1]["count"] == 1


def test_pending_flush_settles_against_open_hold():
    """预扣后余额为 0 时补扣：必须用预扣额度抵扣，不能漏计费后再整笔退还。"""
    user = _make_user("pending_hold_user")
    credits.grant(user.id, 2, operator_id="boss", operator_name="boss")  # 20,000 tokens
    reserve = credits.reserve_turn(user.id, request_id="req-hold-pending", tokens=20_000)
    assert reserve["reserved_tokens"] == 20_000
    assert credits.balance_info(user.id)["balance_tokens"] == 0
    credits.record_pending(
        user.id, 5_000, request_id="req-hold-pending", note="AI 对话消耗 5,000 tokens"
    )
    assert credits.flush_pending() == 1
    assert credits.balance_info(user.id)["balance_tokens"] == 15_000
    assert credits.pending_entries() == []
