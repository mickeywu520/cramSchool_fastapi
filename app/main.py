"""FastAPI application entry point."""

import asyncio
import logging

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.database import init_db
from app.seed import seed_database
from app.middleware.exception_handler import (
    app_exception_handler,
    global_exception_handler,
    http_exception_handler,
)
from app.middleware.logging_middleware import RequestLoggingMiddleware, install_access_log_hooks
from app.routers import routers
from app.services.grade_service import grade_rollover_loop
from app.utils.exceptions import AppException

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(RequestLoggingMiddleware)

app.add_exception_handler(AppException, app_exception_handler)
app.add_exception_handler(HTTPException, http_exception_handler)
app.add_exception_handler(Exception, global_exception_handler)

for router in routers:
    app.include_router(router, prefix="/api/v1")

# Serve uploaded files
upload_dir = Path(settings.UPLOAD_DIR)
upload_dir.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=str(upload_dir)), name="uploads")

# Also serve /banners and /teachers from uploads for backward compat
for static_dir in ["banners", "teachers"]:
    dir_path = upload_dir / static_dir
    dir_path.mkdir(parents=True, exist_ok=True)
    app.mount(f"/{static_dir}", StaticFiles(directory=str(dir_path)), name=static_dir)


@app.on_event("startup")
async def on_startup():
    install_access_log_hooks()
    await init_db()
    await seed_database()
    # 每年 7/1 自動升級年級（啟動即檢查，之後每小時）
    app.state.grade_rollover_task = asyncio.create_task(grade_rollover_loop())


@app.get("/api/v1/health")
async def health_check():
    return {"status": "ok", "version": settings.APP_VERSION}


@app.get("/")
async def root():
    return {
        "app": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "docs": "/docs",
    }
