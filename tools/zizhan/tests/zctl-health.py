#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for DU-44 (`zctl.py health` one-click klog-doctor + crash-triage report)."""
from __future__ import annotations

import http.server
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

REPO = Path(__file__).resolve().parents[3]
ZCTL_PATH = REPO / "tools/zizhan/mac/zctl.py"


def _load_zctl():
    spec = importlib.util.spec_from_file_location("zctl_under_test", ZCTL_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class _MockDebugdHandler(http.server.BaseHTTPRequestHandler):
    klog_payload = (
        b"[    1.000] PongWifi: runtime ip=10.0.0.2\n"
        b"[   12.345] *** Terminating app due to uncaught exception 'NSInvalidArgumentException', "
        b"reason: '-[__NSSetM addObject:]: object cannot be nil'\n"
        b"[   12.346] *** First throw call stack:\n"
        b"[   12.347] (0x19e2c9be8 0x19ba51d44)\n"
        b"[   12.348] Process DemoApp [1234] crashed with SIGABRT\n"
    )
    status_payload = {
        "ok": True,
        "uptime_ms": 120000,
        "klog_total_bytes": len(klog_payload),
        "pmsg_bytes": 0,
        "autoreset_rem_s": 300,
        "autoreset_pings": 5,
        "lid_closed": 0,
        "hall_override": -1,
        "outer_active_view": 0,
        "inner_display_pwr": 1,
        "zc_flipped_tag": 420,
        "batt_soc_pct": 92,
        "batt_mv": 4210,
        "batt_ma": 0,
        "batt_charging": 1,
        "cpu_thermal_lvl": 0,
        "gpu_thermal_lvl": 0,
        "hot_ui_state": 0,
        "hot_ui_rollbacks": 0,
        "hot_ui_sb_execs": 0,
        "inner_w": 2160,
        "inner_h": 1916,
        "outer_w": 1080,
        "outer_h": 2520,
        "user_present": False,
    }

    def log_message(self, format: str, *args) -> None:
        return

    def do_GET(self) -> None:
        if self.path.startswith("/api/status"):
            raw = json.dumps(self.status_payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if self.path.startswith("/api/klog"):
            raw = self.klog_payload
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("X-Zizhan-Next-Seq", str(len(raw)))
            self.send_header("X-Zizhan-Total-Seq", str(len(raw)))
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        raw = b'{"ok":true}\n'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class TestZctlHealth(unittest.TestCase):
    def test_health_cli_mock_server_and_save_dir(self) -> None:
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockDebugdHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                save_dir = Path(td) / "out"
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(ZCTL_PATH),
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--no-keepalive",
                        "health",
                        "--json",
                        "--save-dir",
                        str(save_dir),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=20,
                )
                rep = json.loads(proc.stdout)
                self.assertEqual(rep["schema"], "zizhan-health-v1")
                self.assertEqual(rep["verdict"], "FAIL")
                self.assertEqual(proc.returncode, 1, "health with crash/FAIL verdict must return non-zero")
                self.assertEqual(rep["status"]["zc_flipped_tag"], 420)
                self.assertEqual(rep["klog_bytes"], len(_MockDebugdHandler.klog_payload))
                self.assertTrue((save_dir / "status.json").is_file())
                self.assertTrue((save_dir / "klog.txt").is_file())
                self.assertTrue((save_dir / "health.json").is_file())
        finally:
            srv.shutdown()
            srv.server_close()

        class _CleanDebugdHandler(_MockDebugdHandler):
            klog_payload = b"[    1.000] PongWifi: runtime ip=198.51.100.2\n"

        srv_ok = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CleanDebugdHandler)
        port_ok = srv_ok.server_address[1]
        threading.Thread(target=srv_ok.serve_forever, daemon=True).start()
        try:
            proc_ok = subprocess.run(
                [
                    sys.executable,
                    str(ZCTL_PATH),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port_ok),
                    "--no-keepalive",
                    "health",
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=20,
            )
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
            self.assertEqual(json.loads(proc_ok.stdout)["verdict"], "PASS")
        finally:
            srv_ok.shutdown()
            srv_ok.server_close()

    def test_format_health_human(self) -> None:
        zctl = _load_zctl()
        rep = {
            "schema": "zizhan-health-v1",
            "verdict": "PASS",
            "status": _MockDebugdHandler.status_payload,
            "klog_bytes": 1234,
            "crash_count": 1,
            "crashes": [
                {
                    "process": "DemoApp",
                    "signal": "SIGABRT",
                    "category": "objc_exception",
                    "summary": "nil object",
                    "top_frame": "-[Demo crash]",
                }
            ],
        }
        text = zctl.format_health_human(rep)
        self.assertIn("verdict=PASS", text)
        self.assertIn("DemoApp", text)
        self.assertIn("-[Demo crash]", text)

    def test_install_cli_batch_mock_servers(self) -> None:
        state = {"queued": ["Preloaded.ipa"], "uploaded": [], "installed": [], "last_name": "", "installing": False}

        class _MockInstallerHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:
                return

            def do_GET(self) -> None:
                if self.path == "/status":
                    raw = json.dumps(
                        {
                            "ok": True,
                            "installing": state["installing"],
                            "last_install_name": state["last_name"],
                            "last_install_ok": True,
                            "queued_ipas": state["queued"],
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

            def do_PUT(self) -> None:
                clen = int(self.headers.get("Content-Length", "0"))
                if clen > 0:
                    _ = self.rfile.read(clen)
                if self.path.startswith("/upload?name="):
                    fname = self.path.split("name=", 1)[1]
                    state["uploaded"].append(fname)
                    if fname and fname not in state["queued"]:
                        state["queued"].append(fname)
                    raw = b'{"ok":true,"uploaded":true}\n'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(405)
                self.end_headers()

            def do_POST(self) -> None:
                clen = int(self.headers.get("Content-Length", "0"))
                if clen > 0:
                    _ = self.rfile.read(clen)
                if self.path.startswith("/install?name="):
                    fname = self.path.split("name=", 1)[1]
                    state["installed"].append(fname)
                    state["last_name"] = fname
                    state["installing"] = False
                    raw = b'{"ok":true,"started":true}\n'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

        dbg_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockDebugdHandler)
        inst_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockInstallerHandler)
        dbg_port = dbg_srv.server_address[1]
        inst_port = inst_srv.server_address[1]
        threading.Thread(target=dbg_srv.serve_forever, daemon=True).start()
        threading.Thread(target=inst_srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                p1 = Path(td) / "Preloaded.ipa"
                p2 = Path(td) / "NewTool.ipa"
                p1.write_bytes(b"PK\x03\x04preloaded")
                p2.write_bytes(b"PK\x03\x04newtool")
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(ZCTL_PATH),
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(dbg_port),
                        "--no-keepalive",
                        "install",
                        "--installer-port",
                        str(inst_port),
                        "--launch-wait",
                        "0",
                        "--poll-interval",
                        "0.05",
                        "--json",
                        str(p1),
                        str(p2),
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=20,
                )
                doc = json.loads(proc.stdout)
                self.assertEqual(doc["schema"], "zizhan-install-batch-v1")
                self.assertTrue(doc["ok"])
                self.assertEqual(doc["count"], 2)
                self.assertEqual(state["uploaded"], ["NewTool.ipa"])
                self.assertEqual(state["installed"], ["Preloaded.ipa", "NewTool.ipa"])
        finally:
            dbg_srv.shutdown()
            dbg_srv.server_close()
            inst_srv.shutdown()
            inst_srv.server_close()

    def test_physical_en_prefix_skips_virtual_tun_and_formats_legacy_mah(self) -> None:
        zctl = _load_zctl()
        sample_ifcfg = (
            "lo0: flags=8049<UP,LOOPBACK>\n"
            "\tinet 127.0.0.1 netmask 0xff000000\n"
            "utun4: flags=8051<UP,POINTOPOINT>\n"
            "\tinet 198.18.0.1 --> 198.18.0.1 netmask 0xffff0000\n"
            "en0: flags=8863<UP,BROADCAST,SMART>\n"
            "\tinet 169.254.12.34 netmask 0xffff0000\n"
            "\tinet 198.18.0.5 netmask 0xffff0000\n"
            "\tinet 10.20.30.40 netmask 0xffffff00\n"
            "en1: flags=8863<UP,BROADCAST,SMART>\n"
            "\tinet 172.16.8.9 netmask 0xffffff00\n"
        )
        self.assertEqual(zctl._parse_physical_en_prefixes(sample_ifcfg), ["10.20.30.", "172.16.8."])

        legacy_st = dict(_MockDebugdHandler.status_payload)
        legacy_st["batt_soc_pct"] = 3372
        legacy_st["batt_charging"] = 107
        txt = zctl.format_status_human(legacy_st)
        self.assertIn("3372 mAh", txt)
        self.assertIn("samples=107", txt)
        self.assertNotIn("3372%", txt)

    def test_discover_host_require_live_skips_stale_cache(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            src = Path(td)
            (src / "work").mkdir(parents=True)
            (src / "work/.zizhan-dbg-host").write_text("10.255.255.254\n", encoding="utf-8")
            orig_probe = zctl._probe_debugd_live
            orig_arp = zctl._discover_arp_oui_rfc1918
            orig_pfx = zctl._parse_physical_en_prefixes
            try:
                zctl._probe_debugd_live = lambda ip, port=8089, token="": False
                zctl._discover_arp_oui_rfc1918 = lambda: []
                zctl._parse_physical_en_prefixes = lambda text: []
                self.assertEqual(zctl.discover_host(src, require_live=True), "")
                self.assertEqual(zctl.discover_host(src, require_live=False), "10.255.255.254")
            finally:
                zctl._probe_debugd_live = orig_probe
                zctl._discover_arp_oui_rfc1918 = orig_arp
                zctl._parse_physical_en_prefixes = orig_pfx

    def test_offline_triage_and_installer_status(self) -> None:
        # 1) Offline triage runs without touching any network host
        with tempfile.TemporaryDirectory() as td:
            kp = Path(td) / "sample.klog"
            kp.write_bytes(_MockDebugdHandler.klog_payload)
            proc = subprocess.run(
                [sys.executable, str(ZCTL_PATH), "triage", str(kp), "--json"],
                capture_output=True, text=True, check=False, timeout=20,
            )
            self.assertIn(proc.returncode, (0, 1))
            rep = json.loads(proc.stdout)
            self.assertEqual(rep["schema"], "zizhan-health-v1")
            self.assertTrue(rep["status"]["offline"])
            self.assertEqual(rep["klog_bytes"], len(_MockDebugdHandler.klog_payload))
            self.assertIn(rep["verdict"], ("PASS", "FAIL"))

        # 2) installer-status queries mock :8088 /status
        class _InstStatusHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:
                return

            def do_GET(self) -> None:
                body = json.dumps({"ok": True, "busy": False, "queued_ipas": ["A.ipa"], "installed": ["com.a.b", "com.c.d"]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _InstStatusHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            proc2 = subprocess.run(
                [
                    sys.executable, str(ZCTL_PATH),
                    "--host", "127.0.0.1",
                    "installer-status",
                    "--installer-port", str(port),
                    "--json",
                ],
                capture_output=True, text=True, check=True, timeout=15,
            )
            st = json.loads(proc2.stdout)
            self.assertTrue(st["ok"])
            self.assertEqual(len(st["installed"]), 2)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_du266_triage_breakdown_dhcp_tier_and_md_export(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            kp = td_p / "wavea-like.klog"
            kp.write_text(
                "\n".join(
                    [
                        "wifi-net: dhcp link#1 direct first-out 1 out 2 (discover 1 request 1) in offer 1 nak 0 ack-after 2711 ms",
                        "com.apple.xpc.launchd|2026-12-11 08:46:21 (system/com.apple.analyticsd [305]) <Notice>: exited due to SIGSEGV | ran for 1846ms",
                        "Pong UI crash: analyticsd[215] exception=1 code=0x1/0x10 pc=0x181234000 lr=0x181234004 sp=0x16f000000 cache_slide=0x0",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            md_out = td_p / "triage.md"
            proc = subprocess.run(
                [sys.executable, str(ZCTL_PATH), "triage", str(kp), "--md", str(md_out)],
                capture_output=True, text=True, check=False, timeout=20,
            )
            self.assertIn(proc.returncode, (0, 1))
            self.assertIn("Daemon split:  ui_core=0 telemetry_bg=1", proc.stdout)
            self.assertIn("Wi-Fi DHCP:    direct_fast", proc.stdout)
            self.assertTrue(md_out.is_file())
            md_text = md_out.read_text(encoding="utf-8")
            self.assertIn("ui_core=0 telemetry_bg=1", md_text)
            self.assertIn("`direct_fast`", md_text)
            self.assertIn("TELEMETRY_BG_CRASH", md_text)

    def test_du322_report_waves_offline_summary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            w1 = td_p / "wave-a"
            w2 = td_p / "wave-b"
            w1.mkdir()
            w2.mkdir()
            (w1 / "summary.json").write_text(
                json.dumps({"triage_verdict": "PASS", "klog_bytes": 123456, "steps": {"cam": 1, "fs": 1}}),
                encoding="utf-8",
            )
            (w1 / "triage.json").write_text(
                json.dumps({"verdict": "PASS", "redlines": {"total_redline_hits": 0}, "crash_count": 0}),
                encoding="utf-8",
            )
            (w2 / "summary.json").write_text(
                json.dumps({"triage_verdict": "PASS", "klog_bytes": 654321, "steps": {"safari": 1}}),
                encoding="utf-8",
            )
            md_out = td_p / "waves.md"
            proc = subprocess.run(
                [sys.executable, str(ZCTL_PATH), "report-waves", str(td_p), "--md", str(md_out), "--json"],
                capture_output=True, text=True, check=True, timeout=15,
            )
            doc = json.loads(proc.stdout)
            self.assertEqual(doc["schema"], "zizhan-waves-report-v1")
            self.assertEqual(doc["wave_count"], 2)
            self.assertEqual(doc["pass_count"], 2)
            self.assertEqual(doc["overall_verdict"], "PASS")
            md = md_out.read_text(encoding="utf-8")
            self.assertIn("wave-a", md)
            self.assertIn("wave-b", md)

    def test_du380_install_409_busy_bounded_retry(self) -> None:
        state = {"post_calls": 0}

        class _BusyInstallerHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.path == "/status":
                    raw = json.dumps({"ok": True, "queued_ipas": ["BusyApp.ipa"]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                clen = int(self.headers.get("Content-Length", "0"))
                if clen > 0:
                    _ = self.rfile.read(clen)
                if self.path.startswith("/install?name="):
                    state["post_calls"] += 1
                    if state["post_calls"] <= 2:
                        raw = b'{"ok":false,"error":"ERR_BUSY_INSTALL_IN_PROGRESS"}\n'
                        self.send_response(409)
                    else:
                        raw = b"INSTALLED:com.example.busyapp\n"
                        self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

        inst_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _BusyInstallerHandler)
        inst_port = inst_srv.server_address[1]
        threading.Thread(target=inst_srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                p = Path(td) / "BusyApp.ipa"
                p.write_bytes(b"PK\x03\x04busy")
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(ZCTL_PATH),
                        "--host",
                        "127.0.0.1",
                        "--no-keepalive",
                        "install",
                        "--no-launch",
                        "--installer-port",
                        str(inst_port),
                        "--busy-retries",
                        "3",
                        "--busy-delay",
                        "0",
                        "--json",
                        str(p),
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=15,
                )
                doc = json.loads(proc.stdout)
                self.assertTrue(doc["ok"])
                self.assertEqual(state["post_calls"], 3)
                self.assertEqual(doc["results"][0]["attempts"], 3)
                self.assertEqual(doc["results"][0]["bundle_id"], "com.example.busyapp")
        finally:
            inst_srv.shutdown()
            inst_srv.server_close()

    def test_should_upload_ipa_stale_size_and_infra_refresh(self) -> None:
        zctl = _load_zctl()
        # Same size -> reuse queued copy
        up, rsn = zctl.should_upload_ipa("App.ipa", 1024, {"App.ipa"}, {"App.ipa": 1024}, False)
        self.assertFalse(up)
        self.assertEqual(rsn, "size_match")
        # Local build changed size -> force re-upload automatically
        up, rsn = zctl.should_upload_ipa("App.ipa", 2048, {"App.ipa"}, {"App.ipa": 1024}, False)
        self.assertTrue(up)
        self.assertIn("size_changed", rsn)
        # Legacy installer without queued_sizes: always refresh first-party infra apps
        up, rsn = zctl.should_upload_ipa("ZizhanInstaller-16k.ipa", 99999, {"ZizhanInstaller-16k.ipa"}, None, False)
        self.assertTrue(up)
        self.assertEqual(rsn, "legacy_status_infra_refresh")
        # Legacy installer without queued_sizes: skip ordinary 3P IPA already queued
        up, rsn = zctl.should_upload_ipa("ThirdParty.ipa", 5000, {"ThirdParty.ipa"}, None, False)
        self.assertFalse(up)
        self.assertEqual(rsn, "queued_legacy")
        # Explicit force_upload always uploads
        up, rsn = zctl.should_upload_ipa("App.ipa", 1024, {"App.ipa"}, {"App.ipa": 1024}, True)
        self.assertTrue(up)
        self.assertEqual(rsn, "force_upload")

    def test_du418_verify_wave_dir_klog_and_shots(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td) / "wave_demo"
            sd = wd / "shots"
            sd.mkdir(parents=True)
            (sd / "01.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 2048)
            (sd / "02.png").write_bytes(b"corrupt")
            (wd / "klog.txt").write_text(
                "Darwin Kernel Version 24.6.0\n"
                "Pong UI18: SpringBoard ready\n"
                "PONG ADRENO: client Photos closed slot 21 peak 63 of 64 MiB\n",
                encoding="utf-8",
            )
            rep = zctl.verify_wave_dir(wd)
            self.assertEqual(rep["schema"], "zizhan-verify-wave-v1")
            self.assertEqual(rep["verdict"], "PASS")
            self.assertEqual(rep["shot_count"], 2)
            self.assertEqual(rep["valid_shot_count"], 1)
            self.assertEqual(len(rep["gpu_surface_anomalies"]["window_64m_near_oom"]), 1)

    def test_du445_verify_wave_extracts_gfxprobe_photos_slot_and_camera_video(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td) / "wave_du445"
            wd.mkdir(parents=True)
            (wd / "klog.txt").write_text(
                "Darwin Kernel Version 24.6.0\n"
                "Pong UI18: SpringBoard ready\n"
                'ZIZHAN_COMPAT_GFXPROBE: {"ok":true,"iosurface_21504x1_l008":true,"mtl_arch_ok":true,"mtl_arch_name":"applegpu_g9p","mtl_workset_bytes":268435456}\n'
                "PONG ADRENO: client Photos assigned slot 3 window 256 MiB\n"
                "ZIZHAN_STOCK_CAMERA: VIDEO saved frames=65 bytes=13764500\n",
                encoding="utf-8",
            )
            rep = zctl.verify_wave_dir(wd)
            self.assertEqual(rep["verdict"], "PASS")
            pr = rep["probes"]
            self.assertIsNotNone(pr["gfxprobe"])
            self.assertTrue(pr["gfxprobe"]["iosurface_21504x1_l008"])
            self.assertEqual(pr["gfxprobe"]["mtl_arch_name"], "applegpu_g9p")
            self.assertEqual(pr["gfxprobe"]["mtl_workset_bytes"], 268435456)
            self.assertEqual(pr["photos_gpu_slots"], [{"slot": 3, "mib": 256}])
            self.assertEqual(pr["camera_videos_saved"], 1)

    def test_du466_verify_wave_flags_duplicate_and_tiny_shots(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td) / "wave_du466"
            sd = wd / "shots"
            sd.mkdir(parents=True)
            dup_blob = b"\x89PNG\r\n\x1a\n" + b"\x11" * 2048
            uniq_blob = b"\x89PNG\r\n\x1a\n" + b"\x22" * 16384
            (sd / "a.png").write_bytes(dup_blob)
            (sd / "b.png").write_bytes(dup_blob)
            (sd / "c.png").write_bytes(uniq_blob)
            (wd / "klog.txt").write_text("Darwin Kernel Version 24.6.0\n", encoding="utf-8")
            rep = zctl.verify_wave_dir(wd)
            self.assertEqual(rep["duplicate_shot_groups"], [["a.png", "b.png"]])
            self.assertEqual(rep["tiny_shots"], ["a.png", "b.png"])

    def test_du481_verify_wave_counts_mi_installs_and_voluntary_exit0(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td) / "wave_du481"
            wd.mkdir(parents=True)
            (wd / "klog.txt").write_text(
                "Darwin Kernel Version 24.6.0\n"
                "ZIZHAN_IPA_INSTALLER: MIInstallerClient bundle=com.a.ok1 ok=1 err=none\n"
                "ZIZHAN_IPA_INSTALLER: MIInstallerClient bundle=com.a.ok2 ok=1 err=none\n"
                "ZIZHAN_IPA_INSTALLER: MIInstallerClient bundle=com.b.fail ok=0 err=bad\n"
                "com.apple.xpc.launchd|2026-12-11 14:42:08 (user/501/UIKitApplication:p3.xyz.yyyue.esign[762f][rb-legacy] [943]) <Notice>: exited due to exit(0), ran for 332ms\n",
                encoding="utf-8",
            )
            rep = zctl.verify_wave_dir(wd)
            pr = rep["probes"]
            self.assertEqual(pr["mi_install_ok_count"], 2)
            self.assertEqual(pr["mi_install_fail_count"], 1)
            self.assertEqual(pr["voluntary_exit0_procs"], [{"bundle_id": "p3.xyz.yyyue.esign", "ran_ms": 332}])

    def test_du504_verify_wave_gfxprobe_assertions(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            # 1) Passing gfxprobe with all 5 expected Metal + IOSurface properties
            w_ok = Path(td) / "wave_ok"
            w_ok.mkdir(parents=True)
            (w_ok / "klog.txt").write_text(
                "Darwin Kernel Version 24.6.0\n"
                'ZIZHAN_COMPAT_GFXPROBE: {"ok":1,"iosurface_21504x1_l008":true,'
                '"mtl_arch_name":"applegpu_g9p","mtl_workset_bytes":268435456,'
                '"mtl_max_buf_bytes":268435456,"mtl_has_uma":true}\n',
                encoding="utf-8",
            )
            rep_ok = zctl.verify_wave_dir(w_ok)
            chk_ok = rep_ok["probes"]["gfxprobe_checks"]
            self.assertTrue(chk_ok["all_ok"])
            self.assertEqual(chk_ok["failed_checks"], [])
            self.assertFalse(any(w.startswith("gfxprobe_failed:") for w in rep_ok["warnings"]))

            # 2) Degraded gfxprobe (Unknown arch + 0 workset) emits structured warning
            w_bad = Path(td) / "wave_bad"
            w_bad.mkdir(parents=True)
            (w_bad / "klog.txt").write_text(
                "Darwin Kernel Version 24.6.0\n"
                'ZIZHAN_COMPAT_GFXPROBE: {"ok":1,"iosurface_21504x1_l008":true,'
                '"mtl_arch_name":"Unknown","mtl_workset_bytes":0,"mtl_max_buf_bytes":0,"mtl_has_uma":false}\n',
                encoding="utf-8",
            )
            rep_bad = zctl.verify_wave_dir(w_bad)
            chk_bad = rep_bad["probes"]["gfxprobe_checks"]
            self.assertFalse(chk_bad["all_ok"])
            self.assertIn("mtl_arch_name=Unknown", chk_bad["failed_checks"])
            self.assertIn("mtl_workset_bytes=0", chk_bad["failed_checks"])
            self.assertIn("mtl_max_buf_bytes=0", chk_bad["failed_checks"])
            self.assertIn("mtl_has_uma=false", chk_bad["failed_checks"])
            self.assertTrue(any(w.startswith("gfxprobe_failed:") for w in rep_bad["warnings"]))

    def test_du517_verify_wave_tg_mem_and_fullsmoke_summary(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td) / "wave_517"
            wd.mkdir(parents=True)
            (wd / "klog.txt").write_text(
                "Darwin Kernel Version 24.6.0\n"
                'ZIZHAN_COMPAT_GFXPROBE: {"ok":1,"iosurface_21504x1_l008":true,'
                '"mtl_arch_name":"applegpu_g9p","mtl_workset_bytes":268435456,'
                '"mtl_max_buf_bytes":268435456,"mtl_tg_mem_bytes":32768,"mtl_has_uma":true}\n'
                'ZIZHAN_COMPAT_FULLSMOKE: {"passed":3,"total":4,"ok":0,"checks":{"keychain":true,"sqlite":true,"webkit":true,"notify":false}}\n',
                encoding="utf-8",
            )
            rep = zctl.verify_wave_dir(wd)
            pr = rep["probes"]
            self.assertTrue(pr["gfxprobe_checks"]["mtl_tg_mem_ok"])
            self.assertTrue(pr["gfxprobe_checks"]["all_ok"])
            self.assertEqual(pr["fullsmoke_summary"], {"passed": 3, "total": 4, "failed_keys": ["notify"]})

    def test_du573_verify_wave_redline_breakdown_and_dhcp_only_flag(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            # 1) Boot-time DHCP lost-discover that recovered with ACK -> redline_categories + non_fatal_boot_dhcp_only=True
            w_dhcp = Path(td) / "wave_dhcp"
            w_dhcp.mkdir(parents=True)
            (w_dhcp / "klog.txt").write_text(
                "Darwin Kernel Version 24.6.0\n"
                "wifi-net: dhcp link#1 lost-discover first-out 1 out 6 (discover 5 request 1) in offer 1 nak 0 ack-after 18071 ms\n",
                encoding="utf-8",
            )
            rep_d = zctl.verify_wave_dir(w_dhcp)
            self.assertEqual(rep_d["verdict"], "FAIL")
            self.assertEqual(rep_d["redline_hits"], 1)
            self.assertEqual(rep_d["redline_categories"], {"wifi_dhcp_stall": 1})
            self.assertTrue(rep_d["non_fatal_boot_dhcp_only"])

            # 2) Real panic + DHCP stall -> non_fatal_boot_dhcp_only=False
            w_panic = Path(td) / "wave_panic"
            w_panic.mkdir(parents=True)
            (w_panic / "klog.txt").write_text(
                "Darwin Kernel Version 24.6.0\n"
                "wifi-net: dhcp link#1 lost-discover first-out 1 out 6 (discover 5 request 1) in offer 1 nak 0 ack-after 18071 ms\n"
                "panic(cpu 0 caller 0xffffff8000001234): test panic\n",
                encoding="utf-8",
            )
            rep_p = zctl.verify_wave_dir(w_panic)
            self.assertEqual(rep_p["verdict"], "FAIL")
            self.assertFalse(rep_p["non_fatal_boot_dhcp_only"])
            self.assertIn("panic", rep_p["redline_categories"])

    def test_du584_report_waves_reads_verify_wave_json(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td) / "wave-v67"
            wd.mkdir(parents=True)
            (wd / "summary.json").write_text(json.dumps({"klog_bytes": 1500000}), encoding="utf-8")
            (wd / "verify-wave.json").write_text(
                json.dumps({
                    "verdict": "FAIL",
                    "redline_hits": 1,
                    "non_fatal_boot_dhcp_only": True,
                    "gpu_surface_anomalies": {"mps_assert_abort_count": 1},
                    "probes": {
                        "gfxprobe_checks": {"all_ok": True},
                        "fullsmoke_summary": {"passed": 9, "total": 9},
                    },
                }),
                encoding="utf-8",
            )
            rep = zctl.aggregate_wave_summaries(Path(td))
            self.assertEqual(rep["wave_count"], 1)
            w = rep["waves"][0]
            self.assertTrue(w["gfxprobe_all_ok"])
            self.assertEqual(w["fullsmoke"], "9/9")
            self.assertTrue(w["non_fatal_boot_dhcp_only"])
            self.assertEqual(w["mps_assert_abort_count"], 1)
            md = zctl.format_waves_markdown_zh(rep)
            self.assertIn("9/9", md)
            self.assertIn("仅启动DHCP慢恢复", md)
            self.assertIn("MPS断言=1", md)

    def test_du593_discover_host_prefers_dbg_host_with_tolerant_timeout(self) -> None:
        import os
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            src = Path(td)
            work = src / "work"
            work.mkdir(parents=True)
            (work / ".zizhan-dbg-host").write_text("192.0.2.55\n", encoding="utf-8")
            (work / ".zizhan-debugd-host").write_text("192.0.2.99\n", encoding="utf-8")
            seen_calls: list[tuple[str, float]] = []

            def fake_probe(ip: str, port: int = 8089, token: str = "", connect_timeout: float = 0.25) -> bool:
                seen_calls.append((ip, connect_timeout))
                return ip == "192.0.2.55"

            orig_probe = zctl._probe_debugd_live
            orig_arp = zctl._discover_arp_oui_rfc1918
            orig_env = os.environ.pop("ZIZHAN_HOST", None)
            try:
                zctl._probe_debugd_live = fake_probe
                zctl._discover_arp_oui_rfc1918 = lambda: []
                got = zctl.discover_host(src, require_live=True)
                self.assertEqual(got, "192.0.2.55")
                self.assertTrue(any(ip == "192.0.2.55" and t >= 1.0 for ip, t in seen_calls))
            finally:
                zctl._probe_debugd_live = orig_probe
                zctl._discover_arp_oui_rfc1918 = orig_arp
                if orig_env is not None:
                    os.environ["ZIZHAN_HOST"] = orig_env

    def test_du607_verify_wave_includes_camera_imx766_and_soak60_summary(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td) / "wave-soak60"
            wd.mkdir(parents=True)
            (wd / "klog.txt").write_text(
                "Darwin Kernel Version 24.6.0\n"
                "ZIZHAN_CAM_STREAM: IMX766 DIAG try=0 rdi0=0x813f90 bytes=0/0\n"
                "ZIZHAN_CAM_STREAM: IMX766 IFE0_DIAG2 mode=0 fifo=0x1 cur_addr=0x9f540040\n"
                "ZIZHAN_STANDBY_BW: sleep-sync-boost -> MM0=6247d09f:1\n"
                "[System Event] [100000000] [INFO] [Subsystem: iopmrd] [Event: Start Power State Trans.] (ON_STATE->SLEEP_STATE, 9->0, 0x40c2) gen 10, msg 5, tag 1\n"
                "[System Event] [109600000] [INFO] [Subsystem: iopmrd] [Event: Finish Power State Trans.] (ON_STATE->SLEEP_STATE, 9->0, 0x40c2) gen 10, msg 5, tag 1\n",
                encoding="utf-8",
            )
            (wd / "soak60-checkpoint.json").write_text(
                json.dumps({
                    "rounds_completed": 12,
                    "rounds_target": 12,
                    "series": [
                        {"round": 1, "batt_mv": 4400, "cpu_thermal_lvl": 0, "gpu_thermal_lvl": 0},
                        {"round": 12, "batt_mv": 4380, "cpu_thermal_lvl": 1, "gpu_thermal_lvl": 0},
                    ],
                }),
                encoding="utf-8",
            )
            rep = zctl.verify_wave_dir(wd)
            self.assertEqual(rep["verdict"], "PASS")
            self.assertTrue(rep["camera_imx766"]["imx766_rup_done_seen"])
            self.assertTrue(rep["camera_imx766"]["imx766_cur_addr_nonzero"])
            self.assertEqual(rep["soak60_summary"]["rounds_completed"], 12)
            self.assertEqual(rep["soak60_summary"]["batt_mv_delta"], -20)
            self.assertEqual(rep["soak60_summary"]["max_cpu_thermal_lvl"], 1)
            self.assertEqual(rep["sleep_health"]["sleep_sync_boost_count"], 1)
            self.assertEqual(rep["sleep_health"]["sleep_trans_count"], 1)
            self.assertAlmostEqual(rep["sleep_health"]["sleep_trans_max_s"], 0.5, places=2)
            self.assertEqual(rep["sleep_health"]["sleep_trans_unfinished"], 0)
            self.assertIsNone(rep["sleep_health"]["pmrd_hang"])
            self.assertEqual(rep["sleep_health"]["pmrd_slow_events"], [])

    def test_du648_verify_wave_forwards_pmrd_hang_and_slow_events(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td) / "wave-soak60-v23"
            wd.mkdir(parents=True)
            (wd / "klog.txt").write_text(
                "Darwin Kernel Version 24.6.0\n"
                "ZIZHAN_PMRD_SLOW: task_suspend pid=320 name=ZizhanCompatSuite ms=1420\n"
                "PMRD_HANG_RD: phase=0x14 traceData=0x0 powerState=9 diskSync=0 diskSyncMs=0 willNotifyStage=2 willNotifyMs=35001\n"
                "PMRD_HANG_SUSPEND: active=1 count=42 pid=320 name=ZizhanCompatSuite elapsed_ms=34990\n",
                encoding="utf-8",
            )
            rep = zctl.verify_wave_dir(wd)
            sh = rep["sleep_health"]
            self.assertIsInstance(sh["pmrd_hang"], dict)
            self.assertEqual(sh["pmrd_hang"]["suspend"]["name"], "ZizhanCompatSuite")
            self.assertEqual(len(sh["pmrd_slow_events"]), 1)

    def test_du698_verify_wave_e3_notify_wifi_dhcp_and_bo_pool(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td) / "wave-phase40-v68"
            wd.mkdir(parents=True)
            dhcp_ln = "PongWifi[6]: wifi-net: dhcp link#1 lost-discover first-out 1 out 6 (discover 5 request 1) in offer 1 nak 0 ack-after 17666 ms"
            (wd / "klog.txt").write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0",
                        dhcp_ln,
                        dhcp_ln,
                        "ZIZHAN_COMPAT_AUTO: notify_added id=du660-live-01 custom=1 err=none",
                        "ZIZHAN_COMPAT_NOTIFY: OK id=du660-live-02 title_len=14 body_len=26 silent=1",
                        "PONG GPU BO: m2 50 x 100 us (max 500) m3 80 x 200 us (max 800); pool 1024 MiB, in use 320 peak 512, pooled +50 fell back +0, scattered +0 (0 spans)",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            rep = zctl.verify_wave_dir(wd)
            self.assertTrue(rep["non_fatal_boot_dhcp_only"])
            self.assertTrue(rep["wifi_dhcp_health"]["boot_only_lost_discover"])
            self.assertEqual(rep["wifi_dhcp_health"]["runtime_lost_discover_links"], 0)
            self.assertEqual(rep["wifi_dhcp_health"]["summary_repeat_lines"], 1)
            self.assertEqual(rep["probes"]["e3_notify_ok_ids"], ["du660-live-01", "du660-live-02"])
            self.assertEqual(rep["gpu_bo_pool"]["peak_mib"], 512)
            # DU-709: default remains strict FAIL; opt-in allow_boot_dhcp_warn returns PASS_WITH_WARNINGS
            self.assertEqual(rep["verdict"], "FAIL")
            rep_warn = zctl.verify_wave_dir(wd, allow_boot_dhcp_warn=True)
            self.assertEqual(rep_warn["verdict"], "PASS_WITH_WARNINGS")

    def test_du709_verify_wave_e3_presented_and_outer_fold_power_probes(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td) / "wave-phase42"
            wd.mkdir(parents=True)
            (wd / "klog.txt").write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0",
                        "ZIZHAN_COMPAT_AUTO: notify_auth granted=1 custom=1 err=none",
                        "ZIZHAN_COMPAT_AUTO: notify_added id=du660-live-02 custom=1 err=none",
                        "ZIZHAN_COMPAT_AUTO: notify_will_present id=du660-live-02 title_utf8_bytes=18 body_utf8_bytes=32",
                        "ZIZHAN_OUTER_POWER: PASS target=on reason=fold-close rc=0 dbv=0x133 gpio87_edges=10 intf2_df=2 quarantine=0",
                        "ZIZHAN_OUTER_POWER: PASS target=off reason=fold-open rc=0 dbv=0x0 gpio87_edges=0 intf2_df=0 quarantine=0",
                        "ZIZHAN_OUTER_POWER: PASS target=on reason=fold-close rc=0 dbv=0x133 gpio87_edges=9 intf2_df=2 quarantine=0",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            rep = zctl.verify_wave_dir(wd)
            self.assertEqual(rep["verdict"], "PASS")
            self.assertEqual(rep["probes"]["e3_notify_ok_ids"], ["du660-live-02"])
            self.assertEqual(rep["probes"]["e3_notify_presented_ids"], ["du660-live-02"])
            self.assertEqual(rep["probes"]["outer_fold_power_pass_count"], 3)
            self.assertEqual(rep["probes"]["outer_fold_close_pass_count"], 2)

    def test_du713_scale_touch_coords(self) -> None:
        zctl = _load_zctl()
        self.assertEqual(zctl.scale_touch_coords(109, 71, 2), (218, 142))
        self.assertEqual(zctl.scale_touch_coords(1023, 528, 2), (2046, 1056))
        self.assertEqual(zctl.scale_touch_coords(500, 400, 1), (500, 400))
        with self.assertRaises(ValueError):
            zctl.scale_touch_coords(100, 100, 0)

    def test_du720_verify_wave_vrr_and_camera_sweep_probes(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td) / "wave-p43"
            wd.mkdir(parents=True)
            (wd / "klog.txt").write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0",
                        "PONG VRR: opt-in enabled (pong_vrr=1, idle=600ms, 120<->60 Hz)",
                        "PONG VRR: target=60 res=0 cur=60 to60=3 to120=2 skips=0 q=0",
                        "ZIZHAN_COMPAT_AUTO: camera_lens tag=4 running=1",
                        "ZIZHAN_COMPAT_AUTO: camera_lens tag=2 running=1",
                        "ZIZHAN_COMPAT_AUTO: camera_sweep 1x=960x720:48000 06x=960x720:49000 front=960x720:47000 pass=1",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            rep = zctl.verify_wave_dir(wd)
            self.assertEqual(rep["verdict"], "PASS")
            self.assertTrue(rep["vrr_health"]["enabled"])
            self.assertEqual(rep["vrr_health"]["to60_max"], 3)
            self.assertEqual(rep["vrr_health"]["to120_max"], 2)
            self.assertEqual(rep["vrr_health"]["errors"], 0)
            self.assertEqual(rep["probes"]["cam_sweep_pass_count"], 1)
            self.assertEqual(rep["probes"]["cam_lens_switch_count"], 2)

    def test_du729_verify_wave_unlock_observability(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            # Wave with multiple screenshots but zero unlock/open_url signals -> flags warning
            w_stuck = Path(td) / "wave-stuck"
            (w_stuck / "shots").mkdir(parents=True)
            img = b"\x89PNG\r\n\x1a\n" + b"\x33" * 10000
            (w_stuck / "shots" / "01.png").write_bytes(img)
            (w_stuck / "shots" / "02.png").write_bytes(img)
            (w_stuck / "klog.txt").write_text(
                "Darwin Kernel Version 24.6.0\n"
                "Pong UI18: open url zizhancompat://camera/sweep\n",
                encoding="utf-8",
            )
            rep_s = zctl.verify_wave_dir(w_stuck)
            self.assertEqual(rep_s["probes"]["unlock_accepted_count"], 0)
            self.assertEqual(rep_s["probes"]["open_url_dispatched_count"], 1)
            self.assertIn("no_unlock_observed_in_klog", rep_s["warnings"])

            # Wave with native home unlock -> no lockscreen warning
            w_ok = Path(td) / "wave-unlocked"
            (w_ok / "shots").mkdir(parents=True)
            (w_ok / "shots" / "01.png").write_bytes(img)
            (w_ok / "shots" / "02.png").write_bytes(img)
            (w_ok / "klog.txt").write_text(
                "Darwin Kernel Version 24.6.0\n"
                "Pong UI18: native home request accepted=1\n"
                "Pong UI18: main queue wake completed backlight=1 lockscreen=1\n",
                encoding="utf-8",
            )
            rep_ok = zctl.verify_wave_dir(w_ok)
            self.assertEqual(rep_ok["probes"]["unlock_accepted_count"], 2)
            self.assertNotIn("no_unlock_observed_in_klog", rep_ok["warnings"])

    def test_du734_verify_wave_sensors40_health(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td) / "wave-gm2"
            wd.mkdir(parents=True)
            (wd / "klog.txt").write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0",
                        "Zizhan sensors HID: gyro opened compass opened compass_type=2",
                        "ZIZHAN_COMPAT_SENSORS40: ok=1 sec=20 p1=100/98/90/80 tot=500/495/470/420 post_resumed=1",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            rep = zctl.verify_wave_dir(wd)
            self.assertEqual(rep["verdict"], "PASS")
            s40 = rep["sensors40_health"]
            self.assertTrue(s40["hid_compass_typed_mode"])
            self.assertEqual(s40["acc_max"], 500)
            self.assertEqual(s40["gyr_max"], 495)
            self.assertEqual(s40["mag_max"], 470)
            self.assertEqual(s40["dm_max"], 420)
            self.assertTrue(s40["post_resumed"])

    def test_du745_discover_host_overwrites_stale_cache_on_dhcp_change(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            src = Path(td)
            (src / "work").mkdir(parents=True)
            (src / "work/.zizhan-dbg-host").write_text("198.51.100.109\n", encoding="utf-8")
            (src / "work/.zizhan-debugd-host").write_text("198.51.100.109\n", encoding="utf-8")
            orig_probe = zctl._probe_debugd_live
            orig_arp = zctl._discover_arp_oui_rfc1918
            orig_pfx = zctl._parse_physical_en_prefixes
            orig_co = zctl.subprocess.check_output
            try:
                zctl._discover_arp_oui_rfc1918 = lambda: ["198.51.100.126"]
                zctl._parse_physical_en_prefixes = lambda _txt: []
                zctl.subprocess.check_output = lambda *a, **k: ""
                zctl._probe_debugd_live = lambda host, **_kw: host == "198.51.100.126"
                found = zctl.discover_host(src, port=8089, require_live=True)
                self.assertEqual(found, "198.51.100.126")
                self.assertEqual((src / "work/.zizhan-dbg-host").read_text(encoding="utf-8").strip(), "198.51.100.126")
                self.assertEqual((src / "work/.zizhan-debugd-host").read_text(encoding="utf-8").strip(), "198.51.100.126")
                # When no host answers live, require_live=True must return empty string (never stale cache)
                zctl._probe_debugd_live = lambda _host, **_kw: False
                self.assertEqual(zctl.discover_host(src, port=8089, require_live=True), "")
            finally:
                zctl._probe_debugd_live = orig_probe
                zctl._discover_arp_oui_rfc1918 = orig_arp
                zctl._parse_physical_en_prefixes = orig_pfx
                zctl.subprocess.check_output = orig_co

    def test_du754_verify_wave_exposes_defaulton_profile_audit(self) -> None:
        zctl = _load_zctl()
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td) / "wave-defaulton"
            wd.mkdir(parents=True)
            (wd / "klog.txt").write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0",
                        "ZIZHAN_DAILY: profile=1",
                        "ArmCpu: platform sleep hook installed (wake_after=0s)",
                        "PongBattery: in 4756mV 1450mA",
                        "ZIZHAN_SLPI: RUNNING",
                        "Zizhan sensors HID: gyro opened compass opened (legacy)",
                        "ZIZHAN_BT_PROBE: RUNNING mode=4",
                        "ZIZHAN_AUDIO_SERVICE: published capture=131072",
                        "ZIZHAN_AUDIO_PRM: RUNNING bounded90s no-codec-output=1",
                        "ZIZHAN_AUDIO_DAEMON: READY inflight=3 bound_s=0 amp=1 capture=1 audio_output=0",
                        "ZIZHAN_CAM_STREAM: registered raw10=1",
                        "PONG PANEL: timing switch to 120 Hz: 9 packets sent, rc 0, 5000 us",
                        "VPU-05 PASS",
                        "U-04 9983 MiB",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            rep = zctl.verify_wave_dir(wd)
            self.assertEqual(rep["verdict"], "PASS")
            audit = rep["defaulton_profile_audit"]
            self.assertEqual(audit["default_on_count"], audit["default_on_total"])
            self.assertTrue(audit["default_off_all_clean"])

    def test_phase60_zctl_resilience_cache_log_reload_report_and_http_disconnect(self) -> None:
        import socket

        zctl = _load_zctl()

        # 1. discover_host strips legacy ':8089' suffix from .zizhan-dbg-host
        with tempfile.TemporaryDirectory() as td:
            src = Path(td)
            (src / "work").mkdir(parents=True)
            (src / "work/.zizhan-dbg-host").write_text("192.0.2.55:8089\n", encoding="utf-8")
            seen_hosts: list[str] = []
            orig_probe = zctl._probe_debugd_live
            orig_arp = zctl._discover_arp_oui_rfc1918
            try:
                def fake_probe(h: str, **_kw) -> bool:
                    seen_hosts.append(h)
                    return h == "192.0.2.55"
                zctl._probe_debugd_live = fake_probe
                zctl._discover_arp_oui_rfc1918 = lambda: []
                got = zctl.discover_host(src, require_live=True)
                self.assertEqual(got, "192.0.2.55")
                self.assertEqual(seen_hosts, ["192.0.2.55"])
            finally:
                zctl._probe_debugd_live = orig_probe
                zctl._discover_arp_oui_rfc1918 = orig_arp

            # 2. report-waves returns rc=1 on EMPTY dir and flags corrupt summary.json as CORRUPT
            empty_dir = src / "empty"
            empty_dir.mkdir()
            cp_empty = subprocess.run(
                [sys.executable, str(ZCTL_PATH), "report-waves", str(empty_dir), "--json"],
                capture_output=True, text=True, check=False, timeout=15,
            )
            self.assertEqual(cp_empty.returncode, 1)
            self.assertEqual(json.loads(cp_empty.stdout)["overall_verdict"], "EMPTY")

            w_ok = src / "waves/w-ok"
            w_bad = src / "waves/w-bad"
            w_ok.mkdir(parents=True)
            w_bad.mkdir(parents=True)
            (w_ok / "summary.json").write_text(json.dumps({"triage_verdict": "PASS"}), encoding="utf-8")
            (w_bad / "summary.json").write_text("{corrupt", encoding="utf-8")
            cp_corrupt = subprocess.run(
                [sys.executable, str(ZCTL_PATH), "report-waves", str(src / "waves"), "--json"],
                capture_output=True, text=True, check=False, timeout=15,
            )
            self.assertEqual(cp_corrupt.returncode, 1)
            rep_c = json.loads(cp_corrupt.stdout)
            self.assertEqual(rep_c["overall_verdict"], "MIXED")
            self.assertTrue(any(w["verdict"] == "CORRUPT" for w in rep_c["waves"]), rep_c)

        # 3. cmd_log terminates cleanly on stalled next_seq == since < total_seq (no tight spin)
        stalled_calls = {"n": 0}

        class _StalledLogHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.path.startswith("/api/status"):
                    raw = json.dumps({"klog_total_bytes": 100, "pmsg_bytes": 0}).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if self.path.startswith("/api/klog"):
                    stalled_calls["n"] += 1
                    self.send_response(200)
                    self.send_header("X-Zizhan-Next-Seq", "0")
                    self.send_header("X-Zizhan-Total-Seq", "100")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

        srv_log = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StalledLogHandler)
        threading.Thread(target=srv_log.serve_forever, daemon=True).start()
        try:
            cp_log = subprocess.run(
                [sys.executable, str(ZCTL_PATH), "--host", "127.0.0.1", "--port", str(srv_log.server_address[1]),
                 "--no-keepalive", "log", "--since", "0"],
                capture_output=True, text=True, check=False, timeout=10,
            )
            self.assertEqual(cp_log.returncode, 0)
            self.assertEqual(stalled_calls["n"], 1)
        finally:
            srv_log.shutdown()
            srv_log.server_close()

        # 4. cmd_reload_ui reads rb0 BEFORE POST /api/reload-ui and immediately detects instant crash rollback
        rl_state = {"rollbacks": 0, "state": 0}

        class _InstantRollbackHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.path.startswith("/api/status"):
                    raw = json.dumps({"hot_ui_state": rl_state["state"], "hot_ui_rollbacks": rl_state["rollbacks"]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                clen = int(self.headers.get("Content-Length", "0"))
                if clen:
                    _ = self.rfile.read(clen)
                if self.path.startswith("/api/reload-ui"):
                    # Simulate immediate dyld crash + auto-rollback BEFORE /api/reload-ui even returns
                    rl_state["rollbacks"] += 1
                    rl_state["state"] = 0
                    raw = json.dumps({"ok": True, "bytes": clen, "sha256": "0" * 64, "state": "trial"}).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

        srv_rl = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _InstantRollbackHandler)
        threading.Thread(target=srv_rl.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                fake_dylib = Path(td) / "fake.dylib"
                fake_dylib.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 128)
                cp_rl = subprocess.run(
                    [sys.executable, str(ZCTL_PATH), "--host", "127.0.0.1", "--port", str(srv_rl.server_address[1]),
                     "--no-keepalive", "reload-ui", str(fake_dylib)],
                    capture_output=True, text=True, check=False, timeout=5,
                )
                self.assertNotEqual(cp_rl.returncode, 0)
                self.assertIn("HOT-UI ROLLED BACK AUTOMATICALLY", cp_rl.stderr)
        finally:
            srv_rl.shutdown()
            srv_rl.server_close()

        # 5. RemoteDisconnected (http.client.HTTPException) caught cleanly by _installer_http & ZizhanClient
        lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        lsock.bind(("127.0.0.1", 0))
        lsock.listen(4)
        drop_port = lsock.getsockname()[1]

        def _dropper() -> None:
            for _ in range(2):
                try:
                    c, _ = lsock.accept()
                    c.close()
                except OSError:
                    break

        t_drop = threading.Thread(target=_dropper, daemon=True)
        t_drop.start()
        try:
            code, err = zctl._installer_http("127.0.0.1", drop_port, "GET", "/status", timeout=3.0)
            self.assertEqual(code, 0)
            self.assertTrue(len(err) > 0)
            cli = zctl.ZizhanClient("127.0.0.1", drop_port, "", timeout=3.0)
            with self.assertRaises(SystemExit):
                cli.request("GET", "/api/status")
        finally:
            lsock.close()
            t_drop.join(timeout=2)

        # 6. app-preflight.py remote() properly quotes piped command for strict POSIX su -c
        ap_spec = importlib.util.spec_from_file_location("app_preflight_p60", REPO / "tools/zizhan/mac/app-preflight.py")
        assert ap_spec and ap_spec.loader
        sys.path.insert(0, str(REPO / "tools/zizhan/mac"))
        ap_mod = importlib.util.module_from_spec(ap_spec)
        ap_spec.loader.exec_module(ap_mod)
        captured_cmd: list[list[str]] = []
        orig_co = ap_mod.subprocess.check_output
        try:
            def fake_co(cmd, **kw):
                captured_cmd.append(list(cmd))
                return b"ok\n"
            ap_mod.subprocess.check_output = fake_co
            ap_mod.remote("dd if=/dev/x bs=4096 | sha256sum")
            self.assertEqual(len(captured_cmd), 1)
            self.assertEqual(captured_cmd[0][-1], "su -c 'dd if=/dev/x bs=4096 | sha256sum'")
        finally:
            ap_mod.subprocess.check_output = orig_co

    def test_phase68_health_analyticsd_non_blocking_vs_core_daemon_fail(self) -> None:
        zctl = _load_zctl()
        st = {
            "uptime_ms": 91000,
            "klog_total_bytes": 4096,
            "pmsg_bytes": 128,
            "autoreset_rem_s": 359,
            "autoreset_pings": 68,
            "batt_soc_pct": 100,
            "batt_mv": 4372,
            "batt_ma": 0,
            "batt_charging": 0,
            "lid_closed": 0,
            "hall_override": -1,
            "outer_active_view": 0,
            "outer_w": 1080,
            "outer_h": 2520,
            "inner_display_pwr": 1,
            "zc_flipped_tag": 911,
            "inner_w": 2160,
            "inner_h": 1916,
            "cpu_thermal_lvl": 0,
            "gpu_thermal_lvl": 0,
            "user_present": False,
            "hot_ui_state": 0,
            "hot_ui_sb_execs": 0,
            "hot_ui_rollbacks": 0,
        }
        analytics_klog = "\n".join(
            [
                "Darwin Kernel Version 24.6.0",
                "com.apple.xpc.launchd|2026-12-14 19:26:17.712908 (system/com.apple.analyticsd [77]) <Notice>: exited due to SIGSEGV | sent by exc handler[77], ran for 14832ms",
                "com.apple.xpc.launchd|2026-12-14 19:26:22.673524 (system/com.apple.analyticsd [248]) <Notice>: exited due to SIGSEGV | sent by exc handler[248], ran for 4955ms",
                "com.apple.xpc.launchd|2026-12-14 19:26:29.526409 (system/com.apple.analyticsd [272]) <Notice>: exited due to SIGSEGV | sent by exc handler[272], ran for 6813ms",
                "com.apple.xpc.launchd|2026-12-14 19:26:29.526710 (system/com.apple.analyticsd) <Notice>: Service only ran for 6 seconds. Pushing respawn out by 4 seconds.",
            ]
        ).encode("utf-8")
        rep_ok = zctl.build_health_report(st, analytics_klog, label="wave1-analyticsd")
        self.assertEqual(rep_ok["verdict"], "PASS")
        self.assertEqual(rep_ok["crash_count"], 3)
        self.assertEqual(rep_ok["blocking_crash_count"], 0)
        self.assertEqual(rep_ok["telemetry_bg_crash_count"], 3)
        self.assertEqual(rep_ok["daemon_crash_breakdown"]["ui_core_hits"], 0)
        self.assertEqual(rep_ok["daemon_crash_breakdown"]["telemetry_bg_hits"], 3)
        human = zctl.format_health_human(rep_ok)
        self.assertIn("verdict=PASS", human)
        self.assertIn("Daemon split:  ui_core=0 telemetry_bg=3 (non-blocking)", human)
        self.assertIn("TELEMETRY_BG_CRASH", human)

        # Core daemon crash MUST still fail health
        core_klog = analytics_klog + (
            b"\ncom.apple.xpc.launchd|2026-12-14 19:26:30.100000 (system/com.apple.backboardd [43]) <Notice>: exited due to SIGSEGV | ran for 9000ms\n"
        )
        rep_bad = zctl.build_health_report(st, core_klog, label="core-crash")
        self.assertEqual(rep_bad["verdict"], "FAIL")
        self.assertEqual(rep_bad["blocking_crash_count"], 1)
        self.assertEqual(rep_bad["daemon_crash_breakdown"]["ui_core_hits"], 1)

    def test_task26_daemon_split_suffix_blocking_matrix(self) -> None:
        zctl = _load_zctl()

        def human(ui: int, tb: int, blocking: int) -> str:
            return zctl.format_health_human(
                {
                    "verdict": "PASS" if blocking == 0 else "FAIL",
                    "status": {},
                    "klog_bytes": 1,
                    "crash_count": ui + tb,
                    "blocking_crash_count": blocking,
                    "daemon_crash_breakdown": {"ui_core_hits": ui, "telemetry_bg_hits": tb},
                    "crashes": [],
                }
            )

        h = human(0, 3, 0)
        self.assertIn("Daemon split:  ui_core=0 telemetry_bg=3 (non-blocking)", h)
        h = human(0, 3, 2)  # Phase 80: foreground (non-daemon) app crash behind a telemetry-only split
        self.assertIn("Daemon split:  ui_core=0 telemetry_bg=3 (blocking=2)", h)
        self.assertNotIn("(non-blocking)", h)
        h = human(1, 0, 1)
        self.assertIn("Daemon split:  ui_core=1 telemetry_bg=0 (blocking=1)", h)
        self.assertNotIn("(non-blocking)", h)
        # ui_core hit without a blocking crash card is still not harmless.
        h = human(2, 0, 0)
        self.assertIn("(blocking=0)", h)
        self.assertNotIn("(non-blocking)", h)
        # Prefix contract used by every wave script regex.
        import re

        for ui, tb, bl in ((0, 3, 0), (0, 3, 2), (1, 0, 1)):
            m = re.search(r"Daemon split:\s*ui_core=(\d+)\s+telemetry_bg=(\d+)", human(ui, tb, bl))
            self.assertIsNotNone(m)
            self.assertEqual((int(m.group(1)), int(m.group(2))), (ui, tb))
        # No daemon crash at all: no split line.
        self.assertNotIn("Daemon split", human(0, 0, 0))

    @staticmethod
    def _task26_klog(*, stall: bool, maps_mib: int | None, guard: bool) -> bytes:
        lines = ["Darwin Kernel Version 24.6.0"]
        samples = ((1000, 100), (2000, 1100), (3000, 2100)) if stall else ((1000, 100), (2000, 180), (3000, 260))
        lines += [
            f"PONG ZC main: frames {fr} in-place 0, fence wait avg 10 max 20 us (timeouts 0, mode 2 saved {sv})"
            for fr, sv in samples
        ]
        if maps_mib is not None:
            lines.append(f"PONG ADRENO: client Maps slot 3 window {maps_mib} MiB")
        if guard:
            lines += [
                "Pong UI18: MobileSafari SyncAgent UAF guard installed on -[SyncAgentClient fetchSyncState]",
                "Pong UI18: MobileSafari SyncAgent UAF guard installed on -[SyncAgentClient beginSync]",
            ]
        return ("\n".join(lines) + "\n").encode("latin-1")

    def test_task32_health_report_live_window_probe_rendering(self) -> None:
        zctl = _load_zctl()
        st = {"uptime_ms": 1000, "klog_total_bytes": 1}
        base = self._task26_klog(stall=False, maps_mib=384, guard=False).decode("latin-1")
        wm = (
            "PONG ADRENO: client Maps slot 3 watermark 100% peak 383/384 MiB live {live} MiB "
            "live_peak {lp} MiB objs 20/30 refused 1 last_req 4096\n"
            "PONG ADRENO: client Maps closed slot 3 peak 383 of 384 MiB "
            "(live_peak {lp} MiB objs_peak 30 refused 1 overflow 0)\n"
        )
        for lp, diag in ((360, "TRUE_LIVE_DEMAND"), (140, "FRAGMENTATION_OR_DEFERRED_REAP")):
            klog = (base + wm.format(live=lp - 10, lp=lp)).encode("latin-1")
            rep = zctl.build_health_report(st, klog, "t32")
            self.assertEqual(rep["gpu_window_slots"]["live_window_probe"]["maps_diagnosis"], diag)
            human = zctl.format_health_human(rep)
            self.assertIn(f"DU-176 Maps:   OK_384 window=384 MiB live_probe={diag} (Maps live_peak={lp} MiB)", human)
            md = zctl.format_triage_markdown(rep, source_name="t32.txt")
            self.assertIn("| DU-176 Maps window | `OK_384 (384 MiB)` |", md)
            self.assertIn(f"| DU-176 Maps live probe | `live_probe={diag} (Maps live_peak={lp} MiB)` |", md)
        # Legacy log (no v65 data): output byte-identical to the pre-task32 rendering, no live_probe text.
        legacy = zctl.build_health_report(st, base.encode("latin-1"), "t32-legacy")
        self.assertFalse(legacy["gpu_window_slots"]["live_window_probe"]["observed"])
        human_l = zctl.format_health_human(legacy)
        self.assertIn("DU-176 Maps:   OK_384 window=384 MiB", human_l)
        self.assertNotIn("live_probe", human_l)
        self.assertNotIn("live probe", zctl.format_triage_markdown(legacy, source_name="t32.txt"))

    def test_task26_health_report_guard_telemetry_and_strict_stall(self) -> None:
        zctl = _load_zctl()
        st = {"uptime_ms": 1000, "klog_total_bytes": 1}
        stalled = self._task26_klog(stall=True, maps_mib=384, guard=True)
        legacy = self._task26_klog(stall=False, maps_mib=256, guard=False)

        # Default: stall is a warning only (verdict PASS); backward-compatible positional call still works.
        rep = zctl.build_health_report(st, stalled, "t26")
        self.assertEqual(rep["verdict"], "PASS")
        self.assertFalse(rep["strict_compositor_stall"])
        self.assertTrue(rep["compositor_stall"]["detected"])
        self.assertFalse(rep["compositor_stall"]["gate_failed"])
        self.assertEqual(rep["gpu_window_slots"]["maps_status"], "OK_384")
        self.assertEqual(rep["safari_sync_guard"]["status"], "ARMED")
        self.assertEqual(rep["safari_sync_guard"]["error3_count"], 0)
        json.dumps(rep)

        # Strict: same klog fails the gate.
        rep_strict = zctl.build_health_report(st, stalled, "t26", strict_compositor_stall=True)
        self.assertEqual(rep_strict["verdict"], "FAIL")
        self.assertTrue(rep_strict["strict_compositor_stall"])
        self.assertTrue(rep_strict["compositor_stall"]["gate_failed"])

        # Strict never fails a clean stream; legacy Maps window / absent guard are reported.
        rep_legacy = zctl.build_health_report(st, legacy, "t26", strict_compositor_stall=True)
        self.assertEqual(rep_legacy["verdict"], "PASS")
        self.assertFalse(rep_legacy["compositor_stall"]["detected"])
        self.assertEqual(rep_legacy["gpu_window_slots"]["maps_status"], "LEGACY_256")
        self.assertEqual(rep_legacy["safari_sync_guard"]["status"], "ABSENT")

        human = zctl.format_health_human(rep_strict)
        self.assertIn("Compositor:    stall=", human)
        self.assertIn("gate_failed=True", human)
        self.assertIn("DU-176 Maps:   OK_384 window=384 MiB", human)
        self.assertIn("Safari guard:  ARMED slots=2 error3=0", human)
        human_legacy = zctl.format_health_human(rep_legacy)
        self.assertIn("DU-176 Maps:   LEGACY_256 window=256 MiB", human_legacy)
        self.assertIn("Safari guard:  ABSENT", human_legacy)

        md = zctl.format_triage_markdown(rep_strict, source_name="t26.txt")
        self.assertIn("| Compositor stall | `detected=True", md)
        self.assertIn("gate_failed=True` |", md)
        self.assertIn("| DU-176 Maps window | `OK_384 (384 MiB)` |", md)
        self.assertIn("| Safari sync guard | `ARMED error3=0` |", md)
        # Reports without telemetry (older schema) still render.
        self.assertNotIn("Compositor stall", zctl.format_triage_markdown({"verdict": "PASS"}))

    def test_task26_safari_guard_telemetry_degrades_to_error(self) -> None:
        zctl = _load_zctl()
        orig = zctl._load_sibling_module

        def boom(name: str):
            if name == "zizhan-telemetry-snap.py":
                raise RuntimeError("telemetry-snap unavailable")
            return orig(name)

        zctl._load_sibling_module = boom
        try:
            rep = zctl.build_health_report({}, self._task26_klog(stall=False, maps_mib=384, guard=True), "t26")
        finally:
            zctl._load_sibling_module = orig
        self.assertEqual(rep["verdict"], "PASS")
        self.assertEqual(rep["safari_sync_guard"]["status"], "ERROR")
        self.assertIn("telemetry-snap unavailable", rep["safari_sync_guard"]["error"])
        self.assertEqual(rep["gpu_window_slots"]["maps_status"], "OK_384")
        self.assertIn("Safari guard:  ERROR", zctl.format_health_human(rep))

    def test_task26_cli_triage_and_verify_wave_strict_compositor_stall(self) -> None:
        zctl = _load_zctl()
        parser = zctl.build_parser()
        for sub, extra in (("health", []), ("triage", ["k.txt"]), ("verify-wave", ["d"])):
            self.assertFalse(parser.parse_args([sub, *extra]).strict_compositor_stall, sub)
            self.assertTrue(parser.parse_args([sub, *extra, "--strict-compositor-stall"]).strict_compositor_stall, sub)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stalled = root / "stalled.txt"
            stalled.write_bytes(self._task26_klog(stall=True, maps_mib=384, guard=True))
            clean = root / "clean.txt"
            clean.write_bytes(self._task26_klog(stall=False, maps_mib=256, guard=False))
            md_path = root / "out" / "triage.md"

            def run(*argv: str) -> subprocess.CompletedProcess:
                return subprocess.run(
                    [sys.executable, str(ZCTL_PATH), *argv], capture_output=True, text=True, timeout=120
                )

            r = run("triage", str(stalled))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("verdict=PASS", r.stdout)
            self.assertIn("Compositor:    stall=", r.stdout)
            self.assertIn("DU-176 Maps:   OK_384", r.stdout)
            self.assertIn("Safari guard:  ARMED", r.stdout)
            r = run("triage", str(stalled), "--strict-compositor-stall", "--md", str(md_path))
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("verdict=FAIL", r.stdout)
            self.assertIn("gate_failed=True", r.stdout)
            self.assertIn("gate_failed=True", md_path.read_text(encoding="utf-8"))
            r = run("triage", str(clean), "--strict-compositor-stall", "--json")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            doc = json.loads(r.stdout)
            self.assertEqual(doc["gpu_window_slots"]["maps_status"], "LEGACY_256")
            self.assertEqual(doc["safari_sync_guard"]["status"], "ABSENT")
            self.assertFalse(doc["compositor_stall"]["detected"])

            # verify-wave: same gate through the wave directory entry point.
            wave = root / "wave"
            wave.mkdir()
            (wave / "klog.txt").write_bytes(stalled.read_bytes())
            rep = zctl.verify_wave_dir(wave)
            self.assertEqual(rep["verdict"], "PASS")
            self.assertTrue(rep["compositor_stall"]["detected"])
            self.assertEqual(rep["safari_sync_guard"]["status"], "ARMED")
            rep_strict = zctl.verify_wave_dir(wave, strict_compositor_stall=True)
            self.assertEqual(rep_strict["verdict"], "FAIL")
            self.assertTrue(rep_strict["compositor_stall"]["gate_failed"])
            r = run("verify-wave", str(wave), "--strict-compositor-stall")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("Compositor:    stall=", r.stdout)

    def test_phase82_zctl_and_app_preflight_hardening(self) -> None:
        zctl = _load_zctl()
        # 1. format_status_human tolerates explicit None fields without TypeError
        human = zctl.format_status_human(
            {
                "uptime_ms": None,
                "lid_closed": None,
                "hall_override": None,
                "outer_active_view": None,
                "hot_ui_state": None,
            }
        )
        self.assertIn("Uptime:        0s", human)
        self.assertIn("lid=unknown", human)

        # 2. verify_wave_dir recognizes both .png and .jpg screenshots
        with tempfile.TemporaryDirectory() as td:
            wdir = Path(td) / "wave-p82"
            sdir = wdir / "shots"
            sdir.mkdir(parents=True)
            (wdir / "klog.txt").write_text("[    1.000] PongWifi: runtime ip=198.51.100.2\n", encoding="utf-8")
            (sdir / "01.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 2048)
            (sdir / "02.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 2048)
            rep = zctl.verify_wave_dir(wdir)
            self.assertEqual(rep["shot_count"], 2)
            self.assertEqual(rep["valid_shot_count"], 2)

            # 3. _atomic_write_text & _save_host_caches produce exact content with no leftover tmp
            zctl._save_host_caches(Path(td), "198.51.100.42")
            self.assertEqual((Path(td) / "work/.zizhan-dbg-host").read_text(encoding="utf-8"), "198.51.100.42\n")
            self.assertEqual((Path(td) / "work/.zizhan-debugd-host").read_text(encoding="utf-8"), "198.51.100.42\n")
            leftovers = [p.name for p in (Path(td) / "work").iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

        # 4. cmd_install rejects non-object JSON /status cleanly (rc=2, no AttributeError)
        class _ListStatusHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:
                return

            def do_GET(self) -> None:
                raw = b"[]"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ListStatusHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                ipa = Path(td) / "a.ipa"
                ipa.write_bytes(b"PK\x03\x04")
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(ZCTL_PATH),
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--no-keepalive",
                        "install",
                        "--no-launch",
                        "--installer-port",
                        str(port),
                        str(ipa),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=15,
                )
                self.assertEqual(proc.returncode, 2)
                self.assertIn("non-object JSON", proc.stderr)
        finally:
            srv.shutdown()
            srv.server_close()

        # 5. app-preflight.py helpers: conflict list covers modern runners without self-blocking os-trial-edit,
        # temperature/manifest parsing raises RuntimeError cleanly, atomic output works.
        ap_spec = importlib.util.spec_from_file_location("app_preflight_p82", REPO / "tools/zizhan/mac/app-preflight.py")
        assert ap_spec and ap_spec.loader
        if str(REPO / "tools/zizhan/mac") not in sys.path:
            sys.path.insert(0, str(REPO / "tools/zizhan/mac"))
        ap_mod = importlib.util.module_from_spec(ap_spec)
        ap_spec.loader.exec_module(ap_mod)
        self.assertIn("post-replug-orchestrator.py", ap_mod.ACTIVE_CONFLICT_MARKERS)
        self.assertIn("run-wave-", ap_mod.ACTIVE_CONFLICT_MARKERS)
        self.assertNotIn("os-trial-edit.py", ap_mod.ACTIVE_CONFLICT_MARKERS)
        self.assertEqual(ap_mod._parse_battery_temperature("  level: 100\n  temperature: 265\n"), 265)
        with self.assertRaises(RuntimeError):
            ap_mod._parse_battery_temperature("  level: 100\n")
        with self.assertRaises(RuntimeError):
            ap_mod._parse_backup_records("bad_row_only_two_cols\tdev\n")
        recs = ap_mod._parse_backup_records("boot_a\t/dev/block/sde\t134217728\t" + ("a" * 64) + "\n")
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0][2], 134217728)

    def test_rq7_app_preflight_boundary_guards(self) -> None:
        """RQ7: Offline boundary guards for app-preflight.py (malformed JSON, path traversal, missing chunks, truncation)."""
        import hashlib
        import os

        ap_spec = importlib.util.spec_from_file_location("app_preflight_rq7", REPO / "tools/zizhan/mac/app-preflight.py")
        assert ap_spec and ap_spec.loader
        if str(REPO / "tools/zizhan/mac") not in sys.path:
            sys.path.insert(0, str(REPO / "tools/zizhan/mac"))
        ap = importlib.util.module_from_spec(ap_spec)
        ap_spec.loader.exec_module(ap)

        h_ok = "a" * 64
        chunk = ap.install.CHUNK
        os_size = chunk + 4096  # spans 2 chunks: OS:0 and OS:<chunk>

        def make_valid_triplet(os_img_path: str) -> tuple[dict, dict, dict]:
            layout = {
                "image_bytes": 4 * chunk,
                "windows": [
                    {"name": "OS", "offset": 1 << 20, "size": os_size, "sha256": h_ok, "image": os_img_path},
                    {"name": "Data", "offset": 2 * chunk, "size": chunk, "sha256": "b" * 64},
                ],
            }
            state = {
                "file": "/data/hackios/root-64g.img",
                "base": 87919104 * 4096,
                "file_bytes": 4 * chunk,
                "manifest": True,
                "done": {
                    "OS:0": "1" * 64,
                    f"OS:{chunk}": "2" * 64,
                    "Data:0": "3" * 64,
                },
            }
            klog = {
                "file": "/data/hackios/klog.bin",
                "base": 4096 * 1024,
                "bytes": 64 * 1024 * 1024,
            }
            return layout, state, klog

        # 1. _load_json_object rejects missing, corrupt, and non-object JSON
        with tempfile.TemporaryDirectory(prefix="zizhan-ap-rq7-") as td:
            td_p = Path(td)
            with self.assertRaises(RuntimeError):
                ap._load_json_object(td_p / "missing.json", "missing")
            (td_p / "bad.json").write_text('{"a": ', encoding="utf-8")
            with self.assertRaises(RuntimeError):
                ap._load_json_object(td_p / "bad.json", "bad")
            (td_p / "list.json").write_text("[]", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                ap._load_json_object(td_p / "list.json", "list")

            # 2. _validate_pinned_path blocks traversal ('..', '.', '..' inside path) and non-str
            self.assertEqual(ap._validate_pinned_path("/data/hackios/root-64g.img", "root"), "/data/hackios/root-64g.img")
            for bad_p in ("/data/hackios/..", "/data/hackios/.", "/data/hackios/../evil", "/tmp/root.img", None, 123):
                with self.assertRaises(RuntimeError):
                    ap._validate_pinned_path(bad_p, "root")

            # 3. _validate_backup_inventory rejects '..' (which bypasses Path('..').name != '..') and errors.txt
            bdir = td_p / "backup"
            bdir.mkdir()
            (bdir / "errors.txt").write_text("", encoding="utf-8")
            (bdir / "boot_a.img.gz").write_bytes(b"gz")
            (bdir / "manifest.tsv").write_text(f"boot_a\t/dev/block/sde\t4096\t{h_ok}\n", encoding="utf-8")
            self.assertEqual(len(ap._validate_backup_inventory(bdir)), 1)
            (bdir / "manifest.tsv").write_text(f"..\t/dev/block/sde\t4096\t{h_ok}\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                ap._validate_backup_inventory(bdir)
            (bdir / "manifest.tsv").write_text(f"a/b\t/dev/block/sde\t4096\t{h_ok}\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                ap._validate_backup_inventory(bdir)

            # 4. _validate_trial_metadata catches missing OS chunk, malformed chunk hash, bool-as-int, overlap, offset=0, OOB
            lay, st, kl = make_valid_triplet(str(td_p / "os.cdr"))
            wins, osw, rf, kf = ap._validate_trial_metadata(lay, st, kl)
            self.assertEqual(len(wins), 2)
            self.assertEqual(osw["name"], "OS")
            self.assertEqual(rf, "/data/hackios/root-64g.img")
            self.assertEqual(kf, "/data/hackios/klog.bin")

            # Missing OS chunk even when manifest=True
            st_miss = json.loads(json.dumps(st))
            del st_miss["done"][f"OS:{chunk}"]
            with self.assertRaisesRegex(RuntimeError, "missing OS chunk"):
                ap._validate_trial_metadata(lay, st_miss, kl)

            # Malformed OS chunk hash
            st_bad_h = json.loads(json.dumps(st))
            st_bad_h["done"]["OS:0"] = "not-a-sha256"
            with self.assertRaisesRegex(RuntimeError, "malformed OS chunk"):
                ap._validate_trial_metadata(lay, st_bad_h, kl)

            # Boolean masquerading as int in state['base']
            st_bool = json.loads(json.dumps(st))
            st_bool["base"] = True
            with self.assertRaisesRegex(RuntimeError, "must be an integer"):
                ap._validate_trial_metadata(lay, st_bool, kl)

            # Window at offset=0 (would overwrite SHNGROOT manifest block 0)
            lay_off0 = json.loads(json.dumps(lay))
            lay_off0["windows"][0]["offset"] = 0
            with self.assertRaisesRegex(RuntimeError, "not valid and 4096-byte aligned"):
                ap._validate_trial_metadata(lay_off0, st, kl)

            # Overlapping windows
            lay_ov = json.loads(json.dumps(lay))
            lay_ov["windows"][1]["offset"] = 1 << 20
            with self.assertRaisesRegex(RuntimeError, "overlap"):
                ap._validate_trial_metadata(lay_ov, st, kl)

            # Window exceeding pinned file bounds
            lay_oob = json.loads(json.dumps(lay))
            lay_oob["windows"][1]["offset"] = 3 * chunk + 4096
            with self.assertRaisesRegex(RuntimeError, "exceeds pinned root file bounds"):
                ap._validate_trial_metadata(lay_oob, st, kl)

            # 5. _parse_pinalloc_extents rejects truncated/malformed/negative EXT lines
            self.assertEqual(ap._parse_pinalloc_extents("EXT 0 4096 8192 0\n"), [(0, 4096, 8192, 0)])
            for bad_map in ("EXT 0 4096\n", "EXT 0 bad 8192 0\n", "EXT 0 4096 0 0\n", "EXT -1 4096 8192 0\n"):
                with self.assertRaises(RuntimeError):
                    ap._parse_pinalloc_extents(bad_map)

            # 6. _verify_optional_trial_plan verifies init_sha256 when recorded
            tdir = td_p / "trial-plan"
            tdir.mkdir()
            ap._verify_optional_trial_plan(tdir)  # absent prepared-only.json is allowed
            (tdir / "prepared-only.json").write_text("{broken", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                ap._verify_optional_trial_plan(tdir)
            init_bytes = b"fake-init-bytes"
            init_sha = hashlib.sha256(init_bytes).hexdigest()
            (tdir / "prepared-only.json").write_text(json.dumps({"init_sha256": init_sha}), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "init binary is missing"):
                ap._verify_optional_trial_plan(tdir)
            (tdir / "init").write_bytes(b"tampered")
            with self.assertRaisesRegex(RuntimeError, "Candidate init identity differs"):
                ap._verify_optional_trial_plan(tdir)
            (tdir / "init").write_bytes(init_bytes)
            ap._verify_optional_trial_plan(tdir)

            # 7. End-to-end mocked main(): detects truncated local OS image and truncated manifest readback
            src_root = td_p / "zsrc"
            trial_name = "rq7-mock-trial"
            tr_dir = src_root / "work/userland-22H374" / trial_name
            tr_dir.mkdir(parents=True)
            ui_bytes = b"UI_BIN"
            hlp_bytes = b"HLP_BIN"
            os_bytes = b"O" * 8192
            ui_sha = hashlib.sha256(ui_bytes).hexdigest()
            hlp_sha = hashlib.sha256(hlp_bytes).hexdigest()
            os_sha = hashlib.sha256(os_bytes).hexdigest()
            (tr_dir / "libpong-ui.dylib").write_bytes(ui_bytes)
            (tr_dir / "wifi-service18").write_bytes(hlp_bytes)
            os_img = tr_dir / "os.cdr"
            os_img.write_bytes(os_bytes)
            base_b = 87919104 * 4096
            fbytes = 4 << 20
            lay_e2e = {
                "image_bytes": fbytes,
                "windows": [{"name": "OS", "offset": 1 << 20, "size": len(os_bytes), "sha256": os_sha, "image": str(os_img)}],
            }
            st_e2e = {
                "file": "/data/hackios/root-64g.img",
                "base": base_b,
                "file_bytes": fbytes,
                "manifest": True,
                "done": {"OS:0": os_sha},
            }
            kl_e2e = {"file": "/data/hackios/klog.bin", "base": 1 << 20, "bytes": 1 << 20}
            (tr_dir / "ufs-layout.json").write_text(json.dumps(lay_e2e), encoding="utf-8")
            (tr_dir / "resume-install.json").write_text(json.dumps(st_e2e), encoding="utf-8")
            (src_root / "klog.json").write_text(json.dumps(kl_e2e), encoding="utf-8")
            bdir2 = td_p / "bkp2"
            bdir2.mkdir()
            (bdir2 / "errors.txt").write_text("", encoding="utf-8")
            (bdir2 / "boot_a.img.gz").write_bytes(b"gz")
            (bdir2 / "manifest.tsv").write_text(f"boot_a\t/dev/block/sde\t4096\t{h_ok}\n", encoding="utf-8")

            expected_manifest = ap.install.manifest(lay_e2e["windows"], base_b, fbytes)
            manifest_return = {"data": expected_manifest}

            orig_run = ap.run
            orig_remote = ap.remote
            orig_co = ap.subprocess.check_output
            orig_srun = ap.subprocess.run
            orig_argv = list(sys.argv)
            orig_env = os.environ.get("ZIZHAN_SRC")
            try:
                def fake_run(cmd, timeout=30):
                    if cmd[0] == "ps":
                        return "1 /sbin/launchd"
                    if "get-state" in cmd:
                        return "device"
                    if "ro.product.device" in cmd:
                        return "zizhan"
                    if "sys.boot_completed" in cmd:
                        return "1"
                    if "battery" in cmd:
                        return "  temperature: 260\n"
                    if "rev-parse" in cmd:
                        return "deadbeef"
                    if "status" in cmd:
                        return ""
                    return ""

                def fake_remote(cmd, timeout=30):
                    if "map /data/hackios/root-64g.img" in cmd:
                        return f"EXT 0 {base_b} {fbytes} 0"
                    if "map /data/hackios/klog.bin" in cmd:
                        return f"EXT 0 {1 << 20} {1 << 20} 0"
                    if "sha256sum" in cmd:
                        return f"{os_sha}  -"
                    return ""

                ap.run = fake_run
                ap.remote = fake_remote
                ap.subprocess.check_output = lambda cmd, timeout=30: manifest_return["data"]
                ap.subprocess.run = lambda *a, **kw: subprocess.CompletedProcess(a[0], 0)
                os.environ["ZIZHAN_SRC"] = str(src_root)

                # 7a. Full happy-path PASS writes atomic JSON
                out_ok = td_p / "ok.json"
                sys.argv = [
                    "app-preflight.py", "--trial", trial_name, "--backup", str(bdir2),
                    "--expected-ui", ui_sha, "--expected-helper", hlp_sha, "--out", str(out_ok),
                ]
                ap.main()
                res_doc = json.loads(out_ok.read_text(encoding="utf-8"))
                self.assertEqual(res_doc["result"], "PASS")
                self.assertTrue(res_doc["live_os_verified"])

                # 7b. Truncated manifest readback (< 4096 bytes) raises clear RuntimeError
                manifest_return["data"] = expected_manifest[:512]
                out_trunc = td_p / "trunc.json"
                sys.argv = [
                    "app-preflight.py", "--trial", trial_name, "--backup", str(bdir2),
                    "--expected-ui", ui_sha, "--expected-helper", hlp_sha, "--out", str(out_trunc),
                ]
                with self.assertRaisesRegex(RuntimeError, "readback truncated"):
                    ap.main()
                self.assertFalse(out_trunc.exists())

                # 7c. Truncated local OS image fails size check before device touch
                manifest_return["data"] = expected_manifest
                os_img.write_bytes(os_bytes[:4096])
                out_sz = td_p / "sz.json"
                sys.argv = [
                    "app-preflight.py", "--trial", trial_name, "--backup", str(bdir2),
                    "--expected-ui", ui_sha, "--expected-helper", hlp_sha, "--out", str(out_sz),
                ]
                with self.assertRaisesRegex(RuntimeError, "size differs"):
                    ap.main()
                self.assertFalse(out_sz.exists())
            finally:
                ap.run = orig_run
                ap.remote = orig_remote
                ap.subprocess.check_output = orig_co
                ap.subprocess.run = orig_srun
                sys.argv = orig_argv
                if orig_env is None:
                    os.environ.pop("ZIZHAN_SRC", None)
                else:
                    os.environ["ZIZHAN_SRC"] = orig_env

    def test_uat39_host_png_encode_large_frame_and_shot_telemetry(self) -> None:
        import struct
        import zlib

        zctl = _load_zctl()

        # 1. Large synthetic 1080x958 frame (inner 2:1 scale) with padded stride -> pixel-exact PNG round-trip
        w, h = 1080, 958
        stride = w * 4 + 32
        bgra = bytearray(h * stride)
        # Fill distinct synthetic pattern across rows + corners
        row_tpl = bytearray(w * 4)
        for x in range(w):
            row_tpl[x * 4 + 0] = (x * 3) & 0xFF  # B
            row_tpl[x * 4 + 1] = (x * 5) & 0xFF  # G
            row_tpl[x * 4 + 2] = (x * 7) & 0xFF  # R
            row_tpl[x * 4 + 3] = 0x11            # non-FF alpha must normalize to 0xFF
        for y in range(h):
            off = y * stride
            bgra[off : off + w * 4] = row_tpl
            # Unique per-row sentinel at x=0 and x=w-1
            bgra[off + 0] = (y * 11) & 0xFF
            bgra[off + 1] = (y * 13) & 0xFF
            bgra[off + 2] = (y * 17) & 0xFF
            bgra[off + (w - 1) * 4 + 0] = (255 - (y & 0xFF))
            bgra[off + (w - 1) * 4 + 2] = (y & 0xFF)

        png = zctl.encode_bgra_to_png(memoryview(bgra), w, h, stride, compress_level=1)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertLess(len(png), w * h * 4 // 4, "compressed PNG should be substantially smaller than raw BGRA")

        # Parse chunks, verify CRCs, decompress IDAT, verify exact BGRA->RGBA pixels
        pos = 8
        iw = ih = 0
        idat = bytearray()
        saw_iend = False
        while pos < len(png):
            ln, ct = struct.unpack_from(">I4s", png, pos)
            payload = png[pos + 8 : pos + 8 + ln]
            crc_got = struct.unpack_from(">I", png, pos + 8 + ln)[0]
            crc_exp = zlib.crc32(png[pos + 4 : pos + 8 + ln]) & 0xFFFFFFFF
            self.assertEqual(crc_got, crc_exp)
            if ct == b"IHDR":
                iw, ih, bd, col = struct.unpack_from(">IIBB", payload, 0)
                self.assertEqual((iw, ih, bd, col), (w, h, 8, 6))
            elif ct == b"IDAT":
                idat.extend(payload)
            elif ct == b"IEND":
                saw_iend = True
                break
            pos += 12 + ln
        self.assertTrue(saw_iend)
        raw = zlib.decompress(bytes(idat))
        row_sz = 1 + w * 4
        self.assertEqual(len(raw), h * row_sz)
        for y in (0, 1, 123, 511, h - 1):
            r_off = y * row_sz
            self.assertEqual(raw[r_off], 0)
            # x=0 sentinel: RGBA must match R,G,B,0xFF
            self.assertEqual(raw[r_off + 1 : r_off + 5], bytes([(y * 17) & 0xFF, (y * 13) & 0xFF, (y * 11) & 0xFF, 0xFF]))
            # x=7 middle pixel
            p7 = r_off + 1 + 7 * 4
            self.assertEqual(raw[p7 : p7 + 4], bytes([(7 * 7) & 0xFF, (7 * 5) & 0xFF, (7 * 3) & 0xFF, 0xFF]))
            # x=w-1 sentinel
            pe = r_off + 1 + (w - 1) * 4
            self.assertEqual(raw[pe : pe + 4], bytes([y & 0xFF, ((w - 1) * 5) & 0xFF, 255 - (y & 0xFF), 0xFF]))

        with self.assertRaises(ValueError):
            zctl.encode_bgra_to_png(b"\x00" * 16, 0, 4)
        with self.assertRaises(ValueError):
            zctl.encode_bgra_to_png(b"\x00" * 8, 4, 4)

        # 2. Mock HTTP screenshot server for `shot --json` and `shot --host-encode --json` + default CLI compat
        sw, sh = 32, 24
        small_bgra = bytearray(sw * sh * 4)
        for idx in range(sw * sh):
            small_bgra[idx * 4 + 0] = (idx * 3) & 0xFF
            small_bgra[idx * 4 + 1] = (idx * 5) & 0xFF
            small_bgra[idx * 4 + 2] = (idx * 7) & 0xFF
            small_bgra[idx * 4 + 3] = 0xFF
        small_png = zctl.encode_bgra_to_png(small_bgra, sw, sh, sw * 4, compress_level=1)

        class _MockShotHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:
                return

            def do_GET(self) -> None:
                if self.path.startswith("/api/screenshot"):
                    is_raw = "format=raw" in self.path
                    body = bytes(small_bgra) if is_raw else small_png
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream" if is_raw else "image/png")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("X-Zizhan-Panel", "1")
                    self.send_header("X-Zizhan-Width", str(sw))
                    self.send_header("X-Zizhan-Height", str(sh))
                    self.send_header("X-Zizhan-Stride", str(sw * 4))
                    self.send_header("X-Zizhan-Src-Width", str(sw * 2))
                    self.send_header("X-Zizhan-Src-Height", str(sh * 2))
                    self.send_header("X-Zizhan-Seq", "123")
                    self.send_header("X-Zizhan-Read-Ms", "3.25")
                    self.send_header("X-Zizhan-Encode-Ms", "0.00" if is_raw else "4.50")
                    self.send_header("X-Zizhan-Capture-Ms", "3.25" if is_raw else "7.75")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockShotHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                p_def = Path(td) / "default.png"
                proc_def = subprocess.run(
                    [
                        sys.executable, str(ZCTL_PATH),
                        "--host", "127.0.0.1", "--port", str(port), "--no-keepalive",
                        "shot", "--format", "png", "-o", str(p_def),
                    ],
                    capture_output=True, text=True, check=True, timeout=15,
                )
                self.assertIn("Saved ", proc_def.stdout)
                self.assertIn("panel=inner", proc_def.stdout)
                self.assertIn("seq=123", proc_def.stdout)

                p_json = Path(td) / "tel.png"
                proc_json = subprocess.run(
                    [
                        sys.executable, str(ZCTL_PATH),
                        "--host", "127.0.0.1", "--port", str(port), "--no-keepalive",
                        "shot", "--format", "png", "--json", "-o", str(p_json),
                    ],
                    capture_output=True, text=True, check=True, timeout=15,
                )
                tel = json.loads(proc_json.stdout)
                self.assertEqual(tel["read_ms"], 3.25)
                self.assertEqual(tel["encode_ms"], 4.5)
                self.assertEqual(tel["device_capture_ms"], 7.75)
                self.assertEqual(tel["png_bytes"], len(small_png))
                self.assertGreaterEqual(tel["capture_ms"], 0.0)
                self.assertFalse(tel["host_encoded"])

                p_host = Path(td) / "host.png"
                proc_host = subprocess.run(
                    [
                        sys.executable, str(ZCTL_PATH),
                        "--host", "127.0.0.1", "--port", str(port), "--no-keepalive",
                        "shot", "--format", "png", "--host-encode", "--json", "-o", str(p_host),
                    ],
                    capture_output=True, text=True, check=True, timeout=15,
                )
                htel = json.loads(proc_host.stdout)
                self.assertTrue(htel["host_encoded"])
                self.assertEqual(htel["read_ms"], 3.25)
                self.assertGreaterEqual(htel["encode_ms"], 0.0)
                self.assertEqual(htel["png_bytes"], p_host.stat().st_size)
                self.assertEqual(p_host.read_bytes(), small_png)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
