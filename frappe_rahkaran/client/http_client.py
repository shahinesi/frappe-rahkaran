import json
import time
from urllib.parse import urljoin

import frappe
import requests
from frappe import _
from frappe.utils import now_datetime

from frappe_rahkaran.client.exceptions import AuthenticationError, ConnectionError, ResponseError
from frappe_rahkaran.rahkaran.doctype.rahkaran_settings.rahkaran_settings import (
	validate_base_url,
)

REPORTING_PATH = "/System/ReportingServices/Services/ReportExecutionService.svc/ExportReportToJson"
MAX_REPORT_BYTES = 8 * 1024 * 1024
MAX_TRANSIENT_ATTEMPTS = 2
RETRYABLE_STATUSES = {502, 503, 504}


def response_cookies(response):
	"""Extract Cookie pairs only, never attributes such as Path, Secure or Expires."""
	headers = getattr(getattr(response, "raw", None), "headers", None)
	if headers is not None:
		getter = getattr(headers, "getlist", None) or getattr(headers, "get_all", None)
		if getter:
			values = getter("Set-Cookie") or []
			pairs = [str(value).split(";", 1)[0].strip() for value in values]
			cookies = "; ".join(pair for pair in pairs if "=" in pair)
			if cookies:
				return cookies
	jar = getattr(response, "cookies", None)
	if jar:
		return "; ".join(f"{name}={value}" for name, value in jar.items())
	value = getattr(response, "headers", {}).get("Set-Cookie")
	return str(value).split(";", 1)[0].strip() if value and "=" in value else ""


def _read_bounded(response, max_bytes):
	declared = response.headers.get("Content-Length")
	try:
		declared_size = int(declared) if declared else 0
	except (ValueError, TypeError):
		declared_size = 0
	if declared_size > max_bytes:
		raise ResponseError(_("Rahkaran response exceeds the configured size limit."))
	chunks = []
	size = 0
	for chunk in response.iter_content(chunk_size=65536):
		if not chunk:
			continue
		size += len(chunk)
		if size > max_bytes:
			raise ResponseError(_("Rahkaran response exceeds the configured size limit."))
		chunks.append(chunk)
	try:
		return b"".join(chunks).decode(response.encoding or "utf-8")
	except UnicodeDecodeError as exc:
		raise ResponseError(_("Rahkaran response encoding is invalid.")) from exc


def request_json(method, endpoint, payload=None, *, timeout=None, max_bytes=MAX_REPORT_BYTES):
	"""POST to the single supported Reporting endpoint through the shared session manager."""
	if method.upper() != "POST" or endpoint != REPORTING_PATH:
		raise ResponseError(_("The requested Rahkaran endpoint is not supported."))
	from frappe_rahkaran.auth.session_manager import get_session, invalidate

	settings = frappe.get_single("Rahkaran Settings")
	base_url = validate_base_url(settings.base_url)
	url = urljoin(f"{base_url}/", endpoint.lstrip("/"))
	request_timeout = int(timeout or settings.report_timeout_seconds or 30)
	for auth_attempt in range(2):
		session = get_session(force=bool(auth_attempt))
		status = None
		body = None
		for transient_attempt in range(MAX_TRANSIENT_ATTEMPTS):
			try:
				with requests.request(
					"POST",
					url,
					json=payload,
					headers={
						"Cookie": session["cookie"],
						"Accept": "application/json",
						"Content-Type": "application/json",
					},
					timeout=request_timeout,
					allow_redirects=False,
					stream=True,
				) as response:
					status = response.status_code
					if status in (401, 403) or status in RETRYABLE_STATUSES:
						body = None
					else:
						if not response.ok:
							raise ResponseError(
								_("Rahkaran request failed (HTTP {0}).").format(status)
							)
						body = _read_bounded(response, max_bytes)
			except requests.Timeout as exc:
					if transient_attempt + 1 == MAX_TRANSIENT_ATTEMPTS:
						raise ConnectionError(_("Rahkaran request timed out.")) from exc
					time.sleep(0.15)
					continue
			except requests.RequestException as exc:
					if transient_attempt + 1 == MAX_TRANSIENT_ATTEMPTS:
						raise ConnectionError(_("Rahkaran endpoint is unavailable.")) from exc
					time.sleep(0.15)
					continue
			if status in RETRYABLE_STATUSES:
				if transient_attempt + 1 == MAX_TRANSIENT_ATTEMPTS:
					raise ConnectionError(_("Rahkaran report service is temporarily unavailable."))
				time.sleep(0.15)
				continue
			break
		if status in (401, 403):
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
			continue
		try:
			result = json.loads(body)
		except (TypeError, ValueError) as exc:
			raise ResponseError(_("Rahkaran response is not valid JSON.")) from exc
		settings.db_set("last_successful_api_request", now_datetime(), update_modified=False)
		settings.db_set("last_error", "", update_modified=False)
		return result
	raise AuthenticationError(_("Rahkaran authentication failed."))
