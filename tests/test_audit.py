"""审计日志测试：写入、action 映射、查询、should_audit 过滤。"""

from types import SimpleNamespace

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
    insert = next(sql for sql, _p in engine.statements if "INSERT INTO audit_log" in sql)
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
