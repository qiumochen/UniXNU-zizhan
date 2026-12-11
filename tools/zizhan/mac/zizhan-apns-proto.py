#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DU-657 (Experiment E2): Offline APNs Courier binary TLV protocol prototype & zero-credential TLS probe.

Implements the open RustPush-compatible APNs Courier binary framing format
(cmd: u8 + payload_len: u32be + TLV items[(field_id: u8, len: u16be, value)])
and an optional read-only zero-credential TLS handshake probe against
courier.push.apple.com:5223 (ALPN: apns-security-v3).

Never handles Apple IDs, passwords, 2FA codes, or real device activation credentials.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import socket
import ssl
import struct
import sys
from typing import Any

CMD_CONNECT = 0x07
CMD_CONNECT_ACK = 0x08
CMD_FILTER = 0x09
CMD_SEND_MESSAGE = 0x0A
CMD_SEND_MESSAGE_ACK = 0x0B
CMD_KEEP_ALIVE = 0x0C
CMD_KEEP_ALIVE_ACK = 0x0D
CMD_NOTIFICATION = 0x0E
CMD_SET_STATE = 0x14

CMD_NAMES: dict[int, str] = {
    CMD_CONNECT: "Connect",
    CMD_CONNECT_ACK: "ConnectAck",
    CMD_FILTER: "Filter",
    CMD_SEND_MESSAGE: "SendMessage",
    CMD_SEND_MESSAGE_ACK: "SendMessageAck",
    CMD_KEEP_ALIVE: "KeepAlive",
    CMD_KEEP_ALIVE_ACK: "KeepAliveAck",
    CMD_NOTIFICATION: "Notification",
    CMD_SET_STATE: "SetState",
}

MAX_FRAME_PAYLOAD = 65536


def encode_tlv_items(items: list[tuple[int, bytes]]) -> bytes:
    """Encode APNs Courier TLV items: each (field_id: u8, length: u16be, value)."""
    out = bytearray()
    for field_id, val in items:
        if not (0 <= field_id <= 0xFF):
            raise ValueError(f"field_id out of range: {field_id}")
        if not isinstance(val, (bytes, bytearray)):
            raise TypeError(f"TLV value must be bytes, got {type(val).__name__}")
        if len(val) > 0xFFFF:
            raise ValueError(f"TLV value exceeds 65535 bytes: {len(val)}")
        out += struct.pack("!BH", field_id, len(val))
        out += val
    return bytes(out)


def decode_tlv_items(payload: bytes) -> list[tuple[int, bytes]]:
    """Decode APNs Courier TLV items strictly rejecting truncated or trailing bytes."""
    items: list[tuple[int, bytes]] = []
    pos = 0
    n = len(payload)
    while pos < n:
        if pos + 3 > n:
            raise ValueError(f"truncated TLV header at offset {pos}/{n}")
        field_id, vlen = struct.unpack("!BH", payload[pos : pos + 3])
        pos += 3
        if pos + vlen > n:
            raise ValueError(f"truncated TLV value for field {field_id}: need {vlen}, have {n - pos}")
        items.append((field_id, bytes(payload[pos : pos + vlen])))
        pos += vlen
    return items


def encode_frame(cmd: int, items: list[tuple[int, bytes]]) -> bytes:
    """Encode a complete APNs Courier frame: cmd (1B) + len (4B BE) + TLV payload."""
    if not (0 <= cmd <= 0xFF):
        raise ValueError(f"cmd out of range: {cmd}")
    payload = encode_tlv_items(items)
    if len(payload) > MAX_FRAME_PAYLOAD:
        raise ValueError(f"frame payload exceeds {MAX_FRAME_PAYLOAD} bytes: {len(payload)}")
    return struct.pack("!BI", cmd, len(payload)) + payload


def decode_frame(raw: bytes) -> tuple[int, list[tuple[int, bytes]], bytes]:
    """Decode one APNs Courier frame, returning (cmd, tlv_items, remaining_bytes)."""
    if len(raw) < 5:
        raise ValueError(f"truncated frame header: {len(raw)} < 5")
    cmd, plen = struct.unpack("!BI", raw[:5])
    if plen > MAX_FRAME_PAYLOAD:
        raise ValueError(f"frame payload length exceeds cap: {plen} > {MAX_FRAME_PAYLOAD}")
    if len(raw) < 5 + plen:
        raise ValueError(f"truncated frame payload: need {plen}, have {len(raw) - 5}")
    payload = raw[5 : 5 + plen]
    items = decode_tlv_items(payload)
    return cmd, items, raw[5 + plen :]


def topic_hash(topic: str) -> bytes:
    """Compute the 20-byte SHA-1 topic hash used by APNs Filter/Notification frames."""
    if not topic or not isinstance(topic, str):
        raise ValueError("topic must be a non-empty string")
    return hashlib.sha1(topic.encode("utf-8")).digest()


def build_connect_frame(
    *,
    device_token: bytes = b"",
    state: int = 1,
    flags: int = 0x00000041,
    cert_der: bytes = b"",
    nonce: bytes = b"",
    signature: bytes = b"",
) -> bytes:
    """Build a synthetic/offline APNs Connect (0x07) frame."""
    items: list[tuple[int, bytes]] = []
    if device_token:
        items.append((1, device_token))
    items.append((2, bytes([state & 0xFF])))
    items.append((5, struct.pack("!I", flags & 0xFFFFFFFF)))
    if cert_der:
        items.append((12, cert_der))
    if nonce:
        items.append((13, nonce))
    if signature:
        items.append((14, signature))
    return encode_frame(CMD_CONNECT, items)


def parse_connect_ack(raw: bytes) -> dict[str, Any]:
    """Parse an APNs ConnectAck (0x08) frame into structured status & optional assigned token."""
    cmd, items, rem = decode_frame(raw)
    if cmd != CMD_CONNECT_ACK:
        raise ValueError(f"expected ConnectAck (0x08), got 0x{cmd:02x}")
    if rem:
        raise ValueError(f"unexpected trailing bytes after ConnectAck: {len(rem)}")
    status = None
    token = b""
    max_msg_size = None
    for fid, val in items:
        if fid == 1 and len(val) == 1:
            status = val[0]
        elif fid == 3:
            token = val
        elif fid == 4 and len(val) == 2:
            max_msg_size = struct.unpack("!H", val)[0]
    return {
        "cmd": CMD_NAMES[CMD_CONNECT_ACK],
        "status": status,
        "accepted": status == 0,
        "token_hex": token.hex(),
        "max_message_size": max_msg_size,
    }


def build_filter_frame(enabled_topics: list[str], paused_topics: list[str] | None = None, *, token: bytes = b"") -> bytes:
    """Build an APNs Filter (0x09) topic-subscription frame."""
    items: list[tuple[int, bytes]] = []
    if token:
        items.append((1, token))
    for t in enabled_topics:
        items.append((2, topic_hash(t)))
    for t in (paused_topics or []):
        items.append((3, topic_hash(t)))
    return encode_frame(CMD_FILTER, items)


def build_keepalive_frame() -> bytes:
    return encode_frame(CMD_KEEP_ALIVE, [])


def build_keepalive_ack_frame() -> bytes:
    return encode_frame(CMD_KEEP_ALIVE_ACK, [])


def build_set_state_frame(state: int, interval_s: int = 0) -> bytes:
    """Build an APNs SetState (0x14) frame (state: 1=connected/active, 2=background)."""
    items: list[tuple[int, bytes]] = [(1, bytes([state & 0xFF]))]
    if interval_s > 0:
        items.append((2, struct.pack("!I", interval_s & 0xFFFFFFFF)))
    return encode_frame(CMD_SET_STATE, items)


def build_send_message_frame(topic: str, payload: bytes, *, msg_id: bytes = b"\x00\x00\x00\x01", token: bytes = b"") -> bytes:
    """Build an offline APNs SendMessage (0x0A) frame."""
    items: list[tuple[int, bytes]] = [(1, topic_hash(topic)), (2, payload), (4, msg_id)]
    if token:
        items.insert(0, (3, token))
    return encode_frame(CMD_SEND_MESSAGE, items)


def parse_send_message_ack(raw: bytes) -> dict[str, Any]:
    """Parse an APNs SendMessageAck (0x0B) frame."""
    cmd, items, rem = decode_frame(raw)
    if cmd != CMD_SEND_MESSAGE_ACK:
        raise ValueError(f"expected SendMessageAck (0x0b), got 0x{cmd:02x}")
    if rem:
        raise ValueError(f"unexpected trailing bytes after SendMessageAck: {len(rem)}")
    msg_id = b""
    status = None
    for fid, val in items:
        if fid == 4:
            msg_id = val
        elif fid == 8 and len(val) == 1:
            status = val[0]
    return {
        "cmd": CMD_NAMES[CMD_SEND_MESSAGE_ACK],
        "message_id_hex": msg_id.hex(),
        "status": status,
        "accepted": status == 0,
    }


def parse_notification_frame(raw: bytes) -> dict[str, Any]:
    """Parse an APNs Notification (0x0E) frame into structured metadata (topic hash, message_id, payload size)."""
    cmd, items, rem = decode_frame(raw)
    if cmd != CMD_NOTIFICATION:
        raise ValueError(f"expected Notification (0x0e), got 0x{cmd:02x}")
    if rem:
        raise ValueError(f"unexpected trailing bytes after Notification: {len(rem)}")
    topic_h = b""
    msg_id = b""
    payload = b""
    for fid, val in items:
        if fid == 1:
            topic_h = val
        elif fid == 3:
            payload = val
        elif fid == 4:
            msg_id = val
    return {
        "cmd": CMD_NAMES[CMD_NOTIFICATION],
        "topic_sha1": topic_h.hex(),
        "message_id_hex": msg_id.hex(),
        "payload_bytes": len(payload),
    }


class CourierStreamDecoder:
    """Incremental byte-stream reassembler for concatenated/fragmented APNs Courier frames."""

    def __init__(self, max_buffer_bytes: int = MAX_FRAME_PAYLOAD * 2) -> None:
        self._buf = bytearray()
        self._max_buffer_bytes = max_buffer_bytes

    def feed(self, chunk: bytes) -> list[tuple[int, list[tuple[int, bytes]]]]:
        if len(self._buf) + len(chunk) > self._max_buffer_bytes:
            raise ValueError(f"stream buffer cap exceeded ({len(self._buf) + len(chunk)} > {self._max_buffer_bytes})")
        self._buf.extend(chunk)
        frames: list[tuple[int, list[tuple[int, bytes]]]] = []
        while len(self._buf) >= 5:
            cmd, plen = struct.unpack("!BI", self._buf[:5])
            if plen > MAX_FRAME_PAYLOAD:
                raise ValueError(f"stream frame payload exceeds cap: {plen} > {MAX_FRAME_PAYLOAD}")
            total = 5 + plen
            if len(self._buf) < total:
                break
            raw_frame = bytes(self._buf[:total])
            del self._buf[:total]
            fcmd, items, _ = decode_frame(raw_frame)
            frames.append((fcmd, items))
        return frames

    @property
    def buffered_bytes(self) -> int:
        return len(self._buf)


class ApnsSessionStateMachine:
    """DU-696: Pure-host offline APNs Courier bidirectional session state machine.

    Tracks IDLE -> CONNECTING -> CONNECTED transitions, subscribed topic filters,
    keep-alive counters, pending message ACKs, and received push notifications without
    touching Apple servers or real device credentials.
    """

    def __init__(self) -> None:
        self.state: str = "IDLE"
        self.device_token: bytes = b""
        self.enabled_topic_hashes: list[str] = []
        self.keepalive_sent: int = 0
        self.keepalive_acked: int = 0
        self.pending_acks: dict[str, int] = {}
        self.acked_messages: dict[str, int] = {}
        self.notifications: list[dict[str, Any]] = []
        self.decoder = CourierStreamDecoder()

    def start_connect(self, *, device_token: bytes = b"", state: int = 1) -> bytes:
        if self.state != "IDLE":
            raise ValueError(f"cannot connect from state {self.state}")
        self.state = "CONNECTING"
        return build_connect_frame(device_token=device_token, state=state)

    def send_filter(self, enabled_topics: list[str], paused_topics: list[str] | None = None) -> bytes:
        if self.state != "CONNECTED" or not self.device_token:
            raise ValueError("must be CONNECTED with a device_token before sending Filter")
        self.enabled_topic_hashes = [topic_hash(t).hex() for t in enabled_topics]
        return build_filter_frame(enabled_topics, paused_topics, token=self.device_token)

    def send_keepalive(self) -> bytes:
        if self.state != "CONNECTED":
            raise ValueError("must be CONNECTED to send KeepAlive")
        self.keepalive_sent += 1
        return build_keepalive_frame()

    def send_message(self, topic: str, payload: bytes, msg_id: bytes) -> bytes:
        if self.state != "CONNECTED" or not self.device_token:
            raise ValueError("must be CONNECTED with a device_token before SendMessage")
        self.pending_acks[msg_id.hex()] = len(payload)
        return build_send_message_frame(topic, payload, msg_id=msg_id, token=self.device_token)

    def feed_server_bytes(self, chunk: bytes) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for cmd, items in self.decoder.feed(chunk):
            raw_frame = encode_frame(cmd, items)
            if cmd == CMD_CONNECT_ACK:
                parsed = parse_connect_ack(raw_frame)
                if parsed["accepted"]:
                    self.state = "CONNECTED"
                    if parsed["token_hex"]:
                        self.device_token = bytes.fromhex(parsed["token_hex"])
                else:
                    self.state = "REJECTED"
                events.append(parsed)
            elif cmd == CMD_KEEP_ALIVE_ACK:
                self.keepalive_acked += 1
                events.append({"cmd": CMD_NAMES[CMD_KEEP_ALIVE_ACK], "acked": self.keepalive_acked})
            elif cmd == CMD_SEND_MESSAGE_ACK:
                parsed = parse_send_message_ack(raw_frame)
                mid = parsed["message_id_hex"]
                self.pending_acks.pop(mid, None)
                self.acked_messages[mid] = parsed["status"]
                events.append(parsed)
            elif cmd == CMD_NOTIFICATION:
                parsed = parse_notification_frame(raw_frame)
                self.notifications.append(parsed)
                events.append(parsed)
            else:
                events.append({"cmd": CMD_NAMES.get(cmd, f"Unknown(0x{cmd:02x})"), "fields": len(items)})
        return events


def inspect_frame_hex(hex_str: str) -> dict[str, Any]:
    raw = bytes.fromhex(hex_str.strip())
    cmd, items, rem = decode_frame(raw)
    return {
        "ok": True,
        "cmd": cmd,
        "cmd_name": CMD_NAMES.get(cmd, f"Unknown(0x{cmd:02x})"),
        "payload_bytes": len(raw) - 5 - len(rem),
        "trailing_bytes": len(rem),
        "fields": [{"field_id": fid, "len": len(val), "hex_preview": val[:32].hex()} for fid, val in items],
    }


def probe_courier_tls(
    host: str = "courier.push.apple.com",
    port: int = 5223,
    alpn: str = "apns-security-v3",
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    """Perform a read-only, zero-credential TLS handshake check against APNs courier."""
    ctx = ssl.create_default_context()
    if alpn:
        ctx.set_alpn_protocols([alpn])
    try:
        with socket.create_connection((host, port), timeout=timeout_s) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                cert = ssock.getpeercert() or {}
                subj = dict(x[0] for x in cert.get("subject", ()))
                iss = dict(x[0] for x in cert.get("issuer", ()))
                cipher = ssock.cipher()
                return {
                    "ok": True,
                    "host": host,
                    "port": port,
                    "alpn_requested": alpn or None,
                    "alpn_selected": ssock.selected_alpn_protocol(),
                    "tls_version": ssock.version(),
                    "cipher": cipher[0] if cipher else None,
                    "peer_cn": subj.get("commonName"),
                    "issuer_cn": iss.get("commonName"),
                }
    except Exception as exc:
        return {
            "ok": False,
            "host": host,
            "port": port,
            "alpn_requested": alpn or None,
            "error_type": type(exc).__name__,
            "error": str(exc),
        }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="sub", required=True)

    p_probe = sub.add_parser("probe-tls", help="Zero-credential read-only TLS check against APNs courier")
    p_probe.add_argument("--host", default="courier.push.apple.com")
    p_probe.add_argument("--port", type=int, default=5223)
    p_probe.add_argument("--alpn", default="apns-security-v3")
    p_probe.add_argument("--timeout", type=float, default=5.0)

    p_selftest = sub.add_parser("selftest-offline", help="Run offline APNs binary TLV framing round-trip check")
    p_selftest.add_argument("--topic", default="com.example.zizhan.test")

    p_inspect = sub.add_parser("inspect-frame", help="Decode a hex-encoded APNs Courier frame into structured JSON")
    p_inspect.add_argument("--hex", required=True)

    args = ap.parse_args(argv)
    if args.sub == "probe-tls":
        res = probe_courier_tls(args.host, args.port, args.alpn, args.timeout)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res["ok"] else 1
    if args.sub == "inspect-frame":
        print(json.dumps(inspect_frame_hex(args.hex), indent=2, ensure_ascii=False))
        return 0

    conn = build_connect_frame(device_token=b"\xaa" * 32, state=1)
    cmd, items, rem = decode_frame(conn)
    assert cmd == CMD_CONNECT and not rem and len(items) == 3
    filt = build_filter_frame([args.topic], token=b"\xaa" * 32)
    fcmd, fitems, frem = decode_frame(filt)
    assert fcmd == CMD_FILTER and not frem and len(fitems) == 2
    ka = build_keepalive_frame()
    kcmd, kitems, krem = decode_frame(ka)
    assert kcmd == CMD_KEEP_ALIVE and not krem and not kitems
    print(
        json.dumps(
            {
                "ok": True,
                "schema": "zizhan-apns-proto-v1",
                "connect_bytes": len(conn),
                "filter_bytes": len(filt),
                "keepalive_bytes": len(ka),
                "topic_sha1": topic_hash(args.topic).hex(),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
