import asyncio
import re

try:
    asyncio.get_event_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

from pyrogram import Client, filters
from pyrogram.errors import (
    PhoneCodeExpired,
    PhoneCodeInvalid,
    PhoneNumberInvalid,
    SessionPasswordNeeded,
)
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup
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
    in_memory=True,
)

USER_STATE = {}
ADMIN_STATE = {}


def btn(text: str, data: str | None = None, url: str | None = None) -> InlineKeyboardButton:
    if url is not None:
        return InlineKeyboardButton(text, url=url)
    return InlineKeyboardButton(text, callback_data=data)


def markup(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(rows)


def get_support_link() -> str:
    if Config.SUPPORT_URL:
        return Config.SUPPORT_URL
    uname = Config.SUPPORT_USERNAME.lstrip("@").strip() or "admin"
    return f"https://t.me/{uname}"


def home_keyboard(user_id: int) -> InlineKeyboardMarkup:
    rows = [
        [btn("🛒 Purchase Accounts", "shop:list")],
        [
            btn("💼 My Wallet", "wallet:info"),
            btn("💳 Deposit (QR / UTR)", "deposit:start"),
        ],
        [
            btn("📦 My Orders", "orders:list"),
            btn("🆘 SOS Support", url=get_support_link()),
        ],
    ]
    if user_id == Config.ADMIN_ID:
        rows.append([btn("🛠 Admin Control", "admin:panel")])
    return markup(rows)


def admin_panel_keyboard() -> InlineKeyboardMarkup:
    return markup(
        [
            [btn("➕ Add Account Stock", "admin:add_start")],
            [btn("💰 Set Price (Per Account)", "admin:price_list")],
            [btn("⬅️ Back to Menu", "home")],
        ]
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
    await message.reply_text(
        f"🏠 **Welcome, {user_doc.get('name')}**\n\n"
        f"Browse verified Telegram accounts with instant delivery.\n"
        f"💰 **Wallet Balance:** `₹{user_doc.get('balance', 0.0):.2f}`\n\n"
        "Select an option below:",
        reply_markup=home_keyboard(uid),
    )


@app.on_message(filters.command("cancel"))
async def cancel_cmd(_, message):
    uid = message.from_user.id
    await cleanup_admin_client(uid)
    USER_STATE.pop(uid, None)
    await message.reply_text("❌ Cancelled.", reply_markup=home_keyboard(uid))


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
                await message.reply_text("❌ Valid price daalein (jaise `45` ya `99.5`):")
                return

            sid = st["target_stock_id"]
            ok = set_stock_item_price(sid, new_price)
            ADMIN_STATE.pop(uid, None)
            if ok:
                await message.reply_text(
                    f"✅ Account price update ho gaya: **₹{new_price:.2f}**",
                    reply_markup=admin_panel_keyboard(),
                )
            else:
                await message.reply_text(
                    "❌ Price update nahi ho paya.",
                    reply_markup=admin_panel_keyboard(),
                )
            return

        if step == "country":
            st["country"] = txt
            st["step"] = "category"
            await message.reply_text("🏷 **Category / Title** bhejein (jaise `India Fresh` ya `USA Aged`):")
            return

        if step == "category":
            st["category"] = txt
            st["step"] = "price"
            await message.reply_text("💵 Is account ka **Price (₹)** bhejein (jaise `48`):")
            return

        if step == "price":
            try:
                st["price"] = float(txt)
            except ValueError:
                await message.reply_text("❌ Sahi number me price bhejein (jaise `48`):")
                return
            st["step"] = "phone"
            await message.reply_text("📱 Account ka **Phone Number** bhejein (`+91...`):")
            return

        if step == "phone":
            phone = re.sub(r"[\s\-()]", "", txt)
            if not phone.startswith("+"):
                phone = f"+{phone}"
            m = await message.reply_text("📲 OTP bhej raha hoon...")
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
                await m.edit_text("❌ Invalid phone number.", reply_markup=admin_panel_keyboard())
                return
            except Exception as e:
                await cleanup_admin_client(uid)
                await m.edit_text(f"❌ Error: `{e}`", reply_markup=admin_panel_keyboard())
                return
            st["client"] = client
            st["phone"] = phone
            st["hash"] = sent.phone_code_hash
            st["step"] = "otp"
            await m.edit_text(f"✉️ `{phone}` par OTP bheja gaya. **OTP** bhejein:")
            return

        if step == "otp":
            otp = re.sub(r"\s+", "", txt)
            m = await message.reply_text("🔐 OTP verify kar raha hoon...")
            try:
                await st["client"].sign_in(st["phone"], st["hash"], otp)
            except PhoneCodeInvalid:
                await m.edit_text("❌ Galat OTP. Dobara bhejein:")
                return
            except PhoneCodeExpired:
                await cleanup_admin_client(uid)
                await m.edit_text("⌛ OTP expire ho gaya.", reply_markup=admin_panel_keyboard())
                return
            except SessionPasswordNeeded:
                st["step"] = "2fa"
                await m.edit_text("🔑 Is account par **2FA Password** laga hai. Password bhejein:")
                return
            except Exception as e:
                await cleanup_admin_client(uid)
                await m.edit_text(f"❌ Login error: `{e}`", reply_markup=admin_panel_keyboard())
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
            await m.edit_text(
                f"✅ **Stock Added!**\n• Phone: `{final_phone}`\n• Price: `₹{st['price']:.2f}`\n• ID: `{sid}`",
                reply_markup=admin_panel_keyboard(),
            )
            return

        if step == "2fa":
            pw = txt
            m = await message.reply_text("🔑 2FA check aur stock save kar raha hoon...")
            try:
                await st["client"].check_password(pw)
                me = await st["client"].get_me()
                s_str = await st["client"].export_session_string()
                final_phone = me.phone_number or st["phone"]
            except Exception as e:
                await m.edit_text(f"❌ 2FA error: `{e}`\nDobara password bhejein:")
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
            await m.edit_text(
                f"✅ **Stock + 2FA Saved!**\n• Phone: `{final_phone}`\n• Price: `₹{st['price']:.2f}`\n• ID: `{sid}`",
                reply_markup=admin_panel_keyboard(),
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
                await message.reply_text("❌ Valid amount bhejein (jaise `50`):")
                return

            ust["amount"] = amt
            ust["step"] = "qr_ready"
            qr_img = generate_upi_qr_bytes(Config.UPI_ID, Config.STORE_NAME, amt)
            await message.reply_photo(
                photo=qr_img,
                caption=(
                    f"💳 **QR Payment — ₹{amt:.2f}**\n\n"
                    f"• **UPI ID:** `{Config.UPI_ID}`\n"
                    f"• **Amount:** `₹{amt:.2f}`\n\n"
                    "QR scan karke payment karein aur neeche **Enter UTR** button dabayein."
                ),
                reply_markup=markup(
                    [
                        [btn("✍️ Enter UTR", "utr:enter")],
                        [btn("⬅️ Back to Menu", "home")],
                    ]
                ),
            )
            return

        if ust["step"] == "await_utr":
            amt = ust.get("amount")
            utr = re.sub(r"\s+", "", txt)

            if not re.fullmatch(r"\d{12}", utr):
                await message.reply_text(
                    "❌ **UTR Declined:** Valid **12-digit UTR** number daalein.\n"
                    "Dobara try karne ke liye **Enter UTR** dabayein:",
                    reply_markup=markup(
                        [
                            [btn("✍️ Enter UTR", "utr:enter")],
                            [btn("⬅️ Back to Menu", "home")],
                        ]
                    ),
                )
                return

            if not amt or float(amt) <= 0:
                USER_STATE.pop(uid, None)
                await message.reply_text(
                    "❌ **UTR Declined:** Active QR payment session nahi mila. Pehle Deposit start karein.",
                    reply_markup=home_keyboard(uid),
                )
                return

            USER_STATE.pop(uid, None)
            utr_id, status = lock_and_submit_utr(uid, utr, float(amt), Config.UPI_ID)
            if status != "ok":
                await message.reply_text(
                    f"❌ **UTR Declined:** UTR `{utr}` pehle se use/submit ho chuka hai. Ek UTR sirf ek baar kaam karega.",
                    reply_markup=home_keyboard(uid),
                )
                return

            await message.reply_text(
                f"✅ **UTR Accepted for Verification (One-Time Lock Active)**\n\n"
                f"• **UTR:** `{utr}`\n"
                f"• **Amount:** `₹{float(amt):.2f}`\n"
                f"• **UPI ID:** `{Config.UPI_ID}`\n\n"
                "Verification ke baad wallet balance add ho jayega.",
                reply_markup=home_keyboard(uid),
            )
            if Config.ADMIN_ID:
                await app.send_message(
                    Config.ADMIN_ID,
                    f"🧾 **New UTR Verification Request**\n"
                    f"• User: `{uid}`\n"
                    f"• UTR: `{utr}`\n"
                    f"• Amount: `₹{float(amt):.2f}`\n"
                    f"• UPI ID: `{Config.UPI_ID}`",
                    reply_markup=markup(
                        [
                            [
                                btn("✅ Approve UTR", f"utr:ok:{utr_id}"),
                                btn("❌ Decline UTR", f"utr:no:{utr_id}"),
                            ]
                        ]
                    ),
                )


@app.on_callback_query()
async def cb_router(_, query):
    uid = query.from_user.id
    data = query.data
    get_or_create_user(uid, query.from_user.first_name or "User")

    if data == "home":
        u = get_or_create_user(uid)
        await query.message.edit_text(
            f"🏠 **{Config.STORE_NAME}**\n💰 **Wallet Balance:** `₹{u.get('balance', 0.0):.2f}`",
            reply_markup=home_keyboard(uid),
        )
        await query.answer()

    elif data == "utr:enter":
        ust = USER_STATE.get(uid)
        if not ust or not ust.get("amount"):
            await query.answer("Pehle Deposit amount aur QR generate karein.", show_alert=True)
            return
        ust["step"] = "await_utr"
        await query.message.reply_text(
            f"✍️ **Enter UTR (`₹{float(ust['amount']):.2f}`)**\n\n"
            f"Apne `{Config.UPI_ID}` payment ka **12-digit UTR** bhejein (ye UTR sirf ek baar kaam karega):"
        )
        await query.answer()

    elif data == "admin:panel" and uid == Config.ADMIN_ID:
        await query.message.edit_text(
            "🛠 **Admin Control Panel**\nYahan se stock add karein ya kisi bhi account ki alag price set karein:",
            reply_markup=admin_panel_keyboard(),
        )
        await query.answer()

    elif data == "admin:price_list" and uid == Config.ADMIN_ID:
        items = list_available_stock()
        if not items:
            await query.message.edit_text(
                "📭 Abhi koi available account stock me nahi hai.",
                reply_markup=admin_panel_keyboard(),
            )
            await query.answer()
            return

        rows = []
        for it in items:
            sid = str(it["_id"])
            label = f"₹{float(it['price']):.0f} | {it['country']} | {it['phone']}"
            rows.append([btn(label, f"admin:setprice:{sid}")])
        rows.append([btn("⬅️ Back", "admin:panel")])
        await query.message.edit_text(
            "💰 **Select Account to Set Custom Price:**",
            reply_markup=markup(rows),
        )
        await query.answer()

    elif data.startswith("admin:setprice:") and uid == Config.ADMIN_ID:
        sid = data.split(":", 2)[2]
        acc = get_stock_by_id(sid)
        if not acc:
            await query.answer("Account not found", show_alert=True)
            return
        ADMIN_STATE[uid] = {"step": "set_item_price", "target_stock_id": sid}
        await query.message.edit_text(
            f"💰 **Set Price for Account**\n\n"
            f"• **Phone:** `{acc['phone']}`\n"
            f"• **Country/Type:** `{acc['country']} | {acc['category_title']}`\n"
            f"• **Current Price:** `₹{float(acc['price']):.2f}`\n\n"
            "Naya price (`₹`) bhejein (jaise `55`):"
        )
        await query.answer()

    elif data == "wallet:info":
        u = get_or_create_user(uid)
        await query.message.edit_text(
            f"💼 **My Wallet**\n• Balance: `₹{u.get('balance', 0.0):.2f}`",
            reply_markup=markup(
                [
                    [btn("💳 Deposit via QR / UTR", "deposit:start")],
                    [btn("⬅️ Back", "home")],
                ]
            ),
        )
        await query.answer()

    elif data == "deposit:start":
        USER_STATE[uid] = {"step": "deposit_amount"}
        await query.message.edit_text(
            "💳 **Deposit Balance**\nKitna amount (`₹`) add karna hai? Number bhejein (jaise `50`):",
            reply_markup=markup([[btn("⬅️ Back", "home")]]),
        )
        await query.answer()

    elif data == "shop:list":
        items = list_available_stock()
        if not items:
            await query.message.edit_text(
                "📭 Abhi stock me koi account available nahi hai.",
                reply_markup=markup([[btn("⬅️ Back", "home")]]),
            )
            await query.answer()
            return

        rows = []
        for it in items:
            sid = str(it["_id"])
            label = f"{it['country']} | {it['category_title']} — ₹{float(it['price']):.0f}"
            rows.append([btn(label, f"buyacc:{sid}")])
        rows.append([btn("⬅️ Back", "home")])
        await query.message.edit_text(
            "🛒 **Available Accounts (Select to Buy):**",
            reply_markup=markup(rows),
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
            await query.message.edit_text(
                f"❌ **Insufficient Wallet Balance!**\n\n"
                f"• Item: `{acc['country']} | {acc['category_title']}`\n"
                f"• Price: `₹{price:.2f}`\n"
                f"• Your Balance: `₹{u.get('balance', 0.0):.2f}`\n\n"
                "Pehle QR scan karke deposit karein:",
                reply_markup=markup(
                    [
                        [btn("💳 Deposit via QR / UTR", "deposit:start")],
                        [btn("⬅️ Back", "shop:list")],
                    ]
                ),
            )
            await query.answer()
            return

        if not deduct_balance(uid, price):
            await query.answer("Balance deduction failed", show_alert=True)
            return

        claimed = claim_specific_account(sid, uid)
        if not claimed:
            add_balance(uid, price)
            await query.message.edit_text(
                "⚠️ Ye account abhi kisi aur ne le liya, aapka balance wapas add kar diya gaya hai.",
                reply_markup=home_keyboard(uid),
            )
            await query.answer()
            return

        order_id = create_order_record(uid, claimed)
        await query.message.edit_text(
            f"✅ **Account Purchased!**\n\n"
            f"• **Order ID:** `{order_id}`\n"
            f"• **Phone Number:** `{claimed['phone']}`\n"
            f"• **Country/Type:** `{claimed['country']} | {claimed['category_title']}`\n"
            f"• **Paid:** `₹{price:.2f}`\n\n"
            "Number apne device me daal kar OTP bhejein, phir **Get OTP & 2FA** dabayein:",
            reply_markup=markup(
                [
                    [btn("📩 Get OTP & 2FA", f"getotp:{sid}")],
                    [btn("🏠 Main Menu", "home")],
                ]
            ),
        )
        await query.answer()

    elif data == "orders:list":
        orders = list_user_orders(uid)
        if not orders:
            await query.message.edit_text(
                "📦 Aapne abhi tak koi account buy nahi kiya hai.",
                reply_markup=markup([[btn("⬅️ Back", "home")]]),
            )
            await query.answer()
            return

        rows = []
        for o in orders:
            rows.append([btn(f"📱 {o['phone']} (₹{o['price']:.0f})", f"getotp:{o['stock_id']}")])
        rows.append([btn("⬅️ Back", "home")])
        await query.message.edit_text(
            "📦 **My Orders (Tap to Get OTP & 2FA):**",
            reply_markup=markup(rows),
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
            await query.message.reply_text(f"❌ Error: `{e}`")
            return

        pw_text = f"`{pw_2fa}`" if pw_2fa else "`Not Set`"
        await query.message.reply_text(
            f"🔑 **Account Credentials (`{acc['phone']}`)**\n\n"
            f"• **OTP:** `{otp_code or 'Not found yet'}`\n"
            f"• **2FA Password:** {pw_text}\n"
            f"📩 `{raw_text[:200]}`"
        )

    elif data == "admin:add_start" and uid == Config.ADMIN_ID:
        await cleanup_admin_client(uid)
        ADMIN_STATE[uid] = {"step": "country"}
        await query.message.edit_text(
            "🌍 **Add Stock (Step 1/5)**\nCountry ka naam bhejein (jaise `India`, `United States`, `Bangladesh`):"
        )
        await query.answer()

    elif data.startswith("utr:ok:") and uid == Config.ADMIN_ID:
        utr_id = data.split(":", 2)[2]
        req = get_utr_by_id(utr_id)
        if req and req.get("status") == "pending":
            set_utr_status(utr_id, "approved")
            add_balance(int(req["user_id"]), float(req["amount"]))
            await query.message.edit_text(f"✅ Approved UTR `{req['utr']}` (+₹{req['amount']:.2f})")
            await app.send_message(
                int(req["user_id"]),
                f"✅ Aapka UTR `{req['utr']}` approve ho gaya! `₹{req['amount']:.2f}` wallet me add ho gaye.",
            )
        await query.answer("Approved")

    elif data.startswith("utr:no:") and uid == Config.ADMIN_ID:
        utr_id = data.split(":", 2)[2]
        req = get_utr_by_id(utr_id)
        if req and req.get("status") == "pending":
            set_utr_status(utr_id, "declined")
            release_utr_lock(req.get("utr", ""))
            await query.message.edit_text(f"❌ Declined UTR `{req['utr']}`")
            await app.send_message(
                int(req["user_id"]),
                f"❌ Aapka UTR `{req['utr']}` decline kar diya gaya hai.",
            )
        await query.answer("Declined")


if __name__ == "__main__":
    app.run()
