import pytest
from fastapi.testclient import TestClient

from app.core import attachments, nodes
from app.core.attachments import AttachmentError, build_attachment_context, parse_upload
from app.core.graph import run_agent
from app.main import app


@pytest.fixture(autouse=True)
def clean_attachments():
    attachments.clear()
    yield
    attachments.clear()


def test_parse_csv_table():
    record = parse_upload(
        "cost.csv",
        "plan,cost,leads\n抖音-01,100,2\n抖音-02,200,4\n".encode("utf-8"),
        "text/csv",
    )
    assert record["kind"] == "table"
    assert record["columns"] == ["plan", "cost", "leads"]
    assert record["row_count"] == 2
    assert record["rows"][0]["plan"] == "抖音-01"
    assert "总行数：2" in record["text"]


def test_table_preview_marks_truncation():
    lines = ["plan,cost"] + [f"P{i},100" for i in range(1200)]
    record = parse_upload("big.csv", "\n".join(lines).encode("utf-8"), "text/csv")
    assert record["row_count"] == 1200
    assert "本次提供前 1000 行（默认每次最多读取前 1000 行），共 1200 行" in record["text"]
    assert record["truncated"] is True
    assert len(record["rows"]) == 50


def test_table_rows_default_and_on_demand_more():
    lines = ["plan,cost"] + [f"P{i},100" for i in range(1200)]
    record = parse_upload("big.csv", "\n".join(lines).encode("utf-8"), "text/csv")
    file_id = record["file_id"]

    # 默认：只带前 1000 行，并提示如何读更多
    context, _ = build_attachment_context([file_id], question="消耗最高的是哪个计划")
    assert "本次提供前 1000 行" in context
    assert "共 1200 行" in context
    assert "读取全部" in context
    assert "P999,100" in context
    assert "P1199,100" not in context

    # 用户要求全部：1200 行小表全部带出
    context_all, _ = build_attachment_context([file_id], question="读取全部数据再分析")
    assert "本次提供全部 1200 行" in context_all
    assert "P1199,100" in context_all

    # 用户指定行号区间：按偏移读取
    context_range, _ = build_attachment_context([file_id], question="请读取 1100-1200 行")
    assert "本次提供第 1100-1200 行" in context_range
    assert "P1099,100" in context_range
    assert "P0,100" not in context_range

    # 普通提问里出现“全部计划”不应误判为读取全部行
    assert attachments._requested_row_window("消耗最高的全部计划是哪个") == (0, None, False)
    assert attachments._requested_row_window("读取全部") == (0, attachments.MAX_TABLE_ROWS, True)
    assert attachments._requested_row_window("读取 3000 行") == (0, 3000, True)
    assert attachments._requested_row_window("读取 1001-2000 行") == (1000, 1000, True)


def test_parse_text_and_cache():
    record = parse_upload("notes.md", "# 投放备注\n测试内容".encode("utf-8"), "text/markdown")
    assert record["kind"] == "text"
    cached = attachments.get_attachment(record["file_id"])
    assert cached is not None
    assert "测试内容" in cached["text"]


def test_attachment_survives_process_restart():
    # 模拟重启：内存清空后仍能按 file_id 从落盘记录恢复
    record = parse_upload("notes.md", "重启后仍可读".encode("utf-8"), "text/markdown")
    file_id = record["file_id"]
    assert attachments._store_path(file_id).exists()
    with attachments._lock:
        attachments._cache.clear()
    restored = attachments.get_attachment(file_id)
    assert restored is not None
    assert "重启后仍可读" in restored["text"]


def test_expired_disk_attachment_is_purged():
    import json
    from datetime import datetime, timedelta

    record = parse_upload("old.txt", "过期内容".encode("utf-8"), "text/plain")
    file_id = record["file_id"]
    path = attachments._store_path(file_id)
    assert path.exists()
    # 把落盘记录改成已过期，再清空内存模拟重启后读取
    stale = {
        **record,
        "created_at": (
            datetime.now() - timedelta(seconds=attachments.ATTACHMENT_TTL_SEC + 5)
        ).isoformat(timespec="seconds"),
    }
    path.write_text(json.dumps(stale, ensure_ascii=False), encoding="utf-8")
    with attachments._lock:
        attachments._cache.clear()
    assert attachments.get_attachment(file_id) is None
    assert not path.exists()


def test_attachment_kept_beyond_old_30_minutes():
    """7 天保留期内，半小时前的附件必须还能用于追问。"""
    import json
    from datetime import datetime, timedelta

    record = parse_upload("recent.txt", "半小时前上传".encode("utf-8"), "text/plain")
    file_id = record["file_id"]
    path = attachments._store_path(file_id)
    keep = {
        **record,
        "created_at": (datetime.now() - timedelta(minutes=31)).isoformat(timespec="seconds"),
    }
    path.write_text(json.dumps(keep, ensure_ascii=False), encoding="utf-8")
    with attachments._lock:
        attachments._cache.clear()
    restored = attachments.get_attachment(file_id)
    assert restored is not None
    assert path.exists()


def test_parse_unsupported_type():
    with pytest.raises(AttachmentError):
        parse_upload("virus.exe", b"not a file")


def test_file_size_limit(monkeypatch):
    monkeypatch.setattr(attachments, "MAX_FILE_BYTES", 10)
    with pytest.raises(AttachmentError, match="MB 限制"):
        parse_upload("a.txt", b"x" * 11)


def test_image_uses_vision_model(monkeypatch):
    captured: dict = {}

    def fake_vision(content, mime, *args, **kwargs):
        captured.update(kwargs)
        return "| 计划 | 消耗 |\n| --- | --- |"

    monkeypatch.setattr(attachments, "_vision_extract", fake_vision)
    record = parse_upload(
        "dashboard.png",
        b"fake-image",
        "image/png",
        question="这个表格里消耗最高的是哪个计划？",
        conversation_context="用户：帮我看下昨天的投放表",
    )
    assert record["kind"] == "image"
    assert "计划" in record["text"]
    assert captured["question"] == "这个表格里消耗最高的是哪个计划？"
    assert captured["conversation_context"] == "用户：帮我看下昨天的投放表"


def test_longcat_vision_disables_thinking_and_reserves_output(monkeypatch):
    """LongCat 思考模型曾把 1200 tokens 全耗在 reasoning 上，导致正文为空、图片解析 500。"""
    from types import SimpleNamespace

    captured = {}

    class FakeCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            message = SimpleNamespace(content="| 日期 | 消耗 |\n| --- | --- |\n| 12/01 | 100 |")
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    class FakeOpenAI:
        def __init__(self, *args, **kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setattr(attachments, "OpenAI", FakeOpenAI)
    monkeypatch.setattr(
        attachments,
        "get_settings",
        lambda: SimpleNamespace(
            vision_base_url="",
            vision_api_key="",
            vision_model="LongCat-2.5",
            llm_base_url="https://example.com/v1",
            llm_api_key="test-key",
            vision_timeout_sec=10,
        ),
    )

    text = attachments._vision_extract(b"fake-image", "image/png")

    assert "12/01" in text
    assert captured["max_tokens"] == 3000
    assert captured["extra_body"] == {"thinking": {"type": "disabled"}}


def test_build_attachment_context():
    record = parse_upload("a.txt", b"hello", "text/plain")
    context, names = build_attachment_context([record["file_id"]])
    assert "a.txt" in context
    assert names == ["a.txt"]
    with pytest.raises(AttachmentError):
        build_attachment_context(["f_missing"])


def test_parse_file_endpoint():
    with TestClient(app) as client:
        response = client.post(
            "/files/parse",
            files={"file": ("cost.csv", b"plan,cost\nA,1\n", "text/csv")},
        )
    assert response.status_code == 200
    payload = response.json()
    assert payload["kind"] == "table"
    assert payload["row_count"] == 1
    assert payload["file_id"].startswith("f_")


class FakeAttachmentLLM:
    available = True
    last_usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    def chat(self, *args, **kwargs):
        return "## 结论\n附件中共有 2 条计划，合计消耗 300 元。"


def test_chat_with_attachment_skips_sql(monkeypatch):
    record = parse_upload("cost.csv", b"plan,cost\nA,100\nB,200\n", "text/csv")
    monkeypatch.setattr(nodes, "llm_client", FakeAttachmentLLM())

    def fail_if_called(*args, **kwargs):
        raise AssertionError("附件问答不应执行 SQL")

    monkeypatch.setattr(nodes.db, "execute_select", fail_if_called)

    result = run_agent("这个文件里有哪些数据", attachment_ids=[record["file_id"]])

    assert result["intent"] == "in_scope"
    assert result["sql"] == ""
    assert "2 条计划" in result["report"]
    executed_nodes = [item["node"] for item in result["trace"]]
    assert "answer_attachment" in executed_nodes
    assert "execute_sql" not in executed_nodes


def test_chat_with_attachment_marks_sql_valid(monkeypatch):
    """文件问答不执行 SQL，但响应必须标记 sql_valid=True，避免前端误报“校验未通过”。"""
    record = parse_upload("cost.csv", b"plan,cost\nA,100\n", "text/csv")
    monkeypatch.setattr(nodes, "llm_client", FakeAttachmentLLM())
    monkeypatch.setattr(nodes.db, "execute_select", lambda *a, **k: (_ for _ in ()).throw(AssertionError("附件问答不应执行 SQL")))

    result = run_agent("这个文件里有什么", attachment_ids=[record["file_id"]])
    assert result["intent"] == "in_scope"
    assert result["sql"] == ""
    assert result["sql_valid"] is True

def test_promote_table_attachment_to_sql_table(monkeypatch):
    lines = ["计划,消耗,线索"] + [f"P{i},100,2" for i in range(1200)]
    record = parse_upload("投放周报.csv", "\n".join(lines).encode("utf-8"), "text/csv", owner_id="u1")
    captured: dict = {}

    def fake_import(filename, content, **kwargs):
        captured.update({"filename": filename, "content": content, **kwargs})
        return {
            "table_name": kwargs["table_name"],
            "display_name": kwargs["display_name"],
            "row_count": 1200,
            "columns": [{"name": "cost", "type": "INT", "original": "消耗"}],
        }

    from app.core import data_import

    monkeypatch.setattr(data_import, "import_table", fake_import)
    result = attachments.promote_to_table(record["file_id"], owner_id="u1")
    assert result["table_name"].startswith("imp_att_f_")
    assert result["row_count"] == 1200
    assert captured["replace"] is True
    # 传入的是全量旁路 CSV，不是前 1000 行预览
    assert "P1199".encode("utf-8") in captured["content"]

    with pytest.raises(AttachmentError, match="无权"):
        attachments.promote_to_table(record["file_id"], owner_id="u2")

    text_record = parse_upload("note.txt", b"hello", "text/plain", owner_id="u1")
    with pytest.raises(AttachmentError, match="仅表格附件"):
        attachments.promote_to_table(text_record["file_id"], owner_id="u1")


def test_live_file_ids_reads_cache_and_store(tmp_path, monkeypatch):
    import json
    import time
    from datetime import datetime

    store = tmp_path / "att_store"
    store.mkdir()
    monkeypatch.setattr(attachments, "STORE_DIR", store)
    now = time.time()

    def write_record(fid: str, age_days: int) -> None:
        created = datetime.fromtimestamp(now - age_days * 86400).isoformat(timespec="seconds")
        (store / f"{fid}.json").write_text(
            json.dumps({"file_id": fid, "created_at": created}), encoding="utf-8"
        )

    write_record("f_fresh", 1)
    write_record("f_old", 10)
    attachments._cache["f_cached"] = (now - 60, {"file_id": "f_cached"})
    attachments._cache["f_stale_cache"] = (
        now - max(attachments.ATTACHMENT_TTL_SEC, 1) - 10,
        {"file_id": "f_stale_cache"},
    )

    live = attachments.live_file_ids(now)
    assert "f_fresh" in live and "f_cached" in live
    assert "f_old" not in live
    if attachments.ATTACHMENT_TTL_SEC > 0:
        assert "f_stale_cache" not in live
