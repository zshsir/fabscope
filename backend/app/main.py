"""FabScope 服务入口。

同一个进程既提供 /api 接口，也托管构建后的前端静态资源，
部署时只需要一个端口（生产前面再挂一层 Nginx）。
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .api import router
from .seed import ensure_data

STATIC_DIR = Path(__file__).resolve().parent / "webroot"


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_data()
    yield


app = FastAPI(title="FabScope API", version="1.0.0", lifespan=lifespan)

# 开发态前端跑在 5173，需要放行跨域；生产同源部署时这段不生效
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)

if STATIC_DIR.exists():
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
