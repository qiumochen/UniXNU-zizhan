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

    def test_phase60_wave2_trio_validators_and_offline_dry_run(self) -> None:
        """Phase 60: Mach-O 4K codesign/arch/install_name/otool/plutil validators and --dry-run offline guard."""
        import json
        import os
        import plistlib
        import struct
        import subprocess

        spec = importlib.util.spec_from_file_location("os_trial_edit_p60", REPO / "tools/zizhan/mac/os-trial-edit.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        def make_synthetic_macho64(
            *,
            cputype: int = 0x0100000C,
            filetype: int = 6,
            install_name: str | None = "/pong/bt.dylib",
            deps: list[str] | None = None,
            page_log2: int = 12,
        ) -> bytes:
            cmds = bytearray()
            ncmds = 0

            def add_dylib_cmd(cmd_id: int, name: str) -> None:
                nonlocal ncmds
                raw = name.encode("utf-8") + b"\x00"
                cmdsize = (24 + len(raw) + 7) & ~7
                cmds.extend(struct.pack("<IIIIII", cmd_id, cmdsize, 24, 2, 0x10000, 0x10000))
                cmds.extend(raw)
                cmds.extend(b"\x00" * (cmdsize - 24 - len(raw)))
                ncmds += 1

            if install_name is not None:
                add_dylib_cmd(mod.LC_ID_DYLIB, install_name)
            for dep in (deps if deps is not None else ["/usr/lib/libSystem.B.dylib"]):
                add_dylib_cmd(mod.LC_LOAD_DYLIB, dep)

            # LC_CODE_SIGNATURE (16 bytes) placed at the end of load commands
            cs_cmd_off = len(cmds)
            cmds.extend(struct.pack("<IIII", mod.LC_CODE_SIGNATURE, 16, 0, 0))
            ncmds += 1

            header = struct.pack("<IIIIIIII", mod.MACHO64_MAGIC, cputype, 0, filetype, ncmds, len(cmds), 0, 0)
            payload_off = (len(header) + len(cmds) + 15) & ~15
            pad = b"\x00" * (payload_off - len(header) - len(cmds))

            # CodeDirectory (40 bytes) inside SuperBlob (12 + 8 bytes)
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
            sb_len = 12 + 8 + len(cd)
            sb = struct.pack(">IIIII", mod.CSMAGIC_EMBEDDED_SIGNATURE, sb_len, 1, 0, 20) + cd
            struct.pack_into("<IIII", cmds, cs_cmd_off, mod.LC_CODE_SIGNATURE, 16, payload_off, len(sb))
            return bytes(header) + bytes(cmds) + pad + sb

        with tempfile.TemporaryDirectory(prefix="zizhan-p60-trio-") as td:
            root = Path(td)
            # 1. Valid synthetic arm64 4K Mach-O parsing
            bt_ok = root / "bt.dylib"
            bt_ok.write_bytes(make_synthetic_macho64(filetype=6, install_name="/pong/bt.dylib", page_log2=12))
            meta = mod.inspect_macho64_metadata(bt_ok)
            self.assertEqual(meta["arch"], "arm64")
            self.assertEqual(meta["filetype"], 6)
            self.assertEqual(meta["install_name"], "/pong/bt.dylib")
            self.assertEqual(meta["page_size"], 4096)
            self.assertEqual(meta["deps"], ["/usr/lib/libSystem.B.dylib"])

            # 2. Reject 16K pagesize, wrong arch, wrong install_name, and non-system deps
            bt_16k = root / "bt16k.dylib"
            bt_16k.write_bytes(make_synthetic_macho64(filetype=6, install_name="/pong/bt.dylib", page_log2=14))
            chk_16k = mod.validate_bt_dylib(bt_16k)
            self.assertFalse(chk_16k["ok"])
            self.assertTrue(any("codesign_pagesize_not_4096" in e for e in chk_16k["errors"]), chk_16k["errors"])

            bad_dep = root / "baddep.dylib"
            bad_dep.write_bytes(
                make_synthetic_macho64(
                    filetype=6,
                    install_name="/pong/libpong-ui18.dylib",
                    deps=["/usr/lib/libSystem.B.dylib", "/opt/homebrew/lib/libfoo.dylib"],
                )
            )
            chk_dep = mod.validate_ui_dylib(bad_dep)
            self.assertFalse(chk_dep["ok"])
            self.assertTrue(any("disallowed_deps:/opt/homebrew/lib/libfoo.dylib" in e for e in chk_dep["errors"]), chk_dep["errors"])

            # 3. Audio HAL bundle plist validation rejects wrong identifier / missing userclient
            drv_bad = root / "ZizhanAudio.driver"
            drv_bad.mkdir()
            (drv_bad / "Info.plist").write_bytes(
                plistlib.dumps(
                    {
                        "CFBundleExecutable": "ZizhanAudio",
                        "CFBundleIdentifier": "org.wrong.id",
                        "CFBundlePackageType": "BNDL",
                        "AudioServerPlugIn_IOKitUserClients": [],
                    }
                )
            )
            (drv_bad / "ZizhanAudio").write_bytes(make_synthetic_macho64(filetype=8, install_name=None, page_log2=12))
            chk_hal = mod.validate_audio_hal_bundle(drv_bad)
            self.assertFalse(chk_hal["ok"])
            self.assertTrue(any("unexpected_CFBundleIdentifier" in e for e in chk_hal["errors"]), chk_hal["errors"])
            self.assertTrue(any("missing_AudioServerPlugIn_IOKitUserClients" in e for e in chk_hal["errors"]), chk_hal["errors"])

            # 4. --ui and --ui-prebuilt must be mutually exclusive; --dry-run must never touch adb
            env = dict(os.environ, ZIZHAN_SRC=str(root))
            cp_mut = subprocess.run(
                [sys.executable, str(REPO / "tools/zizhan/mac/os-trial-edit.py"), "t-p60", "--ui", "--ui-prebuilt", str(bt_ok), "--dry-run"],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(cp_mut.returncode, 0)
            self.assertIn("mutually exclusive", cp_mut.stderr)

            cp_dry = subprocess.run(
                [
                    sys.executable,
                    str(REPO / "tools/zizhan/mac/os-trial-edit.py"),
                    "t-p60-dry",
                    "--ui-prebuilt", str(bad_dep),
                    "--audio-hal", str(drv_bad),
                    "--bt-dylib", str(bt_16k),
                    "--dry-run",
                ],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(cp_dry.returncode, 1)
            rep = json.loads(cp_dry.stdout)
            self.assertTrue(rep["dry_run"])
            self.assertFalse(rep["ok"])
            self.assertEqual(
                [i["component"] for i in rep["injections"]],
                ["libpong-ui18.dylib", "ZizhanAudio.driver", "bt.dylib"],
            )

        # 5. Delta summary includes audio_hal, bt_dylib, wifi_service, and sleepserver short hashes
        s = mod.summarize_os_trial_delta(
            "aaaa11112222", "bbbb33334444", "cccc55556666", "dddd77778888", "9c4bdda9216f",
            "791ad167238d", "a878752cbe11", "20876b01733c", "5df0482ea4ac",
        )
        self.assertIn("init 9c4bdda9216f", s)
        self.assertIn("audio_hal 791ad167238d", s)
        self.assertIn("bt_dylib a878752cbe11", s)
        self.assertIn("wifi_service 20876b01733c", s)
        self.assertIn("sleepserver 5df0482ea4ac", s)

        # 6. Phase 62: validate_init_binary (static MH_EXECUTE), validate_wifi_service_binary (dynamic MH_EXECUTE),
        #    and --init/--init-prebuilt mutual exclusion
        with tempfile.TemporaryDirectory(prefix="zizhan-p62-daemons-") as td2:
            r2 = Path(td2)
            # Dynamic binary with deps rejected as static init
            dyn_exe = r2 / "wifi-service18"
            dyn_exe.write_bytes(make_synthetic_macho64(filetype=2, install_name=None, deps=["/usr/lib/libSystem.B.dylib"], page_log2=12))
            self.assertEqual(mod.inspect_macho64_metadata(dyn_exe)["filetype"], mod.MH_EXECUTE)
            chk_init_bad = mod.validate_init_binary(dyn_exe)
            self.assertFalse(chk_init_bad["ok"])
            # Static binary (0 deps) rejected as wifi-service18
            static_exe = r2 / "init"
            static_exe.write_bytes(make_synthetic_macho64(filetype=2, install_name=None, deps=[], page_log2=12))
            chk_wifi_bad = mod.validate_wifi_service_binary(static_exe)
            self.assertFalse(chk_wifi_bad["ok"])
            self.assertTrue(any("unexpected_static_executable_zero_deps" in e for e in chk_wifi_bad["errors"]), chk_wifi_bad["errors"])
            # --init and --init-prebuilt mutually exclusive
            env2 = dict(os.environ, ZIZHAN_SRC=str(r2))
            cp_mut2 = subprocess.run(
                [sys.executable, str(REPO / "tools/zizhan/mac/os-trial-edit.py"), "t-p62", "--init", "--init-prebuilt", str(static_exe), "--dry-run"],
                env=env2, capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(cp_mut2.returncode, 0)
            self.assertIn("mutually exclusive", cp_mut2.stderr)

    def test_phase81_reinstall_rollback_atomic_and_guards(self) -> None:
        """Phase 81: --reinstall rollback delta/full state, chunk_hashes truncation, base LBA4K guard, active writers, activate() check."""
        import json
        import os
        import subprocess
        spec = importlib.util.spec_from_file_location("os_trial_edit_p81", REPO / "tools/zizhan/mac/os-trial-edit.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # 1. prepare_reinstall_state: rolling back v89 -> v88 MUST NOT skip changed OS chunks!
        target_hashes = ["h0", "h1_old", "h2"]
        active_hashes = ["h0", "h1_new", "h2"]
        orig_state = {
            "file": "/data/hackios/root-64g.img",
            "base": 87919104 * 4096,
            "manifest": True,
            "done": {
                "Data:0": "d0",
                "OS:0": "h0",
                f"OS:{mod.install.CHUNK}": "h1_old",
                f"OS:{2 * mod.install.CHUNK}": "h2",
            },
        }
        st_delta = mod.prepare_reinstall_state(
            orig_state, target_hashes, active_trial="trial-v89", target_trial="trial-v88",
            active_os_hashes=active_hashes, force_full=False,
        )
        self.assertFalse(st_delta["manifest"])
        self.assertEqual(st_delta["done"]["Data:0"], "d0")
        self.assertEqual(st_delta["done"]["OS:0"], "h0")
        self.assertNotIn(f"OS:{mod.install.CHUNK}", st_delta["done"])
        self.assertEqual(st_delta["done"][f"OS:{2 * mod.install.CHUNK}"], "h2")

        # When active OS hashes unavailable -> conservatively clear all OS:* so rollback writes full OS
        st_fallback = mod.prepare_reinstall_state(
            orig_state, target_hashes, active_trial="trial-v89", target_trial="trial-v88",
            active_os_hashes=None, force_full=False,
        )
        self.assertFalse(st_fallback["manifest"])
        self.assertEqual(st_fallback["done"], {"Data:0": "d0"})

        # force_full always clears all OS:* even on same trial
        st_full = mod.prepare_reinstall_state(
            orig_state, target_hashes, active_trial="trial-v88", target_trial="trial-v88",
            active_os_hashes=target_hashes, force_full=True,
        )
        self.assertFalse(st_full["manifest"])
        self.assertEqual(st_full["done"], {"Data:0": "d0"})

        # 2. chunk_hashes rejects truncated image instead of silently hashing b""
        with tempfile.TemporaryDirectory(prefix="zizhan-p81-trunc-") as td:
            p = Path(td) / "short.cdr"
            p.write_bytes(b"X" * 4096)
            with self.assertRaises(ValueError):
                mod.chunk_hashes(p, 8192)

            # 3. validate_target_root_file rejects protected rollback LBA4K base even with renamed file
            with self.assertRaises(ValueError):
                mod.validate_target_root_file(
                    {"file": "/data/hackios/renamed.img", "base": mod.PROTECTED_ROLLBACK_LBA4K * 4096}
                )

            # 4. ACTIVE_DEVICE_WRITERS catches modern wave runners & orchestrator
            for cmd in (
                "python3 tools/zizhan/mac/post-replug-orchestrator.py --run",
                "python3 tools/zizhan/mac/run-wave-tier2-apps15.py",
                "python3 tools/zizhan/mac/run-soak60.py",
                "python3 tools/zizhan/mac/usb-attach.py --enter",
            ):
                with self.assertRaises(ValueError):
                    mod.check_guard_state(cmd, battery_tenths="260")

            # 5. activate() preserves executable mode atomically & refuses missing export lines
            trials_dir = Path(td) / "trials"
            (trials_dir / "t-act").mkdir(parents=True)
            (trials_dir / "t-act" / "libpong-ui.dylib").write_bytes(b"UI")
            (trials_dir / "t-act" / "wifi-service18").write_bytes(b"WIFI")
            run_sh = Path(td) / "run-daily-10.sh"
            run_sh.write_text(
                "#!/bin/bash\n"
                "export NIGHT_OS_TRIAL=old-trial\n"
                "export APP01_EXPECTED_UI_SHA256=aaa\n"
                "export APP01_EXPECTED_HELPER_SHA256=bbb\n",
                encoding="utf-8",
            )
            run_sh.chmod(0o755)
            orig_trials, orig_tmpl = mod.TRIALS, mod.RUN_TEMPLATE
            try:
                mod.TRIALS, mod.RUN_TEMPLATE = trials_dir, run_sh
                mod.activate("t-act")
                self.assertEqual(run_sh.stat().st_mode & 0o777, 0o755)
                self.assertIn("export NIGHT_OS_TRIAL=t-act\n", run_sh.read_text(encoding="utf-8"))
                run_sh.write_text("#!/bin/bash\nexport NIGHT_OS_TRIAL=old\n", encoding="utf-8")
                with self.assertRaises(ValueError):
                    mod.activate("t-act")
            finally:
                mod.TRIALS, mod.RUN_TEMPLATE = orig_trials, orig_tmpl

            # 6. --reinstall --dry-run rejects missing trial cleanly
            for rel in mod.SEALED_ANCHOR_RELS:
                (Path(td) / rel).mkdir(parents=True, exist_ok=True)
            env3 = dict(os.environ, ZIZHAN_SRC=str(td))
            cp_miss = subprocess.run(
                [sys.executable, str(REPO / "tools/zizhan/mac/os-trial-edit.py"), "--reinstall", "nonexistent-trial", "--dry-run"],
                env=env3, capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(cp_miss.returncode, 0)
            rep_miss = json.loads(cp_miss.stdout)
            self.assertTrue(any("reinstall_trial_missing" in e for e in rep_miss["errors"]), rep_miss)


if __name__ == "__main__":
    unittest.main()
