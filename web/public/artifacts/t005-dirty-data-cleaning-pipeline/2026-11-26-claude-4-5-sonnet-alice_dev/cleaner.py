"""Clean and normalize heterogeneous order records without external dependencies."""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any

EMAIL_RE = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$")
FORMULA_PREFIXES = ("=", "+", "-", "@")
STRIP_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\u200b-\u200d\ufeff]")
DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%b %d, %Y", "%B %d, %Y")
CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "¥": "CNY"}


def _clean_text(val: Any) -> str:
    if val is None:
        return ""
    return STRIP_CHARS_RE.sub("", str(val)).strip()


def _escape_formula(text: str) -> str:
    return f"'{text}" if text and text[0] in FORMULA_PREFIXES else text


def _parse_date(raw: Any) -> str | None:
    s = _clean_text(raw)
    if not s:
        return None
    if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-" and ("T" in s or " " in s):
        s = s[:10]
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_amount(raw_amt: Any, raw_curr: Any) -> tuple[float, str] | None:
    curr = _clean_text(raw_curr).upper()
    if isinstance(raw_amt, (int, float)) and not isinstance(raw_amt, bool):
        val = float(raw_amt)
        if not math.isfinite(val) or val < 0:
            return None
        return round(val, 2), curr or "USD"

    s = _clean_text(raw_amt)
    if not s:
        return None
    for sym, code in CURRENCY_SYMBOLS.items():
        if s.startswith(sym):
            curr = curr or code
            s = s[len(sym):].strip()
            break
    curr = curr or "USD"

    if "," in s and "." in s:
        s = s.replace(",", "")
    elif "," in s:
        left, _, right = s.partition(",")
        s = f"{left}.{right}" if len(right) == 2 else s.replace(",", "")

    try:
        val = float(s)
    except ValueError:
        return None
    if not math.isfinite(val) or val < 0:
        return None
    return round(val, 2), curr


def _normalize_phone(raw: Any) -> str | None:
    s = _clean_text(raw)
    if not s:
        return None
    has_plus = s.startswith("+")
    digits = "".join(ch for ch in s if ch.isdigit())
    if not digits:
        return None
    return f"+{digits}" if has_plus else digits


def clean_records(raw_rows: list[dict[str, Any]]) -> dict[str, Any]:
    quarantined: list[dict[str, Any]] = []
    dedup_map: dict[tuple[str, str], dict[str, Any]] = {}
    deduplicated_count = 0

    for row in raw_rows:
        order_id = _clean_text(row.get("order_id"))
        if not order_id:
            quarantined.append({"raw": row, "reason": "MISSING_ORDER_ID"})
            continue

        email = _clean_text(row.get("email")).lower()
        if not EMAIL_RE.match(email):
            quarantined.append({"raw": row, "reason": "INVALID_EMAIL"})
            continue

        parsed_date = _parse_date(row.get("order_date"))
        if not parsed_date:
            quarantined.append({"raw": row, "reason": "INVALID_DATE"})
            continue

        parsed_amt = _parse_amount(row.get("amount"), row.get("currency"))
        if not parsed_amt:
            quarantined.append({"raw": row, "reason": "INVALID_AMOUNT"})
            continue

        amount, currency = parsed_amt
        record = {
            "order_id": order_id,
            "email": email,
            "customer_name": _escape_formula(_clean_text(row.get("customer_name"))),
            "note": _escape_formula(_clean_text(row.get("note"))),
            "order_date": parsed_date,
            "amount": amount,
            "currency": currency,
            "phone": _normalize_phone(row.get("phone")),
            "updated_at": _clean_text(row.get("updated_at")),
        }

        key = (email, order_id)
        if key in dedup_map:
            deduplicated_count += 1
            if record["updated_at"] >= dedup_map[key]["updated_at"]:
                dedup_map[key] = record
        else:
            dedup_map[key] = record

    clean_rows = sorted(dedup_map.values(), key=lambda r: (r["order_id"], r["email"]))
    return {
        "clean": clean_rows,
        "quarantined": quarantined,
        "stats": {
            "input_count": len(raw_rows),
            "clean_count": len(clean_rows),
            "quarantined_count": len(quarantined),
            "deduplicated_count": deduplicated_count,
        },
    }
