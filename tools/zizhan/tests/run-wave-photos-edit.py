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


def _make_canvas_png(path: Path, width: int, height: int, rects: list[tuple[int, int, int, int, tuple[int, int, int]]]) -> None:
    """Write a black RGB PNG with solid colored rectangles `(x0, y0, x1, y1, rgb)` painted on top."""
    buf = bytearray(width * height * 3)
    for x0, y0, x1, y1, (r, g, b) in rects:
        rx0, rx1 = max(0, x0), min(width, x1)
        ry0, ry1 = max(0, y0), min(height, y1)
        if rx0 >= rx1 or ry0 >= ry1:
            continue
        row_bytes = bytes((r, g, b)) * (rx1 - rx0)
        for y in range(ry0, ry1):
            off = (y * width + rx0) * 3
            buf[off : off + len(row_bytes)] = row_bytes

    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    rows = bytearray()
    stride = width * 3
    for y in range(height):
        rows.append(0)
        rows.extend(buf[y * stride : (y + 1) * stride])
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
                    self.assertIn("--wait-android-timeout-s", cmd)
                    self.assertEqual(cmd[cmd.index("--wait-android-timeout-s") + 1], "260.0")
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"status": "PASS"}), stderr="")
                raise AssertionError(f"unexpected ABL command under esp-boot: {cmd}")

            def fake_zctl(host: str, *zargs: str, timeout: float = 30.0):
                c = zargs[0]
                if c == "shot":
                    out_p = Path(zargs[zargs.index("-o") + 1])
                    rgb = (
                        (145, 110, 85)
                        if any(k in out_p.name for k in ("03a-photo-edit", "03b-photo-edit", "03c-photo-edit"))
                        else (90, 120, 150)
                    )
                    _make_png(out_p, 64, 64, rgb)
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

    def test_10_pick_bright_photo_grid_cell_avoids_black_collections_and_videos(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 10a. All-black grid falls back cleanly to PHOTOS_GRID_CELL_FALLBACK
            dark_p = root / "dark.png"
            _make_png(dark_p, 1080, 958, (2, 2, 2))
            res_dark = mod.pick_bright_photo_grid_cell(dark_p)
            self.assertFalse(res_dark["found"])
            self.assertEqual((res_dark["cx"], res_dark["cy"]), mod.PHOTOS_GRID_CELL_FALLBACK)

            # 10b. Grid with right-side Collections card (x>660, must ignore), a video tile (0:04),
            #      and a textured still-photo tile at x=[540..644], y=[220..324] -> must pick still photo
            grid_p = root / "grid.png"
            rects = [
                # Bright Collections card on right side (x >= 660 -> outside photo grid ROI)
                (700, 100, 980, 800, (240, 240, 240)),
                # Bright video tile at x=[200..310], y=[680..790] (tagged with OCR 0:04 -> must skip)
                (200, 680, 310, 790, (230, 220, 210)),
                (200, 680, 255, 735, (60, 60, 60)),
                # Real bright high-contrast still photo at x=[540..644], y=[220..324]
                (540, 220, 644, 324, (210, 200, 185)),
                (540, 220, 592, 272, (45, 50, 55)),
                (592, 272, 644, 324, (245, 240, 230)),
            ]
            _make_canvas_png(grid_p, 1080, 958, rects)
            ocr_vid = [{"text": "0:04", "cx": 295, "cy": 735}]
            res_bright = mod.pick_bright_photo_grid_cell(grid_p, ocr_items=ocr_vid)
            self.assertTrue(res_bright["found"], res_bright)
            self.assertGreaterEqual(res_bright["mean_luma"], 35.0)
            self.assertGreater(res_bright["contrast"], 20.0)
            self.assertTrue(540 <= res_bright["cx"] <= 644, res_bright)
            self.assertTrue(220 <= res_bright["cy"] <= 324, res_bright)

    def test_11_live_calibrated_wori4_controls_and_scroll_axis(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 11a. Synthetic 02a-photo-single.png matching 22H374 wori=4 blue icon layout
            single_p = root / "single.png"
            blue = (15, 125, 245)
            _make_canvas_png(
                single_p,
                1080,
                958,
                [
                    (40, 14, 46, 28, blue),         # top-right More (...)
                    (37, 932, 50, 941, blue),       # top-left Back chevron
                    (1012, 327, 1035, 346, blue),   # bottom-right Trash
                    (1016, 418, 1034, 439, blue),   # bottom capsule: Edit (sliders)
                    (1014, 468, 1035, 489, blue),   # bottom capsule: Info (i)
                    (1015, 518, 1034, 539, blue),   # bottom capsule: Favorite (heart)
                    (1012, 611, 1036, 630, blue),   # bottom-left Share
                ],
            )
            bot = mod.find_photo_single_bottom_controls(single_p)
            self.assertEqual(bot.get("trash"), (1023, 336))
            self.assertEqual(bot.get("edit"), (1024, 428))
            self.assertEqual(bot.get("info"), (1024, 478))
            self.assertEqual(bot.get("favorite"), (1024, 528))
            self.assertEqual(bot.get("share"), (1023, 620))
            top = mod.find_photo_single_top_controls(single_p)
            self.assertEqual(top.get("more"), (42, 20))
            self.assertEqual(top.get("back"), (43, 936))

            # 11b. Edit mode pixel detectors: Crop tab, Rotate icon, and Yellow Done pill
            edit_p = root / "edit.png"
            white = (235, 235, 235)
            yellow = (250, 205, 25)
            _make_canvas_png(
                edit_p,
                1080,
                958,
                [
                    (984, 360, 1004, 380, white),   # Crop tab (smallest y = visual right)
                    (984, 470, 1004, 490, white),   # Filters tab
                    (984, 580, 1004, 600, white),   # Adjust tab (largest y = visual left)
                    (40, 895, 56, 915, white),      # Top-left Flip icon
                    (40, 845, 56, 865, white),      # Top-left Rotate 90 icon
                    (36, 26, 62, 86, yellow),       # Top-right yellow Done pill
                ],
            )
            self.assertEqual(mod.find_photo_edit_crop_control(edit_p), (993, 369))
            self.assertEqual(mod.find_photo_edit_rotate_control(edit_p), (47, 854))
            self.assertEqual(mod.find_yellow_done_button(edit_p), (48, 55))

            # 11c. Session uses wori=4 x-axis scroll, skips Today-View swipe, and uses pixel Edit capsule
            #      WITHOUT falsely tapping center to hide an already-visible toolbar when OCR lacks "编辑".
            out_dir = root / "session-pixel"
            zctl_calls: list[tuple[str, ...]] = []

            def _fake_zctl(host: str, *zargs: str, timeout: float = 30.0):
                zctl_calls.append(tuple(zargs))
                cmd = zargs[0]
                if cmd == "shot":
                    out_p = Path(zargs[zargs.index("-o") + 1])
                    if "02c-photo-zoom-restored" in out_p.name or "02a-photo-single" in out_p.name:
                        _make_canvas_png(
                            out_p,
                            1080,
                            958,
                            [
                                (200, 200, 800, 750, (130, 145, 160)),
                                (1012, 327, 1035, 346, blue),
                                (1016, 418, 1034, 439, blue),
                                (1014, 468, 1035, 489, blue),
                                (1015, 518, 1034, 539, blue),
                                (1012, 611, 1036, 630, blue),
                            ],
                        )
                    elif "03a-photo-edit-mode" in out_p.name or "03b-photo-edit-crop" in out_p.name or "03c-photo-edit-rotated" in out_p.name:
                        _make_canvas_png(
                            out_p,
                            1080,
                            958,
                            [
                                (200, 200, 800, 750, (125, 150, 175)),
                                (984, 360, 1004, 380, white),
                                (984, 470, 1004, 490, white),
                                (984, 580, 1004, 600, white),
                                (40, 895, 56, 915, white),
                                (40, 845, 56, 865, white),
                                (36, 26, 62, 86, yellow),
                            ],
                        )
                    else:
                        _make_canvas_png(
                            out_p,
                            1080,
                            958,
                            [
                                (660, 0, 1080, 958, (38, 38, 42)),  # Collections area (ignored by grid picker)
                                (540, 220, 644, 324, (205, 195, 185)),
                                (540, 220, 592, 272, (45, 55, 65)),
                            ],
                        )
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
                ocr_fn=lambda _p: [],  # Empty OCR forces full pixel-detector path!
                sleep_fn=lambda _s: None,
                settle_scale=0.0,
            )
            self.assertTrue(rep["photos_edit_verdict"]["ok"], rep["photos_edit_verdict"])
            # Step 2 bright-cell picker targeted the textured tile inside [540..644, 220..324]
            s2 = rep["steps"]["step2_zoom_restore"]
            self.assertTrue(s2["grid_cell_pick"]["found"])
            self.assertTrue(540 <= s2["grid_cell_xy"][0] <= 644, s2)
            self.assertTrue(220 <= s2["grid_cell_xy"][1] <= 324, s2)
            # No stray wori=4 Today View swipe on unlock
            self.assertNotIn(("swipe", "540", "900", "540", "220", "--from-shot-scale", "2", "--ms", "200"), zctl_calls)
            # Step 1 scrolls along x-axis at y=320
            self.assertIn(("swipe", "820", "320", "220", "320", "--from-shot-scale", "2", "--ms", "180"), zctl_calls)
            self.assertIn(("swipe", "220", "320", "820", "320", "--from-shot-scale", "2", "--ms", "140"), zctl_calls)
            # Step 3 detected pixel Edit capsule, Crop tab, Rotate icon, and Yellow Done pill without toolbar-reveal hide
            s3 = rep["steps"]["step3_edit_crop_rotate_save"]
            self.assertEqual(s3["edit_source"], "pixel_capsule")
            self.assertEqual(s3["edit_xy"], [1024, 428])
            self.assertEqual(s3["crop_source"], "pixel")
            self.assertEqual(s3["rotate_source"], "pixel")
            self.assertEqual(s3["done_source"], "pixel_yellow")
            self.assertFalse(any(s["name"] == "03a0-photo-toolbar-reveal.png" for s in rep["shots"]))

    def test_12_info_popover_dismissal_horizontal_pan_and_edit_diff_gate(self) -> None:
        mod = _load_mod()
        blue = (15, 122, 232)
        white = (240, 240, 240)
        yellow = (245, 200, 15)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 12a. detect_photo_info_popover detects dark popover card + circular 'x' + solid-blue 'i',
            #      and has zero false positives on a clean single-photo view.
            clean_p = root / "clean_single.png"
            _make_canvas_png(
                clean_p,
                1080,
                958,
                [
                    (200, 420, 800, 880, (130, 145, 160)),
                    (1012, 327, 1035, 346, blue),
                    (1016, 418, 1034, 439, blue),
                    (1019, 421, 1031, 436, (10, 10, 12)),  # outlined edit sliders
                    (1014, 468, 1035, 489, blue),
                    (1018, 472, 1031, 485, (10, 10, 12)),  # outlined (not solid-filled) 'i'
                    (1015, 518, 1034, 539, blue),
                    (1018, 521, 1031, 536, (10, 10, 12)),  # outlined heart
                    (1012, 611, 1036, 630, blue),
                ],
            )
            det_clean = mod.detect_photo_info_popover(clean_p)
            self.assertFalse(det_clean["open"], det_clean)

            pop_p = root / "info_open.png"
            _make_canvas_png(
                pop_p,
                1080,
                958,
                [
                    (200, 420, 800, 880, (130, 145, 160)),
                    (50, 20, 420, 390, (36, 36, 39)),        # dark Info popover card
                    (82, 36, 110, 64, (66, 66, 70)),         # circular close button ring around (96, 50)
                    (91, 45, 101, 55, (165, 165, 170)),      # light 'x' glyph inside ring
                    (1012, 327, 1035, 346, blue),
                    (1016, 418, 1034, 439, blue),
                    (1019, 421, 1031, 436, (10, 10, 12)),    # outlined edit sliders
                    (1014, 468, 1035, 489, blue),            # solid-blue active 'i' disc
                    (1015, 518, 1034, 539, blue),
                    (1018, 521, 1031, 536, (10, 10, 12)),    # outlined heart
                    (1012, 611, 1036, 630, blue),
                ],
            )
            det_pop = mod.detect_photo_info_popover(pop_p)
            self.assertTrue(det_pop["open"], det_pop)
            self.assertIn("pixel_info_close_x", det_pop["reasons"])
            self.assertIn("pixel_info_btn_active_blue", det_pop["reasons"])
            self.assertIsNotNone(det_pop["close_xy"])
            self.assertTrue(80 <= det_pop["close_xy"][0] <= 112 and 34 <= det_pop["close_xy"][1] <= 66, det_pop)

            # 12b. Session dismisses Info popover on 02a, uses horizontal pan (never -x swipe-up),
            #      retries once if first 03a edit shot has 0.0 diff, and passes when retry enters Edit.
            zctl_calls: list[tuple[str, ...]] = []
            info_open = [True]
            edit_shot_n = [0]
            t_now = [0.0]
            open_ts: list[tuple[str, float]] = []

            def _vsleep(sec: float) -> None:
                t_now[0] += float(sec)

            def _fake_zctl_retry_ok(host: str, *zargs: str, timeout: float = 30.0):
                zctl_calls.append(tuple(zargs))
                cmd = zargs[0]
                if cmd == "open":
                    open_ts.append((zargs[1], t_now[0]))
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if cmd == "tap":
                    tx, ty = int(zargs[1]), int(zargs[2])
                    if 60 <= tx <= 120 and 30 <= ty <= 75:
                        info_open[0] = False
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if cmd == "shot":
                    out_p = Path(zargs[zargs.index("-o") + 1])
                    if "02a-photo-single" in out_p.name and info_open[0]:
                        out_p.write_bytes(pop_p.read_bytes())
                    elif "02a-photo-single" in out_p.name or "02c-photo-zoom-restored" in out_p.name or "03a1-photo-edit-retry-reveal" in out_p.name:
                        out_p.write_bytes(clean_p.read_bytes())
                    elif "03a-photo-edit-mode" in out_p.name:
                        edit_shot_n[0] += 1
                        if edit_shot_n[0] == 1:
                            # First attempt stayed on single photo (mean_abs_diff == 0.0)
                            out_p.write_bytes(clean_p.read_bytes())
                        else:
                            _make_canvas_png(
                                out_p,
                                1080,
                                958,
                                [
                                    (160, 160, 840, 780, (175, 130, 95)),
                                    (984, 360, 1004, 380, white),
                                    (984, 470, 1004, 490, white),
                                    (984, 580, 1004, 600, white),
                                    (40, 895, 56, 915, white),
                                    (40, 845, 56, 865, white),
                                    (36, 26, 62, 86, yellow),
                                ],
                            )
                    elif "03b-photo-edit-crop" in out_p.name or "03c-photo-edit-rotated" in out_p.name:
                        _make_canvas_png(
                            out_p,
                            1080,
                            958,
                            [
                                (160, 160, 840, 780, (165, 140, 105)),
                                (984, 360, 1004, 380, white),
                                (984, 470, 1004, 490, white),
                                (984, 580, 1004, 600, white),
                                (40, 895, 56, 915, white),
                                (40, 845, 56, 865, white),
                                (36, 26, 62, 86, yellow),
                            ],
                        )
                    else:
                        _make_canvas_png(
                            out_p,
                            1080,
                            958,
                            [
                                (660, 0, 1080, 958, (38, 38, 42)),
                                (540, 220, 644, 324, (205, 195, 185)),
                                (540, 220, 592, 272, (45, 55, 65)),
                            ],
                        )
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd == "health":
                    return SimpleNamespace(returncode=0, stdout="Crashes: 0\nDaemon split: ui_core=0 telemetry_bg=0\n", stderr="")
                if cmd == "log":
                    return SimpleNamespace(returncode=0, stdout=_healthy_photos_klog(), stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            _, rep_ok = mod.run_photos_edit_session(
                host="127.0.0.1",
                out_dir=root / "session-info-and-retry-ok",
                zctl_fn=_fake_zctl_retry_ok,
                ocr_fn=lambda _p: [],
                sleep_fn=_vsleep,
                clock_fn=lambda: t_now[0],
                settle_scale=1.0,
            )
            self.assertTrue(rep_ok["photos_edit_verdict"]["ok"], rep_ok["photos_edit_verdict"])
            self.assertTrue(rep_ok["steps"]["step2_zoom_restore"]["info_popover_dismissed"])
            self.assertFalse(info_open[0])
            # Horizontal pan along y-axis, never visual-up -x swipe
            self.assertIn(("swipe", "540", "620", "540", "380", "--from-shot-scale", "2", "--ms", "180"), zctl_calls)
            self.assertNotIn(("swipe", "640", "480", "420", "480", "--from-shot-scale", "2", "--ms", "180"), zctl_calls)
            s3_ok = rep_ok["steps"]["step3_edit_crop_rotate_save"]
            self.assertTrue(s3_ok["edit_retry_used"])
            self.assertTrue(s3_ok["edit_entered_ok"])
            self.assertGreaterEqual(s3_ok["single_vs_edit_diff"]["mean_abs_diff"], mod.EDIT_MODE_MIN_MEAN_ABS_DIFF)
            for (prev_t, prev_ts), (_cur_t, cur_ts) in zip(open_ts, open_ts[1:]):
                req = mod.OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S if prev_t.startswith("bundle:") else mod.OPEN_TARGET_MIN_GAP_S
                self.assertGreaterEqual(cur_ts - prev_ts, req - 1e-6)

            # 12c. If 03a remains identical to 02c even after retry (mean_abs_diff == 0.0), Step 3 MUST FAIL.
            def _fake_zctl_stuck_single(host: str, *zargs: str, timeout: float = 30.0):
                cmd = zargs[0]
                if cmd == "shot":
                    out_p = Path(zargs[zargs.index("-o") + 1])
                    out_p.write_bytes(clean_p.read_bytes())
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd == "health":
                    return SimpleNamespace(returncode=0, stdout="Crashes: 0\nDaemon split: ui_core=0 telemetry_bg=0\n", stderr="")
                if cmd == "log":
                    return SimpleNamespace(returncode=0, stdout=_healthy_photos_klog(), stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            _, rep_stuck = mod.run_photos_edit_session(
                host="127.0.0.1",
                out_dir=root / "session-edit-stuck",
                zctl_fn=_fake_zctl_stuck_single,
                ocr_fn=lambda _p: [],
                sleep_fn=lambda _s: None,
                settle_scale=0.0,
            )
            self.assertFalse(rep_stuck["photos_edit_verdict"]["ok"])
            self.assertFalse(rep_stuck["steps"]["step3_edit_crop_rotate_save"]["edit_entered_ok"])
            self.assertFalse(rep_stuck["steps"]["step3_edit_crop_rotate_save"]["ok"])

    def test_13_grid_return_cy_constraint_unlock_gate_and_dark_ui_nonblack(self) -> None:
        mod = _load_mod()
        blue = (15, 125, 245)
        white = (240, 240, 240)
        yellow = (245, 200, 15)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # 13a. pick_bright_photo_grid_cell enforces default cy <= int(h * 0.62)
            #      (avoids Featured/sidebar card at y=[700..920] while picking grid photo at y=[380..480]).
            cy_only_high = root / "cy_only_high.png"
            _make_canvas_png(
                cy_only_high,
                1080,
                958,
                [
                    (260, 760, 380, 920, (220, 210, 195)),
                    (260, 760, 320, 840, (40, 45, 50)),
                ],
            )
            res_high = mod.pick_bright_photo_grid_cell(cy_only_high)
            self.assertFalse(res_high["found"], res_high)

            cy_both = root / "cy_both.png"
            _make_canvas_png(
                cy_both,
                1080,
                958,
                [
                    (260, 760, 380, 920, (250, 250, 250)),
                    (260, 760, 320, 840, (20, 20, 20)),
                    (555, 405, 645, 495, (215, 205, 190)),
                    (555, 405, 600, 450, (55, 60, 65)),
                ],
            )
            res_both = mod.pick_bright_photo_grid_cell(cy_both)
            self.assertTrue(res_both["found"], res_both)
            self.assertLessEqual(res_both["cy"], int(958 * 0.62))
            self.assertTrue(555 <= res_both["cx"] <= 645 and 405 <= res_both["cy"] <= 495, res_both)

            # 13b. detect_recently_deleted_unlock_button locates blue '查看相簿' button on dark gate,
            #      and ignores bright pages or pure black pages.
            rd_locked_p = root / "rd_locked.png"
            _make_canvas_png(
                rd_locked_p,
                1080,
                958,
                [
                    (520, 420, 560, 540, (235, 235, 235)),  # white lock title glyphs
                    (612, 452, 626, 512, (12, 128, 248)),   # blue '查看相簿' button around (619, 482)
                ],
            )
            det_locked = mod.detect_recently_deleted_unlock_button(rd_locked_p)
            self.assertTrue(det_locked["detected"], det_locked)
            self.assertTrue(612 <= det_locked["cx"] <= 626, det_locked)
            self.assertTrue(452 <= det_locked["cy"] <= 512, det_locked)
            self.assertLess(det_locked["mean_luma"], 25.0)

            rd_bright_p = root / "rd_bright.png"
            _make_canvas_png(
                rd_bright_p,
                1080,
                958,
                [
                    (0, 0, 1080, 958, (90, 95, 100)),
                    (612, 452, 626, 512, (12, 128, 248)),
                ],
            )
            self.assertFalse(mod.detect_recently_deleted_unlock_button(rd_bright_p)["detected"])

            rd_black_p = root / "rd_black.png"
            _make_png(rd_black_p, 1080, 958, (0, 0, 0))
            self.assertFalse(mod.detect_recently_deleted_unlock_button(rd_black_p)["detected"])

            # 13c. analyze_png accepts legitimate dark-UI screens with bright glyphs (mean_luma < 2.0,
            #      max_luma >= 180, bright_80_ratio >= 0.0008, bright_80_est_px >= 400) while strictly
            #      rejecting dead black / dim / tiny-speck screens.
            dark_ui_p = root / "dark_ui.png"
            _make_canvas_png(
                dark_ui_p,
                1080,
                958,
                [
                    (520, 420, 550, 500, (240, 240, 240)),  # 30x80 = 2400 bright px -> mean_luma ~ 0.56
                    (612, 452, 626, 512, (12, 128, 248)),   # 14x60 = 840 blue px
                ],
            )
            a_dark_ui = mod.analyze_png(dark_ui_p)
            self.assertTrue(a_dark_ui["ok"], a_dark_ui)
            self.assertTrue(a_dark_ui["dark_ui_nonblack"], a_dark_ui)
            self.assertLess(a_dark_ui["mean_luma"], 2.0)
            self.assertGreaterEqual(a_dark_ui["max_luma"], 180.0)

            dead_dim_p = root / "dead_dim.png"
            _make_png(dead_dim_p, 1080, 958, (10, 10, 10))
            self.assertFalse(mod.analyze_png(dead_dim_p)["ok"])

            dead_black_p = root / "dead_black.png"
            _make_png(dead_black_p, 1080, 958, (0, 0, 0))
            self.assertFalse(mod.analyze_png(dead_black_p)["ok"])

            dead_speck_p = root / "dead_speck.png"
            _make_canvas_png(dead_speck_p, 1080, 958, [(10, 10, 20, 20, (255, 255, 255))])
            self.assertFalse(mod.analyze_png(dead_speck_p)["ok"])

            # 13d. End-to-end session verifies Step 1 reverse scroll-back (01b), launch fallback when
            #      01b lacks a bright photo, and Step 4 auto-unlock of Recently Deleted blue gate.
            zctl_calls: list[tuple[str, ...]] = []
            rd_unlocked = [False]
            single_p = root / "single_13d.png"
            _make_canvas_png(
                single_p,
                1080,
                958,
                [
                    (200, 200, 800, 750, (130, 145, 160)),
                    (1012, 327, 1035, 346, blue),
                    (1016, 418, 1034, 439, blue),
                    (1014, 468, 1035, 489, blue),
                    (1015, 518, 1034, 539, blue),
                    (1012, 611, 1036, 630, blue),
                ],
            )
            edit_p = root / "edit_13d.png"
            _make_canvas_png(
                edit_p,
                1080,
                958,
                [
                    (160, 160, 840, 780, (175, 130, 95)),
                    (984, 360, 1004, 380, white),
                    (984, 470, 1004, 490, white),
                    (984, 580, 1004, 600, white),
                    (40, 895, 56, 915, white),
                    (40, 845, 56, 865, white),
                    (36, 26, 62, 86, yellow),
                ],
            )

            def _fake_zctl_13d(host: str, *zargs: str, timeout: float = 30.0):
                zctl_calls.append(tuple(zargs))
                cmd = zargs[0]
                if cmd == "tap":
                    tx, ty = int(zargs[1]), int(zargs[2])
                    if 605 <= tx <= 635 and 450 <= ty <= 515:
                        rd_unlocked[0] = True
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if cmd == "shot":
                    out_p = Path(zargs[zargs.index("-o") + 1])
                    nm = out_p.name
                    if nm == "00-photos-launch.png":
                        out_p.write_bytes(cy_both.read_bytes())
                    elif nm in ("01-photos-grid-scrolled.png", "01b-photos-grid-returned.png"):
                        # Simulate dim/unreturned 01b with bright card only at y>0.62*h -> forces launch fallback
                        out_p.write_bytes(cy_only_high.read_bytes())
                    elif nm in ("02a-photo-single.png", "02b-photo-zoomed.png", "02c-photo-zoom-restored.png", "03d-photo-edit-saved.png"):
                        out_p.write_bytes(single_p.read_bytes())
                    elif nm in ("03a-photo-edit-mode.png", "03b-photo-edit-crop.png", "03c-photo-edit-rotated.png"):
                        out_p.write_bytes(edit_p.read_bytes())
                    elif nm == "04c-recently-deleted.png":
                        if not rd_unlocked[0]:
                            out_p.write_bytes(rd_locked_p.read_bytes())
                        else:
                            out_p.write_bytes(dark_ui_p.read_bytes())
                    else:
                        out_p.write_bytes(dark_ui_p.read_bytes())
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd == "health":
                    return SimpleNamespace(returncode=0, stdout="Crashes: 0\nDaemon split: ui_core=0 telemetry_bg=0\n", stderr="")
                if cmd == "log":
                    return SimpleNamespace(returncode=0, stdout=_healthy_photos_klog(), stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            _, rep_13d = mod.run_photos_edit_session(
                host="127.0.0.1",
                out_dir=root / "session-13d",
                zctl_fn=_fake_zctl_13d,
                ocr_fn=lambda _p: [],
                sleep_fn=lambda _s: None,
                settle_scale=0.0,
            )
            self.assertTrue(rep_13d["photos_edit_verdict"]["ok"], rep_13d["photos_edit_verdict"])
            self.assertTrue(rep_13d["steps"]["step1_grid_scroll"]["returned_shot_ok"])
            self.assertTrue(any(s["name"] == "01b-photos-grid-returned.png" for s in rep_13d["shots"]))
            ret_swipes = [
                c for c in zctl_calls
                if c == ("swipe", "220", "320", "820", "320", "--from-shot-scale", "2", "--ms", "180")
            ]
            self.assertEqual(len(ret_swipes), 2)
            s2 = rep_13d["steps"]["step2_zoom_restore"]
            self.assertEqual(s2["grid_cell_source"], "launch_fallback")
            self.assertTrue(555 <= s2["grid_cell_xy"][0] <= 645 and 405 <= s2["grid_cell_xy"][1] <= 495, s2)
            s4 = rep_13d["steps"]["step4_delete_and_recover"]
            self.assertTrue(s4["recently_deleted_gate_unlocked"])
            self.assertTrue(rd_unlocked[0])
            self.assertIsNotNone(s4["recently_deleted_unlock_xy"])
            self.assertTrue(612 <= s4["recently_deleted_unlock_xy"][0] <= 626, s4)
            self.assertTrue(452 <= s4["recently_deleted_unlock_xy"][1] <= 512, s4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
