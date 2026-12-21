
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from routers.Prouter import path
from routers.symptom_router import path2
from routers.doctor_router import path3

app = FastAPI(
    title="MediGuide AI",
    description="AI-powered healthcare assistance backend",
    version="1.0.0"
)

app.include_router(path)
app.include_router(path2)
app.include_router(path3)
app.mount("/app", StaticFiles(directory="frontend", html=True), name="frontend")

@app.get("/")
def home():
    return {
        "application": "MediGuide AI",
        "status": "running"
    }
