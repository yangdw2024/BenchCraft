"""Official Reference Solution for BenchCraft T-008 (passes 16/16 tests)."""
from __future__ import annotations

import calendar
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

MACROS = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
}


def _parse_field(spec: str, lo: int, hi: int, map_seven_to_zero: bool = False) -> tuple[list[int], bool]:
    if spec == "*":
        vals = list(range(lo, hi + 1))
        if map_seven_to_zero:
            vals = sorted({0 if v == 7 else v for v in vals})
        return vals, True

    out: set[int] = set()
    for part in spec.split(","):
        if not part:
            raise ValueError(f"Empty token in cron field {spec!r}")
        if "/" in part:
            pieces = part.split("/")
            if len(pieces) != 2 or not pieces[1].isdigit():
                raise ValueError(f"Invalid step in {part!r}")
            base, step = pieces[0], int(pieces[1])
            if step <= 0:
                raise ValueError(f"Step must be > 0 in {part!r}")
        else:
            base, step = part, 1

        if base == "*":
            a, b = lo, hi
        elif "-" in base:
            rp = base.split("-")
            if len(rp) != 2 or not rp[0].isdigit() or not rp[1].isdigit():
                raise ValueError(f"Invalid range {base!r}")
            a, b = int(rp[0]), int(rp[1])
            if a > b or a < lo or b > hi:
                raise ValueError(f"Range out of bounds: {base!r}")
        else:
            if not base.isdigit():
                raise ValueError(f"Invalid number {base!r}")
            a = int(base)
            if a < lo or a > hi:
                raise ValueError(f"Value out of bounds: {a}")
            b = hi if "/" in part else a

        for v in range(a, b + 1, step):
            out.add(0 if (map_seven_to_zero and v == 7) else v)

    if not out:
        raise ValueError(f"Empty cron field {spec!r}")
    return sorted(out), False


def _is_nonexistent_wall_time(year: int, month: int, day: int, hour: int, minute: int, tz: ZoneInfo) -> datetime | None:
    cand = datetime(year, month, day, hour, minute, 0, tzinfo=tz, fold=0)
    rt = cand.astimezone(timezone.utc).astimezone(tz)
    if (rt.year, rt.month, rt.day, rt.hour, rt.minute) != (year, month, day, hour, minute):
        return None
    return cand


def next_runs(expr: str, start_iso: str, tz_name: str = "UTC", count: int = 5) -> list[str]:
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise ValueError("count must be an integer >= 0")
    if count == 0:
        return []

    norm = MACROS.get(expr.strip(), expr.strip())
    fields = norm.split()
    if len(fields) != 5:
        raise ValueError(f"Expected 5 cron fields, got {len(fields)}")

    minutes, _ = _parse_field(fields[0], 0, 59)
    hours, _ = _parse_field(fields[1], 0, 23)
    doms, dom_wild = _parse_field(fields[2], 1, 31)
    months, _ = _parse_field(fields[3], 1, 12)
    dows, dow_wild = _parse_field(fields[4], 0, 7, map_seven_to_zero=True)

    dom_set = set(doms)
    dow_set = set(dows)
    tz = ZoneInfo(tz_name)

    start_dt = datetime.fromisoformat(start_iso)
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=tz)
    else:
        start_dt = start_dt.astimezone(tz)
    start_utc = start_dt.astimezone(timezone.utc)

    results: list[str] = []
    cur_year = start_dt.year
    max_year = cur_year + 40

    def day_matches(y: int, m: int, d: int) -> bool:
        py_wd = datetime(y, m, d).weekday()  # Mon=0..Sun=6
        cron_wd = (py_wd + 1) % 7  # Sun=0, Mon=1..Sat=6
        if not dom_wild and not dow_wild:
            return (d in dom_set) or (cron_wd in dow_set)
        return (dom_wild or d in dom_set) and (dow_wild or cron_wd in dow_set)

    for y in range(cur_year, max_year + 1):
        for m in months:
            if y == start_dt.year and m < start_dt.month:
                continue
            days_in_month = calendar.monthrange(y, m)[1]
            start_day = start_dt.day if (y == start_dt.year and m == start_dt.month) else 1
            for d in range(start_day, days_in_month + 1):
                if not day_matches(y, m, d):
                    continue
                for h in hours:
                    if y == start_dt.year and m == start_dt.month and d == start_dt.day and h < start_dt.hour:
                        continue
                    for mi in minutes:
                        if (
                            y == start_dt.year
                            and m == start_dt.month
                            and d == start_dt.day
                            and h == start_dt.hour
                            and mi < start_dt.minute
                        ):
                            continue
                        cand = _is_nonexistent_wall_time(y, m, d, h, mi, tz)
                        if cand is None:
                            continue
                        if cand.astimezone(timezone.utc) <= start_utc:
                            continue
                        results.append(cand.isoformat())
                        if len(results) == count:
                            return results

    return results
