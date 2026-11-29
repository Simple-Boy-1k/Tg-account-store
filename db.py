import base64
import hashlib
import os
import threading
import time
from bson import ObjectId
from pymongo import MongoClient
from config import Config

_LOCK = threading.Lock()
_MONGO_CLIENT = None
_DB = None

# Fallback in-memory stores agar MONGO_URI set na ho
_MEM_USERS = {}
_MEM_STOCK = {}
_MEM_ORDERS = []
_MEM_UTRS = {}
_MEM_USED_UTRS = set()
_MEM_META = {}


def get_db():
    global _MONGO_CLIENT, _DB
    if _DB is not None:
        return _DB

    uri = str(getattr(Config, "MONGO_URI", "") or os.environ.get("MONGO_URI", "")).strip()
    db_name = str(
        getattr(Config, "MONGO_DB_NAME", "")
        or getattr(Config, "MONGO_DB", "")
        or os.environ.get("MONGO_DB_NAME", "")
        or os.environ.get("MONGO_DB", "account_store")
    ).strip()

    if not uri:
        return None

    with _LOCK:
        if _DB is None:
            _MONGO_CLIENT = MongoClient(uri, serverSelectionTimeoutMS=8000)
            _DB = _MONGO_CLIENT[db_name]
    return _DB


def get_or_create_fernet_key() -> bytes:
    """Fernet encryption ke liye 32-byte urlsafe base64 key banata ya return karta hai."""
    raw_key = str(
        getattr(Config, "ENCRYPTION_KEY", "")
        or os.environ.get("ENCRYPTION_KEY", "")
        or ""
    ).strip()

    if raw_key:
        try:
            key_bytes = raw_key.encode("utf-8")
            decoded = base64.urlsafe_b64decode(key_bytes)
            if len(decoded) == 32:
                return key_bytes
        except Exception:
            pass

    db = get_db()
    if db is not None:
        try:
            doc = db["meta"].find_one({"_id": "fernet_key"})
            if doc and doc.get("key"):
                return str(doc["key"]).encode("utf-8")
        except Exception:
            pass

    if "fernet_key" in _MEM_META:
        return str(_MEM_META["fernet_key"]).encode("utf-8")

    seed_source = (
        raw_key
        or str(getattr(Config, "BOT_TOKEN", "") or "")
        or str(getattr(Config, "MONGO_URI", "") or "")
        or "default_account_store_seed"
    )
    digest = hashlib.sha256(seed_source.encode("utf-8")).digest()
    generated_key = base64.urlsafe_b64encode(digest)

    if db is not None:
        try:
            db["meta"].update_one(
                {"_id": "fernet_key"},
                {"$set": {"key": generated_key.decode("utf-8")}},
                upsert=True,
            )
        except Exception:
            pass
    _MEM_META["fernet_key"] = generated_key.decode("utf-8")
    return generated_key


def _to_object_id(val):
    if isinstance(val, ObjectId):
        return val
    try:
        return ObjectId(str(val))
    except Exception:
        return None


def get_or_create_user(user_id: int, name: str = "User") -> dict:
    uid = int(user_id)
    clean_name = str(name or "User").strip() or "User"
    db = get_db()

    if db is not None:
        existing = db["users"].find_one({"user_id": uid})
        if existing:
            if name and existing.get("name") != clean_name:
                db["users"].update_one({"user_id": uid}, {"$set": {"name": clean_name}})
                existing["name"] = clean_name
            return existing
        doc = {
            "user_id": uid,
            "name": clean_name,
            "balance": 0.0,
            "created_at": int(time.time()),
        }
        db["users"].insert_one(doc)
        return doc

    with _LOCK:
        if uid not in _MEM_USERS:
            _MEM_USERS[uid] = {
                "user_id": uid,
                "name": clean_name,
                "balance": 0.0,
                "created_at": int(time.time()),
            }
        elif name:
            _MEM_USERS[uid]["name"] = clean_name
        return dict(_MEM_USERS[uid])


def add_balance(user_id: int, amount: float) -> float:
    uid = int(user_id)
    amt = round(float(amount), 2)
    if amt <= 0:
        u = get_or_create_user(uid)
        return float(u.get("balance", 0.0))

    get_or_create_user(uid)
    db = get_db()
    if db is not None:
        res = db["users"].find_one_and_update(
            {"user_id": uid},
            {"$inc": {"balance": amt}},
            return_document=True,
        )
        return round(float((res or {}).get("balance", 0.0)), 2)

    with _LOCK:
        cur = float(_MEM_USERS[uid].get("balance", 0.0))
        _MEM_USERS[uid]["balance"] = round(cur + amt, 2)
        return float(_MEM_USERS[uid]["balance"])


def deduct_balance(user_id: int, amount: float) -> bool:
    uid = int(user_id)
    amt = round(float(amount), 2)
    if amt <= 0:
        return True

    get_or_create_user(uid)
    db = get_db()
    if db is not None:
        res = db["users"].find_one_and_update(
            {"user_id": uid, "balance": {"$gte": amt - 1e-9}},
            {"$inc": {"balance": -amt}},
            return_document=True,
        )
        return res is not None

    with _LOCK:
        cur = float(_MEM_USERS[uid].get("balance", 0.0))
        if cur + 1e-9 < amt:
            return False
        _MEM_USERS[uid]["balance"] = round(max(0.0, cur - amt), 2)
        return True


def add_stock_item(
    country: str,
    category_title: str,
    price: float,
    phone: str,
    tg_user_id: int,
    encrypted_session: str,
    encrypted_2fa: str = "",
) -> str:
    doc = {
        "country": str(country or "🌐"),
        "category_title": str(category_title or "Account").strip(),
        "price": round(float(price), 2),
        "phone": str(phone or "").strip(),
        "tg_user_id": int(tg_user_id or 0),
        "encrypted_session": str(encrypted_session or ""),
        "encrypted_2fa": str(encrypted_2fa or ""),
        "status": "available",
        "buyer_id": None,
        "created_at": int(time.time()),
    }
    db = get_db()
    if db is not None:
        ins = db["stock"].insert_one(doc)
        return str(ins.inserted_id)

    sid = f"STK{int(time.time() * 1000)}"
    doc["_id"] = sid
    with _LOCK:
        _MEM_STOCK[sid] = doc
    return sid


def list_available_stock() -> list[dict]:
    db = get_db()
    if db is not None:
        return list(db["stock"].find({"status": "available"}).sort("_id", 1))

    with _LOCK:
        return [dict(v) for v in _MEM_STOCK.values() if v.get("status") == "available"]


def get_stock_by_id(stock_id: str) -> dict | None:
    sid_str = str(stock_id or "").strip()
    db = get_db()
    if db is not None:
        oid = _to_object_id(sid_str)
        if oid is not None:
            doc = db["stock"].find_one({"_id": oid})
            if doc:
                return doc
        return db["stock"].find_one({"_id": sid_str})

    with _LOCK:
        doc = _MEM_STOCK.get(sid_str)
        return dict(doc) if doc else None


def set_stock_item_price(stock_id: str, new_price: float) -> bool:
    sid_str = str(stock_id or "").strip()
    p_val = round(float(new_price), 2)
    db = get_db()
    if db is not None:
        oid = _to_object_id(sid_str)
        query = {"_id": oid} if oid is not None else {"_id": sid_str}
        res = db["stock"].update_one(query, {"$set": {"price": p_val}})
        return res.matched_count > 0

    with _LOCK:
        if sid_str in _MEM_STOCK:
            _MEM_STOCK[sid_str]["price"] = p_val
            return True
        return False


def claim_specific_account(stock_id: str, buyer_id: int) -> dict | None:
    sid_str = str(stock_id or "").strip()
    uid = int(buyer_id)
    db = get_db()
    if db is not None:
        oid = _to_object_id(sid_str)
        query = (
            {"_id": oid, "status": "available"}
            if oid is not None
            else {"_id": sid_str, "status": "available"}
        )
        return db["stock"].find_one_and_update(
            query,
            {"$set": {"status": "sold", "buyer_id": uid, "sold_at": int(time.time())}},
            return_document=True,
        )

    with _LOCK:
        doc = _MEM_STOCK.get(sid_str)
        if not doc or doc.get("status") != "available":
            return None
        doc["status"] = "sold"
        doc["buyer_id"] = uid
        doc["sold_at"] = int(time.time())
        return dict(doc)


def create_order_record(user_id: int, stock_doc: dict) -> str:
    order_doc = {
        "user_id": int(user_id),
        "stock_id": str(stock_doc.get("_id", "")),
        "phone": str(stock_doc.get("phone", "")),
        "country": str(stock_doc.get("country", "")),
        "category_title": str(stock_doc.get("category_title", "")),
        "price": round(float(stock_doc.get("price", 0.0)), 2),
        "created_at": int(time.time()),
    }
    db = get_db()
    if db is not None:
        ins = db["orders"].insert_one(order_doc)
        return str(ins.inserted_id)[-6:].upper()

    oid = f"ORD{len(_MEM_ORDERS) + 1:04d}"
    order_doc["_id"] = oid
    with _LOCK:
        _MEM_ORDERS.append(order_doc)
    return oid


def list_user_orders(user_id: int) -> list[dict]:
    uid = int(user_id)
    db = get_db()
    if db is not None:
        return list(db["orders"].find({"user_id": uid}).sort("_id", -1))

    with _LOCK:
        return [dict(o) for o in reversed(_MEM_ORDERS) if int(o.get("user_id", 0)) == uid]


def lock_and_submit_utr(user_id: int, utr: str, amount: float, upi_id: str) -> tuple[str, str]:
    clean_utr = str(utr or "").strip()
    uid = int(user_id)
    amt = round(float(amount), 2)
    db = get_db()

    if db is not None:
        existing = db["utr_requests"].find_one({"utr": clean_utr})
        if existing:
            return str(existing["_id"]), "duplicate"
        doc = {
            "user_id": uid,
            "utr": clean_utr,
            "amount": amt,
            "upi_id": str(upi_id or ""),
            "status": "pending",
            "created_at": int(time.time()),
        }
        ins = db["utr_requests"].insert_one(doc)
        return str(ins.inserted_id), "ok"

    with _LOCK:
        if clean_utr in _MEM_USED_UTRS:
            return "", "duplicate"
        _MEM_USED_UTRS.add(clean_utr)
        uid_str = f"UTR{int(time.time() * 1000)}"
        _MEM_UTRS[uid_str] = {
            "_id": uid_str,
            "user_id": uid,
            "utr": clean_utr,
            "amount": amt,
            "upi_id": str(upi_id or ""),
            "status": "pending",
            "created_at": int(time.time()),
        }
        return uid_str, "ok"


def get_utr_by_id(utr_id: str) -> dict | None:
    uid_str = str(utr_id or "").strip()
    db = get_db()
    if db is not None:
        oid = _to_object_id(uid_str)
        if oid is not None:
            doc = db["utr_requests"].find_one({"_id": oid})
            if doc:
                return doc
        return db["utr_requests"].find_one({"_id": uid_str})

    with _LOCK:
        doc = _MEM_UTRS.get(uid_str)
        return dict(doc) if doc else None


def set_utr_status(utr_id: str, status: str) -> bool:
    uid_str = str(utr_id or "").strip()
    st_val = str(status or "").strip()
    db = get_db()
    if db is not None:
        oid = _to_object_id(uid_str)
        query = {"_id": oid} if oid is not None else {"_id": uid_str}
        res = db["utr_requests"].update_one(query, {"$set": {"status": st_val}})
        return res.matched_count > 0

    with _LOCK:
        if uid_str in _MEM_UTRS:
            _MEM_UTRS[uid_str]["status"] = st_val
            return True
        return False


def release_utr_lock(utr: str):
    clean_utr = str(utr or "").strip()
    if not clean_utr:
        return
    db = get_db()
    if db is not None:
        try:
            db["utr_requests"].delete_one({"utr": clean_utr, "status": "declined"})
        except Exception:
            pass
    with _LOCK:
        _MEM_USED_UTRS.discard(clean_utr)
