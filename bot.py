import asyncio
import math
import re

try:
    asyncio.get_event_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

from pyrogram import Client, filters
from pyrogram.errors import (
    PhoneCodeExpired, PhoneCodeInvalid,
    PhoneNumberInvalid, SessionPasswordNeeded,
)
from config import Config
from crypto_utils import encrypt_text
from db import (
    add_admin, get_stock_by_id, is_admin, list_active_accounts,
    list_admins, mark_account_logged_out, remove_admin,
    save_direct_account, update_live_name,
)
from helpers import (
    api_edit_id, api_edit_msg, api_send, api_send_id,
    btn, clear_live_cache, detect_country, doc_country_info, doc_phone,
    esc, fetch_live_name, fetch_otp_and_2fa, get_page_live_names, inspect_session,
    logout_session_from_tg, markup, saved_display_name, short_label,
)

app = Client(
    "account_store_bot",
    api_id=Config.API_ID, api_hash=Config.API_HASH,
    bot_token=Config.BOT_TOKEN, in_memory=True,
)
STATE = {}
PAGE_SIZE = 8


def is_owner(uid: int) -> bool:
    return int(uid) == int(Config.ADMIN_ID)


def is_allowed(uid: int) -> bool:
    return is_admin(uid)


def home_kb(uid: int):
    rows = [
        [btn("📱 Accounts", "shop:p:0:ALL", style="success")],
        [btn("➕ Add Account", "acc:add", style="primary"), btn("🌍 Countries", "shop:countries", style="primary")],
    ]
    if is_owner(uid):
        rows.append([btn("👑 Admins", "adm:menu", style="danger")])
    return markup(rows)


async def cleanup_state(uid: int):
    st = STATE.pop(uid, None)
    if st and st.get("client"):
        try:
            await st["client"].disconnect()
        except Exception:
            pass


async def render_shop_page(msg, page: int = 0, cc: str = "ALL", force: bool = False):
    all_docs = list_active_accounts()
    docs = all_docs if cc == "ALL" else [d for d in all_docs if doc_country_info(d)[0] == cc]

    if not docs:
        lbl = "USA" if cc == "US" else ("India" if cc == "IN" else cc)
        kb = markup([
            [btn("➕ Add Account", "acc:add", style="success")],
            [btn("🌍 Countries", "shop:countries", style="primary"), btn("🏠 Home", "home", style="danger")],
        ])
        await api_edit_msg(msg, f"<b>No {esc(lbl)} accounts found.</b>", kb)
        return

    total_pages = max(1, math.ceil(len(docs) / PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    page_docs = docs[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    live_map = await get_page_live_names(page_docs, force=force)

    rows, buf = [], []
    for d in page_docs:
        sid = str(d["_id"])
        live, ok, _, _ = live_map.get(sid, (saved_display_name(d), None, "", ""))
        if ok is True and live != d.get("live_name"):
            update_live_name(sid, live)
        _, _, flag = doc_country_info(d)
        bstyle = "danger" if ok is False else ("primary" if ok is None else "success")
        buf.append(btn(short_label(flag, live, doc_phone(d)), f"acc:{sid}:{page}:{cc}", style=bstyle))
        if len(buf) == 2:
            rows.append(buf)
            buf = []
    if buf:
        rows.append(buf)

    nav = []
    if page > 0:
        nav.append(btn("⬅ Prev", f"shop:p:{page - 1}:{cc}", style="primary"))
    nav.append(btn(f"{page + 1}/{total_pages}", "noop", style="primary"))
    if page < total_pages - 1:
        nav.append(btn("Next ➡", f"shop:p:{page + 1}:{cc}", style="primary"))
    rows.append(nav)
    rows.append([btn("🔄 Refresh", f"shop:r:{page}:{cc}", style="success"), btn("🌍 Countries", "shop:countries", style="primary")])
    rows.append([btn("🏠 Home", "home", style="danger")])

    title_cc = "All" if cc == "ALL" else ("USA" if cc == "US" else cc)
    await api_edit_msg(
        msg,
        f"<b>Accounts ({len(docs)}) • {esc(title_cc)}</b>\nPage <code>{page + 1}/{total_pages}</code>",
        markup(rows),
    )


async def render_admin_menu(msg):
    admins = list_admins()
    rows = [[btn("➕ Add Admin", "adm:add", style="success")]]
    for a in admins:
        aid = int(a["_id"])
        rows.append([btn(f"🗑 Remove {aid}", f"adm:del:{aid}", style="danger")])
    rows.append([btn("⬅ Back", "home", style="primary")])
    lines = [f"• <code>{Config.ADMIN_ID}</code> (Owner)"] + [f"• <code>{int(a['_id'])}</code>" for a in admins]
    await api_edit_msg(msg, "<b>Manage Admins</b>\n\n" + "\n".join(lines), markup(rows))


@app.on_message(filters.private & filters.command("start"))
async def start_cmd(_, message):
    uid = message.from_user.id
    if not is_allowed(uid):
        await api_send(uid, "⛔ <b>Private bot.</b> Access denied.")
        return
    await cleanup_state(uid)
    total = len(list_active_accounts())
    await api_send(uid, f"<b>{esc(Config.STORE_NAME)}</b>\nSaved Accounts: <code>{total}</code>", home_kb(uid))


@app.on_message(filters.private & filters.command("cancel"))
async def cancel_cmd(_, message):
    uid = message.from_user.id
    if not is_allowed(uid):
        return
    await cleanup_state(uid)
    await api_send(uid, "Cancelled.", home_kb(uid))


async def _finish_login(uid: int, mid: int, cli: Client, fallback_phone: str, pw: str):
    me = await cli.get_me()
    s_str = await cli.export_session_string()
    raw_p = me.phone_number or fallback_phone
    phone = raw_p if raw_p.startswith("+") else f"+{raw_p}"
    live_name = " ".join(filter(None, [me.first_name, me.last_name])).strip() or phone
    cc, c_name, flag = detect_country(phone)
    await cleanup_state(uid)
    sid = save_direct_account(
        phone=phone, country_code=cc, country=c_name, flag=flag,
        tg_user_id=me.id, live_name=live_name,
        encrypted_session=encrypt_text(s_str),
        encrypted_2fa=encrypt_text(pw) if pw else "",
    )
    clear_live_cache([sid])
    kb = markup([
        [btn("➕ Add Another", "acc:add", style="success"), btn("📱 Accounts", "shop:p:0:ALL", style="primary")],
        [btn("🏠 Home", "home", style="danger")],
    ])
    await api_edit_id(
        uid, mid,
        f"✅ <b>Account Saved</b>\n\n"
        f"• <b>Name:</b> <code>{esc(live_name)}</code>\n"
        f"• <b>Country:</b> {flag} {esc(c_name)}\n"
        f"• <b>Number:</b> <code>{esc(phone)}</code>\n"
        f"• <b>2FA:</b> <code>{'Saved' if pw else 'None'}</code>",
        kb,
    )


async def handle_state_text(uid: int, txt: str):
    st = STATE[uid]
    step = st["step"]

    if step == "add_admin" and is_owner(uid):
        if not re.fullmatch(r"\d{5,15}", txt):
            await api_send(uid, "❌ Send a valid numeric User ID:")
            return
        new_id = int(txt)
        STATE.pop(uid, None)
        if new_id == int(Config.ADMIN_ID):
            await api_send(uid, "Already Owner.", home_kb(uid))
            return
        add_admin(new_id, uid)
        try:
            await api_send(new_id, "✅ You now have access to this bot. Send /start")
        except Exception:
            pass
        await api_send(uid, f"✅ <b>Admin added:</b> <code>{new_id}</code>", home_kb(uid))
        return

    if step == "phone":
        phone = re.sub(r"[\s\-()]", "", txt)
        if not phone.startswith("+"):
            phone = f"+{phone}"
        digits = re.sub(r"\D", "", phone)
        mid = await api_send_id(uid, "Sending OTP...")
        cli = Client(f"login_{uid}_{digits}", api_id=Config.API_ID, api_hash=Config.API_HASH, in_memory=True)
        try:
            await cli.connect()
            sent = await cli.send_code(phone)
        except PhoneNumberInvalid:
            await cleanup_state(uid)
            await api_edit_id(uid, mid, "❌ Invalid phone number.", home_kb(uid))
            return
        except Exception as e:
            await cleanup_state(uid)
            await api_edit_id(uid, mid, f"❌ Error: <code>{esc(e)}</code>", home_kb(uid))
            return
        st.update({"client": cli, "phone": phone, "hash": sent.phone_code_hash, "step": "otp"})
        await api_edit_id(uid, mid, f"OTP sent to <code>{esc(phone)}</code>.\nEnter OTP:")
        return

    if step == "otp":
        otp = re.sub(r"\s+", "", txt)
        mid = await api_send_id(uid, "Verifying OTP...")
        try:
            await st["client"].sign_in(st["phone"], st["hash"], otp)
        except PhoneCodeInvalid:
            await api_edit_id(uid, mid, "❌ Wrong OTP. Try again:")
            return
        except PhoneCodeExpired:
            await cleanup_state(uid)
            await api_edit_id(uid, mid, "❌ OTP expired.", home_kb(uid))
            return
        except SessionPasswordNeeded:
            st["step"] = "2fa"
            await api_edit_id(uid, mid, "Enter 2FA password:")
            return
        except Exception as e:
            await cleanup_state(uid)
            await api_edit_id(uid, mid, f"❌ Error: <code>{esc(e)}</code>", home_kb(uid))
            return
        await _finish_login(uid, mid, st["client"], st["phone"], "")
        return

    if step == "2fa":
        mid = await api_send_id(uid, "Checking 2FA...")
        try:
            await st["client"].check_password(txt)
        except Exception as e:
            await api_edit_id(uid, mid, f"❌ Wrong 2FA: <code>{esc(e)}</code>\nTry again:")
            return
        await _finish_login(uid, mid, st["client"], st["phone"], txt)


@app.on_message(filters.private & filters.text)
async def text_router(_, message):
    uid = message.from_user.id
    if not is_allowed(uid):
        return
    txt = message.text.strip()
    if txt.startswith("/"):
        return
    if uid in STATE:
        await handle_state_text(uid, txt)


async def handle_account_cb(query, data: str):
    parts = data.split(":")
    cmd, sid = parts[0], parts[1]
    page = int(parts[2]) if len(parts) > 2 else 0
    cc = parts[3] if len(parts) > 3 else "ALL"
    acc = get_stock_by_id(sid)
    if not acc or acc.get("status") == "logged_out":
        await query.answer("Account not found.", show_alert=True)
        return

    if cmd == "acc":
        await query.answer()
        live, ok, uname, err = await fetch_live_name(acc, force=True)
        if ok is True and live != acc.get("live_name"):
            update_live_name(sid, live)
        _, c_name, flag = doc_country_info(acc)
        status = "🟢 Active" if ok is True else (f"🔴 {esc(err)}" if ok is False else f"🟡 {esc(err or 'Retry')}")
        u_line = f"• <b>Username:</b> <code>{esc(uname)}</code>\n" if uname else ""
        await api_edit_msg(
            query.message,
            f"<b>Confirm Account</b>\n\n"
            f"• <b>Name:</b> <code>{esc(live)}</code>\n"
            f"{u_line}"
            f"• <b>Country:</b> {flag} {esc(c_name)}\n"
            f"• <b>Status:</b> {status}",
            markup([
                [btn("✅ Confirm", f"cnf:{sid}:{page}:{cc}", style="success")],
                [btn("❌ Cancel", f"shop:p:{page}:{cc}", style="danger")],
            ]),
        )
    elif cmd == "cnf":
        live = saved_display_name(acc)
        _, c_name, flag = doc_country_info(acc)
        await api_edit_msg(
            query.message,
            f"<b>Account Details</b>\n\n"
            f"• <b>Name:</b> <code>{esc(live)}</code>\n"
            f"• <b>Country:</b> {flag} {esc(c_name)}\n"
            f"• <b>Number:</b> <code>{esc(doc_phone(acc))}</code>",
            markup([
                [btn("📩 Get OTP & 2FA", f"getotp:{sid}:{page}:{cc}", style="success")],
                [btn("🚪 Logout", f"lgo:{sid}:{page}:{cc}", style="danger")],
                [btn("⬅ Back", f"shop:p:{page}:{cc}", style="primary")],
            ]),
        )
        await query.answer()
    elif cmd == "getotp":
        await query.answer("Fetching OTP...")
        try:
            otp, raw_txt, pw, live = await fetch_otp_and_2fa(acc)
            if live != acc.get("live_name"):
                update_live_name(sid, live)
        except Exception as e:
            await api_send(query.message.chat.id, f"❌ Error: <code>{esc(e)}</code>")
            return
        pw_txt = f"<code>{esc(pw)}</code>" if pw else "<code>None</code>"
        await api_send(
            query.message.chat.id,
            f"<b>OTP • {esc(live)}</b>\n\n"
            f"• <b>Number:</b> <code>{esc(doc_phone(acc))}</code>\n"
            f"• <b>OTP:</b> <code>{esc(otp or 'None yet')}</code>\n"
            f"• <b>2FA:</b> {pw_txt}\n\n"
            f"<code>{esc(raw_txt[:220])}</code>",
            markup([
                [btn("🔄 Refresh OTP", f"getotp:{sid}:{page}:{cc}", style="success")],
                [btn("🚪 Logout", f"lgo:{sid}:{page}:{cc}", style="danger")],
            ]),
        )
    elif cmd == "lgo":
        await api_edit_msg(
            query.message,
            f"<b>Confirm Logout</b>\n\nLogout <code>{esc(saved_display_name(acc))}</code> from bot?",
            markup([
                [btn("✅ Yes, Logout", f"lgok:{sid}:{page}:{cc}", style="danger")],
                [btn("❌ Cancel", f"cnf:{sid}:{page}:{cc}", style="success")],
            ]),
        )
        await query.answer()
    elif cmd == "lgok":
        await query.answer("Logging out...")
        await logout_session_from_tg(acc)
        mark_account_logged_out(sid)
        clear_live_cache([sid])
        await api_edit_msg(
            query.message,
            f"✅ Logged out: <code>{esc(saved_display_name(acc))}</code>",
            markup([[btn("⬅ Back", f"shop:p:{page}:{cc}", style="primary")]]),
        )


@app.on_callback_query()
async def cb_router(_, query):
    uid = query.from_user.id
    if not is_allowed(uid):
        await query.answer("Access denied.", show_alert=True)
        return
    data = query.data

    if data == "noop":
        await query.answer()
    elif data == "home":
        await cleanup_state(uid)
        total = len(list_active_accounts())
        await api_edit_msg(query.message, f"<b>{esc(Config.STORE_NAME)}</b>\nSaved Accounts: <code>{total}</code>", home_kb(uid))
        await query.answer()
    elif data == "acc:add":
        await cleanup_state(uid)
        STATE[uid] = {"step": "phone"}
        await api_edit_msg(
            query.message,
            "<b>Add Account</b>\nSend phone number (e.g. <code>+14155551234</code>):",
            markup([[btn("❌ Cancel", "home", style="danger")]]),
        )
        await query.answer()
    elif data.startswith(("acc:", "cnf:", "getotp:", "lgo:", "lgok:")):
        await handle_account_cb(query, data)
    elif data.startswith("shop:p:"):
        _, _, p, cc = data.split(":", 3)
        await query.answer()
        await render_shop_page(query.message, int(p), cc, force=False)
    elif data.startswith("shop:r:"):
        _, _, p, cc = data.split(":", 3)
        await query.answer()
        await render_shop_page(query.message, int(p), cc, force=True)
    elif data == "shop:countries":
        counts = {"US": ("USA", "🇺🇸", 0), "IN": ("India", "🇮🇳", 0)}
        for d in list_active_accounts():
            cc, name, flag = doc_country_info(d)
            counts[cc] = (name, flag, counts.get(cc, (name, flag, 0))[2] + 1)
        total = sum(v[2] for v in counts.values())
        rows = [[btn(f"🌐 All ({total})", "shop:p:0:ALL", style="primary")]]
        ordered = ["US", "IN"] + sorted(k for k in counts if k not in ("US", "IN"))
        buf = []
        for cc in ordered:
            name, flag, cnt = counts[cc]
            buf.append(btn(f"{flag} {name} ({cnt})", f"shop:p:0:{cc}", style="success" if cnt > 0 else "primary"))
            if len(buf) == 2:
                rows.append(buf)
                buf = []
        if buf:
            rows.append(buf)
        rows.append([btn("⬅ Back", "home", style="danger")])
        await api_edit_msg(query.message, "<b>Countries</b>", markup(rows))
        await query.answer()
    elif data == "adm:menu" and is_owner(uid):
        await render_admin_menu(query.message)
        await query.answer()
    elif data == "adm:add" and is_owner(uid):
        STATE[uid] = {"step": "add_admin"}
        await api_edit_msg(
            query.message,
            "<b>Add Admin</b>\nSend Telegram User ID:",
            markup([[btn("❌ Cancel", "adm:menu", style="danger")]]),
        )
        await query.answer()
    elif data.startswith("adm:del:") and is_owner(uid):
        remove_admin(int(data.split(":")[2]))
        await render_admin_menu(query.message)
        await query.answer("Removed.")
    else:
        await query.answer()


@app.on_message(filters.private & filters.command("debugacc"))
async def debugacc_cmd(_, message):
    uid = message.from_user.id
    if not is_owner(uid):
        return
    docs = list_active_accounts()
    if not docs:
        await api_send(uid, "No accounts in DB.")
        return
    lines = [f"<b>Debug ({len(docs)} accounts)</b>"]
    for i, d in enumerate(docs[:3], 1):
        _, s_msg = inspect_session(d)
        live, ok, _, err = await fetch_live_name(d, force=True)
        keys = ", ".join(sorted(d.keys()))
        lines.append(
            f"\n<b>#{i} {esc(saved_display_name(d))}</b>\n"
            f"• Keys: <code>{esc(keys)}</code>\n"
            f"• Session: <code>{esc(s_msg)}</code>\n"
            f"• Live: <code>ok={ok} err={esc(err or 'none')} name={esc(live)}</code>"
        )
    await api_send(uid, "\n".join(lines))


if __name__ == "__main__":
    app.run()
