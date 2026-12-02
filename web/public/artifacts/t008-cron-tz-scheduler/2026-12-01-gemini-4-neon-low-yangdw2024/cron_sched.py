"""Zero-dependency 5-field POSIX/Vixie Cron parser and DST-aware scheduler."""
from __future__ import annotations

import calendar
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

_MACROS: dict[str, str] = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
}


def _parse_int(token: str) -> int:
    if not token or not token.isascii() or not token.isdigit():
        raise ValueError(f"Invalid integer token: {token!r}")
    return int(token)


def _parse_field(field: str, min_val: int, max_val: int) -> set[int]:
    if not field:
        raise ValueError("Empty cron field")

    values: set[int] = set()
    for part in field.split(","):
        if not part:
            raise ValueError(f"Empty list item in field: {field!r}")

        step_parts = part.split("/")
        if len(step_parts) > 2:
            raise ValueError(f"Invalid step syntax in field: {field!r}")

        range_part = step_parts[0]
        if len(step_parts) == 2:
            step = _parse_int(step_parts[1])
            if step <= 0:
                raise ValueError(f"Step must be positive: {step}")
            has_step = True
        else:
            step = 1
            has_step = False

        if range_part == "*":
            start, end = min_val, max_val
        elif "-" in range_part:
            bounds = range_part.split("-")
            if len(bounds) != 2:
                raise ValueError(f"Invalid range syntax in field: {field!r}")
            start = _parse_int(bounds[0])
            end = _parse_int(bounds[1])
            if start < min_val or end > max_val or start > end:
                raise ValueError(
                    f"Range {start}-{end} out of bounds [{min_val}, {max_val}]"
                )
        else:
            val = _parse_int(range_part)
            if val < min_val or val > max_val:
                raise ValueError(
                    f"Value {val} out of bounds [{min_val}, {max_val}]"
                )
            if has_step:
                start, end = val, max_val
            else:
                start, end = val, val

        values.update(range(start, end + 1, step))

    return values


def _parse_cron(
    expr: str,
) -> tuple[list[int], list[int], set[int], list[int], set[int], bool, bool]:
    stripped = expr.strip()
    if stripped in _MACROS:
        stripped = _MACROS[stripped]

    fields = stripped.split()
    if len(fields) != 5:
        raise ValueError(f"Expected 5 cron fields, got {len(fields)}: {expr!r}")

    min_f, hour_f, dom_f, month_f, dow_f = fields

    minutes = sorted(_parse_field(min_f, 0, 59))
    hours = sorted(_parse_field(hour_f, 0, 23))
    doms = _parse_field(dom_f, 1, 31)
    months = sorted(_parse_field(month_f, 1, 12))
    raw_dows = _parse_field(dow_f, 0, 7)
    dows = {0 if d == 7 else d for d in raw_dows}

    dom_is_wild = dom_f == "*"
    dow_is_wild = dow_f == "*"

    return minutes, hours, doms, months, dows, dom_is_wild, dow_is_wild


def _day_matches(
    year: int,
    month: int,
    day: int,
    doms: set[int],
    dows: set[int],
    dom_is_wild: bool,
    dow_is_wild: bool,
) -> bool:
    dom_ok = day in doms
    # Python weekday(): Mon=0..Sun=6 -> Cron DOW: Sun=0, Mon=1..Sat=6
    cron_dow = (datetime(year, month, day).weekday() + 1) % 7
    dow_ok = cron_dow in dows

    if not dom_is_wild and not dow_is_wild:
        return dom_ok or dow_ok
    return dom_ok and dow_ok


def next_runs(
    expr: str,
    start_iso: str,
    tz_name: str = "UTC",
    count: int = 5,
) -> list[str]:
    if count < 0:
        raise ValueError(f"count must be non-negative, got {count}")

    minutes, hours, doms, months, dows, dom_is_wild, dow_is_wild = _parse_cron(expr)
    tz = ZoneInfo(tz_name)

    parsed_start = datetime.fromisoformat(start_iso)
    if parsed_start.tzinfo is None:
        start_local = parsed_start.replace(tzinfo=tz)
    else:
        start_local = parsed_start.astimezone(tz)

    start_utc = start_local.astimezone(timezone.utc)

    if count == 0:
        return []

    results: list[str] = []
    start_year = start_local.year
    max_year = min(9999, start_year + 400)

    year = start_year
    while year <= max_year and len(results) < count:
        for month in months:
            if year == start_year and month < start_local.month:
                continue

            days_in_month = calendar.monthrange(year, month)[1]
            first_day = (
                start_local.day
                if (year == start_year and month == start_local.month)
                else 1
            )

            for day in range(first_day, days_in_month + 1):
                if not _day_matches(
                    year, month, day, doms, dows, dom_is_wild, dow_is_wild
                ):
                    continue

                is_start_day = (
                    year == start_year
                    and month == start_local.month
                    and day == start_local.day
                )

                for hour in hours:
                    if is_start_day and hour < start_local.hour:
                        continue

                    is_start_hour = is_start_day and hour == start_local.hour

                    for minute in minutes:
                        if is_start_hour and minute < start_local.minute:
                            continue

                        # Always use fold=0 so repeated fall-back wall times
                        # trigger at most once (on their first occurrence).
                        cand = datetime(year, month, day, hour, minute, 0, tzinfo=tz, fold=0)
                        cand_utc = cand.astimezone(timezone.utc)

                        # Skip non-existent wall times during spring-forward gaps.
                        rt = cand_utc.astimezone(tz)
                        if (
                            rt.year != year
                            or rt.month != month
                            or rt.day != day
                            or rt.hour != hour
                            or rt.minute != minute
                        ):
                            continue

                        if cand_utc <= start_utc:
                            continue

                        results.append(cand.isoformat())
                        if len(results) == count:
                            return results

        year += 1

    raise ValueError(f"Cron expression has no valid future occurrences: {expr!r}")
