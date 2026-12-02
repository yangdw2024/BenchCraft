"""Zero-dependency HTTP/2 framing & HPACK codec (RFC 7540 / RFC 7541 compliant)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

FRAME_DATA = 0x0
FRAME_HEADERS = 0x1
FRAME_SETTINGS = 0x4
FRAME_PING = 0x6
FRAME_WINDOW_UPDATE = 0x8
FRAME_CONTINUATION = 0x9

FLAG_END_STREAM = 0x1
FLAG_END_HEADERS = 0x4

MAX_FLOW_WINDOW = (1 << 31) - 1  # 2147483647

VALID_ERROR_CODES = frozenset(
    {"PROTOCOL_ERROR", "FLOW_CONTROL_ERROR", "COMPRESSION_ERROR", "FRAME_SIZE_ERROR"}
)


class H2ProtocolError(Exception):
    """HTTP/2 or HPACK protocol violation with RFC error code."""

    def __init__(self, code: str, message: str = "") -> None:
        if code not in VALID_ERROR_CODES:
            raise ValueError(f"Unknown H2 error code: {code!r}")
        self.code = code
        self.message = message or code
        super().__init__(f"{code}: {self.message}")


@dataclass(frozen=True)
class H2Frame:
    frame_type: int
    flags: int
    stream_id: int
    payload: bytes


def encode_frame(frame: H2Frame) -> bytes:
    """Serialize an H2Frame into wire bytes (9-byte header + payload)."""
    length = len(frame.payload)
    if length >= (1 << 24):
        raise H2ProtocolError("FRAME_SIZE_ERROR", f"Payload too large: {length}")
    if frame.stream_id < 0 or frame.stream_id > 0x7FFFFFFF:
        raise H2ProtocolError("PROTOCOL_ERROR", f"Invalid stream_id: {frame.stream_id}")
    header = (
        length.to_bytes(3, "big")
        + bytes([frame.frame_type & 0xFF, frame.flags & 0xFF])
        + (frame.stream_id & 0x7FFFFFFF).to_bytes(4, "big")
    )
    return header + frame.payload


def decode_frame(
    data: bytes, offset: int = 0, max_frame_size: int = 16384
) -> tuple[H2Frame, int]:
    """Decode one H2Frame starting at offset; return (frame, next_offset)."""
    if offset + 9 > len(data):
        raise H2ProtocolError("PROTOCOL_ERROR", "Truncated 9-byte frame header")
    length = int.from_bytes(data[offset : offset + 3], "big")
    frame_type = data[offset + 3]
    flags = data[offset + 4]
    stream_id = int.from_bytes(data[offset + 5 : offset + 9], "big") & 0x7FFFFFFF
    if length > max_frame_size:
        raise H2ProtocolError(
            "FRAME_SIZE_ERROR",
            f"Frame length {length} exceeds max_frame_size {max_frame_size}",
        )
    end = offset + 9 + length
    if end > len(data):
        raise H2ProtocolError("PROTOCOL_ERROR", "Truncated frame payload")
    return H2Frame(frame_type, flags, stream_id, data[offset + 9 : end]), end


# RFC 7541 Appendix A Static Table (1-indexed, entries 1..61)
STATIC_TABLE: tuple[tuple[str, str], ...] = (
    (":authority", ""), (":method", "GET"), (":method", "POST"),
    (":path", "/"), (":path", "/index.html"), (":scheme", "http"),
    (":scheme", "https"), (":status", "200"), (":status", "204"),
    (":status", "206"), (":status", "304"), (":status", "400"),
    (":status", "404"), (":status", "500"), ("accept-charset", ""),
    ("accept-encoding", "gzip, deflate"), ("accept-language", ""), ("accept-ranges", ""),
    ("accept", ""), ("access-control-allow-origin", ""), ("age", ""),
    ("allow", ""), ("authorization", ""), ("cache-control", ""),
    ("content-disposition", ""), ("content-encoding", ""), ("content-language", ""),
    ("content-length", ""), ("content-location", ""), ("content-range", ""),
    ("content-type", ""), ("cookie", ""), ("date", ""),
    ("etag", ""), ("expect", ""), ("expires", ""),
    ("from", ""), ("host", ""), ("if-match", ""),
    ("if-modified-since", ""), ("if-none-match", ""), ("if-range", ""),
    ("if-unmodified-since", ""), ("last-modified", ""), ("link", ""),
    ("location", ""), ("max-forwards", ""), ("proxy-authenticate", ""),
    ("proxy-authorization", ""), ("range", ""), ("referer", ""),
    ("refresh", ""), ("retry-after", ""), ("server", ""),
    ("set-cookie", ""), ("strict-transport-security", ""), ("transfer-encoding", ""),
    ("user-agent", ""), ("vary", ""), ("via", ""),
    ("www-authenticate", ""),
)


class HPACKCodec:
    """RFC 7541 HPACK header encoder/decoder."""

    STATIC_TABLE = STATIC_TABLE

    def __init__(self, max_table_size: int = 4096, max_allowed_table_size: int = 4096) -> None:
        self.max_table_size: int = max_table_size
        self.max_allowed_table_size: int = max_allowed_table_size
        self.dynamic_table: list[tuple[str, str]] = []
        self.dynamic_table_size: int = 0

    @staticmethod
    def entry_size(name: str, value: str) -> int:
        # RFC 7541 §4.1: entry size is sum of octet lengths + 32 bytes fixed overhead
        return len(name.encode("utf-8")) + len(value.encode("utf-8")) + 32

    @staticmethod
    def encode_int(value: int, prefix_bits: int, first_byte_mask: int = 0) -> bytes:
        if value < 0:
            raise ValueError("HPACK integer must be non-negative")
        max_prefix = (1 << prefix_bits) - 1
        if value < max_prefix:
            return bytes([first_byte_mask | value])
        out = bytearray([first_byte_mask | max_prefix])
        value -= max_prefix
        while value >= 128:
            out.append((value & 0x7F) | 0x80)
            value >>= 7
        out.append(value)
        return bytes(out)

    @staticmethod
    def decode_int(data: bytes, offset: int, prefix_bits: int) -> tuple[int, int]:
        if offset >= len(data):
            raise H2ProtocolError("COMPRESSION_ERROR", "Truncated HPACK integer")
        max_prefix = (1 << prefix_bits) - 1
        value = data[offset] & max_prefix
        offset += 1
        if value < max_prefix:
            return value, offset
        m = 0
        while True:
            if offset >= len(data):
                raise H2ProtocolError("COMPRESSION_ERROR", "Truncated multi-byte HPACK integer")
            b = data[offset]
            offset += 1
            value += (b & 0x7F) << m
            m += 7
            if (b & 0x80) == 0:
                break
        return value, offset

    @classmethod
    def encode_string(cls, value: str) -> bytes:
        raw = value.encode("utf-8")
        return cls.encode_int(len(raw), 7, 0x00) + raw

    @classmethod
    def decode_string(cls, data: bytes, offset: int) -> tuple[str, int]:
        if offset >= len(data):
            raise H2ProtocolError("COMPRESSION_ERROR", "Truncated HPACK string")
        huffman = bool(data[offset] & 0x80)
        if huffman:
            raise H2ProtocolError("COMPRESSION_ERROR", "Huffman decoding not supported")
        length, offset = cls.decode_int(data, offset, 7)
        if offset + length > len(data):
            raise H2ProtocolError("COMPRESSION_ERROR", "Truncated HPACK string payload")
        raw = data[offset : offset + length]
        return raw.decode("utf-8"), offset + length

    def _evict_to_fit(self, limit: int) -> None:
        # RFC 7541 §4.4: newest entries are at index 0; evict oldest entries from the end (FIFO)
        while self.dynamic_table and self.dynamic_table_size > limit:
            name, value = self.dynamic_table.pop()
            self.dynamic_table_size -= self.entry_size(name, value)

    def add_dynamic(self, name: str, value: str) -> None:
        esize = self.entry_size(name, value)
        if esize > self.max_table_size:
            self.dynamic_table.clear()
            self.dynamic_table_size = 0
            return
        self._evict_to_fit(self.max_table_size - esize)
        self.dynamic_table.insert(0, (name, value))
        self.dynamic_table_size += esize

    def set_max_table_size(self, new_size: int) -> None:
        # RFC 7541 §4.2 / §6.3: new size must be <= max_allowed_table_size
        if new_size < 0 or new_size > self.max_allowed_table_size:
            raise H2ProtocolError(
                "COMPRESSION_ERROR",
                f"Dynamic table size update {new_size} exceeds allowed maximum {self.max_allowed_table_size}",
            )
        self.max_table_size = new_size
        self._evict_to_fit(self.max_table_size)

    def _lookup(self, index: int) -> tuple[str, str]:
        if index <= 0:
            raise H2ProtocolError("COMPRESSION_ERROR", f"Invalid HPACK index {index}")
        if index <= len(STATIC_TABLE):
            return STATIC_TABLE[index - 1]
        dyn_idx = index - len(STATIC_TABLE) - 1
        if dyn_idx >= len(self.dynamic_table):
            raise H2ProtocolError("COMPRESSION_ERROR", f"HPACK index out of range: {index}")
        return self.dynamic_table[dyn_idx]

    def _find_index(self, name: str, value: str) -> tuple[int, bool]:
        """Return (1-based index, exact_match) or (0, False)."""
        name_match = 0
        for idx, (k, v) in enumerate(STATIC_TABLE, start=1):
            if k == name and v == value:
                return idx, True
            if k == name and name_match == 0:
                name_match = idx
        for offset, (k, v) in enumerate(self.dynamic_table):
            idx = len(STATIC_TABLE) + 1 + offset
            if k == name and v == value:
                return idx, True
            if k == name and name_match == 0:
                name_match = idx
        return name_match, False

    def encode(
        self, headers: list[tuple[str, str]], never_index: set[str] | None = None
    ) -> bytes:
        never = never_index or set()
        out = bytearray()
        for name, value in headers:
            if name in never:
                idx, _ = self._find_index(name, value)
                out.extend(self.encode_int(idx, 4, 0x10))
                if idx == 0:
                    out.extend(self.encode_string(name))
                out.extend(self.encode_string(value))
                continue

            idx, exact = self._find_index(name, value)
            if exact:
                out.extend(self.encode_int(idx, 7, 0x80))
            else:
                out.extend(self.encode_int(idx, 6, 0x40))
                if idx == 0:
                    out.extend(self.encode_string(name))
                out.extend(self.encode_string(value))
                self.add_dynamic(name, value)
        return bytes(out)

    def decode(self, block: bytes) -> list[tuple[str, str]]:
        headers: list[tuple[str, str]] = []
        offset = 0
        while offset < len(block):
            first = block[offset]
            if first & 0x80:
                # Indexed header field (1xxxxxxx)
                idx, offset = self.decode_int(block, offset, 7)
                headers.append(self._lookup(idx))
            elif (first & 0xC0) == 0x40:
                # Literal with incremental indexing (01xxxxxx)
                idx, offset = self.decode_int(block, offset, 6)
                if idx == 0:
                    name, offset = self.decode_string(block, offset)
                else:
                    name, _ = self._lookup(idx)
                value, offset = self.decode_string(block, offset)
                self.add_dynamic(name, value)
                headers.append((name, value))
            elif (first & 0xE0) == 0x20:
                # Dynamic table size update (001xxxxx)
                new_size, offset = self.decode_int(block, offset, 5)
                self.set_max_table_size(new_size)
            elif (first & 0xF0) == 0x10 or (first & 0xF0) == 0x00:
                # Never indexed (0001xxxx) or without indexing (0000xxxx)
                idx, offset = self.decode_int(block, offset, 4)
                if idx == 0:
                    name, offset = self.decode_string(block, offset)
                else:
                    name, _ = self._lookup(idx)
                value, offset = self.decode_string(block, offset)
                headers.append((name, value))
            else:
                raise H2ProtocolError("COMPRESSION_ERROR", f"Invalid HPACK prefix byte {first:#x}")
        return headers


class H2Connection:
    """Minimal HTTP/2 connection frame state machine."""

    def __init__(
        self,
        max_frame_size: int = 16384,
        max_header_table_size: int = 4096,
        initial_window_size: int = 65535,
    ) -> None:
        self.max_frame_size: int = max_frame_size
        self.initial_window_size: int = initial_window_size
        self.conn_window: int = initial_window_size
        self.stream_windows: dict[int, int] = {}
        self.decoder = HPACKCodec(max_header_table_size, max_header_table_size)
        self.encoder = HPACKCodec(max_header_table_size, max_header_table_size)
        self.streams: dict[int, dict[str, Any]] = {}
        self._continuation_stream_id: int | None = None
        self._header_block_buf: bytearray = bytearray()
        self._header_block_end_stream: bool = False

    def _ensure_stream(self, stream_id: int) -> dict[str, Any]:
        if stream_id <= 0:
            raise H2ProtocolError("PROTOCOL_ERROR", f"Invalid stream_id {stream_id}")
        if stream_id not in self.streams:
            self.streams[stream_id] = {"headers": [], "data": bytearray(), "end_stream": False}
            self.stream_windows[stream_id] = self.initial_window_size
        return self.streams[stream_id]

    def feed(self, data: bytes) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        offset = 0
        while offset < len(data):
            frame, offset = decode_frame(data, offset, max_frame_size=self.max_frame_size)
            ev = self._handle_frame(frame)
            if ev is not None:
                events.append(ev)
        return events

    def _handle_frame(self, frame: H2Frame) -> dict[str, Any] | None:
        ft = frame.frame_type

        # RFC 7540 §6.2 / §6.10: while awaiting CONTINUATION, reject any other frame
        # type or any CONTINUATION for a different stream_id.
        if self._continuation_stream_id is not None:
            if ft != FRAME_CONTINUATION or frame.stream_id != self._continuation_stream_id:
                raise H2ProtocolError(
                    "PROTOCOL_ERROR",
                    f"Expected CONTINUATION frame on stream {self._continuation_stream_id}, "
                    f"got frame_type={ft:#x} on stream {frame.stream_id}",
                )

        if ft == FRAME_HEADERS:
            self._ensure_stream(frame.stream_id)
            self._header_block_buf = bytearray(frame.payload)
            self._header_block_end_stream = bool(frame.flags & FLAG_END_STREAM)
            if frame.flags & FLAG_END_HEADERS:
                return self._finish_header_block(frame.stream_id)
            self._continuation_stream_id = frame.stream_id
            return None

        if ft == FRAME_CONTINUATION:
            if self._continuation_stream_id is None:
                raise H2ProtocolError("PROTOCOL_ERROR", "Unexpected CONTINUATION frame")
            self._header_block_buf.extend(frame.payload)
            if frame.flags & FLAG_END_HEADERS:
                sid = self._continuation_stream_id
                self._continuation_stream_id = None
                return self._finish_header_block(sid)
            return None

        if ft == FRAME_DATA:
            st = self._ensure_stream(frame.stream_id)
            st["data"].extend(frame.payload)
            if frame.flags & FLAG_END_STREAM:
                st["end_stream"] = True
            return {
                "type": "data",
                "stream_id": frame.stream_id,
                "data": frame.payload,
                "end_stream": bool(frame.flags & FLAG_END_STREAM),
            }

        if ft == FRAME_WINDOW_UPDATE:
            if len(frame.payload) != 4:
                raise H2ProtocolError("FRAME_SIZE_ERROR", "WINDOW_UPDATE payload must be 4 bytes")
            increment = int.from_bytes(frame.payload, "big") & 0x7FFFFFFF
            # RFC 7540 §6.9: increment of 0 MUST be treated as PROTOCOL_ERROR
            if increment == 0:
                raise H2ProtocolError(
                    "PROTOCOL_ERROR", "WINDOW_UPDATE increment must not be 0"
                )
            # RFC 7540 §6.9.1: window size MUST NOT exceed 2^31 - 1 (FLOW_CONTROL_ERROR)
            if frame.stream_id == 0:
                if self.conn_window + increment > MAX_FLOW_WINDOW:
                    raise H2ProtocolError(
                        "FLOW_CONTROL_ERROR",
                        f"Connection flow control window overflow: {self.conn_window + increment}",
                    )
                self.conn_window += increment
                new_win = self.conn_window
            else:
                self._ensure_stream(frame.stream_id)
                if self.stream_windows[frame.stream_id] + increment > MAX_FLOW_WINDOW:
                    raise H2ProtocolError(
                        "FLOW_CONTROL_ERROR",
                        f"Stream {frame.stream_id} flow control window overflow: "
                        f"{self.stream_windows[frame.stream_id] + increment}",
                    )
                self.stream_windows[frame.stream_id] += increment
                new_win = self.stream_windows[frame.stream_id]
            return {
                "type": "window_update",
                "stream_id": frame.stream_id,
                "increment": increment,
                "window": new_win,
            }

        if ft == FRAME_PING:
            if frame.stream_id != 0:
                raise H2ProtocolError("PROTOCOL_ERROR", "PING must use stream_id 0")
            if len(frame.payload) != 8:
                raise H2ProtocolError("FRAME_SIZE_ERROR", "PING payload must be 8 bytes")
            return {"type": "ping", "payload": frame.payload}

        if ft == FRAME_SETTINGS:
            if frame.stream_id != 0:
                raise H2ProtocolError("PROTOCOL_ERROR", "SETTINGS must use stream_id 0")
            if len(frame.payload) % 6 != 0:
                raise H2ProtocolError("FRAME_SIZE_ERROR", "SETTINGS payload must be multiple of 6")
            return {"type": "settings"}

        return None

    def _finish_header_block(self, stream_id: int) -> dict[str, Any]:
        headers = self.decoder.decode(bytes(self._header_block_buf))
        self._header_block_buf.clear()
        st = self._ensure_stream(stream_id)
        st["headers"].extend(headers)
        if self._header_block_end_stream:
            st["end_stream"] = True
        return {
            "type": "headers",
            "stream_id": stream_id,
            "headers": headers,
            "end_stream": self._header_block_end_stream,
        }
