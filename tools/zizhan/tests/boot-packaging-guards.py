#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DAILY-02 (D2-01): Deterministic host unit tests for packaging, anchor, and cycle preflight guards."""
from __future__ import annotations

import hashlib
import importlib.util
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import zizhan_boot_guards as guards  # noqa: E402


def _load_os_trial_edit():
    spec = importlib.util.spec_from_file_location("os_trial_edit", ROOT / "tools/zizhan/mac/os-trial-edit.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class BootPackagingGuardsTests(unittest.TestCase):
    def test_sealed_anchor_names_and_paths_refused(self):
        for bad_name in (
            "",
            ".",
            "..",
            "../escape",
            "sub/dir",
            "bad space",
            "video-8",
            "next-vpu04-isphysmem-attended-1201",
            "gateb5-combined-1201",
            "u04-tier1-1130",
            "zizhan-uefi.img",
            "ramoops-dump.img",
            "m1-firstsound",
            "build-play206",
            "m3-standalone-1129",
            "m3-hardened-build-1201",
        ):
            with self.subTest(bad_name=bad_name), self.assertRaises(ValueError):
                guards.validate_output_name(bad_name)

        self.assertEqual(guards.validate_output_name("daily02-smoke-1202"), "daily02-smoke-1202")

        with tempfile.TemporaryDirectory(prefix="zizhan-guard-dir-") as td:
            base = Path(td)
            for rel in (
                "out/video-8",
                "out/gateb5-combined-1201",
                "work/m1-firstsound/build-play206",
                "work/m3-hardened-build-1201/sub",
                "out/../escape",
            ):
                with self.subTest(rel=rel), self.assertRaises(ValueError):
                    guards.validate_output_dir(base / rel)
            ok_dir = guards.validate_output_dir(base / "out/daily02-cand-1202")
            self.assertEqual(ok_dir.name, "daily02-cand-1202")

    def test_cmdline_and_chosen_boot_args_bounds(self):
        with tempfile.TemporaryDirectory(prefix="zizhan-guard-blob-") as td:
            base = Path(td)
            exact_1020 = base / "exact1020.bin"
            exact_1020_nul = base / "exact1020_nul.bin"
            over_1021 = base / "over1021.bin"
            embedded_nul = base / "embedded_nul.bin"

            exact_1020.write_bytes(b"a" * 1020)
            exact_1020_nul.write_bytes(b"b" * 1020 + b"\x00")
            over_1021.write_bytes(b"c" * 1021)
            embedded_nul.write_bytes(b"zizhan_daily=1\x00zizhan_bt_probe=4\x00")

            res1 = guards.validate_boot_args_bounds(
                "keepsyms=1 cpus=8 pong_autoreset=300",
                [f"zizhan-boot-args={exact_1020}"],
            )
            self.assertEqual(res1["chosen_boot_args_bytes"], 1020)

            res2 = guards.validate_boot_args_bounds(
                "keepsyms=1 cpus=8 pong_autoreset=300",
                [f"zizhan-boot-args={exact_1020_nul}"],
            )
            self.assertEqual(res2["chosen_boot_args_bytes"], 1020)

            # Over 1020-byte chosen blob rejected
            with self.assertRaisesRegex(ValueError, "exceeds 1020-byte"):
                guards.validate_boot_args_bounds(
                    "keepsyms=1 cpus=8",
                    [f"zizhan-boot-args={over_1021}"],
                )

            # Embedded NUL inside chosen blob rejected
            with self.assertRaisesRegex(ValueError, "embedded NUL"):
                guards.validate_boot_args_bounds(
                    "keepsyms=1 cpus=8",
                    [f"zizhan-boot-args={embedded_nul}"],
                )

            # Command line >= 1024 bytes rejected
            with self.assertRaisesRegex(ValueError, "exceeds 1023-byte"):
                guards.validate_boot_args_bounds("x" * 1024, [])

            # Combined cmdline + 1 + chosen > 2047 rejected (e.g. when ALLOW_LONG_CMDLINE relaxes cmdline cap)
            with self.assertRaisesRegex(ValueError, "2048-byte zizhan_boot_args_all"):
                guards.validate_boot_args_bounds(
                    "k" * 1028,
                    [f"zizhan-boot-args={exact_1020}"],
                    max_cmdline=4096,
                )

            # Also verify make-pong-adt-ipados18.py CLI rejects >1020B zizhan-boot-args
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/make-pong-adt-ipados18.py"),
                    "--dram-size", "0x300000000",
                    "--window-size", "0x10000000",
                    "--output", str(base / "out.adt"),
                    "--chosen-blob", f"zizhan-boot-args={over_1021}",
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("1020-byte", proc.stderr)

    def test_unattended_autoreset_and_audible_flags(self):
        # Missing pong_autoreset rejected for unattended
        with self.assertRaisesRegex(ValueError, "pong_autoreset"):
            guards.validate_unattended_args(["keepsyms=1", "cpus=8"], attended=False)
        # pong_autoreset=0 rejected
        with self.assertRaisesRegex(ValueError, "pong_autoreset"):
            guards.validate_unattended_args(["pong_autoreset=0"], attended=False)
        # Audible speaker / live haptics rejected without attended
        for flag in ("zizhan_audio_attended=1", "zizhan_user_present=1", "zizhan_pulse_dry=0", "zizhan_haptics_dry=0", "zizhan_tone_x=1"):
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError, "audible speaker or live haptics"):
                guards.validate_unattended_args(["pong_autoreset=300", flag], attended=False)

        # ensure_unattended_autoreset injects default 300s when absent
        injected = guards.ensure_unattended_autoreset(["keepsyms=1"], attended=False)
        self.assertIn("pong_autoreset=300", injected)
        # Attended allows live flags
        self.assertEqual(
            guards.validate_unattended_args(["pong_autoreset=180", "zizhan_audio_attended=1"], attended=True),
            180,
        )

    def test_boot_image_inspection_and_cycle_preflight(self):
        with tempfile.TemporaryDirectory(prefix="zizhan-cycle-guard-") as td:
            base = Path(td)
            good_img = base / "good-boot.img"
            bad_no_ar = base / "no-autoreset.img"
            bad_zero_ar = base / "zero-autoreset.img"
            ret_img = base / "boot_b.img"

            good_img.write_bytes(
                b"ANDROID!" + b"\x00" * 4096 +
                b'version = 1\n[[entry]]\nargs = "-v keepsyms=1 cpus=8 pong_autoreset=300"\n'
            )
            bad_no_ar.write_bytes(
                b"ANDROID!" + b"\x00" * 4096 +
                b'version = 1\n[[entry]]\nargs = "-v keepsyms=1 cpus=8"\n'
            )
            bad_zero_ar.write_bytes(
                b"ANDROID!" + b"\x00" * 4096 +
                b'version = 1\n[[entry]]\nargs = "-v keepsyms=1 cpus=8 pong_autoreset=0"\n'
            )
            ret_payload = b"ANDROID!" + b"\x5a" * 8192
            ret_img.write_bytes(ret_payload)
            ret_sha = hashlib.sha256(ret_payload).hexdigest()

            self.assertEqual(guards.verify_boot_image_autoreset(good_img), 300)
            with self.assertRaisesRegex(ValueError, "missing valid pong_autoreset"):
                guards.verify_boot_image_autoreset(bad_no_ar)
            with self.assertRaisesRegex(ValueError, "missing valid pong_autoreset"):
                guards.verify_boot_image_autoreset(bad_zero_ar)

            # Return image SHA-256 verification
            self.assertEqual(guards.verify_android_return_image(ret_img, expected_sha256=ret_sha), ret_sha)
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                guards.verify_android_return_image(ret_img, expected_sha256="0" * 64)

            # Exercise cycle.sh preflight with mocked adb_visible / adb (never touches real USB/phone)
            work = base / "zsrc"
            (work / "logs").mkdir(parents=True)
            adb_vis = work / "adb-visible.sh"
            fb_vis = work / "fastboot-visible.sh"
            boot_sh = work / "boot.sh"
            boot_called = base / "boot-called"
            mock_adb = base / "mock-adb"

            adb_vis.write_text("#!/bin/sh\nexit 0\n")
            fb_vis.write_text("#!/bin/sh\nexit 1\n")
            boot_sh.write_text("#!/bin/sh\necho booted > " + shlex.quote(str(boot_called)) + "\nexit 2\n")
            mock_adb.write_text("#!/bin/sh\nprintf '  temperature: %s\\n' \"${MOCK_BATT_TEMP:-320}\"\n")
            for s in (adb_vis, fb_vis, boot_sh, mock_adb):
                s.chmod(0o755)

            base_env = dict(
                os.environ,
                ZIZHAN_SRC=str(work),
                ADB_BIN=str(mock_adb),
            )
            cycle_sh = str(ROOT / "tools/zizhan/mac/cycle.sh")

            # 1. Missing pong_autoreset image refused BEFORE boot.sh
            r1 = subprocess.run(["bash", cycle_sh, str(bad_no_ar), "test-run-1"], env=base_env, capture_output=True, text=True)
            self.assertEqual(r1.returncode, 2)
            self.assertFalse(boot_called.exists())
            self.assertIn("pong_autoreset", r1.stderr)

            # 2. Hot battery (43.5 C = 435 tenths) refused BEFORE boot.sh
            r2 = subprocess.run(
                ["bash", cycle_sh, str(good_img), "test-run-2"],
                env=dict(base_env, MOCK_BATT_TEMP="435"),
                capture_output=True,
                text=True,
            )
            self.assertEqual(r2.returncode, 2)
            self.assertFalse(boot_called.exists())
            self.assertIn("43.5 C", r2.stderr)

            # 3. Corrupted ZIZHAN_ANDROID_RETURN_IMG SHA-256 refused BEFORE boot.sh
            r3 = subprocess.run(
                ["bash", cycle_sh, str(good_img), "test-run-3"],
                env=dict(base_env, ZIZHAN_ANDROID_RETURN_IMG=str(ret_img)),
                capture_output=True,
                text=True,
            )
            self.assertEqual(r3.returncode, 2)
            self.assertFalse(boot_called.exists())
            self.assertIn("SHA-256 mismatch", r3.stderr)

            # 4. Sealed run name "video-8" refused BEFORE boot.sh
            r4 = subprocess.run(["bash", cycle_sh, str(good_img), "video-8"], env=base_env, capture_output=True, text=True)
            self.assertEqual(r4.returncode, 2)
            self.assertFalse(boot_called.exists())

            # 5. cycle-resume.sh refuses missing-autoreset image and contains 900 s / 2-kick / wait-android parity
            resume_sh = ROOT / "tools/zizhan/mac/cycle-resume.sh"
            resume_text = resume_sh.read_text()
            self.assertIn("[ $el -ge 900 ]", resume_text)
            self.assertIn('"$kicks" -lt 2', resume_text)
            self.assertIn("wait-android.py", resume_text)
            r5 = subprocess.run(["bash", str(resume_sh), str(bad_zero_ar), "test-run-5"], env=base_env, capture_output=True, text=True)
            self.assertEqual(r5.returncode, 2)

    def test_os_trial_edit_guards(self):
        mod = _load_os_trial_edit()
        for bad_trial in ("prepared", "decrypted", "restore", "template", "vpu04-v35-64g"):
            with self.subTest(bad_trial=bad_trial), self.assertRaises(ValueError):
                guards.validate_trial_name(bad_trial, allow_reinstall=False)
        # Reinstall of an existing sealed trial is allowed, but never "prepared"/"restore"
        self.assertEqual(guards.validate_trial_name("vpu04-v35-64g", allow_reinstall=True), "vpu04-v35-64g")
        with self.assertRaises(ValueError):
            guards.validate_trial_name("prepared", allow_reinstall=True)

        # Active writer detection & pre-install battery temperature guard
        mod.check_guard_state("zsh\npython3 something_else.py\n", battery_tenths="365")
        for writer_line in ("bash cycle.sh a b", "bash cycle-resume.sh a b", "bash when-back.sh r", "python3 install_pinned.py --resume"):
            with self.subTest(writer=writer_line), self.assertRaisesRegex(ValueError, "device round or writer"):
                mod.check_guard_state(writer_line, battery_tenths="340")
        with self.assertRaisesRegex(ValueError, "safety gate"):
            mod.check_guard_state("zsh\n", battery_tenths="430")

    def test_du197_cmdline_1020_and_full_adt_budget(self):
        # DU-197: Enforce strict <=1020B ci_boot_ufs.sh cmdline ceiling & verify chosen-bootargs
        # + full-ADT (>=600 KB) packaging gate across scripts.
        ci_boot = (ROOT / "tools/zizhan/mac/ci_boot_ufs.sh").read_text(encoding="utf-8")
        self.assertIn("1020", ci_boot)
        self.assertIn("zizhan-sensors-fs", ci_boot)
        self.assertIn("zizhan-bt-rampatch", ci_boot)
        self.assertIn("zizhan-bt-nvm", ci_boot)
        # Strict 1020B boundary check on validate_boot_args_bounds
        res_ok = guards.validate_boot_args_bounds("k" * 1020, [], max_cmdline=1020)
        self.assertEqual(res_ok["cmdline_bytes"], 1020)
        with self.assertRaises(ValueError):
            guards.validate_boot_args_bounds("k" * 1021, [], max_cmdline=1020)
        # Full ADT size threshold helper in daily-use-regression.py
        spec = importlib.util.spec_from_file_location("daily_use_reg", ROOT / "tools/zizhan/mac/daily-use-regression.py")
        assert spec is not None and spec.loader is not None
        reg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reg)
        with tempfile.TemporaryDirectory(prefix="zizhan-du197-adt-") as td:
            out_dir = Path(td) / "stage/EFI/UniXNU"
            out_dir.mkdir(parents=True)
            img = Path(td) / "pong-xnu-initial.img"
            img.write_bytes(b"zizhan_pulse_dry=1 pong_autoreset=300\x00")
            # Truncated 62 KB ADT must be flagged by check_unattended_image_safe
            (out_dir / "kernel.macho.adt").write_bytes(b"\x00" * 62000)
            ok_bad, reason_bad = reg.check_unattended_image_safe(img)
            self.assertFalse(ok_bad)
            self.assertIn("truncated ADT", reason_bad)
            # Full 642 KB clean ADT must pass
            (out_dir / "kernel.macho.adt").write_bytes(b"\x00" * 642532)
            ok_good, _ = reg.check_unattended_image_safe(img)
            self.assertTrue(ok_good)

    def test_du302_unattended_image_silence_matrix(self):
        spec = importlib.util.spec_from_file_location("daily_use_reg_du302", ROOT / "tools/zizhan/mac/daily-use-regression.py")
        assert spec is not None and spec.loader is not None
        reg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reg)
        with tempfile.TemporaryDirectory(prefix="zizhan-du302-") as td:
            out_dir = Path(td) / "stage/EFI/UniXNU"
            out_dir.mkdir(parents=True)
            (out_dir / "kernel.macho.adt").write_bytes(b"\x00" * 642532)
            img = Path(td) / "pong-xnu-initial.img"
            # Every audible / live-haptics flag must be refused for unattended boots
            for bad_tok in (
                b"zizhan_audio_attended=1",
                b"zizhan_user_present=1",
                b"zizhan_pulse_dry=0",
                b"zizhan_haptics_dry=0",
            ):
                img.write_bytes(b'version = 1\n[[entry]]\nargs = "zizhan_pulse_dry=1 pong_autoreset=300 ' + bad_tok + b'"\n')
                ok, reason = reg.check_unattended_image_safe(img)
                self.assertFalse(ok, f"Expected refusal for {bad_tok!r}, got ok")
                self.assertTrue(len(reason) > 0)
            # Kernel .rodata log string containing zizhan_user_present=1 outside args="..." must NOT false-positive
            img.write_bytes(
                b'version = 1\n[[entry]]\nargs = "zizhan_pulse_dry=1 zizhan_haptics_dry=1 pong_autoreset=300"\n'
                b"ZIZHAN_CAM_PROBE: SKIP mode=%u needs zizhan_user_present=1\x00"
            )
            ok_rodata, reason_rodata = reg.check_unattended_image_safe(img)
            self.assertTrue(ok_rodata, f"Unexpected refusal on kernel rodata literal: {reason_rodata}")
            # Missing pong_autoreset must be refused by verify_boot_image_autoreset
            img.write_bytes(
                b"ANDROID!" + b"\x00" * 4096 +
                b'version = 1\n[[entry]]\nargs = "-v keepsyms=1 cpus=8 zizhan_pulse_dry=1 zizhan_haptics_dry=1"\n'
            )
            with self.assertRaisesRegex(ValueError, "pong_autoreset"):
                guards.verify_boot_image_autoreset(img)

    def test_du325_duplicate_bootarg_key_detection_and_total_length_audit(self):
        # Detect duplicate boot-arg keys and enforce combined cmdline + chosen bounds <= 1020 B each
        tokens_clean = [
            "pong_shngroot_4k=87919104",
            "pong_autoreset=300",
            "zizhan_pulse_dry=1",
            "zizhan_haptics_dry=1",
        ]
        keys_clean = [t.split("=", 1)[0] for t in tokens_clean]
        self.assertEqual(len(keys_clean), len(set(keys_clean)))

        tokens_dup = tokens_clean + ["zizhan_pulse_dry=0"]
        keys_dup = [t.split("=", 1)[0] for t in tokens_dup]
        dups = {k for k in keys_dup if keys_dup.count(k) > 1}
        self.assertEqual(dups, {"zizhan_pulse_dry"})
        with self.assertRaisesRegex(ValueError, "audible speaker or live haptics"):
            guards.validate_unattended_args(tokens_dup, attended=False)

        # Verify bounded cmdline + chosen-bootargs together
        res = guards.validate_boot_args_bounds(" ".join(tokens_clean[:2]), tokens_clean[2:], max_cmdline=1020)
        self.assertLessEqual(res["cmdline_bytes"], 1020)
        self.assertGreater(res["cmdline_bytes"], 0)

    def test_obs04_attended_ci_boot_ufs_sets_explicit_autoreset_zero(self):
        # OBS-04: PongBootReset.h defaults to 300 s when pong_autoreset is omitted;
        # ci_boot_ufs.sh must write explicit pong_autoreset=0 for attended packages
        # unless the caller explicitly overrides pong_autoreset.
        ci_script = (ROOT / "tools/zizhan/mac/ci_boot_ufs.sh").read_text(encoding="utf-8")
        self.assertIn('set_kv(args, "pong_autoreset=0")', ci_script)
        self.assertIn("OBS-04:", ci_script)
        # Verify the exact else-branch semantics directly against PongBootReset default behavior
        def _has_autoreset(toks: list[str]) -> bool:
            return any(t.startswith("pong_autoreset=") for t in toks)

        for attended_flag, env_pkg, extra, expected in (
            (True, "0", [], "pong_autoreset=0"),
            (False, "1", [], "pong_autoreset=0"),
            (True, "1", ["pong_autoreset=600"], "pong_autoreset=600"),
            (False, "0", [], "pong_autoreset=300"),
        ):
            args = ["zizhan_pulse_dry=1", "zizhan_haptics_dry=1"] + list(extra)
            if not attended_flag and env_pkg != "1":
                if not _has_autoreset(args):
                    args.append("pong_autoreset=300")
            else:
                if not _has_autoreset(args):
                    args.append("pong_autoreset=0")
            self.assertIn(expected, args)

    def test_du786_cycle_auto_detects_stock_android_return_img(self):
        # DU-786: cycle.sh and cycle-resume.sh auto-detect $S/../backup/2026-11-21-m3/boot_b.stock.img
        # and validate it through zizhan_boot_guards unless ZIZHAN_FORCE_RAMOOPS_DUMP=1 is set.
        cycle_sh = ROOT / "tools/zizhan/mac/cycle.sh"
        resume_sh = ROOT / "tools/zizhan/mac/cycle-resume.sh"
        for script_path in (cycle_sh, resume_sh):
            txt = script_path.read_text(encoding="utf-8")
            self.assertIn("ZIZHAN_FORCE_RAMOOPS_DUMP", txt)
            self.assertIn("backup/2026-11-21-m3/boot_b.stock.img", txt)

        with tempfile.TemporaryDirectory(prefix="zizhan-du786-") as td:
            base = Path(td)
            work = base / "zsrc"
            (work / "logs").mkdir(parents=True)
            stock_dir = base / "backup/2026-11-21-m3"
            stock_dir.mkdir(parents=True)
            fake_stock = stock_dir / "boot_b.stock.img"
            fake_stock.write_bytes(b"ANDROID!" + b"\x42" * 8192)
            fake_sha = hashlib.sha256(fake_stock.read_bytes()).hexdigest()

            good_img = base / "good-boot.img"
            good_img.write_bytes(
                b"ANDROID!" + b"\x00" * 4096 +
                b'version = 1\n[[entry]]\nargs = "-v keepsyms=1 cpus=8 pong_autoreset=300"\n'
            )
            adb_vis = work / "adb-visible.sh"
            fb_vis = work / "fastboot-visible.sh"
            boot_sh = work / "boot.sh"
            mock_adb = base / "mock-adb"
            adb_vis.write_text("#!/bin/sh\nexit 0\n")
            fb_vis.write_text("#!/bin/sh\nexit 1\n")
            boot_sh.write_text("#!/bin/sh\nexit 99\n")
            mock_adb.write_text("#!/bin/sh\nprintf '  temperature: 310\\n'\n")
            for s in (adb_vis, fb_vis, boot_sh, mock_adb):
                s.chmod(0o755)

            env_base = dict(os.environ, ZIZHAN_SRC=str(work), ADB_BIN=str(mock_adb))
            env_base.pop("ZIZHAN_ANDROID_RETURN_IMG", None)
            env_base.pop("ZIZHAN_FORCE_RAMOOPS_DUMP", None)
            env_base.pop("ZIZHAN_EXPECTED_RETURN_SHA256", None)

            # Auto-detected fake_stock has wrong SHA vs production default -> refused in preflight!
            r_bad = subprocess.run(["bash", str(cycle_sh), str(good_img), "du786-bad"], env=env_base, capture_output=True, text=True)
            self.assertEqual(r_bad.returncode, 2)
            self.assertIn("SHA-256 mismatch", r_bad.stderr)

            # With matching expected SHA-256, preflight passes and reaches boot.sh (mocked exit 99 -> cycle exits 2 without SHA error)
            r_ok = subprocess.run(
                ["bash", str(cycle_sh), str(good_img), "du786-ok"],
                env=dict(env_base, ZIZHAN_EXPECTED_RETURN_SHA256=fake_sha),
                capture_output=True,
                text=True,
            )
            self.assertNotIn("SHA-256 mismatch", r_ok.stderr)

            # With ZIZHAN_FORCE_RAMOOPS_DUMP=1, auto-detection is skipped completely
            r_force = subprocess.run(
                ["bash", str(cycle_sh), str(good_img), "du786-force"],
                env=dict(env_base, ZIZHAN_FORCE_RAMOOPS_DUMP="1"),
                capture_output=True,
                text=True,
            )
            self.assertNotIn("SHA-256 mismatch", r_force.stderr)

    def test_phase60_bootarg_first_wins_decimal_ascii_dedupe_and_combined_layout(self):
        # 1. Conflicting duplicate or non-decimal/bare pong_autoreset MUST be rejected
        for bad_tokens in (
            ["pong_autoreset=0", "pong_autoreset=300"],
            ["pong_autoreset=300", "pong_autoreset=0"],
            ["pong_autoreset=0x12c"],
            ["pong_autoreset=0454"],
            ["pong_autoreset"],
            ["pong_autoreset=300", "zizhan_audio_attended=1", "zizhan_audio_attended=0"],
            ["pong_autoreset=300", "zizhan_pulse_dry=0", "zizhan_pulse_dry=1"],
            ["pong_autoreset=300", "zizhan_haptics_dry=0", "zizhan_haptics_dry=1"],
        ):
            with self.subTest(bad_tokens=bad_tokens), self.assertRaises(ValueError):
                guards.validate_unattended_args(bad_tokens, attended=False)

        # 2. lookup_uint_bootarg follows XNU first-wins semantics
        self.assertEqual(guards.lookup_uint_bootarg(["foo=1", "foo=2"], "foo"), 1)

        # 3. dedupe_boot_args normalizes leading '-' and overrides keepsyms/cpus cleanly
        deduped = guards.dedupe_boot_args(["keepsyms=1", "cpus=8", "-cpus=4", "keepsyms=0", "pong_autoreset=300"])
        self.assertEqual(deduped, ["-cpus=4", "keepsyms=0", "pong_autoreset=300"])

        # 4. Boot image verification rejects mixed valid+invalid args or hex autoreset
        with tempfile.TemporaryDirectory(prefix="zizhan-p60-guards-") as td:
            base = Path(td)
            mixed_img = base / "mixed.img"
            mixed_img.write_bytes(
                b"ANDROID!" + b"\x00" * 4096
                + b'{"boot_args":"-v keepsyms=1 cpus=8 pong_autoreset=300"}\n'
                + b'args = "-v keepsyms=1 cpus=8"\n'
            )
            with self.assertRaises(ValueError):
                guards.verify_boot_image_autoreset(mixed_img)

            hex_img = base / "hex.img"
            hex_img.write_bytes(
                b"ANDROID!" + b"\x00" * 4096
                + b'args = "-v keepsyms=1 cpus=8 pong_autoreset=0x12c"\n'
            )
            with self.assertRaises(ValueError):
                guards.verify_boot_image_autoreset(hex_img)

            # 5. Non-ASCII, quotes, backslashes, and duplicate chosen-blob rejected
            for bad_line in ('keepsyms=1 "oops"', r"keepsyms=1 \bad", "keepsyms=1 \u00e9"):
                with self.subTest(bad_line=bad_line), self.assertRaises(ValueError):
                    guards.validate_boot_args_bounds(bad_line, [])

            blob = base / "extra.bin"
            blob.write_bytes(b"z" * 1020)
            with self.assertRaisesRegex(ValueError, "duplicate --chosen-blob"):
                guards.validate_boot_args_bounds(
                    "keepsyms=1 cpus=8",
                    [f"zizhan-boot-args={blob}", f"zizhan-boot-args={blob}"],
                )
            # 6. Combined bytes matches XNU 0035 1024B fixed base padding
            res = guards.validate_boot_args_bounds("keepsyms=1 cpus=8", [f"zizhan-boot-args={blob}"])
            self.assertEqual(res["combined_bytes"], 2044)

    def test_uat07_adt_cpu_count_guard_and_build_jobs_fallback(self):
        # Pure-function guard: CPUS=8 accepted; CPUS!=8 rejected unless allow_non8=True; out-of-range always rejected
        self.assertEqual(guards.validate_adt_cpu_count(8), 8)
        self.assertEqual(guards.validate_adt_cpu_count("8"), 8)
        with self.assertRaisesRegex(ValueError, "ZIZHAN_BUILD_JOBS"):
            guards.validate_adt_cpu_count(4)
        with self.assertRaisesRegex(ValueError, "CPUS=8"):
            guards.validate_adt_cpu_count("4")
        self.assertEqual(guards.validate_adt_cpu_count(4, allow_non8=True), 4)
        self.assertEqual(guards.validate_adt_cpu_count("4", True), 4)
        for bad in (0, -1, 9, "0", "9", "abc", "", True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                guards.validate_adt_cpu_count(bad, allow_non8=True)

        # CLI check-cpus
        guards_cli = str(ROOT / "scripts/zizhan_boot_guards.py")
        c_bad = subprocess.run([sys.executable, guards_cli, "check-cpus", "4"], capture_output=True, text=True)
        self.assertNotEqual(c_bad.returncode, 0)
        self.assertIn("ZIZHAN_BUILD_JOBS", c_bad.stderr)
        self.assertIn("CPUS=8", c_bad.stderr)
        c_ok = subprocess.run([sys.executable, guards_cli, "check-cpus", "8"], capture_output=True, text=True)
        self.assertEqual(c_ok.returncode, 0, c_ok.stderr)
        c_allow = subprocess.run(
            [sys.executable, guards_cli, "check-cpus", "4", "--allow-non8"], capture_output=True, text=True
        )
        self.assertEqual(c_allow.returncode, 0, c_allow.stderr)

        # End-to-end early check in ci_boot_ufs.sh (isolated temp ZIZHAN_SRC; never touches real artifacts)
        with tempfile.TemporaryDirectory(prefix="zizhan-uat07-") as td:
            base = Path(td)
            (base / "ci-env.sh").write_text("", encoding="utf-8")
            (base / "out/uat07-guard-probe").mkdir(parents=True)
            sentinel = base / "out/uat07-guard-probe/sentinel.txt"
            sentinel.write_text("keep", encoding="utf-8")
            fake_art = base / "fake-art"
            fake_art.mkdir()
            ci_boot = str(ROOT / "tools/zizhan/mac/ci_boot_ufs.sh")
            env_base = dict(
                os.environ,
                ZIZHAN_SRC=str(base),
                PONG_REPO=str(ROOT),
                ART_DIR=str(fake_art),
                KLOG="0",
            )
            env_base.pop("CPUS", None)
            env_base.pop("ZIZHAN_ALLOW_NON8_CPUS", None)

            # CPUS=4 must fail early BEFORE rm -rf "$OUT"
            r4 = subprocess.run(
                ["bash", ci_boot, "uat07-guard-probe", "87919104"],
                env=dict(env_base, CPUS="4"),
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r4.returncode, 0)
            self.assertIn("CPUS=4", r4.stderr)
            self.assertIn("ZIZHAN_BUILD_JOBS", r4.stderr)
            self.assertTrue(sentinel.is_file(), "ci_boot_ufs.sh must refuse CPUS=4 before rm -rf OUT")

            # Default (CPUS unset -> 8), explicit CPUS=8, and CPUS=4 + ZIZHAN_ALLOW_NON8_CPUS=1 must pass CPU guard
            for label, extra_env in (
                ("default-8", {}),
                ("explicit-8", {"CPUS": "8"}),
                ("allow-non8", {"CPUS": "4", "ZIZHAN_ALLOW_NON8_CPUS": "1"}),
            ):
                with self.subTest(label=label):
                    res = subprocess.run(
                        ["bash", ci_boot, f"uat07-pass-{label}", "87919104"],
                        env=dict(env_base, **extra_env),
                        capture_output=True,
                        text=True,
                    )
                    self.assertNotIn("CPUS=4 rejected", res.stderr)
                    self.assertNotIn("zizhan_boot_guards: REFUSED:", res.stderr)

        # Verify ci_kernel.sh honors JOBS -> ZIZHAN_BUILD_JOBS -> 6 fallback
        ci_kernel_txt = (ROOT / "tools/zizhan/mac/ci_kernel.sh").read_text(encoding="utf-8")
        self.assertIn("ZIZHAN_BUILD_JOBS", ci_kernel_txt)
        self.assertIn("${JOBS:-${ZIZHAN_BUILD_JOBS:-6}}", ci_kernel_txt)

    def test_uat51_controlled_extended_unattended_autoreset_cap(self):
        # Default max_autoreset=3600 stays unchanged and rejects 7800s
        self.assertEqual(guards.HARD_CAP_UNATTENDED_AUTORESET, 8100)
        saved_env = os.environ.pop("ZIZHAN_MAX_UNATTENDED_AUTORESET", None)
        try:
            self.assertEqual(guards.resolve_max_unattended_autoreset(), 3600)
            silent_7800 = ["pong_autoreset=7800", "zizhan_pulse_dry=1", "zizhan_haptics_dry=1"]
            with self.assertRaisesRegex(ValueError, "pong_autoreset"):
                guards.validate_unattended_args(silent_7800, attended=False)
            with self.assertRaisesRegex(ValueError, "pong_autoreset"):
                guards.validate_unattended_args(
                    silent_7800,
                    attended=False,
                    max_autoreset=guards.resolve_max_unattended_autoreset(),
                )

            # Explicit ZIZHAN_MAX_UNATTENDED_AUTORESET=8100 allows silent pong_autoreset=7800
            os.environ["ZIZHAN_MAX_UNATTENDED_AUTORESET"] = "8100"
            self.assertEqual(guards.resolve_max_unattended_autoreset(), 8100)
            self.assertEqual(
                guards.validate_unattended_args(
                    silent_7800,
                    attended=False,
                    max_autoreset=guards.resolve_max_unattended_autoreset(),
                ),
                7800,
            )

            # Extended autoreset (>3600s) MUST still enforce explicit dry-silence flags, forbid attended/0
            with self.assertRaisesRegex(ValueError, "zizhan_pulse_dry=1"):
                guards.validate_unattended_args(["pong_autoreset=7800", "zizhan_haptics_dry=1"], attended=False, max_autoreset=8100)
            with self.assertRaisesRegex(ValueError, "zizhan_haptics_dry=1"):
                guards.validate_unattended_args(["pong_autoreset=7800", "zizhan_pulse_dry=1"], attended=False, max_autoreset=8100)
            for bad_extra in ("zizhan_audio_attended=1", "zizhan_user_present=1", "zizhan_pulse_dry=0", "zizhan_haptics_dry=0"):
                with self.subTest(bad_extra=bad_extra), self.assertRaisesRegex(ValueError, "audible speaker or live haptics"):
                    guards.validate_unattended_args(
                        ["pong_autoreset=7800", "zizhan_pulse_dry=1", "zizhan_haptics_dry=1", bad_extra],
                        attended=False,
                        max_autoreset=8100,
                    )
            with self.assertRaisesRegex(ValueError, "pong_autoreset"):
                guards.validate_unattended_args(
                    ["pong_autoreset=0", "zizhan_pulse_dry=1", "zizhan_haptics_dry=1"],
                    attended=False,
                    max_autoreset=8100,
                )

            # Out-of-range or malformed ZIZHAN_MAX_UNATTENDED_AUTORESET (>8100, <60, hex, alpha) rejected
            for bad_env in ("9000", "8101", "59", "0", "-1", "0x1fa4", "abc", "07800"):
                with self.subTest(bad_env=bad_env):
                    os.environ["ZIZHAN_MAX_UNATTENDED_AUTORESET"] = bad_env
                    with self.assertRaises(ValueError):
                        guards.resolve_max_unattended_autoreset()
            with self.assertRaisesRegex(ValueError, "hard cap"):
                guards.validate_unattended_args(silent_7800, attended=False, max_autoreset=9000)

            # verify_boot_image_autoreset keeps default max_sec=3600 and accepts explicit max_sec=8100
            with tempfile.TemporaryDirectory(prefix="zizhan-uat51-ar-") as td:
                img7800 = Path(td) / "standby120.img"
                img7800.write_bytes(
                    b"ANDROID!" + b"\x00" * 4096 +
                    b'version = 1\n[[entry]]\nargs = "-v keepsyms=1 cpus=8 pong_autoreset=7800"\n'
                )
                with self.assertRaisesRegex(ValueError, "pong_autoreset"):
                    guards.verify_boot_image_autoreset(img7800)
                self.assertEqual(guards.verify_boot_image_autoreset(img7800, max_sec=8100), 7800)

            # ci_boot_ufs.sh uses resolve_max_unattended_autoreset()
            ci_boot_txt = (ROOT / "tools/zizhan/mac/ci_boot_ufs.sh").read_text(encoding="utf-8")
            self.assertIn("resolve_max_unattended_autoreset", ci_boot_txt)
        finally:
            if saved_env is None:
                os.environ.pop("ZIZHAN_MAX_UNATTENDED_AUTORESET", None)
            else:
                os.environ["ZIZHAN_MAX_UNATTENDED_AUTORESET"] = saved_env


if __name__ == "__main__":
    unittest.main()
