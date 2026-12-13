import base64
import re

from cryptography.hazmat.primitives.asymmetric import padding, rsa
from frappe import _

from frappe_rahkaran.client.exceptions import AuthenticationError


def _key_bytes(value):
	text = re.sub(r"\s+", "", str(value or ""))
	if not text:
		raise AuthenticationError(_("Rahkaran RSA key data is missing."))
	if re.fullmatch(r"(?:[0-9a-f]{2})+", text, re.IGNORECASE):
		return bytes.fromhex(text)
	# Node Buffer accepts standard and URL-safe Base64. Normalize both forms here.
	text = text.replace("-", "+").replace("_", "/")
	text += "=" * ((-len(text)) % 4)
	try:
		return base64.b64decode(text, validate=True)
	except (ValueError, base64.binascii.Error) as exc:
		raise AuthenticationError(_("Rahkaran RSA key data is invalid.")) from exc


def encrypt_password(session_id, password, modulus, exponent):
	"""Encrypt the exact SessionLogin payload using RSA PKCS#1 v1.5."""
	try:
		n = int.from_bytes(_key_bytes(modulus), "big")
		e = int.from_bytes(_key_bytes(exponent), "big")
		key = rsa.RSAPublicNumbers(e, n).public_key()
		ciphertext = key.encrypt(
			f"{session_id}--{password}".encode(), padding.PKCS1v15()
		)
	except (ValueError, TypeError) as exc:
		raise AuthenticationError(_("Rahkaran RSA public key could not be used.")) from exc
	return ciphertext.hex().upper()
