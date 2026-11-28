import os


class Config:
    API_ID = int(os.environ.get("API_ID", "0"))
    API_HASH = os.environ.get("API_HASH", "")
    BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
    ADMIN_ID = int(os.environ.get("ADMIN_ID", "0"))
    MONGO_URI = os.environ.get("MONGO_URI", "")
    MONGO_DB_NAME = os.environ.get("MONGO_DB_NAME", "tg_session_vault")
    FERNET_KEY = os.environ.get("FERNET_KEY", "")
    BUTTON_EMOJI_ID = os.environ.get("BUTTON_EMOJI_ID", "5368324170671202286")
