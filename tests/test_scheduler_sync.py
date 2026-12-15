"""scheduler sync 执行模式测试：配置收敛、状态流转、水位推进。"""

from app.core import scheduler


def _make_task(tmp_path, monkeypatch, **overrides):
    monkeypatch.setattr(scheduler, "TASKS_FILE", tmp_path / "tasks.json")
    monkeypatch.setattr(scheduler, "RUNS_FILE", tmp_path / "runs.json")
    payload = {
        "name": "巨量同步",
        "question": "同步数据",
        "execution_mode": "sync",
        "sync": {"source": "mock_oceanengine", "table_name": "imp_oe_daily"},
        **overrides,
    }
    return scheduler.upsert_task(payload)


def test_sync_task_roundtrip(tmp_path, monkeypatch):
    task = _make_task(tmp_path, monkeypatch)
    assert task["execution_mode"] == "sync"
    assert task["sync"]["source"] == "mock_oceanengine"
    assert task["sync"]["lookback_days"] == 7


def test_sync_missing_config_falls_back_to_smart(tmp_path, monkeypatch):
    task = _make_task(tmp_path, monkeypatch, sync=None)
    assert task["execution_mode"] == "smart"


def test_sync_unknown_source_falls_back(tmp_path, monkeypatch):
    task = _make_task(tmp_path, monkeypatch, sync={"source": "nope"})
    assert task["execution_mode"] == "smart"


def test_sync_execution_success_flow(tmp_path, monkeypatch):

    task = _make_task(tmp_path, monkeypatch)
    updates: list[dict] = []
    notifies: list[tuple] = []

    monkeypatch.setattr(scheduler, "_update_task", lambda tid, **f: (updates.append(f), f)[1])
    monkeypatch.setattr(scheduler, "_notify", lambda t, s, r, e: notifies.append((s, r, e)))
    monkeypatch.setattr(scheduler, "_record_run", lambda *a, **k: None)

    import app.core.data_sources as ds

    result = ds.SyncResult(
        table_name="imp_oe_daily",
        platform="巨量引擎（模拟）",
        date_start="2026-12-10",
        date_end="2026-12-14",
        imported_rows=70,
        replaced_rows=0,
        created=True,
    )
    monkeypatch.setattr(
        ds, "run_sync",
        lambda *a, **k: (result, "2026-12-14"),
    )

    updated = scheduler._execute_locked(task["id"], "manual")

    final = updates[-1]
    assert final["last_status"] == "success"
    assert final["last_execution"] == "sync"
    assert final["sync_last_date"] == "2026-12-14"
    assert "数据同步完成" in final["last_report"]
    assert notifies[-1][0] == "success"


def test_sync_execution_failure_flow(tmp_path, monkeypatch):
    task = _make_task(tmp_path, monkeypatch)
    updates: list[dict] = []
    notifies: list[tuple] = []

    monkeypatch.setattr(scheduler, "_update_task", lambda tid, **f: (updates.append(f), f)[1])
    monkeypatch.setattr(scheduler, "_notify", lambda t, s, r, e: notifies.append((s, r, e)))
    monkeypatch.setattr(scheduler, "_record_run", lambda *a, **k: None)

    import app.core.data_sources as ds

    def _boom(*a, **k):
        raise ds.DataSourceError("数据源持续限流（429）")

    monkeypatch.setattr(ds, "run_sync", _boom)

    scheduler._execute_locked(task["id"], "manual")

    final = updates[-1]
    assert final["last_status"] == "failed"
    assert final["last_execution"] == "sync"
    assert "数据同步失败" in final["last_error"]
    assert "429" in final["last_error"]
    assert notifies[-1][0] == "failed"
