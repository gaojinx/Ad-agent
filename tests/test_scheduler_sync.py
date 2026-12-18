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

    scheduler._execute_locked(task["id"], "manual")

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


def test_sync_question_detected():
    assert scheduler.looks_like_sync_question("同步巨量数据")
    assert scheduler.looks_like_sync_question("拉取昨天各平台数据")
    assert scheduler.looks_like_sync_question("数据同步")


def test_analysis_question_not_treated_as_sync():
    assert not scheduler.looks_like_sync_question("最近 7 天消耗最高的计划")
    assert not scheduler.looks_like_sync_question("同步后消耗最高的计划是多少")
    assert not scheduler.looks_like_sync_question("")


def test_smart_task_with_sync_config_really_syncs(tmp_path, monkeypatch):
    """history: 三条「巨量每日同步」停在 smart 模式，到点只回了一句反问，库里永远没有新数据。"""
    task = _make_task(tmp_path, monkeypatch, execution_mode="smart", question="同步巨量数据")
    assert task["execution_mode"] == "smart"

    updates: list[dict] = []
    monkeypatch.setattr(scheduler, "_update_task", lambda tid, **f: (updates.append(f), f)[1])
    monkeypatch.setattr(scheduler, "_notify", lambda *a, **k: None)
    monkeypatch.setattr(scheduler, "_record_run", lambda *a, **k: None)

    import app.core.data_sources as ds

    called: list[tuple] = []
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
        ds, "run_sync", lambda *a, **k: (called.append(a), (result, "2026-12-14"))[1]
    )

    scheduler._execute_locked(task["id"], "manual")

    assert called, "smart 模式配了同步源、问句是同步时，必须真的调 run_sync"
    assert updates[-1]["last_execution"] == "sync"
    assert updates[-1]["last_status"] == "success"


def test_duplicate_task_detected(tmp_path, monkeypatch):
    first = _make_task(tmp_path, monkeypatch, name="巨量每日同步")
    again = scheduler.upsert_task(
        {
            "name": "巨量每日同步",
            "question": "同步数据",
            "execution_mode": "sync",
            "sync": {"source": "mock_oceanengine", "table_name": "imp_oe_daily"},
        }
    )
    assert again.get("_duplicate") is True
    assert again["id"] == first["id"]
    assert len(scheduler.list_tasks()) == 1
    # 时间不同则视为另一个任务
    other = scheduler.upsert_task(
        {
            "name": "巨量每日同步",
            "question": "同步数据",
            "time": "09:30",
            "execution_mode": "sync",
            "sync": {"source": "mock_oceanengine", "table_name": "imp_oe_daily"},
        }
    )
    assert not other.get("_duplicate")
    assert len(scheduler.list_tasks()) == 2


def _patch_scheduler_task_sink(monkeypatch):
    updates: list[dict] = []
    notifies: list[tuple] = []
    monkeypatch.setattr(scheduler, "_update_task", lambda tid, **f: (updates.append(f), f)[1])
    monkeypatch.setattr(scheduler, "_notify", lambda t, s, r, e: notifies.append((s, r, e)))
    monkeypatch.setattr(scheduler, "_record_run", lambda *a, **k: None)
    return updates, notifies


def test_sync_empty_window_keeps_watermark(tmp_path, monkeypatch):
    task = _make_task(tmp_path, monkeypatch)
    scheduler._update_task(task["id"], sync_last_date="2026-12-10")
    updates, _ = _patch_scheduler_task_sink(monkeypatch)

    import app.core.data_sources as ds

    empty = ds.SyncResult(
        table_name="imp_oe_daily",
        platform="巨量引擎（模拟）",
        date_start="2026-12-11",
        date_end="2026-12-16",
        imported_rows=0,
        replaced_rows=0,
        created=False,
        empty_window=True,
    )
    monkeypatch.setattr(ds, "run_sync", lambda *a, **k: (empty, "2026-12-16"))

    scheduler._execute_locked(task["id"], "manual")

    final = updates[-1]
    assert final["last_status"] == "success"
    assert final["sync_last_date"] == "2026-12-10"
    assert "窗口内无数据" in final["last_report"]


def test_sync_manual_backfill_keeps_watermark_and_forwards_range(tmp_path, monkeypatch):
    task = _make_task(tmp_path, monkeypatch)
    scheduler._update_task(task["id"], sync_last_date="2026-12-10")
    updates, _ = _patch_scheduler_task_sink(monkeypatch)

    import app.core.data_sources as ds

    seen: dict = {}

    def fake_run_sync(*args, **kwargs):
        seen.update(kwargs)
        return (
            ds.SyncResult(
                table_name="imp_oe_daily",
                platform="巨量引擎（模拟）",
                date_start="2026-12-01",
                date_end="2026-12-03",
                imported_rows=3,
                replaced_rows=0,
                created=False,
                manual=True,
            ),
            "2026-12-03",
        )

    monkeypatch.setattr(ds, "run_sync", fake_run_sync)
    scheduler._execute_locked(
        task["id"], "manual", sync_range=("2026-12-01", "2026-12-03")
    )

    assert seen["date_start"] == "2026-12-01"
    assert seen["date_end"] == "2026-12-03"
    assert seen["last_synced"] == "2026-12-10"
    final = updates[-1]
    assert final["last_status"] == "success"
    assert final["sync_last_date"] == "2026-12-10"
    assert "手动补数完成" in final["last_report"]


def test_run_task_endpoint_validates_backfill_range(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.setattr(
        scheduler, "get_task", lambda task_id, owner_id=None: {"id": task_id, "sync": {"source": "mock_oceanengine"}}
    )
    with TestClient(app) as client:
        # 缺半边日期
        res = client.post("/tasks/t1/run", json={"date_start": "2026-12-01"})
        assert res.status_code == 400 and "同时填写" in res.text
        # 日期倒挂
        res = client.post("/tasks/t1/run", json={"date_start": "2026-12-05", "date_end": "2026-12-01"})
        assert res.status_code == 400 and "不能晚于结束" in res.text
        # 跨度超 90 天
        res = client.post("/tasks/t1/run", json={"date_start": "2020-01-01", "date_end": "2020-06-01"})
        assert res.status_code == 400 and "90" in res.text
        # 格式非法
        res = client.post("/tasks/t1/run", json={"date_start": "bad", "date_end": "2026-12-01"})
        assert res.status_code == 400 and "格式" in res.text
        # 非同步任务不能补数
        monkeypatch.setattr(scheduler, "get_task", lambda task_id, owner_id=None: {"id": task_id, "sync": None})
        res = client.post("/tasks/t1/run", json={"date_start": "2026-12-01", "date_end": "2026-12-02"})
        assert res.status_code == 400 and "未配置数据源同步" in res.text
