import os


def _parse_int(val: str, default: int = 0) -> int:
    cleaned = str(val or "").strip()
    if not cleaned:
        return default
    try:
        return int(cleaned)
    except ValueError:
        return default


class Config:
    API_ID = _parse_int(os.environ.get("API_ID", "0"), 0)
    API_HASH = os.environ.get("API_HASH", "").strip()
    BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
    ADMIN_ID = _parse_int(os.environ.get("ADMIN_ID", "0"), 0)
    MONGO_URI = os.environ.get("MONGO_URI", "").strip()
    MONGO_DB_NAME = os.environ.get("MONGO_DB_NAME", "tg_account_store").strip()
    FERNET_KEY = os.environ.get("FERNET_KEY", "").strip()
    UPI_ID = os.environ.get("UPI_ID", "yourupi@okaxis").strip()
    STORE_NAME = os.environ.get("STORE_NAME", "Account Store TG").strip()
    SUPPORT_USERNAME = os.environ.get("SUPPORT_USERNAME", "admin").strip()
    SUPPORT_URL = os.environ.get("SUPPORT_URL", "").strip()
