import hashlib
import hmac
import re


def valid_signature(secret: str, body: bytes, signature: str | None) -> bool:
    if not secret or not signature or not re.fullmatch(r"sha256=[0-9a-f]{64}", signature):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature[7:])
