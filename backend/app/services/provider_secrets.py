"""Read legacy credentials and protect new values when a deployment key is set."""

import base64
import hashlib
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..core.config import get_settings


_PREFIX = "gateway:v1:"


class ProviderSecretError(ValueError):
    pass


def key_encryption_enabled() -> bool:
    secret = get_settings().api_key_encryption_secret.strip()
    return secret not in {"", "replace-me", "replace-with-another-long-random-secret"}


def _cipher() -> AESGCM | None:
    if not key_encryption_enabled():
        return None
    secret = get_settings().api_key_encryption_secret.strip()
    return AESGCM(hashlib.sha256(secret.encode()).digest())


def protect_api_key(key: str, provider: str, base_url: str) -> str:
    cipher = _cipher()
    if not key or cipher is None:
        return key
    nonce = os.urandom(12)
    data = cipher.encrypt(nonce, key.encode(), f"{provider}\n{base_url}".encode())
    return _PREFIX + base64.urlsafe_b64encode(nonce + data).decode("ascii")


def reveal_api_key(value: str, provider: str, base_url: str) -> str:
    if not value.startswith(_PREFIX):
        return value
    cipher = _cipher()
    if cipher:
        try:
            data = base64.urlsafe_b64decode(value[len(_PREFIX):])
            return cipher.decrypt(data[:12], data[12:], f"{provider}\n{base_url}".encode()).decode()
        except (InvalidTag, ValueError):
            pass
    raise ProviderSecretError("已保存的密钥无法解密，请检查 API_KEY_ENCRYPTION_SECRET 或重新录入密钥。")
