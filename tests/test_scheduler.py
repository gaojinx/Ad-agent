from datetime import datetime

from app.config import Settings, active_model_profile, sync_active_profile
from app.core import scheduler


def test_compute_next_run_daily_rolls_to_tomorrow():
    now = datetime(2026, 12, 8, 10, 0, 0)
    task = {"enabled": True, "time": "09:00", "frequency": "daily"}
    assert scheduler.compute_next_run(task, now) == "2026-12-09T09:00:00"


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
