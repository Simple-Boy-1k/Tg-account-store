import asyncio
import html
import json
import os
import re
import time
import traceback
import urllib.error
import urllib.request
from cryptography.fernet import Fernet
from pyrogram import Client, raw
from pyrogram.errors import (
    AuthKeyUnregistered, SessionRevoked,
    UserDeactivated, UserDeactivatedBan,
)
from config import Config
from crypto_utils import decrypt_text

COUNTRY_MAP = [
    ("880", "BD", "Bangladesh", "🇧🇩"), ("967", "YE", "Yemen", "🇾🇪"),
    ("234", "NG", "Nigeria", "🇳🇬"), ("212", "MA", "Morocco", "🇲🇦"),
    ("255", "TZ", "Tanzania", "🇹🇿"), ("971", "AE", "UAE", "🇦🇪"),
    ("966", "SA", "Saudi", "🇸🇦"), ("977", "NP", "Nepal", "🇳🇵"),
    ("92", "PK", "Pakistan", "🇵🇰"), ("91", "IN", "India", "🇮🇳"),
    ("95", "MM", "Myanmar", "🇲🇲"), ("62", "ID", "Indonesia", "🇮🇩"),
    ("63", "PH", "Philippines", "🇵🇭"), ("60", "MY", "Malaysia", "🇲🇾"),
    ("49", "DE", "Germany", "🇩🇪"), ("44", "GB", "UK", "🇬🇧"),
    ("57", "CO", "Colombia", "🇨🇴"), ("56", "CL", "Chile", "🇨🇱"),
    ("55", "BR", "Brazil", "🇧🇷"), ("52", "MX", "Mexico", "🇲🇽"),
    ("33", "FR", "France", "🇫🇷"), ("39", "IT", "Italy", "🇮🇹"),
    ("61", "AU", "Australia", "🇦🇺"), ("84", "VN", "Vietnam", "🇻🇳"),
    ("20", "EG", "Egypt", "🇪🇬"), ("27", "ZA", "South Africa", "🇿🇦"),
    ("7", "RU", "Russia", "🇷🇺"), ("1", "US", "USA", "🇺🇸"),
]
TEXT_HINTS = [
    (r"\b(usa|u\.s\.a|u\.s|united states|america)\b", "US", "USA", "🇺🇸"),
    (r"\bcanada\b", "CA", "Canada", "🇨🇦"), (r"\b(india|indian)\b", "IN", "India", "🇮🇳"),
    (r"\bbangladesh\b", "BD", "Bangladesh", "🇧🇩"), (r"\bcolombia\b", "CO", "Colombia", "🇨🇴"),
    (r"\bindonesia\b", "ID", "Indonesia", "🇮🇩"), (r"\bnigeria\b", "NG", "Nigeria", "🇳🇬"),
    (r"\bgermany\b", "DE", "Germany", "🇩🇪"), (r"\b(uk|united kingdom|england)\b", "GB", "UK", "🇬🇧"),
    (r"\bmyanmar\b", "MM", "Myanmar", "🇲🇲"), (r"\byemen\b", "YE", "Yemen", "🇾🇪"),
    (r"\btanzania\b", "TZ", "Tanzania", "🇹🇿"), (r"\bmorocco\b", "MA", "Morocco", "🇲🇦"),
    (r"\bchile\b", "CL", "Chile", "🇨🇱"), (r"\bpakistan\b", "PK", "Pakistan", "🇵🇰"),
    (r"\bnepal\b", "NP", "Nepal", "🇳🇵"), (r"\brussia\b", "RU", "Russia", "🇷🇺"),
]
FLAG_RE = re.compile(r"[\U0001F1E6-\U0001F1FF]{2}")


def esc(val) -> str:
    return html.escape(str(val if val is not None else ""))


def doc_phone(doc: dict) -> str:
    for k in ("phone", "phone_number", "number", "mobile", "tel"):
        if doc.get(k):
            p = re.sub(r"[\s\-()]", "", str(doc[k]).strip())
            return p if p.startswith("+") else f"+{p}"
    return ""


def detect_country(phone: str) -> tuple[str, str, str]:
    digits = re.sub(r"\D", "", phone or "")
    for pref, code, name, flag in COUNTRY_MAP:
        if digits.startswith(pref):
            return code, name, flag
    return "GL", "Global", "🌐"


def doc_country_info(doc: dict) -> tuple[str, str, str]:
    blob = f"{doc.get('country', '')} {doc.get('category_title', '')}".lower()
    cc = str(doc.get("country_code") or "").upper().strip()
    if cc in ("US", "USA"):
        return "US", "USA", "🇺🇸"
    if cc == "CA":
        return "CA", "Canada", "🇨🇦"
    if cc:
        for _, code, name, flag in COUNTRY_MAP:
            if code == cc:
                return code, name, flag
    p = doc_phone(doc)
    if p:
        code, name, flag = detect_country(p)
        if code == "US" and re.search(r"\bcanada\b", blob):
            return "CA", "Canada", "🇨🇦"
        if code != "GL":
            return code, name, flag
    for pat, code, name, flag in TEXT_HINTS:
        if re.search(pat, blob):
            return code, name, flag
    return "GL", str(doc.get("country") or "Global"), "🌐"


def short_label(flag: str, name: str, phone: str = "", status: str = "unchecked") -> str:
    prefix = "❌" if status in ("fail", "dead") else flag
    if phone:
        return f"{prefix} {phone}"
    raw = FLAG_RE.sub("", str(name or "").replace("⚠", "").replace("\ufe0f", ""))
    clean = re.sub(r"\s+", " ", raw).strip()
    if len(clean) > 13:
        clean = clean[:12].rstrip() + "…"
    return f"{prefix} {clean or 'Account'}"


def btn(text: str, data: str = None, url: str = None, style: str = "success", emoji_id: str = None) -> dict:
    clean_t = re.sub(r"[\r\n]+", " ", str(text or "")).strip() or "•"
    b = {"text": clean_t}
    if url:
        b["url"] = str(url)
    else:
        b["callback_data"] = str(data)
    if style in ("success", "primary", "danger"):
        b["style"] = style
    if emoji_id and str(emoji_id).isdigit():
        b["icon_custom_emoji_id"] = str(emoji_id)
    return b


def markup(rows: list) -> dict:
    return {"inline_keyboard": rows}


def _strip_btn_field(kb: dict, field: str) -> dict:
    rows = [[{k: v for k, v in b.items() if k != field} for b in r] for r in kb.get("inline_keyboard", [])]
    return {"inline_keyboard": rows}


def _bot_api_sync(method: str, payload: dict, retries: int = 2) -> dict:
    url = f"https://api.telegram.org/bot{Config.BOT_TOKEN}/{method}"
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw_err = e.read().decode("utf-8", errors="ignore")
        print(f"[BOT_API] {method} HTTP {e.code}: {raw_err}", flush=True)
        try:
            err = json.loads(raw_err)
        except Exception:
            return {"ok": False, "description": raw_err}
        desc = str(err.get("description", "")).lower()
        if "message is not modified" in desc:
            return {"ok": True, "not_modified": True}
        if retries > 0 and payload.get("reply_markup"):
            if "icon_custom_emoji_id" in desc:
                return _bot_api_sync(method, dict(payload, reply_markup=_strip_btn_field(payload["reply_markup"], "icon_custom_emoji_id")), retries - 1)
            if "style" in desc:
                return _bot_api_sync(method, dict(payload, reply_markup=_strip_btn_field(payload["reply_markup"], "style")), retries - 1)
        return err
    except Exception as e:
        return {"ok": False, "description": str(e)}


async def api_answer_cb(cb_id: str, text: str = "", show_alert: bool = False) -> dict:
    p = {"callback_query_id": str(cb_id)}
    if text:
        p["text"] = str(text)[:190]
    if show_alert:
        p["show_alert"] = True
    try:
        return await asyncio.to_thread(_bot_api_sync, "answerCallbackQuery", p, 0)
    except Exception:
        return {"ok": False}


async def api_send(chat_id: int, text: str, kb: dict = None) -> dict:
    p = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if kb:
        p["reply_markup"] = kb
    return await asyncio.to_thread(_bot_api_sync, "sendMessage", p)


async def api_send_id(chat_id: int, text: str, kb: dict = None):
    return (await api_send(chat_id, text, kb)).get("result", {}).get("message_id")


async def api_edit_id(chat_id: int, mid: int, text: str, kb: dict = None) -> dict:
    if not mid:
        return await api_send(chat_id, text, kb)
    p = {"chat_id": chat_id, "message_id": mid, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if kb:
        p["reply_markup"] = kb
    res = await asyncio.to_thread(_bot_api_sync, "editMessageText", p)
    return res if res.get("ok") else await api_send(chat_id, text, kb)


async def api_edit_msg(msg, text: str, kb: dict = None, fallback_chat_id: int = None) -> dict:
    if not msg:
        return await api_send(fallback_chat_id, text, kb) if fallback_chat_id else {"ok": False}
    if getattr(msg, "photo", None):
        return await api_send(msg.chat.id, text, kb)
    return await api_edit_id(msg.chat.id, msg.id, text, kb)

LIVE_CACHE = {}
CACHE_TTL = 180
_META_KEY_CACHE = None
SESSION_KEYS = ("encrypted_session", "enc_session", "session_string", "session_str", "string_session", "session", "pyro_session")
TWOFA_KEYS = ("encrypted_2fa", "enc_2fa", "two_fa", "password", "twofa")
ENV_KEY_NAMES = ("FERNET_KEY", "ENCRYPTION_KEY", "SECRET_KEY", "MASTER_KEY", "SESSION_KEY", "CRYPTO_KEY", "FERNET_SECRET", "KEY")


def clear_live_cache(ids=None):
    if not ids:
        LIVE_CACHE.clear()
        return
    for sid in ids:
        LIVE_CACHE.pop(str(sid), None)


def saved_display_name(doc: dict) -> str:
    return doc.get("live_name") or doc.get("first_name") or doc.get("name") or doc.get("category_title") or doc_phone(doc) or "Account"


def _as_text(val) -> str:
    if isinstance(val, (bytes, bytearray)):
        return bytes(val).decode("utf-8", errors="ignore").strip()
    return val.strip() if isinstance(val, str) else ""


def _try_decrypt(val: str) -> tuple[str, str]:
    global _META_KEY_CACHE
    last_err = "Unknown"
    try:
        return decrypt_text(val), "ok"
    except Exception as e:
        last_err = type(e).__name__
    candidates = []
    for kname in ENV_KEY_NAMES:
        kv = getattr(Config, kname, None) or os.getenv(kname) or ""
        if isinstance(kv, (bytes, bytearray)):
            kv = kv.decode("utf-8", errors="ignore")
        kv = str(kv).strip()
        if kv:
            candidates.append((f"env:{kname}", kv))
    if _META_KEY_CACHE:
        candidates.append(("meta", _META_KEY_CACHE))
    for src, k in candidates:
        try:
            return Fernet(k.encode("utf-8")).decrypt(val.encode("utf-8")).decode("utf-8"), f"ok:{src}"
        except Exception as e:
            if type(e).__name__ == "InvalidToken":
                last_err = "InvalidToken"
            elif last_err == "Unknown":
                last_err = type(e).__name__
    try:
        from db import get_db
        doc = get_db()["store_meta"].find_one({"_id": "encryption_key"})
        if doc and doc.get("key"):
            raw_k = doc["key"]
            _META_KEY_CACHE = raw_k.decode("utf-8") if isinstance(raw_k, bytes) else str(raw_k).strip()
            return Fernet(_META_KEY_CACHE.encode("utf-8")).decrypt(val.encode("utf-8")).decode("utf-8"), "ok:meta"
    except Exception as e:
        if type(e).__name__ == "InvalidToken":
            last_err = "InvalidToken"
    return "", f"DecryptFail({last_err})"


def inspect_session(doc: dict) -> tuple[str, str]:
    last_err, checked = "No session field", set()
    for k in SESSION_KEYS:
        if k in doc and doc.get(k):
            checked.add(k)
            val = _as_text(doc.get(k))
            if val.startswith("gAAAAA"):
                dec, msg = _try_decrypt(val)
                if dec:
                    return dec, f"{k} ({msg}, len={len(dec)})"
                last_err = f"{k}: {msg}"
            elif len(val) >= 150 and re.fullmatch(r"[A-Za-z0-9+/=_-]+", val):
                return val, f"{k} (plain, len={len(val)})"
    for k, raw_v in doc.items():
        if k in checked or k == "_id":
            continue
        val = _as_text(raw_v)
        if val.startswith("gAAAAA") and len(val) > 200:
            dec, msg = _try_decrypt(val)
            if dec:
                return dec, f"{k} ({msg}, len={len(dec)})"
            last_err = f"{k}: {msg}"
        elif len(val) >= 250 and re.fullmatch(r"[A-Za-z0-9+/=_-]+", val):
            return val, f"{k} (plain, len={len(val)})"
    return "", last_err


def local_health(doc: dict) -> tuple[str, str]:
    sid = str(doc["_id"])
    s_str, s_msg = inspect_session(doc)
    if not s_str:
        return "fail", s_msg
    cached = LIVE_CACHE.get(sid)
    if cached:
        if cached[1] is True:
            return "ok", ""
        if cached[1] in ("dead", "fail"):
            return cached[1], cached[3]
    h_st = doc.get("health_state")
    if h_st == "ok":
        return "ok", ""
    if h_st in ("dead", "fail"):
        return h_st, str(doc.get("health_err") or "Failed")
    return "unchecked", ""


def get_session_plain(doc: dict) -> str:
    return inspect_session(doc)[0]


def get_2fa_plain(doc: dict) -> str:
    for k in TWOFA_KEYS:
        val = _as_text(doc.get(k))
        if not val:
            continue
        if val.startswith("gAAAAA"):
            dec, _ = _try_decrypt(val)
            if dec:
                return dec
            continue
        return val
    return ""


async def _temp_client(sid: str, s_str: str) -> Client:
    return Client(
        name=f"tmp_{sid}_{int(time.time() * 1000) % 100000}",
        api_id=Config.API_ID, api_hash=Config.API_HASH,
        session_string=s_str, in_memory=True, no_updates=True,
    )


async def fetch_live_name(doc: dict, force: bool = False):
    sid = str(doc["_id"])
    fallback = saved_display_name(doc)
    now = time.time()
    if not force and sid in LIVE_CACHE:
        name, ok, uname, err, ts = LIVE_CACHE[sid]
        if now - ts < CACHE_TTL:
            return name, ok, uname, err
    s_str, s_msg = inspect_session(doc)
    if not s_str:
        LIVE_CACHE[sid] = (fallback, "fail", "", s_msg, now)
        print(f"[LIVE_ERR] {sid}: {s_msg}", flush=True)
        return fallback, "fail", "", s_msg
    cli = await _temp_client(sid, s_str)
    try:
        is_auth = await cli.connect()
        if not is_auth:
            LIVE_CACHE[sid] = (fallback, "dead", "", "NotAuthorized", now)
            return fallback, "dead", "", "NotAuthorized"
        first = last = uname_raw = ""
        try:
            res = await cli.invoke(raw.functions.users.GetUsers(id=[raw.types.InputUserSelf()]))
            if res:
                u = res[0]
                first = getattr(u, "first_name", None) or ""
                last = getattr(u, "last_name", None) or ""
                uname_raw = getattr(u, "username", None) or ""
        except (AuthKeyUnregistered, SessionRevoked, UserDeactivated, UserDeactivatedBan):
            raise
        except Exception:
            me = await cli.get_me()
            first = getattr(me, "first_name", None) or ""
            last = getattr(me, "last_name", None) or ""
            uname_raw = getattr(me, "username", None) or ""
        live = " ".join(filter(None, [first, last])).strip() or fallback
        uname = f"@{uname_raw}" if uname_raw else ""
        LIVE_CACHE[sid] = (live, True, uname, "", now)
        return live, True, uname, ""
    except (AuthKeyUnregistered, SessionRevoked, UserDeactivated, UserDeactivatedBan) as e:
        err = type(e).__name__
        LIVE_CACHE[sid] = (fallback, "dead", "", err, now)
        return fallback, "dead", "", err
    except Exception as e:
        detail = f"{type(e).__name__}: {str(e)[:60]}"
        traceback.print_exc()
        return fallback, None, "", detail
    finally:
        try:
            if getattr(cli, "is_connected", False):
                await cli.disconnect()
        except Exception:
            pass


async def get_page_live_names(docs: list, force: bool = False) -> dict:
    sem = asyncio.Semaphore(4)
    async def _one(d):
        sid = str(d["_id"])
        async with sem:
            try:
                res = await asyncio.wait_for(fetch_live_name(d, force=force), timeout=6.0)
            except Exception as e:
                res = (saved_display_name(d), None, "", type(e).__name__)
            return sid, res
    return dict(await asyncio.gather(*[_one(d) for d in docs]))


async def check_all_accounts(docs: list) -> dict:
    return await get_page_live_names(docs, force=True)


async def fetch_otp_and_2fa(doc: dict):
    s_str, s_msg = inspect_session(doc)
    if not s_str:
        raise ValueError(s_msg)
    pw_2fa = get_2fa_plain(doc)
    cli = await _temp_client(str(doc["_id"]), s_str)
    try:
        is_auth = await cli.connect()
        if not is_auth:
            raise RuntimeError("Session expired or unauthorized")
        await cli.initialize()
        me = await cli.get_me()
        live = " ".join(filter(None, [getattr(me, "first_name", ""), getattr(me, "last_name", "")])).strip() or saved_display_name(doc)
        uname = f"@{me.username}" if getattr(me, "username", None) else ""
        LIVE_CACHE[str(doc["_id"])] = (live, True, uname, "", time.time())
        otp_code, raw_text = None, ""
        try:
            msgs_it = [m async for m in cli.get_chat_history(777000, limit=5)]
        except Exception:
            async for _ in cli.get_dialogs(limit=20):
                pass
            msgs_it = [m async for m in cli.get_chat_history(777000, limit=5)]
        for msg in msgs_it:
            txt = msg.text or msg.caption or ""
            if txt:
                raw_text = txt
                m = re.search(r"\b(\d{5})\b", txt)
                if m:
                    otp_code = m.group(1)
                    break
        return otp_code, raw_text, pw_2fa, live
    finally:
        try:
            if getattr(cli, "is_initialized", False):
                await cli.stop()
            elif getattr(cli, "is_connected", False):
                await cli.disconnect()
        except Exception:
            pass


async def logout_session_from_tg(doc: dict) -> bool:
    s_str = get_session_plain(doc)
    if not s_str:
        return True
    cli = await _temp_client(str(doc["_id"]), s_str)
    try:
        await cli.start()
        await cli.log_out()
        return True
    except (AuthKeyUnregistered, SessionRevoked, UserDeactivated, UserDeactivatedBan):
        return True
    except Exception:
        return False
    finally:
        try:
            await cli.stop()
        except Exception:
            pass
