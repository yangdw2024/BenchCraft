"""Multi-turn ETL cleaner (GPT-5.2 — fixes EUR decimal comma)."""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any

EMAIL_RE = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$")
CLEAN_CTRL_RE = re.compile(r"[\x00-\x1f\x7f\u200b-\u200d\ufeff]")


def _sanitize(val: Any) -> str:
    return "" if val is None else CLEAN_CTRL_RE.sub("", str(val)).strip()


def _neutralize(s: str) -> str:
    return f"'{s}" if s and s[0] in ("=", "+", "-", "@") else s


def _parse_date(raw: Any) -> str | None:
    s = _sanitize(raw)
    if not s:
        return None
    if re.match(r"^\d{4}-\d{2}-\d{2}T", s):
        s = s[:10]
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_amount(raw_amt: Any, raw_curr: Any) -> tuple[float, str] | None:
    curr = _sanitize(raw_curr).upper()
    if isinstance(raw_amt, (int, float)) and not isinstance(raw_amt, bool):
        val = float(raw_amt)
        return (round(val, 2), curr or "USD") if math.isfinite(val) and val >= 0 else None

    s = _sanitize(raw_amt)
    if not s:
        return None
    for prefix, code in (("$", "USD"), ("€", "EUR"), ("¥", "CNY")):
        if s.startswith(prefix):
            curr = curr or code
            s = s[1:].strip()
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
    return (round(val, 2), curr) if math.isfinite(val) and val >= 0 else None


def _norm_phone(raw: Any) -> str | None:
    s = _sanitize(raw)
    if not s:
        return None
    digits = "".join(c for c in s if c.isdigit())
    if not digits:
        return None
    return f"+{digits}" if s.startswith("+") else digits


def clean_records(raw_rows: list[dict[str, Any]]) -> dict[str, Any]:
    quarantined: list[dict[str, Any]] = []
    dedup: dict[tuple[str, str], dict[str, Any]] = {}
    dedup_count = 0

    for row in raw_rows:
        oid = _sanitize(row.get("order_id"))
        if not oid:
            quarantined.append({"raw": row, "reason": "MISSING_ORDER_ID"})
            continue
        email = _sanitize(row.get("email")).lower()
        if not EMAIL_RE.match(email):
            quarantined.append({"raw": row, "reason": "INVALID_EMAIL"})
            continue
        dt = _parse_date(row.get("order_date"))
        if not dt:
            quarantined.append({"raw": row, "reason": "INVALID_DATE"})
            continue
        amt = _parse_amount(row.get("amount"), row.get("currency"))
        if not amt:
            quarantined.append({"raw": row, "reason": "INVALID_AMOUNT"})
            continue

        rec = {
            "order_id": oid,
            "email": email,
            "customer_name": _neutralize(_sanitize(row.get("customer_name"))),
            "note": _neutralize(_sanitize(row.get("note"))),
            "order_date": dt,
            "amount": amt[0],
            "currency": amt[1],
            "phone": _norm_phone(row.get("phone")),
            "updated_at": _sanitize(row.get("updated_at")),
        }
        k = (email, oid)
        if k in dedup:
            dedup_count += 1
            if rec["updated_at"] >= dedup[k]["updated_at"]:
                dedup[k] = rec
        else:
            dedup[k] = rec

    clean = sorted(dedup.values(), key=lambda x: (x["order_id"], x["email"]))
    return {
        "clean": clean,
        "quarantined": quarantined,
        "stats": {
            "input_count": len(raw_rows),
            "clean_count": len(clean),
            "quarantined_count": len(quarantined),
            "deduplicated_count": dedup_count,
        },
    }
