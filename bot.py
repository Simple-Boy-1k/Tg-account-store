import asyncio
import json
import re
import urllib.request

try:
    asyncio.get_event_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

from pyrogram import Client, enums, filters, raw
from pyrogram.errors import (
    AuthKeyDuplicated,
    AuthKeyUnregistered,
    PhoneCodeExpired,
    PhoneCodeInvalid,
    PhoneNumberInvalid,
    SessionPasswordNeeded,
    SessionRevoked,
)
from config import Config
from crypto_utils import decrypt_text, encrypt_text
from db import (
    add_balance,
    add_stock_item,
    claim_specific_account,
    create_order_record,
    deduct_balance,
    get_or_create_user,
    get_stock_by_id,
    get_utr_by_id,
    list_available_stock,
    list_user_orders,
    lock_and_submit_utr,
    release_utr_lock,
    set_stock_item_price,
    set_utr_status,
)
from payment_gateway import create_qr_order, credit_once, verify_payment_status
from qr import generate_upi_qr_bytes

app = Client(
    "account_store_bot",
    api_id=Config.API_ID,
    api_hash=Config.API_HASH,
    bot_token=Config.BOT_TOKEN,
    parse_mode=enums.ParseMode.HTML,
    in_memory=True,
)

USER_STATE = {}
ADMIN_STATE = {}
SESSION_META = {}
WALLET_ACTIVITY = {}

# ================= CUSTOM PREMIUM EMOJI IDs =================
EMOJI_MAIN = "5447602197439218445"
EMOJI_SHOP = "5447319442562251569"
EMOJI_WALLET = "5444960062407732826"
EMOJI_DEPOSIT = "5447579253723918909"
EMOJI_ORDERS = "5258389041006518073"
EMOJI_SUPPORT = "5253959125838090076"
EMOJI_ADMIN = "5316727448644103237"
EMOJI_PRICE = "5298988357538328017"
EMOJI_OTP = "5445140257760639304"
EMOJI_BACK = "5445365692004071819"
EMOJI_OK = "5447242579827523388"
EMOJI_NO = "5447155993286832278"


DIAL_CODE_FLAGS = [
    ("+972", "🇮🇱"),
    ("+971", "🇦🇪"),
    ("+966", "🇸🇦"),
    ("+880", "🇧🇩"),
    ("+977", "🇳🇵"),
    ("+92", "🇵🇰"),
    ("+91", "🇮🇳"),
    ("+62", "🇮🇩"),
    ("+60", "🇲🇾"),
    ("+63", "🇵🇭"),
    ("+84", "🇻🇳"),
    ("+66", "🇹🇭"),
    ("+44", "🇬🇧"),
    ("+49", "🇩🇪"),
    ("+33", "🇫🇷"),
    ("+7", "🇷🇺"),
    ("+1", "🇺🇸"),
]


def detect_country_flag(phone: str, fallback_title: str = "") -> str:
    clean = re.sub(r"[\s\-()]", "", str(phone or ""))
    if not clean.startswith("+"):
        clean = f"+{clean}"
    for code, flag in DIAL_CODE_FLAGS:
        if clean.startswith(code):
            return flag
    up_title = str(fallback_title or "").upper()
    for word, flag in [
        ("INDIA", "🇮🇳"),
        ("USA", "🇺🇸"),
        ("UNITED STATES", "🇺🇸"),
        ("BANGLADESH", "🇧🇩"),
        ("NEPAL", "🇳🇵"),
        ("PAKISTAN", "🇵🇰"),
        ("RUSSIA", "🇷🇺"),
        ("UK", "🇬🇧"),
    ]:
        if word in up_title:
            return flag
    return "🌐"


def is_owner(user_id: int) -> bool:
    return bool(Config.ADMIN_ID) and int(user_id) == int(Config.ADMIN_ID)


def pe(emoji_id: str, fallback: str = "✦") -> str:
    eid = str(emoji_id or "").strip()
    fb = fallback or "✦"
    if eid:
        return f'<tg-emoji emoji-id="{eid}">{fb}</tg-emoji>'
    return fb


def make_btn(
    text: str,
    data: str | None = None,
    url: str | None = None,
    emoji_id: str = "",
    green: bool = True,
) -> dict:
    item = {"text": text}
    eid = str(emoji_id or "").strip()
    if eid:
        item["icon_custom_emoji_id"] = eid
    clean_url = str(url or "").strip()
    if clean_url:
        item["url"] = clean_url
    elif data:
        item["callback_data"] = str(data)
    if green:
        item["style"] = "success"
    return item


def _strip_tg_emojis(html_text: str) -> str:
    return re.sub(r'<tg-emoji[^>]*>(.*?)</tg-emoji>', r"\1", html_text or "")


def _http_post_json(url: str, body: dict) -> bool:
    try:
        raw_data = json.dumps(body, separators=(",", ":")).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=raw_data,
            headers={"Content-Type": "application/json", "Connection": "keep-alive"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def _build_rows(rows: list[list[dict]], keep_emoji: bool, keep_style: bool) -> list[list[dict]]:
    out = []
    for row in rows:
        nr = []
        for b in row:
            nb = {"text": b["text"]}
            if keep_emoji and b.get("icon_custom_emoji_id"):
                nb["icon_custom_emoji_id"] = b["icon_custom_emoji_id"]
            if b.get("url"):
                nb["url"] = b["url"]
            elif b.get("callback_data"):
                nb["callback_data"] = b["callback_data"]
            if keep_style and b.get("style"):
                nb["style"] = b["style"]
            nr.append(nb)
        out.append(nr)
    return out


def _post_tg(method: str, payload: dict) -> bool:
    token = getattr(Config, "BOT_TOKEN", "")
    if not token:
        return False
    url = f"https://api.telegram.org/bot{token}/{method}"

    if _http_post_json(url, payload):
        return True

    markup_obj = payload.get("reply_markup")
    rows = markup_obj.get("inline_keyboard", []) if isinstance(markup_obj, dict) else []

    if rows:
        p2 = dict(payload)
        p2["reply_markup"] = {"inline_keyboard": _build_rows(rows, keep_emoji=False, keep_style=True)}
        if _http_post_json(url, p2):
            return True

        p3 = dict(payload)
        if "text" in p3:
            p3["text"] = _strip_tg_emojis(p3["text"])
        if "caption" in p3:
            p3["caption"] = _strip_tg_emojis(p3["caption"])
        p3["reply_markup"] = {"inline_keyboard": _build_rows(rows, keep_emoji=False, keep_style=False)}
        return _http_post_json(url, p3)

    p_no_emoji = dict(payload)
    if "text" in p_no_emoji:
        p_no_emoji["text"] = _strip_tg_emojis(p_no_emoji["text"])
    if "caption" in p_no_emoji:
        p_no_emoji["caption"] = _strip_tg_emojis(p_no_emoji["caption"])
    return _http_post_json(url, p_no_emoji)


async def send_styled_message(chat_id: int, text: str, rows: list[list[dict]] | None = None):
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
    }
    if rows is not None:
        payload["reply_markup"] = {"inline_keyboard": rows}
    await asyncio.to_thread(_post_tg, "sendMessage", payload)


async def edit_styled_message(chat_id: int, message_id: int, text: str, rows: list[list[dict]] | None = None):
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "parse_mode": "HTML",
    }
    if rows is not None:
        payload["reply_markup"] = {"inline_keyboard": rows}
    await asyncio.to_thread(_post_tg, "editMessageText", payload)


async def send_styled_photo(chat_id: int, photo_bytes, caption: str, rows: list[list[dict]] | None = None):
    token = getattr(Config, "BOT_TOKEN", "")
    if not token:
        return
    if hasattr(photo_bytes, "seek"):
        photo_bytes.seek(0)
    raw_bytes = photo_bytes.read() if hasattr(photo_bytes, "read") else photo_bytes

    def _send_photo(cap_text: str, rm_obj):
        try:
            boundary = "----TgBotBoundary7MA4YWxkTrZu0gW"
            crlf = "\r\n"
            parts = []

            fields = {
                "chat_id": str(chat_id),
                "caption": cap_text,
                "parse_mode": "HTML",
            }
            if rm_obj is not None:
                fields["reply_markup"] = json.dumps({"inline_keyboard": rm_obj}, separators=(",", ":"))

            for k, v in fields.items():
                parts.append(
                    (
                        f"--{boundary}{crlf}"
                        f'Content-Disposition: form-data; name="{k}"{crlf}{crlf}'
                        f"{v}{crlf}"
                    ).encode("utf-8")
                )

            file_header = (
                f"--{boundary}{crlf}"
                f'Content-Disposition: form-data; name="photo"; filename="qr.png"{crlf}'
                f"Content-Type: image/png{crlf}{crlf}"
            ).encode("utf-8")
            parts.append(file_header + raw_bytes + crlf.encode("utf-8"))
            parts.append(f"--{boundary}--{crlf}".encode("utf-8"))

            body = b"".join(parts)
            url = f"https://api.telegram.org/bot{token}/sendPhoto"
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                return 200 <= resp.status < 300
        except Exception:
            return False

    if _send_photo(caption, rows):
        return
    clean_rows = _build_rows(rows, keep_emoji=False, keep_style=False) if rows is not None else None
    await asyncio.to_thread(_send_photo, _strip_tg_emojis(caption), clean_rows)


def _record_activity(user_id: int, act_type: str, delta: float):
    u = get_or_create_user(int(user_id)) or {}
    after_bal = float(u.get("balance", 0.0))
    bucket = WALLET_ACTIVITY.setdefault(int(user_id), [])
    bucket.insert(
        0,
        {
            "type": str(act_type),
            "delta": float(delta),
            "after": after_bal,
        },
    )
    WALLET_ACTIVITY[int(user_id)] = bucket[:20]


def _add_balance_logged(user_id: int, amount: float):
    add_balance(int(user_id), float(amount))
    _record_activity(int(user_id), "Deposit", abs(float(amount)))


def _deduct_balance_logged(user_id: int, amount: float) -> bool:
    ok = deduct_balance(int(user_id), float(amount))
    if ok:
        _record_activity(int(user_id), "Purchase", -abs(float(amount)))
    return ok


def _format_wallet_text(uid: int) -> str:
    u = get_or_create_user(uid)
    bal = float(u.get("balance", 0.0))
    activities = WALLET_ACTIVITY.get(int(uid), [])[:10]

    lines = [
        f"{pe(EMOJI_WALLET, '👛')} <b>My Wallet</b>\n",
        f"<b>Available Balance:</b> <code>₹{bal:.2f}</code>\n",
        "<b>Recent Activity</b>",
    ]
    if not activities:
        lines.append("<i>Abhi koi recent activity nahi hai.</i>")
    else:
        for act in activities:
            delta = float(act.get("delta", 0.0))
            after = float(act.get("after", 0.0))
            sign = "+" if delta >= 0 else "-"
            lines.append(
                f"{act.get('type', 'Activity')} {sign}<code>{abs(delta):.2f}</code> → <code>₹{after:.2f}</code>"
            )
    return "\n".join(lines)


def _is_session_auth_error(exc: Exception) -> bool:
    if isinstance(exc, (AuthKeyUnregistered, AuthKeyDuplicated, SessionRevoked)):
        return True
    msg = str(exc or "").upper()
    return any(
        token in msg
        for token in (
            "AUTH_KEY_UNREGISTERED",
            "AUTH_KEY_DUPLICATED",
            "SESSION_REVOKED",
            "USER_DEACTIVATED",
        )
    )


def _get_session_meta(stock_id: str) -> dict:
    return SESSION_META.setdefault(
        str(stock_id),
        {"revoked": False, "returned_to_owner": False},
    )


async def notify_owner_account_info(stock_id: str, acc_doc: dict, buyer_id: int, reason: str):
    if not Config.ADMIN_ID:
        return
    pw_2fa = ""
    try:
        pw_2fa = decrypt_text(acc_doc.get("encrypted_2fa", ""))
    except Exception:
        pw_2fa = ""

    lines = [
        f"{pe(EMOJI_ADMIN, '🔐')} <b>Account Info — Owner Alert</b>\n",
        f"• <b>Reason:</b> <code>{reason}</code>",
        f"• <b>Stock ID:</b> <code>{stock_id}</code>",
        f"• <b>Phone:</b> <code>{acc_doc.get('phone', '')}</code>",
        f"• <b>Category:</b> <code>{acc_doc.get('category_title', '')}</code>",
        f"• <b>Buyer ID:</b> <code>{buyer_id}</code>",
    ]
    if pw_2fa:
        lines.append(f"• <b>2FA Password:</b> <code>{pw_2fa}</code>")

    await send_styled_message(
        int(Config.ADMIN_ID),
        "\n".join(lines),
        [
            [make_btn("Take Back Account", data=f"owner:takeback:{stock_id}", emoji_id=EMOJI_ADMIN, green=True)],
            [make_btn("View Devices", data=f"devlist:{stock_id}", emoji_id=EMOJI_OTP, green=True)],
        ],
    )


def get_support_link() -> str:
    if Config.SUPPORT_URL:
        return Config.SUPPORT_URL
    uname = Config.SUPPORT_USERNAME.lstrip("@").strip() or "admin"
    return f"https://t.me/{uname}"


def home_keyboard(user_id: int) -> list[list[dict]]:
    rows = [
        [make_btn("Purchase Accounts", data="shop:list", emoji_id=EMOJI_SHOP, green=True)],
        [
            make_btn("My Wallet", data="wallet:info", emoji_id=EMOJI_WALLET, green=True),
            make_btn("Deposit", data="deposit:start", emoji_id=EMOJI_DEPOSIT, green=True),
        ],
        [
            make_btn("My Orders", data="orders:list", emoji_id=EMOJI_ORDERS, green=True),
            make_btn("Support", url=get_support_link(), emoji_id=EMOJI_SUPPORT, green=True),
        ],
    ]
    if is_owner(user_id):
        rows.append([make_btn("Admin Control", data="admin:panel", emoji_id=EMOJI_ADMIN, green=True)])
    return rows


def wallet_keyboard() -> list[list[dict]]:
    return [
        [make_btn("Add Balance", data="deposit:start", emoji_id=EMOJI_DEPOSIT, green=True)],
        [make_btn("Deposit History", data="orders:list", emoji_id=EMOJI_ORDERS, green=True)],
        [make_btn("Back", data="home", emoji_id=EMOJI_BACK, green=True)],
    ]


def admin_panel_keyboard() -> list[list[dict]]:
    return [
        [make_btn("Add Account Stock", data="admin:add_start", emoji_id=EMOJI_ADMIN, green=True)],
        [make_btn("Set Price (Per Account)", data="admin:price_list", emoji_id=EMOJI_PRICE, green=True)],
        [make_btn("Back to Menu", data="home", emoji_id=EMOJI_BACK, green=True)],
    ]


def payment_action_keyboard() -> list[list[dict]]:
    return [
        [
            make_btn("Check Payment", data="pay:check", emoji_id=EMOJI_OK, green=True),
            make_btn("Enter UTR", data="utr:enter", emoji_id=EMOJI_DEPOSIT, green=True),
        ],
        [make_btn("Back to Menu", data="home", emoji_id=EMOJI_BACK, green=True)],
    ]


def account_manage_keyboard(stock_id: str, user_id: int = 0) -> list[list[dict]]:
    rows = [
        [make_btn("Get OTP", data=f"getotp:{stock_id}", emoji_id=EMOJI_OTP, green=True)],
        [make_btn("Devices / Logout", data=f"devlist:{stock_id}", emoji_id=EMOJI_ADMIN, green=True)],
        [make_btn("Logout Account", data=f"acclogout:{stock_id}", emoji_id=EMOJI_NO, green=True)],
    ]
    if is_owner(user_id):
        rows.append([make_btn("Take Back to Owner", data=f"owner:takeback:{stock_id}", emoji_id=EMOJI_ADMIN, green=True)])
    rows.append([make_btn("Menu", data="home", emoji_id=EMOJI_BACK, green=True)])
    return rows


def build_purchase_success_text(
    order_id: str,
    acc_doc: dict,
    paid_label: str,
    new_balance_label: str,
    remaining_stock: int | None = None,
) -> str:
    flag = acc_doc.get("country") or detect_country_flag(
        acc_doc.get("phone", ""), acc_doc.get("category_title", "")
    )
    cat_title = acc_doc.get("category_title", "")
    cat_line = f"{cat_title} ({flag})" if cat_title else flag
    stock_line = f"\n<b>Remaining Stock:</b> <code>{remaining_stock}</code>" if remaining_stock is not None else ""
    return (
        f"{pe(EMOJI_OK, '●')} <b>Purchase Successful</b>\n\n"
        f"<b>Order:</b> <code>{order_id}</code>\n"
        f"<b>Category:</b> <code>{cat_line}</code>\n"
        f"<b>Phone:</b> <code>{acc_doc.get('phone', '')}</code>\n"
        f"<b>Amount Charged:</b> {paid_label}\n"
        f"<b>New Balance:</b> <code>{new_balance_label}</code>{stock_line}"
    )


async def cleanup_admin_client(user_id: int):
    st = ADMIN_STATE.get(user_id)
    if st and st.get("client"):
        try:
            await st["client"].disconnect()
        except Exception:
            pass
    ADMIN_STATE.pop(user_id, None)


async def fetch_latest_otp_and_2fa(stock_doc: dict):
    session_str = decrypt_text(stock_doc["encrypted_session"])
    password_2fa = decrypt_text(stock_doc.get("encrypted_2fa", ""))
    user_client = Client(
        name="otp_reader_client",
        api_id=Config.API_ID,
        api_hash=Config.API_HASH,
        session_string=session_str,
        in_memory=True,
        no_updates=True,
    )
    await user_client.start()
    try:
        otp_code = None
        async for msg in user_client.get_chat_history(777000, limit=8):
            txt = msg.text or msg.caption or ""
            if txt:
                m = re.search(r"\b(\d{5})\b", txt)
                if m:
                    otp_code = m.group(1)
                    break
        return otp_code, password_2fa
    finally:
        try:
            await user_client.stop()
        except Exception:
            pass


async def resend_login_otp_for_account(stock_doc: dict) -> str:
    session_str = decrypt_text(stock_doc["encrypted_session"])
    phone = re.sub(r"[\s\-()]", "", str(stock_doc.get("phone", "")))
    if not phone.startswith("+"):
        phone = f"+{phone}"
    user_client = Client(
        name="otp_resend_client",
        api_id=Config.API_ID,
        api_hash=Config.API_HASH,
        session_string=session_str,
        in_memory=True,
        no_updates=True,
    )
    await user_client.start()
    try:
        await user_client.send_code(phone)
        return phone
    finally:
        try:
            await user_client.stop()
        except Exception:
            pass


def _format_device_name(auth) -> str:
    model = (getattr(auth, "device_model", "") or "").strip()
    app_name = (getattr(auth, "app_name", "") or "").strip()
    app_ver = (getattr(auth, "app_version", "") or "").strip()
    system_ver = (getattr(auth, "system_version", "") or "").strip()
    platform = (getattr(auth, "platform", "") or "").strip()

    parts = [p for p in [model or platform, app_name, app_ver or system_ver] if p]
    label = " • ".join(parts) if parts else f"Device #{getattr(auth, 'hash', '')}"
    return label[:60]


async def list_account_devices(stock_doc: dict) -> list[dict]:
    session_str = decrypt_text(stock_doc["encrypted_session"])
    user_client = Client(
        name="devices_reader_client",
        api_id=Config.API_ID,
        api_hash=Config.API_HASH,
        session_string=session_str,
        in_memory=True,
        no_updates=True,
    )
    await user_client.start()
    try:
        res = await user_client.invoke(raw.functions.account.GetAuthorizations())
        auths = getattr(res, "authorizations", []) or []
        devices = []
        for a in auths:
            devices.append(
                {
                    "hash": int(getattr(a, "hash", 0)),
                    "name": _format_device_name(a),
                    "country": getattr(a, "country", "") or "",
                    "ip": getattr(a, "ip", "") or "",
                    "current": bool(getattr(a, "current", False)),
                }
            )
        return devices
    finally:
        try:
            await user_client.stop()
        except Exception:
            pass


async def terminate_account_device(stock_doc: dict, auth_hash: int) -> bool:
    session_str = decrypt_text(stock_doc["encrypted_session"])
    user_client = Client(
        name="devices_term_client",
        api_id=Config.API_ID,
        api_hash=Config.API_HASH,
        session_string=session_str,
        in_memory=True,
        no_updates=True,
    )
    await user_client.start()
    try:
        result = await user_client.invoke(
            raw.functions.account.TerminateAuthorization(hash=int(auth_hash))
        )
        return bool(result)
    finally:
        try:
            await user_client.stop()
        except Exception:
            pass


async def log_out_account_session(stock_doc: dict):
    session_str = decrypt_text(stock_doc["encrypted_session"])
    user_client = Client(
        name="logout_session_client",
        api_id=Config.API_ID,
        api_hash=Config.API_HASH,
        session_string=session_str,
        in_memory=True,
        no_updates=True,
    )
    await user_client.start()
    try:
        await user_client.log_out()
    finally:
        try:
            await user_client.stop()
        except Exception:
            pass


def _group_stock_by_category_and_price(items: list[dict]) -> list[dict]:
    groups: dict[tuple[str, float], list[dict]] = {}
    order: list[tuple[str, float]] = []
    for it in items:
        cat = str(it.get("category_title") or it.get("country") or "Account").strip()
        price = round(float(it.get("price", 0.0)), 2)
        key = (cat, price)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(it)

    result = []
    for key in order:
        cat, price = key
        bucket = groups[key]
        sample = bucket[0]
        flag = sample.get("country") or detect_country_flag(sample.get("phone", ""), cat)
        result.append(
            {
                "category": cat,
                "flag": flag,
                "price": price,
                "count": len(bucket),
                "first_id": str(sample["_id"]),
            }
        )
    return result


@app.on_message(filters.command("start"))
async def start_cmd(_, message):
    uid = message.from_user.id
    if uid in ADMIN_STATE:
        await cleanup_admin_client(uid)
    USER_STATE.pop(uid, None)
    user_doc = get_or_create_user(uid, message.from_user.first_name or "User")
    user_name = user_doc.get("name") or message.from_user.first_name or "User"
    balance_val = f"{float(user_doc.get('balance', 0.0)):.2f}"
    await send_styled_message(
        message.chat.id,
        f"{pe(EMOJI_MAIN, '🏠')} <b>Welcome back, {user_name}</b>\n\n"
        f"Browse verified Telegram accounts with instant delivery.\n\n"
        f"{pe(EMOJI_WALLET, '👛')} <b>Wallet Balance:</b> <code>₹{balance_val}</code>\n\n"
        "Select an option below to get started:",
        home_keyboard(uid),
    )


@app.on_message(filters.command("cancel"))
async def cancel_cmd(_, message):
    uid = message.from_user.id
    if uid in ADMIN_STATE:
        await cleanup_admin_client(uid)
    USER_STATE.pop(uid, None)
    await send_styled_message(
        message.chat.id,
        f"{pe(EMOJI_NO, '❌')} Cancelled.",
        home_keyboard(uid),
    )


@app.on_message(filters.private & filters.text)
async def text_router(client, message):
    uid = message.from_user.id
    txt = message.text.strip()
    if txt.startswith("/"):
        return

    if is_owner(uid) and uid in ADMIN_STATE:
        st = ADMIN_STATE[uid]
        step = st["step"]

        if step == "set_item_price":
            try:
                new_price = float(txt)
                if new_price < 0:
                    raise ValueError()
            except ValueError:
                await send_styled_message(message.chat.id, f"{pe(EMOJI_NO, '❌')} Valid price daalein (jaise <code>45</code> ya <code>99.5</code>):")
                return

            sid = st["target_stock_id"]
            ok = set_stock_item_price(sid, new_price)
            ADMIN_STATE.pop(uid, None)
            if ok:
                await send_styled_message(
                    message.chat.id,
                    f"{pe(EMOJI_OK, '✅')} Account price update ho gaya: <b>₹{new_price:.2f}</b>",
                    admin_panel_keyboard(),
                )
            else:
                await send_styled_message(
                    message.chat.id,
                    f"{pe(EMOJI_NO, '❌')} Price update nahi ho paya.",
                    admin_panel_keyboard(),
                )
            return

        if step == "category":
            st["category"] = txt
            st["country"] = detect_country_flag("", txt)
            st["step"] = "phone"
            await send_styled_message(
                message.chat.id,
                f"{pe(EMOJI_MAIN, '📱')} <b>Phone Number</b> bhejein (country code ke saath, jaise <code>+91...</code>):",
            )
            return

        if step == "phone":
            phone = re.sub(r"[\s\-()]", "", txt)
            if not phone.startswith("+"):
                phone = f"+{phone}"
            st["country"] = detect_country_flag(phone, st.get("category", ""))
            m = await message.reply_text("OTP bhej raha hoon...")
            u_client = Client(
                name=f"stock_login_{uid}_{phone}",
                api_id=Config.API_ID,
                api_hash=Config.API_HASH,
                in_memory=True,
            )
            try:
                await u_client.connect()
                sent = await u_client.send_code(phone)
            except PhoneNumberInvalid:
                await cleanup_admin_client(uid)
                await edit_styled_message(message.chat.id, m.id, f"{pe(EMOJI_NO, '❌')} Invalid phone number.", admin_panel_keyboard())
                return
            except Exception as e:
                await cleanup_admin_client(uid)
                await edit_styled_message(message.chat.id, m.id, f"{pe(EMOJI_NO, '❌')} Error: <code>{e}</code>", admin_panel_keyboard())
                return
            st["client"] = u_client
            st["phone"] = phone
            st["hash"] = sent.phone_code_hash
            st["step"] = "otp"
            await edit_styled_message(message.chat.id, m.id, f"{pe(EMOJI_OTP, '✉️')} <code>{phone}</code> par OTP bheja gaya. <b>OTP</b> bhejein:")
            return

        if step == "otp":
            otp = re.sub(r"\s+", "", txt)
            m = await message.reply_text("OTP verify kar raha hoon...")
            try:
                await st["client"].sign_in(st["phone"], st["hash"], otp)
            except PhoneCodeInvalid:
                await edit_styled_message(message.chat.id, m.id, f"{pe(EMOJI_NO, '❌')} Galat OTP. Dobara bhejein:")
                return
            except PhoneCodeExpired:
                await cleanup_admin_client(uid)
                await edit_styled_message(message.chat.id, m.id, f"{pe(EMOJI_NO, '⌛')} OTP expire ho gaya.", admin_panel_keyboard())
                return
            except SessionPasswordNeeded:
                st["step"] = "2fa"
                await edit_styled_message(message.chat.id, m.id, f"{pe(EMOJI_ADMIN, '🔑')} Is account par <b>2FA Password</b> laga hai. Password bhejein:")
                return
            except Exception as e:
                await cleanup_admin_client(uid)
                await edit_styled_message(message.chat.id, m.id, f"{pe(EMOJI_NO, '❌')} Login error: <code>{e}</code>", admin_panel_keyboard())
                return

            me = await st["client"].get_me()
            s_str = await st["client"].export_session_string()
            final_phone = me.phone_number or st["phone"]
            await cleanup_admin_client(uid)
            ADMIN_STATE[uid] = {
                "step": "price",
                "country": detect_country_flag(final_phone, st.get("category", "")),
                "category": st["category"],
                "phone": final_phone,
                "tg_user_id": me.id,
                "encrypted_session": encrypt_text(s_str),
                "encrypted_2fa": "",
            }
            await edit_styled_message(
                message.chat.id,
                m.id,
                f"{pe(EMOJI_PRICE, '💵')} <code>{final_phone}</code> verify ho gaya! Ab is account ka <b>Price (₹)</b> bhejein (jaise <code>45</code>):",
            )
            return

        if step == "2fa":
            pw = txt
            m = await message.reply_text("2FA verify kar raha hoon...")
            try:
                await st["client"].check_password(pw)
                me = await st["client"].get_me()
                s_str = await st["client"].export_session_string()
                final_phone = me.phone_number or st["phone"]
            except Exception as e:
                await edit_styled_message(message.chat.id, m.id, f"{pe(EMOJI_NO, '❌')} 2FA error: <code>{e}</code>\nDobara password bhejein:")
                return
            finally:
                await cleanup_admin_client(uid)

            ADMIN_STATE[uid] = {
                "step": "price",
                "country": detect_country_flag(final_phone, st.get("category", "")),
                "category": st["category"],
                "phone": final_phone,
                "tg_user_id": me.id,
                "encrypted_session": encrypt_text(s_str),
                "encrypted_2fa": encrypt_text(pw),
            }
            await edit_styled_message(
                message.chat.id,
                m.id,
                f"{pe(EMOJI_PRICE, '💵')} <code>{final_phone}</code> (+2FA) verify ho gaya! Ab is account ka <b>Price (₹)</b> bhejein (jaise <code>45</code>):",
            )
            return

        if step == "price":
            try:
                price_val = float(txt)
                if price_val < 0:
                    raise ValueError()
            except ValueError:
                await send_styled_message(message.chat.id, f"{pe(EMOJI_NO, '❌')} Sahi number me price bhejein (jaise <code>45</code>):")
                return

            sid = add_stock_item(
                country=st["country"],
                category_title=st["category"],
                price=price_val,
                phone=st["phone"],
                tg_user_id=st["tg_user_id"],
                encrypted_session=st["encrypted_session"],
                encrypted_2fa=st["encrypted_2fa"],
            )
            ADMIN_STATE.pop(uid, None)
            await send_styled_message(
                message.chat.id,
                f"{pe(EMOJI_OK, '✅')} <b>Stock Added!</b>\n"
                f"• Category: <code>{st['category']} ({st['country']})</code>\n"
                f"• Phone: <code>{st['phone']}</code>\n"
                f"• Price: <code>₹{price_val:.2f}</code>\n"
                f"• ID: <code>{sid}</code>",
                admin_panel_keyboard(),
            )
            return

    if uid in USER_STATE:
        ust = USER_STATE[uid]
        if ust["step"] == "deposit_amount":
            try:
                amt = float(txt)
                if amt <= 0:
                    raise ValueError()
            except ValueError:
                await send_styled_message(message.chat.id, f"{pe(EMOJI_NO, '❌')} Valid amount bhejein (jaise <code>50</code>):")
                return

            order_id, qr_source = await asyncio.to_thread(create_qr_order, uid, amt)
            ust["amount"] = amt
            ust["order_id"] = order_id
            ust["step"] = "qr_ready"

            caption_txt = (
                f"{pe(EMOJI_DEPOSIT, '💳')} <b>PAYMENT GATEWAY — ₹{amt:.2f}</b>\n\n"
                f"• <b>Order ID:</b> <code>{order_id}</code>\n"
                f"• <b>UPI ID:</b> <code>{Config.UPI_ID}</code>\n"
                f"• <b>Pay Now:</b> <code>₹{amt:.2f}</code>\n\n"
                "QR scan karke exact amount pay karein, phir <b>Check Payment</b> ya <b>Enter UTR</b> dabayein."
            )

            if isinstance(qr_source, str) and qr_source.startswith("http"):
                try:
                    await client.send_photo(
                        message.chat.id,
                        photo=qr_source,
                        caption=caption_txt,
                        reply_markup={"inline_keyboard": payment_action_keyboard()},
                    )
                    return
                except Exception:
                    qr_source = generate_upi_qr_bytes(Config.UPI_ID, Config.STORE_NAME, amt)

            await send_styled_photo(message.chat.id, qr_source, caption_txt, payment_action_keyboard())
            return

        if ust["step"] == "await_utr":
            amt = ust.get("amount")
            order_id = str(ust.get("order_id") or "")
            utr = re.sub(r"\s+", "", txt)

            if not re.fullmatch(r"\d{12}", utr):
                await send_styled_message(
                    message.chat.id,
                    f"{pe(EMOJI_NO, '❌')} <b>UTR Declined:</b> Valid <b>12-digit UTR</b> number daalein.\n"
                    "Dobara try karne ke liye <b>Enter UTR</b> dabayein:",
                    payment_action_keyboard(),
                )
                return

            if not amt or float(amt) <= 0:
                USER_STATE.pop(uid, None)
                await send_styled_message(
                    message.chat.id,
                    f"{pe(EMOJI_NO, '❌')} <b>UTR Declined:</b> Active deposit session nahi mila.",
                    home_keyboard(uid),
                )
                return

            utr_id, status = lock_and_submit_utr(uid, utr, float(amt), Config.UPI_ID)
            if status != "ok":
                await send_styled_message(
                    message.chat.id,
                    f"{pe(EMOJI_NO, '❌')} <b>UTR Declined:</b> UTR <code>{utr}</code> pehle se use ho chuka hai.",
                    home_keyboard(uid),
                )
                return

            verified_ok, ref_info = await asyncio.to_thread(
                verify_payment_status, uid, float(amt), order_id, utr
            )
            if verified_ok:
                USER_STATE.pop(uid, None)
                set_utr_status(utr_id, "approved")
                credit_once(f"UTR:{utr}", _add_balance_logged, uid, float(amt))
                u_after = get_or_create_user(uid)
                await send_styled_message(
                    message.chat.id,
                    f"{pe(EMOJI_OK, '✅')} <b>Payment Auto-Verified &amp; Balance Added!</b>\n\n"
                    f"• <b>UTR:</b> <code>{ref_info or utr}</code>\n"
                    f"• <b>Added:</b> <code>₹{float(amt):.2f}</code>\n"
                    f"• <b>Wallet Balance:</b> <code>₹{float(u_after.get('balance', 0.0)):.2f}</code>",
                    home_keyboard(uid),
                )
                return

            USER_STATE.pop(uid, None)
            await send_styled_message(
                message.chat.id,
                f"{pe(EMOJI_OK, '✅')} <b>UTR Submitted</b>\n"
                f"• <b>UTR:</b> <code>{utr}</code>\n"
                f"• <b>Amount:</b> <code>₹{float(amt):.2f}</code>\n\n"
                "Verify/Approve hote hi balance add ho jayega.",
                home_keyboard(uid),
            )
            if Config.ADMIN_ID:
                await send_styled_message(
                    Config.ADMIN_ID,
                    f"{pe(EMOJI_DEPOSIT, '🧾')} <b>New UTR Request</b>\n"
                    f"• User: <code>{uid}</code>\n"
                    f"• UTR: <code>{utr}</code>\n"
                    f"• Amount: <code>₹{float(amt):.2f}</code>",
                    [
                        [
                            make_btn("Approve UTR", data=f"utr:ok:{utr_id}", emoji_id=EMOJI_OK, green=True),
                            make_btn("Decline UTR", data=f"utr:no:{utr_id}", emoji_id=EMOJI_NO, green=True),
                        ]
                    ],
                )


@app.on_callback_query()
async def cb_router(_, query):
    uid = query.from_user.id
    data = query.data
    chat_id = query.message.chat.id if query.message else uid
    msg_id = query.message.id if query.message else None
    get_or_create_user(uid, query.from_user.first_name or "User")

    if data == "home":
        u = get_or_create_user(uid)
        await edit_styled_message(
            chat_id,
            msg_id,
            f"{pe(EMOJI_MAIN, '🌐')} <b>{Config.STORE_NAME}</b>\n{pe(EMOJI_WALLET, '👛')} <b>Wallet Balance:</b> <code>₹{u.get('balance', 0.0):.2f}</code>",
            home_keyboard(uid),
        )
        await query.answer()

    elif data == "pay:check":
        ust = USER_STATE.get(uid)
        if not ust or not ust.get("amount"):
            await query.answer("Pehle Deposit amount aur QR generate karein.", show_alert=True)
            return

        amt = float(ust["amount"])
        order_id = str(ust.get("order_id") or "")
        await query.answer("Checking payment...")

        verified_ok = False
        info = ""
        for _ in range(4):
            verified_ok, info = await asyncio.to_thread(
                verify_payment_status, uid, amt, order_id, ""
            )
            if verified_ok:
                break
            await asyncio.sleep(1.5)

        if verified_ok:
            USER_STATE.pop(uid, None)
            credited = credit_once(f"ORD:{order_id or info}", _add_balance_logged, uid, amt)
            u_after = get_or_create_user(uid)
            await send_styled_message(
                chat_id,
                f"{pe(EMOJI_OK, '✅')} <b>Payment Successful!</b>\n\n"
                f"• <b>Order ID:</b> <code>{order_id or info}</code>\n"
                f"• <b>Amount Added:</b> <code>₹{amt:.2f}</code>\n"
                f"• <b>New Balance:</b> <code>₹{float(u_after.get('balance', 0.0)):.2f}</code>"
                + ("" if credited else "\n<i>(Already credited)</i>"),
                home_keyboard(uid),
            )
        else:
            await send_styled_message(
                chat_id,
                f"{pe(EMOJI_NO, '⏳')} <b>Payment Not Verified Yet</b>\n\n"
                f"{info}\n\n"
                "Payment ke baad dobara <b>Check Payment</b> dabayein ya <b>Enter UTR</b> se submit karein.",
                payment_action_keyboard(),
            )

    elif data == "utr:enter":
        ust = USER_STATE.get(uid)
        if not ust or not ust.get("amount"):
            await query.answer("Pehle Deposit amount aur QR generate karein.", show_alert=True)
            return
        ust["step"] = "await_utr"
        await send_styled_message(
            chat_id,
            f"{pe(EMOJI_DEPOSIT, '✍️')} <b>Enter UTR (<code>₹{float(ust['amount']):.2f}</code>)</b>\n\n"
            f"Apne <code>{Config.UPI_ID}</code> payment ka <b>12-digit UTR</b> bhejein:",
        )
        await query.answer()

    elif data == "admin:panel" and is_owner(uid):
        await edit_styled_message(
            chat_id,
            msg_id,
            f"{pe(EMOJI_ADMIN, '🛠')} <b>Admin Control Panel</b>\nYahan se stock add karein ya kisi bhi account ki alag price set karein:",
            admin_panel_keyboard(),
        )
        await query.answer()

    elif data == "admin:price_list" and is_owner(uid):
        items = list_available_stock()
        if not items:
            await edit_styled_message(
                chat_id,
                msg_id,
                f"{pe(EMOJI_NO, '📭')} Abhi koi available account stock me nahi hai.",
                admin_panel_keyboard(),
            )
            await query.answer()
            return

        rows = []
        for it in items:
            sid = str(it["_id"])
            label = f"₹{float(it['price']):.0f} | {it['category_title']} | {it['phone']}"
            rows.append([make_btn(label, data=f"admin:setprice:{sid}", emoji_id=EMOJI_PRICE, green=True)])
        rows.append([make_btn("Back", data="admin:panel", emoji_id=EMOJI_BACK, green=True)])
        await edit_styled_message(
            chat_id,
            msg_id,
            f"{pe(EMOJI_PRICE, '💰')} <b>Select Account to Set Custom Price:</b>",
            rows,
        )
        await query.answer()

    elif data.startswith("admin:setprice:") and is_owner(uid):
        sid = data.split(":", 2)[2]
        acc = get_stock_by_id(sid)
        if not acc:
            await query.answer("Account not found", show_alert=True)
            return
        ADMIN_STATE[uid] = {"step": "set_item_price", "target_stock_id": sid}
        await edit_styled_message(
            chat_id,
            msg_id,
            f"{pe(EMOJI_PRICE, '💰')} <b>Set Price for Account</b>\n\n"
            f"• <b>Phone:</b> <code>{acc['phone']}</code>\n"
            f"• <b>Category:</b> <code>{acc['category_title']}</code>\n"
            f"• <b>Current Price:</b> <code>₹{float(acc['price']):.2f}</code>\n\n"
            "Naya price (<code>₹</code>) bhejein (jaise <code>55</code>):",
        )
        await query.answer()

    elif data == "wallet:info":
        await edit_styled_message(
            chat_id,
            msg_id,
            _format_wallet_text(uid),
            wallet_keyboard(),
        )
        await query.answer()

    elif data == "deposit:start":
        USER_STATE[uid] = {"step": "deposit_amount"}
        await edit_styled_message(
            chat_id,
            msg_id,
            f"{pe(EMOJI_DEPOSIT, '💳')} <b>Deposit Balance</b>\nKitna amount (<code>₹</code>) add karna hai? Number bhejein (jaise <code>50</code>):",
            [[make_btn("Back", data="home", emoji_id=EMOJI_BACK, green=True)]],
        )
        await query.answer()

    elif data == "shop:list":
        items = list_available_stock()
        if not items:
            await edit_styled_message(
                chat_id,
                msg_id,
                f"{pe(EMOJI_NO, '📭')} Abhi stock me koi account available nahi hai.",
                [[make_btn("Back", data="home", emoji_id=EMOJI_BACK, green=True)]],
            )
            await query.answer()
            return

        owner_flag = is_owner(uid)
        grouped = _group_stock_by_category_and_price(items)
        lines = [f"{pe(EMOJI_SHOP, '🛒')} <b>Available Stock &amp; Prices:</b>\n"]
        rows = []

        for g in grouped:
            price_txt = "FREE" if owner_flag else f"₹{g['price']:.0f}"
            lines.append(f"• <b>{g['category']} ({g['flag']})</b> — <code>{price_txt}</code> | Stock: <code>{g['count']}</code>")
            btn_label = f"{g['category']} ({g['flag']}) — {price_txt} [{g['count']} left]"
            rows.append([make_btn(btn_label[:64], data=f"buyacc:{g['first_id']}", emoji_id=EMOJI_SHOP, green=True)])

        rows.append([make_btn("Back", data="home", emoji_id=EMOJI_BACK, green=True)])
        await edit_styled_message(
            chat_id,
            msg_id,
            "\n".join(lines) + "\n\nSelect an option below to buy:",
            rows,
        )
        await query.answer()

    elif data.startswith("buyacc:"):
        sid = data.split(":", 1)[1]
        acc = get_stock_by_id(sid)
        if not acc or acc.get("status") != "available":
            await query.answer("Account already sold or unavailable", show_alert=True)
            return

        owner_flag = is_owner(uid)
        price = 0.0 if owner_flag else float(acc["price"])

        if not owner_flag:
            u = get_or_create_user(uid)
            if float(u.get("balance", 0.0)) < price:
                await edit_styled_message(
                    chat_id,
                    msg_id,
                    f"{pe(EMOJI_NO, '❌')} <b>Insufficient Wallet Balance!</b>\n\n"
                    f"• Category: <code>{acc['category_title']}</code>\n"
                    f"• Price: <code>₹{price:.2f}</code>\n"
                    f"• Your Balance: <code>₹{u.get('balance', 0.0):.2f}</code>\n\n"
                    "Pehle QR scan karke deposit karein:",
                    [
                        [make_btn("Deposit", data="deposit:start", emoji_id=EMOJI_DEPOSIT, green=True)],
                        [make_btn("Back", data="shop:list", emoji_id=EMOJI_BACK, green=True)],
                    ],
                )
                await query.answer()
                return

            if not _deduct_balance_logged(uid, price):
                await query.answer("Balance deduction failed", show_alert=True)
                return

        claimed = claim_specific_account(sid, uid)
        if not claimed:
            if not owner_flag and price > 0:
                add_balance(uid, price)
            await edit_styled_message(
                chat_id,
                msg_id,
                f"{pe(EMOJI_NO, '⚠️')} Ye account abhi kisi aur ne le liya"
                + ("" if owner_flag else ", aapka balance wapas add kar diya gaya hai")
                + ".",
                home_keyboard(uid),
            )
            await query.answer()
            return

        claimed_record = dict(claimed)
        claimed_record["price"] = 0.0 if owner_flag else float(acc["price"])
        order_id = create_order_record(uid, claimed_record)
        updated_user = get_or_create_user(uid)
        new_bal_str = f"₹{float(updated_user.get('balance', 0.0)):.2f}"
        paid_label = "<code>FREE</code>" if owner_flag else f"<code>₹{price:.0f}</code>"

        remaining_same_group = sum(
            1
            for it in list_available_stock()
            if str(it.get("category_title") or "") == str(acc.get("category_title") or "")
            and round(float(it.get("price", 0.0)), 2) == round(float(acc.get("price", 0.0)), 2)
        )

        await edit_styled_message(
            chat_id,
            msg_id,
            build_purchase_success_text(
                order_id=str(order_id),
                acc_doc=claimed,
                paid_label=paid_label,
                new_balance_label=new_bal_str,
                remaining_stock=remaining_same_group,
            ),
            account_manage_keyboard(sid, uid),
        )
        await query.answer()

    elif data == "orders:list":
        orders = list_user_orders(uid)
        if not orders:
            await edit_styled_message(
                chat_id,
                msg_id,
                f"{pe(EMOJI_ORDERS, '📦')} Aapne abhi tak koi account buy nahi kiya hai.",
                [[make_btn("Back", data="home", emoji_id=EMOJI_BACK, green=True)]],
            )
            await query.answer()
            return

        rows = []
        for o in orders:
            p_val = float(o.get("price", 0.0))
            p_label = "FREE" if p_val <= 0 else f"₹{p_val:.0f}"
            rows.append(
                [make_btn(f"{o['phone']} ({p_label})", data=f"accpanel:{o['stock_id']}", emoji_id=EMOJI_ORDERS, green=True)]
            )
        rows.append([make_btn("Back", data="home", emoji_id=EMOJI_BACK, green=True)])
        await edit_styled_message(
            chat_id,
            msg_id,
            f"{pe(EMOJI_ORDERS, '📦')} <b>My Orders (Tap to Manage):</b>",
            rows,
        )
        await query.answer()

    elif data.startswith("accpanel:"):
        stock_id = data.split(":", 1)[1]
        acc = get_stock_by_id(stock_id)
        if not acc or (acc.get("buyer_id") != uid and not is_owner(uid)):
            await query.answer("Access denied", show_alert=True)
            return

        u = get_or_create_user(uid)
        p_val = float(acc.get("price", 0.0))
        paid_label = "<code>FREE</code>" if p_val <= 0 else f"<code>₹{p_val:.0f}</code>"
        await edit_styled_message(
            chat_id,
            msg_id,
            build_purchase_success_text(
                order_id=str(acc.get("_id", stock_id))[-6:].upper(),
                acc_doc=acc,
                paid_label=paid_label,
                new_balance_label=f"₹{float(u.get('balance', 0.0)):.2f}",
            ),
            account_manage_keyboard(stock_id, uid),
        )
        await query.answer()

    elif data.startswith("getotp:"):
        stock_id = data.split(":", 1)[1]
        acc = get_stock_by_id(stock_id)
        if not acc or (acc.get("buyer_id") != uid and not is_owner(uid)):
            await query.answer("Access denied", show_alert=True)
            return

        meta = _get_session_meta(stock_id)
        if meta.get("revoked"):
            await send_styled_message(
                chat_id,
                f"{pe(EMOJI_NO, '🔒')} Is account ka session logout/expire ho chuka hai.",
                [[make_btn("Back", data=f"accpanel:{stock_id}", emoji_id=EMOJI_BACK, green=True)]],
            )
            await query.answer()
            return

        await query.answer("Fetching OTP...")
        try:
            otp_code, pw_2fa = await fetch_latest_otp_and_2fa(acc)
        except Exception as e:
            if _is_session_auth_error(e):
                meta["revoked"] = True
                await send_styled_message(
                    chat_id,
                    f"{pe(EMOJI_NO, '🔒')} Session expire/logout ho chuki hai — ab OTP nahi aayega.",
                    [[make_btn("Back", data=f"accpanel:{stock_id}", emoji_id=EMOJI_BACK, green=True)]],
                )
            else:
                await send_styled_message(
                    chat_id,
                    f"{pe(EMOJI_NO, '❌')} Error: <code>{e}</code>",
                    [
                        [make_btn("Resend / New OTP", data=f"resendotp:{stock_id}", emoji_id=EMOJI_OTP, green=True)],
                        [make_btn("Back", data=f"accpanel:{stock_id}", emoji_id=EMOJI_BACK, green=True)],
                    ],
                )
            return

        lines = [
            f"{pe(EMOJI_OTP, '🔑')} <b>OTP:</b> <code>{otp_code or 'Not found yet'}</code>",
        ]
        if pw_2fa:
            lines.append(f"{pe(EMOJI_ADMIN, '🔐')} <b>2FA Password:</b> <code>{pw_2fa}</code>")

        await send_styled_message(
            chat_id,
            "\n".join(lines),
            [
                [
                    make_btn("Resend / New OTP", data=f"resendotp:{stock_id}", emoji_id=EMOJI_OTP, green=True),
                    make_btn("Get OTP", data=f"getotp:{stock_id}", emoji_id=EMOJI_OTP, green=True),
                ],
                [make_btn("Devices / Logout", data=f"devlist:{stock_id}", emoji_id=EMOJI_ADMIN, green=True)],
                [make_btn("Menu", data="home", emoji_id=EMOJI_BACK, green=True)],
            ],
        )

    elif data.startswith("resendotp:"):
        stock_id = data.split(":", 1)[1]
        acc = get_stock_by_id(stock_id)
        if not acc or (acc.get("buyer_id") != uid and not is_owner(uid)):
            await query.answer("Access denied", show_alert=True)
            return

        meta = _get_session_meta(stock_id)
        if meta.get("revoked"):
            await send_styled_message(
                chat_id,
                f"{pe(EMOJI_NO, '🔒')} Is account ka session logout/expire ho chuka hai.",
                [[make_btn("Back", data=f"accpanel:{stock_id}", emoji_id=EMOJI_BACK, green=True)]],
            )
            await query.answer()
            return

        await query.answer("Sending fresh OTP...")
        try:
            sent_phone = await resend_login_otp_for_account(acc)
        except Exception as e:
            if _is_session_auth_error(e):
                meta["revoked"] = True
                await send_styled_message(
                    chat_id,
                    f"{pe(EMOJI_NO, '🔒')} Session expire/logout ho chuki hai — ab naya OTP nahi bheja ja sakta.",
                    [[make_btn("Back", data=f"accpanel:{stock_id}", emoji_id=EMOJI_BACK, green=True)]],
                )
            else:
                await send_styled_message(
                    chat_id,
                    f"{pe(EMOJI_NO, '❌')} Error: <code>{e}</code>",
                    [[make_btn("Back", data=f"accpanel:{stock_id}", emoji_id=EMOJI_BACK, green=True)]],
                )
            return

        await send_styled_message(
            chat_id,
            f"{pe(EMOJI_OK, '✅')} <code>{sent_phone}</code> par naya OTP bhej diya gaya hai. <b>Get OTP</b> dabayein:",
            [
                [make_btn("Get OTP", data=f"getotp:{stock_id}", emoji_id=EMOJI_OTP, green=True)],
                [make_btn("Back", data=f"accpanel:{stock_id}", emoji_id=EMOJI_BACK, green=True)],
            ],
        )

    elif data.startswith("acclogout:"):
        stock_id = data.split(":", 1)[1]
        acc = get_stock_by_id(stock_id)
        if not acc or (acc.get("buyer_id") != uid and not is_owner(uid)):
            await query.answer("Access denied", show_alert=True)
            return

        meta = _get_session_meta(stock_id)
        await query.answer("Logging out...")
        try:
            await log_out_account_session(acc)
        except Exception:
            pass
        meta["revoked"] = True
        await send_styled_message(
            chat_id,
            f"{pe(EMOJI_OK, '✅')} Account logout ho gaya aur session expire kar diya gaya hai.",
            [[make_btn("Menu", data="home", emoji_id=EMOJI_BACK, green=True)]],
        )

    elif data.startswith("owner:takeback:") and is_owner(uid):
        stock_id = data.split(":", 2)[2]
        acc = get_stock_by_id(stock_id)
        if not acc:
            await query.answer("Account not found", show_alert=True)
            return

        meta = _get_session_meta(stock_id)
        meta["returned_to_owner"] = True
        await query.answer("Sending account info to owner...")
        await notify_owner_account_info(
            stock_id=stock_id,
            acc_doc=acc,
            buyer_id=int(acc.get("buyer_id") or 0),
            reason="Owner Take Back / Account Info Requested",
        )
        await send_styled_message(
            chat_id,
            f"{pe(EMOJI_OK, '✅')} Account <code>{acc['phone']}</code> ki details owner ko bhej di gayi hain.",
            [[make_btn("Back", data=f"accpanel:{stock_id}", emoji_id=EMOJI_BACK, green=True)]],
        )

    elif data.startswith("devlist:"):
        stock_id = data.split(":", 1)[1]
        acc = get_stock_by_id(stock_id)
        if not acc or (acc.get("buyer_id") != uid and not is_owner(uid)):
            await query.answer("Access denied", show_alert=True)
            return

        meta = _get_session_meta(stock_id)
        if meta.get("revoked"):
            await send_styled_message(
                chat_id,
                f"{pe(EMOJI_NO, '🔒')} Is account ka session logout/expire ho chuka hai.",
                [[make_btn("Back", data=f"accpanel:{stock_id}", emoji_id=EMOJI_BACK, green=True)]],
            )
            await query.answer()
            return

        await query.answer("Loading devices...")
        try:
            devices = await list_account_devices(acc)
        except Exception as e:
            if _is_session_auth_error(e):
                meta["revoked"] = True
                if not is_owner(uid) and not meta.get("returned_to_owner"):
                    await notify_owner_account_info(
                        stock_id=stock_id,
                        acc_doc=acc,
                        buyer_id=uid,
                        reason="Session Revoked / Logged Out Without Owner Return",
                    )
                await send_styled_message(
                    chat_id,
                    f"{pe(EMOJI_NO, '🔒')} Session logout/expire ho chuki hai.",
                    [[make_btn("Back", data=f"accpanel:{stock_id}", emoji_id=EMOJI_BACK, green=True)]],
                )
            else:
                await send_styled_message(
                    chat_id,
                    f"{pe(EMOJI_NO, '❌')} Error: <code>{e}</code>",
                    [[make_btn("Back", data=f"accpanel:{stock_id}", emoji_id=EMOJI_BACK, green=True)]],
                )
            return

        if not devices:
            await send_styled_message(
                chat_id,
                f"{pe(EMOJI_ORDERS, '📱')} Koi active device nahi mila.",
                [[make_btn("Back", data=f"accpanel:{stock_id}", emoji_id=EMOJI_BACK, green=True)]],
            )
            return

        lines = [f"{pe(EMOJI_ADMIN, '📱')} <b>Active Devices — <code>{acc['phone']}</code></b>\n"]
        btn_rows = []
        for idx, d in enumerate(devices, start=1):
            loc = f" ({d['country']})" if d.get("country") else ""
            lines.append(f"{idx}. <b>{d['name']}</b>{loc}")
            btn_rows.append(
                [
                    make_btn(
                        f"Logout: {d['name'][:28]}",
                        data=f"devkill:{stock_id}:{d['hash']}",
                        emoji_id=EMOJI_NO,
                        green=True,
                    )
                ]
            )

        btn_rows.append([make_btn("Refresh", data=f"devlist:{stock_id}", emoji_id=EMOJI_OTP, green=True)])
        btn_rows.append([make_btn("Back", data=f"accpanel:{stock_id}", emoji_id=EMOJI_BACK, green=True)])

        await send_styled_message(chat_id, "\n".join(lines), btn_rows)

    elif data.startswith("devkill:"):
        parts = data.split(":", 2)
        if len(parts) < 3:
            await query.answer("Invalid device", show_alert=True)
            return
        stock_id = parts[1]
        try:
            auth_hash = int(parts[2])
        except ValueError:
            await query.answer("Invalid session hash", show_alert=True)
            return

        acc = get_stock_by_id(stock_id)
        if not acc or (acc.get("buyer_id") != uid and not is_owner(uid)):
            await query.answer("Access denied", show_alert=True)
            return

        await query.answer("Logging out device...")
        try:
            ok = await terminate_account_device(acc, auth_hash)
        except Exception as e:
            await send_styled_message(
                chat_id,
                f"{pe(EMOJI_NO, '❌')} Error: <code>{e}</code>",
                [[make_btn("Back to Devices", data=f"devlist:{stock_id}", emoji_id=EMOJI_BACK, green=True)]],
            )
            return

        if ok:
            await send_styled_message(
                chat_id,
                f"{pe(EMOJI_OK, '✅')} Device se logout ho gaya.",
                [
                    [make_btn("View Remaining Devices", data=f"devlist:{stock_id}", emoji_id=EMOJI_ADMIN, green=True)],
                    [make_btn("Back", data=f"accpanel:{stock_id}", emoji_id=EMOJI_BACK, green=True)],
                ],
            )
        else:
            await send_styled_message(
                chat_id,
                f"{pe(EMOJI_NO, '⚠️')} Device terminate nahi ho paya.",
                [[make_btn("Back to Devices", data=f"devlist:{stock_id}", emoji_id=EMOJI_BACK, green=True)]],
            )

    elif data == "admin:add_start" and is_owner(uid):
        await cleanup_admin_client(uid)
        ADMIN_STATE[uid] = {"step": "category"}
        await edit_styled_message(
            chat_id,
            msg_id,
            f"{pe(EMOJI_ADMIN, '🏷')} <b>Add Stock</b>\nCategory / Message daalein (jaise <code>INDIA + LIMIT FREE</code>):",
        )
        await query.answer()

    elif data.startswith("utr:ok:") and is_owner(uid):
        utr_id = data.split(":", 2)[2]
        req = get_utr_by_id(utr_id)
        if req and req.get("status") == "pending":
            set_utr_status(utr_id, "approved")
            credit_once(f"UTR:{req.get('utr', utr_id)}", _add_balance_logged, int(req["user_id"]), float(req["amount"]))
            await edit_styled_message(
                chat_id,
                msg_id,
                f"{pe(EMOJI_OK, '✅')} Approved UTR <code>{req['utr']}</code> (+₹{req['amount']:.2f})",
            )
            await send_styled_message(
                int(req["user_id"]),
                f"{pe(EMOJI_OK, '✅')} Aapka UTR <code>{req['utr']}</code> approve ho gaya! <code>₹{req['amount']:.2f}</code> wallet me add ho gaye.",
            )
        await query.answer("Approved")

    elif data.startswith("utr:no:") and is_owner(uid):
        utr_id = data.split(":", 2)[2]
        req = get_utr_by_id(utr_id)
        if req and req.get("status") == "pending":
            set_utr_status(utr_id, "declined")
            release_utr_lock(req.get("utr", ""))
            await edit_styled_message(
                chat_id,
                msg_id,
                f"{pe(EMOJI_NO, '❌')} Declined UTR <code>{req['utr']}</code>",
            )
            await send_styled_message(
                int(req["user_id"]),
                f"{pe(EMOJI_NO, '❌')} Aapka UTR <code>{req['utr']}</code> decline kar diya gaya hai.",
            )
        await query.answer("Declined")


if __name__ == "__main__":
    app.run()
