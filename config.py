import os


class Config:
    API_ID = int(os.environ.get("API_ID", "0"))
    API_HASH = os.environ.get("API_HASH", "")
    BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
    ADMIN_ID = int(os.environ.get("ADMIN_ID", "0"))
    MONGO_URI = os.environ.get("MONGO_URI", "")
    MONGO_DB_NAME = os.environ.get("MONGO_DB_NAME", "tg_account_store")
    FERNET_KEY = os.environ.get("FERNET_KEY", "")
    UPI_ID = os.environ.get("UPI_ID", "yourupi@okaxis")
    STORE_NAME = os.environ.get("STORE_NAME", "Account Store TG")
    SUPPORT_USERNAME = os.environ.get("SUPPORT_USERNAME", "admin")
    SUPPORT_URL = os.environ.get("SUPPORT_URL", "").strip()
