"""Rigorous 20-test suite for HTTP/2 framing & HPACK codec (T-016)."""
from __future__ import annotations

import ast
import inspect
import sys
from pathlib import Path

import pytest

import h2_codec
from h2_codec import (
    FLAG_END_HEADERS,
    FLAG_END_STREAM,
    FRAME_CONTINUATION,
    FRAME_DATA,
    FRAME_HEADERS,
    FRAME_PING,
    FRAME_WINDOW_UPDATE,
    MAX_FLOW_WINDOW,
    H2Connection,
    H2Frame,
    H2ProtocolError,
    HPACKCodec,
    decode_frame,
    encode_frame,
)


# --- 1. HPACK Integer Encoding/Decoding (Bug 2) ---


def test_01_hpack_small_prefix_integers():
    for prefix in (4, 5, 6, 7):
        raw = HPACKCodec.encode_int(10, prefix)
        val, off = HPACKCodec.decode_int(raw, 0, prefix)
        assert val == 10
        assert off == len(raw)


def test_02_hpack_multibyte_rfc7541_example_1337_bug2():
    # RFC 7541 Section C.1.2: encoding 1337 with 5-bit prefix -> 0x1f 0x9a 0x0a
    encoded = HPACKCodec.encode_int(1337, 5)
    assert encoded == bytes([0x1F, 0x9A, 0x0A])
    val, off = HPACKCodec.decode_int(encoded, 0, 5)
    assert val == 1337
    assert off == 3


def test_03_hpack_large_multibyte_integers_bug2():
    for value in (128, 255, 1337, 16384, 65535, 1_000_000):
        for prefix in (4, 5, 6, 7):
            enc = HPACKCodec.encode_int(value, prefix, first_byte_mask=0x00)
            dec, off = HPACKCodec.decode_int(enc, 0, prefix)
            assert dec == value, f"Mismatch for value={value}, prefix={prefix}"
            assert off == len(enc)


def test_04_hpack_truncated_integer_raises_compression_error():
    # 0x1f followed by continuation byte 0x80 with no terminating byte
    with pytest.raises(H2ProtocolError) as exc:
        HPACKCodec.decode_int(bytes([0x1F, 0x80]), 0, 5)
    assert exc.value.code == "COMPRESSION_ERROR"


# --- 2. HPACK Entry Size (+32 overhead) & Eviction Order (Bugs 1 & 3) ---


def test_05_entry_size_includes_rfc7541_32_byte_overhead_bug1():
    assert HPACKCodec.entry_size("a", "b") == 34
    assert HPACKCodec.entry_size(":authority", "www.example.com") == 10 + 15 + 32


def test_06_dynamic_table_eviction_boundary_with_32_byte_overhead_bug1():
    # Entry ("k1", "v1") has size 2 + 2 + 32 = 36 bytes.
    # Table of size 72 holds exactly 2 entries; adding a 3rd must evict the oldest.
    codec = HPACKCodec(max_table_size=72, max_allowed_table_size=72)
    codec.add_dynamic("k1", "v1")
    codec.add_dynamic("k2", "v2")
    assert len(codec.dynamic_table) == 2
    assert codec.dynamic_table_size == 72

    codec.add_dynamic("k3", "v3")
    assert len(codec.dynamic_table) == 2
    assert codec.dynamic_table_size == 72
    assert codec.dynamic_table == [("k3", "v3"), ("k2", "v2")]


def test_07_dynamic_table_eviction_is_fifo_oldest_first_bug3():
    codec = HPACKCodec(max_table_size=100, max_allowed_table_size=100)
    # Each entry is 4 + 4 + 32 = 40 bytes -> max 2 entries (80 bytes)
    codec.add_dynamic("hdr1", "val1")
    codec.add_dynamic("hdr2", "val2")
    assert codec.dynamic_table == [("hdr2", "val2"), ("hdr1", "val1")]

    codec.add_dynamic("hdr3", "val3")
    # Oldest ("hdr1", "val1") must be evicted; newest ("hdr3", "val3") and ("hdr2", "val2") kept
    assert codec.dynamic_table == [("hdr3", "val3"), ("hdr2", "val2")]


def test_08_dynamic_table_size_update_exceeding_max_raises_compression_error_bug3():
    codec = HPACKCodec(max_table_size=256, max_allowed_table_size=256)
    # 001xxxxx with value 512 > 256
    update_block = HPACKCodec.encode_int(512, 5, 0x20)
    with pytest.raises(H2ProtocolError) as exc:
        codec.decode(update_block)
    assert exc.value.code == "COMPRESSION_ERROR"


def test_09_dynamic_table_size_update_shrink_evicts_oldest_bug3():
    codec = HPACKCodec(max_table_size=200, max_allowed_table_size=200)
    codec.add_dynamic("aaa", "111")  # 38 bytes (oldest)
    codec.add_dynamic("bbb", "222")  # 38 bytes
    codec.add_dynamic("ccc", "333")  # 38 bytes (newest)

    # Shrink to 80 bytes -> must keep newest two ("ccc", "bbb") and evict "aaa"
    shrink_block = HPACKCodec.encode_int(80, 5, 0x20)
    assert codec.decode(shrink_block) == []
    assert codec.max_table_size == 80
    assert codec.dynamic_table == [("ccc", "333"), ("bbb", "222")]


# --- 3. HPACK Static/Dynamic Round-Trips & Never-Indexed ---


def test_10_static_and_dynamic_table_roundtrip():
    enc = HPACKCodec()
    dec = HPACKCodec()

    req1 = [
        (":method", "GET"),
        (":scheme", "https"),
        (":path", "/api/v1/items"),
        (":authority", "api.benchcraft.dev"),
        ("x-custom-trace", "trace-001"),
    ]
    wire1 = enc.encode(req1)
    assert dec.decode(wire1) == req1

    # Second request reuses dynamic table entries and should be strictly smaller
    req2 = [
        (":method", "GET"),
        (":scheme", "https"),
        (":path", "/api/v1/items"),
        (":authority", "api.benchcraft.dev"),
        ("x-custom-trace", "trace-001"),
    ]
    wire2 = enc.encode(req2)
    assert len(wire2) < len(wire1)
    assert dec.decode(wire2) == req2


def test_11_never_indexed_literal_0x10_does_not_mutate_dynamic_table():
    enc = HPACKCodec()
    dec = HPACKCodec()
    headers = [("authorization", "Bearer super-secret-token"), ("x-secret", "s3cr3t")]
    wire = enc.encode(headers, never_index={"authorization", "x-secret"})
    # First byte must have 0x10 prefix (0001xxxx)
    assert (wire[0] & 0xF0) == 0x10
    assert enc.dynamic_table == []
    assert dec.decode(wire) == headers
    assert dec.dynamic_table == []


def test_12_long_string_header_value_roundtrip_bug2():
    enc = HPACKCodec()
    dec = HPACKCodec()
    long_val = "x" * 1500  # forces multi-byte 7-bit prefix string length (1500 >= 127 + 128)
    headers = [("x-payload", long_val)]
    wire = enc.encode(headers)
    assert dec.decode(wire) == headers


# --- 4. Frame Codec & FRAME_SIZE_ERROR ---


def test_13_frame_encode_decode_roundtrip_and_size_limit():
    f = H2Frame(FRAME_DATA, FLAG_END_STREAM, 3, b"hello-h2")
    raw = encode_frame(f)
    decoded, next_off = decode_frame(raw, 0, max_frame_size=16384)
    assert decoded == f
    assert next_off == len(raw)

    with pytest.raises(H2ProtocolError) as exc:
        decode_frame(raw, 0, max_frame_size=4)
    assert exc.value.code == "FRAME_SIZE_ERROR"


# --- 5. HEADERS + CONTINUATION State Machine (Bug 5) ---


def test_14_headers_and_continuation_reassembly():
    conn = H2Connection()
    headers = [
        (":method", "POST"),
        (":path", "/submit"),
        ("x-header-a", "alpha-value"),
        ("x-header-b", "beta-value"),
    ]
    block = conn.encoder.encode(headers)
    mid = len(block) // 2

    f1 = encode_frame(H2Frame(FRAME_HEADERS, FLAG_END_STREAM, 1, block[:mid]))
    f2 = encode_frame(H2Frame(FRAME_CONTINUATION, FLAG_END_HEADERS, 1, block[mid:]))

    ev1 = conn.feed(f1)
    assert ev1 == []
    ev2 = conn.feed(f2)
    assert len(ev2) == 1
    assert ev2[0]["type"] == "headers"
    assert ev2[0]["stream_id"] == 1
    assert ev2[0]["headers"] == headers
    assert ev2[0]["end_stream"] is True


def test_15_interleaved_non_continuation_frame_raises_protocol_error_bug5():
    conn = H2Connection()
    block = conn.encoder.encode([(":method", "GET"), (":path", "/")])
    f_hdr = encode_frame(H2Frame(FRAME_HEADERS, 0, 1, block[:2]))
    f_ping = encode_frame(H2Frame(FRAME_PING, 0, 0, b"12345678"))

    conn.feed(f_hdr)
    with pytest.raises(H2ProtocolError) as exc:
        conn.feed(f_ping)
    assert exc.value.code == "PROTOCOL_ERROR"


def test_16_continuation_with_different_stream_id_raises_protocol_error_bug5():
    conn = H2Connection()
    block = conn.encoder.encode([(":method", "GET"), (":path", "/")])
    f_hdr = encode_frame(H2Frame(FRAME_HEADERS, 0, 1, block[:2]))
    f_cont_wrong = encode_frame(H2Frame(FRAME_CONTINUATION, FLAG_END_HEADERS, 3, block[2:]))

    conn.feed(f_hdr)
    with pytest.raises(H2ProtocolError) as exc:
        conn.feed(f_cont_wrong)
    assert exc.value.code == "PROTOCOL_ERROR"


# --- 6. WINDOW_UPDATE Validation (Bug 4) ---


def test_17_window_update_zero_increment_raises_protocol_error_bug4():
    conn = H2Connection()
    f_zero_conn = encode_frame(H2Frame(FRAME_WINDOW_UPDATE, 0, 0, (0).to_bytes(4, "big")))
    with pytest.raises(H2ProtocolError) as exc:
        conn.feed(f_zero_conn)
    assert exc.value.code == "PROTOCOL_ERROR"

    f_zero_stream = encode_frame(H2Frame(FRAME_WINDOW_UPDATE, 0, 1, (0).to_bytes(4, "big")))
    with pytest.raises(H2ProtocolError) as exc2:
        conn.feed(f_zero_stream)
    assert exc2.value.code == "PROTOCOL_ERROR"


def test_18_window_update_connection_overflow_raises_flow_control_error_bug4():
    conn = H2Connection(initial_window_size=65535)
    # Increment that pushes conn_window to MAX_FLOW_WINDOW + 1
    overflow_inc = MAX_FLOW_WINDOW - 65535 + 1
    f_ov = encode_frame(H2Frame(FRAME_WINDOW_UPDATE, 0, 0, overflow_inc.to_bytes(4, "big")))
    with pytest.raises(H2ProtocolError) as exc:
        conn.feed(f_ov)
    assert exc.value.code == "FLOW_CONTROL_ERROR"


def test_19_window_update_stream_overflow_and_exact_boundary_bug4():
    conn = H2Connection(initial_window_size=65535)
    # Exact boundary: 65535 + (MAX_FLOW_WINDOW - 65535) == MAX_FLOW_WINDOW -> MUST succeed
    exact_inc = MAX_FLOW_WINDOW - 65535
    f_ok = encode_frame(H2Frame(FRAME_WINDOW_UPDATE, 0, 5, exact_inc.to_bytes(4, "big")))
    events = conn.feed(f_ok)
    assert len(events) == 1
    assert events[0]["window"] == MAX_FLOW_WINDOW

    # Adding 1 more overflows stream 5 -> MUST raise FLOW_CONTROL_ERROR
    f_ov = encode_frame(H2Frame(FRAME_WINDOW_UPDATE, 0, 5, (1).to_bytes(4, "big")))
    with pytest.raises(H2ProtocolError) as exc:
        conn.feed(f_ov)
    assert exc.value.code == "FLOW_CONTROL_ERROR"


# --- 7. Zero Third-Party Imports ---


def test_20_zero_third_party_imports():
    src_path = Path(inspect.getsourcefile(h2_codec))
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    stdlib = sys.stdlib_module_names
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                assert root in stdlib, f"Third-party import disallowed: {root}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            assert root in stdlib, f"Third-party import disallowed: {root}"
