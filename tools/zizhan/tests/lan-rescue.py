#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/lan-rescue.py."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "tools/zizhan/mac/lan-rescue.py"


def main() -> None:
    expected_token = "unit-test-lan-rescue-token-123456"
    seen: list[tuple[str, str]] = []

    class MockRescueHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            return

        def _check_auth(self) -> bool:
            if self.headers.get("Authorization") != f"Bearer {expected_token}":
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok":false,"error":"unauthorized"}\n')
                return False
            return True

        def do_GET(self) -> None:
            if not self._check_auth():
                return
            seen.append(("GET", self.path))
            if self.path == "/status":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(
                    b'{"ok":true,"device":"zizhan","usb_state":"CONFIGURED","batt_pct":98,"uptime_s":2850}\n'
                )
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            if not self._check_auth():
                return
            seen.append(("POST", self.path))
            if self.path in ("/usb-reset", "/adb-tcp", "/reboot", "/reboot-bootloader"):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                payload = json.dumps({"ok": True, "action": self.path.lstrip("/")}).encode()
                self.wfile.write(payload + b"\n")
                return
            self.send_response(404)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), MockRescueHandler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    try:
        with tempfile.TemporaryDirectory(prefix="zizhan-lan-rescue-") as td:
            root = Path(td)
            tok_file = root / "token"
            tok_file.write_text(expected_token + "\n", encoding="utf-8")
            bad_tok = root / "bad-token"
            bad_tok.write_text("wrong-token\n", encoding="utf-8")

            # Verify ProxyHandler({}) ignores poisoned HTTP_PROXY env vars.
            env = dict(
                os.environ,
                ZIZHAN_SRC=str(root),
                HTTP_PROXY="http://127.0.0.1:9",
                http_proxy="http://127.0.0.1:9",
            )

            # 1. Valid token -> status 200
            r_ok = subprocess.run(
                [
                    "python3",
                    str(SCRIPT),
                    "status",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--token-file",
                    str(tok_file),
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr
            doc = json.loads(r_ok.stdout)
            assert doc["host"] == "127.0.0.1"
            assert doc["status"]["device"] == "zizhan"

            # 2. Wrong token -> rejected cleanly (non-zero)
            r_bad = subprocess.run(
                [
                    "python3",
                    str(SCRIPT),
                    "status",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--token-file",
                    str(bad_tok),
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_bad.returncode == 1, r_bad.stdout + r_bad.stderr

            # 3. POST /usb-reset and /reboot-bootloader
            for action in ("usb-reset", "reboot-bootloader"):
                r_act = subprocess.run(
                    [
                        "python3",
                        str(SCRIPT),
                        action,
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--token-file",
                        str(tok_file),
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                assert r_act.returncode == 0, r_act.stdout + r_act.stderr
                adoc = json.loads(r_act.stdout)
                assert adoc["http"] == 200 and adoc["response"]["ok"] is True

            assert ("POST", "/usb-reset") in seen
            assert ("POST", "/reboot-bootloader") in seen

            # 4. audit-rollback fails on empty ZIZHAN_SRC and passes once all protected anchors exist
            r_audit_fail = subprocess.run(
                ["python3", str(SCRIPT), "audit-rollback"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_audit_fail.returncode == 1, r_audit_fail.stdout + r_audit_fail.stderr
            fdoc = json.loads(r_audit_fail.stdout)
            assert fdoc["ok"] is False

            for rel in (
                "UniXNU-zizhan",
                "uefi-zizhan",
                "out/video-8",
                "work/m3-standalone-1129",
                "work/m3-hardened-build-1201",
                "backup",
                "work/userland-22H374/prepared",
            ):
                d = root / rel
                d.mkdir(parents=True, exist_ok=True)
                (d / ".keep").write_text("ok\n", encoding="utf-8")
            (root / "work/CURRENT_HANDOFF.md").write_text("# handoff\n", encoding="utf-8")

            r_audit_ok = subprocess.run(
                ["python3", str(SCRIPT), "audit-rollback"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_audit_ok.returncode == 0, r_audit_ok.stdout + r_audit_ok.stderr
            odoc = json.loads(r_audit_ok.stdout)
            assert odoc["ok"] is True
            assert len(odoc["host_anchors"]) == 8

            # 5. Removing any single sealed anchor must make audit-rollback fail deterministically
            import shutil
            shutil.rmtree(root / "out/video-8")
            r_audit_missing = subprocess.run(
                ["python3", str(SCRIPT), "audit-rollback"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_audit_missing.returncode == 1, r_audit_missing.stdout + r_audit_missing.stderr
            mdoc = json.loads(r_audit_missing.stdout)
            assert mdoc["ok"] is False
            bad = [a for a in mdoc["host_anchors"] if not a["ok"]]
            assert any("video-8" in str(a.get("path", "")) or "video-8" in str(a.get("name", "")) for a in bad), bad

            # 6. DU-202 & DU-198: handoff SHA-256 consistency check + offline diagnose
            import hashlib
            (root / "out/video-8").mkdir(parents=True, exist_ok=True)
            img_p = root / "out/video-8/pong-xnu-initial.img"
            img_p.write_bytes(b"zizhan-demo-image-payload")
            good_sha = hashlib.sha256(b"zizhan-demo-image-payload").hexdigest()
            (root / "work/CURRENT_HANDOFF.md").write_text(
                f"- Active image: `out/video-8/pong-xnu-initial.img` SHA-256 `{good_sha[:16]}`\n",
                encoding="utf-8",
            )
            r_diag = subprocess.run(
                ["python3", str(SCRIPT), "diagnose"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_diag.returncode == 0, r_diag.stdout + r_diag.stderr
            ddoc = json.loads(r_diag.stdout)
            assert ddoc["ok"] is True
            assert ddoc["handoff_consistency"]["checked"] == 1
            assert len(ddoc["usb_fastboot_recovery_steps"]) >= 3

            # DU-287: Read-only host preflight verifies disk, python3, sealed anchors & handoff hashes
            r_pf = subprocess.run(
                ["python3", str(SCRIPT), "preflight-host"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_pf.returncode == 0, r_pf.stdout + r_pf.stderr
            pfdoc = json.loads(r_pf.stdout)
            assert pfdoc["schema"] == "zizhan-host-preflight-v1"
            assert pfdoc["ok"] is True and pfdoc["disk_ok"] is True
            assert pfdoc["tools"]["python3"] is True
            assert pfdoc["handoff_consistency"]["checked"] == 1
            assert pfdoc["usb_cooldown"]["safe_for_fastboot_without_replug"] is True

            # DU-364/DU-365: Recent heavy ADB preflight.json + recent NO_FASTBOOT advise cooldown
            (root / "work/userland-22H374").mkdir(parents=True, exist_ok=True)
            (root / "work/userland-22H374/fix-test.preflight.json").write_text("{}", encoding="utf-8")
            (root / "logs").mkdir(parents=True, exist_ok=True)
            (root / "logs/usb-attach-test.json").write_text(
                json.dumps({"status": "FAIL", "reason": "NO_FASTBOOT"}), encoding="utf-8"
            )
            r_cd = subprocess.run(
                ["python3", str(SCRIPT), "preflight-host"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_cd.returncode == 0, r_cd.stdout + r_cd.stderr
            cddoc = json.loads(r_cd.stdout)
            assert cddoc["usb_cooldown"]["safe_for_fastboot_without_replug"] is False
            assert cddoc["usb_cooldown"]["recommended_wait_s"] > 1000.0
            assert len(cddoc["usb_cooldown"]["reasons"]) == 2

            # DU-431: Heavy ADB older than 40m (2500s) STILL unsafe if inside the SAME Android boot
            # (i.e. more recent than last usb-attach OR within --android-uptime), and cleared by reboot marker
            import time
            now_s = time.time()
            pf_f = root / "work/userland-22H374/fix-test.preflight.json"
            ua_f = root / "logs/usb-attach-test.json"
            ua_f.write_text(json.dumps({"status": "PASS", "reason": "READY"}), encoding="utf-8")
            os.utime(ua_f, (now_s - 4200, now_s - 4200))
            os.utime(pf_f, (now_s - 2500, now_s - 2500))
            r_same = subprocess.run(
                ["python3", str(SCRIPT), "preflight-host", "--android-uptime", "3700"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_same.returncode == 0, r_same.stdout + r_same.stderr
            sdoc = json.loads(r_same.stdout)
            assert sdoc["usb_cooldown"]["same_boot_heavy_adb"] is True, sdoc["usb_cooldown"]
            assert sdoc["usb_cooldown"]["safe_for_fastboot_without_replug"] is False, sdoc["usb_cooldown"]
            assert sdoc["usb_cooldown"]["recommended_action"] == "reboot_android_and_cooldown"
            assert any("heavy_adb_in_same_android_boot" in x for x in sdoc["usb_cooldown"]["reasons"])

            # DU-551: Clean Android reboot with short uptime (1200s < 2400s) clears same_boot_heavy_adb
            # but STILL advises waiting until >=40m quiet Android residence (n8epji3i failed at 474s)
            r_short = subprocess.run(
                ["python3", str(SCRIPT), "preflight-host", "--android-uptime", "1200"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_short.returncode == 0, r_short.stdout + r_short.stderr
            shdoc = json.loads(r_short.stdout)
            assert shdoc["usb_cooldown"]["same_boot_heavy_adb"] is False, shdoc["usb_cooldown"]
            assert shdoc["usb_cooldown"]["safe_for_fastboot_without_replug"] is False, shdoc["usb_cooldown"]
            assert shdoc["usb_cooldown"]["recommended_action"] == "wait"
            assert any("short_android_uptime" in x for x in shdoc["usb_cooldown"]["reasons"])

            # Clean Android reboot with >=40m quiet uptime (2450s < heavy ADB age 2500s) is ready
            r_clean = subprocess.run(
                ["python3", str(SCRIPT), "preflight-host", "--android-uptime", "2450"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_clean.returncode == 0, r_clean.stdout + r_clean.stderr
            cldoc = json.loads(r_clean.stdout)
            assert cldoc["usb_cooldown"]["same_boot_heavy_adb"] is False, cldoc["usb_cooldown"]
            assert cldoc["usb_cooldown"]["safe_for_fastboot_without_replug"] is True, cldoc["usb_cooldown"]
            assert cldoc["usb_cooldown"]["recommended_action"] == "ready"

            # DU-551: 0-byte in-flight usb-attach log must NOT mask a prior FAIL/NO_FASTBOOT log (<3600s)
            ua_fail = root / "logs/usb-attach-prior-fail.json"
            ua_fail.write_text(json.dumps({"status": "FAIL", "reason": "NO_FASTBOOT"}), encoding="utf-8")
            os.utime(ua_fail, (now_s - 1500, now_s - 1500))
            ua_empty = root / "logs/usb-attach-inflight-empty.json"
            ua_empty.write_bytes(b"")
            os.utime(ua_empty, (now_s - 1, now_s - 1))
            r_mask = subprocess.run(
                ["python3", str(SCRIPT), "preflight-host"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_mask.returncode == 0, r_mask.stdout + r_mask.stderr
            mdoc = json.loads(r_mask.stdout)
            assert mdoc["usb_cooldown"]["last_usb_attach_reason"] == "NO_FASTBOOT", mdoc["usb_cooldown"]
            assert mdoc["usb_cooldown"]["safe_for_fastboot_without_replug"] is False
            assert mdoc["usb_cooldown"]["recommended_wait_s"] > 1800.0
            ua_fail.unlink()
            ua_empty.unlink()

            # Offline (without --android-uptime): reboot marker newer than heavy ADB also clears same_boot_heavy_adb
            rb_m = root / "work/.zizhan-last-android-reboot"
            rb_m.write_text(f"{int(now_s - 2000)}\n", encoding="utf-8")
            os.utime(rb_m, (now_s - 2000, now_s - 2000))
            r_mk = subprocess.run(
                ["python3", str(SCRIPT), "preflight-host"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_mk.returncode == 0, r_mk.stdout + r_mk.stderr
            mkdoc = json.loads(r_mk.stdout)
            assert mkdoc["usb_cooldown"]["same_boot_heavy_adb"] is False, mkdoc["usb_cooldown"]
            assert mkdoc["usb_cooldown"]["safe_for_fastboot_without_replug"] is True, mkdoc["usb_cooldown"]

            # DU-538: --check-wired-adb gates safe_for_fastboot_without_replug when wired USB ADB is absent
            fake_adb = root / "fake-adb"
            fake_adb.write_text("#!/bin/sh\necho 'List of devices attached'\necho '192.0.2.99:5555\tdevice'\n", encoding="utf-8")
            fake_adb.chmod(0o755)
            r_no_wired = subprocess.run(
                ["python3", str(SCRIPT), "preflight-host", "--check-wired-adb"],
                env=dict(env, ADB_BIN=str(fake_adb)),
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_no_wired.returncode == 0, r_no_wired.stdout + r_no_wired.stderr
            nwdoc = json.loads(r_no_wired.stdout)
            assert nwdoc["wired_adb"] == {"checked": True, "present": False, "count": 0}, nwdoc["wired_adb"]
            assert nwdoc["usb_cooldown"]["wired_adb_present"] is False
            assert nwdoc["usb_cooldown"]["safe_for_fastboot_without_replug"] is False
            assert nwdoc["usb_cooldown"]["recommended_action"] == "check_wired_usb_or_replug"
            assert any("wired_usb_adb_absent" in x for x in nwdoc["usb_cooldown"]["reasons"])

            fake_adb.write_text("#!/bin/sh\necho 'List of devices attached'\necho 'zizhan01\tdevice'\n", encoding="utf-8")
            r_wired = subprocess.run(
                ["python3", str(SCRIPT), "preflight-host", "--check-wired-adb"],
                env=dict(env, ADB_BIN=str(fake_adb)),
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_wired.returncode == 0, r_wired.stdout + r_wired.stderr
            wdoc = json.loads(r_wired.stdout)
            assert wdoc["wired_adb"] == {"checked": True, "present": True, "count": 1}, wdoc["wired_adb"]
            assert wdoc["usb_cooldown"]["wired_adb_present"] is True
            assert wdoc["usb_cooldown"]["safe_for_fastboot_without_replug"] is True
            assert wdoc["usb_cooldown"]["recommended_action"] == "ready"

            # Tampered SHA-256 in CURRENT_HANDOFF.md must fail audit-rollback
            (root / "work/CURRENT_HANDOFF.md").write_text(
                "- Active image: `out/video-8/pong-xnu-initial.img` SHA-256 `deadbeefcafe1234`\n",
                encoding="utf-8",
            )
            r_tamper = subprocess.run(
                ["python3", str(SCRIPT), "audit-rollback"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_tamper.returncode == 1, r_tamper.stdout + r_tamper.stderr
            tdoc = json.loads(r_tamper.stdout)
            assert tdoc["ok"] is False
            assert tdoc["handoff_consistency"]["ok"] is False
            assert len(tdoc["handoff_consistency"]["mismatches"]) == 1

            # 6. Cold-ARP subnet fallback probe (TCP pre-filter + HTTP /status + cache write)
            cache_f = root / "work/.zizhan-lan-rescue-ip"
            if cache_f.exists():
                cache_f.unlink()
            fallback_env = dict(
                env,
                ZIZHAN_LAN_SUBNET_SCAN="1",
                ZIZHAN_LAN_FALLBACK_HOSTS="127.0.0.1",
            )
            r_fb = subprocess.run(
                [
                    "python3",
                    str(SCRIPT),
                    "status",
                    "--port",
                    str(port),
                    "--token-file",
                    str(tok_file),
                ],
                env=fallback_env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_fb.returncode == 0, r_fb.stdout + r_fb.stderr
            fb_doc = json.loads(r_fb.stdout)
            assert fb_doc["host"] == "127.0.0.1"
            assert cache_f.is_file() and cache_f.read_text(encoding="utf-8").strip() == "127.0.0.1"

            # 7. DU-641: preflight-host --auto-uptime resolves status.uptime_s & falls back gracefully when offline
            (root / "work/CURRENT_HANDOFF.md").write_text(
                f"- Active image: `out/video-8/pong-xnu-initial.img` SHA-256 `{good_sha[:16]}`\n",
                encoding="utf-8",
            )
            r_au_ok = subprocess.run(
                [
                    "python3",
                    str(SCRIPT),
                    "preflight-host",
                    "--auto-uptime",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--token-file",
                    str(tok_file),
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_au_ok.returncode == 0, r_au_ok.stdout + r_au_ok.stderr
            au_doc = json.loads(r_au_ok.stdout)
            assert au_doc["auto_uptime"]["requested"] is True
            assert au_doc["auto_uptime"]["resolved"] is True
            assert au_doc["auto_uptime"]["uptime_s"] == 2850.0
            assert "127.0.0.1" not in r_au_ok.stdout

            r_au_off = subprocess.run(
                [
                    "python3",
                    str(SCRIPT),
                    "preflight-host",
                    "--auto-uptime",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "1",
                    "--token-file",
                    str(tok_file),
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert r_au_off.returncode == 0, r_au_off.stdout + r_au_off.stderr
            au_off = json.loads(r_au_off.stdout)
            assert au_off["auto_uptime"]["requested"] is True
            assert au_off["auto_uptime"]["resolved"] is False
            assert au_off["auto_uptime"]["uptime_s"] is None

            # 8. Phase 68: IOAccessoryManager (IOPort Port-USB-C@5/@6) parser & false-dwc3-disconnect detection
            import importlib.util
            import plistlib

            spec = importlib.util.spec_from_file_location("lan_rescue_p68", SCRIPT)
            assert spec is not None and spec.loader is not None
            lr_mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(lr_mod)

            sample_plist = plistlib.dumps(
                [
                    {
                        "PortDescription": "Port-SD Card@1",
                        "PortTypeDescription": "SD Card",
                        "PortNumber": 1,
                        "ConnectionActive": False,
                        "ConnectionCount": 0,
                    },
                    {
                        "PortDescription": "Port-USB-C@1",
                        "PortTypeDescription": "USB-C",
                        "IOClass": "AppleHPMInterfaceType10",
                        "CFBundleIdentifier": "com.apple.driver.AppleHPM",
                        "PortNumber": 1,
                        "BuiltIn": True,
                        "ConnectionActive": False,
                        "ConnectionCount": 0,
                        "Plug Event Count": 1,
                        "Overcurrent Count": 0,
                        "TransportsActive": [],
                        "TransportsSupported": ["CC", "USB2", "USB3"],
                    },
                    {
                        "PortDescription": "Port-USB-C@5",
                        "PortTypeDescription": "USB-C",
                        "IOClass": "IOPort",
                        "CFBundleIdentifier": "com.apple.iokit.IOAccessoryManager",
                        "PortNumber": 5,
                        "BuiltIn": True,
                        "ConnectionActive": False,
                        "ConnectionCount": 346,
                        "TransportsActive": [],
                        "TransportsSupported": ["USB2", "USB3"],
                    },
                    {
                        "PortDescription": "Port-USB-C@6",
                        "PortTypeDescription": "USB-C",
                        "IOClass": "IOPort",
                        "CFBundleIdentifier": "com.apple.iokit.IOAccessoryManager",
                        "PortNumber": 6,
                        "BuiltIn": True,
                        "ConnectionActive": True,
                        "ConnectionCount": 1076,
                        "TransportsActive": ["USB2"],
                        "TransportsSupported": ["USB2", "USB3"],
                    },
                ]
            )
            parsed_ioacc = lr_mod.parse_ioaccessory_usbc_ports(sample_plist)
            assert parsed_ioacc["available"] is True, parsed_ioacc
            assert len(parsed_ioacc["ports"]) == 3
            assert len(parsed_ioacc["front_usbc_ports"]) == 2
            assert parsed_ioacc["front_usbc_connected"] is True
            assert parsed_ioacc["front_usbc_active_ports"] == ["Port-USB-C@6"]
            assert parsed_ioacc["any_usbc_connected"] is True

            # Malformed/empty plist degrades cleanly without crashing
            bad_ioacc = lr_mod.parse_ioaccessory_usbc_ports(b"not-a-plist")
            assert bad_ioacc["available"] is False and "invalid_ioreg_plist" in bad_ioacc["error"]
            empty_ioacc = lr_mod.parse_ioaccessory_usbc_ports(b"")
            assert empty_ioacc["available"] is False and empty_ioacc["error"] == "empty_ioreg_plist"

            # offline_diagnose & preflight_host expose ioaccessory_usbc and flag suspected dwc3 false disconnect
            diag_doc = lr_mod.offline_diagnose(root, ioaccessory_probe=parsed_ioacc)
            assert diag_doc["ok"] is True
            assert diag_doc["ioaccessory_usbc"]["front_usbc_connected"] is True
            assert any("IOAccessoryManager" in s for s in diag_doc["usb_fastboot_recovery_steps"])

            orig_probe_adb = lr_mod.probe_wired_adb_devices
            try:
                lr_mod.probe_wired_adb_devices = lambda *a, **kw: []
                pf_dwc3 = lr_mod.preflight_host(
                    root,
                    android_uptime_s=2600.0,
                    check_wired_adb=True,
                    ioaccessory_probe=parsed_ioacc,
                )
                assert pf_dwc3["ok"] is True
                assert pf_dwc3["wired_adb"] == {"checked": True, "present": False, "count": 0}
                assert pf_dwc3["ioaccessory_usbc"]["suspected_dwc3_false_disconnect"] is True
                assert "ioaccessory_front_usbc_connected(Port-USB-C@6)_but_wired_adb_absent" in pf_dwc3["ioaccessory_usbc"]["recovery_hint"]
                assert pf_dwc3["usb_cooldown"]["recommended_action"] == "check_wired_usb_or_replug"
            finally:
                lr_mod.probe_wired_adb_devices = orig_probe_adb

            # Phase 74: recover-usb --force bypasses already_visible, calls /usb-reset + /reboot, and refreshes marker
            seen.clear()
            marker_p = root / "work/.zizhan-last-android-reboot"
            if marker_p.exists():
                marker_p.unlink()
            r_force = subprocess.run(
                [
                    "python3",
                    str(SCRIPT),
                    "recover-usb",
                    "--force",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--token-file",
                    str(tok_file),
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
            )
            assert r_force.returncode == 0, r_force.stdout + r_force.stderr
            assert ("POST", "/usb-reset") in seen and ("POST", "/reboot") in seen, seen
            assert "forced_usb_reset_and_reboot" in r_force.stdout, r_force.stdout
            assert marker_p.is_file() and int(marker_p.read_text(encoding="utf-8").strip()) > 0

            # Phase 80: >=2 consecutive NO_FASTBOOT physical replug gate (never auto-clears on age alone)
            p80_root = root / "phase80-replug-gate"
            (p80_root / "logs").mkdir(parents=True, exist_ok=True)
            (p80_root / "work").mkdir(parents=True, exist_ok=True)
            t0 = 1800000000.0

            def _make_ioacc(c5: int, c6: int, active_port: str = "Port-USB-C@6") -> dict:
                return {
                    "available": True,
                    "front_usbc_connected": True,
                    "front_usbc_active_ports": [active_port],
                    "front_usbc_ports": [
                        {"port": "Port-USB-C@5", "connection_active": active_port == "Port-USB-C@5", "connection_count": c5},
                        {"port": "Port-USB-C@6", "connection_active": active_port == "Port-USB-C@6", "connection_count": c6},
                    ],
                }

            # Case A: 2 consecutive NO_FASTBOOT (>2h old) with pre-entry baseline 1210 and live 1212 (+2 soft ABL return) -> STILL blocked!
            ua_pass_old = p80_root / "logs/usb-attach-01-pass.json"
            ua_nf1 = p80_root / "logs/usb-attach-02-nf1.json"
            ua_nf2 = p80_root / "logs/usb-attach-03-nf2.json"
            ua_pass_old.write_text(json.dumps({"status": "PASS", "reason": "READY", "entered": True}), encoding="utf-8")
            ua_nf1.write_text(
                json.dumps(
                    {
                        "status": "FAIL",
                        "reason": "NO_FASTBOOT",
                        "entered": True,
                        "cooldown_advisory": {
                            "front_usbc_active_ports": ["Port-USB-C@6"],
                            "front_usbc_connection_counts": {"Port-USB-C@5": 346, "Port-USB-C@6": 1205},
                        },
                    }
                ),
                encoding="utf-8",
            )
            ua_nf2.write_text(
                json.dumps(
                    {
                        "status": "FAIL",
                        "reason": "NO_FASTBOOT",
                        "entered": True,
                        "cooldown_advisory": {
                            "front_usbc_active_ports": ["Port-USB-C@6"],
                            "front_usbc_connection_counts": {"Port-USB-C@5": 346, "Port-USB-C@6": 1210},
                        },
                    }
                ),
                encoding="utf-8",
            )
            os.utime(ua_pass_old, (t0 - 15000, t0 - 15000))
            os.utime(ua_nf1, (t0 - 11200, t0 - 11200))
            os.utime(ua_nf2, (t0 - 7500, t0 - 7500))

            cd_stuck = lr_mod.assess_usb_cooldown(
                p80_root,
                now_ts=t0,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_ioacc(346, 1212),
            )
            assert cd_stuck["consecutive_no_fastboot_count"] == 2, cd_stuck
            assert cd_stuck["safe_for_fastboot_without_replug"] is False, cd_stuck
            assert cd_stuck["recommended_action"] == "physical_replug_required", cd_stuck
            assert cd_stuck["physical_replug_required"] is True, cd_stuck
            assert cd_stuck["front_usbc_baseline_source"] == "pre_entry", cd_stuck
            assert cd_stuck["front_usbc_connection_delta"] == 2, cd_stuck
            assert any("consecutive_no_fastboot_needs_physical_replug" in r for r in cd_stuck["reasons"]), cd_stuck

            # Pre-entry baseline +4 jump (1210 -> 1214) evidences physical replug beyond +2 soft overhead -> ready
            cd_pre_jump = lr_mod.assess_usb_cooldown(
                p80_root,
                now_ts=t0,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_ioacc(346, 1214),
            )
            assert cd_pre_jump["safe_for_fastboot_without_replug"] is True, cd_pre_jump
            assert cd_pre_jump["recommended_action"] == "ready", cd_pre_jump
            assert cd_pre_jump["physical_replug_evidenced"] is True, cd_pre_jump
            assert "ioaccessory_connection_count_jump" in cd_pre_jump["physical_replug_evidence_source"], cd_pre_jump

            # Software reboot after 2nd NO_FASTBOOT raises required delta by +3 so --force recover-usb cannot spoof replug
            rb_after = p80_root / "work/.zizhan-last-android-reboot"
            rb_after.write_text(f"{int(t0 - 6500)}\n", encoding="utf-8")
            os.utime(rb_after, (t0 - 6500, t0 - 6500))
            cd_soft_rb = lr_mod.assess_usb_cooldown(
                p80_root,
                now_ts=t0,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_ioacc(346, 1215),
            )
            assert cd_soft_rb["safe_for_fastboot_without_replug"] is False, cd_soft_rb
            assert cd_soft_rb["recommended_action"] == "physical_replug_required", cd_soft_rb
            rb_after.unlink()

            # Front USB-C port swap (Port-USB-C@6 -> Port-USB-C@5, 346 -> 347) evidences physical replug immediately
            cd_swap = lr_mod.assess_usb_cooldown(
                p80_root,
                now_ts=t0,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_ioacc(347, 1212, active_port="Port-USB-C@5"),
            )
            assert cd_swap["safe_for_fastboot_without_replug"] is True, cd_swap
            assert cd_swap["physical_replug_evidence_source"] == "ioaccessory_front_port_swap", cd_swap

            # Case B: Post-run baseline (`post_front_usbc_connection_counts`) requires delta >= +2
            ua_nf2.write_text(
                json.dumps(
                    {
                        "status": "FAIL",
                        "reason": "NO_FASTBOOT",
                        "entered": True,
                        "post_front_usbc_connection_counts": {"Port-USB-C@5": 346, "Port-USB-C@6": 1212},
                        "post_front_usbc_active_ports": ["Port-USB-C@6"],
                    }
                ),
                encoding="utf-8",
            )
            os.utime(ua_nf2, (t0 - 7500, t0 - 7500))
            cd_post_d1 = lr_mod.assess_usb_cooldown(
                p80_root,
                now_ts=t0,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_ioacc(346, 1213),
            )
            assert cd_post_d1["safe_for_fastboot_without_replug"] is False, cd_post_d1
            assert cd_post_d1["recommended_action"] == "physical_replug_required", cd_post_d1
            assert cd_post_d1["front_usbc_baseline_source"] == "post_run", cd_post_d1
            cd_post_d2 = lr_mod.assess_usb_cooldown(
                p80_root,
                now_ts=t0,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_ioacc(346, 1214),
            )
            assert cd_post_d2["safe_for_fastboot_without_replug"] is True, cd_post_d2
            assert cd_post_d2["recommended_action"] == "ready", cd_post_d2

            # Phase 84 Case B2: Post-run baseline captured while STILL disconnected in ABL (`post_front_usbc_connected=False`)
            # MUST account for the subsequent +2 ABL auto-return Android re-enumeration (so 1210->1212 stays blocked,
            # while +4 physical replug 1210->1214 or port swap Port-USB-C@6->@5 clears cleanly).
            ua_nf2.write_text(
                json.dumps(
                    {
                        "status": "FAIL",
                        "reason": "NO_FASTBOOT",
                        "entered": True,
                        "post_front_usbc_connected": False,
                        "post_front_usbc_active_ports": [],
                        "post_front_usbc_connection_counts": {"Port-USB-C@5": 346, "Port-USB-C@6": 1210},
                        "cooldown_advisory": {
                            "front_usbc_active_ports": ["Port-USB-C@6"],
                            "front_usbc_connection_counts": {"Port-USB-C@5": 346, "Port-USB-C@6": 1210},
                        },
                    }
                ),
                encoding="utf-8",
            )
            os.utime(ua_nf2, (t0 - 7500, t0 - 7500))
            cd_post_disc_abl = lr_mod.assess_usb_cooldown(
                p80_root,
                now_ts=t0,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_ioacc(346, 1212),
            )
            assert cd_post_disc_abl["safe_for_fastboot_without_replug"] is False, cd_post_disc_abl
            assert cd_post_disc_abl["recommended_action"] == "physical_replug_required", cd_post_disc_abl
            assert cd_post_disc_abl["front_usbc_baseline_source"] == "post_run", cd_post_disc_abl
            cd_post_disc_replug = lr_mod.assess_usb_cooldown(
                p80_root,
                now_ts=t0,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_ioacc(346, 1214),
            )
            assert cd_post_disc_replug["safe_for_fastboot_without_replug"] is True, cd_post_disc_replug
            cd_post_disc_swap = lr_mod.assess_usb_cooldown(
                p80_root,
                now_ts=t0,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_ioacc(347, 1212, active_port="Port-USB-C@5"),
            )
            assert cd_post_disc_swap["safe_for_fastboot_without_replug"] is True, cd_post_disc_swap
            assert cd_post_disc_swap["physical_replug_evidence_source"] == "ioaccessory_front_port_swap", cd_post_disc_swap

            # Case C: Legacy usb-attach JSON missing connection_counts degrades safely; explicit replug marker clears it
            ua_nf2.write_text(json.dumps({"status": "FAIL", "reason": "NO_FASTBOOT", "entered": True}), encoding="utf-8")
            os.utime(ua_nf2, (t0 - 7500, t0 - 7500))
            cd_legacy = lr_mod.assess_usb_cooldown(
                p80_root,
                now_ts=t0,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_ioacc(346, 1220),
            )
            assert cd_legacy["safe_for_fastboot_without_replug"] is False, cd_legacy
            assert cd_legacy["recommended_action"] == "physical_replug_required", cd_legacy
            assert cd_legacy["front_usbc_baseline_source"] == "none", cd_legacy

            replug_mk = p80_root / "work/.zizhan-physical-replug"
            replug_mk.write_text(json.dumps({"replugged_at_epoch": t0 - 3000}), encoding="utf-8")
            os.utime(replug_mk, (t0 - 3000, t0 - 3000))
            cd_mk = lr_mod.assess_usb_cooldown(
                p80_root,
                now_ts=t0,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_ioacc(346, 1220),
            )
            assert cd_mk["safe_for_fastboot_without_replug"] is True, cd_mk
            assert cd_mk["physical_replug_evidence_source"] == "explicit_replug_marker", cd_mk
            replug_mk.unlink()

            # Case D: Single NO_FASTBOOT (after removing nf1) recovers cleanly after >1h cooldown
            ua_nf1.unlink()
            cd_single = lr_mod.assess_usb_cooldown(
                p80_root,
                now_ts=t0,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_ioacc(346, 1212),
            )
            assert cd_single["consecutive_no_fastboot_count"] == 1, cd_single
            assert cd_single["physical_replug_required"] is False, cd_single
            assert cd_single["safe_for_fastboot_without_replug"] is True, cd_single
            assert cd_single["recommended_action"] == "ready", cd_single

            # Case E: Newer PASS log resets consecutive_no_fastboot_count to 0
            ua_nf1.write_text(json.dumps({"status": "FAIL", "reason": "NO_FASTBOOT", "entered": True}), encoding="utf-8")
            os.utime(ua_nf1, (t0 - 11200, t0 - 11200))
            ua_pass_new = p80_root / "logs/usb-attach-04-pass.json"
            ua_pass_new.write_text(json.dumps({"status": "PASS", "reason": "READY", "entered": True}), encoding="utf-8")
            os.utime(ua_pass_new, (t0 - 4000, t0 - 4000))
            cd_recovered = lr_mod.assess_usb_cooldown(
                p80_root,
                now_ts=t0,
                android_uptime_s=3000.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_ioacc(346, 1212),
            )
            assert cd_recovered["consecutive_no_fastboot_count"] == 0, cd_recovered
            assert cd_recovered["safe_for_fastboot_without_replug"] is True, cd_recovered
            assert cd_recovered["recommended_action"] == "ready", cd_recovered

            # PR83 Regression Suite: 3 real-world assess_usb_cooldown() leak fixes (2026-12-21 08:15 CST incident)
            p83_root = root / "pr83-usb-cooldown-leaks"
            (p83_root / "logs").mkdir(parents=True, exist_ok=True)
            (p83_root / "work").mkdir(parents=True, exist_ok=True)
            t1 = 1800100000.0

            def _make_dual_ioacc(c5: int, c6: int, active_ports: list[str]) -> dict:
                return {
                    "available": True,
                    "front_usbc_connected": bool(active_ports),
                    "front_usbc_active_ports": list(active_ports),
                    "front_usbc_ports": [
                        {
                            "port": "Port-USB-C@5",
                            "connection_active": "Port-USB-C@5" in active_ports,
                            "connection_count": c5,
                        },
                        {
                            "port": "Port-USB-C@6",
                            "connection_active": "Port-USB-C@6" in active_ports,
                            "connection_count": c6,
                        },
                    ],
                }

            # Regression 1 + 3: 5x NO_FASTBOOT -> 1x FAIL/NO_RECORDED_RECOVERY_PORT -> 1x NO_FASTBOOT (dual front ports)
            # Port-USB-C@5=808 stays occupied by another device while phone on Port-USB-C@6 drops offline in ABL
            # (post_front_usbc_connected=True, post_front_usbc_active_ports=["Port-USB-C@5"], @6=1224).
            # After 15m ABL auto-return to Android, @6 soft-enumerates +2 (1224->1226) and re-enters cur_active.
            for idx in range(5):
                p_nf = p83_root / f"logs/usb-attach-0{idx + 1}-nf.json"
                p_nf.write_text(
                    json.dumps({"status": "FAIL", "reason": "NO_FASTBOOT", "entered": True}),
                    encoding="utf-8",
                )
                ts_nf = t1 - (36000 - idx * 3600)
                os.utime(p_nf, (ts_nf, ts_nf))

            p_mid_fail = p83_root / "logs/usb-attach-06-norec.json"
            p_mid_fail.write_text(
                json.dumps({"status": "FAIL", "reason": "NO_RECORDED_RECOVERY_PORT", "entered": True}),
                encoding="utf-8",
            )
            os.utime(p_mid_fail, (t1 - 14000, t1 - 14000))

            p_9a5 = p83_root / "logs/usb-attach-07-9a5f985e.json"
            doc_9a5 = {
                "status": "FAIL",
                "reason": "NO_FASTBOOT",
                "entered": True,
                "recovery_summary": {
                    "kicks": 2,
                    "seen_fastboot_objects": False,
                    "needs_physical_replug": True,
                    "recommended_cooldown_s": 1080,
                },
                "post_front_usbc_connected": True,
                "post_front_usbc_active_ports": ["Port-USB-C@5"],
                "post_front_usbc_connection_counts": {"Port-USB-C@5": 808, "Port-USB-C@6": 1224},
                "cooldown_advisory": {
                    "android_uptime_s": 4487.0,
                    "front_usbc_connected": True,
                    "front_usbc_active_ports": ["Port-USB-C@5", "Port-USB-C@6"],
                    "front_usbc_connection_counts": {"Port-USB-C@5": 808, "Port-USB-C@6": 1224},
                },
            }
            p_9a5.write_text(json.dumps(doc_9a5), encoding="utf-8")
            os.utime(p_9a5, (t1 - 8000, t1 - 8000))

            # 1a. Non-PASS NO_RECORDED_RECOVERY_PORT does NOT reset count (must be 6);
            #     @6 1224->1226 (+2 ABL auto-return) MUST NOT trigger port_swap or clear replug gate.
            cd_9a5_abl = lr_mod.assess_usb_cooldown(
                p83_root,
                now_ts=t1,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_dual_ioacc(808, 1226, ["Port-USB-C@5", "Port-USB-C@6"]),
            )
            assert cd_9a5_abl["consecutive_no_fastboot_count"] == 6, cd_9a5_abl
            assert cd_9a5_abl["physical_replug_required"] is True, cd_9a5_abl
            assert cd_9a5_abl["physical_replug_evidenced"] is False, cd_9a5_abl
            assert cd_9a5_abl["safe_for_fastboot_without_replug"] is False, cd_9a5_abl
            assert cd_9a5_abl["recommended_action"] == "physical_replug_required", cd_9a5_abl
            assert cd_9a5_abl["front_usbc_baseline_source"] == "post_run", cd_9a5_abl
            assert cd_9a5_abl["front_usbc_connection_delta"] == 2, cd_9a5_abl
            assert cd_9a5_abl["required_replug_delta"] == 4, cd_9a5_abl

            # 1b. @6 +3 (1224->1227) still stays blocked (< +4)
            cd_9a5_d3 = lr_mod.assess_usb_cooldown(
                p83_root,
                now_ts=t1,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_dual_ioacc(808, 1227, ["Port-USB-C@5", "Port-USB-C@6"]),
            )
            assert cd_9a5_d3["safe_for_fastboot_without_replug"] is False, cd_9a5_d3
            assert cd_9a5_d3["physical_replug_required"] is True, cd_9a5_d3

            # 1c. Real physical replug on @6 (+4: 1224->1228) clears cleanly
            cd_9a5_d4 = lr_mod.assess_usb_cooldown(
                p83_root,
                now_ts=t1,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_dual_ioacc(808, 1228, ["Port-USB-C@5", "Port-USB-C@6"]),
            )
            assert cd_9a5_d4["safe_for_fastboot_without_replug"] is True, cd_9a5_d4
            assert cd_9a5_d4["physical_replug_required"] is False, cd_9a5_d4
            assert cd_9a5_d4["physical_replug_evidenced"] is True, cd_9a5_d4
            assert "+4>=+4" in cd_9a5_d4["physical_replug_evidence_source"], cd_9a5_d4

            # Regression 2a: Single high-uptime NO_FASTBOOT (uptime_s=4487 >= 2400 & needs_physical_replug=True)
            # even with consecutive_no_fastboot_count == 1 MUST enforce physical replug verification!
            p83_single = root / "pr83-single-high-uptime"
            (p83_single / "logs").mkdir(parents=True, exist_ok=True)
            (p83_single / "work").mkdir(parents=True, exist_ok=True)
            p_old_pass = p83_single / "logs/usb-attach-01-pass.json"
            p_old_pass.write_text(json.dumps({"status": "PASS", "reason": "READY", "entered": True}), encoding="utf-8")
            os.utime(p_old_pass, (t1 - 20000, t1 - 20000))
            p_s9a5 = p83_single / "logs/usb-attach-02-9a5f985e.json"
            p_s9a5.write_text(json.dumps(doc_9a5), encoding="utf-8")
            os.utime(p_s9a5, (t1 - 8000, t1 - 8000))

            cd_s_blocked = lr_mod.assess_usb_cooldown(
                p83_single,
                now_ts=t1,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_dual_ioacc(808, 1226, ["Port-USB-C@5", "Port-USB-C@6"]),
            )
            assert cd_s_blocked["consecutive_no_fastboot_count"] == 1, cd_s_blocked
            assert cd_s_blocked["physical_replug_trigger"] == "high_uptime_no_fastboot", cd_s_blocked
            assert cd_s_blocked["physical_replug_required"] is True, cd_s_blocked
            assert cd_s_blocked["safe_for_fastboot_without_replug"] is False, cd_s_blocked
            assert cd_s_blocked["recommended_action"] == "physical_replug_required", cd_s_blocked

            cd_s_replugged = lr_mod.assess_usb_cooldown(
                p83_single,
                now_ts=t1,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_dual_ioacc(808, 1228, ["Port-USB-C@5", "Port-USB-C@6"]),
            )
            assert cd_s_replugged["safe_for_fastboot_without_replug"] is True, cd_s_replugged
            assert cd_s_replugged["physical_replug_evidenced"] is True, cd_s_replugged

            # Regression 2b: .device-wave.lock marked NEEDS_PHYSICAL_REPLUG forces replug check even without streak
            p83_lock = root / "pr83-device-wave-lock"
            (p83_lock / "logs").mkdir(parents=True, exist_ok=True)
            (p83_lock / "work").mkdir(parents=True, exist_ok=True)
            lock_f = p83_lock / "work/.device-wave.lock"
            lock_f.write_text(
                "status=PARKED_STOCK_ANDROID_NEEDS_PHYSICAL_REPLUG_FOR_ABL note=parked\n",
                encoding="utf-8",
            )
            os.utime(lock_f, (t1 - 7000, t1 - 7000))
            cd_lock_blocked = lr_mod.assess_usb_cooldown(
                p83_lock,
                now_ts=t1,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_dual_ioacc(808, 1226, ["Port-USB-C@5", "Port-USB-C@6"]),
            )
            assert cd_lock_blocked["physical_replug_trigger"] == "device_wave_lock", cd_lock_blocked
            assert cd_lock_blocked["physical_replug_required"] is True, cd_lock_blocked
            assert cd_lock_blocked["safe_for_fastboot_without_replug"] is False, cd_lock_blocked
            assert cd_lock_blocked["recommended_action"] == "physical_replug_required", cd_lock_blocked

            # Explicit replug marker newer than lock clears it cleanly
            mk_lock = p83_lock / "work/.zizhan-physical-replug"
            mk_lock.write_text(json.dumps({"replugged_at_epoch": t1 - 2000}), encoding="utf-8")
            os.utime(mk_lock, (t1 - 2000, t1 - 2000))
            cd_lock_cleared = lr_mod.assess_usb_cooldown(
                p83_lock,
                now_ts=t1,
                android_uptime_s=6200.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_dual_ioacc(808, 1226, ["Port-USB-C@5", "Port-USB-C@6"]),
            )
            assert cd_lock_cleared["safe_for_fastboot_without_replug"] is True, cd_lock_cleared
            assert cd_lock_cleared["physical_replug_evidence_source"] == "explicit_replug_marker", cd_lock_cleared

            # Bounded Single-Shot Autonomous Self-Heal Gate (`.zizhan-self-heal-once.json`)
            sh_root = root / "bounded-self-heal-once"
            (sh_root / "logs").mkdir(parents=True, exist_ok=True)
            (sh_root / "work").mkdir(parents=True, exist_ok=True)
            t2 = 1800200000.0
            nf1_mtime = t2 - 4200.0

            sh_pass = sh_root / "logs/usb-attach-01-pass.json"
            sh_pass.write_text(json.dumps({"status": "PASS", "reason": "READY", "entered": True}), encoding="utf-8")
            os.utime(sh_pass, (t2 - 20000.0, t2 - 20000.0))

            sh_nf1 = sh_root / "logs/usb-attach-02-nf1-high-uptime.json"
            sh_nf1.write_text(json.dumps(doc_9a5), encoding="utf-8")
            os.utime(sh_nf1, (nf1_mtime, nf1_mtime))

            # 1) Single high-uptime NO_FASTBOOT WITHOUT .zizhan-self-heal-once.json MUST remain physical_replug_required
            cd_sh_bare = lr_mod.assess_usb_cooldown(
                sh_root,
                now_ts=t2,
                android_uptime_s=2600.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_dual_ioacc(808, 1226, ["Port-USB-C@5", "Port-USB-C@6"]),
            )
            assert cd_sh_bare["consecutive_no_fastboot_count"] == 1, cd_sh_bare
            assert cd_sh_bare["physical_replug_required"] is True, cd_sh_bare
            assert cd_sh_bare["safe_for_fastboot_without_replug"] is False, cd_sh_bare
            assert cd_sh_bare["recommended_action"] == "physical_replug_required", cd_sh_bare

            # 1b) Stale marker (healed_at_epoch <= nf1_mtime + 1.0) or unverified marker MUST be rejected
            sh_marker = sh_root / "work/.zizhan-self-heal-once.json"
            sh_marker.write_text(
                json.dumps(
                    {
                        "schema": "zizhan-self-heal-once-v1",
                        "healed_at_epoch": nf1_mtime + 0.5,
                        "forced_usb_reset_and_reboot": True,
                        "post_reboot_verified": True,
                    }
                ),
                encoding="utf-8",
            )
            cd_sh_stale = lr_mod.assess_usb_cooldown(
                sh_root,
                now_ts=t2,
                android_uptime_s=2600.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_dual_ioacc(808, 1226, ["Port-USB-C@5", "Port-USB-C@6"]),
            )
            assert cd_sh_stale["physical_replug_required"] is True, cd_sh_stale
            assert cd_sh_stale["recommended_action"] == "physical_replug_required", cd_sh_stale

            # 2) Valid .zizhan-self-heal-once.json (healed_at_epoch > nf1_mtime + 1.0) at short uptime (300s)
            #    clears physical_replug_required via autonomous_self_heal_once but STILL enforces cooldown (action="wait")
            sh_marker.write_text(
                json.dumps(
                    {
                        "schema": "zizhan-self-heal-once-v1",
                        "healed_at_epoch": nf1_mtime + 1200.0,
                        "target_no_fastboot_mtime": nf1_mtime,
                        "forced_usb_reset_and_reboot": True,
                        "post_reboot_verified": True,
                        "cc_edge_triggered": False,
                        "cc_connection_delta": 0,
                        "recommended_cooldown_s": 2520,
                    }
                ),
                encoding="utf-8",
            )
            cd_sh_short = lr_mod.assess_usb_cooldown(
                sh_root,
                now_ts=nf1_mtime + 1500.0,
                android_uptime_s=300.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_dual_ioacc(808, 1226, ["Port-USB-C@5", "Port-USB-C@6"]),
            )
            assert cd_sh_short["consecutive_no_fastboot_count"] == 1, cd_sh_short
            assert cd_sh_short["physical_replug_required"] is False, cd_sh_short
            assert cd_sh_short["physical_replug_evidenced"] is True, cd_sh_short
            assert cd_sh_short["physical_replug_evidence_source"] == "autonomous_self_heal_once", cd_sh_short
            assert cd_sh_short["safe_for_fastboot_without_replug"] is False, cd_sh_short
            assert cd_sh_short["recommended_action"] == "wait", cd_sh_short
            assert cd_sh_short["recommended_wait_s"] >= 2100.0, cd_sh_short

            # 3) Valid .zizhan-self-heal-once.json + full cooldown (android_uptime_s=2600, now - nf >= 3600, wired ADB)
            #    returns safe=True with physical_replug_evidence_source="autonomous_self_heal_once"
            cd_sh_ready = lr_mod.assess_usb_cooldown(
                sh_root,
                now_ts=t2,
                android_uptime_s=2600.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_dual_ioacc(808, 1226, ["Port-USB-C@5", "Port-USB-C@6"]),
            )
            assert cd_sh_ready["consecutive_no_fastboot_count"] == 1, cd_sh_ready
            assert cd_sh_ready["physical_replug_required"] is False, cd_sh_ready
            assert cd_sh_ready["physical_replug_evidenced"] is True, cd_sh_ready
            assert cd_sh_ready["physical_replug_evidence_source"] == "autonomous_self_heal_once", cd_sh_ready
            assert cd_sh_ready["safe_for_fastboot_without_replug"] is True, cd_sh_ready
            assert cd_sh_ready["recommended_action"] == "ready", cd_sh_ready

            # 3b) Explicit NEEDS_PHYSICAL_REPLUG in .device-wave.lock MUST NOT be bypassed by .zizhan-self-heal-once.json
            sh_lock = sh_root / "work/.device-wave.lock"
            sh_lock.write_text("PARKED_STOCK_ANDROID_NEEDS_PHYSICAL_REPLUG_AFTER_SELF_HEAL_EXHAUSTED\n", encoding="utf-8")
            os.utime(sh_lock, (t2 - 500.0, t2 - 500.0))
            cd_sh_lock = lr_mod.assess_usb_cooldown(
                sh_root,
                now_ts=t2,
                android_uptime_s=2600.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_dual_ioacc(808, 1226, ["Port-USB-C@5", "Port-USB-C@6"]),
            )
            assert cd_sh_lock["safe_for_fastboot_without_replug"] is False, cd_sh_lock
            assert cd_sh_lock["physical_replug_required"] is True, cd_sh_lock
            assert cd_sh_lock["recommended_action"] == "physical_replug_required", cd_sh_lock
            sh_lock.unlink()

            # 4) 2nd consecutive NO_FASTBOOT (count == 2) MUST strictly reject even a freshly refreshed self-heal marker
            nf2_mtime = t2 + 100.0
            sh_nf2 = sh_root / "logs/usb-attach-03-nf2.json"
            sh_nf2.write_text(json.dumps(doc_9a5), encoding="utf-8")
            os.utime(sh_nf2, (nf2_mtime, nf2_mtime))
            sh_marker.write_text(
                json.dumps(
                    {
                        "schema": "zizhan-self-heal-once-v1",
                        "healed_at_epoch": nf2_mtime + 1200.0,
                        "target_no_fastboot_mtime": nf2_mtime,
                        "forced_usb_reset_and_reboot": True,
                        "post_reboot_verified": True,
                        "cc_edge_triggered": True,
                        "cc_connection_delta": 2,
                        "recommended_cooldown_s": 2520,
                    }
                ),
                encoding="utf-8",
            )
            cd_sh_second = lr_mod.assess_usb_cooldown(
                sh_root,
                now_ts=nf2_mtime + 4200.0,
                android_uptime_s=2800.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_dual_ioacc(808, 1226, ["Port-USB-C@5", "Port-USB-C@6"]),
            )
            assert cd_sh_second["consecutive_no_fastboot_count"] == 2, cd_sh_second
            assert cd_sh_second["safe_for_fastboot_without_replug"] is False, cd_sh_second
            assert cd_sh_second["physical_replug_required"] is True, cd_sh_second
            assert cd_sh_second["physical_replug_evidenced"] is False, cd_sh_second
            assert cd_sh_second["recommended_action"] == "physical_replug_required", cd_sh_second
    finally:
        srv.shutdown()
        srv.server_close()

    print("lan-rescue host test: PASS")


if __name__ == "__main__":
    main()
