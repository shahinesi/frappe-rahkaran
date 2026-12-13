import base64
import re

from cryptography.hazmat.primitives.asymmetric import padding, rsa


def _key_bytes(value):
    text = str(value or "").strip()
    if not text:
        raise ValueError("RSA public key component is missing")
    if re.fullmatch(r"(?:[0-9a-fA-F]{2})+", text):
        return bytes.fromhex(text)
    return base64.b64decode(re.sub(r"\s+", "", text), validate=True)


def encrypt_password(session_id, password, modulus, exponent):
    """Match Rahkaran's SessionLogin contract: RSA PKCS#1 v1.5, uppercase hex."""
    n = int.from_bytes(_key_bytes(modulus), "big")
    e = int.from_bytes(_key_bytes(exponent), "big")
    key = rsa.RSAPublicNumbers(e, n).public_key()
    ciphertext = key.encrypt(f"{session_id}--{password}".encode(), padding.PKCS1v15())
    return ciphertext.hex().upper()
