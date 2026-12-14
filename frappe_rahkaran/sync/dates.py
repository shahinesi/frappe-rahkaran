"""Date parsing for values received from Rahkaran reports."""

import re
from datetime import date

from jalaali import Jalaali

_JALALI_DATE = re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})$")


def parse_report_date(value):
    """Return an ISO Gregorian date from an ISO or Jalali report date.

    Rahkaran's EmploymentDate is Jalali (for example ``1394/06/31``). ISO
    Gregorian dates are accepted as-is. Slash-form Gregorian years are accepted
    only in an explicitly Gregorian range, avoiding ambiguous interpretation.
    Empty values return None; malformed or ambiguous values raise ValueError.
    """
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str):
        raise ValueError("Report date must be a date or string")

    raw = value.strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        pass

    jalali_match = _JALALI_DATE.fullmatch(raw)
    if not jalali_match:
        raise ValueError("Report date must use YYYY-MM-DD or YYYY/MM/DD")

    year, month, day = map(int, jalali_match.groups())
    if 1200 <= year <= 1599:
        if not Jalaali.is_valid_jalaali_date(year, month, day):
            raise ValueError("Invalid Jalali report date")
        converted = Jalaali.to_gregorian(year, month, day)
        return date(converted["gy"], converted["gm"], converted["gd"]).isoformat()

    if 1700 <= year <= 2500:
        try:
            return date(year, month, day).isoformat()
        except ValueError as exc:
            raise ValueError("Invalid Gregorian report date") from exc

    # Do not silently interpret an unknown year as either calendar.
    raise ValueError("Report date year does not identify a supported calendar")
