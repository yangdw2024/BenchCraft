"""Official Reference Solution for BenchCraft T-005 (passes 20/20 tests)."""
from __future__ import annotations

import math
import re
from datetime import date, datetime
from typing import Any

EMAIL_RE = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$")
FORMULA_PREFIXES = ("=", "+", "-", "@")
STRIP_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\u200b-\u200d\ufeff]")


def _clean_text(val: Any) -> str:
    if val is None:
        return ""
    return STRIP_CHARS_RE.sub("", str(val)).strip()


def _neutralize_formula(s: str) -> str:
    return f"'{s}" if s and s[0] in FORMULA_PREFIXES else s


def _parse_date(raw: Any) -> str | None:
    s = _clean_text(raw)
    if not s:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T.*", s):
        s = s[:10]
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_amount(raw_amt: Any, raw_curr: Any) -> tuple[float, str] | None:
    curr = _clean_text(raw_curr).upper() if raw_curr is not None else ""
    if isinstance(raw_amt, (int, float)) and not isinstance(raw_amt, bool):
        val = float(raw_amt)
        if not math.isfinite(val) or val < 0:
            return None
        return round(val, 2), curr or "USD"

    s = _clean_text(raw_amt)
    if not s:
        return None
    if s.startswith("$"):
        curr = curr or "USD"
        s = s[1:].strip()
    elif s.startswith("€"):
        curr = curr or "EUR"
        s = s[1:].strip()
    elif s.startswith("¥"):
        curr = curr or "CNY"
        s = s[1:].strip()
    else:
        curr = curr or "USD"

    # Handle European decimal comma (e.g. "45,20") vs thousands comma ("1,299.50")
    if "," in s and "." in s:
        s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts) == 2 and len(parts[1]) == 2:
            s = parts[0] + "." + parts[1]
        else:
            s = s.replace(",", "")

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
    lead_plus = s.startswith("+")
    digits = "".join(ch for ch in s if ch.isdigit())
    if not digits:
        return None
    return f"+{digits}" if lead_plus else digits


def clean_records(raw_rows: list[dict[str, Any]]) -> dict[str, Any]:
    quarantined: list[dict[str, Any]] = []
    dedup_map: dict[tuple[str, str], dict[str, Any]] = {}
    dedup_count = 0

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

        amount_val, currency = parsed_amt
        cleaned = {
            "order_id": order_id,
            "email": email,
            "customer_name": _neutralize_formula(_clean_text(row.get("customer_name"))),
            "note": _neutralize_formula(_clean_text(row.get("note"))),
            "order_date": parsed_date,
            "amount": amount_val,
            "currency": currency,
            "phone": _normalize_phone(row.get("phone")),
            "updated_at": _clean_text(row.get("updated_at")),
        }

        key = (email, order_id)
        if key in dedup_map:
            dedup_count += 1
            if cleaned["updated_at"] >= dedup_map[key]["updated_at"]:
                dedup_map[key] = cleaned
        else:
            dedup_map[key] = cleaned

    clean_list = sorted(dedup_map.values(), key=lambda r: (r["order_id"], r["email"]))
    return {
        "clean": clean_list,
        "quarantined": quarantined,
        "stats": {
            "input_count": len(raw_rows),
            "clean_count": len(clean_list),
            "quarantined_count": len(quarantined),
            "deduplicated_count": dedup_count,
        },
    }
