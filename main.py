import os
import threading
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
import db
import api


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动/关闭钩子（替代已废弃的 @app.on_event）。"""
    db.init_db()  # 迁移失败会抛异常 → 服务启动失败（fail-fast，不带病运行）
    # 到期提醒改为发布时一次性预推钉钉待办（dueDate 到点由钉钉自动提醒），无需后台进程。
    # /api/reminders/check 保留为手动触发接口，供需要时使用。
    # 群机器人（Stream 模式）：仅当启用时建立长连接（出站连接，内网可用）
    import dingtalk_bot
    threading.Thread(target=dingtalk_bot.run_forever, daemon=True).start()
    yield
    # 关闭时无需显式清理：SQLite 连接随会话关闭，WAL 由 SQLite 自行管理。


app = FastAPI(title="教学排课管理系统", lifespan=lifespan)

# CORS 收紧：前端与 API 同源部署，默认只放行本机回环；
# 局域网多机访问时用 ALLOWED_ORIGINS 显式配置来源（逗号分隔），
# 或用 ALLOWED_ORIGIN_REGEX 放行内网网段。不再使用 allow_origins=["*"]。
_origins_env = (os.environ.get("ALLOWED_ORIGINS") or "").strip()
_origins = [o.strip() for o in _origins_env.split(",") if o.strip()] if _origins_env else [
    "http://127.0.0.1:8000", "http://localhost:8000",
]
_regex_env = (os.environ.get("ALLOWED_ORIGIN_REGEX") or "").strip() or None
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_origin_regex=_regex_env,
    # 登录态走 Authorization: Bearer 头（不是 Cookie），无需 credentials；
    # allow_origins=["*"] 与 allow_credentials=True 同时为真是无效组合（浏览器会拒绝响应）。
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api.router)
app.mount("/", StaticFiles(directory="static", html=True), name="static")
