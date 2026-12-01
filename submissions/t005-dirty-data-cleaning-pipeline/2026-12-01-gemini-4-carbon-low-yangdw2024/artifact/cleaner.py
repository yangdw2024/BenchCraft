"""BenchCraft T-005: Zero-Dependency Dirty Data Cleaning Pipeline."""
from __future__ import annotations

import copy
import math
import re
from datetime import datetime
from typing import Any

# Zero-width characters and ASCII control characters (\x00-\x1f, \x7f)
_ZERO_WIDTH_AND_CTRL_RE = re.compile(
    r"[\x00-\x1f\x7f\u200b\u200c\u200d\u2060\ufeff]"
)

# Basic email validation: local@domain.tld
# No spaces, no '@', domain has at least one dot, non-empty parts, TLD >= 2 letters/alnum
_EMAIL_RE = re.compile(
    r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z]{2,}$"
)

_FORMULA_PREFIXES = ("=", "+", "-", "@")

_CURRENCY_SYMBOLS: dict[str, str] = {
    "$": "USD",
    "US$": "USD",
    "€": "EUR",
    "¥": "CNY",
    "￥": "CNY",
    "£": "GBP",
}

_ISO_CURRENCIES = {"USD", "EUR", "CNY", "GBP", "JPY", "CAD", "AUD", "CHF", "HKD", "SGD", "RMB"}

_MONTH_MAP: dict[str, int] = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


def _clean_text(val: Any) -> str:
    """Strip zero-width characters, ASCII control characters, and surrounding whitespace."""
    if val is None:
        return ""
    s = str(val)
    s = _ZERO_WIDTH_AND_CTRL_RE.sub("", s)
    return s.strip()


def _neutralize_formula(s: str) -> str:
    """Prefix CSV formula injection triggers with a single quote."""
    if s and s.startswith(_FORMULA_PREFIXES):
        return "'" + s
    return s


def _validate_calendar_date(year: int, month: int, day: int) -> str | None:
    """Validate calendar date and format as YYYY-MM-DD."""
    if not (1 <= year <= 9999):
        return None
    try:
        dt = datetime(year, month, day)
        return f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}"
    except ValueError:
        return None


def _parse_date(raw_date: Any) -> str | None:
    """Parse supported date formats into YYYY-MM-DD; return None if invalid."""
    if raw_date is None or isinstance(raw_date, bool):
        return None
    s = _clean_text(raw_date)
    if not s:
        return None

    # 1. ISO 8601 datetime e.g. YYYY-MM-DDTHH:MM:SSZ, YYYY-MM-DDTHH:MM:SS+00:00, YYYY-MM-DD HH:MM:SS
    m_iso = re.match(
        r"^(\d{4})-(\d{1,2})-(\d{1,2})"
        r"(?:[T\s](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?$",
        s,
    )
    if m_iso:
        year, month, day = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        if m_iso.group(4) is not None:
            hh, mm, ss = int(m_iso.group(4)), int(m_iso.group(5)), int(m_iso.group(6))
            if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
                return None
        return _validate_calendar_date(year, month, day)

    # 2. YYYY/MM/DD or YYYY.MM.DD
    m_ymd_slash = re.match(r"^(\d{4})[/.](\d{1,2})[/.](\d{1,2})$", s)
    if m_ymd_slash:
        return _validate_calendar_date(
            int(m_ymd_slash.group(1)),
            int(m_ymd_slash.group(2)),
            int(m_ymd_slash.group(3)),
        )

    # 3. DD-MM-YYYY or DD/MM/YYYY or DD.MM.YYYY
    m_dmy = re.match(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$", s)
    if m_dmy:
        day, month, year = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        return _validate_calendar_date(year, month, day)

    # 4. Month name formats: "Nov 5, 2026", "November 05 2026", "5 Nov 2026", "5 Nov, 2026"
    m_mon_first = re.match(r"^([A-Za-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})$", s)
    if m_mon_first:
        mon_key = m_mon_first.group(1).lower()
        if mon_key in _MONTH_MAP:
            return _validate_calendar_date(
                int(m_mon_first.group(3)),
                _MONTH_MAP[mon_key],
                int(m_mon_first.group(2)),
            )

    m_day_first = re.match(r"^(\d{1,2})\s+([A-Za-z]+)\.?,?\s+(\d{4})$", s)
    if m_day_first:
        mon_key = m_day_first.group(2).lower()
        if mon_key in _MONTH_MAP:
            return _validate_calendar_date(
                int(m_day_first.group(3)),
                _MONTH_MAP[mon_key],
                int(m_day_first.group(1)),
            )

    return None


def _parse_numeric_string(num_str: str) -> float | None:
    """Parse US and EU number formats like '1,299.50', '45,20', '1.299,50'."""
    s = num_str.strip().replace(" ", "").replace("\u00a0", "")
    if not s:
        return None

    # Reject explicit signs if negative, allow leading '+'
    if s.startswith("-"):
        return None
    if s.startswith("+"):
        s = s[1:].strip()
    if not s:
        return None

    # Only digits, dots, commas allowed
    if not re.match(r"^[0-9.,]+$", s):
        return None

    has_comma = "," in s
    has_dot = "." in s

    if has_comma and has_dot:
        last_comma = s.rfind(",")
        last_dot = s.rfind(".")
        if last_dot > last_comma:
            # US format: 1,234,567.89
            parts = s.split(".")
            if len(parts) != 2:
                return None
            int_part, dec_part = parts
            if not re.match(r"^\d{1,3}(,\d{3})*$", int_part):
                return None
            normalized = int_part.replace(",", "") + "." + dec_part
        else:
            # EU format: 1.234.567,89
            parts = s.split(",")
            if len(parts) != 2:
                return None
            int_part, dec_part = parts
            if not re.match(r"^\d{1,3}(\.\d{3})*$", int_part):
                return None
            normalized = int_part.replace(".", "") + "." + dec_part
    elif has_comma:
        # Could be decimal comma ("45,20", "45,5") or thousands ("1,000", "1,234,567")
        parts = s.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            normalized = parts[0] + "." + parts[1]
        elif re.match(r"^\d{1,3}(,\d{3})+$", s):
            normalized = s.replace(",", "")
        else:
            return None
    elif has_dot:
        parts = s.split(".")
        if len(parts) == 2:
            if parts[0] == "" and parts[1] == "":
                return None
            normalized = s
        elif re.match(r"^\d{1,3}(\.\d{3})+$", s):
            normalized = s.replace(".", "")
        else:
            return None
    else:
        normalized = s

    try:
        val = float(normalized)
    except ValueError:
        return None

    if not math.isfinite(val) or val < 0:
        return None
    return round(val, 2)


def _parse_amount_and_currency(raw_amount: Any, raw_currency: Any) -> tuple[float, str] | None:
    """Parse amount and currency into (float_amount, currency_code) or None if invalid."""
    explicit_curr = _clean_text(raw_currency).upper() if raw_currency is not None else ""
    if explicit_curr == "RMB":
        explicit_curr = "CNY"
    if explicit_curr in _CURRENCY_SYMBOLS:
        explicit_curr = _CURRENCY_SYMBOLS[explicit_curr]

    if raw_amount is None or isinstance(raw_amount, bool):
        return None

    if isinstance(raw_amount, (int, float)):
        val = float(raw_amount)
        if not math.isfinite(val) or val < 0:
            return None
        curr = explicit_curr if explicit_curr else "USD"
        if not re.match(r"^[A-Z]{3}$", curr):
            return None
        return (round(val, 2), curr)

    if not isinstance(raw_amount, str):
        return None

    s = _clean_text(raw_amount)
    if not s:
        return None

    # Reject NaN / Inf strings or parentheses accounting negatives like "(100.00)"
    low = s.lower()
    if "nan" in low or "inf" in low or (s.startswith("(") and s.endswith(")")):
        return None
    if "-" in s:
        return None

    detected_curr = ""

    # Check symbol prefixes/suffixes (longest symbol first, e.g., US$)
    for sym in sorted(_CURRENCY_SYMBOLS.keys(), key=len, reverse=True):
        if s.startswith(sym):
            detected_curr = _CURRENCY_SYMBOLS[sym]
            s = s[len(sym):].strip()
            break
        if s.endswith(sym):
            detected_curr = _CURRENCY_SYMBOLS[sym]
            s = s[:-len(sym)].strip()
            break

    # Check 3-letter ISO currency code prefix or suffix (e.g., "USD 100.00" or "100.00 EUR")
    if not detected_curr:
        m_pre = re.match(r"^([A-Za-z]{3})\s*(.+)$", s)
        if m_pre and m_pre.group(1).upper() in _ISO_CURRENCIES:
            code = m_pre.group(1).upper()
            detected_curr = "CNY" if code == "RMB" else code
            s = m_pre.group(2).strip()
        else:
            m_suf = re.match(r"^(.+?)\s*([A-Za-z]{3})$", s)
            if m_suf and m_suf.group(2).upper() in _ISO_CURRENCIES:
                code = m_suf.group(2).upper()
                detected_curr = "CNY" if code == "RMB" else code
                s = m_suf.group(1).strip()

    # Check if negative sign appeared after currency symbol e.g. "$-10.00" or "$ -10.00"
    if s.startswith("-"):
        return None

    parsed_val = _parse_numeric_string(s)
    if parsed_val is None:
        return None

    if detected_curr and explicit_curr and detected_curr != explicit_curr:
        # Conflicting currency between symbol and explicit field -> prefer detected symbol if explicit was empty,
        # or if conflicting, check if explicit is valid ISO. Usually symbol is authoritative or explicit overrides;
        # keep detected_curr if present unless explicit_curr matches. If they conflict, still valid currency:
        # use detected_curr from the amount string itself unless detected_curr is empty.
        final_curr = detected_curr
    else:
        final_curr = detected_curr or explicit_curr or "USD"

    if not re.match(r"^[A-Z]{3}$", final_curr):
        return None

    return (parsed_val, final_curr)


def _clean_phone(raw_phone: Any) -> str | None:
    """Keep only digits and an optional leading '+'. Return None if missing or empty."""
    if raw_phone is None or isinstance(raw_phone, bool):
        return None
    s = _clean_text(raw_phone)
    if not s:
        return None

    has_leading_plus = s.startswith("+")
    digits = re.sub(r"\D", "", s)
    if not digits:
        return None
    return ("+" + digits) if has_leading_plus else digits


def _validate_email(raw_email: Any) -> str | None:
    """Clean, lowercase, and validate basic local@domain.tld format."""
    if raw_email is None or not isinstance(raw_email, str):
        return None
    email = _clean_text(raw_email).lower()
    if not email:
        return None
    if ".." in email:
        return None
    local, sep, domain = email.partition("@")
    if not sep or not local or not domain:
        return None
    if local.startswith(".") or local.endswith("."):
        return None
    if not _EMAIL_RE.match(email):
        return None
    return email


def _parse_updated_at_key(updated_at_str: str) -> tuple[int, float | str]:
    """Create a comparable key for ISO timestamps with graceful fallback to string comparison."""
    if not updated_at_str:
        return (0, "")
    iso_candidate = updated_at_str
    if iso_candidate.endswith("Z"):
        iso_candidate = iso_candidate[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is not None:
            return (2, dt.timestamp())
        return (1, updated_at_str)
    except ValueError:
        return (1, updated_at_str)


def _is_newer(candidate_ts: str, incumbent_ts: str) -> bool:
    """Determine whether candidate updated_at is newer than incumbent updated_at."""
    if candidate_ts == incumbent_ts:
        # Tie-breaker: later row in input stream wins (>= semantics) or keep deterministic
        return True
    cand_key = _parse_updated_at_key(candidate_ts)
    inc_key = _parse_updated_at_key(incumbent_ts)
    if cand_key[0] == inc_key[0]:
        return cand_key[1] > inc_key[1]  # type: ignore[operator]
    if cand_key[0] == 0:
        return False
    if inc_key[0] == 0:
        return True
    return candidate_ts > incumbent_ts


def _quarantine_entry(raw_row: Any, reason: str) -> dict[str, Any]:
    """Build a quarantine entry preserving the original raw row and rejection reason."""
    row_copy = copy.deepcopy(raw_row) if isinstance(raw_row, dict) else raw_row
    return {
        "row": row_copy,
        "raw": row_copy,
        "reason": reason,
    }


def clean_records(raw_rows: list[dict]) -> dict:
    """Clean, validate, deduplicate, and sanitize raw order records."""
    if raw_rows is None:
        raw_rows = []

    input_count = len(raw_rows)
    quarantined: list[dict[str, Any]] = []
    dedup_map: dict[tuple[str, str], dict[str, Any]] = {}
    deduplicated_count = 0

    for raw_row in raw_rows:
        if not isinstance(raw_row, dict):
            quarantined.append(_quarantine_entry(raw_row, "MISSING_ORDER_ID"))
            continue

        # 1. Clean all string fields in a working copy
        cleaned_fields: dict[str, Any] = {}
        for k, v in raw_row.items():
            key = _clean_text(k) if isinstance(k, str) else k
            if isinstance(v, str):
                cleaned_fields[key] = _clean_text(v)
            else:
                cleaned_fields[key] = v

        # 2. Validate order_id
        raw_order_id = cleaned_fields.get("order_id")
        if raw_order_id is None or isinstance(raw_order_id, bool):
            order_id = ""
        elif isinstance(raw_order_id, str):
            order_id = raw_order_id
        else:
            order_id = _clean_text(raw_order_id)

        if not order_id:
            quarantined.append(_quarantine_entry(raw_row, "MISSING_ORDER_ID"))
            continue

        # 3. Validate email
        raw_email = raw_row.get("email")
        email = _validate_email(raw_email)
        if email is None:
            quarantined.append(_quarantine_entry(raw_row, "INVALID_EMAIL"))
            continue

        # 4. Validate order_date
        order_date = _parse_date(raw_row.get("order_date"))
        if order_date is None:
            quarantined.append(_quarantine_entry(raw_row, "INVALID_DATE"))
            continue

        # 5. Validate amount + currency
        parsed_money = _parse_amount_and_currency(
            raw_row.get("amount"),
            raw_row.get("currency"),
        )
        if parsed_money is None:
            quarantined.append(_quarantine_entry(raw_row, "INVALID_AMOUNT"))
            continue
        amount, currency = parsed_money

        # 6. Sanitize optional / text fields & neutralize formula injection
        phone = _clean_phone(raw_row.get("phone"))

        raw_customer_name = cleaned_fields.get("customer_name")
        customer_name = (
            _neutralize_formula(_clean_text(raw_customer_name))
            if raw_customer_name is not None
            else ""
        )

        raw_note = cleaned_fields.get("note")
        note = (
            _neutralize_formula(_clean_text(raw_note))
            if raw_note is not None
            else ""
        )

        raw_updated_at = cleaned_fields.get("updated_at")
        updated_at = _clean_text(raw_updated_at) if raw_updated_at is not None else ""

        # Build standardized record preserving extra cleaned fields if present
        record: dict[str, Any] = {}
        for k, v in cleaned_fields.items():
            if k not in {
                "order_id",
                "email",
                "order_date",
                "amount",
                "currency",
                "phone",
                "customer_name",
                "note",
                "updated_at",
            }:
                record[k] = copy.deepcopy(v)

        record["order_id"] = order_id
        record["email"] = email
        record["order_date"] = order_date
        record["amount"] = amount
        record["currency"] = currency
        record["phone"] = phone
        if "customer_name" in cleaned_fields or customer_name:
            record["customer_name"] = customer_name
        if "note" in cleaned_fields or note:
            record["note"] = note
        if "updated_at" in cleaned_fields or updated_at:
            record["updated_at"] = updated_at

        # 7. Idempotent deduplication by (email, order_id), keeping latest updated_at
        dedup_key = (email, order_id)
        if dedup_key in dedup_map:
            deduplicated_count += 1
            incumbent_rec = dedup_map[dedup_key]
            incumbent_ts = incumbent_rec.get("_updated_at_sort", "")
            if _is_newer(updated_at, incumbent_ts):
                record["_updated_at_sort"] = updated_at
                dedup_map[dedup_key] = record
        else:
            record["_updated_at_sort"] = updated_at
            dedup_map[dedup_key] = record

    # Finalize clean list: strip internal sort metadata and sort deterministically by (order_id, email)
    clean_list: list[dict[str, Any]] = []
    for rec in dedup_map.values():
        rec.pop("_updated_at_sort", None)
        clean_list.append(rec)

    clean_list.sort(key=lambda r: (r["order_id"], r["email"]))

    clean_count = len(clean_list)
    quarantined_count = len(quarantined)

    assert input_count == clean_count + quarantined_count + deduplicated_count

    return {
        "clean": clean_list,
        "quarantined": quarantined,
        "stats": {
            "input_count": input_count,
            "clean_count": clean_count,
            "quarantined_count": quarantined_count,
            "deduplicated_count": deduplicated_count,
        },
    }
