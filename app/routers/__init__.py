"""按域拆分的 API 路由（main.py 只保留装配：lifespan/中间件/错误处理）。

拆分模式（沿用 app/gateway 的打法）：
- 共享鉴权依赖在 app/core/api_auth.py；
- 每个域一个模块：`router = APIRouter()` + 该域的请求模型 + 端点；
- main.py `include_router` 装配，路径与行为与拆分前完全一致；
- 测试继续 `from app.main import app` 使用完整应用。
"""
