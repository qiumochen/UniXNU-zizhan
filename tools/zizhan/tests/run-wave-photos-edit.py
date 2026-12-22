#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline host unit tests for tools/zizhan/mac/run-wave-photos-edit.py (UAT-29)."""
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
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-photos-edit.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_photos_edit_test", MOD_PATH)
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
    name: str = "uat29-silent-test",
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


def _healthy_photos_klog(*, fell_back: int = 0, add_lines: tuple[str, ...] = ()) -> str:
    lines = [
        "Darwin Kernel Version 24.6.0: arm64",
        "Pong RAM: 11 owned banks, 10207 MiB managed before kernel reservations, 4 KiB pages",
        "PONG ADRENO: client Photos slot 4 window 256 MiB",
        f"PONG GPU BO: m2 120 x 140 us (max 1900); pool 1536 MiB, in use 540 peak 720, pooled +120 fell back +{fell_back}, scattered +0",
        "PONG ZC: frames=1280 fence_timeouts=0 latch_timeouts=0 slot_none_free=0",
        *add_lines,
    ]
    return "\n".join(lines) + "\n"


def _mock_ocr_for_shot(path: Path) -> list[dict[str, object]]:
    name = path.name
    if "02c-photo-zoom-restored" in name:
        return [{"text": "编辑", "cx": 980, "cy": 44}]
    if "03a-photo-edit-mode" in name:
        return [{"text": "裁剪", "cx": 62, "cy": 540}]
    if "03b-photo-edit-crop" in name:
        return [{"text": "旋转", "cx": 96, "cy": 44}]
    if "03c-photo-edit-rotated" in name:
        return [{"text": "完成", "cx": 1012, "cy": 44}]
    if "03d-photo-edit-saved" in name:
        return [{"text": "更多", "cx": 1030, "cy": 44}, {"text": "删除", "cx": 925, "cy": 44}]
    if "04a0-photo-more-menu" in name:
        return [{"text": "复制", "cx": 860, "cy": 260}]
    if "04a1-photo-duplicated" in name:
        return [{"text": "删除", "cx": 925, "cy": 44}]
    if "04a-photo-delete-sheet" in name:
        return [{"text": "删除照片", "cx": 540, "cy": 610}]
    if "04b-photo-after-delete" in name:
        return [{"text": "照片", "cx": 64, "cy": 44}]
    if "04b2-photos-grid-back" in name:
        return [{"text": "最近删除", "cx": 145, "cy": 720}]
    if "04c-recently-deleted" in name:
        return [{"text": "选择", "cx": 990, "cy": 44}]
    if "04c2-recently-deleted-selected" in name:
        return [{"text": "恢复", "cx": 935, "cy": 910}]
    if "04d-recover-confirm" in name:
        return [{"text": "恢复照片", "cx": 540, "cy": 610}]
    return []


class TestRunWavePhotosEdit(unittest.TestCase):
    def test_1_silence_and_hygiene_invariants(self) -> None:
        src = MOD_PATH.read_text(encoding="utf-8")
        for forbidden in (
            "zizhancompat://audio",
            "zizhancompat://haptics",
            chr(47) + "Users" + chr(47),
            "192" + ".168.",
        ):
            self.assertNotIn(forbidden, src)
        self.assertIn("zizhan_boot_guards.py", src)
        self.assertIn("--require-silent-bootargs", src)
        self.assertIn("ZIZHAN_BOOT_NO_RETRY", src)
        self.assertIn("--pre-reset-dwc3", src)
        self.assertIn("return_to_android_from_ios", src)

    def test_2_dry_run_allows_silent_image_returns_zero(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root)
            out_dir = root / "out"
            rc = mod.run_wave_main(["--image", str(img), "--out", str(out_dir), "--dry-run"])
            self.assertEqual(rc, 0)
            self.assertFalse((out_dir / "summary.json").exists())

    def test_3_dry_run_refuses_attended_and_unsafe_images(self) -> None:
        mod = _load_mod()
        cases = [
            (
                "attended_1",
                "-v cpus=8 pong_autoreset=420",
                "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_audio_attended=1",
            ),
            (
                "autoreset_0",
                "-v cpus=8 pong_autoreset=0",
                "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1",
            ),
            (
                "missing_pulse_dry",
                "-v cpus=8 pong_autoreset=420",
                "zizhan_debugd=1 zizhan_haptics_dry=1",
            ),
            (
                "missing_haptics_dry",
                "-v cpus=8 pong_autoreset=420",
                "zizhan_debugd=1 zizhan_pulse_dry=1",
            ),
            (
                "haptics_dry_zero",
                "-v cpus=8 pong_autoreset=420",
                "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=0",
            ),
        ]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for label, toml_args, chosen_args in cases:
                img = _make_fake_boot_image(root, name=label, toml_args=toml_args, chosen_args=chosen_args)
                ok, reason = mod.verify_silent_photos_image(img)
                self.assertFalse(ok, f"{label} should be refused by verify_silent_photos_image")
                rc = mod.run_wave_main(["--image", str(img), "--out", str(root / f"out-{label}"), "--dry-run"])
                self.assertNotEqual(rc, 0, f"{label} dry-run should fail (reason={reason})")

    def test_4_no_fastboot_zero_retry_circuit_breaker(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root)
            stock = root / "boot_b.stock.img"
            stock.write_bytes(b"ANDROID!STOCK")
            out_dir = root / "wave-no-fb"

            calls: list[tuple[list[str], str]] = []

            def _fake_cmd(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                self.assertGreater(timeout, 0)
                calls.append((list(cmd), env.get("ZIZHAN_BOOT_NO_RETRY", "")))
                joined = " ".join(cmd)
                if "daily-use-regression.py" in joined:
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK\n", stderr="")
                if "lan-rescue.py" in joined:
                    payload = {"ok": True, "status": {"uptime_s": 3600, "batt_temp_dc": 295}}
                    return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")
                if "usbkick.sh" in joined:
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if "usb-attach.py" in joined:
                    return SimpleNamespace(returncode=1, stdout="", stderr="NO_FASTBOOT: device did not enumerate")
                raise AssertionError(f"unexpected command after NO_FASTBOOT: {cmd}")

            rc = mod.run_wave_main(
                [
                    "--image",
                    str(img),
                    "--out",
                    str(out_dir),
                    "--stock-boot",
                    str(stock),
                    "--no-ocr",
                ],
                run_cmd_fn=_fake_cmd,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc, 1)
            ua_calls = [c for c in calls if any("usb-attach.py" in tok for tok in c[0])]
            fb_calls = [c for c in calls if c[0] and c[0][0] == "fastboot"]
            self.assertEqual(len(ua_calls), 1, "must never retry usb-attach on NO_FASTBOOT")
            self.assertEqual(len(fb_calls), 0, "must never call fastboot after NO_FASTBOOT")
            self.assertEqual(ua_calls[0][1], "1")

            summary_path = out_dir / "summary.json"
            self.assertTrue(summary_path.is_file())
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "NO_FASTBOOT")
            self.assertTrue(summary["no_retry_aborted"])
            self.assertEqual(summary["usb_attach_rc"], 1)

            # Also verify --boot-via boot-sh single-shot circuit breaker
            out_dir2 = root / "wave-boot-sh-no-fb"
            boot_sh_calls = 0

            def _fake_boot_sh(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                nonlocal boot_sh_calls
                joined = " ".join(cmd)
                if "daily-use-regression.py" in joined:
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK\n", stderr="")
                if "lan-rescue.py" in joined:
                    payload = {"ok": True, "status": {"uptime_s": 3600, "batt_temp_dc": 280}}
                    return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")
                if "usbkick.sh" in joined:
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if "boot.sh" in joined:
                    boot_sh_calls += 1
                    self.assertEqual(env.get("ZIZHAN_BOOT_NO_RETRY"), "1")
                    return SimpleNamespace(
                        returncode=1,
                        stdout="NO_FASTBOOT (ZIZHAN_BOOT_NO_RETRY=1; skipping LAN reboot retry)\n",
                        stderr="",
                    )
                raise AssertionError(f"unexpected command: {cmd}")

            rc2 = mod.run_wave_main(
                [
                    "--image",
                    str(img),
                    "--out",
                    str(out_dir2),
                    "--stock-boot",
                    str(stock),
                    "--boot-via",
                    "boot-sh",
                    "--no-ocr",
                ],
                run_cmd_fn=_fake_boot_sh,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc2, 1)
            self.assertEqual(boot_sh_calls, 1)
            s2 = json.loads((out_dir2 / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(s2["status"], "NO_FASTBOOT")
            self.assertTrue(s2["no_retry_aborted"])

    def test_5_mock_8089_five_step_flow_pass_and_return_android(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root)
            stock = root / "boot_b.stock.img"
            stock.write_bytes(b"ANDROID!STOCK")
            out_dir = root / "wave-pass"

            zctl_log: list[tuple[str, ...]] = []
            returned_android = {"called": False}
            shot_idx = {"n": 0}

            def _fake_cmd(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                joined = " ".join(cmd)
                if "daily-use-regression.py" in joined:
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK\n", stderr="")
                if "lan-rescue.py" in joined:
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps({"ok": True, "status": {"uptime_s": 3000, "batt_temp_dc": 290}}),
                        stderr="",
                    )
                if "usbkick.sh" in joined or "usb-attach.py" in joined or (cmd and cmd[0] == "fastboot"):
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                raise AssertionError(f"unexpected command: {cmd}")

            def _fake_zctl(host: str, *zargs: str, timeout: float = 30.0):
                self.assertEqual(host, "127.0.0.1")
                self.assertGreater(timeout, 0)
                zctl_log.append(tuple(zargs))
                cmd = zargs[0]
                if cmd == "shot":
                    out_p = Path(zargs[zargs.index("-o") + 1])
                    shot_idx["n"] += 1
                    c = (40 + (shot_idx["n"] * 11) % 120, 90, 140)
                    _make_png(out_p, 64, 64, c)
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd == "health":
                    return SimpleNamespace(
                        returncode=0,
                        stdout="=== Zizhan Health Report (verdict=PASS) ===\nCrashes: 0\nDaemon split: ui_core=0 telemetry_bg=0\n",
                        stderr="",
                    )
                if cmd == "log":
                    return SimpleNamespace(returncode=0, stdout=_healthy_photos_klog(), stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            def _fake_return(**kwargs):
                returned_android["called"] = True
                return {"return_android_ok": True, "return_via": "mock-fastboot", "return_android_s": 12.0}

            rc = mod.run_wave_main(
                [
                    "--image",
                    str(img),
                    "--out",
                    str(out_dir),
                    "--stock-boot",
                    str(stock),
                    "--settle-scale",
                    "0",
                ],
                run_cmd_fn=_fake_cmd,
                discover_fn=lambda _deadline: "127.0.0.1",
                zctl_fn=_fake_zctl,
                ocr_fn=_mock_ocr_for_shot,
                return_android_fn=_fake_return,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(returned_android["called"])
            self.assertIn(("open", "bundle:com.apple.mobileslideshow"), zctl_log)

            summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "PASS")
            v = summary["photos_edit_verdict"]
            self.assertTrue(v["ok"], v)
            self.assertGreaterEqual(v["redline_categories"], 13)
            self.assertEqual(v["redline_hits"], 0)
            self.assertEqual(v["bo_fell_back_max"], 0)
            self.assertEqual(v["triage_blocking_count"], 0)
            self.assertEqual(v["shots_ok"], v["shots_total"])
            self.assertTrue(summary["steps"]["step4_delete_and_recover"]["duplicated_copy"])
            self.assertTrue((out_dir / "doctor.json").is_file())
            self.assertTrue((out_dir / "crash-triage.json").is_file())

    def test_6_black_screen_shot_blocks_verdict(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)

            def _fake_zctl(host: str, *zargs: str, timeout: float = 30.0):
                cmd = zargs[0]
                if cmd == "shot":
                    out_p = Path(zargs[zargs.index("-o") + 1])
                    rgb = (0, 0, 0) if "03c-photo-edit-rotated" in out_p.name else (64, 110, 160)
                    _make_png(out_p, 64, 64, rgb)
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd == "health":
                    return SimpleNamespace(returncode=0, stdout="Crashes: 0\nDaemon split: ui_core=0 telemetry_bg=0\n", stderr="")
                if cmd == "log":
                    return SimpleNamespace(returncode=0, stdout=_healthy_photos_klog(), stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            _, rep = mod.run_photos_edit_session(
                host="127.0.0.1",
                out_dir=out_dir,
                zctl_fn=_fake_zctl,
                ocr_fn=_mock_ocr_for_shot,
                sleep_fn=lambda _s: None,
                settle_scale=0.0,
            )
            v = rep["photos_edit_verdict"]
            self.assertFalse(v["ok"])
            self.assertFalse(v["checks"]["shots_valid_nonblack_ok"])
            self.assertIn("03c-photo-edit-rotated.png", v["black_shots"])

    def test_7_blocking_crash_and_bo_fallback_and_redline_intercepted(self) -> None:
        mod = _load_mod()

        def _run_with_klog(klog_text: str, health_out: str = "Crashes: 0\nDaemon split: ui_core=0 telemetry_bg=0\n"):
            with tempfile.TemporaryDirectory() as td:
                def _zctl(host: str, *zargs: str, timeout: float = 30.0):
                    cmd = zargs[0]
                    if cmd == "shot":
                        out_p = Path(zargs[zargs.index("-o") + 1])
                        _make_png(out_p, 64, 64, (80, 120, 160))
                        return SimpleNamespace(returncode=0, stdout="", stderr="")
                    if cmd == "health":
                        return SimpleNamespace(returncode=0, stdout=health_out, stderr="")
                    if cmd == "log":
                        return SimpleNamespace(returncode=0, stdout=klog_text, stderr="")
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

                _, rep = mod.run_photos_edit_session(
                    host="127.0.0.1",
                    out_dir=Path(td),
                    zctl_fn=_zctl,
                    ocr_fn=None,
                    sleep_fn=lambda _s: None,
                    settle_scale=0.0,
                )
                return rep

        # 7a. Blocking Photos SIGABRT crash caught by crash-triage
        crash_klog = _healthy_photos_klog(
            add_lines=(
                "Pong UI crash: MobileSlideShow[412] abort ns=10 code=0xdeadbeef "
                "pc=0x104001234 lr=0x104001200 sp=0x16f000000 cache_slide=0x10000000 why=edit_save_abort",
            )
        )
        rep_crash = _run_with_klog(crash_klog)
        self.assertFalse(rep_crash["photos_edit_verdict"]["ok"])
        self.assertFalse(rep_crash["photos_edit_verdict"]["checks"]["crash_triage_zero_blocking_ok"])
        self.assertGreaterEqual(rep_crash["photos_edit_verdict"]["triage_blocking_count"], 1)

        # 7b. GPU BO pool fallback > 0 intercepted
        rep_bo = _run_with_klog(_healthy_photos_klog(fell_back=3))
        self.assertFalse(rep_bo["photos_edit_verdict"]["ok"])
        self.assertFalse(rep_bo["photos_edit_verdict"]["checks"]["gpu_bo_pool_zero_fallback_ok"])
        self.assertEqual(rep_bo["photos_edit_verdict"]["bo_fell_back_max"], 3)

        # 7c. Kernel redline (SMMU FAULT) intercepted by klog-doctor
        rep_rl = _run_with_klog(_healthy_photos_klog(add_lines=("SMMU FAULT CB0 FSR=0x80000002",)))
        self.assertFalse(rep_rl["photos_edit_verdict"]["ok"])
        self.assertFalse(rep_rl["photos_edit_verdict"]["checks"]["klog_doctor_0_of_13_ok"])
        self.assertGreaterEqual(rep_rl["photos_edit_verdict"]["redline_hits"], 1)

    def test_8_atomic_json_write_and_cleanup(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "nested" / "summary.json"
            mod._write_json_atomic(dest, {"status": "INIT", "n": 1})
            self.assertEqual(json.loads(dest.read_text(encoding="utf-8")), {"status": "INIT", "n": 1})

            mod._write_json_atomic(dest, {"status": "PASS", "n": 2, "zh": "相册编辑"})
            self.assertEqual(json.loads(dest.read_text(encoding="utf-8"))["zh"], "相册编辑")
            leftovers = [p.name for p in dest.parent.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

            # Non-serializable object must fail before touching existing target and leave no .tmp file
            with self.assertRaises(TypeError):
                mod._write_json_atomic(dest, {"bad": object()})
            self.assertEqual(json.loads(dest.read_text(encoding="utf-8"))["status"], "PASS")
            leftovers_after = [p.name for p in dest.parent.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers_after, [])

    def test_9_esp_boot_skips_cooldown_keeps_thermal_and_returns_zero_abl(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root)
            out_dir = root / "photos-esp"
            calls: list[list[str]] = []

            def fake_run(cmd, *, env=None, timeout=60.0):
                self.assertGreater(timeout, 0)
                calls.append(list(cmd))
                joined = " ".join(cmd)
                if "daily-use-regression.py" in joined:
                    self.assertIn("--boot-via", cmd)
                    self.assertEqual(cmd[cmd.index("--boot-via") + 1], "esp-boot")
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK\n", stderr="")
                if "lan-rescue.py" in joined and "status" in joined:
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps({"ok": True, "status": {"uptime_s": 60, "batt_temp_dc": 305}}),
                        stderr="",
                    )
                if "esp-boot.py" in joined and " boot " in joined:
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps({"status": "PASS", "debugd_host": "10.0.0.2"}),
                        stderr="",
                    )
                if "esp-boot.py" in joined and "return-android" in joined:
                    self.assertTrue((out_dir / "klog-photos-edit.txt").is_file())
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"status": "PASS"}), stderr="")
                raise AssertionError(f"unexpected ABL command under esp-boot: {cmd}")

            def fake_zctl(host: str, *zargs: str, timeout: float = 30.0):
                c = zargs[0]
                if c == "shot":
                    out_p = Path(zargs[zargs.index("-o") + 1])
                    _make_png(out_p, 64, 64, (90, 120, 150))
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if c == "health":
                    return SimpleNamespace(returncode=0, stdout="Crashes: 0\nDaemon split: ui_core=0 telemetry_bg=0\n", stderr="")
                if c == "log":
                    return SimpleNamespace(returncode=0, stdout=_healthy_photos_klog(), stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            rc = mod.run_wave_main(
                [
                    "--image", str(img),
                    "--out", str(out_dir),
                    "--boot-via", "esp-boot",
                    "--no-ocr",
                    "--settle-scale", "0",
                ],
                run_cmd_fn=fake_run,
                zctl_fn=fake_zctl,
                ocr_fn=_mock_ocr_for_shot,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(rc, 0)
            summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "PASS")
            self.assertEqual(summary["boot_via"], "esp-boot")
            self.assertTrue(summary["cooldown_skipped_for_esp_boot"])
            self.assertTrue(summary["return_android_ok"])
            self.assertEqual(summary["return_via"], "esp-boot:return-android")
            self.assertFalse(any("usb-attach.py" in " ".join(c) or "usbkick.sh" in " ".join(c) for c in calls))


if __name__ == "__main__":
    unittest.main(verbosity=2)
