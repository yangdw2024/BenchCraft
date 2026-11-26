"""Zero-dependency order ETL pipeline (DeepSeek V3.2)."""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any

_CONTROL_ZW = re.compile(r"[\x00-\x1f\x7f\u200b\u200c\u200d\ufeff]")
_EMAIL_PATTERN = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$")
_ISO_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2})T")
_DANGEROUS_LEAD = ("=", "+", "-", "@")
_MONTHS_SHORT = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _strip_noise(v: Any) -> str:
    return "" if v is None else _CONTROL_ZW.sub("", str(v)).strip()


def _guard_csv(s: str) -> str:
    return "'" + s if s and s[0] in _DANGEROUS_LEAD else s


def _normalize_date(raw: Any) -> str | None:
    s = _strip_noise(raw)
    if not s:
        return None
    m = _ISO_PREFIX.match(s)
    if m:
        s = m.group(1)
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    parts = re.match(r"^([A-Za-z]{3})\s+(\d{1,2}),\s*(\d{4})$", s)
    if parts:
        mon = _MONTHS_SHORT.get(parts.group(1).lower())
        if mon:
            try:
                return datetime(int(parts.group(3)), mon, int(parts.group(2))).strftime("%Y-%m-%d")
            except ValueError:
                return None
    return None


def _normalize_amount(raw: Any, raw_currency: Any) -> tuple[float, str] | None:
    curr = _strip_noise(raw_currency).upper()
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        num = float(raw)
        return (round(num, 2), curr or "USD") if math.isfinite(num) and num >= 0 else None

    s = _strip_noise(raw)
    if not s:
        return None
    if s[0] == "$":
        curr = curr or "USD"
        s = s[1:].strip()
    elif s[0] == "€":
        curr = curr or "EUR"
        s = s[1:].strip()
    elif s[0] == "¥":
        curr = curr or "CNY"
        s = s[1:].strip()
    else:
        curr = curr or "USD"

    if "," in s and "." in s:
        s = s.replace(",", "")
    elif "," in s:
        head, tail = s.rsplit(",", 1)
        s = f"{head}.{tail}" if len(tail) == 2 else s.replace(",", "")

    try:
        num = float(s)
    except ValueError:
        return None
    if not math.isfinite(num) or num < 0:
        return None
    return round(num, 2), curr


def _normalize_phone(raw: Any) -> str | None:
    s = _strip_noise(raw)
    if not s:
        return None
    plus = s.startswith("+")
    digits = "".join(c for c in s if "0" <= c <= "9")
    if not digits:
        return None
    return ("+" if plus else "") + digits


def clean_records(raw_rows: list[dict[str, Any]]) -> dict[str, Any]:
    quarantined: list[dict[str, Any]] = []
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    dedup = 0

    for row in raw_rows:
        oid = _strip_noise(row.get("order_id"))
        if not oid:
            quarantined.append({"raw": row, "reason": "MISSING_ORDER_ID"})
            continue
        email = _strip_noise(row.get("email")).lower()
        if not _EMAIL_PATTERN.match(email):
            quarantined.append({"raw": row, "reason": "INVALID_EMAIL"})
            continue
        dt = _normalize_date(row.get("order_date"))
        if dt is None:
            quarantined.append({"raw": row, "reason": "INVALID_DATE"})
            continue
        amt = _normalize_amount(row.get("amount"), row.get("currency"))
        if amt is None:
            quarantined.append({"raw": row, "reason": "INVALID_AMOUNT"})
            continue

        item = {
            "order_id": oid,
            "email": email,
            "customer_name": _guard_csv(_strip_noise(row.get("customer_name"))),
            "note": _guard_csv(_strip_noise(row.get("note"))),
            "order_date": dt,
            "amount": amt[0],
            "currency": amt[1],
            "phone": _normalize_phone(row.get("phone")),
            "updated_at": _strip_noise(row.get("updated_at")),
        }
        key = (email, oid)
        if key in seen:
            dedup += 1
            if item["updated_at"] >= seen[key]["updated_at"]:
                seen[key] = item
        else:
            seen[key] = item

    clean = sorted(seen.values(), key=lambda r: (r["order_id"], r["email"]))
    return {
        "clean": clean,
        "quarantined": quarantined,
        "stats": {
            "input_count": len(raw_rows),
            "clean_count": len(clean),
            "quarantined_count": len(quarantined),
            "deduplicated_count": dedup,
        },
    }
