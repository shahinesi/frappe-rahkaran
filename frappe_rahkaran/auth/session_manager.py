from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import get_datetime, now_datetime

from frappe_rahkaran.auth.session_login import login
from frappe_rahkaran.client.exceptions import AuthenticationError, RahkaranError

SESSION_KEY = "frappe_rahkaran:session"
SESSION_TTL_SECONDS = (
    30 * 60
)  # Derived from the reference implementation, not a server-observed TTL.
RENEW_BEFORE_SECONDS = 60


def _cache():
    return frappe.cache()


def invalidate():
    _cache().delete_value(SESSION_KEY)


def get_session(force=False, allow_disabled=False):
    settings = frappe.get_single("Rahkaran Settings")
    if not settings.enabled and not allow_disabled:
        raise AuthenticationError("Rahkaran connection is disabled.")
    if not settings.username or not settings.get_password("password"):
        raise AuthenticationError("Rahkaran credentials are not configured.")
    cache = _cache()
    initial = cache.get_value(SESSION_KEY)
    if not force:
        cached = initial
        if cached and get_datetime(cached["expires_at"]) > now_datetime() + timedelta(
            seconds=RENEW_BEFORE_SECONDS
        ):
            return cached
    lock = cache.lock("frappe_rahkaran:login", timeout=30, blocking_timeout=15)
    with lock:
        # A competing worker may have refreshed while this worker waited for the lock.
        cached = cache.get_value(SESSION_KEY)
        if (
            cached
            and (not force or cached != initial)
            and get_datetime(cached["expires_at"])
            > now_datetime() + timedelta(seconds=RENEW_BEFORE_SECONDS)
        ):
            return cached
        try:
            result = login(settings.base_url, settings.username, settings.get_password("password"))
        except RahkaranError as exc:
            settings.db_set(
                {"connection_status": "Error", "last_error": str(exc)[:500]},
                update_modified=False,
            )
            raise
        except Exception as exc:
            settings.db_set(
                {
                    "connection_status": "Error",
                    "last_error": _("Rahkaran login failed due to an invalid server response."),
                },
                update_modified=False,
            )
            raise AuthenticationError(
                _("Rahkaran login failed due to an invalid server response.")
            ) from exc
        expires = now_datetime() + timedelta(seconds=SESSION_TTL_SECONDS)
        result["expires_at"] = str(expires)
        cache.set_value(SESSION_KEY, result, expires_in_sec=SESSION_TTL_SECONDS)
        settings.db_set("last_successful_login", now_datetime(), update_modified=False)
        settings.db_set("session_expires_at", expires, update_modified=False)
        settings.db_set("connection_status", "Connected", update_modified=False)
        settings.db_set("last_error", "", update_modified=False)
        return result
