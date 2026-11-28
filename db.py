from datetime import datetime, timezone
from bson import ObjectId
from cryptography.fernet import Fernet
from pymongo import MongoClient
from config import Config


def get_db():
    if not Config.MONGO_URI:
        raise ValueError("MONGO_URI is missing in environment variables.")
    client = MongoClient(Config.MONGO_URI, serverSelectionTimeoutMS=8000)
    return client[Config.MONGO_DB_NAME]


def get_accounts_collection():
    return get_db()["accounts"]


def get_or_create_fernet_key() -> str:
    if Config.FERNET_KEY and Config.FERNET_KEY.strip():
        return Config.FERNET_KEY.strip()

    meta_col = get_db()["vault_meta"]
    doc = meta_col.find_one({"_id": "encryption_key"})
    if doc and doc.get("key"):
        return doc["key"]

    new_key = Fernet.generate_key().decode("utf-8")
    meta_col.insert_one(
        {
            "_id": "encryption_key",
            "key": new_key,
            "created_at": datetime.now(timezone.utc),
        }
    )
    return new_key


def save_account_doc(
    phone: str,
    tg_user_id: int,
    first_name: str,
    encrypted_session: str,
    encrypted_2fa: str = "",
) -> str:
    col = get_accounts_collection()
    existing = col.find_one({"tg_user_id": tg_user_id})
    doc = {
        "phone": phone,
        "tg_user_id": tg_user_id,
        "first_name": first_name or "Account",
        "encrypted_session": encrypted_session,
        "encrypted_2fa": encrypted_2fa,
        "status": "available",
        "updated_at": datetime.now(timezone.utc),
    }
    if existing:
        col.update_one({"_id": existing["_id"]}, {"$set": doc})
        return str(existing["_id"])

    doc["created_at"] = datetime.now(timezone.utc)
    res = col.insert_one(doc)
    return str(res.inserted_id)


def list_accounts():
    col = get_accounts_collection()
    return list(col.find({}).sort("created_at", -1))


def get_account_by_id(acc_id: str):
    col = get_accounts_collection()
    try:
        return col.find_one({"_id": ObjectId(acc_id)})
    except Exception:
        return None


def set_account_status(acc_id: str, status: str):
    col = get_accounts_collection()
    col.update_one(
        {"_id": ObjectId(acc_id)},
        {"$set": {"status": status, "updated_at": datetime.now(timezone.utc)}},
    )


def delete_account_by_id(acc_id: str):
    col = get_accounts_collection()
    col.delete_one({"_id": ObjectId(acc_id)})
