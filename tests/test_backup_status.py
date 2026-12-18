from __future__ import annotations

import gzip
import json
import os
import time
from datetime import datetime, timedelta

import pytest

from app.core import backup_status


def _use_dir(monkeypatch, tmp_path):
    folder = tmp_path / "backups"
    monkeypatch.setenv("BACKUP_DIR", str(folder))
    return folder


def _make_backup(folder, name="ad_agent-20261217-020000.sql.gz", content=b"CREATE TABLE ad_stat (id INT);\n", mtime=None):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    with gzip.open(path, "wb") as handle:
        handle.write(content)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def test_empty_backup_dir_reports_danger(monkeypatch, tmp_path):
    folder = _use_dir(monkeypatch, tmp_path)
    data = backup_status.status()
    assert data["level"] == "danger"
    assert data["count"] == 0
    assert data["latest"] is None
    assert data["backup_dir_exists"] is False
    assert any("尚未发现备份目录" in item for item in data["warnings"])
    assert data["drills"]["total"] == 0
    assert data["drills"]["overdue"] is True

    folder.mkdir()
    data2 = backup_status.status()
    assert data2["backup_dir_exists"] is True
    assert any("没有 ad_agent-*.sql.gz" in item for item in data2["warnings"])


def test_verify_and_status_flow(monkeypatch, tmp_path):
    folder = _use_dir(monkeypatch, tmp_path)
    _make_backup(folder)

    before = backup_status.status()
    assert before["count"] == 1
    assert before["latest"]["name"] == "ad_agent-20261217-020000.sql.gz"
    assert before["level"] == "warning"
    assert any("尚未做可读性校验" in item for item in before["warnings"])
    assert any("还没有恢复演练记录" in item for item in before["warnings"])

    verified = backup_status.verify_backup()
    assert verified["ok"] is True
    assert verified["full_scan"] is True
    assert "校验通过" in verified["message"]

    after_verify = backup_status.status()
    assert after_verify["last_verify"]["ok"] is True
    assert not any("尚未做可读性校验" in item for item in after_verify["warnings"])

    item = backup_status.record_drill(
        backup_file="ad_agent-20261217-020000.sql.gz",
        result="success",
        duration_sec=42,
        target_db="ad_agent_drill",
        note="行数一致",
        stats_rows=18960,
        latest_date="2026-12-08",
        operator_id="u1",
        operator_name="admin",
    )
    assert item["backup_file"] == "ad_agent-20261217-020000.sql.gz"
    assert item["operator_name"] == "admin"
    assert item["stats_rows"] == 18960

    after_drill = backup_status.status()
    assert after_drill["level"] == "ok"
    assert after_drill["warnings"] == []
    assert after_drill["drills"]["total"] == 1
    assert after_drill["drills"]["last_drill"]["result"] == "success"
    assert after_drill["drills"]["last_success_at"] == item["created_at"]
    assert after_drill["drills"]["days_since_last_success"] == 0
    assert after_drill["drills"]["overdue"] is False


def test_verify_old_backup_keeps_latest_verified(monkeypatch, tmp_path):
    folder = _use_dir(monkeypatch, tmp_path)
    old_ts = time.time() - 3600
    _make_backup(folder, "ad_agent-20261216-020000.sql.gz", mtime=old_ts)
    _make_backup(folder, "ad_agent-20261217-020000.sql.gz")

    latest_result = backup_status.verify_backup("ad_agent-20261217-020000.sql.gz")
    assert latest_result["ok"] is True
    old_result = backup_status.verify_backup("ad_agent-20261216-020000.sql.gz")
    assert old_result["ok"] is True

    data = backup_status.status()
    assert data["latest"]["name"] == "ad_agent-20261217-020000.sql.gz"
    assert data["last_verify"]["filename"] == "ad_agent-20261217-020000.sql.gz"
    assert data["last_verify"]["ok"] is True
    assert set(data["verifications"]) == {
        "ad_agent-20261217-020000.sql.gz",
        "ad_agent-20261216-020000.sql.gz",
    }
    assert not any("尚未做可读性校验" in item for item in data["warnings"])
    assert not any("校验未通过" in item for item in data["warnings"])


def test_failed_drill_and_overdue_warnings(monkeypatch, tmp_path):
    folder = _use_dir(monkeypatch, tmp_path)
    _make_backup(folder)
    backup_status.verify_backup()

    backup_status.record_drill(
        backup_file="ad_agent-20261217-020000.sql.gz",
        result="failed",
        duration_sec=10,
        note="恢复超时",
    )
    failed = backup_status.status()
    assert failed["drills"]["last_drill"]["result"] == "failed"
    assert any("最近一次恢复演练结果为失败" in item for item in failed["warnings"])

    old = (datetime.now() - timedelta(days=31)).strftime("%Y-%m-%d %H:%M:%S")
    (folder / backup_status.DRILLS_FILE).write_text(
        json.dumps(
            [
                {
                    "id": "old1",
                    "backup_file": "ad_agent-20261217-020000.sql.gz",
                    "result": "success",
                    "duration_sec": 30,
                    "created_at": old,
                }
            ]
        ),
        encoding="utf-8",
    )
    overdue = backup_status.status()
    assert overdue["drills"]["overdue"] is True
    assert overdue["drills"]["days_since_last_success"] >= 30
    assert any("超过 30 天" in item for item in overdue["warnings"])


def test_stale_backup_warning(monkeypatch, tmp_path):
    folder = _use_dir(monkeypatch, tmp_path)
    stale_ts = time.time() - 8 * 86400 - 120
    _make_backup(folder, mtime=stale_ts)
    data = backup_status.status()
    assert data["latest"]["age_days"] == 8
    assert any("8 天前" in item for item in data["warnings"])


def test_verify_broken_or_non_sql_backup(monkeypatch, tmp_path):
    folder = _use_dir(monkeypatch, tmp_path)

    broken = folder / "ad_agent-broken.sql.gz"
    folder.mkdir(parents=True)
    broken.write_bytes(b"not a gzip file")

    result = backup_status.verify_backup("ad_agent-broken.sql.gz")
    assert result["ok"] is False
    assert "无法解压" in result["message"]
    status = backup_status.status()
    assert status["latest"]["name"] == "ad_agent-broken.sql.gz"
    assert any("校验未通过" in item for item in status["warnings"])

    plain = _make_backup(folder, "ad_agent-plain.sql.gz", content=b"hello world\n")
    future = time.time() + 5
    os.utime(plain, (future, future))
    result2 = backup_status.verify_backup("ad_agent-plain.sql.gz")
    assert result2["ok"] is False
    assert "未见建表语句" in result2["message"]


def test_record_drill_validation(monkeypatch, tmp_path):
    folder = _use_dir(monkeypatch, tmp_path)
    _make_backup(folder)
    name = "ad_agent-20261217-020000.sql.gz"

    with pytest.raises(LookupError):
        backup_status.record_drill(backup_file="missing.sql.gz", result="success")
    with pytest.raises(LookupError):
        backup_status.verify_backup("missing.sql.gz")
    with pytest.raises(LookupError):
        backup_status.verify_backup("../ad_agent-20261217-020000.sql.gz")
    with pytest.raises(ValueError):
        backup_status.record_drill(backup_file=name, result="unknown")
    with pytest.raises(ValueError):
        backup_status.record_drill(backup_file=name, result="success", target_db="drill; DROP DATABASE x")
    with pytest.raises(ValueError):
        backup_status.record_drill(backup_file=name, result="success", duration_sec=-1)
    with pytest.raises(ValueError):
        backup_status.record_drill(backup_file=name, result="success", stats_rows=-5)

    assert not (folder / backup_status.DRILLS_FILE).exists()
