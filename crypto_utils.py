from cryptography.fernet import Fernet
from db import get_or_create_fernet_key


def get_cipher() -> Fernet:
    key = get_or_create_fernet_key()
    return Fernet(key.encode("utf-8"))


def encrypt_text(plain_text: str) -> str:
    if not plain_text:
        return ""
    return get_cipher().encrypt(plain_text.encode("utf-8")).decode("utf-8")


def decrypt_text(cipher_text: str) -> str:
    if not cipher_text:
        return ""
    return get_cipher().decrypt(cipher_text.encode("utf-8")).decode("utf-8")
