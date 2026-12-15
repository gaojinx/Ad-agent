"""文件夹半自动通道（推式）：后台导出的 CSV/Excel 丢目录即自动入库。

与拉式通道（app/core/data_sources.py 的 sync 任务）互补：
- 拉：定时从数据源 API 拉窗口（mock 巨量契约）
- 推：人把平台后台导出的文件放进 config/import_drop/，30s 内自动建表注册

生命周期照 scheduler 模式：start()/stop() 成对，由 main.py lifespan 调用。
去重靠状态文件（文件名 + mtime + size），处理成功后移入 processed/ 子目录。
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

from app.config import BASE_DIR, get_settings
from app.core import data_import, notifier
from app.core.data_import import DataImportError

logger = logging.getLogger(__name__)

_THREAD: threading.Thread | None = None
_STOP = threading.Event()
_STATE_FILE = BASE_DIR / "config" / "import_drop_state.json"
_LOCK = threading.Lock()
_STATE: dict[str, str] = {}

SUPPORTED_SUFFIXES = {".csv", ".tsv", ".xlsx", ".xls"}


def _watch_dir() -> Path:
    path = Path(get_settings().folder_watch_dir)
    return path if path.is_absolute() else BASE_DIR / path


def _load_state() -> None:
    global _STATE
    try:
        _STATE = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        _STATE = {}


def _save_state() -> None:
    try:
        _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _STATE_FILE.write_text(
            json.dumps(_STATE, ensure_ascii=False), encoding="utf-8"
        )
    except OSError:
        pass  # 状态存不住只影响去重，下次可能重复导入同名表（会被已存在校验拦住）


def _file_signature(path: Path) -> str:
    stat = path.stat()
    return f"{int(stat.st_mtime)}:{stat.st_size}"


def _notify(text: str) -> None:
    url = get_settings().task_webhook_url
    if not url:
        return
    payload = notifier.build_payload(url, text, event="folder_import", extra={})
    notifier.send(url, payload, timeout=8)


def scan_once(directory: Path | None = None) -> list[dict[str, Any]]:
    """扫描一次目录并导入新文件；返回本次导入结果（测试与主循环共用）。"""
    target_dir = directory or _watch_dir()
    if not target_dir.is_dir():
        return []
    results: list[dict[str, Any]] = []
    for path in sorted(target_dir.iterdir()):
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        signature = _file_signature(path)
        if _STATE.get(path.name) == signature:
            continue
        try:
            record = data_import.import_table(
                path.name, path.read_bytes(), platform="", merge=False
            )
            _STATE[path.name] = signature
            results.append({"file": path.name, "ok": True, **{
                key: record[key] for key in ("table_name", "row_count") if key in record
            }})
            _notify(
                f"【文件夹导入】{path.name} -> 表 {record['table_name']}"
                f"（{record['row_count']} 行），现在可以直接问它"
            )
            processed = target_dir / "processed"
            processed.mkdir(exist_ok=True)
            path.replace(processed / path.name)
        except (DataImportError, OSError) as exc:
            _STATE[path.name] = signature  # 失败也标记，避免每轮重试同名坏文件
            results.append({"file": path.name, "ok": False, "error": str(exc)[:200]})
            _notify(f"【文件夹导入失败】{path.name}：{str(exc)[:200]}")
            logger.warning("folder import failed %s: %s", path.name, exc)
    if results:
        _save_state()
    return results


def _loop() -> None:
    interval = max(10, int(get_settings().folder_watch_interval_sec))
    while not _STOP.wait(interval):
        try:
            with _LOCK:
                scan_once()
        except Exception:  # noqa: BLE001 - 监听线程不能被单轮异常杀死
            logger.exception("folder watch scan error")


def start() -> None:
    """启动监听线程（已在运行则幂等返回）。"""
    global _THREAD
    if not get_settings().folder_watch_enabled:
        return
    if _THREAD is not None and _THREAD.is_alive():
        return
    _STOP.clear()
    _load_state()
    _watch_dir().mkdir(parents=True, exist_ok=True)
    _THREAD = threading.Thread(target=_loop, name="folder-watch", daemon=True)
    _THREAD.start()
    logger.info("folder watch started: %s", _watch_dir())


def stop() -> None:
    global _THREAD
    _STOP.set()
    if _THREAD is not None:
        _THREAD.join(timeout=5)
        _THREAD = None
