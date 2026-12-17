import asyncio
import inspect
import re
import time
from pyrogram import Client
from pyrogram.errors import (
    AuthKeyUnregistered,
    SessionRevoked,
    UserDeactivated,
    UserDeactivatedBan,
)
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup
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
_BTN_PARAMS = inspect.signature(InlineKeyboardButton.__init__).parameters


def doc_phone(doc: dict) -> str:
    p = str(doc.get("phone") or doc.get("phone_number") or "").strip()
    return p if (not p or p.startswith("+")) else f"+{p}"


def detect_country(phone: str) -> tuple[str, str, str]:
    digits = re.sub(r"\D", "", phone or "")
    for pref, code, name, flag in COUNTRY_MAP:
        if digits.startswith(pref):
            return code, name, flag
    return "GL", "Global", "🌐"


def doc_country_info(doc: dict) -> tuple[str, str, str]:
    p = doc_phone(doc)
    cc = doc.get("country_code")
    if cc:
        for _, code, name, flag in COUNTRY_MAP:
            if code == cc:
                return code, name, flag
    if p:
        return detect_country(p)
    return "GL", str(doc.get("country") or "Global"), "🌐"


def btn(text: str, data: str = None, url: str = None, style: str = "success"):
    kw = {"url": url} if url else {"callback_data": data}
    if "style" in _BTN_PARAMS and style:
        kw["style"] = style
    try:
        return InlineKeyboardButton(text, **kw)
    except TypeError:
        return InlineKeyboardButton(text, **({"url": url} if url else {"callback_data": data}))


def markup(rows):
    return InlineKeyboardMarkup(rows)


def short_label(flag: str, name: str, price: float) -> str:
    clean = re.sub(r"\s+", " ", str(name or "Acc")).strip()
    if len(clean) > 12:
        clean = clean[:11] + "…"
    tag = "FREE" if float(price or 0) <= 0 else f"₹{float(price):.0f}"
    return f"{flag} {clean} • {tag}"


def _decrypt_safe(val: str) -> str:
    if not val:
        return ""
    try:
        return decrypt_text(val)
    except Exception:
        return val if len(val) > 50 else ""


def get_session_plain(doc: dict) -> str:
    if doc.get("encrypted_session"):
        return _decrypt_safe(doc["encrypted_session"])
    return str(doc.get("session_string") or doc.get("session") or "")


def get_2fa_plain(doc: dict) -> str:
    if doc.get("encrypted_2fa"):
        try:
            return decrypt_text(doc["encrypted_2fa"])
        except Exception:
            return ""
    return str(doc.get("two_fa") or doc.get("password") or "")

LIVE_CACHE = {}
CACHE_TTL = 180


def clear_live_cache(ids=None):
    if not ids:
        LIVE_CACHE.clear()
        return
    for sid in ids:
        LIVE_CACHE.pop(str(sid), None)


def saved_display_name(doc: dict) -> str:
    return (
        doc.get("live_name")
        or doc.get("first_name")
        or doc.get("name")
        or doc.get("category_title")
        or doc_phone(doc)
        or "Account"
    )


async def _temp_client(sid: str, s_str: str) -> Client:
    return Client(
        name=f"tmp_{sid}_{int(time.time() * 1000) % 100000}",
        api_id=Config.API_ID, api_hash=Config.API_HASH,
        session_string=s_str, in_memory=True, no_updates=True,
    )


async def fetch_live_name(doc: dict, force: bool = False) -> tuple[str, bool | None]:
    sid = str(doc["_id"])
    fallback = saved_display_name(doc)
    now = time.time()
    if not force and sid in LIVE_CACHE:
        name, ok, ts = LIVE_CACHE[sid]
        if now - ts < CACHE_TTL:
            return name, ok
    s_str = get_session_plain(doc)
    if not s_str:
        return fallback, False
    cli = await _temp_client(sid, s_str)
    try:
        await cli.start()
        me = await cli.get_me()
        live = " ".join(filter(None, [me.first_name, me.last_name])).strip() or fallback
        LIVE_CACHE[sid] = (live, True, now)
        return live, True
    except (AuthKeyUnregistered, SessionRevoked, UserDeactivated, UserDeactivatedBan):
        LIVE_CACHE[sid] = (fallback, False, now)
        return fallback, False
    except Exception:
        return fallback, None
    finally:
        try:
            await cli.stop()
        except Exception:
            pass


async def get_page_live_names(docs: list, force: bool = False) -> dict:
    sem = asyncio.Semaphore(4)

    async def _one(d):
        async with sem:
            try:
                res = await asyncio.wait_for(fetch_live_name(d, force=force), timeout=5.0)
            except Exception:
                res = (saved_display_name(d), None)
            return str(d["_id"]), res

    pairs = await asyncio.gather(*[_one(d) for d in docs])
    return dict(pairs)


async def fetch_otp_and_2fa(doc: dict):
    s_str = get_session_plain(doc)
    pw_2fa = get_2fa_plain(doc)
    cli = await _temp_client(str(doc["_id"]), s_str)
    await cli.start()
    try:
        me = await cli.get_me()
        live = " ".join(filter(None, [me.first_name, me.last_name])).strip() or saved_display_name(doc)
        LIVE_CACHE[str(doc["_id"])] = (live, True, time.time())
        otp_code, raw_text = None, ""
        async for msg in cli.get_chat_history(777000, limit=5):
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
            await cli.stop()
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
