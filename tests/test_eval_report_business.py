from typing import Any

from scripts.run_eval import build_report, percentile


def _summary(**overrides: Any) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "total": 32,
        "passed": 30,
        "exec_success_rate": 1.0,
        "correct_rate": 0.95,
        "unsafe_block_rate": 1.0,
        "out_of_scope_rate": 1.0,
        "anomaly_recall": 0.85,
        "llm_sql_rate": 1.0,
        "avg_latency_ms": 3900.0,
        "p95_latency_ms": 7800.0,
        "avg_tokens": 1800.0,
        "failures": [],
    }
    summary.update(overrides)
    return summary


def test_business_report_has_business_sections_and_appendix() -> None:
    report = build_report(_summary())

    assert "# 短视频投放数据分析 Agent · 业务评估报告" in report
    assert "## 业务结论" in report
    assert "## 业务能力表现" in report
    assert "## 业务关注点与建议" in report
    assert "## 需要关注的业务问题" in report
    assert "## 核心指标（技术附录）" in report
    assert "日常取数" in report
    assert "边界控制" in report


def test_business_report_blocks_rollout_when_unsafe_not_intercepted() -> None:
    report = build_report(_summary(unsafe_block_rate=0.8))

    assert "暂不建议直接投入业务使用" in report
    assert "危险请求拦截未达 100%" in report


def test_business_report_surfaces_failed_case_impact() -> None:
    failures = [
        {
            "case_id": 6,
            "question": "上个月小红书 ROI 最低的创意",
            "case_type": "normal",
            "error": "结果断言未通过：value_between:roi,0,1.2",
        }
    ]
    report = build_report(_summary(failures=failures))

    assert "上个月小红书 ROI 最低的创意" in report
    assert "结果未通过业务校验，需要人工复核" in report


def test_percentile_matches_eval_report_definition() -> None:
    assert percentile([float(value) for value in range(1, 33)], 0.95) == 31.0
