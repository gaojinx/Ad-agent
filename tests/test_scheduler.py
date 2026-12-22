from datetime import datetime
from types import SimpleNamespace

from app.config import Settings, active_model_profile, sync_active_profile
from app.core import scheduler


def test_compute_next_run_daily_rolls_to_tomorrow():
    now = datetime(2026, 12, 8, 10, 0, 0)
    task = {"enabled": True, "time": "09:00", "frequency": "daily"}
    assert scheduler.compute_next_run(task, now) == "2026-12-09T09:00:00"


def test_instance_lock_prefers_mysql_distributed_lock(monkeypatch):
    class FakeConn:
        def execute(self, *_args, **_kwargs):
            return SimpleNamespace(scalar=lambda: 1)

        def close(self):
            pass

    class FakeEngine:
        def connect(self):
            return FakeConn()

    monkeypatch.setattr(scheduler.db, "get_rw_engine", lambda: FakeEngine())
    assert scheduler._acquire_instance_lock() is True
    assert scheduler._DB_LOCK_CONN is not None
    # 已持锁时重复获取直接成功
    assert scheduler._acquire_instance_lock() is True
    scheduler._release_instance_lock()
    assert scheduler._DB_LOCK_CONN is None


def test_instance_lock_falls_back_to_file_lock(monkeypatch, tmp_path):
    def _no_db():
        raise RuntimeError("database disabled")

    monkeypatch.setattr(scheduler.db, "get_rw_engine", _no_db)
    monkeypatch.setattr(scheduler, "BASE_DIR", tmp_path)
    assert scheduler._acquire_instance_lock() is True
    assert scheduler._INSTANCE_LOCK is not None
    assert scheduler._DB_LOCK_CONN is None
    scheduler._release_instance_lock()
    assert scheduler._INSTANCE_LOCK is None


def test_instance_lock_busy_mysql_falls_back_to_file(monkeypatch, tmp_path):
    class BusyConn:
        def execute(self, *_args, **_kwargs):
            return SimpleNamespace(scalar=lambda: 0)  # GET_LOCK=0：别的实例持锁

        def close(self):
            pass

    class BusyEngine:
        def connect(self):
            return BusyConn()

    monkeypatch.setattr(scheduler.db, "get_rw_engine", lambda: BusyEngine())
    monkeypatch.setattr(scheduler, "BASE_DIR", tmp_path)
    # 分布式锁被占 → 退回单机文件锁（本机无竞争时仍可启动）
    assert scheduler._acquire_instance_lock() is True
    assert scheduler._DB_LOCK_CONN is None
    assert scheduler._INSTANCE_LOCK is not None
    scheduler._release_instance_lock()


def test_compute_next_run_weekdays_skips_weekend():
    now = datetime(2026, 12, 11, 10, 0, 0)  # 周五
    task = {"enabled": True, "time": "09:00", "frequency": "weekdays"}
    assert scheduler.compute_next_run(task, now) == "2026-12-14T09:00:00"


def test_task_crud(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "TASKS_FILE", tmp_path / "tasks.json")
    task = scheduler.upsert_task(
        {
            "name": "早报",
            "question": "生成昨日投放日报",
            "time": "09:00",
            "frequency": "daily",
            "enabled": True,
        }
    )
    assert scheduler.get_task(task["id"])["name"] == "早报"
    assert task["next_run_at"]

    updated = scheduler.upsert_task({"enabled": False}, task_id=task["id"])
    assert updated["enabled"] is False
    assert updated["next_run_at"] == ""

    assert scheduler.delete_task(task["id"]) is True
    assert scheduler.list_tasks() == []


def test_task_numbers_stay_stable_after_delete(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "TASKS_FILE", tmp_path / "tasks.json")
    first = scheduler.upsert_task({"name": "日报", "question": "生成昨日投放日报"})
    assert scheduler.task_code(first) == "#1"
    assert scheduler.delete_task(first["id"]) is True
    second = scheduler.upsert_task({"name": "周报", "question": "生成周报"})
    assert scheduler.task_code(second) == "#2"
    assert scheduler.find_task_by_code("#1") is None


def test_execute_task_retries_then_records_history(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "TASKS_FILE", tmp_path / "tasks.json")
    monkeypatch.setattr(scheduler, "RUNS_FILE", tmp_path / "runs.json")
    monkeypatch.setattr(scheduler, "_notify", lambda *args, **kwargs: None)
    monkeypatch.setattr(scheduler.time, "sleep", lambda _seconds: None)
    task = scheduler.upsert_task({"name": "日报", "question": "生成昨日投放日报"})

    calls = {"count": 0}

    def fake_run_agent(_question, **_kwargs):
        calls["count"] += 1
        if calls["count"] < 3:
            raise RuntimeError("temporary")
        return {"report": "ok report", "exec_error": False}

    monkeypatch.setattr("app.core.graph.run_agent", fake_run_agent)
    updated = scheduler.execute_task(task["id"])
    assert updated["last_status"] == "success"
    assert updated["last_report"] == "ok report"
    assert updated["last_request_id"]

    runs = scheduler.list_runs(task["id"])
    assert len(runs) == 1
    assert runs[0]["attempts"] == 3
    assert runs[0]["status"] == "success"
    assert runs[0]["request_id"] == updated["last_request_id"]


def test_execute_task_failure_is_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "TASKS_FILE", tmp_path / "tasks.json")
    monkeypatch.setattr(scheduler, "RUNS_FILE", tmp_path / "runs.json")
    monkeypatch.setattr(scheduler, "_notify", lambda *args, **kwargs: None)
    monkeypatch.setattr(scheduler.time, "sleep", lambda _seconds: None)
    task = scheduler.upsert_task({"name": "日报", "question": "生成昨日投放日报"})

    def fake_run_agent(_question, **_kwargs):
        return {"report": "", "exec_error": True, "validate_msg": "数据库超时"}

    monkeypatch.setattr("app.core.graph.run_agent", fake_run_agent)
    updated = scheduler.execute_task(task["id"], "schedule")
    assert updated["last_status"] == "failed"
    assert "数据库超时" in updated["last_error"]
    assert updated["last_request_id"]

    runs = scheduler.list_runs(task["id"])
    assert runs[0]["status"] == "failed"
    assert runs[0]["trigger"] == "schedule"
    assert runs[0]["attempts"] == scheduler.MAX_ATTEMPTS
    assert runs[0]["request_id"] == updated["last_request_id"]


def test_active_model_profile_switch():
    settings = Settings(
        llm_models=[
            {
                "name": "A",
                "base_url": "https://a.example/v1",
                "model": "model-a",
                "api_key": "key-a",
                "timeout_sec": 30,
            },
            {
                "name": "B",
                "base_url": "https://b.example/v1",
                "model": "model-b",
                "api_key": "key-b",
                "timeout_sec": 90,
            },
        ],
        llm_active_model="B",
    )
    assert active_model_profile(settings)["name"] == "B"
    sync_active_profile(settings)
    assert settings.llm_base_url == "https://b.example/v1"
    assert settings.llm_model == "model-b"
    assert settings.llm_api_key == "key-b"
    assert settings.llm_timeout_sec == 90


def test_notify_wecom_uses_markdown_payload(monkeypatch):
    """企业微信 webhook：markdown 格式，失败时错误信息截断到 300 字。"""
    captured: dict = {}

    def fake_send(url, payload, timeout=0):
        captured["url"] = url
        captured["payload"] = payload
        return True, "ok"

    monkeypatch.setattr(scheduler.notifier, "send", fake_send)
    task = {"id": "t1", "name": "晨报", "webhook": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=x"}
    scheduler._notify(task, "failed", "", "爆炸" * 500)

    assert "qyapi.weixin.qq.com" in captured["url"]
    payload = captured["payload"]
    assert payload["msgtype"] == "markdown"
    content = payload["markdown"]["content"]
    assert "晨报" in content and "执行失败" in content
    # 错误摘要截断
    assert len(content) < 500


def test_notify_feishu_uses_text_payload(monkeypatch):
    captured: dict = {}

    def fake_send(url, payload, timeout=0):
        captured["payload"] = payload
        return True, "ok"

    monkeypatch.setattr(scheduler.notifier, "send", fake_send)
    task = {"id": "t2", "name": "周报", "webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/x"}
    scheduler._notify(task, "success", "合计消耗 100 元", "")

    assert captured["payload"] == {
        "msg_type": "text",
        "content": {"text": captured["payload"]["content"]["text"]},
    }
    assert "周报" in captured["payload"]["content"]["text"]
    assert "合计消耗" in captured["payload"]["content"]["text"]


def test_daily_routines_registered_for_every_module():
    """每日例行检查注册表：素材换新提醒等 5 项全部登记，单项失败互不影响。"""
    routines = scheduler._daily_routines()
    labels = [label for label, _callable in routines]

    # 素材换新提醒必须接入每日调度：此前它只挂在手动接口上，同日去重逻辑形同虚设
    assert "素材换新提醒" in labels
    assert "数据质量告警" in labels
    assert "业务指标巡检" in labels
    assert "目标达成风险" in labels
    assert "投放简报" in labels
    assert len(routines) == 5
    for _label, routine in routines:
        assert callable(routine)
