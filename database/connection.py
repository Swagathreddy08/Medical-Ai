import os
from dotenv import load_dotenv
from pymongo import MongoClient
from pymongo.errors import PyMongoError
load_dotenv()
MONGO_URI = os.getenv("MONGODB_URL")
if not MONGO_URI:
    raise ValueError("MONGO_URI is missing from .env file")


class UnavailableCollection:
    def __getattr__(self, _name):
        def unavailable(*_args, **_kwargs):
            raise PyMongoError("MongoDB is unavailable. Check MONGODB_URL.")
        return unavailable


try:
    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
    database = client["mediguide"]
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
