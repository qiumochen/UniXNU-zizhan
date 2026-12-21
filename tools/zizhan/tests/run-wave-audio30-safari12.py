#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline host unit tests for tools/zizhan/mac/run-wave-audio30-safari12.py (UAT-40 + UAT-42)."""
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
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-audio30-safari12.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_audio30_safari12_test", MOD_PATH)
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
    name: str = "uat40-42-silent-test",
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


def _healthy_audio_safari_klog(
    *,
    fsiz: int = 1024,
    probe_rc: int = 0,
    extra_lines: tuple[str, ...] = (),
) -> str:
    lines = [
        "Darwin Kernel Version 24.6.0: arm64",
        "Pong init: Darwin24 board HAL view result=0 errno=0",
        "ZizhanAudio HAL: AudioServerPlugIn factory accepted",
        "ZizhanAudio HAL: AudioServerPlugIn initialized connected=1",
        "ZizhanAudio HAL: routing mode=speaker_dry",
        f"ZizhanAudio HAL: hdev id=2 cls=0x61646576 hidn=0 uid=ZizhanSpeaker livn=1 goin=0 gone=0 tran=0x626c746e sr=48000 fsiz={fsiz} agrp=[spk] grup=[spk]",
        f"ZizhanAudio HAL: cfsz query req=1024 reply={fsiz} pid=120",
        "ZIZHAN_AUDIO_SESSION: bili-universal category=AVAudioSessionCategoryPlayback ok=1",
        "ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 opts=0x0 ok=1",
        f"ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc={probe_rc} dt_ms=4 avas_active=1",
        "ZizhanAudio HAL: StartIO result=0 client=2 users=1",
        "ZIZHAN_AUDIO_DAEMON: session=1 start anchor=1 capture=0 audio_output=1",
        "ZIZHAN_AUDIO_DAEMON: session=1 PASS has_out=1 frames=48000 nonzero=32000 max_abs=14200 max_lr=14200/13800 starved=0",
        "ZizhanAudio HAL: StopIO users=0 out_active=0 in_active=0 write_mix=120 read_in=0",
        "PONG GPU BO: m2 120 x 140 us (max 1900); pool 1536 MiB, in use 560 peak 780, pooled +120 fell back +0, scattered +0",
        *extra_lines,
    ]
    return "\n".join(lines) + "\n"


class TestRunWaveAudio30Safari12(unittest.TestCase):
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

            bad = _make_fake_boot_image(
                root,
                name="bad-autoreset0",
                toml_args="-v cpus=8 pong_autoreset=0",
                chosen_args="zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1",
            )
            self.assertNotEqual(
                mod.run_wave_main(["--image", str(bad), "--out", str(root / "out-bad"), "--dry-run"]),
                0,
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
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "status": {"uptime_s": 3600, "batt_temp_dc": 290}}), stderr="")
                if "usbkick.sh" in joined:
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if "usb-attach.py" in joined:
                    ua_calls += 1
                    self.assertEqual(env.get("ZIZHAN_BOOT_NO_RETRY"), "1")
                    return SimpleNamespace(returncode=1, stdout="", stderr="NO_FASTBOOT")
                raise AssertionError(f"unexpected cmd: {cmd}")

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

    def test_4_mock_audio30_and_safari12_pass_and_return_android(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root)
            stock = root / "boot_b.stock.img"
            stock.write_bytes(b"ANDROID!STOCK")
            out_dir = root / "wave-pass"

            returned = {"called": False}

            def _fake_cmd(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                joined = " ".join(cmd)
                if "daily-use-regression.py" in joined:
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK\n", stderr="")
                if "lan-rescue.py" in joined:
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "status": {"uptime_s": 3600, "batt_temp_dc": 285}}), stderr="")
                if "usbkick.sh" in joined or "usb-attach.py" in joined or (cmd and cmd[0] == "fastboot"):
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                raise AssertionError(f"unexpected cmd: {cmd}")

            def _fake_zctl(host: str, *zargs: str, timeout: float = 30.0):
                self.assertGreater(timeout, 0)
                cmd = zargs[0]
                if cmd == "shot":
                    _make_png(Path(zargs[zargs.index("-o") + 1]), 64, 64, (80, 140, 170))
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd == "log":
                    return SimpleNamespace(returncode=0, stdout=_healthy_audio_safari_klog(), stderr="")
                if cmd == "health":
                    return SimpleNamespace(returncode=0, stdout="Crashes: 0\nDaemon split: ui_core=0 telemetry_bg=0\n", stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            def _fake_return(**_kwargs):
                returned["called"] = True
                return {"return_android_ok": True, "return_via": "mock-fastboot"}

            rc = mod.run_wave_main(
                [
                    "--image", str(img),
                    "--out", str(out_dir),
                    "--stock-boot", str(stock),
                    "--audio-rounds", "30",
                    "--safari-tabs", "12",
                    "--settle-scale", "0",
                ],
                run_cmd_fn=_fake_cmd,
                discover_fn=lambda _d: "127.0.0.1",
                zctl_fn=_fake_zctl,
                return_android_fn=_fake_return,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(returned["called"])
            summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "PASS")
            v = summary["audio30_safari12_verdict"]
            self.assertTrue(v["ok"], v)
            self.assertEqual(v["audio_rounds_passed"], 30)
            self.assertEqual(v["safari_tabs_passed"], 12)
            self.assertEqual(v["audio_verdict"], "startio_healthy")
            self.assertEqual(v["err_66681_count"], 0)
            self.assertEqual(v["distinct_fsiz"], [1024])
            self.assertEqual(v["out_of_memory_count"], 0)
            self.assertTrue((out_dir / "audio-timeline.json").is_file())

    def test_5_intercepts_fsiz_drift_err66681_oom_and_webkit_crash(self) -> None:
        mod = _load_mod()

        def _run_klog(klog_text: str):
            with tempfile.TemporaryDirectory() as td:
                def _zctl(host: str, *zargs: str, timeout: float = 30.0):
                    cmd = zargs[0]
                    if cmd == "shot":
                        _make_png(Path(zargs[zargs.index("-o") + 1]), 64, 64, (80, 120, 160))
                        return SimpleNamespace(returncode=0, stdout="", stderr="")
                    if cmd == "log":
                        return SimpleNamespace(returncode=0, stdout=klog_text, stderr="")
                    if cmd == "health":
                        return SimpleNamespace(returncode=0, stdout="Crashes: 0\nDaemon split: ui_core=0 telemetry_bg=0\n", stderr="")
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

                _, rep = mod.run_audio30_safari12_session(
                    host="127.0.0.1",
                    out_dir=Path(td),
                    audio_rounds=6,
                    safari_tabs=4,
                    zctl_fn=_zctl,
                    sleep_fn=lambda _s: None,
                    settle_scale=0.0,
                )
                return rep["audio30_safari12_verdict"]

        # 5a. fsiz drift (512 instead of 1024)
        v_fsiz = _run_klog(_healthy_audio_safari_klog(fsiz=512))
        self.assertFalse(v_fsiz["ok"])
        self.assertFalse(v_fsiz["checks"]["hal_fsiz_1024_zero_jump_ok"])

        # 5b. AudioQueueStart -66681 failure
        v_66681 = _run_klog(_healthy_audio_safari_klog(probe_rc=-66681))
        self.assertFalse(v_66681["ok"])
        self.assertFalse(v_66681["checks"]["audio_zero_err_66681_ok"])

        # 5c. Metal OutOfMemory(Device)
        v_oom = _run_klog(
            _healthy_audio_safari_klog(
                extra_lines=("MobileSafari[321:1] native-metal: OutOfMemory(Device) buffer alloc refused",)
            )
        )
        self.assertFalse(v_oom["ok"])
        self.assertFalse(v_oom["checks"]["zero_out_of_memory_ok"])

        # 5d. WebKit.GP / MobileSafari crash
        v_crash = _run_klog(
            _healthy_audio_safari_klog(
                extra_lines=(
                    "Pong UI crash: com.apple.WebKit.GPU[418] abort ns=10 code=0xdeadbeef "
                    "pc=0x104001234 lr=0x104001200 sp=0x16f000000 cache_slide=0x10000000 why=gpu_oom",
                )
            )
        )
        self.assertFalse(v_crash["ok"])
        self.assertFalse(v_crash["checks"]["zero_safari_webkit_crashes_ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
