#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline host unit tests for tools/zizhan/mac/run-wave-cc30-stress.py (UAT-32)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-cc30-stress.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_cc30_stress_test", MOD_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_png(path: Path, width: int, height: int, rgb: tuple[int, int, int]) -> None:
    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    rows = bytearray()
    for _y in range(height):
        rows.append(0)
        rows.extend(bytes(rgb) * width)
    idat = zlib.compress(bytes(rows))
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def _make_fake_boot_image(
    root: Path,
    *,
    name: str = "uat32-silent-test",
    toml_args: str = "-v cpus=8 pong_gpu_pool_mib=1536 pong_autoreset=420",
    chosen_args: str = "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1",
) -> Path:
    img_dir = root / name
    stage_dir = img_dir / "stage/EFI/UniXNU"
    stage_dir.mkdir(parents=True, exist_ok=True)
    img = img_dir / "pong-xnu-initial.img"
    img.write_bytes(b"ANDROID!FAKEBOOTIMAGE")
    (stage_dir / "unixnu.toml").write_text(f'args = "{toml_args}"\n', encoding="utf-8")
    (root / f"{name}.chosen-bootargs.txt").write_text(chosen_args + "\0", encoding="utf-8")
    return img


def _make_cc_status_block(*, ori: int = 4, pstate: int = 2, count: int = 12, pop: float = 1.0, anims: int = 0) -> str:
    lines = [
        f"Zizhan cc18: cc-status wori={ori} active={ori} laid={ori} whid=0 wf=(0,0,958,1080) "
        f"pstate={pstate} vf=(0,0,958,1080) va=1.00 ov=(0,0,958,1080 a=1.00 h=0) pg=(0,0,958,1080 a=1.00 h=0) pageAlpha=1.00 pvc=1"
    ]
    for i in range(count):
        lines.append(
            f"Zizhan cc18: mod[{i}] grid=({i % 4},{i // 4} 1x1) frame=(0,0,70,70) "
            f"hid=0 ma=1.00 ca=1.00 pop={pop:.2f} anims={anims} c2=1.00"
        )
    return "\n".join(lines) + "\n"


def _healthy_klog(extra_lines: tuple[str, ...] = ()) -> str:
    lines = [
        "Darwin Kernel Version 24.6.0: arm64",
        "Zizhan cc18: installed CCUIMainViewController first-pull hooks=4/4",
        "Zizhan cc18: cold-boot prewarm complete",
        "PONG GPU BO: m2 120 x 140 us (max 1900); pool 1536 MiB, in use 480 peak 640, pooled +120 fell back +0, scattered +0",
        *extra_lines,
    ]
    return "\n".join(lines) + "\n"


class TestRunWaveCc30Stress(unittest.TestCase):
    def test_1_silence_and_hygiene_invariants(self) -> None:
        src = MOD_PATH.read_text(encoding="utf-8")
        for forbidden in ("zizhancompat://audio", "zizhancompat://haptics", chr(47) + "Users" + chr(47), "192" + ".168."):
            self.assertNotIn(forbidden, src)
        self.assertIn("zizhan_boot_guards.py", src)
        self.assertIn("--require-silent-bootargs", src)
        self.assertIn("ZIZHAN_BOOT_NO_RETRY", src)
        self.assertIn("--pre-reset-dwc3", src)
        self.assertIn("return_to_android_from_ios", src)

    def test_2_dry_run_allows_silent_and_refuses_unsafe_images(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root)
            out_dir = root / "out-ok"
            rc = mod.run_wave_main(["--image", str(img), "--out", str(out_dir), "--dry-run"])
            self.assertEqual(rc, 0)
            self.assertFalse((out_dir / "summary.json").exists())

            bad_cases = [
                ("attended", "-v cpus=8 pong_autoreset=420", "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_audio_attended=1"),
                ("autoreset0", "-v cpus=8 pong_autoreset=0", "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1"),
                ("no_pulse_dry", "-v cpus=8 pong_autoreset=420", "zizhan_debugd=1 zizhan_haptics_dry=1"),
                ("no_haptics_dry", "-v cpus=8 pong_autoreset=420", "zizhan_debugd=1 zizhan_pulse_dry=1"),
            ]
            for label, toml_a, chosen_a in bad_cases:
                bad_img = _make_fake_boot_image(root, name=label, toml_args=toml_a, chosen_args=chosen_a)
                self.assertNotEqual(
                    mod.run_wave_main(["--image", str(bad_img), "--out", str(root / f"out-{label}"), "--dry-run"]),
                    0,
                    label,
                )

    def test_3_no_fastboot_zero_retry_circuit_breaker(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root)
            stock = root / "boot_b.stock.img"
            stock.write_bytes(b"ANDROID!STOCK")
            out_dir = root / "wave-nofb"
            ua_calls = 0

            def _fake_cmd(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                nonlocal ua_calls
                self.assertGreater(timeout, 0)
                joined = " ".join(cmd)
                if "daily-use-regression.py" in joined:
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK\n", stderr="")
                if "lan-rescue.py" in joined:
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "status": {"uptime_s": 3600, "batt_temp_dc": 285}}), stderr="")
                if "usbkick.sh" in joined:
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if "usb-attach.py" in joined:
                    ua_calls += 1
                    self.assertEqual(env.get("ZIZHAN_BOOT_NO_RETRY"), "1")
                    return SimpleNamespace(returncode=1, stdout="", stderr="NO_FASTBOOT")
                raise AssertionError(f"unexpected cmd after NO_FASTBOOT: {cmd}")

            rc = mod.run_wave_main(
                ["--image", str(img), "--out", str(out_dir), "--stock-boot", str(stock)],
                run_cmd_fn=_fake_cmd,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc, 1)
            self.assertEqual(ua_calls, 1)
            summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "NO_FASTBOOT")
            self.assertTrue(summary["no_retry_aborted"])

    def test_4_mock_30_round_stress_pass_and_return_android(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root)
            stock = root / "boot_b.stock.img"
            stock.write_bytes(b"ANDROID!STOCK")
            out_dir = root / "wave-pass"

            state = {"last_open": "", "ori": 4, "accel_calls": [], "returned": False}

            def _fake_cmd(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                joined = " ".join(cmd)
                if "daily-use-regression.py" in joined:
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK\n", stderr="")
                if "lan-rescue.py" in joined:
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "status": {"uptime_s": 3600, "batt_temp_dc": 290}}), stderr="")
                if "usbkick.sh" in joined or "usb-attach.py" in joined or (cmd and cmd[0] == "fastboot"):
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                raise AssertionError(f"unexpected cmd: {cmd}")

            def _fake_accel(host: str, params: dict[str, str]) -> tuple[int, str]:
                state["accel_calls"].append(params)
                if params.get("state") != "auto":
                    x, y = int(params.get("x", "0")), int(params.get("y", "0"))
                    if y > 0:
                        state["ori"] = 4
                    elif x > 0:
                        state["ori"] = 1
                    elif y < 0:
                        state["ori"] = 3
                    elif x < 0:
                        state["ori"] = 2
                return 200, '{"ok":true}'

            def _fake_zctl(host: str, *zargs: str, timeout: float = 30.0):
                self.assertGreater(timeout, 0)
                cmd = zargs[0]
                if cmd == "open":
                    state["last_open"] = zargs[1]
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if cmd == "shot":
                    out_p = Path(zargs[zargs.index("-o") + 1])
                    _make_png(out_p, 64, 64, (70, 120, 180))
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd == "log":
                    if "--since" in zargs and zargs[zargs.index("--since") + 1] == "0":
                        return SimpleNamespace(returncode=0, stdout=_healthy_klog(), stderr="")
                    if state["last_open"] == "cc-status":
                        return SimpleNamespace(returncode=0, stdout=_make_cc_status_block(ori=state["ori"]), stderr="")
                    return SimpleNamespace(
                        returncode=0,
                        stdout=f"Zizhan scene18: orient-status locked=0 lock_ori=-1 active_ori={state['ori']} cc_state=0\n",
                        stderr="",
                    )
                if cmd == "health":
                    return SimpleNamespace(returncode=0, stdout="Crashes: 0\nDaemon split: ui_core=0 telemetry_bg=0\n", stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            def _fake_return(**_kwargs):
                state["returned"] = True
                return {"return_android_ok": True, "return_via": "mock-fastboot"}

            rc = mod.run_wave_main(
                ["--image", str(img), "--out", str(out_dir), "--stock-boot", str(stock), "--rounds", "30", "--settle-scale", "0"],
                run_cmd_fn=_fake_cmd,
                discover_fn=lambda _d: "127.0.0.1",
                zctl_fn=_fake_zctl,
                accel_fn=_fake_accel,
                return_android_fn=_fake_return,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(state["returned"])
            self.assertEqual(state["accel_calls"][-1].get("state"), "auto")
            summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "PASS")
            v = summary["cc30_verdict"]
            self.assertTrue(v["ok"], v)
            self.assertEqual(v["rounds_passed"], 30)
            self.assertEqual(v["rounds_total"], 30)
            self.assertGreaterEqual(v["redline_categories"], 13)
            self.assertEqual(v["redline_hits"], 0)
            self.assertEqual(v["triage_blocking_count"], 0)

    def test_5_detects_low_pop_active_anims_and_stuck_dismiss(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            state = {"last_open": "", "round_n": 0}

            def _zctl(host: str, *zargs: str, timeout: float = 30.0):
                cmd = zargs[0]
                if cmd == "open":
                    state["last_open"] = zargs[1]
                    if zargs[1] == "cc-status":
                        state["round_n"] += 1
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if cmd == "shot":
                    _make_png(Path(zargs[zargs.index("-o") + 1]), 64, 64, (90, 120, 150))
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd == "log":
                    if "--since" in zargs and zargs[zargs.index("--since") + 1] == "0":
                        return SimpleNamespace(returncode=0, stdout=_healthy_klog(), stderr="")
                    if state["last_open"] == "cc-status":
                        # Round 2 injects pop=0.45 and anims=1 regression
                        if state["round_n"] == 2:
                            return SimpleNamespace(returncode=0, stdout=_make_cc_status_block(pop=0.45, anims=1), stderr="")
                        return SimpleNamespace(returncode=0, stdout=_make_cc_status_block(), stderr="")
                    # Round 3 injects stuck cc_state=2 after dismiss
                    cc_st = 2 if state["round_n"] == 3 else 0
                    return SimpleNamespace(
                        returncode=0,
                        stdout=f"Zizhan scene18: orient-status locked=0 lock_ori=-1 active_ori=4 cc_state={cc_st}\n",
                        stderr="",
                    )
                if cmd == "health":
                    return SimpleNamespace(returncode=0, stdout="Crashes: 0\nDaemon split: ui_core=0 telemetry_bg=0\n", stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            _, rep = mod.run_cc30_stress_session(
                host="127.0.0.1",
                src_root=out_dir,
                out_dir=out_dir,
                rounds_count=4,
                zctl_fn=_zctl,
                accel_fn=lambda _h, _p: (200, "OK"),
                sleep_fn=lambda _s: None,
                settle_scale=0.0,
            )
            v = rep["cc30_verdict"]
            self.assertFalse(v["ok"])
            self.assertEqual(v["failed_rounds"], [2, 3])
            self.assertEqual(v["rounds_passed"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
