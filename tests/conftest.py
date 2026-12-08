import pytest

from app.config import get_settings
from app.skills.registry import reload_skills


@pytest.fixture(autouse=True)
def isolate_log_dir(tmp_path, monkeypatch):
    """测试 trace 只写临时目录，避免污染生产 logs/。"""
    monkeypatch.setenv("LOG_DIR", str(tmp_path))
    # 自动学习会写 app/skills/library，测试期间必须关闭
    monkeypatch.setenv("SKILL_AUTOLEARN", "0")
    # 不加载运行期自动学习的技能，保证路由测试与真实技能库无关
    monkeypatch.setenv("SKILL_LOAD_AUTO", "0")
    reload_skills()
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
    reload_skills()
