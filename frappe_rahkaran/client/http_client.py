import json
import time
from urllib.parse import urlsplit

import frappe
import requests
from frappe import _

from frappe_rahkaran.client.exceptions import (
    AuthenticationError,
    RahkaranConnectionError,
    RahkaranResponseError,
)

REPORT_ENDPOINT = "/System/ReportingServices/Services/ReportExecutionService.svc/ExportReportToJson"
TIMEOUT_SECONDS = 30
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_RETRIES = 2


def validate_base_url(base_url):
    parsed = urlsplit((base_url or "").strip())
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise RahkaranConnectionError(
            _("Base URL must be a valid HTTPS URL without embedded credentials.")
        )
    if parsed.path not in ("", "/"):
        raise RahkaranConnectionError(
            _("Base URL must contain only the Rahkaran host and optional port.")
        )
    return f"https://{parsed.netloc}"


def response_cookies(response):
    headers = getattr(response.raw, "headers", None)
    values = []
    if headers is not None:
        getter = getattr(headers, "getlist", None) or getattr(headers, "get_all", None)
        if getter:
            values = getter("Set-Cookie") or []
    if not values and response.headers.get("Set-Cookie"):
        values = response.headers.get("Set-Cookie").split(",")
    cookies = [part.split(";", 1)[0].strip() for part in values]
    return "; ".join(cookie for cookie in cookies if "=" in cookie)


def _request_once(url, cookie, report_path):
    try:
        with requests.post(
            url,
            json={"reportPath": report_path},
            headers={
                "Cookie": cookie,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            timeout=TIMEOUT_SECONDS,
            allow_redirects=False,
            stream=True,
        ) as response:
            if response.status_code in (401, 403):
                return response.status_code, None
            if response.status_code in (502, 503, 504):
                return response.status_code, None
            if not response.ok:
                raise RahkaranResponseError(
                    _("Rahkaran report request failed (HTTP {0}).").format(response.status_code)
                )
            declared = response.headers.get("Content-Length")
            try:
                declared_size = int(declared) if declared else 0
            except (TypeError, ValueError):
                declared_size = 0
            if declared_size > MAX_RESPONSE_BYTES:
                raise RahkaranResponseError(_("Rahkaran report response exceeds the allowed size."))
            chunks, size = [], 0
            for chunk in response.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                size += len(chunk)
                if size > MAX_RESPONSE_BYTES:
                    raise RahkaranResponseError(
                        _("Rahkaran report response exceeds the allowed size.")
                    )
                chunks.append(chunk)
            return response.status_code, b"".join(chunks).decode(response.encoding or "utf-8")
    except requests.Timeout as exc:
        raise RahkaranConnectionError(_("Rahkaran request timed out.")) from exc
    except requests.RequestException as exc:
        raise RahkaranConnectionError(_("Rahkaran endpoint is unavailable.")) from exc


def request_report(report_path, http_request=_request_once):
    from frappe_rahkaran.auth.session_manager import get_session, invalidate

    settings = frappe.get_single("Rahkaran Settings")
    base_url = validate_base_url(settings.base_url)
    if (
        not isinstance(report_path, str)
        or not report_path.startswith("/DataSources/")
        or ".." in report_path.split("/")
        or "//" in report_path
        or len(report_path) > 255
    ):
        raise RahkaranResponseError(_("Report path must be a valid /DataSources path."))
    url = f"{base_url}{REPORT_ENDPOINT}"
    for auth_attempt in range(2):
        session = get_session(force=bool(auth_attempt))
        for transient_attempt in range(MAX_RETRIES):
            try:
                status, body = http_request(url, session["cookie"], report_path)
            except RahkaranConnectionError:
                if transient_attempt + 1 == MAX_RETRIES:
                    raise
                time.sleep(0.15)
                continue
            if status in (502, 503, 504):
                if transient_attempt + 1 == MAX_RETRIES:
                    raise RahkaranConnectionError(
                        _("Rahkaran report service is temporarily unavailable.")
                    )
                time.sleep(0.15)
                continue
            break
        if status not in (401, 403):
            try:
                result = json.loads(body)
                settings.db_set(
                    "last_successful_api_request",
                    frappe.utils.now_datetime(),
                    update_modified=False,
                )
                settings.db_set("last_error", "", update_modified=False)
                return result
            except (TypeError, ValueError) as exc:
                raise RahkaranResponseError(
                    _("Rahkaran report response is not valid JSON.")
                ) from exc
        invalidate()
        if auth_attempt:
            settings.db_set(
                {
                    "connection_status": "Error",
                    "last_error": _(
                        "Rahkaran session could not be authenticated after reconnecting."
                    ),
                },
                update_modified=False,
            )
            raise AuthenticationError(
                _("Rahkaran session could not be authenticated after reconnecting.")
            )
