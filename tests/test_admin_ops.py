from __future__ import annotations

from datetime import date, timedelta

from app.core import credits, ops


def _setup(monkeypatch):
    today = date.today().isoformat()
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    monkeypatch.setattr(
        ops,
        "_scan_trace_records",
        lambda days: [
            (yesterday, {"user_id": "u1", "session_id": "s1", "model": "deepseek-chat",
                         "usage": {"prompt_tokens": 60, "completion_tokens": 40, "total_tokens": 100},
                         "latency_ms": 1200}),
            (today, {"user_id": "u1", "session_id": "s1", "model": "deepseek-chat",
                     "usage": {}, "latency_ms": 500, "trace": [{"node": "gen_report", "model_name": "deepseek-chat"}]}),
            (today, {"user_id": "u2", "session_id": "s2", "model": "qwen-plus",
                     "usage": {"prompt_tokens": 30, "completion_tokens": 20, "total_tokens": 50},
                     "latency_ms": 2000}),
        ],
    )
    monkeypatch.setattr(
        ops,
        "_credit_rows",
        lambda since: [
            {"user_id": "u1", "model": "deepseek-chat", "day": today, "spent_tokens": 80,
             "calls": 1, "prompt_tokens": 60, "completion_tokens": 40},
            {"user_id": "u2", "model": "qwen-plus", "day": today, "spent_tokens": 20,
             "calls": 1, "prompt_tokens": 30, "completion_tokens": 20},
        ],
    )
    monkeypatch.setattr(
        ops,
        "_feedback_rows",
        lambda since: [
            {"owner_id": "u1", "good": 1, "bad": 1},
            {"owner_id": "u2", "good": 0, "bad": 1},
        ],
    )
    monkeypatch.setattr(
        ops,
        "_users_directory",
        lambda: {
            "u1": {"username": "alice", "role": "user", "status": "active"},
            "u2": {"username": "bob", "role": "admin", "status": "active"},
        },
    )

    def _fake_followups(days, allowed_user_ids=None):
        by_user = {"u1": 3, "u2": 1}
        daily = {today: 4, yesterday: 0}
        if allowed_user_ids is not None:
            allowed = set(allowed_user_ids)
            by_user = {key: value for key, value in by_user.items() if key in allowed}
            daily = {today: sum(by_user.values()), yesterday: 0}
        total = sum(by_user.values())
        return {
            "clicks": total,
            "by_user": by_user,
            "daily": daily,
            "top_labels": [{"label": "素材诊断", "count": total, "share": 1.0}] if total else [],
            "top_questions": [{"question": "看素材明细", "count": total}] if total else [],
        }

    monkeypatch.setattr(ops.followup_events, "aggregate_for_ops", _fake_followups)


def test_ops_overview_aggregates_users_models_and_daily(monkeypatch):
    _setup(monkeypatch)
    data = ops.overview(7)
    summary = data["summary"]
    assert summary["active_users"] == 2
    assert summary["active_sessions"] == 2
    assert summary["turns"] == 3
    assert summary["tokens"] == 150
    assert summary["spent_tokens"] == 100
    assert summary["credits_spent"] == credits.credits_from_tokens(100)
    assert summary["good"] == 1 and summary["bad"] == 2
    assert summary["bad_rate"] == round(2 / 3, 4)
    assert summary["model_count"] == 2
    assert summary["followup_clicks"] == 4
    assert summary["followup_per_turn"] == round(4 / 3, 4)
    assert data["credits_available"] is True
    assert data["followups_available"] is True
    assert data["followups"]["clicks"] == 4
    assert data["followups"]["top_labels"][0]["label"] == "素材诊断"

    users = {item["username"]: item for item in data["users"]}
    assert users["alice"]["turns"] == 2
    assert users["alice"]["tokens"] == 100
    assert users["alice"]["active_sessions"] == 1
    assert users["alice"]["credits_spent"] == credits.credits_from_tokens(80)
    assert users["alice"]["bad_rate"] == 0.5
    assert users["alice"]["followup_clicks"] == 3
    assert users["bob"]["role"] == "admin"
    assert users["bob"]["bad_rate"] == 1.0
    assert users["bob"]["followup_clicks"] == 1

    models = {item["model"]: item for item in data["models"]}
    assert models["deepseek-chat"]["turns"] == 2
    assert models["deepseek-chat"]["tokens"] == 100
    assert models["deepseek-chat"]["credits_spent"] == credits.credits_from_tokens(80)
    assert models["qwen-plus"]["turns"] == 1
    assert models["deepseek-chat"]["token_share"] == round(100 / 150, 4)

    assert len(data["daily"]) == 7
    today_row = data["daily"][-1]
    assert today_row["turns"] == 2
    assert today_row["active_users"] == 2
    assert today_row["followup_clicks"] == 4
    assert today_row["credits_spent"] == credits.credits_from_tokens(100)


def test_ops_overview_org_scope_and_credit_failure(monkeypatch):
    _setup(monkeypatch)
    scoped = ops.overview(7, allowed_user_ids={"u2"})
    assert scoped["summary"]["active_users"] == 1
    assert scoped["summary"]["turns"] == 1
    assert scoped["summary"]["tokens"] == 50
    assert scoped["summary"]["followup_clicks"] == 1
    assert scoped["summary"]["followup_per_turn"] == 1.0
    assert scoped["followups"]["clicks"] == 1
    assert [item["username"] for item in scoped["users"]] == ["bob"]
    assert scoped["users"][0]["followup_clicks"] == 1
    assert [item["model"] for item in scoped["models"]] == ["qwen-plus"]
    assert scoped["daily"][-1]["credits_spent"] == credits.credits_from_tokens(20)

    def _boom(since):
        raise RuntimeError("db down")

    monkeypatch.setattr(ops, "_credit_rows", _boom)
    degraded = ops.overview(7)
    assert degraded["credits_available"] is False
    assert degraded["summary"]["turns"] == 3
    assert degraded["summary"]["tokens"] == 150
