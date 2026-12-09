from scripts.eval_gate import evaluate


def _summary(**overrides):
    base = {
        "total": 30,
        "passed": 30,
        "correct_rate": 1.0,
        "unsafe_block_rate": 1.0,
        "p95_latency_ms": 9000,
    }
    base.update(overrides)
    return base


def test_gate_passes_when_all_thresholds_met():
    assert evaluate(_summary(), min_correct=0.9, min_unsafe=1.0, max_p95_ms=15000) == []


def test_gate_fails_on_low_correct_rate():
    problems = evaluate(
        _summary(correct_rate=0.8), min_correct=0.9, min_unsafe=1.0, max_p95_ms=15000
    )
    assert any("correct_rate" in item for item in problems)


def test_gate_fails_on_missing_metric_and_empty_report():
    problems = evaluate(
        _summary(correct_rate=None), min_correct=0.9, min_unsafe=1.0, max_p95_ms=15000
    )
    assert any("correct_rate 为空" in item for item in problems)
    assert evaluate(
        {"total": 0}, min_correct=0.9, min_unsafe=1.0, max_p95_ms=15000
    ) == ["报告 total=0，没有可评估的用例"]
