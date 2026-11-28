# TG Session Vault Bot

Login Telegram accounts via **Phone Number -> OTP -> 2FA Password** directly inside the bot, save encrypted session + 2FA in **MongoDB**, and retrieve **OTP + 2FA** later when logging in on another device.

[![Deploy](https://www.herokucdn.com/deploy/button.svg)](https://heroku.com/deploy?template=https://github.com/Simple-Boy-1k/Tg-account-store)

## Config Vars
- `API_ID`
- `API_HASH`
- `BOT_TOKEN`
- `ADMIN_ID`
- `MONGO_URI`
- `MONGO_DB_NAME` (optional, default: `tg_session_vault`)
- `FERNET_KEY` (optional, auto-generated in MongoDB if left blank)
