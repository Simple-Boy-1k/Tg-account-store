from datetime import datetime, timezone
from bson import ObjectId
from cryptography.fernet import Fernet
from pymongo import MongoClient
from config import Config

_CLIENT = None
_CLIENT_URI = None


def get_db():
    global _CLIENT, _CLIENT_URI
    if not Config.MONGO_URI:
        raise ValueError("MONGO_URI is missing.")
    if _CLIENT is None or _CLIENT_URI != Config.MONGO_URI:
        _CLIENT = MongoClient(Config.MONGO_URI, serverSelectionTimeoutMS=8000)
        _CLIENT_URI = Config.MONGO_URI
    return _CLIENT[Config.MONGO_DB_NAME]


def get_or_create_fernet_key() -> str:
    if Config.FERNET_KEY and Config.FERNET_KEY.strip():
        return Config.FERNET_KEY.strip()
    meta = get_db()["store_meta"]
    doc = meta.find_one({"_id": "encryption_key"})
    if doc and doc.get("key"):
        return doc["key"]
    key = Fernet.generate_key().decode("utf-8")
    meta.insert_one({"_id": "encryption_key", "key": key, "created_at": datetime.now(timezone.utc)})
    return key


def is_admin(user_id: int) -> bool:
    if int(user_id) == int(Config.ADMIN_ID):
        return True
    return get_db()["admins"].find_one({"_id": int(user_id)}) is not None


def add_admin(user_id: int, added_by: int):
    get_db()["admins"].update_one(
        {"_id": int(user_id)},
        {"$set": {"_id": int(user_id), "added_by": int(added_by), "added_at": datetime.now(timezone.utc)}},
        upsert=True,
    )


def remove_admin(user_id: int):
    get_db()["admins"].delete_one({"_id": int(user_id)})


def list_admins():
    return list(get_db()["admins"].find().sort("added_at", -1))


def save_direct_account(
    phone: str, country_code: str, country: str, flag: str,
    tg_user_id: int, live_name: str, encrypted_session: str, encrypted_2fa: str = "",
) -> str:
    stock = get_db()["stock"]
    conds = [{"phone": phone}]
    if tg_user_id:
        conds.insert(0, {"tg_user_id": tg_user_id})
    existing = stock.find_one({"$or": conds})
    now = datetime.now(timezone.utc)
    fields = {
        "phone": phone, "country_code": country_code, "country": country,
        "flag": flag, "tg_user_id": tg_user_id, "live_name": live_name,
        "first_name": live_name, "category_title": country,
        "encrypted_session": encrypted_session, "encrypted_2fa": encrypted_2fa,
        "status": "available", "updated_at": now,
    }
    if existing:
        stock.update_one({"_id": existing["_id"]}, {"$set": fields})
        return str(existing["_id"])
    fields["created_at"] = now
    return str(stock.insert_one(fields).inserted_id)


def list_active_accounts():
    return list(
        get_db()["stock"]
        .find({"status": {"$nin": ["logged_out", "deleted"]}})
        .sort("created_at", -1)
    )


def get_stock_by_id(stock_id: str):
    try:
        return get_db()["stock"].find_one({"_id": ObjectId(stock_id)})
    except Exception:
        return None


def update_live_name(stock_id: str, live_name: str):
    try:
        get_db()["stock"].update_one(
            {"_id": ObjectId(stock_id)},
            {"$set": {"live_name": live_name, "first_name": live_name, "updated_at": datetime.now(timezone.utc)}},
        )
    except Exception:
        pass


def mark_account_logged_out(stock_id: str):
    try:
        get_db()["stock"].update_one(
            {"_id": ObjectId(stock_id)},
            {"$set": {"status": "logged_out", "logged_out_at": datetime.now(timezone.utc)}},
        )
    except Exception:
        pass
