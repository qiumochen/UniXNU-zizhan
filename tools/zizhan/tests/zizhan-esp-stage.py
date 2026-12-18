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


if __name__ == "__main__":
    unittest.main()
