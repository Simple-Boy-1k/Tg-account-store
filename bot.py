import asyncio

try:
    asyncio.get_event_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

import inspect
import re
from pyrogram import Client, filters
from pyrogram.raw import types as raw_types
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
    delete_account_by_id,
    get_account_by_id,
    list_accounts,
    save_account_doc,
    set_account_status,
)

app = Client(
    "session_vault_bot",
    api_id=Config.API_ID,
    api_hash=Config.API_HASH,
    bot_token=Config.BOT_TOKEN,
    in_memory=True,
)

LOGIN_SESSIONS = {}

GREEN_STYLE = "success"
CUSTOM_EMOJI_ID = "5368324170671202286"


def green_btn(
    text: str,
    callback_data: str,
    emoji_id: str = CUSTOM_EMOJI_ID,
) -> InlineKeyboardButton:
    """
    Creates a green ('success') inline button with a custom premium emoji ID.
    """
    eid = str(emoji_id or CUSTOM_EMOJI_ID)
    sig = inspect.signature(InlineKeyboardButton.__init__)
    kwargs = {}

    if "style" in sig.parameters:
        kwargs["style"] = GREEN_STYLE

    if "icon_custom_emoji_id" in sig.parameters and eid:
        kwargs["icon_custom_emoji_id"] = eid

    btn = InlineKeyboardButton(text, callback_data=callback_data, **kwargs)
    btn._green_style = GREEN_STYLE
    btn._custom_emoji_id = int(eid) if eid.isdigit() else None
    return btn


def green_markup(rows: list[list[InlineKeyboardButton]]):
    """
    Uses InlineKeyboardMarkup when style/icon_custom_emoji_id exist on InlineKeyboardButton,
    otherwise builds a raw_types.ReplyInlineMarkup with green style and custom emoji icon.
    """
    sig = inspect.signature(InlineKeyboardButton.__init__)
    has_native_style = "style" in sig.parameters
    has_native_emoji = "icon_custom_emoji_id" in sig.parameters

    if has_native_style and has_native_emoji:
        return InlineKeyboardMarkup(rows)

    raw_rows = []
    for row in rows:
        raw_buttons = []
        for btn in row:
            eid = getattr(btn, "_custom_emoji_id", int(CUSTOM_EMOJI_ID))
            raw_btn = raw_types.KeyboardButtonCallback(
                text=btn.text,
                data=(btn.callback_data or "").encode("utf-8"),
            )
            if hasattr(raw_btn, "style"):
                try:
                    raw_btn.style = GREEN_STYLE
                except Exception:
                    pass
            if eid and hasattr(raw_btn, "icon"):
                try:
                    raw_btn.icon = eid
                except Exception:
                    pass
            raw_buttons.append(raw_btn)
        raw_rows.append(raw_types.KeyboardButtonRow(buttons=raw_buttons))

    return raw_types.ReplyInlineMarkup(rows=raw_rows)


def is_admin(_, __, message) -> bool:
    user = message.from_user
    return bool(user and user.id == Config.ADMIN_ID)


admin_filter = filters.create(is_admin)


def main_menu_keyboard():
    return green_markup(
        [
            [
                green_btn("Saved Accounts", "list_accounts"),
                green_btn("Add Account", "add_start"),
            ],
            [
                green_btn("Refresh DB View", "list_accounts"),
            ],
        ]
    )


async def cleanup_login_state(user_id: int):
    state = LOGIN_SESSIONS.pop(user_id, None)
    if state and state.get("client"):
        try:
            await state["client"].disconnect()
        except Exception:
            pass


async def finalize_and_save_login(client: Client, phone: str, two_fa_password: str):
    me = await client.get_me()
    session_str = await client.export_session_string()
    clean_phone = me.phone_number if me.phone_number else phone
    if not clean_phone.startswith("+"):
        clean_phone = f"+{clean_phone}"

    enc_session = encrypt_text(session_str)
    enc_2fa = encrypt_text(two_fa_password) if two_fa_password else ""

    doc_id = save_account_doc(
        phone=clean_phone,
        tg_user_id=me.id,
        first_name=me.first_name or "Account",
        encrypted_session=enc_session,
        encrypted_2fa=enc_2fa,
    )
    return doc_id, clean_phone, me.first_name or "Account"


async def fetch_latest_otp_and_2fa(acc_doc: dict):
    session_str = decrypt_text(acc_doc["encrypted_session"])
    password_2fa = decrypt_text(acc_doc.get("encrypted_2fa", ""))

    user_client = Client(
        name="temp_otp_reader",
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
            text = msg.text or msg.caption or ""
            if text:
                raw_text = text
                match = re.search(r"\b(\d{5})\b", text)
                if match:
                    otp_code = match.group(1)
                    break
        return otp_code, raw_text, password_2fa
    finally:
        await user_client.stop()


@app.on_message(filters.command("start") & admin_filter)
async def start_handler(_, message):
    await cleanup_login_state(message.from_user.id)
    await message.reply_text(
        "🔐 **TG Session Vault Bot**\n\n"
        "• **Add Account** dabakar Number -> OTP -> 2FA (agar laga ho) se login karein.\n"
        "• Session aur 2FA password encrypt hokar **MongoDB** me save honge.\n"
        "• Device me login karte waqt account chunein aur **Get OTP & 2FA** dabayein.",
        reply_markup=main_menu_keyboard(),
    )


@app.on_message(filters.command("cancel") & admin_filter)
async def cancel_handler(_, message):
    await cleanup_login_state(message.from_user.id)
    await message.reply_text("❌ Process cancelled.", reply_markup=main_menu_keyboard())


@app.on_message(filters.private & filters.text & admin_filter)
async def login_wizard_handler(_, message):
    user_id = message.from_user.id
    state = LOGIN_SESSIONS.get(user_id)
    if not state:
        return

    text = message.text.strip()
    if text.startswith("/"):
        return

    step = state["step"]

    if step == "await_phone":
        phone = re.sub(r"[\s\-()]", "", text)
        if not phone.startswith("+"):
            phone = f"+{phone}"

        status_msg = await message.reply_text("📲 OTP bhej raha hoon...")
        client = Client(
            name=f"login_{user_id}_{phone}",
            api_id=Config.API_ID,
            api_hash=Config.API_HASH,
            in_memory=True,
        )
        try:
            await client.connect()
            sent = await client.send_code(phone)
        except PhoneNumberInvalid:
            await cleanup_login_state(user_id)
            await status_msg.edit_text(
                "❌ Invalid phone number. Dobara `Add Account` se try karein.",
                reply_markup=main_menu_keyboard(),
            )
            return
        except Exception as e:
            await cleanup_login_state(user_id)
            await status_msg.edit_text(
                f"❌ OTP bhejne me error aaya:\n`{e}`",
                reply_markup=main_menu_keyboard(),
            )
            return

        LOGIN_SESSIONS[user_id] = {
            "step": "await_otp",
            "client": client,
            "phone": phone,
            "phone_code_hash": sent.phone_code_hash,
        }
        await status_msg.edit_text(
            f"✉️ `{phone}` par OTP bhej diya gaya hai.\n\n"
            "🔢 Ab **OTP** bhejein (jaise `12345` ya `1 2 3 4 5`)."
        )

    elif step == "await_otp":
        otp = re.sub(r"\s+", "", text)
        client = state["client"]
        phone = state["phone"]
        phone_code_hash = state["phone_code_hash"]

        status_msg = await message.reply_text("🔐 OTP verify kar raha hoon...")
        try:
            await client.sign_in(phone, phone_code_hash, otp)
        except PhoneCodeInvalid:
            await status_msg.edit_text("❌ Galat OTP hai. Sahi OTP dobara bhejein:")
            return
        except PhoneCodeExpired:
            await cleanup_login_state(user_id)
            await status_msg.edit_text(
                "⌛ OTP expire ho gaya. `Add Account` se naya OTP mangwayein.",
                reply_markup=main_menu_keyboard(),
            )
            return
        except SessionPasswordNeeded:
            state["step"] = "await_2fa"
            await status_msg.edit_text(
                "🔑 Is account par **2FA Password** laga hai.\n"
                "Apna **2FA Password** bhejein (login hone ke baad yahi save hoga):"
            )
            return
        except Exception as e:
            await cleanup_login_state(user_id)
            await status_msg.edit_text(
                f"❌ Login error:\n`{e}`",
                reply_markup=main_menu_keyboard(),
            )
            return

        try:
            doc_id, clean_phone, first_name = await finalize_and_save_login(
                client, phone, ""
            )
        finally:
            await cleanup_login_state(user_id)

        await status_msg.edit_text(
            f"✅ **Account Login & Saved in MongoDB!**\n\n"
            f"• **Phone:** `{clean_phone}`\n"
            f"• **Name:** `{first_name}`\n"
            f"• **2FA Password:** `None`\n"
            f"• **ID:** `{doc_id}`",
            reply_markup=main_menu_keyboard(),
        )

    elif step == "await_2fa":
        password_2fa = text
        client = state["client"]
        phone = state["phone"]

        status_msg = await message.reply_text("🔑 2FA password check aur session save kar raha hoon...")
        try:
            await client.check_password(password_2fa)
            doc_id, clean_phone, first_name = await finalize_and_save_login(
                client, phone, password_2fa
            )
        except Exception as e:
            await status_msg.edit_text(
                f"❌ 2FA Password galat hai ya error aaya:\n`{e}`\n\n"
                "Sahi **2FA Password** dobara bhejein (ya `/cancel` karein):"
            )
            return
        finally:
            if user_id in LOGIN_SESSIONS:
                await cleanup_login_state(user_id)

        await status_msg.edit_text(
            f"✅ **Account Login & Saved in MongoDB!**\n\n"
            f"• **Phone:** `{clean_phone}`\n"
            f"• **Name:** `{first_name}`\n"
            f"• **2FA Password:** `{password_2fa}` _(Saved)_\n"
            f"• **ID:** `{doc_id}`",
            reply_markup=main_menu_keyboard(),
        )


@app.on_callback_query()
async def callback_handler(_, query):
    if not query.from_user or query.from_user.id != Config.ADMIN_ID:
        await query.answer("Unauthorized", show_alert=True)
        return

    data = query.data

    if data == "add_start":
        await cleanup_login_state(query.from_user.id)
        LOGIN_SESSIONS[query.from_user.id] = {"step": "await_phone"}
        await query.message.edit_text(
            "📱 **Add Account (Step 1/3)**\n\n"
            "Jis account ko vault me add karna hai uska **Phone Number** country code ke saath bhejein\n"
            "(jaise `+919876543210`).\n\n"
            "Cancel karne ke liye `/cancel` bhejein."
        )
        await query.answer()

    elif data == "list_accounts":
        try:
            docs = list_accounts()
        except Exception as e:
            await query.message.edit_text(
                f"❌ MongoDB error:\n`{e}`",
                reply_markup=main_menu_keyboard(),
            )
            await query.answer()
            return

        if not docs:
            await query.message.edit_text(
                "📭 Is MongoDB me koi saved account nahi mila.",
                reply_markup=main_menu_keyboard(),
            )
            await query.answer()
            return

        rows = []
        for d in docs:
            status_tag = "AVAIL" if d.get("status") == "available" else "LOGIN"
            label = f"[{status_tag}] {d.get('phone')} ({d.get('first_name')})"
            rows.append([green_btn(label, f"acc:{str(d['_id'])}")])
        rows.append([green_btn("Main Menu", "home")])

        await query.message.edit_text(
            f"📦 **Saved Accounts ({len(docs)}):**\nLogin karne ke liye account select karein:",
            reply_markup=green_markup(rows),
        )
        await query.answer()

    elif data == "home":
        await cleanup_login_state(query.from_user.id)
        await query.message.edit_text(
            "🔐 **TG Session Vault Bot**\nKya karna hai?",
            reply_markup=main_menu_keyboard(),
        )
        await query.answer()

    elif data.startswith("acc:"):
        acc_id = data.split(":", 1)[1]
        acc = get_account_by_id(acc_id)
        if not acc:
            await query.answer("Account not found in DB", show_alert=True)
            return

        set_account_status(acc_id, "in_login")
        kb = green_markup(
            [
                [green_btn("Get OTP & 2FA", f"otp:{acc_id}")],
                [
                    green_btn("Mark Available", f"avail:{acc_id}"),
                    green_btn("Delete", f"del:{acc_id}"),
                ],
                [green_btn("Back to List", "list_accounts")],
            ]
        )
        await query.message.edit_text(
            f"📱 **Number Ready for Device Login**\n\n"
            f"• **Phone Number:** `{acc.get('phone')}`\n"
            f"• **Name:** `{acc.get('first_name')}`\n"
            f"• **User ID:** `{acc.get('tg_user_id')}`\n\n"
            "Is number ko apne device me daalein aur OTP bhejein, phir **Get OTP & 2FA** dabayein.",
            reply_markup=kb,
        )
        await query.answer()

    elif data.startswith("otp:"):
        acc_id = data.split(":", 1)[1]
        acc = get_account_by_id(acc_id)
        if not acc:
            await query.answer("Account not found", show_alert=True)
            return

        await query.answer("Fetching OTP & 2FA...")
        try:
            otp_code, raw_text, password_2fa = await fetch_latest_otp_and_2fa(acc)
        except Exception as e:
            await query.message.reply_text(f"❌ Error fetching OTP:\n`{e}`")
            return

        two_fa_display = f"`{password_2fa}`" if password_2fa else "`Not Set`"
        if otp_code:
            msg = (
                f"🔑 **Login Details (`{acc.get('phone')}`)**\n\n"
                f"• **OTP Code:** `{otp_code}`\n"
                f"• **2FA Password:** {two_fa_display}\n\n"
                f"📩 _777000 Message:_ `{raw_text[:250]}`"
            )
        else:
            msg = (
                f"⚠️ **5-digit OTP nahi mila (`{acc.get('phone')}`)**\n"
                f"• **2FA Password:** {two_fa_display}\n\n"
                f"📩 _Latest 777000 Message:_ `{raw_text[:250] or 'Empty'}`"
            )

        await query.message.reply_text(msg)

    elif data.startswith("avail:"):
        acc_id = data.split(":", 1)[1]
        set_account_status(acc_id, "available")
        await query.answer("Marked as Available")
        query.data = "list_accounts"
        await callback_handler(_, query)

    elif data.startswith("del:"):
        acc_id = data.split(":", 1)[1]
        delete_account_by_id(acc_id)
        await query.answer("Deleted from MongoDB")
        query.data = "list_accounts"
        await callback_handler(_, query)


if __name__ == "__main__":
    app.run()
