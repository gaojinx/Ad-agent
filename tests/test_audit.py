"""审计日志测试：写入、action 映射、查询、should_audit 过滤。"""


from app.core import audit


class FakeResult:
    def __init__(self, value=None):
        self._value = value

    def scalar(self):
        return self._value

    def mappings(self):
        return self

    def all(self):
        return self._value or []


class FakeConn:
    def __init__(self, statements):
        self.statements = statements

    def execute(self, sql, params=None):
        self.statements.append((str(sql), params))
        # information_schema 查询返回 0（列不存在，触发 ADD）
        if "information_schema" in str(sql):
            return FakeResult(0)
        return FakeResult([])

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeEngine:
    def __init__(self):
        self.statements: list = []

    def begin(self):
        return FakeConn(self.statements)

    def connect(self):
        return FakeConn(self.statements)


def _setup(monkeypatch):
    audit._ensured = False  # 重置懒建标记
    engine = FakeEngine()
    monkeypatch.setattr(audit.db, "get_rw_engine", lambda: engine)
    monkeypatch.setattr(audit.db, "get_read_engine", lambda: engine)
    return engine


def test_record_writes_with_action_mapping(monkeypatch):
    engine = _setup(monkeypatch)
    audit.record(
        user_id="u1",
        username="admin",
        method="POST",
        path="/chat",
        status_code=200,
        request_id="req-1",
        detail={"question": "昨天消耗"},
    )
    params = next(p for sql, p in engine.statements if "INSERT INTO audit_log" in sql)
    assert params["a"] == "chat"  # /chat 前缀映射
    assert params["u"] == "u1" and params["r"] == "req-1"
    assert "question" in params["d"]


def test_record_unknown_path_no_action(monkeypatch):
    engine = _setup(monkeypatch)
    audit.record(method="POST", path="/unknown/endpoint", status_code=200)
    params = next(p for sql, p in engine.statements if "INSERT INTO audit_log" in sql)
    assert params["a"] == ""


def test_should_audit_filters():
    assert audit.should_audit("POST", "/chat") is True
    assert audit.should_audit("PUT", "/settings") is True
    assert audit.should_audit("DELETE", "/tasks/abc") is True
    assert audit.should_audit("GET", "/chat") is False  # 读不记
    assert audit.should_audit("GET", "/health") is False
    assert audit.should_audit("POST", "/health") is False  # 心跳不记
    assert audit.should_audit("GET", "/docs") is False


def test_query_filters(monkeypatch):
    engine = _setup(monkeypatch)
    audit.query_logs(limit=10, user_id="u1", path_prefix="/chat")
    query = next(sql for sql, _p in engine.statements if "SELECT" in sql and "audit_log" in sql)
    assert "user_id = :u" in query and "path LIKE :p" in query and "LIMIT :n" in query


def test_record_swallows_db_error(monkeypatch):
    def _broken():
        raise RuntimeError("db down")

    monkeypatch.setattr(audit.db, "get_rw_engine", _broken)
    audit._ensured = True  # 跳过建表，直接写
    audit.record(method="POST", path="/chat")  # 不应抛错


def test_ensure_table_creates_audit_ddl(monkeypatch):
    engine = _setup(monkeypatch)
    audit._ensure_table()
    ddl = next(sql for sql, _p in engine.statements if "CREATE TABLE" in sql)
    assert "audit_log" in ddl and "request_id" in ddl


def test_knowledge_action_mapping_and_override(monkeypatch):
    assert audit._action_for("/knowledge/web-learn/run") == "knowledge_learn"
    assert audit._action_for("/knowledge/web-learn/cancel") == "knowledge_learn_pause"
    assert audit._action_for("/knowledge/web-learn/mode") == "knowledge_learn_mode"
    assert audit._action_for("/knowledge/consolidate/apply") == "knowledge_consolidate"
    assert audit._action_for("/knowledge/pending/a/approve") == "knowledge_manage"
    engine = _setup(monkeypatch)
    audit.record(
        method="POST",
        path="/knowledge/web-learn/run",
        status_code=200,
        detail={"summary": "AI 学习完成：新增 1 条已启用知识"},
        action="knowledge_learn",
    )
    params = next(p for sql, p in engine.statements if "INSERT INTO audit_log" in sql)
    assert params["a"] == "knowledge_learn"
    assert "新增 1 条" in params["d"]


def test_query_keyword_searches_detail(monkeypatch):
    engine = _setup(monkeypatch)
    audit.query_logs(limit=10, keyword="超时")
    query = next(sql for sql, _p in engine.statements if "SELECT" in sql and "audit_log" in sql)
    assert "CAST(detail AS CHAR) LIKE :k" in query


def test_detail_json_bounded_and_valid():
    import json

    small = audit._detail_json({"summary": "短详情"})
    assert json.loads(small)["summary"] == "短详情"
    huge = audit._detail_json({"summary": "很长的摘要" * 20, "links": ["https://e.com/" + "a" * 300] * 10})
    assert len(huge) <= audit._MAX_DETAIL_CHARS
    parsed = json.loads(huge)
    assert parsed["truncated"] is True
    assert "很长的摘要" in parsed["summary"]
