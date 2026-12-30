"""Signatures as in Standard Webhooks, and the secrets behind them.

An API key is only ever compared, so a hash is enough. A signing secret has to be used, so it's
encrypted with a key that isn't in the database: a copy of the database alone can't sign anything.
"""

import base64
import hashlib
import hmac
import secrets

from cryptography.fernet import Fernet
from pydantic import SecretStr

PREFIX = "whsec_"


def new_secret() -> str:
    return PREFIX + base64.b64encode(secrets.token_bytes(32)).decode()


def sign(secret: str, message_id: str, timestamp: int, body: bytes) -> str:
    key = base64.b64decode(secret.removeprefix(PREFIX))
    signed = f"{message_id}.{timestamp}.".encode() + body
    return "v1," + base64.b64encode(hmac.digest(key, signed, hashlib.sha256)).decode()


def lock(secret: str, key: SecretStr) -> bytes:
    return Fernet(key.get_secret_value()).encrypt(secret.encode())


def unlock(locked: bytes, key: SecretStr) -> str:
    """Raises cryptography's InvalidToken when the key is a different one or the bytes changed."""
    return Fernet(key.get_secret_value()).decrypt(locked).decode()
