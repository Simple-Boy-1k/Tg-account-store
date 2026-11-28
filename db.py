from datetime import datetime, timezone
from bson import ObjectId
from cryptography.fernet import Fernet
from pymongo import MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError
from config import Config


def get_db():
    if not Config.MONGO_URI:
        raise ValueError("MONGO_URI is missing in environment variables.")
    client = MongoClient(Config.MONGO_URI, serverSelectionTimeoutMS=8000)
    db = client[Config.MONGO_DB_NAME]
    # Ensure UTR can never be reused twice
    try:
        db["used_utrs"].create_index("utr", unique=True)
    except Exception:
        pass
    return db


def get_or_create_fernet_key() -> str:
    if Config.FERNET_KEY and Config.FERNET_KEY.strip():
        return Config.FERNET_KEY.strip()

    meta = get_db()["store_meta"]
    doc = meta.find_one({"_id": "encryption_key"})
    if doc and doc.get("key"):
        return doc["key"]

    key = Fernet.generate_key().decode("utf-8")
    meta.insert_one(
        {
            "_id": "encryption_key",
            "key": key,
            "created_at": datetime.now(timezone.utc),
        }
    )
    return key


def get_or_create_user(user_id: int, name: str = "User") -> dict:
    users = get_db()["users"]
    doc = users.find_one({"_id": user_id})
    if not doc:
        doc = {
            "_id": user_id,
            "name": name,
            "balance": 0.0,
            "lang": "en",
            "created_at": datetime.now(timezone.utc),
        }
        users.insert_one(doc)
    return doc


def add_balance(user_id: int, amount: float):
    users = get_db()["users"]
    users.update_one({"_id": user_id}, {"$inc": {"balance": float(amount)}})


def deduct_balance(user_id: int, amount: float) -> bool:
    users = get_db()["users"]
    res = users.update_one(
        {"_id": user_id, "balance": {"$gte": float(amount)}},
        {"$inc": {"balance": -float(amount)}},
    )
    return res.modified_count == 1


def add_stock_item(
    country: str,
    category_title: str,
    price: float,
    phone: str,
    tg_user_id: int,
    encrypted_session: str,
    encrypted_2fa: str = "",
) -> str:
    stock = get_db()["stock"]
    doc = {
        "country": country.strip(),
        "category_title": category_title.strip(),
        "price": float(price),
        "phone": phone,
        "tg_user_id": tg_user_id,
        "encrypted_session": encrypted_session,
        "encrypted_2fa": encrypted_2fa,
        "status": "available",
        "created_at": datetime.now(timezone.utc),
    }
    return str(stock.insert_one(doc).inserted_id)


def list_available_stock(limit: int = 30):
    stock = get_db()["stock"]
    return list(stock.find({"status": "available"}).sort("created_at", -1).limit(limit))


def set_stock_item_price(stock_id: str, new_price: float) -> bool:
    stock = get_db()["stock"]
    try:
        res = stock.update_one(
            {"_id": ObjectId(stock_id)},
            {"$set": {"price": float(new_price)}},
        )
        return res.modified_count == 1 or res.matched_count == 1
    except Exception:
        return False


def claim_specific_account(stock_id: str, buyer_id: int):
    stock = get_db()["stock"]
    try:
        return stock.find_one_and_update(
            {"_id": ObjectId(stock_id), "status": "available"},
            {
                "$set": {
                    "status": "sold",
                    "buyer_id": buyer_id,
                    "sold_at": datetime.now(timezone.utc),
                }
            },
            return_document=ReturnDocument.AFTER,
        )
    except Exception:
        return None


def create_order_record(buyer_id: int, account_doc: dict) -> str:
    orders = get_db()["orders"]
    order = {
        "buyer_id": buyer_id,
        "stock_id": str(account_doc["_id"]),
        "country": account_doc["country"],
        "category_title": account_doc["category_title"],
        "price": float(account_doc["price"]),
        "phone": account_doc["phone"],
        "created_at": datetime.now(timezone.utc),
    }
    return str(orders.insert_one(order).inserted_id)


def list_user_orders(buyer_id: int):
    orders = get_db()["orders"]
    return list(orders.find({"buyer_id": buyer_id}).sort("created_at", -1).limit(20))


def get_stock_by_id(stock_id: str):
    stock = get_db()["stock"]
    try:
        return stock.find_one({"_id": ObjectId(stock_id)})
    except Exception:
        return None


def lock_and_submit_utr(user_id: int, utr: str, amount: float, upi_id: str):
    """
    Atomically claims/locks the UTR so it can only ever be submitted once.
    Returns (utr_id, status_code) where status_code is 'ok' or 'used'.
    """
    db = get_db()
    used_utrs = db["used_utrs"]
    utrs = db["utr_requests"]

    try:
        used_utrs.insert_one(
            {
                "utr": utr,
                "user_id": user_id,
                "amount": float(amount),
                "upi_id": upi_id,
                "locked_at": datetime.now(timezone.utc),
            }
        )
    except DuplicateKeyError:
        return None, "used"

    doc = {
        "user_id": user_id,
        "utr": utr,
        "amount": float(amount),
        "upi_id": upi_id,
        "status": "pending",
        "created_at": datetime.now(timezone.utc),
    }
    return str(utrs.insert_one(doc).inserted_id), "ok"


def release_utr_lock(utr: str):
    if not utr:
        return
    get_db()["used_utrs"].delete_one({"utr": utr})


def get_utr_by_id(utr_id: str):
    utrs = get_db()["utr_requests"]
    try:
        return utrs.find_one({"_id": ObjectId(utr_id)})
    except Exception:
        return None


def set_utr_status(utr_id: str, status: str):
    utrs = get_db()["utr_requests"]
    utrs.update_one(
        {"_id": ObjectId(utr_id)},
        {"$set": {"status": status, "updated_at": datetime.now(timezone.utc)}},
    )
