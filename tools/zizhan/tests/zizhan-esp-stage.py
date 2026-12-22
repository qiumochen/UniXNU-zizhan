#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DU-790: Host unit tests for tools/zizhan/mac/zizhan-esp-stage.py (zero-flash UFS ESP staging)."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]


def _load_mod():
    spec = importlib.util.spec_from_file_location("zizhan_esp_stage", ROOT / "tools/zizhan/mac/zizhan-esp-stage.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ZizhanEspStageTests(unittest.TestCase):
    def test_stage_and_verify_full_adt_with_block_slice(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory(prefix="zizhan-esp-test-") as td:
            base = Path(td)
            kern = base / "mach.development.pong"
            adt = base / "kernel.macho.adt"
            out = base / "esp-out"
            kern.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x11" * 8192)
            adt.write_bytes(b"\x00" * 642312)

            sl = mod.parse_block_slice_spec("userdata:hackios-root:360116649984:63982010368:rw")
            self.assertEqual(sl["partition"], "userdata")
            self.assertTrue(sl["writable"])

            manifest = mod.stage_esp_tree(
                output_dir=out,
                kernel_path=kern,
                adt_path=adt,
                boot_args="-v keepsyms=1 cpus=8 zizhan_pulse_dry=1 zizhan_haptics_dry=1 pong_autoreset=300",
                block_slices=[sl],
            )
            self.assertEqual(len(manifest["files"]), 3)
            self.assertEqual(len(manifest["block_slices"]), 1)
            toml_text = (out / "EFI/UniXNU/unixnu.toml").read_text(encoding="utf-8")
            self.assertIn("[[block_slice]]", toml_text)
            self.assertIn('partition = "userdata"', toml_text)
            self.assertIn("writable = true", toml_text)

            # Verify clean round-trip passes
            v = mod.verify_esp_tree(out)
            self.assertEqual(v["files"]["EFI/UniXNU/kernel.macho"]["bytes"], 8196)

            # Corrupting 1 byte of kernel.macho must fail verification
            (out / "EFI/UniXNU/kernel.macho").write_bytes(b"\xcf\xfa\xed\xfe" + b"\x22" * 8192)
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                mod.verify_esp_tree(out)

    def test_rejects_truncated_adt_audible_flags_and_long_cmdline(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory(prefix="zizhan-esp-bad-") as td:
            base = Path(td)
            kern = base / "kern"
            small_adt = base / "small.adt"
            full_adt = base / "full.adt"
            kern.write_bytes(b"MACH" * 1024)
            small_adt.write_bytes(b"\x00" * 62000)
            full_adt.write_bytes(b"\x00" * 642312)

            with self.assertRaisesRegex(ValueError, "truncated ADT"):
                mod.stage_esp_tree(
                    output_dir=base / "out1",
                    kernel_path=kern,
                    adt_path=small_adt,
                    boot_args="keepsyms=1 pong_autoreset=300",
                )

            with self.assertRaisesRegex(ValueError, "audible speaker or live haptics"):
                mod.stage_esp_tree(
                    output_dir=base / "out2",
                    kernel_path=kern,
                    adt_path=full_adt,
                    boot_args="keepsyms=1 pong_autoreset=300 zizhan_audio_attended=1",
                    attended=False,
                )

            with self.assertRaisesRegex(ValueError, "1020-byte"):
                mod.stage_esp_tree(
                    output_dir=base / "out3",
                    kernel_path=kern,
                    adt_path=full_adt,
                    boot_args="pong_autoreset=300 " + "a" * 1010,
                )

            with self.assertRaisesRegex(ValueError, "4096-aligned"):
                mod.parse_block_slice_spec("userdata:bad:123:4096:ro")

    def test_phase83_toml_escaping_manifest_completeness_and_traversal_guards(self):
        import json

        mod = _load_mod()
        with tempfile.TemporaryDirectory(prefix="zizhan-esp-p83-") as td:
            base = Path(td)
            kern = base / "kern"
            empty_kern = base / "empty"
            full_adt = base / "full.adt"
            kern.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x11" * 4096)
            empty_kern.write_bytes(b"")
            full_adt.write_bytes(b"\x00" * 642312)

            # Empty kernel must fail before staging
            with self.assertRaisesRegex(ValueError, "empty"):
                mod.stage_esp_tree(
                    output_dir=base / "out-empty",
                    kernel_path=empty_kern,
                    adt_path=full_adt,
                    boot_args="keepsyms=1 pong_autoreset=300",
                )
            self.assertFalse((base / "out-empty").exists())

            # Backslash or quote injection in title / block_slice must fail BEFORE touching output dir
            with self.assertRaisesRegex(ValueError, "forbidden TOML"):
                mod.render_unixnu_toml(title="bad\\title", boot_args="pong_autoreset=300")
            with self.assertRaisesRegex(ValueError, "forbidden TOML"):
                mod.parse_block_slice_spec('user"data:slice:4096:4096:ro')
            with self.assertRaisesRegex(ValueError, "timeout_s"):
                mod.render_unixnu_toml(title="ok", boot_args="pong_autoreset=300", timeout_s=True)

            # Duplicate block_slice names must be rejected before creating output files
            dup_a = mod.parse_block_slice_spec("userdata:dup:4096:4096:ro")
            dup_b = mod.parse_block_slice_spec("userdata:dup:8192:4096:ro")
            with self.assertRaisesRegex(ValueError, "duplicate block_slice"):
                mod.stage_esp_tree(
                    output_dir=base / "out-dup",
                    kernel_path=kern,
                    adt_path=full_adt,
                    boot_args="keepsyms=1 pong_autoreset=300",
                    block_slices=[dup_a, dup_b],
                )
            self.assertFalse((base / "out-dup").exists())

            # Stage a valid tree, then verify hardened verify_esp_tree() guards
            out = base / "out-valid"
            mod.stage_esp_tree(
                output_dir=out,
                kernel_path=kern,
                adt_path=full_adt,
                boot_args="keepsyms=1 pong_autoreset=300",
            )
            mpath = out / "esp-manifest.json"
            orig_manifest = json.loads(mpath.read_text(encoding="utf-8"))

            # Empty files dict must NOT pass vacuously
            mpath.write_text(json.dumps({"schema_version": 1, "files": {}}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "non-empty 'files'"):
                mod.verify_esp_tree(out)

            # Missing required unixnu.toml entry must fail
            partial = dict(orig_manifest, files={k: v for k, v in orig_manifest["files"].items() if "unixnu.toml" not in k})
            mpath.write_text(json.dumps(partial), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "missing required staged file"):
                mod.verify_esp_tree(out)

            # Path traversal entry must be rejected
            trav = dict(orig_manifest, files=dict(orig_manifest["files"]))
            trav["files"]["../escape.bin"] = {"bytes": 0, "sha256": "0" * 64}
            mpath.write_text(json.dumps(trav), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "traversal"):
                mod.verify_esp_tree(out)

            # Restore clean manifest -> passes again
            mpath.write_text(json.dumps(orig_manifest), encoding="utf-8")
            self.assertEqual(len(mod.verify_esp_tree(out)["files"]), 3)

    def test_rq4_esp_limits_strict_macho_menu_efi_idempotency_and_gates(self):
        import json
        import struct

        mod = _load_mod()
        with tempfile.TemporaryDirectory(prefix="zizhan-esp-rq4-") as td:
            base = Path(td)
            kern_good = base / "mach.good"
            kern_bad = base / "mach.bad"
            full_adt = base / "full.adt"
            kern_good.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x11" * 8192)
            kern_bad.write_bytes(b"NOTM" + b"\x11" * 8192)
            full_adt.write_bytes(b"\x00" * 642312)

            # Build valid PE32+ ARM64 EFI_APPLICATION ZizhanMenu.efi
            efi_buf = bytearray(0x400)
            efi_buf[0:2] = b"MZ"
            struct.pack_into("<I", efi_buf, 0x3C, 0x80)
            efi_buf[0x80:0x84] = b"PE\x00\x00"
            struct.pack_into("<H", efi_buf, 0x84, 0xAA64)
            struct.pack_into("<H", efi_buf, 0x80 + 20, 240)
            struct.pack_into("<H", efi_buf, 0x80 + 24, 0x20B)
            struct.pack_into("<H", efi_buf, 0x80 + 24 + 68, 10)
            menu_efi = base / "ZizhanMenu.efi"
            menu_efi.write_bytes(bytes(efi_buf))

            # 1. Partition size budget overflow must fail BEFORE creating output dir
            with self.assertRaisesRegex(ValueError, "exceeds partition limit"):
                mod.stage_esp_tree(
                    output_dir=base / "out-over",
                    kernel_path=kern_good,
                    adt_path=full_adt,
                    boot_args="keepsyms=1 pong_autoreset=300",
                    max_esp_bytes=100_000,
                )
            self.assertFalse((base / "out-over").exists())

            # 2. strict_macho rejects non-Mach-O kernel
            with self.assertRaisesRegex(ValueError, "Mach-O magic"):
                mod.stage_esp_tree(
                    output_dir=base / "out-badmacho",
                    kernel_path=kern_bad,
                    adt_path=full_adt,
                    boot_args="keepsyms=1 pong_autoreset=300",
                    strict_macho=True,
                )
            self.assertFalse((base / "out-badmacho").exists())

            # 3. Symlinked kernel input rejected
            kern_sym = base / "kern.sym"
            kern_sym.symlink_to(kern_good)
            with self.assertRaisesRegex(ValueError, "symlink"):
                mod.stage_esp_tree(
                    output_dir=base / "out-sym",
                    kernel_path=kern_sym,
                    adt_path=full_adt,
                    boot_args="keepsyms=1 pong_autoreset=300",
                )

            # 4. Stage with menu_efi + strict_macho -> verify -> re-stage idempotently
            out = base / "out-idem"
            m1 = mod.stage_esp_tree(
                output_dir=out,
                kernel_path=kern_good,
                adt_path=full_adt,
                boot_args="keepsyms=1 pong_autoreset=300",
                menu_efi=menu_efi,
                strict_macho=True,
            )
            self.assertEqual(len(m1["files"]), 4)
            self.assertIn("EFI/UniXNU/ZizhanMenu.efi", m1["files"])
            snap1 = (out / "esp-manifest.json").read_bytes()
            m2 = mod.stage_esp_tree(
                output_dir=out,
                kernel_path=kern_good,
                adt_path=full_adt,
                boot_args="keepsyms=1 pong_autoreset=300",
                menu_efi=menu_efi,
                strict_macho=True,
            )
            self.assertEqual((out / "esp-manifest.json").read_bytes(), snap1)
            self.assertEqual((out / "EFI/UniXNU/kernel.macho").stat().st_mode & 0o777, 0o644)
            self.assertEqual(list(out.rglob("*.tmp")), [])
            mod.verify_esp_tree(out, strict_macho=True, strict_no_extra=True)

            # Re-staging without menu_efi cleans stale ZizhanMenu.efi so strict_no_extra still passes
            mod.stage_esp_tree(
                output_dir=out,
                kernel_path=kern_good,
                adt_path=full_adt,
                boot_args="keepsyms=1 pong_autoreset=300",
                strict_macho=True,
            )
            self.assertFalse((out / "EFI/UniXNU/ZizhanMenu.efi").exists())
            mod.verify_esp_tree(out, strict_macho=True, strict_no_extra=True)

            # Untracked rogue file caught by strict_no_extra
            (out / "EFI/UniXNU/rogue.bin").write_bytes(b"oops")
            with self.assertRaisesRegex(ValueError, "untracked file"):
                mod.verify_esp_tree(out, strict_no_extra=True)
            (out / "EFI/UniXNU/rogue.bin").unlink()

            # verify_esp_tree catches max_esp_bytes overflow
            with self.assertRaisesRegex(ValueError, "exceeds partition limit"):
                mod.verify_esp_tree(out, max_esp_bytes=100_000)

            # 5. Carbon delivery gate hard block & unlock
            audit_p = base / "audit.json"
            audit_p.write_text(json.dumps({
                "schema": "zizhan-delivery-gate-audit-v1",
                "machine_verdict": "MACHINE_PASS",
                "blocking_failure_count": 0,
                "blocking_failures": [],
                "carbon_visual_signoff_required": True,
                "visual_review_png_count": 2,
                "visual_review_pngs": [{"path": "1.png"}, {"path": "2.png"}],
                "waves": {"wave1_obs15_16": {"ok": True}, "wave2_delivery": {"ok": True}},
                "out_dir_audit": {"ok": True},
            }), encoding="utf-8")

            # Missing signoff note under require_delivery_unlock -> BLOCKED & no dir created
            with self.assertRaisesRegex(ValueError, "BLOCKED_BY_CARBON_DELIVERY_GATE"):
                mod.stage_esp_tree(
                    output_dir=base / "out-blocked",
                    kernel_path=kern_good,
                    adt_path=full_adt,
                    boot_args="keepsyms=1 pong_autoreset=300",
                    delivery_gate_audit=audit_p,
                    require_delivery_unlock=True,
                )
            self.assertFalse((base / "out-blocked").exists())

            # With valid Carbon signoff note -> unlocks cleanly
            m_ok = mod.stage_esp_tree(
                output_dir=base / "out-unlocked",
                kernel_path=kern_good,
                adt_path=full_adt,
                boot_args="keepsyms=1 pong_autoreset=300",
                delivery_gate_audit=audit_p,
                carbon_signoff_note="CARBON-GATE4-2026-12-18-PASS",
                require_delivery_unlock=True,
            )
            self.assertTrue(m_ok["delivery_gate"]["unlocked"])

            # 6. Missing rollback backups under require_rollback_backups -> blocked before writes
            with self.assertRaisesRegex(ValueError, "incomplete stock rollback backups"):
                mod.stage_esp_tree(
                    output_dir=base / "out-nobk",
                    kernel_path=kern_good,
                    adt_path=full_adt,
                    boot_args="keepsyms=1 pong_autoreset=300",
                    require_rollback_backups=True,
                )
            self.assertFalse((base / "out-nobk").exists())

    def test_uat09_dual_slot_staging_and_hard_rejections(self):
        import json

        mod = _load_mod()
        with tempfile.TemporaryDirectory(prefix="zizhan-esp-dual-") as td:
            base = Path(td)
            cand_k = base / "cand.macho"
            cand_adt = base / "cand.adt"
            good_k = base / "good.macho"
            good_adt = base / "good.adt"
            bad_k = base / "bad.macho"
            small_adt = base / "small.adt"

            cand_k.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x11" * 12288)
            cand_adt.write_bytes(b"\xaa" * 642312)
            good_k.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x22" * 16384)
            good_adt.write_bytes(b"\xbb" * 642312)
            bad_k.write_bytes(b"NOPE" + b"\x33" * 8192)
            small_adt.write_bytes(b"\x00" * 32000)

            safe_cand_args = "-v keepsyms=1 cpus=8 zizhan_pulse_dry=1 zizhan_haptics_dry=1 pong_autoreset=300"
            safe_good_args = "-v keepsyms=1 cpus=8 zizhan_pulse_dry=1 zizhan_haptics_dry=1 pong_autoreset=240"

            # Incomplete known-good arguments rejected before touching out dir
            with self.assertRaisesRegex(ValueError, "incomplete known-good slot"):
                mod.stage_esp_tree(
                    output_dir=base / "out-inc",
                    kernel_path=cand_k,
                    adt_path=cand_adt,
                    boot_args=safe_cand_args,
                    known_good_kernel=good_k,
                )
            self.assertFalse((base / "out-inc").exists())

            # Missing explicit silent dry flags in candidate OR known-good slot rejected
            with self.assertRaisesRegex(ValueError, "zizhan_pulse_dry=1"):
                mod.stage_esp_tree(
                    output_dir=base / "out-nopulse-cand",
                    kernel_path=cand_k,
                    adt_path=cand_adt,
                    boot_args="-v keepsyms=1 zizhan_haptics_dry=1 pong_autoreset=300",
                    known_good_kernel=good_k,
                    known_good_adt=good_adt,
                    known_good_args=safe_good_args,
                )
            with self.assertRaisesRegex(ValueError, "zizhan_haptics_dry=1"):
                mod.stage_esp_tree(
                    output_dir=base / "out-nohaptics-good",
                    kernel_path=cand_k,
                    adt_path=cand_adt,
                    boot_args=safe_cand_args,
                    known_good_kernel=good_k,
                    known_good_adt=good_adt,
                    known_good_args="-v keepsyms=1 zizhan_pulse_dry=1 pong_autoreset=240",
                )
            with self.assertRaisesRegex(ValueError, "audible speaker or live haptics"):
                mod.stage_esp_tree(
                    output_dir=base / "out-audible-good",
                    kernel_path=cand_k,
                    adt_path=cand_adt,
                    boot_args=safe_cand_args,
                    known_good_kernel=good_k,
                    known_good_adt=good_adt,
                    known_good_args=safe_good_args + " zizhan_audio_attended=1",
                )
            with self.assertRaisesRegex(ValueError, "pong_autoreset"):
                mod.stage_esp_tree(
                    output_dir=base / "out-noreset-good",
                    kernel_path=cand_k,
                    adt_path=cand_adt,
                    boot_args=safe_cand_args,
                    known_good_kernel=good_k,
                    known_good_adt=good_adt,
                    known_good_args="-v keepsyms=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 pong_autoreset=0",
                )
            with self.assertRaisesRegex(ValueError, "Mach-O magic"):
                mod.stage_esp_tree(
                    output_dir=base / "out-badmacho-good",
                    kernel_path=cand_k,
                    adt_path=cand_adt,
                    boot_args=safe_cand_args,
                    known_good_kernel=bad_k,
                    known_good_adt=good_adt,
                    known_good_args=safe_good_args,
                )
            with self.assertRaisesRegex(ValueError, "truncated known-good ADT"):
                mod.stage_esp_tree(
                    output_dir=base / "out-smalladt-good",
                    kernel_path=cand_k,
                    adt_path=cand_adt,
                    boot_args=safe_cand_args,
                    known_good_kernel=good_k,
                    known_good_adt=small_adt,
                    known_good_args=safe_good_args,
                )
            with self.assertRaisesRegex(ValueError, "1020-byte"):
                mod.stage_esp_tree(
                    output_dir=base / "out-long-good",
                    kernel_path=cand_k,
                    adt_path=cand_adt,
                    boot_args=safe_cand_args,
                    known_good_kernel=good_k,
                    known_good_adt=good_adt,
                    known_good_args=safe_good_args + " " + "x" * 1000,
                )
            with self.assertRaisesRegex(ValueError, "default_entry"):
                mod.stage_esp_tree(
                    output_dir=base / "out-baddef",
                    kernel_path=cand_k,
                    adt_path=cand_adt,
                    boot_args=safe_cand_args,
                    known_good_kernel=good_k,
                    known_good_adt=good_adt,
                    known_good_args=safe_good_args,
                    default_entry="nonexistent",
                )

            # Valid dual-slot staging with known-good fallback
            out = base / "out-dual"
            manifest = mod.stage_esp_tree(
                output_dir=out,
                kernel_path=cand_k,
                adt_path=cand_adt,
                boot_args=safe_cand_args,
                title="iPadOS 18 (zizhan candidate)",
                timeout_s=5,
                default_entry="candidate",
                known_good_kernel=good_k,
                known_good_adt=good_adt,
                known_good_args=safe_good_args,
            )
            self.assertTrue(manifest["dual_slot"])
            self.assertEqual(manifest["timeout_s"], 5)
            self.assertEqual(manifest["default_entry"], "candidate")
            self.assertEqual(len(manifest["files"]), 5)
            self.assertIn("EFI/UniXNU/kernel-good.macho", manifest["files"])
            self.assertIn("EFI/UniXNU/kernel-good.macho.adt", manifest["files"])
            self.assertEqual(set(manifest["slots"].keys()), {"candidate", "known-good"})

            toml_text = (out / "EFI/UniXNU/unixnu.toml").read_text(encoding="utf-8")
            parsed = mod.parse_unixnu_toml_entries(toml_text)
            self.assertEqual(parsed["boot"]["timeout"], 5)
            self.assertEqual(parsed["boot"]["default"], "candidate")
            self.assertEqual(len(parsed["entry"]), 2)
            self.assertEqual(parsed["entry"][0]["path"], "kernel.macho")
            self.assertEqual(parsed["entry"][1]["path"], "kernel-good.macho")
            self.assertEqual(parsed["entry"][1]["title"], "iPadOS 18 (zizhan known-good)")

            v = mod.verify_esp_tree(out, strict_macho=True, strict_no_extra=True, check_unattended=True)
            self.assertEqual(len(v["files"]), 5)

            # Corrupting 1 byte of kernel-good.macho must fail verify_esp_tree
            kg_path = out / "EFI/UniXNU/kernel-good.macho"
            orig_kg = kg_path.read_bytes()
            kg_path.write_bytes(orig_kg[:-1] + bytes([orig_kg[-1] ^ 0xFF]))
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                mod.verify_esp_tree(out, strict_macho=True)
            kg_path.write_bytes(orig_kg)

            # Re-staging back to single-slot cleans stale known-good files cleanly
            m_single = mod.stage_esp_tree(
                output_dir=out,
                kernel_path=cand_k,
                adt_path=cand_adt,
                boot_args=safe_cand_args,
                strict_macho=True,
            )
            self.assertFalse(m_single["dual_slot"])
            self.assertFalse((out / "EFI/UniXNU/kernel-good.macho").exists())
            self.assertFalse((out / "EFI/UniXNU/kernel-good.macho.adt").exists())
            mod.verify_esp_tree(out, strict_macho=True, strict_no_extra=True, check_unattended=True)

            # Ensure manifest JSON is valid and readable
            self.assertEqual(json.loads((out / "esp-manifest.json").read_text(encoding="utf-8"))["dual_slot"], False)

    def test_uat09_deterministic_4k_fat32_pack_and_roundtrip_verify(self):
        import io
        import json
        from contextlib import redirect_stdout

        mod = _load_mod()
        with tempfile.TemporaryDirectory(prefix="zizhan-esp-fat32-") as td:
            base = Path(td)
            cand_k = base / "cand.macho"
            cand_adt = base / "cand.adt"
            good_k = base / "good.macho"
            good_adt = base / "good.adt"

            cand_k.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(range(256)) * 64)
            cand_adt.write_bytes(b"\x5a\xa5" * 321156)
            good_k.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(reversed(range(256))) * 80)
            good_adt.write_bytes(b"\x3c\xc3" * 321156)

            safe_cand_args = "-v keepsyms=1 cpus=8 zizhan_pulse_dry=1 zizhan_haptics_dry=1 pong_autoreset=300"
            safe_good_args = "-v keepsyms=1 cpus=8 zizhan_pulse_dry=1 zizhan_haptics_dry=1 pong_autoreset=240"

            out_dir = base / "staged"
            manifest = mod.stage_esp_tree(
                output_dir=out_dir,
                kernel_path=cand_k,
                adt_path=cand_adt,
                boot_args=safe_cand_args,
                known_good_kernel=good_k,
                known_good_adt=good_adt,
                known_good_args=safe_good_args,
            )

            # 1. Pack default 256 MiB 4K-aligned FAT32 image twice and verify determinism
            img1 = base / "esp-256m-a.img"
            img2 = base / "esp-256m-b.img"
            res1 = mod.pack_fat32_esp_image(out_dir, img1, strict_macho=True)
            res2 = mod.pack_fat32_esp_image(out_dir, img2, strict_macho=True)
            self.assertEqual(res1["size_bytes"], 256 * 1024 * 1024)
            self.assertTrue(res1["aligned_4k"])
            self.assertEqual(res1["size_bytes"] % 4096, 0)
            self.assertEqual(res1["sha256"], res2["sha256"])
            self.assertGreaterEqual(res1["geometry"]["total_clusters"], 65525)
            self.assertEqual(res1["geometry"]["data_start_bytes"] % 4096, 0)

            # 2. Read-only parse and verify every embedded file SHA-256 matches esp-manifest.json
            vfat = mod.verify_fat32_esp_image(img1, strict_macho=True, check_unattended=True)
            self.assertTrue(vfat["ok"])
            self.assertTrue(vfat["dual_slot"])
            self.assertEqual(vfat["verified_files"], 5)
            self.assertEqual(len(vfat["slots_checked"]), 2)
            for rel, meta in manifest["files"].items():
                self.assertIn(rel, vfat["files"])
                self.assertEqual(vfat["files"][rel]["bytes"], meta["bytes"])
                self.assertEqual(vfat["files"][rel]["sha256"], meta["sha256"])
            self.assertEqual(
                vfat["files"]["esp-manifest.json"]["sha256"],
                mod.sha256_file(out_dir / "esp-manifest.json"),
            )

            # 3. Flipping 1 byte inside data region must fail SHA-256 verification
            img_corrupt = base / "esp-corrupt.img"
            mod.pack_fat32_esp_image(out_dir, img_corrupt, fat_size_mib=36, strict_macho=True)
            hdr, files_meta, _ = mod.inspect_fat32_esp_image(img_corrupt)
            k_clus = files_meta["EFI/UniXNU/kernel-good.macho"]["first_cluster"]
            k_off = hdr["data_start_bytes"] + (k_clus - 2) * hdr["cluster_bytes"] + 16
            with img_corrupt.open("r+b") as fh:
                fh.seek(k_off)
                b0 = fh.read(1)
                fh.seek(k_off)
                fh.write(bytes([b0[0] ^ 0xFF]))
            with self.assertRaisesRegex(ValueError, "FAT32 SHA-256 mismatch"):
                mod.verify_fat32_esp_image(img_corrupt, strict_macho=True)

            # 4. Corrupting FAT2 relative to FAT1 must fail verification
            img_fat2 = base / "esp-fat2bad.img"
            mod.pack_fat32_esp_image(out_dir, img_fat2, fat_size_mib=36, strict_macho=True)
            fat2_off = (hdr["reserved_sectors"] + hdr["fat_sectors"]) * hdr["bytes_per_sector"] + 16
            with img_fat2.open("r+b") as fh:
                fh.seek(fat2_off)
                b0 = fh.read(1)
                fh.seek(fat2_off)
                fh.write(bytes([b0[0] ^ 0x01]))
            with self.assertRaisesRegex(ValueError, "FAT1 and FAT2"):
                mod.verify_fat32_esp_image(img_fat2)

            # 5. CLI end-to-end: stage --pack-fat-img + verify-fat
            cli_dir = base / "cli-staged"
            cli_img = base / "cli-esp.img"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = mod.main([
                    "stage",
                    "--out", str(cli_dir),
                    "--kernel", str(cand_k),
                    "--adt", str(cand_adt),
                    "--boot-args", safe_cand_args,
                    "--known-good-kernel", str(good_k),
                    "--known-good-adt", str(good_adt),
                    "--known-good-args", safe_good_args,
                    "--pack-fat-img", str(cli_img),
                    "--fat-size-mib", "36",
                ])
            self.assertEqual(rc, 0)
            cli_out = json.loads(buf.getvalue())
            self.assertTrue(cli_out["ok"])
            self.assertTrue(cli_out["dual_slot"])
            self.assertEqual(cli_out["fat_size_bytes"], 36 * 1024 * 1024)

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = mod.main(["verify-fat", "--img", str(cli_img), "--strict-macho", "--check-unattended"])
            self.assertEqual(rc2, 0)
            self.assertTrue(json.loads(buf2.getvalue())["ok"])

    def test_stage2_boot_and_driver_efi_staging_verification_and_fat32_roundtrip(self):
        import io
        import json
        import struct
        from contextlib import redirect_stdout

        def _make_pe_arm64(subsystem: int, *, machine: int = 0xAA64, fill: bytes = b"\x33") -> bytes:
            buf = bytearray(0x600)
            buf[0:2] = b"MZ"
            struct.pack_into("<I", buf, 0x3C, 0x80)
            buf[0x80:0x84] = b"PE\x00\x00"
            struct.pack_into("<H", buf, 0x84, machine)
            struct.pack_into("<H", buf, 0x80 + 20, 240)
            struct.pack_into("<H", buf, 0x80 + 24, 0x20B)
            struct.pack_into("<H", buf, 0x80 + 24 + 68, subsystem)
            buf[0x200:] = fill * (len(buf) - 0x200)
            return bytes(buf)

        mod = _load_mod()
        with tempfile.TemporaryDirectory(prefix="zizhan-esp-stage2-") as td:
            base = Path(td)
            cand_k = base / "cand.macho"
            cand_adt = base / "cand.adt"
            cand_k.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x11" * 8192)
            cand_adt.write_bytes(b"\xaa" * 642312)
            safe_args = "-v keepsyms=1 cpus=8 zizhan_pulse_dry=1 zizhan_haptics_dry=1 pong_autoreset=300"

            boot_efi = base / "UniXNU.efi"
            driver_efi = base / "DarwinBoot24.efi"
            bad_x86_efi = base / "BadX86.efi"
            bad_sub_efi = base / "BadCui.efi"
            boot_efi.write_bytes(_make_pe_arm64(10, fill=b"\x41"))
            driver_efi.write_bytes(_make_pe_arm64(11, fill=b"\x42"))
            bad_x86_efi.write_bytes(_make_pe_arm64(10, machine=0x8664))
            bad_sub_efi.write_bytes(_make_pe_arm64(3))

            # 1. Invalid PE binaries rejected before touching output dir
            with self.assertRaisesRegex(ValueError, "0xaa64"):
                mod.stage_esp_tree(
                    output_dir=base / "bad-x86",
                    kernel_path=cand_k,
                    adt_path=cand_adt,
                    boot_args=safe_args,
                    stage2_boot_efi=bad_x86_efi,
                )
            self.assertFalse((base / "bad-x86").exists())

            with self.assertRaisesRegex(ValueError, "subsystem"):
                mod.stage_esp_tree(
                    output_dir=base / "bad-sub",
                    kernel_path=cand_k,
                    adt_path=cand_adt,
                    boot_args=safe_args,
                    stage2_boot_efi=driver_efi,  # sub=11 driver refused for BOOTAA64.EFI app
                )
            self.assertFalse((base / "bad-sub").exists())

            with self.assertRaisesRegex(ValueError, "subsystem"):
                mod.stage_esp_tree(
                    output_dir=base / "bad-drv-sub",
                    kernel_path=cand_k,
                    adt_path=cand_adt,
                    boot_args=safe_args,
                    stage2_driver_efi=bad_sub_efi,
                )
            self.assertFalse((base / "bad-drv-sub").exists())

            # 2. Valid Stage-2 boot EFI (sub=10) + driver EFI (sub=11) via CLI + FAT32 pack/verify
            out_dir = base / "staged-s2"
            fat_img = base / "esp-s2.img"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = mod.main([
                    "stage",
                    "--out", str(out_dir),
                    "--kernel", str(cand_k),
                    "--adt", str(cand_adt),
                    "--boot-args", safe_args,
                    "--stage2-boot-efi", str(boot_efi),
                    "--stage2-driver-efi", str(driver_efi),
                    "--pack-fat-img", str(fat_img),
                    "--fat-size-mib", "36",
                    "--strict-macho",
                ])
            self.assertEqual(rc, 0)
            out_json = json.loads(buf.getvalue())
            self.assertTrue(out_json["ok"])
            self.assertEqual(out_json["files"], 5)

            # Check staged files, unixnu.toml [[driver]], and manifest
            self.assertTrue((out_dir / "EFI/BOOT/BOOTAA64.EFI").is_file())
            self.assertTrue((out_dir / "EFI/UniXNU/DarwinBoot24.efi").is_file())
            toml_text = (out_dir / "EFI/UniXNU/unixnu.toml").read_text(encoding="utf-8")
            self.assertIn('[[driver]]\nfile = "DarwinBoot24.efi"', toml_text)
            self.assertIn('path = "DarwinBoot24.efi"', toml_text)
            parsed = mod.parse_unixnu_toml_entries(toml_text)
            self.assertEqual(parsed["driver"][0]["file"], "DarwinBoot24.efi")
            self.assertEqual(parsed["driver"][0]["path"], "DarwinBoot24.efi")

            # Verify staged tree and packed FAT32 image
            vm = mod.verify_esp_tree(out_dir, strict_macho=True, strict_no_extra=True, check_unattended=True)
            self.assertIn("EFI/BOOT/BOOTAA64.EFI", vm["files"])
            self.assertIn("EFI/UniXNU/DarwinBoot24.efi", vm["files"])
            vfat = mod.verify_fat32_esp_image(fat_img, strict_macho=True, check_unattended=True)
            self.assertTrue(vfat["ok"])
            self.assertEqual(vfat["verified_files"], 5)
            self.assertEqual(
                vfat["files"]["EFI/BOOT/BOOTAA64.EFI"]["sha256"],
                mod.sha256_file(boot_efi),
            )
            self.assertEqual(
                vfat["files"]["EFI/UniXNU/DarwinBoot24.efi"]["sha256"],
                mod.sha256_file(driver_efi),
            )

            # Corrupting 1 byte of BOOTAA64.EFI fails verify_esp_tree
            bp = out_dir / "EFI/BOOT/BOOTAA64.EFI"
            orig_bp = bp.read_bytes()
            bp.write_bytes(orig_bp[:-1] + bytes([orig_bp[-1] ^ 0xFF]))
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                mod.verify_esp_tree(out_dir)
            bp.write_bytes(orig_bp)

            # Corrupting MZ magic inside FAT32 driver binary fails verify_fat32_esp_image
            hdr, fmeta, _ = mod.inspect_fat32_esp_image(fat_img)
            d_clus = fmeta["EFI/UniXNU/DarwinBoot24.efi"]["first_cluster"]
            d_off = hdr["data_start_bytes"] + (d_clus - 2) * hdr["cluster_bytes"]
            with fat_img.open("r+b") as fh:
                fh.seek(d_off)
                fh.write(b"XX")
            with self.assertRaisesRegex(ValueError, "FAT32 SHA-256 mismatch"):
                mod.verify_fat32_esp_image(fat_img)

            # Re-staging without Stage-2 EFI args cleans up stale files cleanly
            mod.stage_esp_tree(
                output_dir=out_dir,
                kernel_path=cand_k,
                adt_path=cand_adt,
                boot_args=safe_args,
                strict_macho=True,
            )
            self.assertFalse((out_dir / "EFI/BOOT/BOOTAA64.EFI").exists())
            self.assertFalse((out_dir / "EFI/UniXNU/DarwinBoot24.efi").exists())
            mod.verify_esp_tree(out_dir, strict_macho=True, strict_no_extra=True)

    def test_extended_unattended_max_autoreset_env_passthrough_and_hard_cap(self):
        import os

        mod = _load_mod()
        with tempfile.TemporaryDirectory(prefix="zizhan-esp-ar7800-") as td:
            base = Path(td)
            cand_k = base / "cand.macho"
            cand_adt = base / "cand.adt"
            cand_k.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x11" * 8192)
            cand_adt.write_bytes(b"\xaa" * 642312)

            args_7800 = "-v keepsyms=1 cpus=8 zizhan_pulse_dry=1 zizhan_haptics_dry=1 pong_autoreset=7800"
            args_8200 = "-v keepsyms=1 cpus=8 zizhan_pulse_dry=1 zizhan_haptics_dry=1 pong_autoreset=8200"

            prev_env = os.environ.pop("ZIZHAN_MAX_UNATTENDED_AUTORESET", None)
            try:
                # 1. Default cap remains 3600s when ZIZHAN_MAX_UNATTENDED_AUTORESET is unset
                with self.assertRaisesRegex(ValueError, r"\[60, 3600\].*7800"):
                    mod.stage_esp_tree(
                        output_dir=base / "out-default-reject",
                        kernel_path=cand_k,
                        adt_path=cand_adt,
                        boot_args=args_7800,
                        strict_macho=True,
                    )
                self.assertFalse((base / "out-default-reject").exists())

                # 2. Explicit ZIZHAN_MAX_UNATTENDED_AUTORESET=8100 permits 7800 across stage + verify-tree + verify-fat
                os.environ["ZIZHAN_MAX_UNATTENDED_AUTORESET"] = "8100"
                out_ok = base / "out-7800-ok"
                fat_ok = base / "esp-7800.img"
                manifest = mod.stage_esp_tree(
                    output_dir=out_ok,
                    kernel_path=cand_k,
                    adt_path=cand_adt,
                    boot_args=args_7800,
                    strict_macho=True,
                )
                self.assertEqual(len(manifest["files"]), 3)
                mod.verify_esp_tree(out_ok, strict_macho=True, check_unattended=True)
                mod.pack_fat32_esp_image(out_ok, fat_ok, fat_size_mib=36, strict_macho=True)
                vfat = mod.verify_fat32_esp_image(fat_ok, strict_macho=True, check_unattended=True)
                self.assertTrue(vfat["ok"])

                # Passing explicit empty env={} still enforces 3600s default even when os.environ is 8100
                with self.assertRaisesRegex(ValueError, r"\[60, 3600\].*7800"):
                    mod.verify_fat32_esp_image(fat_ok, strict_macho=True, check_unattended=True, env={})

                # 3. Values exceeding hard cap 8100s are always refused (both boot-arg and env var)
                with self.assertRaisesRegex(ValueError, r"\[60, 8100\].*8200"):
                    mod.stage_esp_tree(
                        output_dir=base / "out-8200-arg",
                        kernel_path=cand_k,
                        adt_path=cand_adt,
                        boot_args=args_8200,
                        strict_macho=True,
                    )
                self.assertFalse((base / "out-8200-arg").exists())

                os.environ["ZIZHAN_MAX_UNATTENDED_AUTORESET"] = "8200"
                with self.assertRaisesRegex(ValueError, r"8200.*\[60, 8100\]"):
                    mod.stage_esp_tree(
                        output_dir=base / "out-8200-env",
                        kernel_path=cand_k,
                        adt_path=cand_adt,
                        boot_args=args_7800,
                        strict_macho=True,
                    )
                self.assertFalse((base / "out-8200-env").exists())
            finally:
                if prev_env is None:
                    os.environ.pop("ZIZHAN_MAX_UNATTENDED_AUTORESET", None)
                else:
                    os.environ["ZIZHAN_MAX_UNATTENDED_AUTORESET"] = prev_env


if __name__ == "__main__":
    unittest.main()
