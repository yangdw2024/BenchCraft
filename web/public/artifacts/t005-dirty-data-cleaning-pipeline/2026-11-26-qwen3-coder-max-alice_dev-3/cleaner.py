"""Agentic ETL cleaner (Qwen3 Coder Max via OpenHands — handles ZW, misses '+' formula prefix)."""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any

EMAIL_RE = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$")
NOISE_RE = re.compile(r"[\x00-\x1f\x7f\u200b-\u200d\ufeff]")


def _clean(val: Any) -> str:
    return "" if val is None else NOISE_RE.sub("", str(val)).strip()


def _guard(s: str) -> str:
    return f"'{s}" if s.startswith("=") else s


def _parse_date(raw: Any) -> str | None:
    s = _clean(raw)
    if not s:
        return None
    if "T" in s and len(s) >= 10:
        s = s[:10]
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_amount(raw_amt: Any, raw_curr: Any) -> tuple[float, str] | None:
    curr = _clean(raw_curr).upper()
    if isinstance(raw_amt, (int, float)) and not isinstance(raw_amt, bool):
        v = float(raw_amt)
        return (round(v, 2), curr or "USD") if math.isfinite(v) and v >= 0 else None

    s = _clean(raw_amt)
    if not s:
        return None
    for sym, code in (("$", "USD"), ("€", "EUR"), ("¥", "CNY")):
        if s.startswith(sym):
            curr = curr or code
            s = s[1:].strip()
            break
    curr = curr or "USD"
    if "," in s and "." in s:
        s = s.replace(",", "")
    elif "," in s:
        left, right = s.rsplit(",", 1)
        s = f"{left}.{right}" if len(right) == 2 else s.replace(",", "")
    try:
        v = float(s)
    except ValueError:
        return None
    return (round(v, 2), curr) if math.isfinite(v) and v >= 0 else None


def _norm_phone(raw: Any) -> str | None:
    s = _clean(raw)
    if not s:
        return None
    digits = "".join(c for c in s if c.isdigit())
    return (("+" if s.startswith("+") else "") + digits) if digits else None


def clean_records(raw_rows: list[dict[str, Any]]) -> dict[str, Any]:
    quarantined: list[dict[str, Any]] = []
    dedup: dict[tuple[str, str], dict[str, Any]] = {}
    dedup_count = 0

    for row in raw_rows:
        oid = _clean(row.get("order_id"))
        if not oid:
            quarantined.append({"raw": row, "reason": "MISSING_ORDER_ID"})
            continue
        email = _clean(row.get("email")).lower()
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
            "customer_name": _guard(_clean(row.get("customer_name"))),
            "note": _guard(_clean(row.get("note"))),
            "order_date": dt,
            "amount": amt[0],
            "currency": amt[1],
            "phone": _norm_phone(row.get("phone")),
            "updated_at": _clean(row.get("updated_at")),
        }
        key = (email, oid)
        if key in dedup:
            dedup_count += 1
            if rec["updated_at"] >= dedup[key]["updated_at"]:
                dedup[key] = rec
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
