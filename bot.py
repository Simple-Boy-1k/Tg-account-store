import asyncio
import math
import re
import traceback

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
    add_admin, dedupe_stock_db, get_stock_by_id, is_admin, list_active_accounts,
    list_admins, mark_account_logged_out, remove_admin,
    save_direct_account, update_live_name,
)
from helpers import (
    LIVE_CACHE, api_answer_cb, api_edit_id, api_edit_msg, api_send, api_send_id,
    btn, clear_live_cache, detect_country, doc_country_info, doc_phone,
    esc, fetch_live_name, fetch_otp_and_2fa, get_page_live_names,
    inspect_session, logout_session_from_tg, markup, saved_display_name, short_label,
)

app = Client(
    "account_store_bot",
    api_id=Config.API_ID, api_hash=Config.API_HASH,
    bot_token=Config.BOT_TOKEN, in_memory=True,
)
STATE = {}
PAGE_SIZE = 10


def is_owner(uid: int) -> bool:
    return int(uid) == int(Config.ADMIN_ID)


async def is_allowed(uid: int) -> bool:
    return await asyncio.to_thread(is_admin, uid)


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


async def render_shop_page(uid: int, msg, page: int = 0, cc: str = "ALL", force: bool = False):
    all_docs = await asyncio.to_thread(list_active_accounts)
    docs = all_docs if cc == "ALL" else [d for d in all_docs if doc_country_info(d)[0] == cc]

    if not docs:
        lbl = "USA" if cc == "US" else ("India" if cc == "IN" else cc)
        kb = markup([
            [btn("➕ Add Account", "acc:add", style="success")],
            [btn("🌍 Countries", "shop:countries", style="primary"), btn("🏠 Home", "home", style="danger")],
        ])
        await api_edit_msg(msg, f"<b>No {esc(lbl)} accounts found.</b>", kb, fallback_chat_id=uid)
        return

    total_pages = max(1, math.ceil(len(docs) / PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    page_docs = docs[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]

    live_map = await get_page_live_names(page_docs, force=True) if force else {}

    rows, buf = [], []
    for d in page_docs:
        sid = str(d["_id"])
        if force:
            live, ok, _, _ = live_map.get(sid, (saved_display_name(d), None, "", ""))
            if ok is True and live != d.get("live_name"):
                await asyncio.to_thread(update_live_name, sid, live)
        else:
            cached = LIVE_CACHE.get(sid)
            live, ok = (cached[0], cached[1]) if cached else (saved_display_name(d), None)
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
        fallback_chat_id=uid,
    )


async def render_admin_menu(uid: int, msg):
    admins = await asyncio.to_thread(list_admins)
    rows = [[btn("➕ Add Admin", "adm:add", style="success")]]
    for a in admins:
        aid = int(a["_id"])
        rows.append([btn(f"🗑 Remove {aid}", f"adm:del:{aid}", style="danger")])
    rows.append([btn("⬅ Back", "home", style="primary")])
    lines = [f"• <code>{Config.ADMIN_ID}</code> (Owner)"] + [f"• <code>{int(a['_id'])}</code>" for a in admins]
    await api_edit_msg(msg, "<b>Manage Admins</b>\n\n" + "\n".join(lines), markup(rows), fallback_chat_id=uid)


@app.on_message(filters.private & filters.command("start"))
async def start_cmd(_, message):
    uid = message.from_user.id
    print(f"[CMD] /start uid={uid}", flush=True)
    if not await is_allowed(uid):
        await api_send(uid, "⛔ <b>Private bot.</b> Access denied.")
        return
    await cleanup_state(uid)
    total = len(await asyncio.to_thread(list_active_accounts))
    await api_send(uid, f"<b>{esc(Config.STORE_NAME)}</b>\nSaved Accounts: <code>{total}</code>", home_kb(uid))


@app.on_message(filters.private & filters.command("cancel"))
async def cancel_cmd(_, message):
    uid = message.from_user.id
    if not await is_allowed(uid):
        return
    await cleanup_state(uid)
    await api_send(uid, "Cancelled.", home_kb(uid))


@app.on_message(filters.private & filters.command("debugacc"))
async def debugacc_cmd(_, message):
    uid = message.from_user.id
    if not is_owner(uid):
        return
    docs = await asyncio.to_thread(list_active_accounts)
    if not docs:
        await api_send(uid, "No accounts in DB.")
        return
    lines = [f"<b>Debug ({len(docs)} accounts)</b>"]
    for i, d in enumerate(docs[:3], 1):
        _, s_msg = inspect_session(d)
        try:
            live, ok, _, err = await asyncio.wait_for(fetch_live_name(d, force=True), timeout=10.0)
        except Exception as e:
            live, ok, err = saved_display_name(d), None, type(e).__name__
        keys = ", ".join(sorted(d.keys()))
        lines.append(
            f"\n<b>#{i} {esc(doc_phone(d) or saved_display_name(d))}</b>\n"
            f"• Keys: <code>{esc(keys)}</code>\n"
            f"• Session: <code>{esc(s_msg)}</code>\n"
            f"• Live: <code>ok={ok} err={esc(err or 'none')} name={esc(live)}</code>"
        )
    await api_send(uid, "\n".join(lines))


async def _finish_login(uid: int, mid: int, cli: Client, fallback_phone: str, pw: str):
    me = await cli.get_me()
    s_str = await cli.export_session_string()
    raw_p = me.phone_number or fallback_phone
    phone = raw_p if raw_p.startswith("+") else f"+{raw_p}"
    live_name = " ".join(filter(None, [me.first_name, me.last_name])).strip() or phone
    cc, c_name, flag = detect_country(phone)
    await cleanup_state(uid)
    sid = await asyncio.to_thread(
        save_direct_account,
        phone, cc, c_name, flag, me.id, live_name,
        encrypt_text(s_str), encrypt_text(pw) if pw else "",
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
        await asyncio.to_thread(add_admin, new_id, uid)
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
    if not await is_allowed(uid):
        return
    txt = message.text.strip()
    if txt.startswith("/") or uid not in STATE:
        return
    try:
        await handle_state_text(uid, txt)
    except Exception as e:
        traceback.print_exc()
        await api_send(uid, f"❌ Error: <code>{esc(e)}</code>", home_kb(uid))


async def handle_account_cb(uid: int, query, data: str):
    parts = data.split(":")
    cmd, sid = parts[0], parts[1]
    page = int(parts[2]) if len(parts) > 2 else 0
    cc = parts[3] if len(parts) > 3 else "ALL"
    acc = await asyncio.to_thread(get_stock_by_id, sid)
    if not acc or acc.get("status") == "logged_out":
        await api_answer_cb(query.id, "Account not found.", show_alert=True)
        return

    if cmd == "acc":
        await api_answer_cb(query.id)
        try:
            live, ok, uname, err = await asyncio.wait_for(fetch_live_name(acc, force=True), timeout=10.0)
        except Exception as e:
            live, ok, uname, err = saved_display_name(acc), None, "", f"{type(e).__name__}: {str(e)[:60]}"
        if ok is True and live != acc.get("live_name"):
            await asyncio.to_thread(update_live_name, sid, live)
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
            fallback_chat_id=uid,
        )
    elif cmd == "cnf":
        await api_answer_cb(query.id)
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
            fallback_chat_id=uid,
        )
    elif cmd == "getotp":
        await api_answer_cb(query.id, "Fetching OTP...")
        try:
            otp, raw_txt, pw, live = await asyncio.wait_for(fetch_otp_and_2fa(acc), timeout=20.0)
            if live != acc.get("live_name"):
                await asyncio.to_thread(update_live_name, sid, live)
        except Exception as e:
            await api_send(uid, f"❌ Error: <code>{esc(e)}</code>")
            return
        pw_txt = f"<code>{esc(pw)}</code>" if pw else "<code>None</code>"
        await api_send(
            uid,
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
        await api_answer_cb(query.id)
        await api_edit_msg(
            query.message,
            f"<b>Confirm Logout</b>\n\nLogout <code>{esc(doc_phone(acc) or saved_display_name(acc))}</code> from bot?",
            markup([
                [btn("✅ Yes, Logout", f"lgok:{sid}:{page}:{cc}", style="danger")],
                [btn("❌ Cancel", f"cnf:{sid}:{page}:{cc}", style="success")],
            ]),
            fallback_chat_id=uid,
        )
    elif cmd == "lgok":
        await api_answer_cb(query.id, "Logging out...")
        try:
            await asyncio.wait_for(logout_session_from_tg(acc), timeout=15.0)
        except Exception:
            pass
        await asyncio.to_thread(mark_account_logged_out, sid)
        clear_live_cache([sid])
        await api_edit_msg(
            query.message,
            f"✅ Logged out: <code>{esc(doc_phone(acc) or saved_display_name(acc))}</code>",
            markup([[btn("⬅ Back", f"shop:p:{page}:{cc}", style="primary")]]),
            fallback_chat_id=uid,
        )


@app.on_callback_query()
async def cb_router(_, query):
    uid = query.from_user.id
    data = str(query.data or "")
    print(f"[CB_IN] uid={uid} data={data}", flush=True)
    try:
        if not await is_allowed(uid):
            await api_answer_cb(query.id, "Access denied.", show_alert=True)
            return

        if data in ("noop", ""):
            await api_answer_cb(query.id)
        elif data in ("home", "admin:panel", "wallet:info", "deposit:start", "orders:list"):
            await api_answer_cb(query.id)
            await cleanup_state(uid)
            total = len(await asyncio.to_thread(list_active_accounts))
            await api_edit_msg(
                query.message,
                f"<b>{esc(Config.STORE_NAME)}</b>\nSaved Accounts: <code>{total}</code>",
                home_kb(uid), fallback_chat_id=uid,
            )
        elif data in ("acc:add", "admin:add_start"):
            await api_answer_cb(query.id)
            await cleanup_state(uid)
            STATE[uid] = {"step": "phone"}
            await api_edit_msg(
                query.message,
                "<b>Add Account</b>\nSend phone number (e.g. <code>+14155551234</code>):",
                markup([[btn("❌ Cancel", "home", style="danger")]]),
                fallback_chat_id=uid,
            )
        elif data == "shop:list":
            await api_answer_cb(query.id)
            await render_shop_page(uid, query.message, 0, "ALL", force=False)
        elif data.startswith(("acc:", "cnf:", "getotp:", "lgo:", "lgok:")):
            await handle_account_cb(uid, query, data)
        elif data.startswith("shop:p:"):
            _, _, p, cc = data.split(":", 3)
            await api_answer_cb(query.id)
            await render_shop_page(uid, query.message, int(p), cc, force=False)
        elif data.startswith("shop:r:"):
            _, _, p, cc = data.split(":", 3)
            await api_answer_cb(query.id, "Refreshing live names...")
            await render_shop_page(uid, query.message, int(p), cc, force=True)
        elif data == "shop:countries":
            await api_answer_cb(query.id)
            counts = {"US": ("USA", "🇺🇸", 0), "IN": ("India", "🇮🇳", 0)}
            for d in await asyncio.to_thread(list_active_accounts):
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
            await api_edit_msg(query.message, "<b>Countries</b>", markup(rows), fallback_chat_id=uid)
        elif data == "adm:menu" and is_owner(uid):
            await api_answer_cb(query.id)
            await render_admin_menu(uid, query.message)
        elif data == "adm:add" and is_owner(uid):
            await api_answer_cb(query.id)
            STATE[uid] = {"step": "add_admin"}
            await api_edit_msg(
                query.message,
                "<b>Add Admin</b>\nSend Telegram User ID:",
                markup([[btn("❌ Cancel", "adm:menu", style="danger")]]),
                fallback_chat_id=uid,
            )
        elif data.startswith("adm:del:") and is_owner(uid):
            await asyncio.to_thread(remove_admin, int(data.split(":")[2]))
            await api_answer_cb(query.id, "Removed.")
            await render_admin_menu(uid, query.message)
        else:
            await api_answer_cb(query.id, "Old menu — send /start", show_alert=True)
    except Exception as e:
        traceback.print_exc()
        print(f"[CB_ERR] uid={uid} data={data}: {type(e).__name__}: {e}", flush=True)
        await api_answer_cb(query.id, f"Error: {type(e).__name__}: {str(e)[:80]}", show_alert=True)


@app.on_message(filters.private & filters.command("dedupe"))
async def dedupe_cmd(_, message):
    uid = message.from_user.id
    if not is_owner(uid):
        return
    kept, marked = await asyncio.to_thread(dedupe_stock_db)
    await api_send(
        uid,
        f"✅ <b>Dedupe Done</b>\n• Unique Active: <code>{kept}</code>\n• Duplicates Hidden: <code>{marked}</code>",
    )


@app.on_message(filters.private & filters.command("keycheck"))
async def keycheck_cmd(_, message):
    uid = message.from_user.id
    if not is_owner(uid):
        return
    from keycheck import run_keycheck
    res = await asyncio.to_thread(run_keycheck)
    dbs = esc(", ".join(res["dbs"]))
    cols = esc(", ".join(res["cols"]))
    hits = "\n".join("• <code>" + esc(x) + "</code>" for x in res["hits"]) or "• None"
    msg = (
        "<b>Key Check</b>\n"
        + "• OK: <code>" + str(res["ok"]) + "</code> (" + esc(res["ok_r"]) + ")\n"
        + "• Fail: <code>" + str(res["fl"]) + "</code> (" + esc(res["fl_r"]) + ", len=" + esc(res["fl_l"]) + ")\n"
        + "• DBs: <code>" + dbs + "</code>\n"
        + "• Cols: <code>" + cols + "</code>\n\n<b>Keys Found:</b>\n" + hits
    )
    await api_send(uid, msg)


if __name__ == "__main__":
    app.run()
