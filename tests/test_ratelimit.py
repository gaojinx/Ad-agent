from app.core.ratelimit import RateLimiter


def test_rate_limiter_blocks_after_limit():
    limiter = RateLimiter()
    for _ in range(2):
        allowed, _retry = limiter.hit("k", 2)
        assert allowed is True
    allowed, retry_after = limiter.hit("k", 2)
    assert allowed is False
    assert retry_after >= 1


def test_rate_limiter_isolated_by_key_and_disabled():
    limiter = RateLimiter()
    assert limiter.hit("a", 1)[0] is True
    assert limiter.hit("b", 1)[0] is True
    assert limiter.hit("a", 0)[0] is True


def test_rate_limiter_recovers_after_window(monkeypatch):
    limiter = RateLimiter()
    clock = {"now": 100.0}
    monkeypatch.setattr("app.core.ratelimit.time.monotonic", lambda: clock["now"])
    assert limiter.hit("k", 1, window_sec=60)[0] is True
    assert limiter.hit("k", 1, window_sec=60)[0] is False
    clock["now"] += 61
    assert limiter.hit("k", 1, window_sec=60)[0] is True
