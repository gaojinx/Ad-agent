"""启动时 schema 版本对账：让「忘记跑 make migrate」在日志里可见。

迁移策略（与 alembic/versions/0002 的注释一致）：
- Alembic 是 schema 的事实源，新变更必须写成迁移（make migration m=...）；
- lifespan 里的 ensure_* 只作为幂等降级路径（老库自愈），不承担新变更。

本模块在 Web 进程启动时对比「数据库 alembic_version」与「代码侧迁移头」：
- 落后 → WARNING 提示执行 make migrate（ensure_* 仍会自愈，但漂移应及时吸收进迁移）；
- 未纳入版本管理 → WARNING 提示首次初始化流程；
- 对账失败（无 DB/无 alembic）静默降级，绝不阻断启动。
"""

from __future__ import annotations

import logging

from sqlalchemy import text

from app.config import BASE_DIR

logger = logging.getLogger(__name__)


def code_head_revision() -> str | None:
    """代码侧 Alembic 迁移头（最新 revision）；读取失败返回 None。"""
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        config = Config(str(BASE_DIR / "alembic.ini"))
        config.set_main_option("script_location", str(BASE_DIR / "alembic"))
        return ScriptDirectory.from_config(config).get_current_head()
    except Exception:  # pragma: no cover - alembic 不可用时不做对账
        return None


def db_revision(engine) -> str | None:
    """数据库当前 alembic_version；未纳入版本管理返回 None（方言无关实现）。"""
    try:
        with engine.connect() as conn:
            from sqlalchemy import inspect

            if "alembic_version" not in inspect(conn).get_table_names():
                return None
            return str(conn.execute(text("SELECT version_num FROM alembic_version")).scalar() or "")
    except Exception:
        return None


def check_schema_version(engine=None) -> dict[str, str | None]:
    """对账并打日志；返回 {code_head, db_head, status} 供测试与健康页消费。"""
    head = code_head_revision()
    if head is None:
        return {"code_head": None, "db_head": None, "status": "skipped"}
    if engine is None:
        from app.core.db import get_rw_engine

        try:
            engine = get_rw_engine()
        except Exception:
            return {"code_head": head, "db_head": None, "status": "skipped"}
    current = db_revision(engine)
    if current is None:
        logger.warning(
            "数据库未纳入 Alembic 版本管理（无 alembic_version 表）："
            "首次部署请执行 python scripts/init_db.py && make migrate；"
            "老库请执行 make migrate 完成基线登记"
        )
        status = "unmanaged"
    elif current != head:
        logger.warning(
            "数据库 schema 版本落后：库在 %s，代码迁移头在 %s——请执行 make migrate；"
            "启动期的 ensure_* 自愈只兜底已吸收进迁移的历史列，新变更不会自动生效",
            current,
            head,
        )
        status = "behind"
    else:
        status = "ok"
    return {"code_head": head, "db_head": current, "status": status}
