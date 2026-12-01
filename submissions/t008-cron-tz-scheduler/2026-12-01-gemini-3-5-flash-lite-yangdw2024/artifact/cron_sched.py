"""BenchCraft T-008 (Cron + TZ/DST Scheduler) implementation."""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


def _parse_field(field_str: str, min_val: int, max_val: int, allow_aliases: bool = False) -> set[int]:
    """Parse a single cron field with ranges, steps, lists, and wildcards."""
    if not field_str:
        raise ValueError("Empty cron field")

    allowed_set = set()
    parts = field_str.split(",")
    for part in parts:
        step = 1
        if "/" in part:
            subparts = part.split("/")
            if len(subparts) != 2:
                raise ValueError(f"Invalid step syntax in field: {field_str}")
            part = subparts.get(0) if hasattr(subparts, 'get') else subparts[0]
            try:
                step = int(subparts[1])
            except ValueError:
                raise ValueError(f"Invalid step value: {subparts[1]}")
            if step <= 0:
                raise ValueError(f"Step must be positive: {step}")

        if part == "*":
            rng = range(min_val, max_val + 1)
        elif "-" in part:
            subparts = part.split("-")
            if len(subparts) != 2:
                raise ValueError(f"Invalid range syntax: {part}")
            try:
                start = int(subparts[0])
                end = int(subparts[1])
            except ValueError:
                raise ValueError(f"Invalid range values: {part}")
            if start > end:
                raise ValueError(f"Range start greater than end: {part}")
            rng = range(start, end + 1)
        else:
            try:
                val = int(part)
            except ValueError:
                raise ValueError(f"Invalid integer value: {part}")
            rng = range(val, val + 1)

        for v in rng:
            if allow_aliases and min_val == 0 and max_val == 7:
                if v == 7:
                    v = 0
            if not (min_val <= v <= max_val):
                raise ValueError(f"Value {v} out of range ({min_val}-{max_val})")
            if (v - rng.start) % step == 0:
                allowed_set.add(v)

    if not allowed_set:
        raise ValueError(f"Empty evaluation for field: {field_str}")
    return allowed_set


def next_runs(expr: str, start_iso: str, tz_name: str = "UTC", count: int = 5) -> list[str]:
    if count < 0:
        raise ValueError("count cannot be negative")
    if count == 0:
        return []

    # Handle macros
    macros = {
        "@hourly": "0 * * * *",
        "@daily": "0 0 * * *",
        "@weekly": "0 0 * * 0",
        "@monthly": "0 0 1 * *",
    }
    expr = expr.strip()
    if expr in macros:
        expr = macros[expr]

    fields = expr.split()
    if len(fields) != 5:
        raise ValueError(f"Cron expression must have 5 fields, got {len(fields)}")

    min_s = _parse_field(fields[0], 0, 59)
    hour_s = _parse_field(fields[1], 0, 23)
    dom_s = _parse_field(fields[2], 1, 31)
    mon_s = _parse_field(fields[3], 1, 12)
    dow_s = _parse_field(fields[4], 0, 7, allow_aliases=True)

    dom_is_star = (fields[2] == "*")
    dow_is_star = (fields[4] == "*")

    tz = ZoneInfo(tz_name)
    try:
        dt_start = datetime.fromisoformat(start_iso)
    except Exception as e:
        raise ValueError(f"Invalid ISO-8601 start time: {start_iso}") from e

    if dt_start.tzinfo is None:
        dt_start = dt_start.replace(tzinfo=tz)
    else:
        dt_start = dt_start.astimezone(tz)

    results: list[str] = []
    
    # Start checking from the current minute floor
    # We clear seconds and microseconds
    curr = dt_start.replace(second=0, microsecond=0)
    # Move to the next minute to strictly exceed start_iso
    curr += timedelta(minutes=1)

    # Safety limit to avoid infinite loops in malformed cases
    max_iterations = 525600 * 10  # ~10 years of minutes
    iterations = 0

    while len(results) < count and iterations < max_iterations:
        iterations += 1

        # Fast-forward optimization for month
        if curr.month not in mon_s:
            # Jump to the first day of next month
            if curr.month == 12:
                curr = datetime(curr.year + 1, 1, 1, 0, 0, tzinfo=tz)
            else:
                curr = datetime(curr.year, curr.month + 1, 1, 0, 0, tzinfo=tz)
            continue

        # Fast-forward optimization for day
        # Vixie cron DOM/DOW logic
        dom = curr.day
        # Python weekday: Mon=0, Sun=6. Cron DOW: Sun=0 or 7, Mon=1...Sat=6
        cron_dow = (curr.weekday() + 1) % 7

        matched_date = False
        if dom_is_star and dow_is_star:
            matched_date = True
        elif not dom_is_star and dow_is_star:
            matched_date = (dom in dom_s)
        elif dom_is_star and not dow_is_star:
            matched_date = (cron_dow in dow_s)
        else:
            # Both restricted: OR logic
            matched_date = (dom in dom_s) or (cron_dow in dow_s)

        if not matched_date:
            # Jump to next day 00:00
            curr = (curr + timedelta(days=1)).replace(hour=0, minute=0)
            continue

        if curr.hour not in hour_s:
            # Jump to next hour 00
            if curr.hour == 23:
                curr = (curr + timedelta(days=1)).replace(hour=0, minute=0)
            else:
                curr = curr.replace(hour=curr.hour + 1, minute=0)
            continue

        if curr.minute not in min_s:
            curr += timedelta(minutes=1)
            continue

        # Validate wall time existence (DST spring-forward check)
        # Construct wall time explicitly
        try:
            wall_dt = datetime(curr.year, curr.month, curr.day, curr.hour, curr.minute, tzinfo=tz)
        except Exception:
            # Non-existent time during spring forward
            curr += timedelta(minutes=1)
            continue

        # Check DST fall-back ambiguity (fold handling: pick fold=0 first)
        # If wall_dt corresponds to a repeated hour, fold=0 is the first occurrence.
        # Ensure we strictly compare against dt_start in UTC instantaneous time.
        if wall_dt <= dt_start:
            curr += timedelta(minutes=1)
            continue

        # Found a valid run!
        # Format: ISO-8601 with tz offset, seconds=00
        results.append(wall_dt.isoformat(timespec='seconds'))
        curr += timedelta(minutes=1)

    return results
