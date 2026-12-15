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

COPY requirements.txt .

# 默认不装 sentence-transformers / langfuse：
# 前者会连带拉 torch，镜像从 ~600MB 涨到 GB 级、构建十几分钟；后者是可选上报。
# 需要真向量时：docker compose build --build-arg WITH_EMBEDDING=1，并把 EMBEDDING_ENABLED 设为 true。
ARG WITH_EMBEDDING=0
RUN if [ "$WITH_EMBEDDING" = "1" ]; then \
        pip install --no-cache-dir -r requirements.txt; \
    else \
        grep -v -E '^(sentence-transformers|langfuse)' requirements.txt > /tmp/requirements.docker.txt \
        && pip install --no-cache-dir -r /tmp/requirements.docker.txt \
        && rm -f /tmp/requirements.docker.txt; \
    fi

COPY app ./app
COPY config ./config
COPY scripts ./scripts
COPY deploy ./deploy

EXPOSE 8000

# 单 worker：SSE 会话缓存、通知去重、限流计数、鉴权缓存都在进程内存里，
# 加 --workers 会导致前端丢事件、同一通知重复外发；要横向扩展需先把状态外置到 Redis。
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]