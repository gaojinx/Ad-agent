#!/usr/bin/env bash
# 后端代码热同步进 docker 体验栈：docker cp + restart，约 10 秒生效，零镜像构建。
#
# 用法（Git Bash / Linux）：
#   bash scripts/sync_docker.sh
#
# 适用：只改了 app/ 或 scripts/ 下的代码，且镜像基座（requirements.txt、Dockerfile）
#       没变——改依赖请走正常重建：docker compose up -d --build ad-agent
#
# 注意：
#   1. 同步的是【当前工作树】内容（含未提交改动）——确认工作树处于可用状态再同步；
#   2. cp 进容器的改动不进镜像，容器被重建（up -d --build / force-recreate）后会丢失，
#      重建后重跑本脚本即可；
#   3. app/skills 不在同步范围：容器内 /app/app/skills/library 是数据卷（运行时技能库），
#      不能被仓库里的默认技能覆盖；
#   4. alembic/config 也不同步：迁移要走正式流程，config 是运行时数据卷；
#   5. health 检查走 127.0.0.1:8001（本机端口 override 的约定，见 deploy/docker-compose.override.yml）。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"

C=$(docker ps -q --filter "name=ad-agent-ad-agent-1" | head -1)
if [ -z "$C" ]; then
  echo "错误：ad-agent 容器未运行。先 docker start ad-agent-mysql-1 ad-agent-ad-agent-1 ad-agent-frontend-1"
  exit 1
fi

echo "同步 app/ scripts/ -> 容器 $C ..."
# tar 打包（带排除）走 stdin，docker cp - 解进容器
tar -C "$ROOT" \
  --exclude='app/skills' \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='.pytest_cache' \
  -cf - app scripts | docker cp - "$C":/app/

echo "重启容器加载新代码 ..."
docker restart "$C" >/dev/null

for i in $(seq 1 15); do
  if curl -sf http://127.0.0.1:8001/health >/dev/null 2>&1; then
    echo "OK：新代码已生效（约 $((i * 2)) 秒）"
    exit 0
  fi
  sleep 2
done

echo "警告：重启后 /health 30 秒内未通过，排查：docker logs ad-agent-ad-agent-1 --tail 30"
exit 1
