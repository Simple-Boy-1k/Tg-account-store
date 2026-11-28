from cryptography.fernet import Fernet
from db import get_or_create_fernet_key


def get_cipher() -> Fernet:
    key = get_or_create_fernet_key()
    if isinstance(key, bytes):
        raw_key = key.strip()
    else:
        raw_key = str(key or "").strip().encode("utf-8")
    return Fernet(raw_key)


def encrypt_text(plain_text: str) -> str:
    if not plain_text:
        return ""
    return get_cipher().encrypt(str(plain_text).encode("utf-8")).decode("utf-8")


def decrypt_text(cipher_text: str) -> str:
    if not cipher_text:
        return ""
    return get_cipher().decrypt(str(cipher_text).strip().encode("utf-8")).decode("utf-8")
