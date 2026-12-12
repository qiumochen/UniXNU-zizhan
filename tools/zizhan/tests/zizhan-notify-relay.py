#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/zizhan-notify-relay.py (DU-658 / Experiment E3)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "tools/zizhan/mac/zizhan-notify-relay.py"

spec = importlib.util.spec_from_file_location("zizhan_notify_relay", str(SCRIPT))
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class NotifyRelayTests(unittest.TestCase):
    def test_build_notify_url_sanitizes_and_encodes_cjk(self) -> None:
        url = mod.build_notify_url("测试\r\n标题\x07", "正文内容 ✅", notif_id="msg/01")
        self.assertTrue(url.startswith("zizhancompat://notify?"))
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(q["title"][0], "测试 标题")
        self.assertEqual(q["body"][0], "正文内容 ✅")
        self.assertEqual(q["id"][0], "msg_01")
        with self.assertRaises(ValueError):
            mod.build_notify_url("   ", "\r\n")

    def test_e2e_cli_send_and_http_relay_server(self) -> None:
        token = "unit-test-notify-relay-token-abcdef"
        received: list[str] = []

        class MockDebugd(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.headers.get("Authorization") != f"Bearer {token}":
                    self.send_response(401)
                    self.end_headers()
                    return
                if self.path.startswith("/api/status"):
                    body = b'{"ok":true,"uptime_ms":123456,"batt_soc_pct":98}\n'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                if self.headers.get("Authorization") != f"Bearer {token}":
                    self.send_response(401)
                    self.end_headers()
                    return
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                received.append(q.get("target", [""])[0])
                body = b'{"ok":true}\n'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        dbg = ThreadingHTTPServer(("127.0.0.1", 0), MockDebugd)
        dbg_port = dbg.server_address[1]
        th_dbg = threading.Thread(target=dbg.serve_forever, daemon=True)
        th_dbg.start()

        relay = mod.make_relay_server(
            "127.0.0.1",
            0,
            relay_token=token,
            device_host="127.0.0.1",
            device_port=dbg_port,
            device_token=token,
            dedupe_s=30.0,
        )
        relay_port = relay.server_address[1]
        th_relay = threading.Thread(target=relay.serve_forever, daemon=True)
        th_relay.start()

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with tempfile.TemporaryDirectory() as td:
                tok_f = Path(td) / "token"
                tok_f.write_text(token + "\n", encoding="utf-8")

                # 1. CLI dry-run + live mock send
                r_dry = subprocess.run(
                    [sys.executable, str(SCRIPT), "send", "--title", "E3", "--body", "横幅测试", "--dry-run"],
                    capture_output=True, text=True, check=True, timeout=15,
                )
                self.assertTrue(json.loads(r_dry.stdout)["dry_run"])

                r_send = subprocess.run(
                    [
                        sys.executable, str(SCRIPT), "send",
                        "--host", "127.0.0.1", "--port", str(dbg_port),
                        "--token-file", str(tok_f),
                        "--title", "Zizhan E3", "--body", "零账号风险横幅", "--id", "e3-1",
                    ],
                    capture_output=True, text=True, check=True, timeout=15,
                )
                self.assertTrue(json.loads(r_send.stdout)["ok"])
                self.assertEqual(len(received), 1)
                self.assertIn("zizhancompat://notify?", received[0])

                # 2. Relay HTTP server rejects unauthorized and forwards authorized JSON POST /notify
                bad_req = urllib.request.Request(
                    f"http://127.0.0.1:{relay_port}/notify",
                    data=b'{"title":"a","body":"b"}',
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    opener.open(bad_req, timeout=5.0)
                self.assertEqual(ctx.exception.code, 401)
                ctx.exception.close()

                good_req = urllib.request.Request(
                    f"http://127.0.0.1:{relay_port}/notify",
                    data=json.dumps({"title": "中继通知", "body": "来自宿主机 E3", "id": "relay-1"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
                    method="POST",
                )
                with opener.open(good_req, timeout=5.0) as resp:
                    self.assertEqual(resp.status, 200)
                    doc = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(doc["ok"])
                self.assertEqual(len(received), 2)
                self.assertIn("relay-1", received[1])

                # 3. Duplicate within dedupe window is suppressed cleanly without hitting device again
                dup_req = urllib.request.Request(
                    f"http://127.0.0.1:{relay_port}/notify",
                    data=json.dumps({"title": "中继通知", "body": "来自宿主机 E3", "id": "relay-1"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
                    method="POST",
                )
                with opener.open(dup_req, timeout=5.0) as resp:
                    self.assertEqual(resp.status, 200)
                    doc_dup = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(doc_dup["ok"])
                    self.assertTrue(doc_dup.get("deduplicated"))
                self.assertEqual(len(received), 2)

                # 4. CLI check-ready verifies :8089 status without sending any notification
                r_chk = subprocess.run(
                    [
                        sys.executable, str(SCRIPT), "check-ready",
                        "--host", "127.0.0.1", "--port", str(dbg_port),
                        "--token-file", str(tok_f),
                    ],
                    capture_output=True, text=True, check=True, timeout=15,
                )
                chk = json.loads(r_chk.stdout)
                self.assertTrue(chk["ok"])
                self.assertEqual(chk["uptime_ms"], 123456)
                self.assertEqual(len(received), 2)
        finally:
            relay.shutdown()
            relay.server_close()
            dbg.shutdown()
            dbg.server_close()

    def test_deduplicator_window_and_capacity(self) -> None:
        d = mod.NotificationDeduplicator(window_s=10.0, max_entries=2)
        self.assertTrue(d.allow("a", now=100.0))
        self.assertFalse(d.allow("a", now=105.0))
        self.assertTrue(d.allow("a", now=110.5))
        self.assertTrue(d.allow("b", now=111.0))
        self.assertTrue(d.allow("c", now=112.0))
        # Oldest ("a") evicted at max_entries=2
        self.assertTrue(d.allow("a", now=113.0))

    def test_du697_utf8_cjk_emoji_budget_truncation(self) -> None:
        long_title = "中继长标题验证" * 10
        long_body = "这是一段超长的中文与表情符号通知内容🎉🚀用于验证不会截断百分号编码" * 5
        url = mod.build_notify_url(long_title, long_body, notif_id="du697-live-01")
        self.assertLessEqual(len(url), mod.MAX_DEBUGD_TARGET_BYTES)
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query, strict_parsing=True)
        self.assertIn("title", qs)
        self.assertIn("body", qs)
        self.assertEqual(qs["id"], ["du697-live-01"])
        # Decoded UTF-8 must be valid prefix with zero replacement chars
        self.assertNotIn("\ufffd", qs["title"][0])
        self.assertNotIn("\ufffd", qs["body"][0])
        self.assertTrue(long_title.startswith(qs["title"][0]))
        self.assertTrue(long_body.startswith(qs["body"][0]))
        # Also test exact DU-660 live payload fits well inside 223 B
        live_url = mod.build_notify_url("Zizhan推送验证", "E3静音中文横幅直达测试", notif_id="du660-live-01")
        self.assertLessEqual(len(live_url), mod.MAX_DEBUGD_TARGET_BYTES)

    def test_du753_concurrent_dedupe_and_downstream_unreachable_502(self) -> None:
        """DU-753: 8-thread concurrent dedupe safety + unreachable device returns clean 502 without crashing relay."""
        token = "du753-concurrency-token-123456"
        # Pick an ephemeral unused port by binding then closing
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            dead_port = s.getsockname()[1]

        relay = mod.make_relay_server(
            "127.0.0.1",
            0,
            relay_token=token,
            device_host="127.0.0.1",
            device_port=dead_port,
            device_token=token,
            dedupe_s=30.0,
        )
        relay_port = relay.server_address[1]
        th = threading.Thread(target=relay.serve_forever, daemon=True)
        th.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            # 1. Downstream closed -> relay returns HTTP 502 cleanly and stays alive
            req = urllib.request.Request(
                f"http://127.0.0.1:{relay_port}/notify",
                data=json.dumps({"title": "断连测试", "body": "下游关闭🚀\x00\x1b", "id": "dead-1"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(req, timeout=5.0)
            self.assertIn(ctx.exception.code, (502, 503, 504))
            ctx.exception.close()

            # 2. Thread-safety of NotificationDeduplicator under 8 concurrent threads
            dedupe = mod.NotificationDeduplicator(window_s=60.0, max_entries=64)
            results: list[bool] = []
            lock = threading.Lock()

            def worker() -> None:
                ok = dedupe.allow("same-id-du753", now=500.0)
                with lock:
                    results.append(ok)

            threads = [threading.Thread(target=worker) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)
            self.assertEqual(sum(1 for x in results if x), 1)
        finally:
            relay.shutdown()
            relay.server_close()


if __name__ == "__main__":
    unittest.main()
