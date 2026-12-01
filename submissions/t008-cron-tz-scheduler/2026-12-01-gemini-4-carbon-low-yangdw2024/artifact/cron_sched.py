"""BenchCraft T-008: Zero-dependency 5-field Cron parser & DST-aware scheduler."""
from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

_MACROS: dict[str, str] = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
}


def _parse_int(token: str) -> int:
    if not token or not token.isascii() or not token.isdigit():
        raise ValueError(f"Invalid integer token: {token!r}")
    return int(token)


def _parse_field(field: str, min_val: int, max_val: int, *, is_dow: bool = False) -> tuple[list[int], bool]:
    """Parse a single cron field into a sorted list of valid ints and whether it is a pure wildcard '*'."""
    if not field:
        raise ValueError("Empty cron field")

    is_wildcard = field == "*"
    values: set[int] = set()

    for part in field.split(","):
        if not part:
            raise ValueError(f"Empty list element in field {field!r}")

        if "/" in part:
            base, step_str, *rest = part.split("/")
            if rest or not base or not step_str:
                raise ValueError(f"Invalid step syntax in {part!r}")
            step = _parse_int(step_str)
            if step <= 0:
                raise ValueError(f"Step must be > 0 in {part!r}")
        else:
            base = part
            step = None

        if base == "*":
            start, end = min_val, max_val
            if step is None:
                step = 1
        elif "-" in base:
            s_str, e_str, *rest = base.split("-")
            if rest or not s_str or not e_str:
                raise ValueError(f"Invalid range syntax in {part!r}")
            start = _parse_int(s_str)
            end = _parse_int(e_str)
            if start < min_val or end > max_val or start > end:
                raise ValueError(f"Range out of bounds in {part!r}: [{min_val}, {max_val}]")
            if step is None:
                step = 1
        else:
            val = _parse_int(base)
            if val < min_val or val > max_val:
                raise ValueError(f"Value {val} out of bounds [{min_val}, {max_val}]")
            if step is None:
                start = end = val
                step = 1
            else:
                # POSIX/Vixie a/step means a..max_val/step
                start = val
                end = max_val

        for v in range(start, end + 1, step):
            if is_dow and v == 7:
                values.add(0)
            else:
                values.add(v)

    if not values:
        raise ValueError(f"Field {field!r} produced no valid values")

    return sorted(values), is_wildcard


def _parse_cron(expr: str) -> tuple[list[int], list[int], set[int], list[int], set[int], bool, bool]:
    if not isinstance(expr, str):
        raise ValueError("Cron expression must be a string")
    stripped = expr.strip()
    if stripped in _MACROS:
        stripped = _MACROS[stripped]
    elif stripped.startswith("@"):
        raise ValueError(f"Unsupported cron macro: {stripped!r}")

    parts = stripped.split()
    if len(parts) != 5:
        raise ValueError(f"Expected 5 cron fields, got {len(parts)}: {expr!r}")

    minutes, _ = _parse_field(parts[0], 0, 59)
    hours, _ = _parse_field(parts[1], 0, 23)
    dom_list, dom_star = _parse_field(parts[2], 1, 31)
    months, _ = _parse_field(parts[3], 1, 12)
    dow_list, dow_star = _parse_field(parts[4], 0, 7, is_dow=True)

    return minutes, hours, set(dom_list), months, set(dow_list), dom_star, dow_star


def _parse_start(start_iso: str, tz: ZoneInfo) -> tuple[datetime, datetime]:
    if not isinstance(start_iso, str) or not start_iso:
        raise ValueError("Invalid start_iso")
    dt = datetime.fromisoformat(start_iso)
    if dt.tzinfo is None:
        # Naive wall time in tz (fold=0 by default in Python)
        local_dt = dt.replace(tzinfo=tz)
        utc_dt = local_dt.astimezone(timezone.utc)
        # Normalize local_dt in case start_iso itself fell into a gap
        local_dt = utc_dt.astimezone(tz)
    else:
        utc_dt = dt.astimezone(timezone.utc)
        local_dt = utc_dt.astimezone(tz)
    return local_dt, utc_dt


def _day_matches(
    y: int,
    m: int,
    d: int,
    dom_set: set[int],
    dow_set: set[int],
    dom_star: bool,
    dow_star: bool,
) -> bool:
    # Python weekday(): Monday=0..Sunday=6 -> Cron DOW: Sunday=0, Monday=1..Saturday=6
    cron_dow = (date(y, m, d).weekday() + 1) % 7
    if dom_star and dow_star:
        return True
    if dom_star:
        return cron_dow in dow_set
    if dow_star:
        return d in dom_set
    # Both DOM and DOW are restricted (not '*'): Vixie Cron OR semantics
    return (d in dom_set) or (cron_dow in dow_set)


def _wall_time_exists_and_utc(
    y: int, m: int, d: int, hour: int, minute: int, tz: ZoneInfo
) -> tuple[datetime, datetime] | None:
    """
    Construct fold=0 wall time in `tz`.
    Returns (local_dt, utc_dt) if the wall time genuinely exists on the local clock,
    or None if it falls in a spring-forward gap (non-existent wall time).
    For fall-back ambiguous times, fold=0 selects the first occurrence only.
    """
    candidate = datetime(y, m, d, hour, minute, 0, 0, tzinfo=tz, fold=0)
    utc_dt = candidate.astimezone(timezone.utc)
    roundtrip = utc_dt.astimezone(tz)
    if (
        roundtrip.year != y
        or roundtrip.month != m
        or roundtrip.day != d
        or roundtrip.hour != hour
        or roundtrip.minute != minute
    ):
        return None
    return roundtrip, utc_dt


def next_runs(expr: str, start_iso: str, tz_name: str = "UTC", count: int = 5) -> list[str]:
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise ValueError(f"count must be a non-negative integer, got {count!r}")

    try:
        tz = ZoneInfo(tz_name)
    except Exception as exc:
        raise ValueError(f"Invalid timezone {tz_name!r}") from exc

    minutes, hours, dom_set, months, dow_set, dom_star, dow_star = _parse_cron(expr)
    local_start, utc_start = _parse_start(start_iso, tz)

    if count == 0:
        return []

    # Check if expression can ever match any calendar date (e.g. Feb 30 / Apr 31 when dow is '*')
    max_days_per_month = {
        1: 31, 2: 29, 3: 31, 4: 30, 5: 31, 6: 30,
        7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31,
    }
    if dow_star and not dom_star:
        if not any( any(d <= max_days_per_month[m] for d in dom_set) for m in months ):
            raise ValueError(f"Cron expression {expr!r} can never match any valid calendar date")

    month_set = set(months)
    results: list[tuple[datetime, datetime]] = []

    # Start searching from a day before local_start's date to safely cover DST fall-back
    # where local_start is in fold=1 (e.g. 01:45 EDT -> 01:15 EST is later in UTC, though fold=0 only fires once;
    # starting 1 day earlier guarantees no edge case around timezone conversion boundaries is missed).
    start_date = local_start.date() - timedelta(days=1)
    cur_year = start_date.year
    cur_month = start_date.month
    cur_day = start_date.day

    max_year = min(9999, local_start.year + 400 * max(1, (count // 1 + 1)))
    max_year = min(9999, max(local_start.year + 200, local_start.year + count * 8 + 50))

    while cur_year <= max_year and len(results) < count:
        if cur_month not in month_set:
            # Jump to next valid month
            next_m = None
            for m in months:
                if m > cur_month:
                    next_m = m
                    break
            if next_m is not None:
                cur_month = next_m
                cur_day = 1
            else:
                cur_year += 1
                cur_month = months[0]
                cur_day = 1
            continue

        _, days_in_month = calendar.monthrange(cur_year, cur_month)

        # Fast-skip entire month if dow_star is True and no dom exists in this month
        if dow_star and not dom_star:
            if not any(cur_day <= d <= days_in_month for d in dom_set):
                if cur_month == 12:
                    cur_year += 1
                    cur_month = 1
                else:
                    cur_month += 1
                cur_day = 1
                continue

        for d in range(cur_day, days_in_month + 1):
            if not _day_matches(cur_year, cur_month, d, dom_set, dow_set, dom_star, dow_star):
                continue

            day_candidates: list[tuple[datetime, datetime]] = []
            for h in hours:
                for mi in minutes:
                    res = _wall_time_exists_and_utc(cur_year, cur_month, d, h, mi, tz)
                    if res is not None:
                        local_dt, utc_dt = res
                        if utc_dt > utc_start:
                            day_candidates.append((utc_dt, local_dt))

            if day_candidates:
                # Sort by UTC instant so fall-back reordering (e.g., 02:30 fold=0 vs 01:30 fold=0? Note fold=0 is monotonic
                # unless weird historic TZ jumps occur; sorting by utc_dt ensures strict chronological UTC order)
                day_candidates.sort(key=lambda item: item[0])
                for item in day_candidates:
                    results.append(item)
                    if len(results) >= count:
                        break

            if len(results) >= count:
                break

        if cur_month == 12:
            cur_year += 1
            cur_month = 1
        else:
            cur_month += 1
        cur_day = 1

    if len(results) < count:
        raise ValueError(f"Could not find {count} occurrences for cron expression {expr!r} before year {max_year}")

    # Final sort safeguard across day boundaries (e.g. large TZ offset shifts at midnight)
    results.sort(key=lambda item: item[0])
    return [local_dt.isoformat(timespec="seconds") for _, local_dt in results[:count]]
