import asyncio
import json
import re
import urllib.request

try:
    asyncio.get_event_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

from pyrogram import Client, enums, filters
from pyrogram.errors import (
    PhoneCodeExpired,
    PhoneCodeInvalid,
    PhoneNumberInvalid,
    SessionPasswordNeeded,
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
        raw = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=raw,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def _post_tg(method: str, payload: dict) -> bool:
    token = getattr(Config, "BOT_TOKEN", "")
    if not token:
        return False
    url = f"https://api.telegram.org/bot{token}/{method}"

    if _http_post_json(url, payload):
        return True

    markup_obj = payload.get("reply_markup")
    rows = markup_obj.get("inline_keyboard", []) if isinstance(markup_obj, dict) else []
    if not rows:
        return False

    styled_rows = []
    for row in rows:
        new_row = []
        for b in row:
            nb = {"text": b["text"]}
            if b.get("url"):
                nb["url"] = b["url"]
            elif b.get("callback_data"):
                nb["callback_data"] = b["callback_data"]
            if b.get("style"):
                nb["style"] = b["style"]
            new_row.append(nb)
        styled_rows.append(new_row)

    p2 = dict(payload)
    p2["reply_markup"] = {"inline_keyboard": styled_rows}
    if _http_post_json(url, p2):
        return True

    plain_rows = []
    for row in rows:
        new_row = []
        for b in row:
            nb = {"text": b["text"]}
            if b.get("url"):
                nb["url"] = b["url"]
            elif b.get("callback_data"):
                nb["callback_data"] = b["callback_data"]
            new_row.append(nb)
        plain_rows.append(new_row)

    p3 = dict(payload)
    if "text" in p3:
        p3["text"] = _strip_tg_emojis(p3["text"])
    if "caption" in p3:
        p3["caption"] = _strip_tg_emojis(p3["caption"])
    p3["reply_markup"] = {"inline_keyboard": plain_rows}
    return _http_post_json(url, p3)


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
                fields["reply_markup"] = json.dumps({"inline_keyboard": rm_obj})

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
            with urllib.request.urlopen(req, timeout=15) as resp:
                return 200 <= resp.status < 300
        except Exception:
            return False

    if _send_photo(caption, rows):
        return
    clean_rows = None
    if rows is not None:
        clean_rows = []
        for row in rows:
            nr = []
            for b in row:
                nb = {"text": b["text"]}
                if b.get("url"):
                    nb["url"] = b["url"]
                elif b.get("callback_data"):
                    nb["callback_data"] = b["callback_data"]
                nr.append(nb)
            clean_rows.append(nr)
    await asyncio.to_thread(_send_photo, _strip_tg_emojis(caption), clean_rows)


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
    if user_id == Config.ADMIN_ID:
        rows.append([make_btn("Admin Control", data="admin:panel", emoji_id=EMOJI_ADMIN, green=True)])
    return rows


def admin_panel_keyboard() -> list[list[dict]]:
    return [
        [make_btn("Add Account Stock", data="admin:add_start", emoji_id=EMOJI_ADMIN, green=True)],
        [make_btn("Set Price (Per Account)", data="admin:price_list", emoji_id=EMOJI_PRICE, green=True)],
        [make_btn("Back to Menu", data="home", emoji_id=EMOJI_BACK, green=True)],
    ]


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
        raw_text = ""
        async for msg in user_client.get_chat_history(777000, limit=5):
            txt = msg.text or msg.caption or ""
            if txt:
                raw_text = txt
                m = re.search(r"\b(\d{5})\b", txt)
                if m:
                    otp_code = m.group(1)
                    break
        return otp_code, raw_text, password_2fa
    finally:
        await user_client.stop()


@app.on_message(filters.command("start"))
async def start_cmd(_, message):
    uid = message.from_user.id
    await cleanup_admin_client(uid)
    USER_STATE.pop(uid, None)
    user_doc = get_or_create_user(uid, message.from_user.first_name or "User")
    await send_styled_message(
        message.chat.id,
        f"{pe(EMOJI_MAIN, '🏠')} <b>Welcome, {user_doc.get('name')}</b>\n\n"
        f"{pe(EMOJI_SHOP, '🛒')} Browse verified Telegram accounts with instant delivery.\n"
        f"{pe(EMOJI_WALLET, '💰')} <b>Wallet Balance:</b> <code>₹{user_doc.get('balance', 0.0):.2f}</code>\n\n"
        f"{pe(EMOJI_MAIN, '✦')} Select an option below:",
        home_keyboard(uid),
    )


@app.on_message(filters.command("cancel"))
async def cancel_cmd(_, message):
    uid = message.from_user.id
    await cleanup_admin_client(uid)
    USER_STATE.pop(uid, None)
    await send_styled_message(
        message.chat.id,
        f"{pe(EMOJI_NO, '❌')} Cancelled.",
        home_keyboard(uid),
    )


@app.on_message(filters.private & filters.text)
async def text_router(_, message):
    uid = message.from_user.id
    txt = message.text.strip()
    if txt.startswith("/"):
        return

    if uid == Config.ADMIN_ID and uid in ADMIN_STATE:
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

        if step == "country":
            st["country"] = txt
            st["step"] = "category"
            await send_styled_message(message.chat.id, f"{pe(EMOJI_ADMIN, '🏷')} <b>Category / Title</b> bhejein (jaise <code>India Fresh</code> ya <code>USA Aged</code>):")
            return

        if step == "category":
            st["category"] = txt
            st["step"] = "price"
            await send_styled_message(message.chat.id, f"{pe(EMOJI_PRICE, '💵')} Is account ka <b>Price (₹)</b> bhejein (jaise <code>48</code>):")
            return

        if step == "price":
            try:
                st["price"] = float(txt)
            except ValueError:
                await send_styled_message(message.chat.id, f"{pe(EMOJI_NO, '❌')} Sahi number me price bhejein (jaise <code>48</code>):")
                return
            st["step"] = "phone"
            await send_styled_message(message.chat.id, f"{pe(EMOJI_MAIN, '📱')} Account ka <b>Phone Number</b> bhejein (<code>+91...</code>):")
            return

        if step == "phone":
            phone = re.sub(r"[\s\-()]", "", txt)
            if not phone.startswith("+"):
                phone = f"+{phone}"
            m = await message.reply_text("OTP bhej raha hoon...")
            client = Client(
                name=f"stock_login_{uid}_{phone}",
                api_id=Config.API_ID,
                api_hash=Config.API_HASH,
                in_memory=True,
            )
            try:
                await client.connect()
                sent = await client.send_code(phone)
            except PhoneNumberInvalid:
                await cleanup_admin_client(uid)
                await edit_styled_message(message.chat.id, m.id, f"{pe(EMOJI_NO, '❌')} Invalid phone number.", admin_panel_keyboard())
                return
            except Exception as e:
                await cleanup_admin_client(uid)
                await edit_styled_message(message.chat.id, m.id, f"{pe(EMOJI_NO, '❌')} Error: <code>{e}</code>", admin_panel_keyboard())
                return
            st["client"] = client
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
            sid = add_stock_item(
                country=st["country"],
                category_title=st["category"],
                price=st["price"],
                phone=final_phone,
                tg_user_id=me.id,
                encrypted_session=encrypt_text(s_str),
                encrypted_2fa="",
            )
            await edit_styled_message(
                message.chat.id,
                m.id,
                f"{pe(EMOJI_OK, '✅')} <b>Stock Added!</b>\n• Phone: <code>{final_phone}</code>\n• Price: <code>₹{st['price']:.2f}</code>\n• ID: <code>{sid}</code>",
                admin_panel_keyboard(),
            )
            return

        if step == "2fa":
            pw = txt
            m = await message.reply_text("2FA check aur stock save kar raha hoon...")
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

            sid = add_stock_item(
                country=st["country"],
                category_title=st["category"],
                price=st["price"],
                phone=final_phone,
                tg_user_id=me.id,
                encrypted_session=encrypt_text(s_str),
                encrypted_2fa=encrypt_text(pw),
            )
            await edit_styled_message(
                message.chat.id,
                m.id,
                f"{pe(EMOJI_OK, '✅')} <b>Stock + 2FA Saved!</b>\n• Phone: <code>{final_phone}</code>\n• Price: <code>₹{st['price']:.2f}</code>\n• ID: <code>{sid}</code>",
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

            ust["amount"] = amt
            ust["step"] = "qr_ready"
            qr_img = generate_upi_qr_bytes(Config.UPI_ID, Config.STORE_NAME, amt)
            await send_styled_photo(
                message.chat.id,
                qr_img,
                f"{pe(EMOJI_DEPOSIT, '💳')} <b>QR Payment — ₹{amt:.2f}</b>\n\n"
                f"• <b>UPI ID:</b> <code>{Config.UPI_ID}</code>\n"
                f"• <b>Amount:</b> <code>₹{amt:.2f}</code>\n\n"
                "QR scan karke payment karein aur neeche <b>Enter UTR</b> button dabayein.",
                [
                    [make_btn("Enter UTR", data="utr:enter", emoji_id=EMOJI_DEPOSIT, green=True)],
                    [make_btn("Back to Menu", data="home", emoji_id=EMOJI_BACK, green=True)],
                ],
            )
            return

        if ust["step"] == "await_utr":
            amt = ust.get("amount")
            utr = re.sub(r"\s+", "", txt)

            if not re.fullmatch(r"\d{12}", utr):
                await send_styled_message(
                    message.chat.id,
                    f"{pe(EMOJI_NO, '❌')} <b>UTR Declined:</b> Valid <b>12-digit UTR</b> number daalein.\n"
                    "Dobara try karne ke liye <b>Enter UTR</b> dabayein:",
                    [
                        [make_btn("Enter UTR", data="utr:enter", emoji_id=EMOJI_DEPOSIT, green=True)],
                        [make_btn("Back to Menu", data="home", emoji_id=EMOJI_BACK, green=True)],
                    ],
                )
                return

            if not amt or float(amt) <= 0:
                USER_STATE.pop(uid, None)
                await send_styled_message(
                    message.chat.id,
                    f"{pe(EMOJI_NO, '❌')} <b>UTR Declined:</b> Active QR payment session nahi mila. Pehle Deposit start karein.",
                    home_keyboard(uid),
                )
                return

            USER_STATE.pop(uid, None)
            utr_id, status = lock_and_submit_utr(uid, utr, float(amt), Config.UPI_ID)
            if status != "ok":
                await send_styled_message(
                    message.chat.id,
                    f"{pe(EMOJI_NO, '❌')} <b>UTR Declined:</b> UTR <code>{utr}</code> pehle se use/submit ho chuka hai. Ek UTR sirf ek baar kaam karega.",
                    home_keyboard(uid),
                )
                return

            await send_styled_message(
                message.chat.id,
                f"{pe(EMOJI_OK, '✅')} <b>UTR Accepted for Verification (One-Time Lock Active)</b>\n\n"
                f"• <b>UTR:</b> <code>{utr}</code>\n"
                f"• <b>Amount:</b> <code>₹{float(amt):.2f}</code>\n"
                f"• <b>UPI ID:</b> <code>{Config.UPI_ID}</code>\n\n"
                "Verification ke baad wallet balance add ho jayega.",
                home_keyboard(uid),
            )
            if Config.ADMIN_ID:
                await send_styled_message(
                    Config.ADMIN_ID,
                    f"{pe(EMOJI_DEPOSIT, '🧾')} <b>New UTR Verification Request</b>\n"
                    f"• User: <code>{uid}</code>\n"
                    f"• UTR: <code>{utr}</code>\n"
                    f"• Amount: <code>₹{float(amt):.2f}</code>\n"
                    f"• UPI ID: <code>{Config.UPI_ID}</code>",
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
            f"{pe(EMOJI_MAIN, '🏠')} <b>{Config.STORE_NAME}</b>\n{pe(EMOJI_WALLET, '💰')} <b>Wallet Balance:</b> <code>₹{u.get('balance', 0.0):.2f}</code>",
            home_keyboard(uid),
        )
        await query.answer()

    elif data == "utr:enter":
        ust = USER_STATE.get(uid)
        if not ust or not ust.get("amount"):
            await query.answer("Pehle Deposit amount aur QR generate karein.", show_alert=True)
            return
        ust["step"] = "await_utr"
        await send_styled_message(
            chat_id,
            f"{pe(EMOJI_DEPOSIT, '✍️')} <b>Enter UTR (<code>₹{float(ust['amount']):.2f}</code>)</b>\n\n"
            f"Apne <code>{Config.UPI_ID}</code> payment ka <b>12-digit UTR</b> bhejein (ye UTR sirf ek baar kaam karega):",
        )
        await query.answer()

    elif data == "admin:panel" and uid == Config.ADMIN_ID:
        await edit_styled_message(
            chat_id,
            msg_id,
            f"{pe(EMOJI_ADMIN, '🛠')} <b>Admin Control Panel</b>\nYahan se stock add karein ya kisi bhi account ki alag price set karein:",
            admin_panel_keyboard(),
        )
        await query.answer()

    elif data == "admin:price_list" and uid == Config.ADMIN_ID:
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
            label = f"₹{float(it['price']):.0f} | {it['country']} | {it['phone']}"
            rows.append([make_btn(label, data=f"admin:setprice:{sid}", emoji_id=EMOJI_PRICE, green=True)])
        rows.append([make_btn("Back", data="admin:panel", emoji_id=EMOJI_BACK, green=True)])
        await edit_styled_message(
            chat_id,
            msg_id,
            f"{pe(EMOJI_PRICE, '💰')} <b>Select Account to Set Custom Price:</b>",
            rows,
        )
        await query.answer()

    elif data.startswith("admin:setprice:") and uid == Config.ADMIN_ID:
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
            f"• <b>Country/Type:</b> <code>{acc['country']} | {acc['category_title']}</code>\n"
            f"• <b>Current Price:</b> <code>₹{float(acc['price']):.2f}</code>\n\n"
            "Naya price (<code>₹</code>) bhejein (jaise <code>55</code>):",
        )
        await query.answer()

    elif data == "wallet:info":
        u = get_or_create_user(uid)
        await edit_styled_message(
            chat_id,
            msg_id,
            f"{pe(EMOJI_WALLET, '💼')} <b>My Wallet</b>\n• Balance: <code>₹{u.get('balance', 0.0):.2f}</code>",
            [
                [make_btn("Deposit", data="deposit:start", emoji_id=EMOJI_DEPOSIT, green=True)],
                [make_btn("Back", data="home", emoji_id=EMOJI_BACK, green=True)],
            ],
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

        rows = []
        for it in items:
            sid = str(it["_id"])
            label = f"{it['country']} | {it['category_title']} — ₹{float(it['price']):.0f}"
            rows.append([make_btn(label, data=f"buyacc:{sid}", emoji_id=EMOJI_SHOP, green=True)])
        rows.append([make_btn("Back", data="home", emoji_id=EMOJI_BACK, green=True)])
        await edit_styled_message(
            chat_id,
            msg_id,
            f"{pe(EMOJI_SHOP, '🛒')} <b>Available Accounts (Select to Buy):</b>",
            rows,
        )
        await query.answer()

    elif data.startswith("buyacc:"):
        sid = data.split(":", 1)[1]
        acc = get_stock_by_id(sid)
        if not acc or acc.get("status") != "available":
            await query.answer("Account already sold or unavailable", show_alert=True)
            return

        price = float(acc["price"])
        u = get_or_create_user(uid)
        if float(u.get("balance", 0.0)) < price:
            await edit_styled_message(
                chat_id,
                msg_id,
                f"{pe(EMOJI_NO, '❌')} <b>Insufficient Wallet Balance!</b>\n\n"
                f"• Item: <code>{acc['country']} | {acc['category_title']}</code>\n"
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

        if not deduct_balance(uid, price):
            await query.answer("Balance deduction failed", show_alert=True)
            return

        claimed = claim_specific_account(sid, uid)
        if not claimed:
            add_balance(uid, price)
            await edit_styled_message(
                chat_id,
                msg_id,
                f"{pe(EMOJI_NO, '⚠️')} Ye account abhi kisi aur ne le liya, aapka balance wapas add kar diya gaya hai.",
                home_keyboard(uid),
            )
            await query.answer()
            return

        order_id = create_order_record(uid, claimed)
        await edit_styled_message(
            chat_id,
            msg_id,
            f"{pe(EMOJI_OK, '✅')} <b>Account Purchased!</b>\n\n"
            f"• <b>Order ID:</b> <code>{order_id}</code>\n"
            f"• <b>Phone Number:</b> <code>{claimed['phone']}</code>\n"
            f"• <b>Country/Type:</b> <code>{claimed['country']} | {claimed['category_title']}</code>\n"
            f"• <b>Paid:</b> <code>₹{price:.2f}</code>\n\n"
            "Number apne device me daal kar OTP bhejein, phir <b>Get OTP &amp; 2FA</b> dabayein:",
            [
                [make_btn("Get OTP & 2FA", data=f"getotp:{sid}", emoji_id=EMOJI_OTP, green=True)],
                [make_btn("Main Menu", data="home", emoji_id=EMOJI_BACK, green=True)],
            ],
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
            rows.append(
                [make_btn(f"{o['phone']} (₹{o['price']:.0f})", data=f"getotp:{o['stock_id']}", emoji_id=EMOJI_ORDERS, green=True)]
            )
        rows.append([make_btn("Back", data="home", emoji_id=EMOJI_BACK, green=True)])
        await edit_styled_message(
            chat_id,
            msg_id,
            f"{pe(EMOJI_ORDERS, '📦')} <b>My Orders (Tap to Get OTP &amp; 2FA):</b>",
            rows,
        )
        await query.answer()

    elif data.startswith("getotp:"):
        stock_id = data.split(":", 1)[1]
        acc = get_stock_by_id(stock_id)
        if not acc or (acc.get("buyer_id") != uid and uid != Config.ADMIN_ID):
            await query.answer("Access denied", show_alert=True)
            return

        await query.answer("Fetching OTP & 2FA...")
        try:
            otp_code, raw_text, pw_2fa = await fetch_latest_otp_and_2fa(acc)
        except Exception as e:
            await send_styled_message(chat_id, f"{pe(EMOJI_NO, '❌')} Error: <code>{e}</code>")
            return

        pw_text = f"<code>{pw_2fa}</code>" if pw_2fa else "<code>Not Set</code>"
        await send_styled_message(
            chat_id,
            f"{pe(EMOJI_OTP, '🔑')} <b>Account Credentials (<code>{acc['phone']}</code>)</b>\n\n"
            f"• <b>OTP:</b> <code>{otp_code or 'Not found yet'}</code>\n"
            f"• <b>2FA Password:</b> {pw_text}\n"
            f"{pe(EMOJI_ORDERS, '📩')} <code>{raw_text[:200]}</code>",
        )

    elif data == "admin:add_start" and uid == Config.ADMIN_ID:
        await cleanup_admin_client(uid)
        ADMIN_STATE[uid] = {"step": "country"}
        await edit_styled_message(
            chat_id,
            msg_id,
            f"{pe(EMOJI_ADMIN, '🌍')} <b>Add Stock (Step 1/5)</b>\nCountry ka naam bhejein (jaise <code>India</code>, <code>United States</code>, <code>Bangladesh</code>):",
        )
        await query.answer()

    elif data.startswith("utr:ok:") and uid == Config.ADMIN_ID:
        utr_id = data.split(":", 2)[2]
        req = get_utr_by_id(utr_id)
        if req and req.get("status") == "pending":
            set_utr_status(utr_id, "approved")
            add_balance(int(req["user_id"]), float(req["amount"]))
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

    elif data.startswith("utr:no:") and uid == Config.ADMIN_ID:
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
