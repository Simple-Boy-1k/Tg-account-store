import asyncio
import math
import re

try:
    asyncio.get_event_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

from pyrogram import Client, filters
from pyrogram.errors import (
    MessageNotModified,
    PhoneCodeExpired,
    PhoneCodeInvalid,
    PhoneNumberInvalid,
    SessionPasswordNeeded,
)
from config import Config
from crypto_utils import encrypt_text
from db import (
    add_balance, create_order_record, deduct_balance, get_or_create_user,
    get_stock_by_id, get_utr_by_id, grant_account_access, list_active_accounts,
    list_user_orders, lock_and_submit_utr, mark_account_logged_out,
    release_utr_lock, save_direct_account, set_stock_item_price,
    set_utr_status, update_live_name,
)
from helpers import (
    btn, clear_live_cache, detect_country, doc_country_info, doc_phone,
    fetch_live_name, fetch_otp_and_2fa, get_page_live_names,
    logout_session_from_tg, markup, saved_display_name, short_label,
)
from qr import generate_upi_qr_bytes

app = Client(
    "account_store_bot",
    api_id=Config.API_ID, api_hash=Config.API_HASH,
    bot_token=Config.BOT_TOKEN, in_memory=True,
)
USER_STATE, ADMIN_STATE = {}, {}
PAGE_SIZE = 8


def get_support_link() -> str:
    if Config.SUPPORT_URL:
        return Config.SUPPORT_URL
    return f"https://t.me/{Config.SUPPORT_USERNAME.lstrip('@').strip() or 'admin'}"


def home_kb(uid: int):
    rows = [
        [btn("🛒 Purchase Accounts", "shop:p:0:ALL")],
        [btn("💼 My Wallet", "wallet:info"), btn("💳 Deposit (QR/UTR)", "deposit:start")],
        [btn("📦 My Orders", "orders:list"), btn("🆘 SOS Support", url=get_support_link())],
    ]
    if uid == Config.ADMIN_ID:
        rows.append([btn("🛠 Admin Control", "admin:panel")])
    return markup(rows)


def admin_kb():
    return markup([
        [btn("➕ Add Account (Seedha Number)", "admin:add_start")],
        [btn("💰 Set Price (Per Account)", "admin:price:0")],
        [btn("⬅️ Back to Menu", "home")],
    ])


async def cleanup_admin(uid: int):
    st = ADMIN_STATE.pop(uid, None)
    if st and st.get("client"):
        try:
            await st["client"].disconnect()
        except Exception:
            pass


async def render_shop_page(msg, uid: int, page: int = 0, cc: str = "ALL", force: bool = False):
    all_docs = list_active_accounts()
    if cc != "ALL":
        docs = [d for d in all_docs if doc_country_info(d)[0] == cc]
    else:
        docs = all_docs

    if not docs:
        kb = markup([[btn("🌍 All Countries", "shop:p:0:ALL")], [btn("⬅️ Back", "home")]])
        try:
            await msg.edit_text("📭 Is list me koi active account nahi hai.", reply_markup=kb)
        except Exception:
            await msg.reply_text("📭 Is list me koi active account nahi hai.", reply_markup=kb)
        return

    total_pages = max(1, math.ceil(len(docs) / PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    page_docs = docs[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    live_map = await get_page_live_names(page_docs, force=force)

    rows, buf = [], []
    for d in page_docs:
        sid = str(d["_id"])
        live, ok = live_map.get(sid, (saved_display_name(d), None))
        if ok is True and live != d.get("live_name"):
            update_live_name(sid, live)
        _, _, flag = doc_country_info(d)
        disp = f"{live}" if ok is not False else f"⚠{live}"
        label = short_label(flag, disp, float(d.get("price", 0.0)))
        buf.append(btn(label, f"acc:{sid}:{page}:{cc}"))
        if len(buf) == 2:
            rows.append(buf)
            buf = []
    if buf:
        rows.append(buf)

    nav = []
    if page > 0:
        nav.append(btn("⬅ Prev", f"shop:p:{page - 1}:{cc}"))
    nav.append(btn(f"{page + 1}/{total_pages}", "noop"))
    if page < total_pages - 1:
        nav.append(btn("Next ➡", f"shop:p:{page + 1}:{cc}"))
    rows.append(nav)
    rows.append([btn("🔄 Refresh Live", f"shop:r:{page}:{cc}"), btn("🌍 Country", "shop:countries")])
    rows.append([btn("🏠 Main Menu", "home")])

    title_cc = "All" if cc == "ALL" else cc
    text = (
        f"🛒 **Accounts ({len(docs)}) — {title_cc}**\n"
        f"📄 Page `{page + 1}/{total_pages}` | Live names active\n"
        "Account select karne par pehle **Confirm** aayega:"
    )
    try:
        await msg.edit_text(text, reply_markup=markup(rows))
    except MessageNotModified:
        pass
    except Exception:
        await msg.reply_text(text, reply_markup=markup(rows))


@app.on_message(filters.command("start"))
async def start_cmd(_, message):
    uid = message.from_user.id
    await cleanup_admin(uid)
    USER_STATE.pop(uid, None)
    u = get_or_create_user(uid, message.from_user.first_name or "User")
    await message.reply_text(
        f"🏠 **Welcome, {u.get('name')}**\n\n"
        f"Verified Telegram accounts — live names & instant OTP.\n"
        f"💰 **Wallet Balance:** `₹{u.get('balance', 0.0):.2f}`",
        reply_markup=home_kb(uid),
    )


@app.on_message(filters.command("cancel"))
async def cancel_cmd(_, message):
    uid = message.from_user.id
    await cleanup_admin(uid)
    USER_STATE.pop(uid, None)
    await message.reply_text("❌ Cancelled.", reply_markup=home_kb(uid))


async def _finish_admin_login(msg_obj, uid: int, cli: Client, fallback_phone: str, pw: str):
    me = await cli.get_me()
    s_str = await cli.export_session_string()
    raw_p = me.phone_number or fallback_phone
    phone = raw_p if raw_p.startswith("+") else f"+{raw_p}"
    live_name = " ".join(filter(None, [me.first_name, me.last_name])).strip() or phone
    cc, c_name, flag = detect_country(phone)
    await cleanup_admin(uid)
    sid = save_direct_account(
        phone=phone, country_code=cc, country=c_name, flag=flag,
        tg_user_id=me.id, live_name=live_name,
        encrypted_session=encrypt_text(s_str),
        encrypted_2fa=encrypt_text(pw) if pw else "",
    )
    clear_live_cache([sid])
    kb = markup([
        [btn("💰 Set Price", f"admin:setp:{sid}"), btn("➕ Add Another", "admin:add_start")],
        [btn("🛠 Admin Panel", "admin:panel")],
    ])
    await msg_obj.edit_text(
        f"✅ **Account Saved in Bot!**\n\n"
        f"• **Live Name:** `{live_name}`\n"
        f"• **Country:** {flag} `{c_name}`\n"
        f"• **Phone:** `{phone}`\n"
        f"• **2FA:** `{'Saved' if pw else 'None'}`\n"
        f"• **Price:** `FREE` (chahein to Set Price se badlein)",
        reply_markup=kb,
    )


async def handle_admin_text(message, uid: int, txt: str):
    st = ADMIN_STATE[uid]
    step = st["step"]

    if step == "set_item_price":
        try:
            new_p = float(txt)
            if new_p < 0:
                raise ValueError()
        except ValueError:
            await message.reply_text("❌ Valid number me price bhejein (jaise `0` ya `48`):")
            return
        ok = set_stock_item_price(st["target_sid"], new_p)
        ADMIN_STATE.pop(uid, None)
        lbl = "FREE" if new_p <= 0 else f"₹{new_p:.2f}"
        await message.reply_text(
            f"✅ Price updated: **{lbl}**" if ok else "❌ Update failed.",
            reply_markup=admin_kb(),
        )
        return

    if step == "phone":
        phone = re.sub(r"[\s\-()]", "", txt)
        if not phone.startswith("+"):
            phone = f"+{phone}"
        m = await message.reply_text("📲 OTP bhej raha hoon...")
        cli = Client(f"login_{uid}_{re.sub(r'\\D', '', phone)}", api_id=Config.API_ID, api_hash=Config.API_HASH, in_memory=True)
        try:
            await cli.connect()
            sent = await cli.send_code(phone)
        except PhoneNumberInvalid:
            await cleanup_admin(uid)
            await m.edit_text("❌ Invalid phone number.", reply_markup=admin_kb())
            return
        except Exception as e:
            await cleanup_admin(uid)
            await m.edit_text(f"❌ Error: `{e}`", reply_markup=admin_kb())
            return
        st.update({"client": cli, "phone": phone, "hash": sent.phone_code_hash, "step": "otp"})
        await m.edit_text(f"✉️ `{phone}` par OTP bheja gaya.\n🔢 Ab **OTP** bhejein:")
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
            await cleanup_admin(uid)
            await m.edit_text("⌛ OTP expire ho gaya.", reply_markup=admin_kb())
            return
        except SessionPasswordNeeded:
            st["step"] = "2fa"
            await m.edit_text("🔑 Is account par **2FA Password** laga hai. Password bhejein:")
            return
        except Exception as e:
            await cleanup_admin(uid)
            await m.edit_text(f"❌ Login error: `{e}`", reply_markup=admin_kb())
            return
        await _finish_admin_login(m, uid, st["client"], st["phone"], "")
        return

    if step == "2fa":
        m = await message.reply_text("🔑 2FA check aur save kar raha hoon...")
        try:
            await st["client"].check_password(txt)
        except Exception as e:
            await m.edit_text(f"❌ Galat 2FA ya error: `{e}`\nDobara bhejein (ya `/cancel`):")
            return
        await _finish_admin_login(m, uid, st["client"], st["phone"], txt)


@app.on_message(filters.private & filters.text)
async def text_router(_, message):
    uid = message.from_user.id
    txt = message.text.strip()
    if txt.startswith("/"):
        return
    if uid == Config.ADMIN_ID and uid in ADMIN_STATE:
        await handle_admin_text(message, uid, txt)
        return
    ust = USER_STATE.get(uid)
    if not ust:
        return
    if ust["step"] == "deposit_amount":
        try:
            amt = float(txt)
            if amt <= 0:
                raise ValueError()
        except ValueError:
            await message.reply_text("❌ Valid amount bhejein (jaise `50`):")
            return
        ust.update({"amount": amt, "step": "qr_ready"})
        qr_img = generate_upi_qr_bytes(Config.UPI_ID, Config.STORE_NAME, amt)
        await message.reply_photo(
            photo=qr_img,
            caption=f"💳 **QR Payment — ₹{amt:.2f}**\n• UPI: `{Config.UPI_ID}`\n\nPay karke **Enter UTR** dabayein:",
            reply_markup=markup([[btn("✍️ Enter UTR", "utr:enter")], [btn("⬅ Back", "home")]]),
        )
    elif ust["step"] == "await_utr":
        utr = re.sub(r"\s+", "", txt)
        if not re.fullmatch(r"\d{12}", utr):
            await message.reply_text(
                "❌ **UTR Declined:** Valid 12-digit UTR bhejein.",
                reply_markup=markup([[btn("✍️ Enter UTR", "utr:enter")], [btn("⬅ Back", "home")]]),
            )
            return
        amt = float(ust.get("amount", 0))
        USER_STATE.pop(uid, None)
        utr_id, status = lock_and_submit_utr(uid, utr, amt, Config.UPI_ID)
        if status != "ok":
            await message.reply_text(f"❌ **UTR Declined:** `{utr}` pehle hi use ho chuka hai.", reply_markup=home_kb(uid))
            return
        await message.reply_text(f"✅ **UTR Submitted:** `{utr}` (`₹{amt:.2f}`)", reply_markup=home_kb(uid))
        if Config.ADMIN_ID:
            await app.send_message(
                Config.ADMIN_ID,
                f"🧾 **UTR Request**\n• User: `{uid}`\n• UTR: `{utr}`\n• Amt: `₹{amt:.2f}`",
                reply_markup=markup([[btn("✅ Approve", f"utr:ok:{utr_id}"), btn("❌ Decline", f"utr:no:{utr_id}")]]),
            )


async def handle_account_cb(query, uid: int, data: str):
    parts = data.split(":")
    cmd, sid = parts[0], parts[1]
    page = int(parts[2]) if len(parts) > 2 else 0
    cc = parts[3] if len(parts) > 3 else "ALL"
    acc = get_stock_by_id(sid)
    if not acc or acc.get("status") == "logged_out":
        await query.answer("Account logged out ya nahi mila.", show_alert=True)
        return

    if cmd == "acc":
        await query.answer("Checking live name...")
        live, ok = await fetch_live_name(acc, force=True)
        if ok is True and live != acc.get("live_name"):
            update_live_name(sid, live)
        _, c_name, flag = doc_country_info(acc)
        price = float(acc.get("price", 0.0))
        p_txt = "FREE" if price <= 0 else f"₹{price:.2f}"
        sess_txt = "🟢 Active" if ok is True else ("🔴 Revoked/Expired" if ok is False else "🟡 Check later")
        await query.message.edit_text(
            f"⚠️ **Confirm Account**\n\n"
            f"• **Live Name:** `{live}`\n"
            f"• **Country:** {flag} `{c_name}`\n"
            f"• **Price:** `{p_txt}`\n"
            f"• **Bot Session:** {sess_txt}\n\n"
            "Galti se click ho gaya ho to **Cancel** dabayein.\nNumber dekhne ke liye **Confirm** dabayein:",
            reply_markup=markup([
                [btn("✅ Confirm & Get Number", f"cnf:{sid}:{page}:{cc}")],
                [btn("❌ Cancel", f"shop:p:{page}:{cc}")],
            ]),
        )
    elif cmd == "cnf":
        price = float(acc.get("price", 0.0))
        has_access = uid == Config.ADMIN_ID or uid in acc.get("access_users", []) or acc.get("buyer_id") == uid
        if price > 0 and not has_access:
            if not deduct_balance(uid, price):
                u = get_or_create_user(uid)
                await query.message.edit_text(
                    f"❌ **Low Balance!** Need `₹{price:.2f}`, you have `₹{u.get('balance', 0.0):.2f}`.",
                    reply_markup=markup([[btn("💳 Deposit", "deposit:start")], [btn("⬅ Back", f"shop:p:{page}:{cc}")]]),
                )
                await query.answer()
                return
        live = saved_display_name(acc)
        grant_account_access(sid, uid)
        if not has_access:
            create_order_record(uid, acc, live)
        phone = doc_phone(acc)
        _, c_name, flag = doc_country_info(acc)
        await query.message.edit_text(
            f"📱 **Account Number Ready**\n\n"
            f"• **Live Name:** `{live}`\n"
            f"• **Country:** {flag} `{c_name}`\n"
            f"• **Phone Number:** `{phone}`\n\n"
            "Device me login karne ke baad bhi ye account **bot me saved rahega** "
            "aur dubara OTP aa sakta hai (jab tak **Logout From Bot** na karein).",
            reply_markup=markup([
                [btn("📩 Get OTP & 2FA", f"getotp:{sid}:{page}:{cc}")],
                [btn("🚪 Logout From Bot", f"lgo:{sid}:{page}:{cc}")],
                [btn("⬅ Back to List", f"shop:p:{page}:{cc}")],
            ]),
        )
        await query.answer()
    elif cmd == "getotp":
        await query.answer("Fetching live OTP...")
        try:
            otp, raw_txt, pw, live = await fetch_otp_and_2fa(acc)
            if live != acc.get("live_name"):
                update_live_name(sid, live)
        except Exception as e:
            await query.message.reply_text(f"❌ OTP error: `{e}`")
            return
        pw_txt = f"`{pw}`" if pw else "`Not Set`"
        await query.message.reply_text(
            f"🔑 **OTP & 2FA ({live})**\n"
            f"• **Phone:** `{doc_phone(acc)}`\n"
            f"• **OTP:** `{otp or 'Abhi nahi aaya'}`\n"
            f"• **2FA:** {pw_txt}\n\n"
            f"📩 `{raw_txt[:220]}`",
            reply_markup=markup([
                [btn("🔄 Refresh OTP", f"getotp:{sid}:{page}:{cc}")],
                [btn("🚪 Logout From Bot", f"lgo:{sid}:{page}:{cc}")],
            ]),
        )
    elif cmd == "lgo":
        await query.message.edit_text(
            f"🚪 **Logout Confirmation**\n\n"
            f"Kya aap `{saved_display_name(acc)}` (`{doc_phone(acc)}`) ko bot se **Logout** karna chahte hain?\n"
            "Logout karne ke baad bot is number ka OTP nahi padh payega.",
            reply_markup=markup([
                [btn("✅ Yes, Logout", f"lgok:{sid}:{page}:{cc}")],
                [btn("❌ No, Keep Saved", f"cnf:{sid}:{page}:{cc}")],
            ]),
        )
        await query.answer()
    elif cmd == "lgok":
        await query.answer("Logging out...")
        await logout_session_from_tg(acc)
        mark_account_logged_out(sid)
        clear_live_cache([sid])
        await query.message.edit_text(
            f"✅ `{saved_display_name(acc)}` bot se logout ho gaya.",
            reply_markup=markup([[btn("⬅ Back to List", f"shop:p:{page}:{cc}")]]),
        )


@app.on_callback_query()
async def cb_router(_, query):
    uid = query.from_user.id
    data = query.data
    get_or_create_user(uid, query.from_user.first_name or "User")

    if data == "noop":
        await query.answer()
    elif data == "home":
        u = get_or_create_user(uid)
        await query.message.edit_text(
            f"🏠 **{Config.STORE_NAME}**\n💰 **Wallet:** `₹{u.get('balance', 0.0):.2f}`",
            reply_markup=home_kb(uid),
        )
        await query.answer()
    elif data.startswith(("acc:", "cnf:", "getotp:", "lgo:", "lgok:")):
        await handle_account_cb(query, uid, data)
    elif data.startswith("shop:p:"):
        _, _, p, cc = data.split(":", 3)
        await query.answer()
        await render_shop_page(query.message, uid, int(p), cc, force=False)
    elif data.startswith("shop:r:"):
        _, _, p, cc = data.split(":", 3)
        await query.answer("Refreshing live names...")
        await render_shop_page(query.message, uid, int(p), cc, force=True)
    elif data == "shop:countries":
        counts = {}
        for d in list_active_accounts():
            cc, name, flag = doc_country_info(d)
            counts[cc] = (name, flag, counts.get(cc, ("", "", 0))[2] + 1)
        rows, buf = [[btn(f"🌐 All ({sum(v[2] for v in counts.values())})", "shop:p:0:ALL")]], []
        for cc, (name, flag, cnt) in sorted(counts.items()):
            buf.append(btn(f"{flag} {name} ({cnt})", f"shop:p:0:{cc}"))
            if len(buf) == 2:
                rows.append(buf)
                buf = []
        if buf:
            rows.append(buf)
        rows.append([btn("⬅ Back", "shop:p:0:ALL")])
        await query.message.edit_text("🌍 **Select Country:**", reply_markup=markup(rows))
        await query.answer()
    elif data == "wallet:info":
        u = get_or_create_user(uid)
        await query.message.edit_text(
            f"💼 **My Wallet:** `₹{u.get('balance', 0.0):.2f}`",
            reply_markup=markup([[btn("💳 Deposit", "deposit:start")], [btn("⬅ Back", "home")]]),
        )
        await query.answer()
    elif data == "deposit:start":
        USER_STATE[uid] = {"step": "deposit_amount"}
        await query.message.edit_text("💳 Kitna amount (`₹`) add karna hai? Number bhejein:", reply_markup=markup([[btn("⬅ Back", "home")]]))
        await query.answer()
    elif data == "utr:enter":
        ust = USER_STATE.get(uid)
        if not ust or not ust.get("amount"):
            await query.answer("Pehle Deposit start karein.", show_alert=True)
            return
        ust["step"] = "await_utr"
        await query.message.reply_text("✍️ **12-digit UTR** bhejein:")
        await query.answer()
    elif data == "orders:list":
        orders = list_user_orders(uid)
        if not orders:
            await query.message.edit_text("📦 Abhi koi order nahi hai.", reply_markup=markup([[btn("⬅ Back", "home")]]))
            await query.answer()
            return
        rows = []
        for o in orders:
            acc = get_stock_by_id(o["stock_id"])
            if not acc or acc.get("status") == "logged_out":
                continue
            rows.append([btn(f"📱 {saved_display_name(acc)}", f"cnf:{o['stock_id']}:0:ALL")])
        rows.append([btn("⬅ Back", "home")])
        await query.message.edit_text("📦 **My Accounts (Tap for OTP & Logout):**", reply_markup=markup(rows))
        await query.answer()
    elif data == "admin:panel" and uid == Config.ADMIN_ID:
        await query.message.edit_text("🛠 **Admin Control Panel**", reply_markup=admin_kb())
        await query.answer()
    elif data == "admin:add_start" and uid == Config.ADMIN_ID:
        await cleanup_admin(uid)
        ADMIN_STATE[uid] = {"step": "phone"}
        await query.message.edit_text(
            "📱 **Add Account — Seedha Number Bhejein**\n"
            "Name/country nahi maangega — auto-detect hoga (jaise `+919876543210`):"
        )
        await query.answer()
    elif data.startswith("admin:price:") and uid == Config.ADMIN_ID:
        page = int(data.split(":")[2])
        docs = list_active_accounts()
        tp = max(1, math.ceil(len(docs) / PAGE_SIZE))
        page = max(0, min(page, tp - 1))
        rows, buf = [], []
        for d in docs[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]:
            _, _, flag = doc_country_info(d)
            buf.append(btn(short_label(flag, saved_display_name(d), float(d.get("price", 0.0))), f"admin:setp:{str(d['_id'])}"))
            if len(buf) == 2:
                rows.append(buf)
                buf = []
        if buf:
            rows.append(buf)
        nav = []
        if page > 0:
            nav.append(btn("⬅ Prev", f"admin:price:{page - 1}"))
        nav.append(btn(f"{page + 1}/{tp}", "noop"))
        if page < tp - 1:
            nav.append(btn("Next ➡", f"admin:price:{page + 1}"))
        rows.append(nav)
        rows.append([btn("⬅ Back", "admin:panel")])
        await query.message.edit_text("💰 **Select Account to Set Price:**", reply_markup=markup(rows))
        await query.answer()
    elif data.startswith("admin:setp:") and uid == Config.ADMIN_ID:
        sid = data.split(":")[2]
        acc = get_stock_by_id(sid)
        if not acc:
            await query.answer("Not found", show_alert=True)
            return
        ADMIN_STATE[uid] = {"step": "set_item_price", "target_sid": sid}
        await query.message.edit_text(
            f"💰 **Set Price**\n• Name: `{saved_display_name(acc)}`\n• Current: `₹{float(acc.get('price', 0.0)):.2f}`\n\n"
            "Naya price bhejein (`0` = FREE):"
        )
        await query.answer()
    elif data.startswith("utr:ok:") and uid == Config.ADMIN_ID:
        utr_id = data.split(":")[2]
        req = get_utr_by_id(utr_id)
        if req and req.get("status") == "pending":
            set_utr_status(utr_id, "approved")
            add_balance(int(req["user_id"]), float(req["amount"]))
            await query.message.edit_text(f"✅ Approved `{req['utr']}` (+₹{req['amount']:.2f})")
            await app.send_message(int(req["user_id"]), f"✅ UTR `{req['utr']}` approved! `+₹{req['amount']:.2f}` added.")
        await query.answer("Approved")
    elif data.startswith("utr:no:") and uid == Config.ADMIN_ID:
        utr_id = data.split(":")[2]
        req = get_utr_by_id(utr_id)
        if req and req.get("status") == "pending":
            set_utr_status(utr_id, "declined")
            release_utr_lock(req.get("utr", ""))
            await query.message.edit_text(f"❌ Declined `{req['utr']}`")
            await app.send_message(int(req["user_id"]), f"❌ UTR `{req['utr']}` declined.")
        await query.answer("Declined")


if __name__ == "__main__":
    app.run()
