#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline host unit tests for Phase 93 `/pong/init` `com.apple.private.bindfs-allow` entitlement gate."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
OTE_PATH = REPO / "tools/zizhan/mac/os-trial-edit.py"


def _load_ote():
    spec = importlib.util.spec_from_file_location("os_trial_edit_phase93_test", OTE_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_synthetic_init_macho(
    mod,
    *,
    entitlements_xml: bytes | None = None,
    entitlements_der: bytes | None = None,
    page_log2: int = 12,
    deps: list[str] | None = None,
) -> bytes:
    """Build a minimal 64-bit arm64 static MH_EXECUTE Mach-O with SuperBlob (CodeDirectory + optional entitlement blobs)."""
    cmds = bytearray()
    ncmds = 0
    for dep in (deps or []):
        raw = dep.encode("utf-8") + b"\x00"
        cmdsize = (24 + len(raw) + 7) & ~7
        cmds.extend(struct.pack("<IIIIII", mod.LC_LOAD_DYLIB, cmdsize, 24, 2, 0x10000, 0x10000))
        cmds.extend(raw)
        cmds.extend(b"\x00" * (cmdsize - 24 - len(raw)))
        ncmds += 1

    cs_cmd_off = len(cmds)
    cmds.extend(struct.pack("<IIII", mod.LC_CODE_SIGNATURE, 16, 0, 0))
    ncmds += 1

    header = struct.pack(
        "<IIIIIIII",
        mod.MACHO64_MAGIC,
        mod.CPU_TYPE_ARM64,
        0,
        mod.MH_EXECUTE,
        ncmds,
        len(cmds),
        0,
        0,
    )
    payload_off = (len(header) + len(cmds) + 15) & ~15
    pad = b"\x00" * (payload_off - len(header) - len(cmds))

    cd = struct.pack(
        ">IIIIIIIIIBBBB",
        mod.CSMAGIC_CODEDIRECTORY,
        40,
        0x20400,
        0x2,
        40,
        40,
        0,
        1,
        payload_off,
        32,
        2,
        0,
        page_log2,
    )
    blobs: list[tuple[int, bytes]] = [(mod.CSSLOT_CODEDIRECTORY, cd)]
    if entitlements_xml is not None:
        ent_blob = struct.pack(">II", mod.CSMAGIC_EMBEDDED_ENTITLEMENTS, 8 + len(entitlements_xml)) + entitlements_xml
        blobs.append((mod.CSSLOT_ENTITLEMENTS, ent_blob))
    if entitlements_der is not None:
        der_blob = struct.pack(">II", mod.CSMAGIC_EMBEDDED_DER_ENTITLEMENTS, 8 + len(entitlements_der)) + entitlements_der
        blobs.append((mod.CSSLOT_DER_ENTITLEMENTS, der_blob))

    header_len = 12 + len(blobs) * 8
    sb_len = header_len + sum(len(b) for _, b in blobs)
    sb = bytearray(struct.pack(">III", mod.CSMAGIC_EMBEDDED_SIGNATURE, sb_len, len(blobs)))
    cur_off = header_len
    for slot_type, blob in blobs:
        sb.extend(struct.pack(">II", slot_type, cur_off))
        cur_off += len(blob)
    for _, blob in blobs:
        sb.extend(blob)

    struct.pack_into("<IIII", cmds, cs_cmd_off, mod.LC_CODE_SIGNATURE, 16, payload_off, len(sb))
    return bytes(header) + bytes(cmds) + pad + bytes(sb)


class InitEntitlementGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_ote()

    def test_synthetic_macho_entitlement_parsing_and_pure_python_gate(self) -> None:
        """Pure-Python Mach-O SuperBlob parser & validate_init_binary gate (runs identically on Linux CI and macOS)."""
        with tempfile.TemporaryDirectory(prefix="zizhan-p93-init-syn-") as td:
            d = Path(td)
            xml_ok = plistlib.dumps({"com.apple.private.bindfs-allow": True})
            xml_false = plistlib.dumps({"com.apple.private.bindfs-allow": False})
            xml_other = plistlib.dumps({"com.apple.private.other": True})
            der_ok = b"p*\x02\x01\x01\xb0%0#\x0c\x1ecom.apple.private.bindfs-allow\x01\x01\xff"
            der_false = b"p*\x02\x01\x01\xb0%0#\x0c\x1ecom.apple.private.bindfs-allow\x01\x01\x00"

            p_ok = d / "init-ok"
            p_ok.write_bytes(_make_synthetic_init_macho(self.mod, entitlements_xml=xml_ok, entitlements_der=der_ok))
            p_der_only = d / "init-der-only"
            p_der_only.write_bytes(_make_synthetic_init_macho(self.mod, entitlements_der=der_ok))
            p_der_false = d / "init-der-false"
            p_der_false.write_bytes(_make_synthetic_init_macho(self.mod, entitlements_der=der_false))
            p_bare = d / "init-bare-adhoc"
            p_bare.write_bytes(_make_synthetic_init_macho(self.mod))
            p_false = d / "init-false"
            p_false.write_bytes(_make_synthetic_init_macho(self.mod, entitlements_xml=xml_false))
            p_other = d / "init-other"
            p_other.write_bytes(_make_synthetic_init_macho(self.mod, entitlements_xml=xml_other))
            p_corrupt = d / "init-corrupt"
            p_corrupt.write_bytes(_make_synthetic_init_macho(self.mod, entitlements_xml=b"<not-a-plist"))

            m_ok = self.mod.inspect_macho64_metadata(p_ok)
            self.assertTrue(m_ok["has_entitlements_blob"])
            self.assertTrue(m_ok["has_der_entitlements_blob"])
            self.assertEqual(m_ok["entitlements"], {"com.apple.private.bindfs-allow": True})

            m_der = self.mod.inspect_macho64_metadata(p_der_only)
            self.assertFalse(m_der["has_entitlements_blob"])
            self.assertTrue(m_der["has_der_entitlements_blob"])
            self.assertEqual(m_der["entitlements"].get("com.apple.private.bindfs-allow"), True)

            # Force pure-Python path (simulating Linux CI without codesign/otool) to test full PASS & HARD-REJECT matrix
            orig_which = self.mod.shutil.which
            try:
                self.mod.shutil.which = lambda _name: None

                r_ok = self.mod.validate_init_binary(p_ok)
                self.assertTrue(r_ok["ok"], r_ok)
                self.assertTrue(r_ok["bindfs_allow"])

                r_der = self.mod.validate_init_binary(p_der_only)
                self.assertTrue(r_der["ok"], r_der)
                self.assertTrue(r_der["bindfs_allow"])

                r_der_false = self.mod.validate_init_binary(p_der_false)
                self.assertFalse(r_der_false["ok"], r_der_false)
                self.assertFalse(r_der_false["bindfs_allow"])
                self.assertTrue(
                    any("invalid_required_entitlement:com.apple.private.bindfs-allow=False" in e for e in r_der_false["errors"]),
                    r_der_false["errors"],
                )

                # Negative control: bare adhoc (identical defect class to work/phase89-prebuild/init) -> HARD-REJECT
                r_bare = self.mod.validate_init_binary(p_bare)
                self.assertFalse(r_bare["ok"], r_bare)
                self.assertFalse(r_bare["bindfs_allow"])
                self.assertIn("missing_required_entitlement:com.apple.private.bindfs-allow", r_bare["errors"])

                # Negative control: explicit false -> HARD-REJECT
                r_false = self.mod.validate_init_binary(p_false)
                self.assertFalse(r_false["ok"], r_false)
                self.assertFalse(r_false["bindfs_allow"])
                self.assertIn("invalid_required_entitlement:com.apple.private.bindfs-allow=False", r_false["errors"])

                # Negative control: unrelated key only -> HARD-REJECT
                r_other = self.mod.validate_init_binary(p_other)
                self.assertFalse(r_other["ok"], r_other)
                self.assertIn("missing_required_entitlement:com.apple.private.bindfs-allow", r_other["errors"])

                # Negative control: malformed XML entitlements blob -> HARD-REJECT
                r_corrupt = self.mod.validate_init_binary(p_corrupt)
                self.assertFalse(r_corrupt["ok"], r_corrupt)
                self.assertTrue(any(e.startswith("entitlements_plist_invalid:") for e in r_corrupt["errors"]), r_corrupt["errors"])
            finally:
                self.mod.shutil.which = orig_which

    def test_entitlements_plist_helper_and_source_guards(self) -> None:
        """Repo userland/init-entitlements.plist must pass and os-trial-edit.py must guard both build_init and edit_image."""
        ent_path = REPO / "userland/init-entitlements.plist"
        parsed = self.mod._verify_init_entitlements_plist(ent_path)
        self.assertIs(parsed.get("com.apple.private.bindfs-allow"), True)

        with tempfile.TemporaryDirectory(prefix="zizhan-p93-plist-") as td:
            d = Path(td)
            with self.assertRaises(ValueError):
                self.mod._verify_init_entitlements_plist(d / "missing.plist")
            bad = d / "bad.plist"
            bad.write_bytes(plistlib.dumps({"com.apple.private.bindfs-allow": False}))
            with self.assertRaises(ValueError):
                self.mod._verify_init_entitlements_plist(bad)

        src = OTE_PATH.read_text(encoding="utf-8")
        self.assertIn("_verify_init_entitlements_plist(ent)", src)
        self.assertIn("refusing to stage invalid init into OS image", src)

    def test_macos_real_codesign_positive_and_negative_controls(self) -> None:
        """On macOS with Xcode iPhoneOS SDK + codesign, build real freestanding init and verify signed PASS vs bare adhoc HARD-REJECT."""
        if sys.platform != "darwin" or not shutil.which("codesign") or not shutil.which("xcrun"):
            self.skipTest("macOS codesign/xcrun unavailable")
        sdk_cp = subprocess.run(
            ["xcrun", "--sdk", "iphoneos", "--show-sdk-path"],
            capture_output=True,
            text=True,
            check=False,
        )
        if sdk_cp.returncode != 0 or not sdk_cp.stdout.strip():
            self.skipTest("iPhoneOS SDK unavailable")
        sdk = sdk_cp.stdout.strip()
        ent_plist = REPO / "userland/init-entitlements.plist"
        self.assertTrue(ent_plist.is_file())

        with tempfile.TemporaryDirectory(prefix="zizhan-p93-real-init-") as td:
            d = Path(td)
            # Create fake ZIZHAN_SRC with sealed anchors so `os-trial-edit.py --dry-run` exercises full CLI path
            fake_src = d / "src"
            for rel in self.mod.SEALED_ANCHOR_RELS:
                (fake_src / rel).mkdir(parents=True, exist_ok=True)
            (fake_src / "work/userland-22H374").mkdir(parents=True, exist_ok=True)

            raw_bin = d / "init-raw"
            compile_cmd = [
                "xcrun", "--sdk", "iphoneos", "clang",
                "-target", "arm64-apple-ios18.0",
                "-isysroot", sdk,
                "-Os", "-static", "-nostdlib", "-ffreestanding",
                "-fno-stack-protector", "-fno-stack-check", "-fno-builtin",
                "-Wall", "-Wextra", "-Werror",
                "-I" + str(REPO / "userland/libmini"),
                '-DPONG_SYSTEM_VERSION="18.7.10"',
                '-DPONG_SYSTEM_BUILD="22H374"',
                "-DPONG_NATIVE_APFS18=1",
                '-DPONG_UI_LIBRARY_PATH="/pong/libpong-ui18.dylib"',
                '-DPONG_UI_EXTRA_PROCESSES=" MediaRemoteUI"',
                "-Wl,-e,_start",
                "-Wl,-pagezero_size,0x100000000",
                "-Wl,-no_fixup_chains",
                str(REPO / "userland/libmini/start.S"),
                str(REPO / "userland/libmini/mini.c"),
                str(REPO / "userland/init.c"),
                "-o", str(raw_bin),
            ]
            subprocess.run(compile_cmd, check=True, capture_output=True, text=True)

            # 1) Positive control: 4K adhoc + userland/init-entitlements.plist -> PASS
            good_bin = d / "init-good"
            shutil.copy2(raw_bin, good_bin)
            subprocess.run(
                ["codesign", "--force", "--sign", "-", "--pagesize", "4096", "--entitlements", str(ent_plist), str(good_bin)],
                check=True,
                capture_output=True,
                text=True,
            )
            chk_good = self.mod.validate_init_binary(good_bin)
            self.assertTrue(chk_good["ok"], chk_good)
            self.assertTrue(chk_good["bindfs_allow"])
            self.assertTrue(chk_good["codesign_ok"])
            self.assertTrue(chk_good["codesign_entitlements_checked"])
            self.assertEqual(chk_good["page_size"], 4096)

            env = dict(os.environ, ZIZHAN_SRC=str(fake_src))
            cp_good = subprocess.run(
                [sys.executable, str(OTE_PATH), "t-p93-good", "--init-prebuilt", str(good_bin), "--dry-run"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(cp_good.returncode, 0, cp_good.stdout + cp_good.stderr)
            rep_good = json.loads(cp_good.stdout)
            self.assertTrue(rep_good["ok"], rep_good)
            self.assertTrue(rep_good["checks"]["init_prebuilt"]["bindfs_allow"])

            # 2) Negative control: bare 4K adhoc without --entitlements (exact phase89-prebuild/init defect) -> HARD-REJECT
            bare_bin = d / "init-bare-phase89-class"
            shutil.copy2(raw_bin, bare_bin)
            subprocess.run(
                ["codesign", "--force", "--sign", "-", "--pagesize", "4096", str(bare_bin)],
                check=True,
                capture_output=True,
                text=True,
            )
            chk_bare = self.mod.validate_init_binary(bare_bin)
            self.assertFalse(chk_bare["ok"], chk_bare)
            self.assertFalse(chk_bare["bindfs_allow"])
            self.assertIn("missing_required_entitlement:com.apple.private.bindfs-allow", chk_bare["errors"])

            cp_bare = subprocess.run(
                [sys.executable, str(OTE_PATH), "t-p93-bare", "--init-prebuilt", str(bare_bin), "--dry-run"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(cp_bare.returncode, 1, cp_bare.stdout + cp_bare.stderr)
            rep_bare = json.loads(cp_bare.stdout)
            self.assertFalse(rep_bare["ok"], rep_bare)
            self.assertIn("init_prebuilt:missing_required_entitlement:com.apple.private.bindfs-allow", rep_bare["errors"])

            # 3) Negative control: 4K adhoc with bindfs-allow=false -> HARD-REJECT
            false_plist = d / "false-ent.plist"
            false_plist.write_bytes(plistlib.dumps({"com.apple.private.bindfs-allow": False}))
            false_bin = d / "init-false-ent"
            shutil.copy2(raw_bin, false_bin)
            subprocess.run(
                ["codesign", "--force", "--sign", "-", "--pagesize", "4096", "--entitlements", str(false_plist), str(false_bin)],
                check=True,
                capture_output=True,
                text=True,
            )
            chk_false = self.mod.validate_init_binary(false_bin)
            self.assertFalse(chk_false["ok"], chk_false)
            self.assertFalse(chk_false["bindfs_allow"])
            self.assertIn("invalid_required_entitlement:com.apple.private.bindfs-allow=False", chk_false["errors"])


if __name__ == "__main__":
    unittest.main()
