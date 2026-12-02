"""BenchCraft T-005: Zero-dependency heterogeneous dirty data cleaning pipeline."""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any

_ZERO_WIDTH_AND_CTRL_RE = re.compile(r"[\u200b-\u200d\ufeff\x00-\x1f\x7f]")
_EMAIL_RE = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+$")
_FORMULA_PREFIXES = ("=", "+", "-", "@")
_FORMULA_FIELDS = ("customer_name", "note")

_CURRENCY_SYMBOLS: dict[str, str] = {
    "$": "USD",
    "€": "EUR",
    "¥": "CNY",
    "￥": "CNY",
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


def _clean_text(value: Any) -> str:
    """Remove zero-width and ASCII control characters and strip whitespace."""
    if not isinstance(value, str):
        return ""
    return _ZERO_WIDTH_AND_CTRL_RE.sub("", value).strip()


def _neutralize_formula(text: str) -> str:
    """Prefix dangerous CSV formula characters with a single quote."""
    if text and text[0] in _FORMULA_PREFIXES:
        return f"'{text}"
    return text


def _parse_date(raw_date: Any) -> str | None:
    """Parse supported date formats into YYYY-MM-DD, or return None if invalid."""
    if not isinstance(raw_date, str):
        return None
    text = _clean_text(raw_date)
    if not text:
        return None

    for fmt in _DATE_FORMATS:
        try:
            dt = datetime.strptime(text, fmt)
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            continue

    # Fallback for ISO-8601 strings with explicit timezone offsets
    try:
        iso_text = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(iso_text)
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        return None


def _parse_amount_and_currency(
    raw_amount: Any, raw_currency: Any
) -> tuple[float, str] | None:
    """Parse heterogeneous amount and currency into (float, str) or None."""
    explicit_currency = _clean_text(raw_currency).upper() if isinstance(raw_currency, str) else ""
    detected_currency = ""

    if isinstance(raw_amount, bool) or raw_amount is None:
        return None

    if isinstance(raw_amount, (int, float)):
        amount = float(raw_amount)
    elif isinstance(raw_amount, str):
        text = _clean_text(raw_amount)
        if not text:
            return None

        for symbol, code in _CURRENCY_SYMBOLS.items():
            if symbol in text:
                detected_currency = code
                text = text.replace(symbol, "")
                break

        text = text.replace(" ", "")
        if not text:
            return None

        # Normalize decimal and thousands separators
        if "," in text and "." in text:
            if text.rfind(",") > text.rfind("."):
                # European format: 1.299,50
                text = text.replace(".", "").replace(",", ".")
            else:
                # US format: 1,299.50
                text = text.replace(",", "")
        elif "," in text:
            parts = text.split(",")
            if len(parts) == 2 and len(parts[1]) in (1, 2):
                # Decimal comma: 45,20
                text = f"{parts[0]}.{parts[1]}"
            else:
                # Thousands comma: 1,200
                text = text.replace(",", "")

        try:
            amount = float(text)
        except ValueError:
            return None
    else:
        return None

    if math.isnan(amount) or math.isinf(amount) or amount < 0:
        return None

    currency = detected_currency or explicit_currency or "USD"
    return round(amount, 2), currency


def _clean_phone(raw_phone: Any) -> str | None:
    """Keep only digits and an optional leading '+', returning None if empty."""
    if raw_phone is None:
        return None
    text = _clean_text(str(raw_phone))
    if not text:
        return None

    has_plus = text.startswith("+")
    digits = "".join(ch for ch in text if ch.isdigit())
    if not digits:
        return None
    return f"+{digits}" if has_plus else digits


def clean_records(raw_rows: list[dict]) -> dict:
    """Clean, validate, deduplicate, and sanitize raw order records."""
    quarantined: list[dict] = []
    dedup_map: dict[tuple[str, str], dict] = {}
    deduplicated_count = 0

    for row in raw_rows:
        if not isinstance(row, dict):
            quarantined.append({"raw": row, "reason": "MISSING_ORDER_ID"})
            continue

        # 1. Validate order_id
        raw_order_id = row.get("order_id")
        order_id = _clean_text(str(raw_order_id)) if raw_order_id is not None else ""
        if not order_id:
            quarantined.append({"raw": row, "reason": "MISSING_ORDER_ID"})
            continue

        # 2. Validate email
        raw_email = row.get("email")
        email = _clean_text(raw_email).lower() if isinstance(raw_email, str) else ""
        if not email or not _EMAIL_RE.match(email):
            quarantined.append({"raw": row, "reason": "INVALID_EMAIL"})
            continue

        # 3. Validate order_date
        order_date = _parse_date(row.get("order_date"))
        if order_date is None:
            quarantined.append({"raw": row, "reason": "INVALID_DATE"})
            continue

        # 4. Validate amount & currency
        parsed_amount = _parse_amount_and_currency(row.get("amount"), row.get("currency"))
        if parsed_amount is None:
            quarantined.append({"raw": row, "reason": "INVALID_AMOUNT"})
            continue
        amount, currency = parsed_amount

        # 5. Build cleaned record
        cleaned: dict[str, Any] = {}
        for key, value in row.items():
            if isinstance(value, str):
                cleaned[key] = _clean_text(value)
            else:
                cleaned[key] = value

        cleaned["order_id"] = order_id
        cleaned["email"] = email
        cleaned["order_date"] = order_date
        cleaned["amount"] = amount
        cleaned["currency"] = currency
        cleaned["phone"] = _clean_phone(row.get("phone"))
        cleaned["updated_at"] = _clean_text(row.get("updated_at")) if isinstance(row.get("updated_at"), str) else ""

        for field in _FORMULA_FIELDS:
            if field in cleaned and isinstance(cleaned[field], str):
                cleaned[field] = _neutralize_formula(cleaned[field])

        # 6. Deduplicate by (email, order_id), keeping latest updated_at
        dedup_key = (email, order_id)
        if dedup_key in dedup_map:
            deduplicated_count += 1
            if cleaned["updated_at"] > dedup_map[dedup_key]["updated_at"]:
                dedup_map[dedup_key] = cleaned
        else:
            dedup_map[dedup_key] = cleaned

    clean_list = sorted(
        dedup_map.values(),
        key=lambda rec: (rec["order_id"], rec["email"]),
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
