import time
from cleaner import clean_records


def _base_row(**overrides):
    row = {
        "order_id": "ORD-1001",
        "email": "Alice@Example.COM",
        "customer_name": "Alice Chen",
        "order_date": "2026-11-20",
        "amount": "$120.50",
        "phone": "+1 (415) 555-0199",
        "updated_at": "2026-11-20T10:00:00Z",
    }
    row.update(overrides)
    return row


def test_01_empty_input():
    res = clean_records([])
    assert res["clean"] == []
    assert res["quarantined"] == []
    assert res["stats"] == {"input_count": 0, "clean_count": 0, "quarantined_count": 0, "deduplicated_count": 0}


def test_02_iso_date_passthrough():
    res = clean_records([_base_row(order_date="2026-11-05")])
    assert res["clean"][0]["order_date"] == "2026-11-05"


def test_03_slash_date_normalized():
    res = clean_records([_base_row(order_date="2026/11/05")])
    assert res["clean"][0]["order_date"] == "2026-11-05"


def test_04_european_dd_mm_yyyy_normalized():
    res = clean_records([_base_row(order_date="25-11-2026")])
    assert res["clean"][0]["order_date"] == "2026-11-25"


def test_05_month_name_date_normalized():
    res = clean_records([_base_row(order_date="Nov 5, 2026")])
    assert res["clean"][0]["order_date"] == "2026-11-05"


def test_06_iso_timestamp_extracts_date():
    res = clean_records([_base_row(order_date="2026-11-24T18:30:00Z")])
    assert res["clean"][0]["order_date"] == "2026-11-24"


def test_07_invalid_calendar_date_quarantined():
    res = clean_records([_base_row(order_date="2026-02-30")])
    assert res["stats"]["clean_count"] == 0
    assert res["stats"]["quarantined_count"] == 1
    assert res["quarantined"][0]["reason"] == "INVALID_DATE"


def test_08_usd_currency_and_thousands_comma():
    res = clean_records([_base_row(amount="$1,299.50")])
    assert res["clean"][0]["amount"] == 1299.50
    assert res["clean"][0]["currency"] == "USD"


def test_09_eur_decimal_comma_parsed():
    res = clean_records([_base_row(amount="€ 45,20")])
    assert res["clean"][0]["amount"] == 45.20
    assert res["clean"][0]["currency"] == "EUR"


def test_10_cny_currency_parsed():
    res = clean_records([_base_row(amount="¥ 88.00")])
    assert res["clean"][0]["amount"] == 88.00
    assert res["clean"][0]["currency"] == "CNY"


def test_11_negative_and_nan_amounts_quarantined():
    res = clean_records([
        _base_row(order_id="O1", amount="-12.00"),
        _base_row(order_id="O2", amount=float("nan")),
    ])
    assert res["stats"]["clean_count"] == 0
    assert res["stats"]["quarantined_count"] == 2
    assert all(q["reason"] == "INVALID_AMOUNT" for q in res["quarantined"])


def test_12_email_lowercased_and_trimmed():
    res = clean_records([_base_row(email="  Bob.Dev@Example.ORG ")])
    assert res["clean"][0]["email"] == "bob.dev@example.org"


def test_13_invalid_email_quarantined():
    res = clean_records([_base_row(email="not-an-email@")])
    assert res["quarantined"][0]["reason"] == "INVALID_EMAIL"


def test_14_phone_normalized_and_optional():
    res = clean_records([
        _base_row(order_id="O1", phone="+86 138-0013-8000"),
        _base_row(order_id="O2", phone="  "),
    ])
    by_id = {r["order_id"]: r for r in res["clean"]}
    assert by_id["O1"]["phone"] == "+8613800138000"
    assert by_id["O2"]["phone"] is None


def test_15_zero_width_and_control_chars_stripped():
    res = clean_records([_base_row(customer_name="\ufeffAl\u200bice\x00")])
    assert res["clean"][0]["customer_name"] == "Alice"


def test_16_csv_formula_injection_neutralized():
    res = clean_records([_base_row(customer_name="=CMD|'/C calc'!A0", note="+1+1")])
    row = res["clean"][0]
    assert row["customer_name"].startswith("'")
    assert row["note"].startswith("'")


def test_17_missing_order_id_quarantined():
    res = clean_records([_base_row(order_id="   ")])
    assert res["quarantined"][0]["reason"] == "MISSING_ORDER_ID"


def test_18_deduplication_keeps_latest_updated_at():
    res = clean_records([
        _base_row(order_id="ORD-1", email="a@b.com", amount="$10.00", updated_at="2026-11-20T08:00:00Z"),
        _base_row(order_id="ORD-1", email="A@B.COM", amount="$25.00", updated_at="2026-11-21T09:00:00Z"),
    ])
    assert res["stats"]["clean_count"] == 1
    assert res["stats"]["deduplicated_count"] == 1
    assert res["clean"][0]["amount"] == 25.00


def test_19_deterministic_sort_and_accounting_invariant():
    rows = [
        _base_row(order_id="ORD-2", email="z@x.com"),
        _base_row(order_id="ORD-1", email="a@x.com"),
        _base_row(order_id="ORD-1", email="a@x.com", updated_at="2026-11-22T00:00:00Z"),
        _base_row(order_id="BAD", email="invalid"),
    ]
    res = clean_records(rows)
    st = res["stats"]
    assert st["input_count"] == st["clean_count"] + st["quarantined_count"] + st["deduplicated_count"]
    assert [r["order_id"] for r in res["clean"]] == ["ORD-1", "ORD-2"]


def test_20_batch_2000_rows_performance():
    rows = [_base_row(order_id=f"ORD-{i:04d}", email=f"u{i}@test.io") for i in range(2000)]
    t0 = time.perf_counter()
    res = clean_records(rows)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert res["stats"]["clean_count"] == 2000
    assert elapsed_ms < 300.0
