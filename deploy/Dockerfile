FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Shanghai

WORKDIR /app

# build-essential 供少数依赖编译；curl 用于健康检查与容器内排查
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential curl tzdata \
    && rm -rf /var/lib/apt/lists/*

# glob 写法：锁文件存在时一并带入构建上下文（不存在也能成功）
COPY requirements*.txt ./

# 可复现构建：默认装宽松版本清单（requirements.txt）；生产建议先 `make lock`
# 生成 requirements.lock.txt，再 --build-arg REQUIREMENTS_FILE=requirements.lock.txt
# 把依赖钉死到已验证版本（锁文件在 Linux 上生成/验证过再启用）。
ARG REQUIREMENTS_FILE=requirements.txt

# 默认不装 sentence-transformers / langfuse：
# 前者会连带拉 torch，镜像从 ~600MB 涨到 GB 级、构建十几分钟；后者是可选上报。
# 需要真向量时：docker compose build --build-arg WITH_EMBEDDING=1，并把 EMBEDDING_ENABLED 设为 true。
ARG WITH_EMBEDDING=0
RUN if [ "$WITH_EMBEDDING" = "1" ]; then \
        pip install --no-cache-dir -r "$REQUIREMENTS_FILE"; \
    else \
        grep -v -E '^(sentence-transformers|langfuse)' "$REQUIREMENTS_FILE" > /tmp/requirements.docker.txt \
        && pip install --no-cache-dir -r /tmp/requirements.docker.txt \
        && rm -f /tmp/requirements.docker.txt; \
    fi

COPY app ./app
COPY config ./config
COPY scripts ./scripts
COPY deploy ./deploy

# 非 root 运行：容器内进程无权直接改写系统目录，降低被攻破后的影响面
RUN useradd --create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/logs /app/config /app/app/skills/library \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

# 默认单 worker；compose 已接好 Redis（限流/锁定/验证码/去重/并发槽位/流式会话
# 全部共享），需要横向扩展时由 compose 的 WEB_WORKERS 覆盖 --workers 参数。
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]