import re
import xml.etree.ElementTree as ET

import requests
from frappe import _

from frappe_rahkaran.auth.crypto import encrypt_password
from frappe_rahkaran.client.exceptions import AuthenticationError, ConnectionError
from frappe_rahkaran.client.http_client import response_cookies
from frappe_rahkaran.rahkaran.doctype.rahkaran_settings.rahkaran_settings import (
	validate_base_url,
)

AUTH_PATH = "/Framework/Services/AuthenticationService.svc"
INVALID_CREDENTIAL_HINT = re.compile(
	r"invalid|incorrect|unauthorized|authentication|credential|password|username|"
	r"نامعتبر|اشتباه|احراز هویت|رمز عبور|کاربر",
	re.IGNORECASE,
)


def _parse_body(response):
	try:
		parsed = response.json()
		if isinstance(parsed, dict):
			return parsed
	except (ValueError, requests.JSONDecodeError):
		pass
	try:
		root = ET.fromstring(response.text)
		return {
			node.tag.split("}")[-1]: node.text
			for node in root.iter()
			if node.text and node.text.strip()
		}
	except ET.ParseError as exc:
		raise AuthenticationError(_("Rahkaran returned an invalid session response.")) from exc


def _pick_deep(value, names):
	wanted = {name.lower() for name in names}
	if isinstance(value, dict):
		for key, child in value.items():
			if key.lower() in wanted:
				return child
		for child in value.values():
			found = _pick_deep(child, names)
			if found is not None:
				return found
	return None


def _check_success(response, body):
	if response.status_code in (401, 403):
		raise AuthenticationError(_("Rahkaran rejected the supplied credentials."))
	if response.status_code == 500 and INVALID_CREDENTIAL_HINT.search(body or ""):
		raise AuthenticationError(_("Rahkaran rejected the supplied credentials."))
	if not response.ok:
		raise ConnectionError(
			_("Rahkaran authentication request failed (HTTP {0}).").format(response.status_code)
		)


def login(base_url, username, password, timeout=10):
	"""Perform the verified SessionLogin challenge and return a fresh Cookie."""
	base_url = validate_base_url(base_url)
	if not username or not password:
		raise AuthenticationError(_("Rahkaran username and password are required."))
	session_url = f"{base_url}{AUTH_PATH}/Session"
	try:
		challenge = requests.get(
			session_url,
			headers={"Accept": "application/json"},
			timeout=timeout,
			allow_redirects=False,
		)
	except requests.Timeout as exc:
		raise ConnectionError(_("Rahkaran authentication request timed out.")) from exc
	except requests.RequestException as exc:
		raise ConnectionError(_("Rahkaran authentication endpoint is unavailable.")) from exc
	_check_success(challenge, challenge.text)
	payload = _parse_body(challenge)
	session_id = _pick_deep(payload, ("id", "sessionId"))
	modulus = _pick_deep(payload, ("M", "rsa.M", "rsa_m"))
	exponent = _pick_deep(payload, ("E", "rsa.E", "rsa_e"))
	if not session_id or modulus is None or exponent is None:
		raise AuthenticationError(_("Rahkaran session response is missing required RSA fields."))
	encrypted_password = encrypt_password(session_id, password, modulus, exponent)
	challenge_cookie = response_cookies(challenge)
	headers = {"Accept": "application/json", "Content-Type": "application/json"}
	if challenge_cookie:
		headers["Cookie"] = challenge_cookie
	try:
		result = requests.post(
			f"{base_url}{AUTH_PATH}/Login",
			json={
				"sessionId": str(session_id),
				"username": username,
				"password": encrypted_password,
			},
			headers=headers,
			timeout=timeout,
			allow_redirects=False,
		)
	except requests.Timeout as exc:
		raise ConnectionError(_("Rahkaran authentication request timed out.")) from exc
	except requests.RequestException as exc:
		raise ConnectionError(_("Rahkaran authentication endpoint is unavailable.")) from exc
	_check_success(result, result.text)
	# The source adapter intentionally falls back to the challenge Cookie if Login omits one.
	cookie = response_cookies(result) or challenge_cookie
	if not cookie:
		raise AuthenticationError(_("Rahkaran did not return an authentication cookie."))
	return {"cookie": cookie}
