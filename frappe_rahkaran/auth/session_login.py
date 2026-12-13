import re
import xml.etree.ElementTree as ET

import requests
from frappe import _

from frappe_rahkaran.auth.crypto import encrypt_password
from frappe_rahkaran.client.exceptions import AuthenticationError, RahkaranConnectionError
from frappe_rahkaran.client.http_client import response_cookies, validate_base_url

AUTH_PATH = "/Framework/Services/AuthenticationService.svc"


def _payload(response):
    try:
        value = response.json()
        if isinstance(value, dict):
            return value
    except (ValueError, requests.JSONDecodeError):
        pass
    try:
        root = ET.fromstring(response.text)
        return {child.tag.split("}")[-1]: child.text for child in root.iter() if child.text}
    except ET.ParseError as exc:
        raise AuthenticationError(_("Rahkaran returned an invalid session response.")) from exc


def _pick(value, names):
    wanted = {name.lower() for name in names}
    if isinstance(value, dict):
        for key, child in value.items():
            if key.lower() in wanted:
                return child
        for child in value.values():
            found = _pick(child, names)
            if found is not None:
                return found
    return None


def login(base_url, username, password, http=None):
    base_url = validate_base_url(base_url)
    http = http or requests.Session()
    session_url = f"{base_url.rstrip('/')}{AUTH_PATH}/Session"
    try:
        first = http.get(
            session_url, headers={"Accept": "application/json"}, timeout=10, allow_redirects=False
        )
        if not first.ok:
            raise AuthenticationError(
                _("Rahkaran session initialization failed (HTTP {0}).").format(first.status_code)
            )
        data = _payload(first)
        session_id = _pick(data, ("id", "sessionId"))
        modulus = _pick(data, ("M", "rsa.M", "rsa_m"))
        exponent = _pick(data, ("E", "rsa.E", "rsa_e"))
        if not session_id or modulus is None or exponent is None:
            raise AuthenticationError(
                _("Rahkaran session response is missing required RSA fields.")
            )
        encrypted = encrypt_password(session_id, password, modulus, exponent)
        login = http.post(
            f"{base_url.rstrip('/')}{AUTH_PATH}/Login",
            json={"sessionId": session_id, "username": username, "password": encrypted},
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                **({"Cookie": response_cookies(first)} if response_cookies(first) else {}),
            },
            timeout=10,
            allow_redirects=False,
        )
    except requests.Timeout as exc:
        raise RahkaranConnectionError(_("Connection to Rahkaran timed out.")) from exc
    except requests.RequestException as exc:
        raise RahkaranConnectionError(
            _("Rahkaran authentication endpoint is unavailable.")
        ) from exc
    if login.status_code in (401, 403) or (
        login.status_code == 500
        and re.search(
            (
                r"invalid|incorrect|unauthorized|authentication|credential|password|username|"
                r"نامعتبر|اشتباه|احراز هویت|رمز عبور|کاربر"
            ),
            login.text,
            re.I,
        )
    ):
        raise AuthenticationError(_("Rahkaran rejected the supplied credentials."))
    if not login.ok:
        raise RahkaranConnectionError(
            _("Rahkaran login failed (HTTP {0}).").format(login.status_code)
        )
    cookie = response_cookies(login) or response_cookies(first)
    if not cookie:
        raise AuthenticationError(_("Rahkaran did not return an authentication cookie."))
    return {"cookie": cookie, "expires_at": None}
