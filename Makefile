.PHONY: help install lock init gen meta etl up down logs demo api eval eval-batch eval-gate test lint daily daily-push backup restore migrate migration

help:
	@echo "make install  安装依赖"
	@echo "make lock     从当前虚拟环境生成 requirements.lock.txt（剔除 Windows 专属包）"
	@echo "make init     建库建表 + 只读账号"
	@echo "make gen      生成 90 天模拟数据"
	@echo "make meta     构建元信息与向量"
	@echo "make etl      staging 去重演示"
	@echo "make demo     命令行冒烟"
	@echo "make api      启动 FastAPI"
	@echo "make up       Docker Compose 一键启动"
	@echo "make eval     运行完整四组评估"
	@echo "make eval-batch 分两批运行评估，规避限流"
	@echo "make eval-gate 用最近一次指标做发布门禁"
	@echo "make daily    生成当日投放日报到 reports/"
	@echo "make daily-push 生成日报并推送企业微信"
	@echo "make backup   备份数据库到 reports/backups（保留最近 10 份）"
	@echo "make restore file=reports/backups/xxx.sql.gz 从备份覆盖恢复（需 --yes，目标存在覆盖风险）"
	@echo "make migrate       执行 Alembic 迁移到最新"
	@echo "make migration m=x 新增一条手写迁移"

install:
	python -m pip install -r requirements.txt

# 生成依赖锁：以当前已验证的虚拟环境为准（跑过 make test 的环境）。
# 生产可复现构建：make lock 后
#   docker compose build --build-arg REQUIREMENTS_FILE=requirements.lock.txt
# 注意：锁文件应在与部署一致的平台上生成并验证一次构建（剔除的 pywin32 为 Windows 专属）。
lock:
	python -m pip freeze | grep -v -iE '^pywin32==' > requirements.lock.txt
	@echo "requirements.lock.txt 已生成（`wc -l < requirements.lock.txt` 个包）"

init:
	python scripts/init_db.py

gen:
	python scripts/gen_data.py

meta:
	python scripts/build_meta.py

etl:
	python scripts/etl_demo.py

demo:
	python -m app.cli "上周各计划消耗和线索成本"

api:
	uvicorn app.main:app --reload --port 8000

up:
	docker compose -f deploy/docker-compose.yml up -d --build

down:
	docker compose -f deploy/docker-compose.yml down

logs:
	docker compose -f deploy/docker-compose.yml logs -f ad-agent

eval:
	python scripts/run_eval.py --compare --json-out eval_latest.json --out eval_report.md

eval-gate:
	python scripts/eval_gate.py --report eval_latest.json

eval-batch:
	python scripts/run_eval.py --modes bare,meta --sleep 2 --out eval_bare_meta.md
	python scripts/run_eval.py --modes guard,full --sleep 2 --out eval_guard_full.md

test:
	pytest -q

lint:
	ruff check .

backup:
	python scripts/backup_db.py

restore:
	python scripts/restore_db.py "$(file)" --yes

migrate:
	python -m alembic upgrade head

migration:
	python -m alembic revision -m "$(m)"

daily:
	python scripts/daily_report.py

daily-push:
	python scripts/daily_report.py --push
