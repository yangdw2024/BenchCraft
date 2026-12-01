"""BenchCraft T-005: Zero-dependency heterogeneous dirty data cleaning pipeline."""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any

_ZERO_WIDTH_RE = re.compile(r"[\u200b\ufeff\u200c\u200d]")
_CTRL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_FORMULA_PREFIXES = ("=", "+", "-", "@")

_CURRENCY_SYMBOLS = {
    "$": "USD",
    "€": "EUR",
    "¥": "CNY",
    "£": "GBP",
}

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d-%m-%Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%Y-%m-%dT%H:%M:%SZ",
    "%Y-%m-%dT%H:%M:%S.%fZ",
)


def _clean_str(value: Any) -> str:
    if value is None:
        return ""
    s = str(value)
    s = _ZERO_WIDTH_RE.sub("", s)
    s = _CTRL_CHAR_RE.sub("", s)
    return s.strip()


def _neutralize_formula(value: str) -> str:
    if value and value[0] in _FORMULA_PREFIXES:
        return "'" + value
    return value


def _parse_date(value: Any) -> str | None:
    s = _clean_str(value)
    if not s:
        return None
    for fmt in _DATE_FORMATS:
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _parse_amount_and_currency(
    raw_amount: Any, raw_currency: Any
) -> tuple[float, str] | None:
    explicit_currency = _clean_str(raw_currency).upper()
    detected_currency = ""

    if isinstance(raw_amount, (int, float)) and not isinstance(raw_amount, bool):
        val = float(raw_amount)
        if math.isnan(val) or math.isinf(val) or val < 0:
            return None
        currency = explicit_currency or "USD"
        return (round(val, 2), currency)

    s = _clean_str(raw_amount)
    if not s:
        return None

    for sym, code in _CURRENCY_SYMBOLS.items():
        if sym in s:
            detected_currency = code
            s = s.replace(sym, "").strip()
            break

    s = s.replace(" ", "")
    if not s:
        return None

    if "," in s and "." in s:
        s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")

    try:
        val = float(s)
    except ValueError:
        return None

    if math.isnan(val) or math.isinf(val) or val < 0:
        return None

    currency = explicit_currency or detected_currency or "USD"
    return (round(val, 2), currency)


def _clean_phone(value: Any) -> str | None:
    s = _clean_str(value)
    if not s:
        return None
    has_plus = s.startswith("+")
    digits = re.sub(r"\D", "", s)
    if not digits:
        return None
    return f"+{digits}" if has_plus else digits


def clean_records(raw_rows: list[dict]) -> dict:
    """Clean, validate, deduplicate, and sanitize raw order records."""
    quarantined: list[dict] = []
    dedup_map: dict[tuple[str, str], dict] = {}
    deduplicated_count = 0

    for row in raw_rows:
        order_id = _clean_str(row.get("order_id"))
        if not order_id:
            quarantined.append({"raw": row, "reason": "MISSING_ORDER_ID"})
            continue

        email = _clean_str(row.get("email")).lower()
        if not email or not _EMAIL_RE.match(email):
            quarantined.append({"raw": row, "reason": "INVALID_EMAIL"})
            continue

        order_date = _parse_date(row.get("order_date"))
        if order_date is None:
            quarantined.append({"raw": row, "reason": "INVALID_DATE"})
            continue

        amount_res = _parse_amount_and_currency(
            row.get("amount"), row.get("currency")
        )
        if amount_res is None:
            quarantined.append({"raw": row, "reason": "INVALID_AMOUNT"})
            continue
        amount, currency = amount_res

        customer_name = _neutralize_formula(_clean_str(row.get("customer_name")))
        note = _neutralize_formula(_clean_str(row.get("note")))
        phone = _clean_phone(row.get("phone"))
        updated_at = _clean_str(row.get("updated_at"))

        cleaned_record = {
            "order_id": order_id,
            "email": email,
            "order_date": order_date,
            "amount": amount,
            "currency": currency,
            "customer_name": customer_name,
            "note": note,
            "phone": phone,
            "updated_at": updated_at,
        }

        key = (email, order_id)
        if key in dedup_map:
            deduplicated_count += 1
            if updated_at > dedup_map[key]["updated_at"]:
                dedup_map[key] = cleaned_record
        else:
            dedup_map[key] = cleaned_record

    clean_list = sorted(
        dedup_map.values(),
        key=lambda r: (r["order_id"], r["email"]),
    )

    return {
        "clean": clean_list,
        "quarantined": quarantined,
        "stats": {
            "input_count": len(raw_rows),
            "clean_count": len(clean_list),
            "quarantined_count": len(quarantined),
            "deduplicated_count": deduplicated_count,
        },
    }
