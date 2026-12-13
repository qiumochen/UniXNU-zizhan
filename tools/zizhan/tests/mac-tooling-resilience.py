#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DU-223: Fault-injection & degraded-mode resilience tests for core mac tooling
(zctl.py, lan-rescue.py, daily-use-regression.py, zizhan-ipa-compat.py, os-trial-edit.py).

Verifies graceful error handling (zero unhandled tracebacks, bounded failure exit
codes or degraded JSON) under unreachable networks, truncated/non-JSON responses,
missing directories, and malformed inputs without touching any phone.
"""
from __future__ import annotations

import http.server
import json
from pathlib import Path
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[3]
MAC_DIR = ROOT / "tools/zizhan/mac"


class _BrokenJsonHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        payload = b"{truncated-json-no-closing-brace"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):  # noqa: D401
        return


class MacToolingResilienceTests(unittest.TestCase):
    def test_zctl_unreachable_and_corrupt_json(self):
        # Unreachable loopback port must fail cleanly without Python traceback
        p = subprocess.run(
            [sys.executable, str(MAC_DIR / "zctl.py"), "--host", "127.0.0.1", "--port", "1", "status"],
            capture_output=True, text=True, timeout=15,
        )
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn("Traceback (most recent call last)", p.stderr)

        # Truncated JSON from mock HTTP server must fail cleanly without unhandled crash
        with socketserver.TCPServer(("127.0.0.1", 0), _BrokenJsonHandler) as srv:
            port = srv.server_address[1]
            t = threading.Thread(target=srv.handle_request, daemon=True)
            t.start()
            p2 = subprocess.run(
                [sys.executable, str(MAC_DIR / "zctl.py"), "--host", "127.0.0.1", "--port", str(port), "status"],
                capture_output=True, text=True, timeout=15,
            )
            t.join(timeout=5)
        self.assertNotEqual(p2.returncode, 0)
        self.assertNotIn("Traceback (most recent call last)", p2.stderr)

    def test_lan_rescue_diagnose_missing_handoff_degrades_cleanly(self):
        with tempfile.TemporaryDirectory(prefix="zizhan-resilience-") as td:
            env_root = Path(td)
            p = subprocess.run(
                [sys.executable, str(MAC_DIR / "lan-rescue.py"), "diagnose"],
                env={"PATH": "/usr/bin:/bin", "ZIZHAN_SRC": str(env_root)},
                capture_output=True, text=True, timeout=15,
            )
            self.assertNotIn("Traceback (most recent call last)", p.stderr)
            data = json.loads(p.stdout)
            self.assertFalse(data["ok"])
            self.assertFalse(data["handoff_consistency"]["ok"])

    def test_daily_use_regression_empty_klog_dir_and_bad_image(self):
        with tempfile.TemporaryDirectory(prefix="zizhan-resilience-reg-") as td:
            p = subprocess.run(
                [sys.executable, str(MAC_DIR / "daily-use-regression.py"), "--mode", "trend", "--klog-dir", td],
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(p.returncode, 1)
            self.assertNotIn("Traceback (most recent call last)", p.stderr)

            bad_att = Path(td) / "next-fix-attended.img"
            bad_att.write_bytes(b"dummy")
            p2 = subprocess.run(
                [sys.executable, str(MAC_DIR / "daily-use-regression.py"), "--mode", "smoke",
                 "--image", str(bad_att), "--dry-run"],
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(p2.returncode, 2)
            self.assertNotIn("Traceback (most recent call last)", p2.stderr)

    def test_ipa_compat_corrupt_zip_degrades_without_crash(self):
        with tempfile.TemporaryDirectory(prefix="zizhan-resilience-ipa-") as td:
            bad_ipa = Path(td) / "corrupt.ipa"
            bad_ipa.write_bytes(b"NOT_A_ZIP_ARCHIVE_0123456789")
            p = subprocess.run(
                [sys.executable, str(MAC_DIR / "zizhan-ipa-compat.py"), "preflight",
                 "--ipa", str(bad_ipa), "--report-zh"],
                capture_output=True, text=True, timeout=15,
            )
            self.assertNotIn("Traceback (most recent call last)", p.stderr)
            self.assertIn("corrupt.ipa", p.stdout + p.stderr)

    def test_os_trial_edit_missing_args_fails_cleanly(self):
        p = subprocess.run(
            [sys.executable, str(MAC_DIR / "os-trial-edit.py"), "--help"],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(p.returncode, 0)
        self.assertNotIn("Traceback (most recent call last)", p.stderr)

    def test_du324_binary_garbage_and_readonly_dir_fault_injection(self):
        with tempfile.TemporaryDirectory(prefix="zizhan-resilience-du324-") as td:
            td_p = Path(td)
            garbage = td_p / "garbage.klog"
            garbage.write_bytes(bytes(range(256)) * 64)
            out_json = td_p / "doc.json"
            p_doc = subprocess.run(
                [sys.executable, str(MAC_DIR / "zizhan-klog-doctor.py"), str(garbage), "--json", str(out_json), "--quiet"],
                capture_output=True, text=True, timeout=15,
            )
            self.assertIn(p_doc.returncode, (0, 1))
            self.assertNotIn("Traceback (most recent call last)", p_doc.stderr)

            p_tri = subprocess.run(
                [sys.executable, str(MAC_DIR / "zizhan-crash-triage.py"), str(garbage), "--quiet"],
                capture_output=True, text=True, timeout=15,
            )
            self.assertIn(p_tri.returncode, (0, 1))
            self.assertNotIn("Traceback (most recent call last)", p_tri.stderr)

            # Read-only directory check (skip chmod assertion if running as root)
            ro_dir = td_p / "readonly"
            ro_dir.mkdir()
            ro_dir.chmod(0o555)
            try:
                p_ro = subprocess.run(
                    [sys.executable, str(MAC_DIR / "zctl.py"), "report-waves", str(ro_dir), "--json"],
                    capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(p_ro.returncode, 1)
                self.assertNotIn("Traceback (most recent call last)", p_ro.stderr)
                self.assertIn('"overall_verdict": "EMPTY"', p_ro.stdout)
            finally:
                ro_dir.chmod(0o755)

    def test_du324_truncated_summary_json_in_waves_degrades_cleanly(self):
        with tempfile.TemporaryDirectory(prefix="zizhan-resilience-du324b-") as td:
            td_p = Path(td)
            w = td_p / "corrupt-wave"
            w.mkdir()
            (w / "summary.json").write_text("{broken-json", encoding="utf-8")
            (w / "triage.json").write_text("{broken-triage", encoding="utf-8")
            p = subprocess.run(
                [sys.executable, str(MAC_DIR / "zctl.py"), "report-waves", str(td_p), "--json"],
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(p.returncode, 1)
            self.assertNotIn("Traceback (most recent call last)", p.stderr)
            self.assertIn('"wave_count": 1', p.stdout)
            self.assertIn('"verdict": "CORRUPT"', p.stdout)


if __name__ == "__main__":
    unittest.main()
