
import logging
import hashlib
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
MAX_REQUEST_BODY_BYTES = 1_048_576
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
RATE_LIMIT_WINDOW_SECONDS = 60
RATE_LIMIT_MAX_REQUESTS = 20


def is_auth_rate_limited(client_ip: str, request_path: str) -> bool:
    now = time.monotonic()
    key = f"{client_ip}:{request_path}"

    if redis_client is not None:
        redis_key = f"mediguide:rate-limit:{hashlib.sha256(key.encode()).hexdigest()}"
        try:
            count = redis_client.incr(redis_key)
            if count == 1:
                redis_client.expire(redis_key, RATE_LIMIT_WINDOW_SECONDS)
            return count > RATE_LIMIT_MAX_REQUESTS
        except RedisError:
            logger.warning("Redis rate limiter unavailable; using process-local fallback")

    events = [timestamp for timestamp in _rate_windows[key] if now - timestamp < RATE_LIMIT_WINDOW_SECONDS]
    if len(events) >= RATE_LIMIT_MAX_REQUESTS:
        return True
    events.append(now)
    _rate_windows[key] = events
    return False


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
async def limit_request_size(request: Request, call_next):
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > MAX_REQUEST_BODY_BYTES:
        return JSONResponse(
            status_code=413,
            content={"detail": "Request body exceeds the maximum allowed size."},
        )
    return await call_next(request)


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
    supplied_request_id = request.headers.get("X-Request-ID", "").strip()
    request_id = (
        supplied_request_id
        if REQUEST_ID_PATTERN.fullmatch(supplied_request_id)
        else uuid.uuid4().hex
    )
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

    forwarded = request.headers.get("X-Forwarded-For")
    client_ip = (
        forwarded.split(",", 1)[0].strip()
        if forwarded
        else request.client.host if request.client else "unknown"
    )
    if is_auth_rate_limited(client_ip, request.url.path):
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": str(RATE_LIMIT_WINDOW_SECONDS)},
            content={"detail": "Too many requests. Please try again shortly."},
        )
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
