"""测试共享假对象（普通模块，测试文件直接 import 使用）。"""

from types import SimpleNamespace as _NS


def fake_settings(**overrides):
    """构造可按需覆写的假 Settings；缺省字段与各测试原实现一致。"""
    return _NS(**overrides)


def fake_response(status: int = 200):
    """urllib 200 响应桩（scheduler/_notify 与 notifier 测试用）。"""
    return _NS(status=status, __enter__=lambda s: s, __exit__=lambda s, *a: False)


class DisabledLLM:
    """llm_client 禁用态桩：available=False，调用即抛错。"""

    available = False
    last_usage: dict = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    def chat(self, *args, **kwargs):
        raise RuntimeError("LLM disabled in tests")
