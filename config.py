import os


class Config:
    API_ID = int(os.environ.get("API_ID", 0))
    API_HASH = os.environ.get("API_HASH", "")
    BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
    ADMIN_ID = int(os.environ.get("ADMIN_ID", 0))

    MONGO_URI = os.environ.get("MONGO_URI", "").strip()
    MONGO_DB_NAME = os.environ.get("MONGO_DB_NAME", os.environ.get("MONGO_DB", "account_store")).strip()
    MONGO_DB = MONGO_DB_NAME
    ENCRYPTION_KEY = os.environ.get("ENCRYPTION_KEY", "").strip()

    UPI_ID = os.environ.get("UPI_ID", "")
    STORE_NAME = os.environ.get("STORE_NAME", "PANEL SHOP")
    SUPPORT_USERNAME = os.environ.get("SUPPORT_USERNAME", "")
    SUPPORT_URL = os.environ.get("SUPPORT_URL", "")

    QR_GATEWAY_URL = os.environ.get("QR_GATEWAY_URL", "").strip()
    PAYMENT_VERIFY_URL = os.environ.get("PAYMENT_VERIFY_URL", "").strip()
    FAM_API_KEY = os.environ.get(
        "FAM_API_KEY",
        "Fam_ca59dd7923ed106297991a6143dc0c9b557b4df4",
    ).strip()
    WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "").strip()
