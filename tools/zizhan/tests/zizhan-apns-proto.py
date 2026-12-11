#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/zizhan-apns-proto.py (DU-657 / Experiment E2)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import struct
import subprocess
import sys
import unittest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "tools/zizhan/mac/zizhan-apns-proto.py"

spec = importlib.util.spec_from_file_location("zizhan_apns_proto", str(SCRIPT))
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class ApnsProtoTests(unittest.TestCase):
    def test_connect_and_ack_roundtrip(self) -> None:
        tok = bytes(range(32))
        frame = mod.build_connect_frame(
            device_token=tok,
            state=1,
            flags=0x41,
            cert_der=b"\x30\x82\x01\x00",
            nonce=b"\x01\x02\x03\x04",
            signature=b"\xde\xad\xbe\xef",
        )
        cmd, items, rem = mod.decode_frame(frame)
        self.assertEqual(cmd, mod.CMD_CONNECT)
        self.assertEqual(rem, b"")
        item_map = dict(items)
        self.assertEqual(item_map[1], tok)
        self.assertEqual(item_map[2], b"\x01")
        self.assertEqual(struct.unpack("!I", item_map[5])[0], 0x41)
        self.assertEqual(item_map[12], b"\x30\x82\x01\x00")
        self.assertEqual(item_map[13], b"\x01\x02\x03\x04")
        self.assertEqual(item_map[14], b"\xde\xad\xbe\xef")

        ack = mod.encode_frame(
            mod.CMD_CONNECT_ACK,
            [(1, b"\x00"), (3, tok), (4, struct.pack("!H", 4096))],
        )
        parsed = mod.parse_connect_ack(ack)
        self.assertTrue(parsed["accepted"])
        self.assertEqual(parsed["status"], 0)
        self.assertEqual(parsed["token_hex"], tok.hex())
        self.assertEqual(parsed["max_message_size"], 4096)

    def test_filter_keepalive_and_concatenated_stream(self) -> None:
        f1 = mod.build_filter_frame(["com.apple.ess", "com.example.chat"], ["com.example.muted"], token=b"\x11" * 32)
        f2 = mod.build_keepalive_frame()
        cmd1, items1, rest = mod.decode_frame(f1 + f2)
        self.assertEqual(cmd1, mod.CMD_FILTER)
        self.assertEqual(len(items1), 4)
        self.assertEqual(items1[1], (2, mod.topic_hash("com.apple.ess")))
        self.assertEqual(items1[3], (3, mod.topic_hash("com.example.muted")))
        cmd2, items2, rest2 = mod.decode_frame(rest)
        self.assertEqual(cmd2, mod.CMD_KEEP_ALIVE)
        self.assertEqual(items2, [])
        self.assertEqual(rest2, b"")

    def test_malformed_frames_rejected(self) -> None:
        with self.assertRaises(ValueError):
            mod.decode_frame(b"\x07\x00\x00")
        with self.assertRaises(ValueError):
            mod.decode_frame(struct.pack("!BI", mod.CMD_CONNECT, mod.MAX_FRAME_PAYLOAD + 1))
        with self.assertRaises(ValueError):
            mod.decode_frame(struct.pack("!BI", mod.CMD_CONNECT, 10) + b"\x01\x00")
        with self.assertRaises(ValueError):
            mod.decode_tlv_items(b"\x01\x00\x05abc")
        with self.assertRaises(ValueError):
            mod.parse_connect_ack(mod.build_keepalive_frame())

    def test_cli_selftest_offline(self) -> None:
        r = subprocess.run(
            [sys.executable, str(SCRIPT), "selftest-offline", "--topic", "com.zizhan.demo"],
            capture_output=True, text=True, check=True, timeout=15,
        )
        doc = json.loads(r.stdout)
        self.assertTrue(doc["ok"])
        self.assertEqual(doc["schema"], "zizhan-apns-proto-v1")
        self.assertEqual(len(doc["topic_sha1"]), 40)

    def test_send_message_ack_set_state_and_notification(self) -> None:
        sm = mod.build_send_message_frame("com.example.chat", b'{"aps":{"alert":"hi"}}', msg_id=b"\x00\x00\x00\x2a", token=b"\x22" * 32)
        cmd, items, rem = mod.decode_frame(sm)
        self.assertEqual(cmd, mod.CMD_SEND_MESSAGE)
        self.assertEqual(rem, b"")
        self.assertEqual(dict(items)[4], b"\x00\x00\x00\x2a")

        ack_raw = mod.encode_frame(mod.CMD_SEND_MESSAGE_ACK, [(4, b"\x00\x00\x00\x2a"), (8, b"\x00")])
        ack = mod.parse_send_message_ack(ack_raw)
        self.assertTrue(ack["accepted"])
        self.assertEqual(ack["message_id_hex"], "0000002a")

        st_raw = mod.build_set_state_frame(2, interval_s=600)
        scmd, sitems, _ = mod.decode_frame(st_raw)
        self.assertEqual(scmd, mod.CMD_SET_STATE)
        self.assertEqual(dict(sitems)[1], b"\x02")
        self.assertEqual(struct.unpack("!I", dict(sitems)[2])[0], 600)

        ka_ack = mod.build_keepalive_ack_frame()
        kcmd, kitems, _ = mod.decode_frame(ka_ack)
        self.assertEqual(kcmd, mod.CMD_KEEP_ALIVE_ACK)
        self.assertEqual(kitems, [])

        notif_raw = mod.encode_frame(
            mod.CMD_NOTIFICATION,
            [(1, mod.topic_hash("com.example.chat")), (3, b"payload-bytes"), (4, b"\x01\x02\x03\x04")],
        )
        notif = mod.parse_notification_frame(notif_raw)
        self.assertEqual(notif["cmd"], "Notification")
        self.assertEqual(notif["payload_bytes"], 13)
        self.assertEqual(notif["message_id_hex"], "01020304")

    def test_stream_decoder_reassembles_fragmented_and_coalesced_frames(self) -> None:
        stream = (
            mod.build_connect_frame(device_token=b"\xaa" * 32, state=1)
            + mod.build_set_state_frame(1, interval_s=300)
            + mod.build_keepalive_frame()
            + mod.build_keepalive_ack_frame()
        )
        dec = mod.CourierStreamDecoder()
        got: list[int] = []
        # Feed 3 bytes at a time to exercise every header/payload split boundary
        for i in range(0, len(stream), 3):
            for cmd, _ in dec.feed(stream[i : i + 3]):
                got.append(cmd)
        self.assertEqual(got, [mod.CMD_CONNECT, mod.CMD_SET_STATE, mod.CMD_KEEP_ALIVE, mod.CMD_KEEP_ALIVE_ACK])
        self.assertEqual(dec.buffered_bytes, 0)

    def test_stream_decoder_rejects_oversized_frame_and_buffer_cap(self) -> None:
        dec = mod.CourierStreamDecoder(max_buffer_bytes=64)
        with self.assertRaises(ValueError):
            dec.feed(struct.pack("!BI", mod.CMD_CONNECT, mod.MAX_FRAME_PAYLOAD + 1))
        dec2 = mod.CourierStreamDecoder(max_buffer_bytes=16)
        with self.assertRaises(ValueError):
            dec2.feed(b"\x00" * 17)

    def test_cli_inspect_frame_hex(self) -> None:
        frame = mod.build_set_state_frame(1, interval_s=120)
        r = subprocess.run(
            [sys.executable, str(SCRIPT), "inspect-frame", "--hex", frame.hex()],
            capture_output=True, text=True, check=True, timeout=15,
        )
        doc = json.loads(r.stdout)
        self.assertTrue(doc["ok"])
        self.assertEqual(doc["cmd_name"], "SetState")
        self.assertEqual(len(doc["fields"]), 2)
        self.assertEqual(doc["trailing_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
