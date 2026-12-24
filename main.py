
import logging

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pymongo.errors import PyMongoError

from database.connection import ensure_indexes
from routers.Prouter import path
from routers.symptom_router import path2
from routers.doctor_router import path3

logger = logging.getLogger(__name__)

app = FastAPI(
    title="MediGuide AI",
    description="AI-powered healthcare assistance backend",
    version="1.0.0"
)

app.include_router(path)
app.include_router(path2)
app.include_router(path3)
app.mount("/app", StaticFiles(directory="frontend", html=True), name="frontend")


@app.on_event("startup")
def initialize_database_indexes():
    try:
        ensure_indexes()
    except PyMongoError:
        logger.exception("Database indexes could not be initialized; database-backed routes will be unavailable")


@app.get("/")
def home():
    return {
        "application": "MediGuide AI",
        "status": "running"
    }
