import asyncio
import inspect
import re

loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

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

GREEN_STYLE = "success"

# Custom Premium Emoji IDs (apni IDs ke hisaab se badal sakte hain)
EMOJI_MAIN = "5445284980978621387"
EMOJI_SHOP = "4918203446202467778"
EMOJI_WALLET = "5258011929993026890"
EMOJI_DEPOSIT = "5231200819986047254"
EMOJI_ORDERS = "5447298551841322535"
EMOJI_SUPPORT = "5116275208906343429"
EMOJI_ADMIN = "5316727448644103237"
EMOJI_PRICE = "5341715473882955310"
EMOJI_OTP = "5260687681733533075"
EMOJI_BACK = "5447651546613449378"
EMOJI_OK = "5206607081334906820"
EMOJI_NO = "5465665476971471368"

_BTN_INIT_PARAMS = inspect.signature(InlineKeyboardButton.__init__).parameters


def pe(emoji_id: str, fallback: str = "✦") -> str:
    eid = str(emoji_id or EMOJI_MAIN).strip()
    return f'<tg-emoji emoji-id="{eid}">{fallback}</tg-emoji>'


def btn(
    text: str,
    data: str | None = None,
    url: str | None = None,
    emoji_id: str = EMOJI_MAIN,
    green: bool = True,
) -> InlineKeyboardButton:
    kwargs = {}

    if data is not None:
        kwargs["callback_data"] = data
    if url is not None:
        kwargs["url"] = url

    if green and "style" in _BTN_INIT_PARAMS:
        kwargs["style"] = GREEN_STYLE

    eid = str(emoji_id or EMOJI_MAIN).strip()
    if "icon_custom_emoji_id" in _BTN_INIT_PARAMS and eid:
        kwargs["icon_custom_emoji_id"] = eid

    try:
        return InlineKeyboardButton(text, **kwargs)
    except TypeError:
        fallback_kwargs = {}
        if data is not None:
            fallback_kwargs["callback_data"] = data
        if url is not None:
            fallback_kwargs["url"] = url
        if green and "style" in _BTN_INIT_PARAMS:
            fallback_kwargs["style"] = GREEN_STYLE
        return InlineKeyboardButton(text, **fallback_kwargs)


def markup(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(rows)


def get_support_link() -> str:
    if Config.SUPPORT_URL:
        return Config.SUPPORT_URL
    uname = Config.SUPPORT_USERNAME.lstrip("@").strip() or "admin"
    return f"https://t.me/{uname}"


def home_keyboard(user_id: int) -> InlineKeyboardMarkup:
    rows = [
        [btn("Purchase Accounts", "shop:list", emoji_id=EMOJI_SHOP, green=True)],
        [
            btn("My Wallet", "wallet:info", emoji_id=EMOJI_WALLET, green=True),
            btn("Deposit (QR / UTR)", "deposit:start", emoji_id=EMOJI_DEPOSIT, green=True),
        ],
        [
            btn("My Orders", "orders:list", emoji_id=EMOJI_ORDERS, green=True),
            btn("SOS Support", url=get_support_link(), emoji_id=EMOJI_SUPPORT, green=True),
        ],
    ]
    if user_id == Config.ADMIN_ID:
        rows.append([btn("Admin Control", "admin:panel", emoji_id=EMOJI_ADMIN, green=True)])
    return markup(rows)


def admin_panel_keyboard() -> InlineKeyboardMarkup:
    return markup(
        [
            [btn("Add Account Stock", "admin:add_start", emoji_id=EMOJI_ADMIN, green=True)],
            [btn("Set Price (Per Account)", "admin:price_list", emoji_id=EMOJI_PRICE, green=True)],
            [btn("Back to Menu", "home", emoji_id=EMOJI_BACK, green=True)],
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
        f"{pe(EMOJI_MAIN, '🚀')} <b>Welcome, {user_doc.get('name')}</b>\n\n"
        f"{pe(EMOJI_SHOP, '🛒')} Browse verified Telegram accounts with instant delivery.\n"
        f"{pe(EMOJI_WALLET, '👛')} <b>Wallet Balance:</b> <code>₹{user_doc.get('balance', 0.0):.2f}</code>\n\n"
        f"{pe(EMOJI_MAIN, '✦')} Select an option below:",
        reply_markup=home_keyboard(uid),
    )


@app.on_message(filters.command("cancel"))
async def cancel_cmd(_, message):
    uid = message.from_user.id
    await cleanup_admin_client(uid)
    USER_STATE.pop(uid, None)
    await message.reply_text(
        f"{pe(EMOJI_NO, '❌')} Process cancelled.",
        reply_markup=home_keyboard(uid),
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
                await message.reply_text(f"{pe(EMOJI_NO, '❌')} Valid price daalein (jaise <code>45</code>):")
                return

            sid = st["target_stock_id"]
            ok = set_stock_item_price(sid, new_price)
            ADMIN_STATE.pop(uid, None)
            if ok:
                await message.reply_text(
                    f"{pe(EMOJI_OK, '✅')} Account price updated: <b>₹{new_price:.2f}</b>",
                    reply_markup=admin_panel_keyboard(),
                )
            else:
                await message.reply_text(
                    f"{pe(EMOJI_NO, '❌')} Price update failed.",
                    reply_markup=admin_panel_keyboard(),
                )
            return

        if step == "country":
            st["country"] = txt
            st["step"] = "category"
            await message.reply_text(f"{pe(EMOJI_ADMIN, '👑')} <b>Category / Title</b> bhejein:")
            return

        if step == "category":
            st["category"] = txt
            st["step"] = "price"
            await message.reply_text(f"{pe(EMOJI_PRICE, '💰')} Is account ka <b>Price (₹)</b> bhejein:")
            return

        if step == "price":
            try:
                st["price"] = float(txt)
            except ValueError:
                await message.reply_text(f"{pe(EMOJI_NO, '❌')} Sahi number me price bhejein:")
                return
            st["step"] = "phone"
            await message.reply_text(f"{pe(EMOJI_MAIN, '📱')} Account ka <b>Phone Number</b> bhejein (<code>+91...</code>):")
            return

        if step == "phone":
            phone = re.sub(r"[\s\-()]", "", txt)
            if not phone.startswith("+"):
                phone = f"+{phone}"
            m = await message.reply_text(f"{pe(EMOJI_OTP, '🔐')} OTP bhej raha hoon...")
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
                await m.edit_text(f"{pe(EMOJI_NO, '❌')} Invalid phone number.", reply_markup=admin_panel_keyboard())
                return
            except Exception as e:
                await cleanup_admin_client(uid)
                await m.edit_text(f"{pe(EMOJI_NO, '❌')} Error: <code>{e}</code>", reply_markup=admin_panel_keyboard())
                return
            st["client"] = client
            st["phone"] = phone
            st["hash"] = sent.phone_code_hash
            st["step"] = "otp"
            await m.edit_text(f"{pe(EMOJI_OTP, '🔐')} <code>{phone}</code> par OTP bheja gaya. <b>OTP</b> bhejein:")
            return

        if step == "otp":
            otp = re.sub(r"\s+", "", txt)
            m = await message.reply_text(f"{pe(EMOJI_OTP, '🔐')} OTP verify kar raha hoon...")
            try:
                await st["client"].sign_in(st["phone"], st["hash"], otp)
            except PhoneCodeInvalid:
                await m.edit_text(f"{pe(EMOJI_NO, '❌')} Galat OTP. Dobara bhejein:")
                return
            except PhoneCodeExpired:
                await cleanup_admin_client(uid)
                await m.edit_text(f"{pe(EMOJI_NO, '❌')} OTP expire ho gaya.", reply_markup=admin_panel_keyboard())
                return
            except SessionPasswordNeeded:
                st["step"] = "2fa"
                await m.edit_text(f"{pe(EMOJI_ADMIN, '🔑')} Is account par <b>2FA Password</b> laga hai. Password bhejein:")
                return
            except Exception as e:
                await cleanup_admin_client(uid)
                await m.edit_text(f"{pe(EMOJI_NO, '❌')} Login error: <code>{e}</code>", reply_markup=admin_panel_keyboard())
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
                f"{pe(EMOJI_OK, '✅')} <b>Stock Added!</b>\n"
                f"{pe(EMOJI_MAIN, '📱')} Phone: <code>{final_phone}</code>\n"
                f"{pe(EMOJI_PRICE, '💰')} Price: <code>₹{st['price']:.2f}</code>\n"
                f"{pe(EMOJI_ORDERS, '📦')} ID: <code>{sid}</code>",
                reply_markup=admin_panel_keyboard(),
            )
            return

        if step == "2fa":
            pw = txt
            m = await message.reply_text(f"{pe(EMOJI_ADMIN, '🔑')} 2FA check aur stock save kar raha hoon...")
            try:
                await st["client"].check_password(pw)
                me = await st["client"].get_me()
                s_str = await st["client"].export_session_string()
                final_phone = me.phone_number or st["phone"]
            except Exception as e:
                await m.edit_text(f"{pe(EMOJI_NO, '❌')} 2FA error: <code>{e}</code>\nDobara password bhejein:")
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
                f"{pe(EMOJI_OK, '✅')} <b>Stock + 2FA Saved!</b>\n"
                f"{pe(EMOJI_MAIN, '📱')} Phone: <code>{final_phone}</code>\n"
                f"{pe(EMOJI_PRICE, '💰')} Price: <code>₹{st['price']:.2f}</code>\n"
                f"{pe(EMOJI_ORDERS, '📦')} ID: <code>{sid}</code>",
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
                await message.reply_text(f"{pe(EMOJI_NO, '❌')} Valid amount bhejein (jaise <code>50</code>):")
                return

            ust["amount"] = amt
            ust["step"] = "qr_ready"
            qr_img = generate_upi_qr_bytes(Config.UPI_ID, Config.STORE_NAME, amt)
            await message.reply_photo(
                photo=qr_img,
                caption=(
                    f"{pe(EMOJI_DEPOSIT, '💳')} <b>QR Payment — ₹{amt:.2f}</b>\n\n"
                    f"{pe(EMOJI_WALLET, '👛')} <b>UPI ID:</b> <code>{Config.UPI_ID}</code>\n"
                    f"{pe(EMOJI_PRICE, '💰')} <b>Amount:</b> <code>₹{amt:.2f}</code>\n\n"
                    f"{pe(EMOJI_OTP, '🔐')} QR scan karke payment karein aur neeche <b>Enter UTR</b> button dabayein."
                ),
                reply_markup=markup(
                    [
                        [btn("Enter UTR", "utr:enter", emoji_id=EMOJI_DEPOSIT, green=True)],
                        [btn("Back to Menu", "home", emoji_id=EMOJI_BACK, green=True)],
                    ]
                ),
            )
            return

        if ust["step"] == "await_utr":
            amt = ust.get("amount")
            utr = re.sub(r"\s+", "", txt)

            if not re.fullmatch(r"\d{12}", utr):
                await message.reply_text(
                    f"{pe(EMOJI_NO, '❌')} <b>UTR Declined:</b> Valid <b>12-digit UTR</b> number daalein.\n"
                    f"{pe(EMOJI_OTP, '🔐')} Dobara try karne ke liye <b>Enter UTR</b> dabayein:",
                    reply_markup=markup(
                        [
                            [btn("Enter UTR", "utr:enter", emoji_id=EMOJI_DEPOSIT, green=True)],
                            [btn("Back to Menu", "home", emoji_id=EMOJI_BACK, green=True)],
                        ]
                    ),
                )
                return

            if not amt or float(amt) <= 0:
                USER_STATE.pop(uid, None)
                await message.reply_text(
                    f"{pe(EMOJI_NO, '❌')} <b>UTR Declined:</b> Active QR payment session nahi mila.",
                    reply_markup=home_keyboard(uid),
                )
                return

            USER_STATE.pop(uid, None)
            utr_id, status = lock_and_submit_utr(uid, utr, float(amt), Config.UPI_ID)
            if status != "ok":
                await message.reply_text(
                    f"{pe(EMOJI_NO, '❌')} <b>UTR Declined:</b> UTR <code>{utr}</code> pehle se use ho chuka hai.",
                    reply_markup=home_keyboard(uid),
                )
                return

            await message.reply_text(
                f"{pe(EMOJI_OK, '✅')} <b>UTR Accepted for Verification</b>\n\n"
                f"{pe(EMOJI_OTP, '🔐')} <b>UTR:</b> <code>{utr}</code>\n"
                f"{pe(EMOJI_PRICE, '💰')} <b>Amount:</b> <code>₹{float(amt):.2f}</code>\n"
                f"{pe(EMOJI_WALLET, '👛')} <b>UPI ID:</b> <code>{Config.UPI_ID}</code>",
                reply_markup=home_keyboard(uid),
            )
            if Config.ADMIN_ID:
                await app.send_message(
                    Config.ADMIN_ID,
                    f"{pe(EMOJI_DEPOSIT, '💳')} <b>New UTR Request</b>\n"
                    f"{pe(EMOJI_MAIN, '👤')} User: <code>{uid}</code>\n"
                    f"{pe(EMOJI_OTP, '🔐')} UTR: <code>{utr}</code>\n"
                    f"{pe(EMOJI_PRICE, '💰')} Amount: <code>₹{float(amt):.2f}</code>",
                    reply_markup=markup(
                        [
                            [
                                btn("Approve UTR", f"utr:ok:{utr_id}", emoji_id=EMOJI_OK, green=True),
                                btn("Decline UTR", f"utr:no:{utr_id}", emoji_id=EMOJI_NO, green=True),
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
            f"{pe(EMOJI_MAIN, '🚀')} <b>{Config.STORE_NAME}</b>\n"
            f"{pe(EMOJI_WALLET, '👛')} <b>Wallet Balance:</b> <code>₹{u.get('balance', 0.0):.2f}</code>",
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
            f"{pe(EMOJI_DEPOSIT, '💳')} <b>Enter UTR (₹{float(ust['amount']):.2f})</b>\n\n"
            f"{pe(EMOJI_WALLET, '👛')} Apne <code>{Config.UPI_ID}</code> payment ka <b>12-digit UTR</b> bhejein:"
        )
        await query.answer()

    elif data == "admin:panel" and uid == Config.ADMIN_ID:
        await query.message.edit_text(
            f"{pe(EMOJI_ADMIN, '👑')} <b>Admin Control Panel</b>\n"
            f"{pe(EMOJI_PRICE, '💰')} Stock add karein ya har account ka alag price set karein:",
            reply_markup=admin_panel_keyboard(),
        )
        await query.answer()

    elif data == "admin:price_list" and uid == Config.ADMIN_ID:
        items = list_available_stock()
        if not items:
            await query.message.edit_text(
                f"{pe(EMOJI_NO, '❌')} Koi available account stock me nahi hai.",
                reply_markup=admin_panel_keyboard(),
            )
            await query.answer()
            return

        rows = []
        for it in items:
            sid = str(it["_id"])
            label = f"₹{float(it['price']):.0f} | {it['country']} | {it['phone']}"
            rows.append([btn(label, f"admin:setprice:{sid}", emoji_id=EMOJI_PRICE, green=True)])
        rows.append([btn("Back", "admin:panel", emoji_id=EMOJI_BACK, green=True)])
        await query.message.edit_text(
            f"{pe(EMOJI_PRICE, '💰')} <b>Select Account to Set Custom Price:</b>",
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
            f"{pe(EMOJI_PRICE, '💰')} <b>Set Price for Account</b>\n\n"
            f"{pe(EMOJI_MAIN, '📱')} <b>Phone:</b> <code>{acc['phone']}</code>\n"
            f"{pe(EMOJI_SHOP, '🛒')} <b>Country/Type:</b> <code>{acc['country']} | {acc['category_title']}</code>\n"
            f"{pe(EMOJI_PRICE, '💰')} <b>Current Price:</b> <code>₹{float(acc['price']):.2f}</code>\n\n"
            f"{pe(EMOJI_OTP, '🔐')} Naya price (₹) bhejein:",
        )
        await query.answer()

    elif data == "wallet:info":
        u = get_or_create_user(uid)
        await query.message.edit_text(
            f"{pe(EMOJI_WALLET, '👛')} <b>My Wallet</b>\n"
            f"{pe(EMOJI_PRICE, '💰')} Balance: <code>₹{u.get('balance', 0.0):.2f}</code>",
            reply_markup=markup(
                [
                    [btn("Deposit (QR / UTR)", "deposit:start", emoji_id=EMOJI_DEPOSIT, green=True)],
                    [btn("Back", "home", emoji_id=EMOJI_BACK, green=True)],
                ]
            ),
        )
        await query.answer()

    elif data == "deposit:start":
        USER_STATE[uid] = {"step": "deposit_amount"}
        await query.message.edit_text(
            f"{pe(EMOJI_DEPOSIT, '💳')} <b>Deposit Balance</b>\n"
            f"{pe(EMOJI_PRICE, '💰')} Kitna amount (₹) add karna hai? Number bhejein:",
            reply_markup=markup([[btn("Back", "home", emoji_id=EMOJI_BACK, green=True)]]),
        )
        await query.answer()

    elif data == "shop:list":
        items = list_available_stock()
        if not items:
            await query.message.edit_text(
                f"{pe(EMOJI_NO, '❌')} Stock me koi account available nahi hai.",
                reply_markup=markup([[btn("Back", "home", emoji_id=EMOJI_BACK, green=True)]]),
            )
            await query.answer()
            return

        rows = []
        for it in items:
            sid = str(it["_id"])
            label = f"{it['country']} | {it['category_title']} — ₹{float(it['price']):.0f}"
            rows.append([btn(label, f"buyacc:{sid}", emoji_id=EMOJI_SHOP, green=True)])
        rows.append([btn("Back", "home", emoji_id=EMOJI_BACK, green=True)])
        await query.message.edit_text(
            f"{pe(EMOJI_SHOP, '🛒')} <b>Available Accounts:</b>",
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
                f"{pe(EMOJI_NO, '❌')} <b>Insufficient Wallet Balance!</b>\n\n"
                f"{pe(EMOJI_SHOP, '🛒')} Item: <code>{acc['country']} | {acc['category_title']}</code>\n"
                f"{pe(EMOJI_PRICE, '💰')} Price: <code>₹{price:.2f}</code>\n"
                f"{pe(EMOJI_WALLET, '👛')} Your Balance: <code>₹{u.get('balance', 0.0):.2f}</code>\n\n"
                f"{pe(EMOJI_DEPOSIT, '💳')} Pehle QR scan karke deposit karein:",
                reply_markup=markup(
                    [
                        [btn("Deposit (QR / UTR)", "deposit:start", emoji_id=EMOJI_DEPOSIT, green=True)],
                        [btn("Back", "shop:list", emoji_id=EMOJI_BACK, green=True)],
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
                f"{pe(EMOJI_NO, '❌')} Account unavailable ho gaya, balance wapas add kar diya gaya hai.",
                reply_markup=home_keyboard(uid),
            )
            await query.answer()
            return

        order_id = create_order_record(uid, claimed)
        await query.message.edit_text(
            f"{pe(EMOJI_OK, '✅')} <b>Account Purchased!</b>\n\n"
            f"{pe(EMOJI_ORDERS, '📦')} <b>Order ID:</b> <code>{order_id}</code>\n"
            f"{pe(EMOJI_MAIN, '📱')} <b>Phone Number:</b> <code>{claimed['phone']}</code>\n"
            f"{pe(EMOJI_SHOP, '🛒')} <b>Country/Type:</b> <code>{claimed['country']} | {claimed['category_title']}</code>\n"
            f"{pe(EMOJI_PRICE, '💰')} <b>Paid:</b> <code>₹{price:.2f}</code>",
            reply_markup=markup(
                [
                    [btn("Get OTP & 2FA", f"getotp:{sid}", emoji_id=EMOJI_OTP, green=True)],
                    [btn("Main Menu", "home", emoji_id=EMOJI_BACK, green=True)],
                ]
            ),
        )
        await query.answer()

    elif data == "orders:list":
        orders = list_user_orders(uid)
        if not orders:
            await query.message.edit_text(
                f"{pe(EMOJI_ORDERS, '📦')} Aapne abhi tak koi account buy nahi kiya hai.",
                reply_markup=markup([[btn("Back", "home", emoji_id=EMOJI_BACK, green=True)]]),
            )
            await query.answer()
            return

        rows = []
        for o in orders:
            rows.append(
                [btn(f"{o['phone']} (₹{o['price']:.0f})", f"getotp:{o['stock_id']}", emoji_id=EMOJI_ORDERS, green=True)]
            )
        rows.append([btn("Back", "home", emoji_id=EMOJI_BACK, green=True)])
        await query.message.edit_text(
            f"{pe(EMOJI_ORDERS, '📦')} <b>My Orders:</b>",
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
            await query.message.reply_text(f"{pe(EMOJI_NO, '❌')} Error: <code>{e}</code>")
            return

        pw_text = f"<code>{pw_2fa}</code>" if pw_2fa else "<code>Not Set</code>"
        await query.message.reply_text(
            f"{pe(EMOJI_OTP, '🔐')} <b>Account Credentials (<code>{acc['phone']}</code>)</b>\n\n"
            f"{pe(EMOJI_OTP, '🔐')} <b>OTP:</b> <code>{otp_code or 'Not found yet'}</code>\n"
            f"{pe(EMOJI_ADMIN, '🔑')} <b>2FA Password:</b> {pw_text}\n"
            f"{pe(EMOJI_ORDERS, '📦')} <code>{raw_text[:200]}</code>"
        )

    elif data == "admin:add_start" and uid == Config.ADMIN_ID:
        await cleanup_admin_client(uid)
        ADMIN_STATE[uid] = {"step": "country"}
        await query.message.edit_text(
            f"{pe(EMOJI_ADMIN, '👑')} <b>Add Stock (Step 1/5)</b>\n"
            f"{pe(EMOJI_SHOP, '🛒')} Country ka naam bhejein:"
        )
        await query.answer()

    elif data.startswith("utr:ok:") and uid == Config.ADMIN_ID:
        utr_id = data.split(":", 2)[2]
        req = get_utr_by_id(utr_id)
        if req and req.get("status") == "pending":
            set_utr_status(utr_id, "approved")
            add_balance(int(req["user_id"]), float(req["amount"]))
            await query.message.edit_text(
                f"{pe(EMOJI_OK, '✅')} Approved UTR <code>{req['utr']}</code> (+₹{req['amount']:.2f})"
            )
            await app.send_message(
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
            await query.message.edit_text(f"{pe(EMOJI_NO, '❌')} Declined UTR <code>{req['utr']}</code>")
            await app.send_message(
                int(req["user_id"]),
                f"{pe(EMOJI_NO, '❌')} Aapka UTR <code>{req['utr']}</code> decline kar diya gaya hai.",
            )
        await query.answer("Declined")


if __name__ == "__main__":
    app.run()
