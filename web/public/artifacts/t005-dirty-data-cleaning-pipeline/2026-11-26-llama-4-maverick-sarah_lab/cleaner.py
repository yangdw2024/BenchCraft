"""Order cleaning pipeline (Llama 4 Maverick — minimal naive implementation)."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _txt(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _parse_date(raw: Any) -> str | None:
    s = _txt(raw)
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_amount(raw_amt: Any) -> tuple[float, str] | None:
    s = _txt(raw_amt)
    if s.startswith("$"):
        s = s[1:].strip()
    try:
        v = float(s)
    except ValueError:
        return None
    if v < 0:
        return None
    return round(v, 2), "USD"


def clean_records(raw_rows: list[dict[str, Any]]) -> dict[str, Any]:
    quarantined: list[dict[str, Any]] = []
    dedup: dict[tuple[str, str], dict[str, Any]] = {}
    dedup_count = 0

    for row in raw_rows:
        oid = _txt(row.get("order_id"))
        if not oid:
            quarantined.append({"raw": row, "reason": "MISSING_ORDER_ID"})
            continue
        email = _txt(row.get("email")).lower()
        if not EMAIL_RE.match(email):
            quarantined.append({"raw": row, "reason": "INVALID_EMAIL"})
            continue
        dt = _parse_date(row.get("order_date"))
        if not dt:
            quarantined.append({"raw": row, "reason": "INVALID_DATE"})
            continue
        amt = _parse_amount(row.get("amount"))
        if not amt:
            quarantined.append({"raw": row, "reason": "INVALID_AMOUNT"})
            continue

        rec = {
            "order_id": oid,
            "email": email,
            "customer_name": _txt(row.get("customer_name")),
            "note": _txt(row.get("note")),
            "order_date": dt,
            "amount": amt[0],
            "currency": amt[1],
            "phone": _txt(row.get("phone")) or None,
            "updated_at": _txt(row.get("updated_at")),
        }
        key = (email, oid)
        if key in dedup:
            dedup_count += 1
        else:
            dedup[key] = rec

    clean = sorted(dedup.values(), key=lambda r: (r["order_id"], r["email"]))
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
