import pytest

from app.config import get_settings


@pytest.fixture(autouse=True)
def isolate_log_dir(tmp_path, monkeypatch):
    """测试 trace 只写临时目录，避免污染生产 logs/。"""
    monkeypatch.setenv("LOG_DIR", str(tmp_path))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
