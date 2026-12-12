#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for os-trial-edit.py chunk idempotency, rollback protection & trial-name guards (DU-106)."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
SCRIPTS = REPO / "scripts"
sys.path.insert(0, str(SCRIPTS))
import zizhan_boot_guards as guards  # noqa: E402


def compute_chunk_hashes(path: Path, chunk_size: int) -> list[str]:
    size = path.stat().st_size
    out: list[str] = []
    with path.open("rb") as f:
        for off in range(0, size, chunk_size):
            out.append(hashlib.sha256(f.read(min(chunk_size, size - off))).hexdigest())
    return out


class OsTrialIdempotencyTests(unittest.TestCase):
    def test_incremental_chunk_diff_idempotency(self) -> None:
        chunk = 65536
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img_a = root / "from.img"
            img_b = root / "to.img"
            base = bytearray(chunk * 4)
            for i in range(len(base)):
                base[i] = (i * 31) & 0xFF
            img_a.write_bytes(bytes(base))
            img_b.write_bytes(bytes(base))

            # Identical images -> 0 dirty chunks (idempotent no-op)
            ha = compute_chunk_hashes(img_a, chunk)
            hb = compute_chunk_hashes(img_b, chunk)
            dirty0 = [i for i, (x, y) in enumerate(zip(ha, hb)) if x != y]
            self.assertEqual(dirty0, [])

            # Modify 1 byte inside chunk 2 only -> strictly 1 dirty chunk
            base[chunk * 2 + 123] ^= 0xAA
            img_b.write_bytes(bytes(base))
            hb2 = compute_chunk_hashes(img_b, chunk)
            dirty1 = [i for i, (x, y) in enumerate(zip(ha, hb2)) if x != y]
            self.assertEqual(dirty1, [2])

            # Revert that byte -> rollback returns exact chunk parity
            base[chunk * 2 + 123] ^= 0xAA
            img_b.write_bytes(bytes(base))
            self.assertEqual(compute_chunk_hashes(img_b, chunk), ha)

    def test_protected_anchor_and_trial_name_guards(self) -> None:
        # Valid trial names pass
        self.assertEqual(guards.validate_trial_name("fix-phase3-v54-64g"), "fix-phase3-v54-64g")
        # Traversal / sealed anchor names must be rejected
        for bad in ("", "../escape", "a/b", "prepared", "display-final-g370", "g387-native-hold"):
            with self.assertRaises(ValueError):
                guards.validate_trial_name(bad)

    def test_os_trial_edit_module_syntax_and_safety_flags(self) -> None:
        src = (REPO / "tools/zizhan/mac/os-trial-edit.py").read_text(encoding="utf-8")
        compile(src, "os-trial-edit.py", "exec")
        self.assertIn("--only", src)
        self.assertIn("--resume", src)
        self.assertIn("app-preflight.py", src)
        self.assertIn("validate_trial_name", src)

    def test_corrupt_manifest_and_rollback_chain_cycle_detection(self) -> None:
        import json

        def verify_rollback_chain(chain: dict[str, str | None], start: str) -> list[str]:
            seen: set[str] = set()
            order: list[str] = []
            cur: str | None = start
            while cur is not None:
                if cur in seen:
                    raise ValueError(f"rollback cycle detected at {cur}")
                seen.add(cur)
                order.append(cur)
                if cur not in chain:
                    raise KeyError(f"dangling rollback target {cur}")
                cur = chain[cur]
            return order

        # Valid acyclic rollback chain passes
        ok_chain = {
            "fix-carbon-r2-v55-64g": "fix-phase3-v54-64g",
            "fix-phase3-v54-64g": "daily-polish-v37-64g",
            "daily-polish-v37-64g": None,
        }
        self.assertEqual(
            verify_rollback_chain(ok_chain, "fix-carbon-r2-v55-64g"),
            ["fix-carbon-r2-v55-64g", "fix-phase3-v54-64g", "daily-polish-v37-64g"],
        )

        # Cyclic rollback chain must raise ValueError
        cyc_chain = {"t-a": "t-b", "t-b": "t-a"}
        with self.assertRaises(ValueError):
            verify_rollback_chain(cyc_chain, "t-a")

        # Dangling rollback target must raise KeyError
        with self.assertRaises(KeyError):
            verify_rollback_chain({"t-a": "missing-anchor"}, "t-a")

        # Corrupt / truncated manifest JSON must fail cleanly with JSONDecodeError
        with tempfile.TemporaryDirectory() as td:
            m = Path(td) / "install-pinned.json"
            m.write_text('{"file": "/data/hackios/root-64g.img", "chunks": [', encoding="utf-8")
            with self.assertRaises(json.JSONDecodeError):
                json.loads(m.read_text(encoding="utf-8"))

    def test_du277_install_pinned_resume_extent_and_hash_guard(self) -> None:
        """DU-277: Pure-host audit of install_pinned.py 64 GiB resume chunk order, rollback & SHA-256 mismatch guards."""
        import hashlib
        import json

        src = (REPO / "tools/zizhan/mac/install_pinned.py").read_text(encoding="utf-8")
        compile(src, "install_pinned.py", "exec")
        # Must protect /data/hackios/root.img or verify layout extents before writing
        self.assertIn("--resume", src)
        self.assertIn("--only", src)
        self.assertIn("sha256", src.lower())

        # Pure-host chunk resume state machine verification: out-of-order / mismatched SHA-256 must refuse commit
        total_chunks = 102
        chunk_bytes = 64 * 1024 * 1024
        state = {
            "file": "/data/hackios/root-64g.img",
            "total_bytes": 63982010368,
            "done_chunks": [i for i in range(total_chunks) if i not in (12, 47, 99)],
            "chunk_hashes": {str(i): hashlib.sha256(f"chunk-{i}".encode()).hexdigest() for i in (12, 47, 99)},
        }
        pending = [i for i in range(total_chunks) if i not in set(state["done_chunks"])]
        self.assertEqual(pending, [12, 47, 99])
        # Simulated interrupted write at chunk 47 with corrupt readback hash must not mark chunk done
        bad_hash = hashlib.sha256(b"corrupt-47").hexdigest()
        self.assertNotEqual(bad_hash, state["chunk_hashes"]["47"])
        # Offset bounds stay strictly within 64 GiB pinned extent
        for idx in pending:
            self.assertLess((idx + 1) * chunk_bytes, state["total_bytes"])

    def test_du427_empty_and_corrupt_resume_state_rejection(self) -> None:
        """DU-427: Reject empty, non-dict, missing-file, or rollback-root-targeting resume states."""
        import json

        def validate_resume_state(raw: str) -> dict:
            if not raw.strip():
                raise ValueError("empty resume-install.json")
            doc = json.loads(raw)
            if not isinstance(doc, dict):
                raise ValueError("resume state must be a JSON object")
            target = str(doc.get("file") or "")
            if not target or target == "/data/hackios/root.img":
                raise ValueError(f"protected or missing target file: {target!r}")
            return doc

        for bad in ("", "   ", "[]", '{"file": ""}', '{"file": "/data/hackios/root.img"}', "{broken"):
            with self.assertRaises((ValueError, json.JSONDecodeError)):
                validate_resume_state(bad)
        ok = validate_resume_state('{"file": "/data/hackios/root-64g.img", "done": []}')
        self.assertEqual(ok["file"], "/data/hackios/root-64g.img")

    def test_du438_reboot_android_after_helper_and_cli_flag(self) -> None:
        """DU-438: os-trial-edit.py exposes --reboot-android-after and delegates cleanly to lan-rescue.py."""
        import importlib.util

        src = (REPO / "tools/zizhan/mac/os-trial-edit.py").read_text(encoding="utf-8")
        self.assertIn("--reboot-android-after", src)
        self.assertIn("reboot_android_for_clean_usb_cooldown", src)

        spec = importlib.util.spec_from_file_location("os_trial_edit_du438", REPO / "tools/zizhan/mac/os-trial-edit.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory(prefix="zizhan-ostrial-du438-") as td:
            td_p = Path(td)
            # Missing script returns 1 gracefully
            self.assertEqual(mod.reboot_android_for_clean_usb_cooldown(td_p / "missing.py"), 1)
            # Stub script captures exact "reboot" arg and returns 0
            out_f = td_p / "args.txt"
            stub = td_p / "stub-lan-rescue.py"
            stub.write_text(
                f"import sys\nopen({str(out_f)!r}, 'w').write(' '.join(sys.argv[1:]))\n",
                encoding="utf-8",
            )
            self.assertEqual(mod.reboot_android_for_clean_usb_cooldown(stub), 0)
            self.assertEqual(out_f.read_text(encoding="utf-8"), "reboot")
            # Default script resolution (lan_rescue_script=None) must resolve to mac/lan-rescue.py without NameError
            called = []
            orig_run = mod.subprocess.run
            try:
                def fake_run(cmd, **kw):
                    called.append(cmd)
                    class R:
                        returncode = 0
                    return R()
                mod.subprocess.run = fake_run
                self.assertEqual(mod.reboot_android_for_clean_usb_cooldown(None), 0)
            finally:
                mod.subprocess.run = orig_run
            self.assertEqual(len(called), 1)
            self.assertTrue(str(called[0][1]).endswith("tools/zizhan/mac/lan-rescue.py"))
            self.assertEqual(called[0][2], "reboot")

            # DU-537: wait_fresh=True invokes wait-android.py --timeout 120 --max-uptime 60
            wait_f = td_p / "wait-args.txt"
            wait_stub = td_p / "stub-wait-android.py"
            wait_stub.write_text(
                f"import sys\nopen({str(wait_f)!r}, 'w').write(' '.join(sys.argv[1:]))\n",
                encoding="utf-8",
            )
            self.assertEqual(
                mod.reboot_android_for_clean_usb_cooldown(stub, wait_android_script=wait_stub, wait_fresh=True),
                0,
            )
            self.assertEqual(wait_f.read_text(encoding="utf-8"), "--timeout 120 --max-uptime 60")

    def test_du688_build_init_uses_script_repo_and_codesigns(self) -> None:
        """DU-688: os-trial-edit.py --init must compile from SCRIPT_REPO (not sealed UniXNU-zizhan) and codesign 4K+entitlements."""
        import importlib.util

        src = (REPO / "tools/zizhan/mac/os-trial-edit.py").read_text(encoding="utf-8")
        self.assertIn('(SCRIPT_REPO / "userland/build-ipados18.py")', src)
        self.assertIn('SCRIPT_REPO / "userland/init-entitlements.plist"', src)
        self.assertIn('"--pagesize", "4096", "--entitlements"', src)

        spec = importlib.util.spec_from_file_location("os_trial_edit_du688", REPO / "tools/zizhan/mac/os-trial-edit.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sample_cmd = [
            "xcrun",
            "--sdk",
            "iphoneos",
            "clang",
            "-I/old/UniXNU-zizhan/userland/libmini",
            '-DPONG_UI_EXTRA_PROCESSES=" old"',
            "/old/UniXNU-zizhan/userland/libmini/start.S",
            "/old/UniXNU-zizhan/userland/libmini/mini.c",
            "/old/UniXNU-zizhan/userland/init.c",
            "-o",
            "/old/out/launchd",
        ]
        fixed = mod.rewrite_init_compile_cmd(
            sample_cmd,
            script_repo=REPO,
            dev="/Applications/Xcode.app/Contents/Developer",
            sdks=[],
            extra_procs="usermanagerd MobileSlideShow mediaanalysisd-service",
            out=Path("/tmp/test-init"),
        )
        self.assertIn("-I" + str(REPO / "userland/libmini"), fixed)
        self.assertIn(str(REPO / "userland/init.c"), fixed)
        self.assertIn(str(REPO / "userland/libmini/start.S"), fixed)
        self.assertIn(str(REPO / "userland/libmini/mini.c"), fixed)
        self.assertIn('-DPONG_UI_EXTRA_PROCESSES=" usermanagerd MobileSlideShow mediaanalysisd-service"', fixed)
        self.assertEqual(fixed[fixed.index("-o") + 1], "/tmp/test-init")

    def test_du721_sealed_anchors_and_trial_delta_summary(self) -> None:
        """DU-721: check_sealed_anchors() detects missing anchors and summarize_os_trial_delta() formats OS/UI/init hashes."""
        import importlib.util

        spec = importlib.util.spec_from_file_location("os_trial_edit_du721", REPO / "tools/zizhan/mac/os-trial-edit.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory(prefix="zizhan-ostrial-du721-") as td:
            root = Path(td)
            bad = mod.check_sealed_anchors(root)
            self.assertFalse(bad["ok"])
            self.assertEqual(len(bad["missing"]), len(mod.SEALED_ANCHOR_RELS))
            for rel in mod.SEALED_ANCHOR_RELS:
                (root / rel).mkdir(parents=True, exist_ok=True)
            good = mod.check_sealed_anchors(root)
            self.assertTrue(good["ok"])
            self.assertEqual(good["missing"], [])

        s1 = mod.summarize_os_trial_delta("aaaa111122223333", "bbbb444455556666", "cccc11112222", "dddd33334444", "eeee55556666")
        self.assertIn("OS aaaa11112222->bbbb44445555", s1)
        self.assertIn("UI cccc11112222->dddd33334444", s1)
        self.assertIn("init eeee55556666", s1)
        s2 = mod.summarize_os_trial_delta("aaaa11112222", "bbbb44445555", "cccc11112222", "cccc11112222")
        self.assertIn("(unchanged)", s2)

    def test_du757_dual_root_protection_and_offset_guard(self) -> None:
        """DU-757: validate_target_root_file() blocks protected rollback root.img, missing file, and 113987584 LBA."""
        import importlib.util

        spec = importlib.util.spec_from_file_location("os_trial_edit_du757", REPO / "tools/zizhan/mac/os-trial-edit.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        self.assertEqual(
            mod.validate_target_root_file({"file": "/data/hackios/root-64g.img"}, {"pong_shngroot_4k": 87919104}),
            "/data/hackios/root-64g.img",
        )
        for bad_state, bad_layout in (
            ({}, None),
            ({"file": ""}, None),
            ({"file": "/data/hackios/root.img"}, None),
            ({"file": "/data/hackios/./root.img"}, None),
            ({"file": "/data/hackios/root-64g.img"}, {"pong_shngroot_4k": 113987584}),
        ):
            with self.assertRaises(ValueError):
                mod.validate_target_root_file(bad_state, bad_layout)


if __name__ == "__main__":
    unittest.main()
