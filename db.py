from datetime import datetime, timezone
from bson import ObjectId
from cryptography.fernet import Fernet
from pymongo import MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError
from config import Config

_CLIENT = None
_CLIENT_URI = None


def get_db():
    global _CLIENT, _CLIENT_URI
    if not Config.MONGO_URI:
        raise ValueError("MONGO_URI is missing in environment variables.")
    if _CLIENT is None or _CLIENT_URI != Config.MONGO_URI:
        _CLIENT = MongoClient(Config.MONGO_URI, serverSelectionTimeoutMS=8000)
        _CLIENT_URI = Config.MONGO_URI
        try:
            _CLIENT[Config.MONGO_DB_NAME]["used_utrs"].create_index("utr", unique=True)
        except Exception:
            pass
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


def get_or_create_user(user_id: int, name: str = "User") -> dict:
    users = get_db()["users"]
    doc = users.find_one({"_id": user_id})
    if not doc:
        doc = {"_id": user_id, "name": name, "balance": 0.0, "created_at": datetime.now(timezone.utc)}
        users.insert_one(doc)
    return doc


def add_balance(user_id: int, amount: float):
    get_db()["users"].update_one({"_id": user_id}, {"$inc": {"balance": float(amount)}})


def deduct_balance(user_id: int, amount: float) -> bool:
    res = get_db()["users"].update_one(
        {"_id": user_id, "balance": {"$gte": float(amount)}},
        {"$inc": {"balance": -float(amount)}},
    )
    return res.modified_count == 1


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
    fields["price"] = 0.0
    fields["access_users"] = []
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


def set_stock_item_price(stock_id: str, new_price: float) -> bool:
    try:
        res = get_db()["stock"].update_one(
            {"_id": ObjectId(stock_id)},
            {"$set": {"price": float(new_price), "updated_at": datetime.now(timezone.utc)}},
        )
        return res.matched_count == 1
    except Exception:
        return False


def grant_account_access(stock_id: str, user_id: int):
    try:
        get_db()["stock"].update_one(
            {"_id": ObjectId(stock_id)},
            {
                "$addToSet": {"access_users": int(user_id)},
                "$set": {"last_used_by": int(user_id), "last_used_at": datetime.now(timezone.utc)},
            },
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


def create_order_record(buyer_id: int, acc: dict, live_name: str) -> str:
    orders = get_db()["orders"]
    existing = orders.find_one({"buyer_id": int(buyer_id), "stock_id": str(acc["_id"])})
    if existing:
        return str(existing["_id"])
    doc = {
        "buyer_id": int(buyer_id), "stock_id": str(acc["_id"]),
        "country": acc.get("country", "Global"), "live_name": live_name,
        "price": float(acc.get("price", 0.0)), "phone": acc.get("phone", ""),
        "created_at": datetime.now(timezone.utc),
    }
    return str(orders.insert_one(doc).inserted_id)


def list_user_orders(buyer_id: int):
    return list(get_db()["orders"].find({"buyer_id": int(buyer_id)}).sort("created_at", -1).limit(20))


def lock_and_submit_utr(user_id: int, utr: str, amount: float, upi_id: str):
    db = get_db()
    try:
        db["used_utrs"].insert_one(
            {"utr": utr, "user_id": user_id, "amount": float(amount), "upi_id": upi_id, "locked_at": datetime.now(timezone.utc)}
        )
    except DuplicateKeyError:
        return None, "used"
    doc = {"user_id": user_id, "utr": utr, "amount": float(amount), "upi_id": upi_id, "status": "pending", "created_at": datetime.now(timezone.utc)}
    return str(db["utr_requests"].insert_one(doc).inserted_id), "ok"


def release_utr_lock(utr: str):
    if utr:
        get_db()["used_utrs"].delete_one({"utr": utr})


def get_utr_by_id(utr_id: str):
    try:
        return get_db()["utr_requests"].find_one({"_id": ObjectId(utr_id)})
    except Exception:
        return None


def set_utr_status(utr_id: str, status: str):
    try:
        get_db()["utr_requests"].update_one(
            {"_id": ObjectId(utr_id)}, {"$set": {"status": status, "updated_at": datetime.now(timezone.utc)}}
        )
    except Exception:
        pass
