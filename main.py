
import logging
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from collections import defaultdict

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError

from database.connection import client as mongo_client, ensure_indexes
from database.redis_connection import redis_client
from routers.Prouter import path
from routers.symptom_router import path2

logger = logging.getLogger(__name__)
_rate_windows: defaultdict[str, list[float]] = defaultdict(list)
ENVIRONMENT = os.getenv("ENVIRONMENT", "development").strip().lower()
CORS_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "http://localhost:8000").split(",")
    if origin.strip()
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    del app
    try:
        ensure_indexes()
    except PyMongoError:
        logger.exception("Database indexes could not be initialized; database-backed routes will be unavailable")
    yield
    if mongo_client is not None:
        mongo_client.close()
    if redis_client is not None:
        redis_client.close()


app = FastAPI(
    title="MediGuide AI",
    description="AI-powered healthcare assistance backend",
    version="2.0.0",
    docs_url="/docs" if ENVIRONMENT != "production" else None,
    redoc_url="/redoc" if ENVIRONMENT != "production" else None,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    expose_headers=["X-Request-ID"],
)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.include_router(path)
app.include_router(path2)
app.mount("/app", StaticFiles(directory="frontend", html=True), name="frontend")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
        "base-uri 'self'; frame-ancestors 'none'"
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.middleware("http")
async def request_context(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID", uuid.uuid4().hex)
    started = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    logger.info(
        "request_completed",
        extra={
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "status_code": response.status_code,
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
        },
    )
    return response


@app.middleware("http")
async def auth_rate_limit(request: Request, call_next):
    path = request.url.path
    places_search = re.fullmatch(r"/symptoms/[0-9a-fA-F]{24}/doctors", path)
    protected = request.method == "POST" and (
        path in {"/auth/login", "/auth/register", "/assistant/chat"}
        or places_search is not None
    )
    if not protected:
        return await call_next(request)

    now = time.monotonic()
    forwarded = request.headers.get("X-Forwarded-For")
    client_ip = (
        forwarded.split(",", 1)[0].strip()
        if forwarded
        else request.client.host if request.client else "unknown"
    )
    key = f"{client_ip}:{request.url.path}"
    events = [timestamp for timestamp in _rate_windows[key] if now - timestamp < 60]
    if len(events) >= 20:
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": "60"},
            content={"detail": "Too many requests. Please try again shortly."},
        )
    events.append(now)
    _rate_windows[key] = events
    return await call_next(request)


@app.get("/health/live")
def liveness():
    return {"status": "alive"}


@app.get("/health/ready")
def readiness():
    mongo_ready = False
    redis_ready = False

    if mongo_client is not None:
        try:
            mongo_client.admin.command("ping")
            mongo_ready = True
        except PyMongoError:
            logger.warning("MongoDB readiness check failed")

    if redis_client is not None:
        try:
            redis_ready = bool(redis_client.ping())
        except RedisError:
            logger.warning("Redis readiness check failed")

    status = "ready" if mongo_ready and redis_ready else "degraded"
    payload = {
        "status": status,
        "dependencies": {
            "mongodb": "ready" if mongo_ready else "unavailable",
            "redis": "ready" if redis_ready else "unavailable",
        },
    }
    if status != "ready":
        return JSONResponse(status_code=503, content=payload)
    return payload


@app.get("/")
def home():
    return RedirectResponse(url="/app/", status_code=307)
