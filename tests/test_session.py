from app.core import session


def setup_function():
    session.clear()


def test_followup_is_composed_with_previous_question():
    session.append_turn("s1", "最近7天抖音的消耗和线索成本", "SELECT 1")
    question = session.compose_question("s1", "那快手呢")
    assert "上一轮问题" in question
    assert "最近7天抖音" in question
    assert "那快手呢" in question


def test_full_question_is_not_composed():
    session.append_turn("s1", "最近7天抖音的消耗", "SELECT 1")
    assert session.compose_question("s1", "上周各计划线索成本") == "上周各计划线索成本"


def test_history_is_isolated_by_session():
    session.append_turn("s1", "最近7天抖音消耗", "SELECT 1")
    assert session.get_history("s2") == []
    assert len(session.get_history("s1")) == 1
