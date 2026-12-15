#!/usr/bin/env python3
"""Phase 65 host-only unit tests for usb-attach, lan-rescue, install_pinned, build-m4-dualboot, and obs11-camera-grader."""
from __future__ import annotations

import hashlib
import http.server
import importlib.util
import json
import os
import plistlib
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MAC_DIR = ROOT / "tools/zizhan/mac"


def load_mod(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, MAC_DIR / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_exec(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class Phase65UsbAttachTests(unittest.TestCase):
    def test_usb1_tcp_adb_and_emulator_filtered_out(self):
        ua = load_mod("p65_usb_attach_1", "usb-attach.py")
        with tempfile.TemporaryDirectory(prefix="zizhan-p65-usb1-") as td:
            tdp = Path(td)
            adb = make_exec(
                tdp / "adb",
                "#!/bin/sh\nprintf 'List of devices attached\\n192.0.2.50:5555\\tdevice\\nemulator-5554\\tdevice\\n'\n",
            )
            a = ua.Attach(tdp, timeout=10, settle=1, clock=lambda: 0.0, pause=lambda _: None)
            self.assertEqual(a.list_android_devices([str(adb)]), [])

            adb2 = make_exec(
                tdp / "adb2",
                "#!/bin/sh\nprintf 'List of devices attached\\nb0f5da20\\tdevice\\n192.0.2.50:5555\\tdevice\\n'\n",
            )
            self.assertEqual(a.list_android_devices([str(adb2)]), ["b0f5da20"])

    def test_usb2_empty_fastboot_devices_is_no_fastboot_not_ambiguous(self):
        ua = load_mod("p65_usb_attach_2", "usb-attach.py")
        with tempfile.TemporaryDirectory(prefix="zizhan-p65-usb2-") as td:
            tdp = Path(td)
            plist = tdp / "ioreg.plist"
            plist.write_bytes(plistlib.dumps([{"idVendor": 0x18D1, "idProduct": 0xD00D, "IORegistryEntryID": 42}]))
            ioreg = make_exec(tdp / "ioreg", f"#!/bin/sh\ncat '{plist}'\n")
            fb = make_exec(tdp / "fastboot", "#!/bin/sh\nexit 0\n")
            now = [0.0]
            old_ioreg = os.environ.get("IOREG_BIN")
            old_fb = os.environ.get("FASTBOOT_BIN")
            os.environ["IOREG_BIN"] = str(ioreg)
            os.environ["FASTBOOT_BIN"] = str(fb)
            try:
                a = ua.Attach(tdp, timeout=20, settle=1, clock=lambda: now[0], pause=lambda s: now.__setitem__(0, now[0] + s))
                self.assertFalse(a.ready())
                now[0] = 2.0
                self.assertFalse(a.ready())
                self.assertEqual(a.reason, "NO_FASTBOOT")
            finally:
                if old_ioreg is None:
                    os.environ.pop("IOREG_BIN", None)
                else:
                    os.environ["IOREG_BIN"] = old_ioreg
                if old_fb is None:
                    os.environ.pop("FASTBOOT_BIN", None)
                else:
                    os.environ["FASTBOOT_BIN"] = old_fb

    def test_usb3_usb5_zero_kicks_wedged_and_pre_reboot_events_ignored(self):
        ua = load_mod("p65_usb_attach_3", "usb-attach.py")
        # Pre-reboot fastboot flash followed by reboot_dispatched and 0 post-reboot fastboot objects
        events_wedged_0kick = [
            {"seconds": 1.0, "phase": "usb", "fastboot_objects": 1},
            {"seconds": 5.0, "phase": "reboot_dispatched", "via": "lan"},
            {"seconds": 10.0, "phase": "usb", "fastboot_objects": 0},
        ]
        summary = ua.build_recovery_summary(events_wedged_0kick, "NO_FASTBOOT", True, False)
        self.assertEqual(summary["kicks"], 0)
        self.assertFalse(summary["seen_fastboot_objects"])
        self.assertTrue(summary["needs_physical_replug"])
        self.assertEqual(summary["recommended_cooldown_s"], 1080)
        hint = ua.classify_no_fastboot_hint(events_wedged_0kick, "NO_FASTBOOT", True)
        self.assertIn("0 fastboot USB objects", hint)

        # Pre-reboot fastboot flash + post-reboot fastboot at 12.0s -> dt_to_fastboot_s == 7.0
        events_ok = [
            {"seconds": 1.0, "phase": "usb", "fastboot_objects": 1},
            {"seconds": 5.0, "phase": "reboot_dispatched", "via": "lan"},
            {"seconds": 12.0, "phase": "usb", "fastboot_objects": 1},
        ]
        summary_ok = ua.build_recovery_summary(events_ok, "READY", True, True)
        self.assertEqual(summary_ok["dt_to_fastboot_s"], 7.0)
        self.assertTrue(summary_ok["seen_fastboot_objects"])

    def test_usb4_usb6_lan_no_recorded_port_and_bad_float_env(self):
        ua = load_mod("p65_usb_attach_4", "usb-attach.py")
        self.assertEqual(ua._env_float("ZIZHAN_NONEXISTENT_FLOAT_P65", 12.0), 12.0)
        os.environ["ZIZHAN_P65_BAD_FLOAT"] = "not-a-float"
        try:
            self.assertEqual(ua._env_float("ZIZHAN_P65_BAD_FLOAT", 2.0), 2.0)
        finally:
            os.environ.pop("ZIZHAN_P65_BAD_FLOAT", None)

        # LAN reboot without logs/phone-port.txt must return NO_RECORDED_RECOVERY_PORT and never call usbkick kick
        with tempfile.TemporaryDirectory(prefix="zizhan-p65-usb4-") as td:
            tdp = Path(td)
            (tdp / "logs").mkdir()
            kick_marker = tdp / "kicked"
            make_exec(tdp / "usbkick.sh", f"#!/bin/sh\ntouch '{kick_marker}'\nexit 1\n")
            plist = tdp / "ioreg.plist"
            plist.write_bytes(plistlib.dumps([]))
            ioreg = make_exec(tdp / "ioreg", f"#!/bin/sh\ncat '{plist}'\n")
            adb = make_exec(tdp / "adb", "#!/bin/sh\nprintf 'List of devices attached\\n'\n")
            fb = make_exec(tdp / "fastboot", "#!/bin/sh\nexit 0\n")
            lan = make_exec(tdp / "lan-rescue", "#!/bin/sh\nexit 0\n")
            res = subprocess.run(
                [sys.executable, str(MAC_DIR / "usb-attach.py"), "--enter", "--timeout", "15",
                 "--settle", "1", "--initial-wait", "1", "--max-kicks", "1", "--kick-interval", "1"],
                env=dict(
                    os.environ,
                    ZIZHAN_SRC=str(tdp),
                    IOREG_BIN=str(ioreg),
                    ADB_BIN=str(adb),
                    FASTBOOT_BIN=str(fb),
                    LAN_RESCUE_BIN=str(lan),
                    ZIZHAN_LAN_USBRESET_WAIT_S="0",
                ),
                capture_output=True, text=True, timeout=25,
            )
            self.assertEqual(res.returncode, 2)
            self.assertFalse(kick_marker.exists())
            logs = list((tdp / "logs").glob("usb-attach-*.json"))
            self.assertEqual(len(logs), 1)
            self.assertGreater(logs[0].stat().st_size, 0)
            ev = json.loads(logs[0].read_text(encoding="utf-8"))
            self.assertEqual(ev["reason"], "NO_RECORDED_RECOVERY_PORT")


class Phase65LanRescueTests(unittest.TestCase):
    def test_lan1_bad_status_line_and_truncated_http_error_json(self):
        lr = load_mod("p65_lan_rescue_1", "lan-rescue.py")

        # 1. Raw TCP server returning garbage -> http.client.BadStatusLine caught cleanly
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.bind(("127.0.0.1", 0))
        port_garbage = srv_sock.getsockname()[1]
        srv_sock.listen(1)

        def serve_garbage():
            try:
                conn, _ = srv_sock.accept()
                conn.recv(4096)
                conn.sendall(b"NOT_HTTP_GARBAGE\r\n")
                conn.close()
            finally:
                srv_sock.close()

        t1 = threading.Thread(target=serve_garbage, daemon=True)
        t1.start()
        code, body = lr.http_call("127.0.0.1", port_garbage, "tok", "GET", "/status", timeout=2.0)
        t1.join(timeout=2.0)
        self.assertEqual(code, 0)
        self.assertFalse(body.get("ok"))

        # 2. HTTP 500 with truncated JSON body -> no JSONDecodeError traceback
        class BadJsonHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(500)
                self.end_headers()
                self.wfile.write(b"{truncated-json")

            def log_message(self, *args):
                pass

        httpd = http.server.HTTPServer(("127.0.0.1", 0), BadJsonHandler)
        port_500 = httpd.server_address[1]
        t2 = threading.Thread(target=httpd.handle_request, daemon=True)
        t2.start()
        code2, body2 = lr.http_call("127.0.0.1", port_500, "tok", "GET", "/status", timeout=2.0)
        t2.join(timeout=2.0)
        httpd.server_close()
        self.assertEqual(code2, 500)
        self.assertEqual(body2.get("raw"), "{truncated-json")

    def test_lan2_lan4_lan5_skip_probe_dangling_symlink_and_path_hex(self):
        lr = load_mod("p65_lan_rescue_2", "lan-rescue.py")
        with tempfile.TemporaryDirectory(prefix="zizhan-p65-lan2-") as td:
            tdp = Path(td)
            logs = tdp / "logs"
            u_dir = tdp / "work/userland-22H374"
            logs.mkdir(parents=True)
            u_dir.mkdir(parents=True)
            now = time.time()

            # T-300s FAIL/NO_FASTBOOT (entered=True)
            fail_log = logs / "usb-attach-fail1111.json"
            fail_log.write_text(json.dumps({"status": "FAIL", "reason": "NO_FASTBOOT", "entered": True}), encoding="utf-8")
            os.utime(fail_log, (now - 300, now - 300))

            # T-5s read-only SKIP probe (entered=False) MUST NOT mask FAIL/NO_FASTBOOT
            skip_log = logs / "usb-attach-skip2222.json"
            skip_log.write_text(json.dumps({"status": "SKIP", "reason": "NO_FASTBOOT", "entered": False}), encoding="utf-8")
            os.utime(skip_log, (now - 5, now - 5))

            # Dangling symlink in logs/ MUST NOT crash assess_usb_cooldown
            (logs / "usb-attach-dangling.json").symlink_to(tdp / "does-not-exist.json")

            cd = lr.assess_usb_cooldown(tdp, now_ts=now)
            self.assertEqual(cd["last_usb_attach_status"], "FAIL")
            self.assertEqual(cd["last_usb_attach_reason"], "NO_FASTBOOT")
            self.assertFalse(cd["safe_for_fastboot_without_replug"])
            self.assertGreater(cd["recommended_wait_s"], 3000.0)

            # LAN-5: hex segment inside artifact path must not shadow actual SHA-256
            art_dir = tdp / "out/build-abcdef012345"
            art_dir.mkdir(parents=True)
            art = art_dir / "boot.img"
            art.write_bytes(b"hello-world")
            real_sha = hashlib.sha256(b"hello-world").hexdigest()
            (tdp / "work/CURRENT_HANDOFF.md").write_text(
                f"- `out/build-abcdef012345/boot.img` SHA-256 `{real_sha}`\n",
                encoding="utf-8",
            )
            hc = lr.verify_handoff_hashes(tdp)
            self.assertTrue(hc["ok"], hc)
            self.assertEqual(hc["checked"], 1)

    def test_lan3_recover_usb_fails_fast_on_reboot_error(self):
        class FailRebootHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"ok": True, "device": "zizhan"}).encode())

            def do_POST(self):
                if self.path == "/reboot":
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(json.dumps({"ok": False, "error": "refused"}).encode())
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({"ok": True}).encode())

            def log_message(self, *args):
                pass

        with tempfile.TemporaryDirectory(prefix="zizhan-p65-lan3-") as td:
            tdp = Path(td)
            tok = tdp / "token"
            tok.write_text("testtok\n", encoding="utf-8")
            # Put fake adb & fastboot returning empty so usb_device_visible() is False
            bin_dir = tdp / "bin"
            bin_dir.mkdir()
            make_exec(bin_dir / "adb", "#!/bin/sh\nprintf 'List of devices attached\\n'\n")
            make_exec(bin_dir / "fastboot", "#!/bin/sh\nexit 0\n")

            httpd = http.server.HTTPServer(("127.0.0.1", 0), FailRebootHandler)
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                t0 = time.monotonic()
                res = subprocess.run(
                    [sys.executable, str(MAC_DIR / "lan-rescue.py"), "recover-usb",
                     "--host", "127.0.0.1", "--port", str(port), "--token-file", str(tok)],
                    env=dict(os.environ, PATH=f"{bin_dir}:{os.environ.get('PATH', '')}", ZIZHAN_SRC=str(tdp)),
                    capture_output=True, text=True, timeout=25,
                )
                elapsed = time.monotonic() - t0
                self.assertEqual(res.returncode, 1)
                self.assertLess(elapsed, 20.0)  # ~12s usb-reset loop, NEVER 75s blind reboot wait!
                self.assertIn("/reboot failed", res.stderr)
            finally:
                httpd.shutdown()
                httpd.server_close()


class Phase65InstallPinnedTests(unittest.TestCase):
    def _make_mock_adb(self, td: Path, *, move_on_second_map: bool = False, empty_sha: bool = False) -> Path:
        backing = td / "userdata.bin"
        backing.write_bytes(b"\x00" * (8 * (1 << 20)))
        calls_file = td / "adb_calls.log"
        map_count = td / "map_count.txt"
        map_count.write_text("0", encoding="utf-8")
        helper = td / "mock_adb.py"
        helper.write_text(f"""#!{sys.executable}
import hashlib, os, shlex, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
cmd_line = args[-1]
calls = Path({str(calls_file)!r})
with calls.open("a") as fh:
    fh.write(cmd_line + "\\n")
# Parse su -c <quoted>
parts = shlex.split(cmd_line)
inner = parts[2] if len(parts) >= 3 and parts[0] == "su" and parts[1] == "-c" else cmd_line
backing = Path({str(backing)!r})
if "pinalloc map " in inner:
    mc_p = Path({str(map_count)!r})
    c = int(mc_p.read_text().strip()) + 1
    mc_p.write_text(str(c))
    if {move_on_second_map!r} and c >= 2:
        print("EXT 0 1048576 2097152 0")
        print("EXT 2097152 5242880 2097152 0")
    else:
        print("EXT 0 1048576 4194304 0")
    sys.exit(0)
if inner.startswith("mkdir -p "):
    sys.exit(0)
if inner.startswith("ls "):
    print("/data/hackios/root.img")
    sys.exit(0)
if "gzip -dc | dd of=" in inner:
    import gzip
    data = gzip.decompress(sys.stdin.buffer.read())
    seek_mib = int([tok.split("=")[1] for tok in inner.split() if tok.startswith("seek=")][0])
    with backing.open("r+b") as fh:
        fh.seek(seek_mib * (1 << 20))
        fh.write(data)
    sys.exit(0)
if "dd if=" in inner and "sha256sum" in inner:
    if {empty_sha!r}:
        sys.exit(0)
    skip_4k = int([tok.split("=")[1] for tok in inner.split() if tok.startswith("skip=")][0])
    cnt_4k = int([tok.split("=")[1] for tok in inner.split() if tok.startswith("count=")][0])
    with backing.open("rb") as fh:
        fh.seek(skip_4k * 4096)
        raw = fh.read(cnt_4k * 4096)
    print(hashlib.sha256(raw).hexdigest() + "  -")
    sys.exit(0)
sys.exit(0)
""", encoding="utf-8")
        helper.chmod(0o755)
        return helper

    def test_pin1_to_pin5_offline_validations_and_resume(self):
        ip = load_mod("p65_install_pinned", "install_pinned.py")
        # PIN-5: empty extents -> None (no IndexError)
        self.assertIsNone(ip.contiguous([], 4096))
        self.assertIsNone(ip.contiguous([(0, 1 << 20, 0, 0)], 4096))

        with tempfile.TemporaryDirectory(prefix="zizhan-p65-pin-") as td:
            tdp = Path(td)
            mib = 1 << 20
            img_data = b"A" * mib
            img_sha = hashlib.sha256(img_data).hexdigest()
            img_path = tdp / "os.cdr"
            img_path.write_bytes(img_data)

            def write_layout(win_list, img_bytes=4 * mib):
                lp = tdp / "layout.json"
                lp.write_text(json.dumps({"image_bytes": img_bytes, "windows": win_list}), encoding="utf-8")
                return lp

            adb = self._make_mock_adb(tdp)
            calls_file = tdp / "adb_calls.log"
            state_p = tdp / "state.json"

            # PIN-2: unaligned offset (4096) rejected even under python3 -O before ANY adb call
            lp_bad_off = write_layout([{"name": "OS", "image": str(img_path), "offset": 4096, "size": mib, "sha256": img_sha}])
            r = subprocess.run(
                [sys.executable, "-O", str(MAC_DIR / "install_pinned.py"), "--layout", str(lp_bad_off), "--state", str(state_p)],
                env=dict(os.environ, ADB=str(adb)), capture_output=True, text=True, timeout=15,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse(calls_file.exists())

            # PIN-2: overlapping windows rejected before ANY adb call
            lp_ov = write_layout([
                {"name": "OS", "image": str(img_path), "offset": mib, "size": mib, "sha256": img_sha},
                {"name": "Data", "image": str(img_path), "offset": mib, "size": mib, "sha256": img_sha},
            ])
            r = subprocess.run(
                [sys.executable, str(MAC_DIR / "install_pinned.py"), "--layout", str(lp_ov), "--state", str(state_p)],
                env=dict(os.environ, ADB=str(adb)), capture_output=True, text=True, timeout=15,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse(calls_file.exists())

            # PIN-1: truncated source image rejected before ANY adb call
            trunc_img = tdp / "trunc.cdr"
            trunc_img.write_bytes(b"A" * 4096)
            lp_trunc = write_layout([{"name": "OS", "image": str(trunc_img), "offset": mib, "size": mib, "sha256": img_sha}])
            r = subprocess.run(
                [sys.executable, str(MAC_DIR / "install_pinned.py"), "--layout", str(lp_trunc), "--state", str(state_p)],
                env=dict(os.environ, ADB=str(adb)), capture_output=True, text=True, timeout=15,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse(calls_file.exists())

            # PIN-3: unknown --only window rejected before ANY adb call
            lp_ok = write_layout([{"name": "OS", "image": str(img_path), "offset": mib, "size": mib, "sha256": img_sha}])
            r = subprocess.run(
                [sys.executable, str(MAC_DIR / "install_pinned.py"), "--layout", str(lp_ok), "--only", "os", "--state", str(state_p)],
                env=dict(os.environ, ADB=str(adb)), capture_output=True, text=True, timeout=15,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse(calls_file.exists())

            # PIN-4: unsafe Android path rejected before ANY adb call
            r = subprocess.run(
                [sys.executable, str(MAC_DIR / "install_pinned.py"), "--layout", str(lp_ok),
                 "--file", "/data/hackios/a';id;'", "--state", str(state_p)],
                env=dict(os.environ, ADB=str(adb)), capture_output=True, text=True, timeout=15,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse(calls_file.exists())

            # PIN-3: --resume MUST rewrite modified chunk when state['done'][key] has stale hash!
            state_p.write_text(json.dumps({"base": mib, "file_bytes": 4 * mib, "done": {"OS:0": "0" * 64}}), encoding="utf-8")
            r = subprocess.run(
                [sys.executable, str(MAC_DIR / "install_pinned.py"), "--layout", str(lp_ok),
                 "--resume", "--only", "OS", "--state", str(state_p)],
                env=dict(os.environ, ADB=str(adb)), capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            st_after = json.loads(state_p.read_text(encoding="utf-8"))
            self.assertEqual(st_after["done"]["OS:0"], img_sha)
            self.assertTrue(st_after["manifest"])

            # PIN-5: second extent fragmentation during install detected before writing manifest
            adb_move = self._make_mock_adb(tdp, move_on_second_map=True)
            state_p.unlink()
            r = subprocess.run(
                [sys.executable, str(MAC_DIR / "install_pinned.py"), "--layout", str(lp_ok), "--state", str(state_p)],
                env=dict(os.environ, ADB=str(adb_move)), capture_output=True, text=True, timeout=15,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("moved during installation", r.stderr)

            # PIN-4: empty sha256sum output raises clean SystemExit (no IndexError traceback)
            adb_empty = self._make_mock_adb(tdp, empty_sha=True)
            if state_p.exists():
                state_p.unlink()
            r = subprocess.run(
                [sys.executable, str(MAC_DIR / "install_pinned.py"), "--layout", str(lp_ok), "--state", str(state_p)],
                env=dict(os.environ, ADB=str(adb_empty)), capture_output=True, text=True, timeout=15,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertNotIn("Traceback", r.stderr)
            self.assertIn("malformed readback sha256", r.stderr)

            # Phase 81: non-dict layout JSON, non-positive --spacer-gib, missing window image,
            # and clearing state['manifest']=False before writing a dirty chunk on mid-write failure.
            lp_list = tdp / "layout_list.json"
            lp_list.write_text("[]", encoding="utf-8")
            r = subprocess.run(
                [sys.executable, str(MAC_DIR / "install_pinned.py"), "--layout", str(lp_list), "--state", str(state_p)],
                env=dict(os.environ, ADB=str(adb)), capture_output=True, text=True, timeout=15,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertNotIn("Traceback", r.stderr)
            self.assertIn("top-level JSON must be an object", r.stderr)

            r = subprocess.run(
                [sys.executable, str(MAC_DIR / "install_pinned.py"), "--layout", str(lp_ok), "--spacer-gib", "0", "--state", str(state_p)],
                env=dict(os.environ, ADB=str(adb)), capture_output=True, text=True, timeout=15,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("--spacer-gib must be positive", r.stderr)

            lp_no_img = tdp / "layout_no_img.json"
            lp_no_img.write_text(
                json.dumps({"image_bytes": 4 * mib, "windows": [{"name": "OS", "offset": mib, "size": mib, "sha256": img_sha}]}),
                encoding="utf-8",
            )
            r = subprocess.run(
                [sys.executable, str(MAC_DIR / "install_pinned.py"), "--layout", str(lp_no_img), "--state", str(state_p)],
                env=dict(os.environ, ADB=str(adb)), capture_output=True, text=True, timeout=15,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertNotIn("Traceback", r.stderr)
            self.assertIn("missing or invalid source image path", r.stderr)

            state_p.write_text(
                json.dumps({"base": mib, "file_bytes": 4 * mib, "manifest": True, "done": {"OS:0": "0" * 64}}),
                encoding="utf-8",
            )
            r = subprocess.run(
                [sys.executable, str(MAC_DIR / "install_pinned.py"), "--layout", str(lp_ok),
                 "--resume", "--only", "OS", "--state", str(state_p)],
                env=dict(os.environ, ADB=str(adb_empty)), capture_output=True, text=True, timeout=15,
            )
            self.assertNotEqual(r.returncode, 0)
            st_mid = json.loads(state_p.read_text(encoding="utf-8"))
            self.assertIs(st_mid.get("manifest"), False)


class Phase65BuildM4Tests(unittest.TestCase):
    def _make_pe(self) -> bytes:
        buf = bytearray(0x200)
        buf[0:2] = b"MZ"
        struct.pack_into("<I", buf, 0x3C, 0x80)
        buf[0x80:0x84] = b"PE\x00\x00"
        struct.pack_into("<H", buf, 0x84, 0xAA64)
        return bytes(buf)

    def _make_stock_v4(self, kbytes: bytes, rsize: int = 4096, sig_size: int = 0) -> bytes:
        hdr = bytearray(4096)
        hdr[0:8] = b"ANDROID!"
        struct.pack_into("<4I", hdr, 8, len(kbytes), rsize, 0, 1584)
        struct.pack_into("<I", hdr, 40, 4)
        struct.pack_into("<I", hdr, 1580, sig_size)
        kpad = ((len(kbytes) + 4095) // 4096 * 4096) - len(kbytes)
        rpad = ((rsize + 4095) // 4096 * 4096) - rsize
        return bytes(hdr) + kbytes + b"\x00" * kpad + b"R" * rsize + b"\x00" * rpad

    def test_m4_1_to_4_hardening(self):
        m4 = load_mod("p65_build_m4", "build-m4-dualboot.py")
        with tempfile.TemporaryDirectory(prefix="zizhan-p65-m4-") as td:
            tdp = Path(td)

            # M4-2: v4 signature_size truncation rejected
            kern = bytearray(8192)
            kern[0:2] = b"MZ"
            kern[56:60] = b"ARMd"
            sig_trunc = tdp / "sig_trunc.img"
            sig_trunc.write_bytes(self._make_stock_v4(bytes(kern), 4096, sig_size=4096))
            with self.assertRaises(ValueError):
                m4.inspect_boot_v4(sig_trunc, m4.BOOT_B_MAX_BYTES, require_kernel=True)

            # M4-1: bad menu_efi leaves ZERO partial .img in out_dir
            shell = tdp / "shell.img"
            shell.write_bytes(self._make_stock_v4(bytes(kern), 0, sig_size=0))
            bad_menu = tdp / "bad.efi"
            bad_menu.write_bytes(b"NOT_PE")
            out_r1 = tdp / "out_r1_fail"
            with self.assertRaises(ValueError):
                m4.stage_route1_recovery(shell, out_r1, bad_menu)
            self.assertFalse((out_r1 / "m4-route1-recovery-rehearsal.img").exists())

            # M4-2: sentinel at offset < 64 & truncated FDT totalsize rejected
            shim_bad = bytearray(512)
            shim_bad[56:60] = b"ARMd"
            shim_bad[16:48] = m4.SHIM_SENTINEL
            shim_p = tdp / "shim_bad.bin"
            shim_p.write_bytes(bytes(shim_bad))
            fd_p = tdp / "uefi.fd"
            fd_p.write_bytes(b"\x55" * m4.UEFI_FD_SIZE)
            dtb_ok = tdp / "ok.dtb"
            dtb_ok.write_bytes(b"\xd0\x0d\xfe\xed" + struct.pack(">I", 128) + b"\x00" * 120)
            stock_ok = tdp / "stock.img"
            stock_ok.write_bytes(self._make_stock_v4(bytes(kern), 4096))
            with self.assertRaises(ValueError):
                m4.stage_route2_inverted(shim_p, fd_p, dtb_ok, stock_ok, tdp / "out_sbad")

            shim_ok = bytearray(512)
            shim_ok[56:60] = b"ARMd"
            shim_ok[256:288] = m4.SHIM_SENTINEL
            shim_ok_p = tdp / "shim_ok.bin"
            shim_ok_p.write_bytes(bytes(shim_ok))
            dtb_trunc = tdp / "trunc.dtb"
            dtb_trunc.write_bytes(b"\xd0\x0d\xfe\xed" + struct.pack(">I", 4096) + b"\x00" * 120)
            with self.assertRaises(ValueError):
                m4.stage_route2_inverted(shim_ok_p, fd_p, dtb_trunc, stock_ok, tdp / "out_dtrunc")

            # M4-3: verify_staged_bundle rejects dual manifest, path traversal, missing menu_efi.sha256, wrong stock_boot
            menu_ok = tdp / "menu.efi"
            menu_ok.write_bytes(self._make_pe())
            out_r2 = tdp / "out_r2"
            m4.stage_route2_inverted(shim_ok_p, fd_p, dtb_ok, stock_ok, out_r2, menu_ok)

            # Wrong stock boot (different kernel bytes -> CRC mismatch)
            kern2 = bytearray(kern)
            kern2[128] ^= 0x5A
            stock_other = tdp / "stock_other.img"
            stock_other.write_bytes(self._make_stock_v4(bytes(kern2), 4096))
            with self.assertRaises(ValueError):
                m4.verify_staged_bundle(out_r2, stock_boot=stock_other, menu_efi=menu_ok)

            # Missing menu_efi in manifest when --menu-efi supplied
            mf_p = out_r2 / "m4-route2-manifest.json"
            mf = json.loads(mf_p.read_text(encoding="utf-8"))
            mf_nomenu = dict(mf)
            mf_nomenu.pop("menu_efi", None)
            mf_p.write_text(json.dumps(mf_nomenu), encoding="utf-8")
            with self.assertRaises(ValueError):
                m4.verify_staged_bundle(out_r2, stock_boot=stock_ok, menu_efi=menu_ok)

            # Path traversal in rehearsal_image.path
            mf_trav = dict(mf)
            mf_trav["rehearsal_image"] = dict(mf["rehearsal_image"], path="../stock.img")
            mf_p.write_text(json.dumps(mf_trav), encoding="utf-8")
            with self.assertRaises(ValueError):
                m4.verify_staged_bundle(out_r2)

            # Dual manifest rejected
            mf_p.write_text(json.dumps(mf), encoding="utf-8")
            (out_r2 / "m4-route1-manifest.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                m4.verify_staged_bundle(out_r2)

            # M4-4: CLI returns 1 cleanly with no Python traceback
            cli = subprocess.run(
                [sys.executable, str(MAC_DIR / "build-m4-dualboot.py"), "verify-bundle", str(tdp / "empty_dir")],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(cli.returncode, 1)
            self.assertNotIn("Traceback", cli.stderr)
            self.assertIn("ERROR:", cli.stderr)


class Phase65Obs11GraderTests(unittest.TestCase):
    BRIGHT_KLOG = (
        "IMX766 C-PHY LOCKED ife0=1 ci=0 res=2048x1536 mode=5 prof=0 settle=0x15 bd=0x4000 bus0=0x0\n"
        "ZIZHAN_CAM_STREAM: raw10_mode=2\n"
        "ZIZHAN_CAM_STREAM: OPEN PASS req_pos=1 hw_pos=1 res=2048x1536->960x720\n"
        "ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=9200 raw_rgb=220/310/240 mean10=380 luma8=128 exp=400 gain_q8=256 awb=490/435 dgain_q8=256\n"
        "ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=9300 raw_rgb=225/315/245 mean10=385 luma8=130 exp=400 gain_q8=256 awb=492/438 dgain_q8=256\n"
        "ZIZHAN_CAM_CAP: SMMU teardown disabled=1\n"
        "ZIZHAN_CAM_STREAM: CLOSED want_pos=1 hw_pos=1 frames=40 loops=40 rails_off=1\n"
    )
    DARK_KLOG = (
        "IMX766 C-PHY LOCKED ife0=1 ci=0 res=2048x1536 mode=5 prof=0 settle=0x15 bd=0x4000 bus0=0x0\n"
        "ZIZHAN_CAM_STREAM: raw10_mode=2\n"
        "ZIZHAN_CAM_STREAM: OPEN PASS req_pos=1 hw_pos=1 res=2048x1536->960x720\n"
        "ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=9200 raw_rgb=64/64/64 mean10=70 luma8=2 exp=800 gain_q8=2048 awb=490/435 dgain_q8=256\n"
        "ZIZHAN_CAM_CAP: SMMU teardown disabled=1\n"
        "ZIZHAN_CAM_STREAM: CLOSED want_pos=1 hw_pos=1 frames=40 loops=40 rails_off=1\n"
    )

    def test_obs1_to_obs5_grader_hardening(self):
        og = load_mod("p65_obs11", "obs11-camera-grader.py")

        # OBS-1: NaN / Inf / None / negative ratio MUST FAIL (never BRIGHT_PASS)
        parsed = og.parse_camera_klog(self.BRIGHT_KLOG, health_text="verdict=PASS\nCrashes: 0\n")
        for bad_shot in (
            {"luma_mean": float("nan"), "lap_var": float("nan"), "grad_l1": float("nan"), "green_over_r": float("nan")},
            {"luma_mean": 120.0, "lap_var": float("inf"), "grad_l1": 12.0},
            {"luma_mean": None, "lap_var": 100.0, "grad_l1": 12.0},
            {"luma_mean": 120.0, "lap_var": 100.0, "grad_l1": 12.0, "clipped_white_ratio": -0.2},
        ):
            res = og.grade_obs11(parsed, shot_metrics=bad_shot)
            self.assertEqual(res["verdict"], "FAIL", (bad_shot, res))
            self.assertFalse(res["obs11_ready"])

        # OBS-3: dark scene with shot analysis error MUST FAIL (not silently DARK_HARDWARE_ONLY)
        parsed_dark = og.parse_camera_klog(self.DARK_KLOG)
        res_dark_err = og.grade_obs11(parsed_dark, shot_metrics={"error": "missing image: /nope.png"})
        self.assertEqual(res_dark_err["verdict"], "FAIL")
        self.assertTrue(any("shot_analysis_error" in f for f in res_dark_err["hard_failures"]))

        # OBS-4: PASS_WITH_WARNINGS is NOT health_pass=True; max() across crash counters
        p_warn = og.parse_camera_klog(
            self.BRIGHT_KLOG,
            health_text="=== Zizhan Health Report (verdict=PASS_WITH_WARNINGS) ===\nprev_crashes=0\nCrashes: 2\n",
        )
        self.assertFalse(p_warn["health_pass"])
        self.assertEqual(p_warn["crashes"], 2)

        # OBS-5: malformed awb=../1.00 does not crash; cross-line fallback does not false-trigger
        p_mal = og.parse_camera_klog(
            "IMX766 CSIPHY0 ok\nother line fallback to OV13B10\n",
            userland_log="METAL_ISP frame#1 metal_us=5000 post=1 awb=../1.00\n",
        )
        self.assertFalse(p_mal["imx766_fallback_to_ov13b10"])
        self.assertEqual(p_mal["metal_samples"], [])
        p_same = og.parse_camera_klog("IMX766 CSIPHY0 rx_irq=0x0 -> fallback to OV13B10\n")
        self.assertTrue(p_same["imx766_fallback_to_ov13b10"])

        # OBS-2: missing explicit --health or malformed --summary returns exit 1 cleanly
        with tempfile.TemporaryDirectory(prefix="zizhan-p65-obs-") as td:
            tdp = Path(td)
            kl = tdp / "klog.txt"
            kl.write_text(self.BRIGHT_KLOG, encoding="utf-8")
            bad_sum = tdp / "bad.json"
            bad_sum.write_text("[]", encoding="utf-8")
            for extra_args in (
                ["--health", str(tdp / "missing-health.txt")],
                ["--summary", str(bad_sum)],
            ):
                r = subprocess.run(
                    [sys.executable, str(MAC_DIR / "obs11-camera-grader.py"), "--klog", str(kl), *extra_args],
                    capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(r.returncode, 1)
                self.assertNotIn("Traceback", r.stderr)


if __name__ == "__main__":
    unittest.main()
