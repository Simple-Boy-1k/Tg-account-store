import os
import re
from datetime import datetime, timezone
from bson import ObjectId
from cryptography.fernet import Fernet
from pymongo import MongoClient
from config import Config

_CLIENT = None
_CLIENT_URI = None
_S_KEYS = (
    "encrypted_session", "enc_session", "session_string",
    "session_str", "string_session", "session", "pyro_session",
)


def get_db():
    global _CLIENT, _CLIENT_URI
    if not Config.MONGO_URI:
        raise ValueError("MONGO_URI is missing.")
    if _CLIENT is None or _CLIENT_URI != Config.MONGO_URI:
        _CLIENT = MongoClient(Config.MONGO_URI, serverSelectionTimeoutMS=8000)
        _CLIENT_URI = Config.MONGO_URI
    return _CLIENT[Config.MONGO_DB_NAME]


def get_or_create_fernet_key() -> str:
    if (getattr(Config, "FERNET_KEY", None) or os.getenv("FERNET_KEY") or "") and (getattr(Config, "FERNET_KEY", None) or os.getenv("FERNET_KEY") or "").strip():
        return (getattr(Config, "FERNET_KEY", None) or os.getenv("FERNET_KEY") or "").strip()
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


def _phone_digits(doc: dict) -> str:
    for k in ("phone", "phone_number", "number", "mobile", "tel"):
        v = doc.get(k)
        if v:
            d = re.sub(r"\D", "", str(v))
            if len(d) >= 7:
                return d
    return ""


def _has_session(doc: dict) -> bool:
    for k in _S_KEYS:
        v = doc.get(k)
        if isinstance(v, (bytes, bytearray)) and len(v) > 50:
            return True
        if isinstance(v, str) and len(v.strip()) > 50:
            return True
    return False


def _ts(doc: dict) -> float:
    for k in ("updated_at", "created_at"):
        v = doc.get(k)
        if hasattr(v, "timestamp"):
            return v.timestamp()
    return 0.0


def _pick_unique_and_dups(docs: list) -> tuple[list, list]:
    ranked = sorted(docs, key=lambda d: (1 if _has_session(d) else 0, _ts(d)), reverse=True)
    kept, dups = [], []
    seen_p, seen_u = set(), set()
    for d in ranked:
        pd = _phone_digits(d)
        uid_s = str(d.get("tg_user_id") or "").strip()
        if (pd and pd in seen_p) or (uid_s and uid_s in seen_u):
            dups.append(d)
            continue
        if pd:
            seen_p.add(pd)
        if uid_s:
            seen_u.add(uid_s)
        kept.append(d)
    return kept, dups


def save_direct_account(
    phone: str, country_code: str, country: str, flag: str,
    tg_user_id: int, live_name: str, encrypted_session: str, encrypted_2fa: str = "",
) -> str:
    stock = get_db()["stock"]
    digits = re.sub(r"\D", "", phone or "")
    uid_s = str(tg_user_id or "").strip()
    matches = []
    for d in stock.find({"status": {"$nin": ["deleted"]}}):
        if (uid_s and str(d.get("tg_user_id") or "").strip() == uid_s) or (digits and _phone_digits(d) == digits):
            matches.append(d)
    matches.sort(key=_ts, reverse=True)
    now = datetime.now(timezone.utc)
    fields = {
        "phone": phone, "country_code": country_code, "country": country,
        "flag": flag, "tg_user_id": tg_user_id, "live_name": live_name,
        "first_name": live_name, "category_title": country,
        "encrypted_session": encrypted_session, "encrypted_2fa": encrypted_2fa,
        "status": "available", "updated_at": now,
    }
    if matches:
        keep_id = matches[0]["_id"]
        stock.update_one({"_id": keep_id}, {"$set": fields})
        for extra in matches[1:]:
            stock.update_one({"_id": extra["_id"]}, {"$set": {"status": "duplicate", "updated_at": now}})
        return str(keep_id)
    fields["created_at"] = now
    return str(stock.insert_one(fields).inserted_id)


def list_active_accounts():
    stock = get_db()["stock"]
    lo_p, lo_u = set(), set()
    for d in stock.find({"status": "logged_out"}, {"phone": 1, "phone_number": 1, "number": 1, "tg_user_id": 1}):
        pd = _phone_digits(d)
        u = str(d.get("tg_user_id") or "").strip()
        if pd:
            lo_p.add(pd)
        if u:
            lo_u.add(u)
    raw_docs = list(stock.find({"status": {"$nin": ["logged_out", "deleted"]}}))
    docs = []
    for d in raw_docs:
        if d.get("status") == "duplicate":
            pd = _phone_digits(d)
            u = str(d.get("tg_user_id") or "").strip()
            if (pd and pd in lo_p) or (u and u in lo_u):
                continue
        docs.append(d)
    p_cnt, u_cnt = {}, {}
    for d in docs:
        pd = _phone_digits(d)
        u = str(d.get("tg_user_id") or "").strip()
        if pd:
            p_cnt[pd] = p_cnt.get(pd, 0) + 1
        if u:
            u_cnt[u] = u_cnt.get(u, 0) + 1
    from helpers import inspect_session
    def _rank(d):
        pd = _phone_digits(d)
        u = str(d.get("tg_user_id") or "").strip()
        is_dup = (pd and p_cnt.get(pd, 0) > 1) or (u and u_cnt.get(u, 0) > 1)
        has_s = 1 if _has_session(d) else 0
        ok_s = (1 if inspect_session(d)[0] else 0) if (is_dup and has_s) else has_s
        return (ok_s, has_s, _ts(d))
    kept, seen_p, seen_u = [], set(), set()
    for d in sorted(docs, key=_rank, reverse=True):
        pd = _phone_digits(d)
        u = str(d.get("tg_user_id") or "").strip()
        if (pd and pd in seen_p) or (u and u in seen_u):
            continue
        if pd:
            seen_p.add(pd)
        if u:
            seen_u.add(u)
        kept.append(d)
    kept.sort(key=_ts, reverse=True)
    return kept


def dedupe_stock_db() -> tuple[int, int]:
    stock = get_db()["stock"]
    docs = list(stock.find({"status": {"$nin": ["logged_out", "deleted", "duplicate"]}}))
    kept, dups = _pick_unique_and_dups(docs)
    now = datetime.now(timezone.utc)
    for d in dups:
        stock.update_one({"_id": d["_id"]}, {"$set": {"status": "duplicate", "updated_at": now}})
    return len(kept), len(dups)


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
        stock = get_db()["stock"]
        target = stock.find_one({"_id": ObjectId(stock_id)})
        if not target:
            return
        now = datetime.now(timezone.utc)
        pd = _phone_digits(target)
        uid_s = str(target.get("tg_user_id") or "").strip()
        ids = [target["_id"]]
        if pd or uid_s:
            for d in stock.find({"status": {"$nin": ["logged_out", "deleted"]}}):
                if (pd and _phone_digits(d) == pd) or (uid_s and str(d.get("tg_user_id") or "").strip() == uid_s):
                    ids.append(d["_id"])
        stock.update_many({"_id": {"$in": ids}}, {"$set": {"status": "logged_out", "logged_out_at": now}})
    except Exception:
        pass
