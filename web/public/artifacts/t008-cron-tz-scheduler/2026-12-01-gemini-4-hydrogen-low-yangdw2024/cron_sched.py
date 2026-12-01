"""Zero-dependency 5-field POSIX/Vixie Cron parser and DST-aware scheduler."""
from __future__ import annotations

import calendar
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

_MACROS: dict[str, str] = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
}


def _parse_field(field: str, min_val: int, max_val: int, is_dow: bool = False) -> tuple[set[int], bool]:
    """Parse a single cron field into a set of valid integers and a wildcard flag."""
    if field == "*":
        vals = set(range(min_val, max_val + 1))
        if is_dow and 7 in vals:
            vals.discard(7)
            vals.add(0)
        return vals, True

    result: set[int] = set()
    parts = field.split(",")
    for part in parts:
        if not part:
            raise ValueError(f"Empty element in cron field: {field!r}")

        if "/" in part:
            pieces = part.split("/")
            if len(pieces) != 2:
                raise ValueError(f"Invalid step syntax: {part!r}")
            range_part, step_str = pieces
            if not step_str.isdigit():
                raise ValueError(f"Invalid step value: {step_str!r}")
            step = int(step_str)
            if step <= 0:
                raise ValueError(f"Step must be positive: {step}")

            if range_part == "*":
                start, end = min_val, max_val
            elif "-" in range_part:
                bounds = range_part.split("-")
                if len(bounds) != 2 or not bounds[0].isdigit() or not bounds[1].isdigit():
                    raise ValueError(f"Invalid range syntax: {range_part!r}")
                start, end = int(bounds[0]), int(bounds[1])
            else:
                if not range_part.isdigit():
                    raise ValueError(f"Invalid start value: {range_part!r}")
                start = int(range_part)
                end = max_val

            if start < min_val or end > max_val or start > end:
                raise ValueError(f"Range out of bounds [{min_val}, {max_val}]: {part!r}")
            for v in range(start, end + 1, step):
                result.add(0 if (is_dow and v == 7) else v)

        elif "-" in part:
            bounds = part.split("-")
            if len(bounds) != 2 or not bounds[0].isdigit() or not bounds[1].isdigit():
                raise ValueError(f"Invalid range syntax: {part!r}")
            start, end = int(bounds[0]), int(bounds[1])
            if start < min_val or end > max_val or start > end:
                raise ValueError(f"Range out of bounds [{min_val}, {max_val}]: {part!r}")
            for v in range(start, end + 1):
                result.add(0 if (is_dow and v == 7) else v)

        else:
            if not part.isdigit():
                raise ValueError(f"Invalid value in cron field: {part!r}")
            val = int(part)
            if val < min_val or val > max_val:
                raise ValueError(f"Value out of bounds [{min_val}, {max_val}]: {val}")
            result.add(0 if (is_dow and val == 7) else val)

    return result, False


def next_runs(expr: str, start_iso: str, tz_name: str = "UTC", count: int = 5) -> list[str]:
    """Return the next `count` trigger times strictly after `start_iso` in `tz_name`."""
    if count < 0:
        raise ValueError(f"count must be non-negative, got {count}")

    stripped = expr.strip()
    if stripped in _MACROS:
        stripped = _MACROS[stripped]

    fields = stripped.split()
    if len(fields) != 5:
        raise ValueError(f"Cron expression must have exactly 5 fields, got {len(fields)}: {expr!r}")

    minutes, _ = _parse_field(fields[0], 0, 59)
    hours, _ = _parse_field(fields[1], 0, 23)
    doms, dom_wild = _parse_field(fields[2], 1, 31)
    months, _ = _parse_field(fields[3], 1, 12)
    dows, dow_wild = _parse_field(fields[4], 0, 7, is_dow=True)

    if count == 0:
        return []

    tz = ZoneInfo(tz_name)
    start_dt = datetime.fromisoformat(start_iso)
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=tz)
    else:
        start_dt = start_dt.astimezone(tz)

    start_utc = start_dt.astimezone(timezone.utc)

    sorted_months = sorted(months)
    sorted_hours = sorted(hours)
    sorted_minutes = sorted(minutes)

    results: list[str] = []
    start_year = start_dt.year
    max_year = start_year + 400

    for year in range(start_year, max_year + 1):
        for month in sorted_months:
            if year == start_year and month < start_dt.month:
                continue

            _, days_in_month = calendar.monthrange(year, month)
            first_day = start_dt.day if (year == start_year and month == start_dt.month) else 1

            for day in range(first_day, days_in_month + 1):
                d = date(year, month, day)
                cron_dow = (d.weekday() + 1) % 7  # Sunday=0, Monday=1, ..., Saturday=6

                dom_match = day in doms
                dow_match = cron_dow in dows

                if not dom_wild and not dow_wild:
                    day_matches = dom_match or dow_match
                else:
                    day_matches = dom_match and dow_match

                if not day_matches:
                    continue

                for hour in sorted_hours:
                    for minute in sorted_minutes:
                        candidate = datetime(year, month, day, hour, minute, 0, tzinfo=tz, fold=0)
                        cand_utc = candidate.astimezone(timezone.utc)

                        # Skip non-existent wall times during spring-forward DST gaps
                        roundtrip = cand_utc.astimezone(tz)
                        if (
                            roundtrip.year != year
                            or roundtrip.month != month
                            or roundtrip.day != day
                            or roundtrip.hour != hour
                            or roundtrip.minute != minute
                        ):
                            continue

                        if cand_utc > start_utc:
                            results.append(candidate.isoformat())
                            if len(results) == count:
                                return results

    raise ValueError(f"No matching cron runs found within 400 years for expression: {expr!r}")
