
import pytest

from app.core import shares
from app.skills import registry


def _patch_skill_dirs(monkeypatch, tmp_path):
    monkeypatch.setattr(registry, "LIBRARY_DIR", tmp_path / "library")
    monkeypatch.setattr(registry, "SKILL_VERSIONS_DIR", tmp_path / "versions")
    monkeypatch.setattr(registry, "_disabled_names", lambda: set())
    monkeypatch.setattr(registry, "update_runtime_settings", lambda data: None)
    registry.reload_skills()


def test_skill_create_edit_backup_and_rollback(monkeypatch, tmp_path):
    _patch_skill_dirs(monkeypatch, tmp_path)
    created = registry.save_skill(
        "weekend_roi_review",
        title="周末 ROI 复盘",
        description="对比周末与工作日的 ROI 变化",
        keywords=["周末复盘", "roi 对比"],
        priority=3,
        guidance="先按渠道汇总，再对比周末与工作日。",
        enabled=True,
        create=True,
    )
    assert created["name"] == "weekend_roi_review"
    assert created["title"] == "周末 ROI 复盘"
    assert (tmp_path / "library" / "weekend_roi_review" / "SKILL.md").is_file()

    with pytest.raises(FileExistsError):
        registry.save_skill(
            "weekend_roi_review", title="重复", keywords=["重复"], guidance="x", create=True
        )

    registry.save_skill(
        "weekend_roi_review",
        title="周末 ROI 复盘 v2",
        description="第二版",
        keywords=["周末复盘", "roi 对比", "周末成本"],
        priority=5,
        guidance="新版指引：增加素材维度。",
        enabled=True,
        create=False,
    )
    versions = registry.list_skill_versions("weekend_roi_review")
    assert len(versions) == 1

    restored = registry.restore_skill_version("weekend_roi_review", versions[0]["version"])
    assert restored["title"] == "周末 ROI 复盘"
    assert "先按渠道汇总" in str(restored["guidance"])
    # 回滚前也会先备份当前 v2，可再次回滚
    assert len(registry.list_skill_versions("weekend_roi_review")) == 2
    registry.reload_skills()


def test_skill_invalid_name_and_empty_keywords(monkeypatch, tmp_path):
    _patch_skill_dirs(monkeypatch, tmp_path)
    with pytest.raises(ValueError):
        registry.save_skill("../evil", title="x", keywords=["x"], guidance="x", create=True)
    with pytest.raises(ValueError):
        registry.save_skill("demo_skill", title="x", keywords=["  "], guidance="x", create=True)


def test_share_create_read_revoke_and_list(monkeypatch, tmp_path):
    monkeypatch.setattr(shares, "SHARES_FILE", tmp_path / "shares.json")
    turns = [
        {"seq": 1, "question": "昨天消耗多少", "answer": "**消耗** 1000", "created_at": "2026-12-17T09:00:00"},
        {"seq": 2, "question": "ROI 最高的计划", "answer": "计划 A", "created_at": "2026-12-17T09:01:00"},
    ]
    meta = shares.create_share(
        owner_id="u1",
        owner_name="alice",
        session_id="s1",
        title="昨日投放报告",
        turns=turns,
        expires_days=7,
    )
    assert meta["token"] and meta["turn_count"] == 2 and meta["expired"] is False
    public = shares.get_public_share(meta["token"])
    assert public["title"] == "昨日投放报告"
    assert public["turns"][1]["question"] == "ROI 最高的计划"
    assert public["views"] == 1
    assert "owner_id" not in public

    # 其他用户不能撤销，管理员或创建人可以
    with pytest.raises(shares.ShareError):
        shares.revoke_share(meta["token"], owner_id="u2")
    assert shares.revoke_share(meta["token"], owner_id="u2", is_admin=True) is True
    with pytest.raises(shares.ShareError):
        shares.get_public_share(meta["token"])
    assert shares.list_shares("u1")[0]["revoked"] is True

    with pytest.raises(shares.ShareError):
        shares.create_share(
            owner_id="u1", owner_name="alice", session_id="s1", title="x", turns=[]
        )
    # 管理员列表带创建人用户名，普通用户只看自己的
    assert shares.list_shares("u1")[0]["owner_name"] == "alice"
    assert shares.list_shares("u2") == []
    assert shares.list_shares("u2", is_admin=True)[0]["owner_name"] == "alice"


def test_public_share_headers_and_rate_limit(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.setattr(shares, "SHARES_FILE", tmp_path / "shares.json")
    meta = shares.create_share(
        owner_id="u1",
        owner_name="alice",
        session_id="s1",
        title="只读报告",
        turns=[{"seq": 1, "question": "昨天消耗", "answer": "1000", "created_at": "2026-12-17T09:00:00"}],
        expires_days=7,
    )
    client = TestClient(app)
    response = client.get(f"/share/{meta['token']}")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "noindex" in response.headers["x-robots-tag"]
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "owner_id" not in response.json()

    blocked = None
    for _ in range(40):
        blocked = client.get(f"/share/{meta['token']}")
        if blocked.status_code == 429:
            break
    assert blocked is not None and blocked.status_code == 429
    assert "频繁" in blocked.json()["detail"]
    assert blocked.headers.get("retry-after")
