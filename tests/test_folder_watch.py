"""文件夹半自动通道测试：扫描入库、去重、坏文件标记、启停。"""

import json

from app.core import folder_watch as fw

CSV = (
    "日期,计划名称,消耗（元）,有效线索\n"
    "2026-12-10,抖音-A,500.5,8\n"
    "2026-12-10,快手-B,300.0,5\n"
).encode("utf-8")


def _setup(tmp_path, monkeypatch):
    monkeypatch.setattr(fw, "_STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(fw, "_STATE", {})
    drop = tmp_path / "drop"
    drop.mkdir()
    imported: list[dict] = []
    monkeypatch.setattr(
        fw.data_import,
        "import_table",
        lambda filename, content, **kw: imported.append({"filename": filename})
        or {"table_name": "imp_x", "row_count": 2},
    )
    notified: list[str] = []
    monkeypatch.setattr(fw, "_notify", lambda text: notified.append(text))
    return drop, imported, notified


def test_scan_imports_new_file_and_moves(tmp_path, monkeypatch):
    drop, imported, notified = _setup(tmp_path, monkeypatch)
    (drop / "周报.csv").write_bytes(CSV)

    results = fw.scan_once(drop)

    assert len(results) == 1 and results[0]["ok"] is True
    assert imported[0]["filename"] == "周报.csv"
    assert not (drop / "周报.csv").exists()
    assert (drop / "processed" / "周报.csv").exists()
    assert any("周报.csv" in item and "imp_x" in item for item in notified)


def test_scan_skips_duplicate_and_unsupported(tmp_path, monkeypatch):
    drop, imported, _ = _setup(tmp_path, monkeypatch)
    (drop / "周报.csv").write_bytes(CSV)

    fw.scan_once(drop)
    # processed 里已移走；再放同名同内容文件 -> 已标记，不再导入
    (drop / "周报.csv").write_bytes(CSV)
    (drop / "说明.txt").write_text("不是数据")
    results = fw.scan_once(drop)

    assert results == [] and len(imported) == 1  # txt 不支持、csv 已标记


def test_scan_marks_bad_file_and_reports(tmp_path, monkeypatch):
    drop, imported, notified = _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(
        fw.data_import,
        "import_table",
        lambda *a, **k: (_ for _ in ()).throw(fw.DataImportError("文件超过 10MB 限制")),
    )
    (drop / "超大.csv").write_bytes(CSV)

    results = fw.scan_once(drop)

    assert len(results) == 1 and results[0]["ok"] is False
    assert "10MB" in results[0]["error"]
    assert any("失败" in item for item in notified)
    # 坏文件已标记：下一轮不重试
    assert fw.scan_once(drop) == []


def test_state_persists(tmp_path, monkeypatch):
    drop, imported, _ = _setup(tmp_path, monkeypatch)
    (drop / "周报.csv").write_bytes(CSV)
    fw.scan_once(drop)
    saved = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert "周报.csv" in saved


def test_start_stop_idempotent(monkeypatch, tmp_path):
    import types

    monkeypatch.setattr(
        fw, "get_settings",
        lambda: types.SimpleNamespace(
            folder_watch_enabled=True,
            folder_watch_dir=str(tmp_path / "drop"),
            folder_watch_interval_sec=60,
        ),
    )
    monkeypatch.setattr(fw, "_load_state", lambda: None)
    monkeypatch.setattr(fw, "_save_state", lambda: None)
    fw.start()
    first = fw._THREAD
    fw.start()  # 幂等
    assert fw._THREAD is first
    fw.stop()
    assert fw._THREAD is None
