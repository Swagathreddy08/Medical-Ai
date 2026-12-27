
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError

from database.connection import client as mongo_client, ensure_indexes
from database.redis_connection import redis_client
from routers.Prouter import path
from routers.symptom_router import path2
from routers.doctor_router import path3

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    del app
    try:
        ensure_indexes()
    except PyMongoError:
        logger.exception("Database indexes could not be initialized; database-backed routes will be unavailable")
    yield


app = FastAPI(
    title="MediGuide AI",
    description="AI-powered healthcare assistance backend",
    version="2.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

app.include_router(path)
app.include_router(path2)
app.include_router(path3)
app.mount("/app", StaticFiles(directory="frontend", html=True), name="frontend")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    return response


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
    return {
        "application": "MediGuide AI",
        "status": "running"
    }
