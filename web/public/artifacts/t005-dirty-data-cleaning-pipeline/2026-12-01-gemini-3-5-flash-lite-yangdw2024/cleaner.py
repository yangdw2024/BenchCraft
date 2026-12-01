"""BenchCraft T-005: 零依赖异构脏数据清洗流水线"""
from __future__ import annotations

import re
from datetime import datetime, timezone


def _sanitize_string(val: any, neutralize: bool = False) -> str:
    if val is None:
        return ""
    s = str(val)
    # Remove zero-width characters and ASCII control characters (0-31, 127)
    s = re.sub(r"[\u200b\ufeff]", "", s)
    s = "".join(ch for ch in s if ord(ch) >= 32 and ord(ch) != 127)
    s = s.strip()
    if neutralize and s:
        if s[0] in ("=", "+", "-", "@"):
            s = "'" + s
    return s


def _parse_date(date_str: str) -> str | None:
    if not date_str:
        return None
    
    # ISO string with T and Z
    cleaned = date_str.replace("Z", "+00:00")
    
    formats = [
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%d-%m-%Y",
        "%b %d, %Y",
        "%B %d, %Y",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S",
    ]
    
    # Try direct parsing with strptime for fixed formats
    for fmt in formats:
        try:
            dt = datetime.strptime(date_str, fmt)
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            pass
            
    # Try ISO parsing via fromisoformat if applicable
    try:
        dt = datetime.fromisoformat(cleaned)
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        pass
        
    return None


def _parse_amount_currency(amount_raw: any, currency_raw: any) -> tuple[float | None, str | None]:
    curr = _sanitize_string(currency_raw)
    if not curr:
        curr = "USD"
        
    amt_str = _sanitize_string(amount_raw)
    if not amt_str:
        return None, None
        
    # Check currency symbols in amount string if currency not explicitly valid or default
    symbol_map = {
        "$": "USD",
        "€": "EUR",
        "¥": "CNY",
        "£": "GBP"
    }
    
    detected_curr = None
    for sym, c in symbol_map.items():
        if sym in amt_str:
            detected_curr = c
            amt_str = amt_str.replace(sym, "")
            
    # Remove commas, spaces
    amt_str = amt_str.replace(",", "").replace(" ", "")
    
    # Extract number using regex
    m = re.search(r"[-+]?\d*\.\d+|\d+", amt_str)
    if not m:
        return None, None
        
    try:
        val = float(m.group(0))
        if val < 0:
            return None, None
        final_curr = detected_curr if detected_curr else curr
        return val, final_curr
    except ValueError:
        return None, None


def _parse_phone(phone_raw: any) -> str | None:
    s = _sanitize_string(phone_raw)
    if not s:
        return None
    # Keep digits and leading +
    has_plus = s.startswith("+")
    digits = "".join(ch for ch in s if ch.isdigit())
    if not digits:
        return None
    return ("+" if has_plus else "") + digits


def clean_records(raw_rows: list[dict]) -> dict:
    """Clean, validate, deduplicate, and sanitize raw order records."""
    input_count = len(raw_rows)
    clean_list = []
    quarantined_list = []
    
    for row in raw_rows:
        # Make a copy to avoid mutating original
        original = dict(row)
        
        # 1. order_id check
        order_id = _sanitize_string(row.get("order_id"))
        if not order_id:
            quarantined_list.append({
                "original_row": original,
                "reason": "MISSING_ORDER_ID"
            })
            continue
            
        # 2. email check
        email = _sanitize_string(row.get("email")).lower()
        # Basic local@domain.tld check
        email_pattern = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
        if not email or not re.match(email_pattern, email):
            quarantined_list.append({
                "original_row": original,
                "reason": "INVALID_EMAIL"
            })
            continue
            
        # 3. order_date check
        date_raw = _sanitize_string(row.get("order_date"))
        parsed_date = _parse_date(date_raw)
        if not parsed_date:
            quarantined_list.append({
                "original_row": original,
                "reason": "INVALID_DATE"
            })
            continue
            
        # 4. amount & currency check
        amount_val, currency_val = _parse_amount_currency(row.get("amount"), row.get("currency"))
        if amount_val is None:
            quarantined_list.append({
                "original_row": original,
                "reason": "INVALID_AMOUNT"
            })
            continue
            
        # 5. Sanitize text fields
        customer_name = _sanitize_string(row.get("customer_name"), neutralize=True)
        note = _sanitize_string(row.get("note"), neutralize=True)
        phone = _parse_phone(row.get("phone"))
        updated_at = _sanitize_string(row.get("updated_at"))
        
        cleaned_record = {
            "order_id": order_id,
            "email": email,
            "order_date": parsed_date,
            "amount": amount_val,
            "currency": currency_val,
            "customer_name": customer_name,
            "note": note,
            "phone": phone,
            "updated_at": updated_at,
        }
        clean_list.append(cleaned_record)
        
    # Deduplication: group by (email, order_id), keep highest updated_at
    # If updated_at is equal or missing, keep the last one or first? Standard python dict overwrite keeps last.
    dedup_map = {}
    for rec in clean_list:
        key = (rec["email"], rec["order_id"])
        if key not in dedup_map:
            dedup_map[key] = rec
        else:
            existing = dedup_map[key]
            ex_time = existing.get("updated_at", "")
            curr_time = rec.get("updated_at", "")
            if curr_time > ex_time:
                dedup_map[key] = rec
                
    unique_clean = list(dedup_map.values())
    deduplicated_count = len(clean_list) - len(unique_clean)
    
    # Sort by (order_id, email) ascending
    unique_clean.sort(key=lambda x: (x["order_id"], x["email"]))
    
    clean_count = len(unique_clean)
    quarantined_count = len(quarantined_list)
    
    # Ensure invariant: input_count == clean_count + quarantined_count + deduplicated_count
    # Note: deduplicated_count counts the number of dropped duplicates.
    # Total input = clean (unique) + quarantined + deduplicated
    
    return {
        "clean": unique_clean,
        "quarantined": quarantined_list,
        "stats": {
            "input_count": input_count,
            "clean_count": clean_count,
            "quarantined_count": quarantined_count,
            "deduplicated_count": deduplicated_count,
        }
    }
