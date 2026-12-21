"""部署标识：每次重新部署（后端进程重启）生成新的 deploy_id。

仅用于标识当前运行的是哪一轮部署（诊断/排查用），不参与新手引导等用户状态判断。
同一轮部署里多个 uvicorn worker 几乎同时启动，共用同一个 id（启动窗口期内复用标记文件）；
也可用环境变量 DEPLOY_ID 固定（例如希望手动控制何时算新一轮部署）。
"""

from __future__ import annotations

import json
import os
import secrets
import tempfile
import threading
import time
from pathlib import Path

_MARKER_NAME = "ad-agent-deploy-id.json"
_LOCK_NAME = "ad-agent-deploy-id.lock"
# 同一轮部署里多个 worker 启动时间相差通常在数秒内，窗口期内共用同一个 id
_BOOT_WINDOW_SEC = 20.0
# 锁文件超过该秒数视为异常残留，可被抢占清理
_LOCK_STALE_SEC = 5.0

_lock = threading.Lock()
_cached = ""


def _marker_path() -> Path:
    override = str(os.environ.get("DEPLOY_ID_FILE", "") or "").strip()
    if override:
        return Path(override)
    return Path(tempfile.gettempdir()) / _MARKER_NAME


def _read_marker(path: Path) -> tuple[str, float]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return str(data.get("id") or ""), float(data.get("ts") or 0)
    except Exception:
        return "", 0.0


def _write_marker(path: Path, deploy: str, ts: float) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"id": deploy, "ts": ts}), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def _acquire_lock(lock_path: Path, timeout: float = 3.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, str(os.getpid()).encode())
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            try:
                if time.time() - lock_path.stat().st_mtime > _LOCK_STALE_SEC:
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            time.sleep(0.05)
        except OSError:
            return False
    return False


def _release_lock(lock_path: Path) -> None:
    try:
        lock_path.unlink(missing_ok=True)
    except OSError:
        pass


def current() -> str:
    """返回本轮部署的标识；同一进程内保持稳定。"""
    global _cached
    if _cached:
        return _cached
    env_id = str(os.environ.get("DEPLOY_ID", "") or "").strip()
    if env_id:
        _cached = env_id
        return _cached
    with _lock:
        if _cached:
            return _cached
        path = _marker_path()
        lock_path = path.with_name(_LOCK_NAME)
        now = time.time()
        acquired = _acquire_lock(lock_path)
        try:
            existing, ts = _read_marker(path)
            if existing and now - ts <= _BOOT_WINDOW_SEC:
                _cached = existing
            else:
                new_id = f"{int(now)}-{secrets.token_hex(4)}"
                _write_marker(path, new_id, now)
                _cached = new_id
        finally:
            if acquired:
                _release_lock(lock_path)
        return _cached


def reset_cache() -> None:
    """测试隔离：清掉进程内缓存（下次调用重新读取/生成）。"""
    global _cached
    _cached = ""
