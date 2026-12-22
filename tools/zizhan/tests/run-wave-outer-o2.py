#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/run-wave-outer-o2.py (DU-812 O-2 dispext0)."""
from __future__ import annotations

import http.server
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest import mock
import urllib.parse

ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-outer-o2.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_outer_o2_test", MOD_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestRunWaveOuterO2(unittest.TestCase):
    def test_dry_run_and_silence_invariants(self) -> None:
        mod = _load_mod()
        src = MOD_PATH.read_text(encoding="utf-8")
        for forbidden in ("zizhancompat://audio", "zizhancompat://haptics", "zizhan_audio_attended"):
            self.assertNotIn(forbidden, src)
        self.assertIn("ProxyHandler({})", src)
        self.assertEqual(mod.main(["--dry-run"]), 0)

    def test_mock_e2e_o2_fold_hold_unfold_and_o3_failure_detection(self) -> None:
        mod = _load_mod()
        fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 128
        state = {
            "lid_closed": 0,
            "inner_pwr": 1,
            "sb_execs": 0,
            "zc_tag": 100,
            "fold_calls": [],
            "sysctl_calls": [],
            "open_calls": [],
            "keepalive_calls": [],
            "klog": (
                "Darwin Kernel Version 24.6.0\n"
                "MiniIOMobileFramebuffer: O-2 secondary dispext0 registered (1080x2520 @ 120 Hz, id=2)\n"
                "MiniIOMobileFramebuffer: O-2 dispext0 UserClient opened by backboardd[72] (external-0)\n"
                "MiniIOMobileFramebuffer: O-2 dispext0 SetDisplayDevice idx=2\n"
                "MiniIOMobileFramebuffer: O-2 dispext0 SetDigitalOutMode ack (1,2 -> 1080x2520)\n"
                "MiniIOMobileFramebuffer: O-2 dispext0 swap #1 1080x2520 stride=4352 src=0,0 1080x958 dst=0,781 1080x958 outerFn=1\n"
                "MiniIOMobileFramebuffer: O-2 dispext0 swap #42 1080x2520 stride=4352 src=0,0 1080x2520 dst=0,0 1080x2520 outerFn=1\n"
                "MiniIOMobileFramebuffer: O-2 dispext0 hotplug connected=0 sec=1 hp=1 (no backboardd kill)\n"
                "MiniIOMobileFramebuffer: O-2 dispext0 hotplug connected=1 sec=1 hp=1 (no backboardd kill)\n"
                "ZIZHAN_OUTER_NATIVE: frame #1 1080x2520 stride=4352 rows=2520 scale_q8=256\n"
            ),
        }

        class _H(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                p = urllib.parse.urlparse(self.path)
                if p.path == "/api/status":
                    state["zc_tag"] += 5
                    body = (
                        f'{{"ok":true,"inner_display_pwr":{state["inner_pwr"]},'
                        f'"lid_closed":{state["lid_closed"]},"hot_ui_sb_execs":{state["sb_execs"]},'
                        f'"zc_flipped_tag":{state["zc_tag"]}}}'
                    )
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(body.encode("utf-8"))
                elif p.path == "/api/screenshot":
                    self.send_response(200)
                    self.send_header("X-Zizhan-Width", "1080")
                    self.send_header("X-Zizhan-Height", "2520")
                    self.end_headers()
                    self.wfile.write(fake_png)
                elif p.path == "/api/klog":
                    qs = urllib.parse.parse_qs(p.query)
                    since = int((qs.get("since") or ["0"])[0])
                    payload = state["klog"].encode("utf-8") if since == 0 else b""
                    self.send_response(200)
                    self.send_header("X-Zizhan-Next-Seq", str(since + len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                p = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(p.query)
                if p.path == "/api/input" and (qs.get("op") or [""])[0] == "fold":
                    st = (qs.get("state") or [""])[0]
                    state["fold_calls"].append(st)
                    if st == "closed":
                        state["lid_closed"] = 1
                    elif st == "open":
                        state["lid_closed"] = 0
                elif p.path == "/api/sysctl":
                    state["sysctl_calls"].append(((qs.get("name") or [""])[0], (qs.get("value") or [""])[0]))
                elif p.path == "/api/open":
                    state["open_calls"].append((qs.get("target") or [""])[0])
                elif p.path == "/api/keepalive":
                    state["keepalive_calls"].append(int((qs.get("seconds") or ["0"])[0]))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                cli = mod.OuterO2Client("127.0.0.1", port, "tok")
                # 1. Clean O-2 pass: zero backboardd kill, zero bounce, inner display alive after unfold
                r1 = mod.run_wave_outer_o2(cli, Path(td) / "pass", fold_hold_s=0.0, settle_s=0.0)
                self.assertTrue(r1["ok"])
                self.assertTrue(r1["verdict"]["dispext0_discovered_by_userland"])
                self.assertTrue(r1["verdict"]["dispext0_presenting_frames"])
                r7 = r1["verdict"]["carbon_r7_telemetry"]
                self.assertTrue(r7["set_display_device_idx2_seen"])
                self.assertTrue(r7["external0_seen"])
                self.assertEqual(r7["digital_out_mode_acks"], 1)
                self.assertTrue(r7["centered_clone_dest_seen"])
                self.assertTrue(r7["full_panel_dest_seen"])
                self.assertEqual(state["fold_calls"], ["closed", "open", "auto"])
                self.assertIn("wake", state["open_calls"])
                self.assertIn("unlock", state["open_calls"])
                self.assertTrue(len(state["keepalive_calls"]) >= 2)
                self.assertEqual(
                    state["sysctl_calls"],
                    [("kern.zizhan_outer_mode", "1"), ("kern.zizhan_outer_mode", "2")],
                )

                # 2. O3-FAIL-01 regression: backboardd kill or SpringBoard restart must FAIL
                state["klog"] += "MiniIOMobileFramebuffer: O-3 soft-reload backboardd pid=72\n"
                r2 = mod.run_wave_outer_o2(cli, Path(td) / "fail_o3_01", fold_hold_s=0.0, settle_s=0.0)
                self.assertFalse(r2["ok"])
                self.assertFalse(r2["verdict"]["checks"]["o3_fail_01_no_backboardd_kill"])

                # 3. O3-FAIL-02 & O3-FAIL-03 regression: legacy clock flash or unlock bounce must FAIL
                state["klog"] = (
                    "MiniIOMobileFramebuffer: O-2 secondary dispext0 registered (1080x2520 @ 120 Hz, id=2)\n"
                    "MiniIOMobileFramebuffer: O-2 dispext0 swap #1 1080x2520 stride=4352 outerFn=1\n"
                    "ZIZHAN_OUTER_FOLD: blank->clock reason=power-key-on hold_s=15\n"
                    "ZIZHAN_OUTER_FOLD: cover->blank reason=desktop-display-off\n"
                )
                r3 = mod.run_wave_outer_o2(cli, Path(td) / "fail_o3_0203", fold_hold_s=0.0, settle_s=0.0)
                self.assertFalse(r3["ok"])
                self.assertFalse(r3["verdict"]["checks"]["o3_fail_02_no_clock_flash_when_presenting"])
                self.assertFalse(r3["verdict"]["checks"]["o3_fail_03_no_unlock_bounce"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_host48_failure_paths_fail_closed_and_write_atomic_report(self) -> None:
        mod = _load_mod()

        class _BadKlogCli:
            def status(self):
                raise RuntimeError("status exploded")

            def fold(self, *args, **kwargs):
                return {}

            def fetch_klog(self, *args, **kwargs):
                raise TimeoutError("klog timeout")

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "wave-o2-error"
            rep = mod.run_wave_outer_o2(_BadKlogCli(), out_dir, fold_hold_s=0.0, settle_s=0.0)
            self.assertFalse(rep["ok"])
            self.assertIn("status exploded", rep["error"])
            self.assertIn("klog timeout", rep["klog_fetch_error"])
            path = out_dir / "o2-report.json"
            self.assertTrue(path.is_file())
            self.assertFalse(json.loads(path.read_text(encoding="utf-8"))["ok"])
            self.assertEqual(list(out_dir.glob("o2-report.json.tmp*")), [])

    def test_host48_screenshot_validity_uses_png_magic_and_minimum_size(self) -> None:
        mod = _load_mod()

        class _Resp:
            def __init__(self):
                self.status = 200
                self.body = b"\x89PNG\r\n\x1a\n" + b"\x00" * 80
                self.headers = {"X-Zizhan-Width": "1080", "X-Zizhan-Height": "2520"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self.body

        with tempfile.TemporaryDirectory() as td:
            cli = mod.OuterO2Client("127.0.0.1", 1, "tok")
            resp = _Resp()
            cli.opener.open = lambda *args, **kwargs: resp
            valid = cli.screenshot(Path(td) / "ok.png")
            self.assertTrue(valid["valid_png"])
            self.assertEqual(valid["bytes"], len(resp.body))
            cli = mod.OuterO2Client("127.0.0.1", 1, "tok")
            cli.opener.open = lambda *args, **kwargs: resp
            resp.body = b"not png"
            invalid = cli.screenshot(Path(td) / "bad.png")
            self.assertFalse(invalid["valid_png"])

    def test_esp_boot_o2_silent_gate_dry_run_and_zero_abl_transport(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out_img_dir = root / "unattended-v71-outer-o2-silent"
            (out_img_dir / "stage/EFI/UniXNU").mkdir(parents=True, exist_ok=True)
            img = out_img_dir / "pong-xnu-initial.img"
            img.write_bytes(b"fake-o2-img")
            (out_img_dir / "stage/EFI/UniXNU/unixnu.toml").write_text(
                'args = "cpus=8 pong_autoreset=420"\n',
                encoding="utf-8",
            )
            (root / "unattended-v71-outer-o2-silent.chosen-bootargs.txt").write_text(
                "zizhan_outer_native=2 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_debugd=1\n",
                encoding="utf-8",
            )

            ok_o2, why_o2 = mod.verify_outer_o2_silent_image(img, allow_outer_o2=True)
            self.assertTrue(ok_o2, why_o2)
            ok_dis, _ = mod.verify_outer_o2_silent_image(img, allow_outer_o2=False)
            self.assertFalse(ok_dis)

            with mock.patch.dict(os.environ, {"ZIZHAN_BOOT_VIA": "esp-boot"}, clear=False):
                self.assertEqual(mod._resolve_boot_via_default(), "esp-boot")
                ns = mod.build_parser(root).parse_args([])
                self.assertEqual(ns.boot_via, "esp-boot")

            dry_cmds: list[list[str]] = []

            def fake_dry_run(cmd, *, env=None, timeout=120.0):
                dry_cmds.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, stdout='{"status":"PASS"}\n', stderr="")

            rc_dry = mod.main(
                ["--boot-via", "esp-boot", "--image", str(img), "--out", str(root / "o2-dry"), "--dry-run"],
                run_cmd_fn=fake_dry_run,
            )
            self.assertEqual(rc_dry, 0)
            self.assertEqual(len(dry_cmds), 2)
            self.assertTrue(any("daily-use-regression.py" in str(c) and "--allow-outer-o2" in c and "--boot-via" in c for c in dry_cmds))
            self.assertTrue(any("esp-boot.py" in str(c) and "preflight" in c and "--allow-outer-o2" in c for c in dry_cmds))

            # Thermal gate MUST still block under esp-boot even though 42-min cooldown is skipped.
            hot_cmds: list[list[str]] = []

            def fake_hot_run(cmd, *, env=None, timeout=120.0):
                hot_cmds.append(list(cmd))
                if any("lan-rescue.py" in str(x) for x in cmd):
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps({"status": {"uptime_s": 90, "batt_temp_dc": 395}}), stderr=""
                    )
                return subprocess.CompletedProcess(cmd, 0, stdout="DRY_RUN OK\n", stderr="")

            rc_hot = mod.main(
                ["--boot-via", "esp-boot", "--image", str(img), "--out", str(root / "o2-hot")],
                run_cmd_fn=fake_hot_run,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc_hot, 1)
            self.assertFalse(any("esp-boot.py" in str(x) for c in hot_cmds for x in c))
            hot_rep = json.loads((root / "o2-hot/o2-report.json").read_text(encoding="utf-8"))
            self.assertIn("thermal gate failed", hot_rep["boot_error"])

            # Cool phone with low uptime (90s < 2460s): esp-boot skips cooldown, boots via esp-boot, saves klog/health, returns zero-ABL.
            live_cmds: list[list[str]] = []
            out_live = root / "o2-live"

            class _FakeCli:
                def __init__(self, host, port, token):
                    self.zc = 10

                def status(self):
                    self.zc += 5
                    return {"ok": True, "inner_display_pwr": 1, "hot_ui_sb_execs": 0, "zc_flipped_tag": self.zc}

                def open_action(self, target):
                    return {"ok": True}

                def fold(self, state):
                    return {"ok": True}

                def sysctl_set(self, name, value):
                    return {"ok": True}

                def screenshot(self, out_path, panel="inner", scale=2):
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 80)
                    return {"path": str(out_path), "bytes": 88, "valid_png": True}

                def fetch_klog(self):
                    return (
                        "MiniIOMobileFramebuffer: O-2 secondary dispext0 registered (1080x2520 @ 120 Hz, id=2)\n"
                        "MiniIOMobileFramebuffer: O-2 dispext0 UserClient opened by backboardd[72] (external-0)\n"
                        "MiniIOMobileFramebuffer: O-2 dispext0 swap #10 1080x2520 dst=0,0 1080x2520 outerFn=1\n"
                    )

            def fake_live_run(cmd, *, env=None, timeout=120.0):
                live_cmds.append(list(cmd))
                joined = " ".join(str(x) for x in cmd)
                if "lan-rescue.py" in joined and "status" in joined:
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps({"status": {"uptime_s": 90, "batt_temp_dc": 310}}), stderr=""
                    )
                if "esp-boot.py" in joined and " boot " in f" {joined} ":
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps({"status": "PASS", "debugd_host": "192.0.2.55"}), stderr=""
                    )
                if "zctl.py" in joined and "health" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="Verdict: PASS  Crashes: 0\n", stderr="")
                if "esp-boot.py" in joined and "return-android" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"status": "PASS"}), stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="DRY_RUN OK\n", stderr="")

            rc_live = mod.main(
                [
                    "--boot-via", "esp-boot",
                    "--image", str(img),
                    "--out", str(out_live),
                    "--stock-boot", str(root / "nonexistent-stock.img"),
                    "--fold-hold-s", "0",
                    "--settle-s", "0",
                ],
                run_cmd_fn=fake_live_run,
                client_factory=_FakeCli,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc_live, 0)
            self.assertFalse(any("usbkick" in " ".join(map(str, c)) or "usb-attach" in " ".join(map(str, c)) or "fastboot" in " ".join(map(str, c)) for c in live_cmds))
            self.assertTrue(any("esp-boot.py" in str(c) and "boot" in c and "--allow-outer-o2" in c and str(out_live / "esp-boot") in c for c in live_cmds))
            self.assertTrue(any("zctl.py" in str(c) and "health" in c for c in live_cmds))
            self.assertTrue(any("esp-boot.py" in str(c) and "return-android" in c and str(out_live / "esp-return") in c for c in live_cmds))
            self.assertTrue((out_live / "klog-o2.txt").is_file())
            self.assertTrue((out_live / "health-pre-return.txt").is_file())
            live_rep = json.loads((out_live / "o2-report.json").read_text(encoding="utf-8"))
            self.assertTrue(live_rep["ok"])
            self.assertTrue(live_rep["cooldown_skipped_for_esp_boot"])
            self.assertEqual(live_rep["boot_via"], "esp-boot")
            self.assertEqual(live_rep["return_via"], "reboot-android")
            self.assertTrue(live_rep["android_return"]["zero_abl_return"])

    def test_autolock_wake_guard_error_while_folded_recovery_and_bootargs_filter(self) -> None:
        mod = _load_mod()

        # 1. Long fold_hold_s=60 is sliced at <=25s with periodic open wake + keepalive
        class _SliceCli:
            def __init__(self) -> None:
                self.zc = 10
                self.actions: list[str] = []

            def status(self):
                self.zc += 5
                return {"ok": True, "inner_display_pwr": 1, "hot_ui_sb_execs": 0, "zc_flipped_tag": self.zc}

            def keepalive(self, seconds: int = 480):
                self.actions.append(f"keepalive:{seconds}")
                return {"ok": True}

            def open_action(self, target: str):
                self.actions.append(f"open:{target}")
                return {"ok": True}

            def fold(self, st: str):
                self.actions.append(f"fold:{st}")
                return {"ok": True}

            def sysctl_set(self, name: str, value: str):
                return {"ok": True}

            def screenshot(self, out_path: Path, panel: str = "inner", scale: int = 2):
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 80)
                return {"path": str(out_path), "bytes": 88, "valid_png": True}

            def fetch_klog(self):
                return (
                    "boot-args = -v zizhan_outer_native=2 soft-reload backboardd clock\n"
                    "MiniIOMobileFramebuffer: O-2 secondary dispext0 registered (1080x2520 @ 120 Hz, id=2)\n"
                    "MiniIOMobileFramebuffer: O-2 dispext0 UserClient opened by backboardd[72] (external-0)\n"
                    "MiniIOMobileFramebuffer: O-2 dispext0 swap #10 1080x2520 dst=0,0 1080x2520 outerFn=1\n"
                )

        sleeps: list[float] = []
        with tempfile.TemporaryDirectory() as td:
            cli_s = _SliceCli()
            rep_s = mod.run_wave_outer_o2(
                cli_s,
                Path(td) / "long-hold",
                fold_hold_s=60.0,
                settle_s=0.0,
                sleep_fn=lambda s: sleeps.append(float(s)),
            )
            self.assertTrue(rep_s["ok"], rep_s)
            self.assertTrue(sleeps)
            self.assertLessEqual(max(sleeps), mod.AUTO_LOCK_WAKE_INTERVAL_S)
            self.assertGreaterEqual(cli_s.actions.count("open:wake"), 4)
            # boot-args echo must not trigger O3-FAIL-01 / O3-FAIL-02
            self.assertTrue(rep_s["verdict"]["checks"]["o3_fail_01_no_backboardd_kill"])
            self.assertTrue(rep_s["verdict"]["checks"]["o3_fail_02_no_clock_flash_when_presenting"])

            # 2. Exception raised while folded_closed=True MUST recover fold(open) -> fold(auto) + wake + unlock
            class _FailWhileFoldedCli(_SliceCli):
                def screenshot(self, out_path: Path, panel: str = "inner", scale: int = 2):
                    if panel == "outer":
                        raise RuntimeError("outer shot exploded while folded")
                    return super().screenshot(out_path, panel=panel, scale=scale)

            cli_f = _FailWhileFoldedCli()
            rep_f = mod.run_wave_outer_o2(
                cli_f,
                Path(td) / "fail-folded",
                fold_hold_s=0.0,
                settle_s=0.0,
                sleep_fn=lambda _s: None,
            )
            self.assertFalse(rep_f["ok"])
            fold_seq = [a for a in cli_f.actions if a.startswith("fold:")]
            self.assertEqual(fold_seq, ["fold:closed", "fold:open", "fold:auto"])
            open_idx = cli_f.actions.index("fold:open")
            self.assertIn("open:wake", cli_f.actions[open_idx:])
            self.assertIn("open:unlock", cli_f.actions[open_idx:])


if __name__ == "__main__":
    unittest.main()
