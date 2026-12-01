import time
import pytest
from cron_sched import next_runs


def test_01_every_minute_strictly_after_start():
    res = next_runs("* * * * *", "2026-05-01T10:00:00", "UTC", 3)
    assert res == [
        "2026-05-01T10:01:00+00:00",
        "2026-05-01T10:02:00+00:00",
        "2026-05-01T10:03:00+00:00",
    ]


def test_02_count_zero_returns_empty():
    assert next_runs("* * * * *", "2026-05-01T10:00:00", "UTC", 0) == []


def test_03_step_and_list_syntax():
    res = next_runs("*/15 9,10 * * *", "2026-05-01T09:10:00", "UTC", 4)
    assert res == [
        "2026-05-01T09:15:00+00:00",
        "2026-05-01T09:30:00+00:00",
        "2026-05-01T09:45:00+00:00",
        "2026-05-01T10:00:00+00:00",
    ]


def test_04_range_with_step():
    res = next_runs("10-20/5 8 * * *", "2026-05-01T08:00:00", "UTC", 3)
    assert res == [
        "2026-05-01T08:10:00+00:00",
        "2026-05-01T08:15:00+00:00",
        "2026-05-01T08:20:00+00:00",
    ]


def test_05_sunday_0_and_7_equivalent():
    r0 = next_runs("0 12 * * 0", "2026-05-01T00:00:00", "UTC", 2)
    r7 = next_runs("0 12 * * 7", "2026-05-01T00:00:00", "UTC", 2)
    assert r0 == r7 == [
        "2026-05-03T12:00:00+00:00",
        "2026-05-10T12:00:00+00:00",
    ]


def test_06_predefined_macros():
    assert next_runs("@daily", "2026-05-01T00:00:00", "UTC", 2) == [
        "2026-05-02T00:00:00+00:00",
        "2026-05-03T00:00:00+00:00",
    ]
    assert next_runs("@hourly", "2026-05-01T00:30:00", "UTC", 2) == [
        "2026-05-01T01:00:00+00:00",
        "2026-05-01T02:00:00+00:00",
    ]


def test_07_month_end_31st_skips_short_months():
    res = next_runs("0 9 31 * *", "2026-01-31T10:00:00", "UTC", 3)
    assert res == [
        "2026-03-31T09:00:00+00:00",
        "2026-05-31T09:00:00+00:00",
        "2026-07-31T09:00:00+00:00",
    ]


def test_08_dom_and_dow_vixie_or_semantics():
    # May 2026: May 1 is Friday (5), May 3 is Sunday (0), May 15 is Friday
    res = next_runs("0 9 15 * 0", "2026-05-01T00:00:00", "UTC", 3)
    assert res == [
        "2026-05-03T09:00:00+00:00",
        "2026-05-10T09:00:00+00:00",
        "2026-05-15T09:00:00+00:00",
    ]


def test_09_dst_spring_forward_skips_nonexistent_wall_time():
    # America/New_York 2026-03-08 jumps 01:59:59 EST -> 03:00:00 EDT; 02:30 does not exist!
    res = next_runs("30 2 * * *", "2026-03-07T03:00:00", "America/New_York", 2)
    assert res == [
        "2026-03-09T02:30:00-04:00",
        "2026-03-10T02:30:00-04:00",
    ]


def test_10_dst_fall_back_fires_once_at_fold_0():
    # America/New_York 2026-11-01 repeats 01:00..01:59 (EDT -04:00 then EST -05:00)
    res = next_runs("30 1 * * *", "2026-11-01T00:00:00", "America/New_York", 2)
    assert res == [
        "2026-11-01T01:30:00-04:00",
        "2026-11-02T01:30:00-05:00",
    ]


def test_11_tz_aware_input_converted_to_target_tz():
    # 2026-05-01T12:00:00+00:00 == 2026-05-01T20:00:00+08:00 (Asia/Shanghai)
    res = next_runs("0 21 * * *", "2026-05-01T12:00:00+00:00", "Asia/Shanghai", 1)
    assert res == ["2026-05-01T21:00:00+08:00"]


def test_12_leap_year_feb_29_fast():
    t0 = time.perf_counter()
    res = next_runs("0 0 29 2 *", "2026-01-01T00:00:00", "UTC", 3)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert res == [
        "2028-02-29T00:00:00+00:00",
        "2032-02-29T00:00:00+00:00",
        "2036-02-29T00:00:00+00:00",
    ]
    assert elapsed_ms < 150.0


def test_13_non_zero_seconds_in_start_moves_to_next_minute():
    res = next_runs("0 10 * * *", "2026-05-01T09:59:30", "UTC", 1)
    assert res == ["2026-05-01T10:00:00+00:00"]
    res2 = next_runs("0 10 * * *", "2026-05-01T10:00:01", "UTC", 1)
    assert res2 == ["2026-05-02T10:00:00+00:00"]


def test_14_invalid_field_count_raises():
    with pytest.raises(ValueError):
        next_runs("* * * *", "2026-05-01T00:00:00", "UTC", 1)
    with pytest.raises(ValueError):
        next_runs("* * * * * *", "2026-05-01T00:00:00", "UTC", 1)


def test_15_out_of_range_and_bad_step_raise():
    for bad in ("60 * * * *", "* 24 * * *", "* * 0 * *", "* * * 13 *", "*/0 * * * *", "10-5 * * * *"):
        with pytest.raises(ValueError):
            next_runs(bad, "2026-05-01T00:00:00", "UTC", 1)


def test_16_negative_count_raises():
    with pytest.raises(ValueError):
        next_runs("* * * * *", "2026-05-01T00:00:00", "UTC", -1)
