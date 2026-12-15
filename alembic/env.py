"""Alembic 迁移环境：复用项目 Settings 的 DSN，无 ORM 模型（手写迁移）。

用法：
    alembic upgrade head          # 升到最新
    alembic downgrade base        # 全部回滚（开发库专用）
    alembic stamp head            # 存量库对齐版本（不执行 DDL）
    alembic revision -m "xxx"     # 新增手写迁移
"""

from __future__ import annotations

import sys
from pathlib import Path

from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool

from alembic import context

# 项目根加入 sys.path，复用 app.config
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings  # noqa: E402

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# 无 ORM 模型：迁移全部手写，autogenerate 不可用
target_metadata = None

# DSN 从项目配置注入（.env / 环境变量 / runtime_settings.json 同一来源）
config.set_main_option("sqlalchemy.url", get_settings().dsn(readonly=False))


def run_migrations_offline() -> None:
    """离线模式：只生成 SQL 不执行（本地无库时审查迁移用）。"""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """在线模式：连库执行迁移。"""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
