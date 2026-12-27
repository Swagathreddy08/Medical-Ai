import os
import threading
from dotenv import load_dotenv
from pymongo import MongoClient
from pymongo.errors import PyMongoError
load_dotenv()
MONGO_URI = os.getenv("MONGODB_URL")
DATABASE_NAME = os.getenv("DATABASE_NAME", "mediguide")


class UnavailableCollection:
    def __getattr__(self, _name):
        def unavailable(*_args, **_kwargs):
            raise PyMongoError("MongoDB is unavailable. Check MONGODB_URL.")
        return unavailable


try:
    if not MONGO_URI:
        raise PyMongoError("MONGO_URI is missing from .env file")
    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
    database = client[DATABASE_NAME]
    patients_collection = database["patients"]
    symptoms_collection = database["symptoms"]
    doctors_collection = database["doctors"]
    sessions_collection = database["sessions"]
except PyMongoError:
    client = None
    database = None
    patients_collection = UnavailableCollection()
    symptoms_collection = UnavailableCollection()
    doctors_collection = UnavailableCollection()
    sessions_collection = UnavailableCollection()

_indexes_initialized = False
_indexes_lock = threading.Lock()

def ensure_indexes() -> None:
    global _indexes_initialized
    if _indexes_initialized:
        return

    with _indexes_lock:
        if _indexes_initialized:
            return
        patients_collection.create_index("phone", unique=True)
        sessions_collection.create_index("token", unique=True)
        sessions_collection.create_index("patient_id")
        sessions_collection.create_index("expires_at", expireAfterSeconds=0)
        symptoms_collection.create_index(
            "queue_job_id",
            unique=True,
            sparse=True,
        )
        symptoms_collection.create_index(
            [("patient_id", 1), ("created_at", -1)],
        )
        _indexes_initialized = True
