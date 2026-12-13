from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import get_datetime, now_datetime

from frappe_rahkaran.auth.session_login import login
from frappe_rahkaran.client.exceptions import AuthenticationError, ConnectionError, RahkaranError

SESSION_KEY = "frappe_rahkaran:session:v1"
LOGIN_LOCK_KEY = "frappe_rahkaran:login:v1"


def invalidate():
	"""Remove the ephemeral Rahkaran cookie from the per-site cache."""
	frappe.cache().delete_value(SESSION_KEY)


def _session_is_fresh(session, renew_before_seconds):
	try:
		return bool(
			session
			and session.get("cookie")
			and get_datetime(session["expires_at"])
			> now_datetime() + timedelta(seconds=renew_before_seconds)
		)
	except (KeyError, TypeError, ValueError):
		return False


def get_session(force=False, allow_disabled=False):
	"""Return or renew a shared session, coordinating login across Frappe workers."""
	settings = frappe.get_single("Rahkaran Settings")
	if not settings.enabled and not allow_disabled:
		raise AuthenticationError(_("Rahkaran connection is disabled."))
	if not settings.username:
		raise AuthenticationError(_("Rahkaran credentials are not configured."))
	password = settings.get_password("password")
	if not password:
		raise AuthenticationError(_("Rahkaran credentials are not configured."))
	renew_before = int(settings.renew_before_seconds or 60)
	cache = frappe.cache()
	initial = cache.get_value(SESSION_KEY)
	if not force and _session_is_fresh(initial, renew_before):
		return initial
	lock = cache.lock(
		LOGIN_LOCK_KEY,
		timeout=max(int(settings.timeout_seconds or 10) * 2 + 10, 30),
		blocking_timeout=15,
	)
	try:
		acquired = lock.acquire(blocking=True)
	except Exception as exc:
		raise ConnectionError(_("Could not acquire the Rahkaran login lock.")) from exc
	if not acquired:
		raise ConnectionError(_("Timed out waiting for another Rahkaran login."))
	try:
		current = cache.get_value(SESSION_KEY)
		# A concurrent worker may have renewed while this worker waited for the lock.
		if _session_is_fresh(current, renew_before) and (not force or current != initial):
			return current
		try:
			result = login(
				settings.base_url,
				settings.username,
				password,
				timeout=int(settings.timeout_seconds or 10),
			)
		except RahkaranError as exc:
			settings.db_set(
				{"connection_status": "Error", "last_error": str(exc)[:500]},
				update_modified=False,
			)
			raise
		except Exception as exc:
			message = _("Rahkaran login failed due to an invalid server response.")
			settings.db_set(
				{"connection_status": "Error", "last_error": message},
				update_modified=False,
			)
			raise AuthenticationError(message) from exc
		ttl_seconds = int(settings.session_ttl_minutes or 30) * 60
		expires_at = now_datetime() + timedelta(seconds=ttl_seconds)
		session = {"cookie": result["cookie"], "expires_at": str(expires_at)}
		cache.set_value(SESSION_KEY, session, expires_in_sec=ttl_seconds)
		settings.db_set("last_successful_login", now_datetime(), update_modified=False)
		settings.db_set("session_expires_at", expires_at, update_modified=False)
		settings.db_set("connection_status", "Connected", update_modified=False)
		settings.db_set("last_error", "", update_modified=False)
		return session
	finally:
		try:
			lock.release()
		except Exception:
			frappe.logger("frappe_rahkaran").warning(
				"Could not release the expired Rahkaran login lock"
			)
