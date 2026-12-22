"""AI 整合已启用自动知识：方案构建、预览、应用与防丢知识。"""

import json
from pathlib import Path

import pytest
import yaml

from app.core import knowledge
from app.core import knowledge_consolidate as kc

BODY_A = "- 线索成本上涨时先看点击率是否同步下降，判断是不是素材疲劳导致的。\n- 点击率稳定而转化率下滑，优先检查落地页与线索承接环节。"
BODY_B = "- 线索成本上涨先拆分点击率和转化率两个环节，点击率降幅大时优先换素材。\n- 转化率下滑时检查落地页承接与线索跟进速度。"
BODY_C = "- 周末流量成本通常高于工作日，预算有限时把加量放在周二到周四白天。\n- 大促前一周流量竞价更激烈，提前锁量比临时加价更稳定。"


def _write(
    root: Path,
    name: str,
    title: str,
    keywords: list[str],
    body: str,
    *,
    auto: bool = True,
    created_at: str = "2026-12-10T10:00:00",
    sources: list[str] | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    meta = {
        "name": name,
        "title": title,
        "keywords": keywords,
        "auto": auto,
        "created_at": created_at,
        "sources": sources or ["测试来源"],
    }
    raw = "---\n" + yaml.safe_dump(meta, allow_unicode=True, sort_keys=False) + "---\n\n" + body + "\n"
    path = root / f"{name}.md"
    path.write_text(raw, encoding="utf-8")
    return path


@pytest.fixture
def isolated_knowledge(monkeypatch, tmp_path: Path):
    root = tmp_path / "knowledge"
    pending = root / "_pending"
    pending.mkdir(parents=True)
    _write(root, "auto_cpl_click", "线索成本归因点击率", ["线索成本", "点击率", "素材疲劳"], BODY_A)
    _write(root, "auto_cpl_convert", "线索成本归因转化率", ["线索成本", "转化率", "落地页"], BODY_B)
    _write(root, "auto_weekday_budget", "周末预算节奏", ["周末", "预算", "投放节奏"], BODY_C)
    _write(root, "diagnosis_playbook", "成本上涨诊断手册", ["成本", "诊断"], "内置静态知识正文，仅作去重参考，不能被整合改写。" * 2, auto=False)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_DIR", root)
    monkeypatch.setattr(knowledge, "PENDING_DIR", pending)
    knowledge.reload_knowledge()
    yield root
    knowledge.reload_knowledge()


def _merge_payload(**overrides):
    payload = {
        "items": [
            {
                "name": "cpl_attr",
                "title": "线索成本上涨归因顺序",
                "keywords": ["线索成本", "cpl", "点击率", "转化率"],
                "body": "- 线索成本上涨先拆分点击率与转化率两个环节。\n- 点击率降幅大优先换素材，转化率下滑检查落地页承接。",
                "source_names": ["auto_cpl_click", "auto_cpl_convert"],
            }
        ]
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


def test_build_plan_merges_and_keeps_unmentioned_docs(isolated_knowledge):
    docs = knowledge.load_knowledge()
    plan = kc.build_plan(_merge_payload(), docs)

    assert plan["before_count"] == 3
    assert plan["after_count"] == 2
    assert plan["merged_groups"] == 1
    assert plan["removed_count"] == 1
    assert plan["updated_count"] == 0
    assert plan["unchanged_count"] == 1
    assert plan["changed"] is True

    merged = plan["items"][0]
    assert merged["name"] == "auto_cpl_click"
    assert merged["source_names"] == ["auto_cpl_click", "auto_cpl_convert"]
    assert merged["from_titles"] == ["线索成本归因点击率", "线索成本归因转化率"]
    assert merged["changed"] is True

    kept = plan["items"][1]
    assert kept["name"] == "auto_weekday_budget"
    assert kept["changed"] is False
    assert kept["source_names"] == ["auto_weekday_budget"]
    # 内置知识永远不出现在整合方案里
    assert all(item["name"] != "diagnosis_playbook" for item in plan["items"])


def test_build_plan_dedupes_duplicate_claims_and_skips_invalid_items(isolated_knowledge):
    raw = json.dumps(
        {
            "items": [
                {
                    "name": "a",
                    "title": "第一条",
                    "keywords": ["线索成本", "点击率"],
                    "body": "- 合法正文一。" * 12,
                    "source_names": ["auto_cpl_click", "auto_cpl_click", "diagnosis_playbook", "auto_not_exist"],
                },
                {
                    "name": "b",
                    "title": "重复认领",
                    "keywords": ["线索成本", "点击率"],
                    "body": "- 重复认领已被第一条占有，应被丢弃。" * 6,
                    "source_names": ["auto_cpl_click"],
                },
                {
                    "name": "c",
                    "title": "关键词不合法",
                    "keywords": ["只有一个"],
                    "body": "- 关键词不足两个，应被丢弃而不是覆盖原条目。" * 4,
                    "source_names": ["auto_cpl_convert"],
                },
                {
                    "name": "d",
                    "title": "正文太短",
                    "keywords": ["预算", "周末"],
                    "body": "太短",
                    "source_names": ["auto_weekday_budget"],
                },
            ]
        },
        ensure_ascii=False,
    )
    plan = kc.build_plan(raw, knowledge.load_knowledge())

    # 只有第一条生效，其余两条自动知识因认领无效/不合法而原样保留
    assert [item["source_names"] for item in plan["items"]] == [
        ["auto_cpl_click"],
        ["auto_cpl_convert"],
        ["auto_weekday_budget"],
    ]
    assert plan["merged_groups"] == 0
    assert [item["changed"] for item in plan["items"]] == [True, False, False]
    assert plan["after_count"] == 3


def test_build_plan_rejects_unparseable_output(isolated_knowledge):
    with pytest.raises(kc.ConsolidateError, match="无法解析"):
        kc.build_plan("抱歉，我无法完成", knowledge.load_knowledge())
    with pytest.raises(kc.ConsolidateError, match="格式不正确"):
        kc.build_plan('{"result": []}', knowledge.load_knowledge())


def test_preview_calls_llm_and_returns_plan(isolated_knowledge, monkeypatch):
    captured: dict = {}

    def fake_chat(system, user, **kwargs):
        captured["system"] = system
        captured["user"] = user
        captured["kwargs"] = kwargs
        return _merge_payload()

    monkeypatch.setattr(kc.llm_client, "chat", fake_chat)
    monkeypatch.setattr(kc.llm_client, "last_call_model", {"name": "测试模型"}, raising=False)
    # available 是只读属性，按类打补丁
    monkeypatch.setattr(type(kc.llm_client), "available", property(lambda self: True))

    plan = kc.preview()

    assert captured["kwargs"]["json_mode"] is True
    assert "auto_cpl_click" in captured["user"]
    assert "成本上涨诊断手册" in captured["user"]
    assert "线索成本" in captured["user"]
    assert plan["before_count"] == 3
    assert plan["after_count"] == 2
    assert plan["items"][0]["title"] == "线索成本上涨归因顺序"


def test_preview_needs_two_auto_docs(isolated_knowledge):
    (isolated_knowledge / "auto_cpl_convert.md").unlink()
    (isolated_knowledge / "auto_weekday_budget.md").unlink()
    knowledge.reload_knowledge()
    with pytest.raises(kc.ConsolidateError, match="不足 2 条"):
        kc.preview()


def test_preview_reports_model_unavailable(isolated_knowledge, monkeypatch):
    monkeypatch.setattr(type(kc.llm_client), "available", property(lambda self: False))
    with pytest.raises(kc.ConsolidateError, match="尚未配置可用模型"):
        kc.preview()


def test_preview_wraps_llm_failure(isolated_knowledge, monkeypatch):
    def broken_chat(*_args, **_kwargs):
        raise RuntimeError("upstream 500")

    monkeypatch.setattr(kc.llm_client, "chat", broken_chat)
    monkeypatch.setattr(type(kc.llm_client), "available", property(lambda self: True))
    with pytest.raises(kc.ConsolidateError, match="模型暂时不可用"):
        kc.preview()


def test_apply_rewrites_merged_doc_and_backs_up(isolated_knowledge, monkeypatch):
    monkeypatch.setattr(type(kc.llm_client), "available", property(lambda self: True))
    monkeypatch.setattr(kc.llm_client, "chat", lambda *_a, **_k: _merge_payload())
    plan = kc.preview()
    payload = [
        {key: item[key] for key in ("name", "title", "keywords", "body", "source_names")}
        for item in plan["items"]
    ]
    builtin_before = (isolated_knowledge / "diagnosis_playbook.md").read_text(encoding="utf-8")
    unrelated_before = (isolated_knowledge / "auto_weekday_budget.md").read_text(encoding="utf-8")

    result = kc.apply(payload)

    assert result["ok"] is True
    assert result["before_count"] == 3
    assert result["after_count"] == 2
    assert result["removed"] == ["auto_cpl_convert"]
    assert result["updated"] == ["auto_cpl_click"]
    assert result["unchanged"] == ["auto_weekday_budget"]
    assert result["backup"].startswith("_backup/consolidate_")

    # 被合并条目已删除；保留条目改写为新内容并保留最早创建时间与合并来源
    assert not (isolated_knowledge / "auto_cpl_convert.md").exists()
    raw = (isolated_knowledge / "auto_cpl_click.md").read_text(encoding="utf-8")
    meta = yaml.safe_load(raw.split("---", 2)[1])
    assert meta["title"] == "线索成本上涨归因顺序"
    assert meta["keywords"] == ["线索成本", "cpl", "点击率", "转化率"]
    assert meta["auto"] is True
    assert meta["sources"] == ["测试来源"]
    assert "先拆分点击率与转化率" in raw

    # 内置知识、未改动条目不被触碰
    assert (isolated_knowledge / "diagnosis_playbook.md").read_text(encoding="utf-8") == builtin_before
    assert (isolated_knowledge / "auto_weekday_budget.md").read_text(encoding="utf-8") == unrelated_before

    # 改动前文件完整备份
    backup_dir = isolated_knowledge / Path(result["backup"])
    assert (backup_dir / "auto_cpl_click.md").exists()
    assert (backup_dir / "auto_cpl_convert.md").exists()
    assert "线索成本归因点击率" in (backup_dir / "auto_cpl_click.md").read_text(encoding="utf-8")

    # 缓存已刷新，检索立即使用新内容
    names = {doc.name for doc in knowledge.load_knowledge()}
    assert names == {"auto_cpl_click", "auto_weekday_budget", "diagnosis_playbook"}


def test_apply_rejects_stale_or_tampered_plan(isolated_knowledge):
    plan = kc.build_plan(_merge_payload(), knowledge.load_knowledge())
    payload = [
        {key: item[key] for key in ("name", "title", "keywords", "body", "source_names")}
        for item in plan["items"]
    ]
    before = {
        path.name: path.read_text(encoding="utf-8") for path in isolated_knowledge.glob("*.md")
    }

    # 遗漏条目：知识库可能已新增知识，拒绝应用
    with pytest.raises(kc.ConsolidateError, match="发生变化"):
        kc.apply(payload[:1])
    # 源条目不存在
    bad = [dict(payload[0], source_names=["auto_cpl_click", "auto_ghost"]), payload[1]]
    with pytest.raises(kc.ConsolidateError, match="发生变化"):
        kc.apply(bad)
    # 条目名与首源不一致 / 试图改写内置知识
    tampered = [dict(payload[0], name="auto_other"), payload[1]]
    with pytest.raises(kc.ConsolidateError, match="不合法"):
        kc.apply(tampered)
    bad_builtin = [dict(payload[0], name="diagnosis_playbook", source_names=["diagnosis_playbook"]), payload[1]]
    with pytest.raises(kc.ConsolidateError, match="发生变化|不合法"):
        kc.apply(bad_builtin)
    # 同一源被两个条目重复认领
    duplicate = [payload[0], dict(payload[1], name="auto_cpl_click", source_names=["auto_cpl_click"])]
    with pytest.raises(kc.ConsolidateError, match="重复条目"):
        kc.apply(duplicate)

    after = {
        path.name: path.read_text(encoding="utf-8") for path in isolated_knowledge.glob("*.md")
    }
    assert after == before
    assert not (isolated_knowledge / "_backup").exists()


def test_apply_no_change_plan_does_not_write_or_backup(isolated_knowledge):
    plan = kc.build_plan(
        json.dumps(
            {
                "items": [
                    {
                        "name": "auto_cpl_click",
                        "title": "线索成本归因点击率",
                        "keywords": ["线索成本", "点击率", "素材疲劳"],
                        "body": BODY_A,
                        "source_names": ["auto_cpl_click"],
                    },
                    {
                        "name": "auto_cpl_convert",
                        "title": "线索成本归因转化率",
                        "keywords": ["线索成本", "转化率", "落地页"],
                        "body": BODY_B,
                        "source_names": ["auto_cpl_convert"],
                    },
                    {
                        "name": "auto_weekday_budget",
                        "title": "周末预算节奏",
                        "keywords": ["周末", "预算", "投放节奏"],
                        "body": BODY_C,
                        "source_names": ["auto_weekday_budget"],
                    },
                ]
            },
            ensure_ascii=False,
        ),
        knowledge.load_knowledge(),
    )
    assert plan["changed"] is False
    payload = [
        {key: item[key] for key in ("name", "title", "keywords", "body", "source_names")}
        for item in plan["items"]
    ]
    result = kc.apply(payload)
    assert result["removed"] == []
    assert result["updated"] == []
    assert result["backup"] == ""
    assert len(result["unchanged"]) == 3
    assert not (isolated_knowledge / "_backup").exists()


def test_is_running_reflects_consolidate_lock():
    assert kc.is_running() is False
    assert kc._lock.acquire(blocking=False)
    try:
        assert kc.is_running() is True
    finally:
        kc._lock.release()
    assert kc.is_running() is False


def test_approve_endpoint_rejects_while_consolidating(monkeypatch):
    from types import SimpleNamespace

    from fastapi import HTTPException

    from app import main

    monkeypatch.setattr(kc, "is_running", lambda: True)
    request = SimpleNamespace(state=SimpleNamespace())
    with pytest.raises(HTTPException) as exc:
        main.approve_pending_knowledge("auto_cpl_click", request)
    assert exc.value.status_code == 409
    assert "AI 整合进行中" in str(exc.value.detail)
    assert request.state.audit_action == "knowledge_manage"
    assert "失败" in request.state.audit_detail["summary"]
