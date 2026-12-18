#!/usr/bin/env python3
"""Host unit tests for DU-805 tools/zizhan/phone/reboot-to-ipados.sh."""
import os
import pathlib
import stat
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "tools/zizhan/phone/reboot-to-ipados.sh"


class RebootToIpadosTest(unittest.TestCase):
    def _run(self, args, env_extra=None):
        env = dict(os.environ)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            ["sh", str(SCRIPT), *args],
            env=env,
            text=True,
            capture_output=True,
        )

    def test_recovery_dry_run_and_exec(self):
        r = self._run(["--mode", "recovery", "--dry-run"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("DRY_RUN: would run: reboot recovery", r.stdout)

        with tempfile.TemporaryDirectory() as td:
            log = pathlib.Path(td) / "reboot.log"
            fake = pathlib.Path(td) / "fake-reboot.sh"
            fake.write_text(f"#!/usr/bin/env sh\necho \"$*\" > '{log}'\n")
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            r2 = self._run(["--mode", "recovery"], {"REBOOT_BIN": str(fake)})
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertEqual(log.read_text().strip(), "recovery")

    def test_sdam_audit_write_verify_and_dirty_guard(self):
        with tempfile.TemporaryDirectory() as td:
            nv = pathlib.Path(td) / "sdam7100.nvmem"
            nv.write_bytes(bytes(128))
            log = pathlib.Path(td) / "reboot.log"
            fake = pathlib.Path(td) / "fake-reboot.sh"
            fake.write_text(f"#!/usr/bin/env sh\necho \"reboot:$*\" > '{log}'\n")
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)

            # 1. Clean check-only passes
            r = self._run(["--check-only"], {"SDAM_NVMEM_PATH": str(nv)})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("SDAM_AUDIT: PASS", r.stdout)

            # 2. Dry-run does not modify nvmem
            r = self._run(["--mode", "sdam", "--dry-run"], {"SDAM_NVMEM_PATH": str(nv)})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(nv.read_bytes()[0x54], 0x00)

            # 3. Live write sets offset 0x54 to 0xA5 and verifies readback
            r = self._run(["--mode", "sdam"], {"SDAM_NVMEM_PATH": str(nv), "REBOOT_BIN": str(fake)})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(nv.read_bytes()[0x54], 0xA5)
            self.assertIn("SDAM_TRIGGER: VERIFIED", r.stdout)
            self.assertEqual(log.read_text().strip(), "reboot:")

            # 4. Non-zero offset 0x54 refused without --force-sdam
            r = self._run(["--mode", "sdam", "--dry-run"], {"SDAM_NVMEM_PATH": str(nv)})
            self.assertEqual(r.returncode, 5)
            r = self._run(["--check-only"], {"SDAM_NVMEM_PATH": str(nv)})
            self.assertEqual(r.returncode, 5)

            # 5. --force-sdam overrides non-zero guard
            r = self._run(["--mode", "sdam", "--force-sdam", "--dry-run"], {"SDAM_NVMEM_PATH": str(nv)})
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_root_privilege_guard_and_dry_run_allowance(self):
        with tempfile.TemporaryDirectory() as td:
            nv = pathlib.Path(td) / "sdam7100.nvmem"
            nv.write_bytes(bytes(128))
            log = pathlib.Path(td) / "reboot.log"
            fake = pathlib.Path(td) / "fake-reboot.sh"
            fake.write_text(f"#!/usr/bin/env sh\necho \"reboot:$*\" > '{log}'\n")
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)

            # Non-root live recovery rejected with clear su -c guidance
            r = self._run(
                ["--mode", "recovery"],
                {"REBOOT_BIN": str(fake), "ZIZHAN_EFFECTIVE_UID": "2000"},
            )
            self.assertEqual(r.returncode, 4, r.stderr)
            self.assertIn("root privileges required", r.stderr)
            self.assertIn("su -c", r.stderr)
            self.assertFalse(log.exists())

            # Non-root live sdam rejected BEFORE writing SDAM[0x54]
            r = self._run(
                ["--mode", "sdam"],
                {
                    "SDAM_NVMEM_PATH": str(nv),
                    "REBOOT_BIN": str(fake),
                    "ZIZHAN_EFFECTIVE_UID": "2000",
                },
            )
            self.assertEqual(r.returncode, 4, r.stderr)
            self.assertEqual(nv.read_bytes()[0x54], 0x00)
            self.assertFalse(log.exists())

            # Non-root --dry-run still allowed in both modes without touching nvmem
            r = self._run(
                ["--mode", "recovery", "--dry-run"],
                {"REBOOT_BIN": str(fake), "ZIZHAN_EFFECTIVE_UID": "2000"},
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("DRY_RUN: would run:", r.stdout)

            r = self._run(
                ["--mode", "sdam", "--dry-run"],
                {
                    "SDAM_NVMEM_PATH": str(nv),
                    "REBOOT_BIN": str(fake),
                    "ZIZHAN_EFFECTIVE_UID": "2000",
                },
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(nv.read_bytes()[0x54], 0x00)

            # Root (uid=0) live sdam succeeds cleanly
            r = self._run(
                ["--mode", "sdam"],
                {
                    "SDAM_NVMEM_PATH": str(nv),
                    "REBOOT_BIN": str(fake),
                    "ZIZHAN_EFFECTIVE_UID": "0",
                },
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(nv.read_bytes()[0x54], 0xA5)
            self.assertEqual(log.read_text().strip(), "reboot:")

    def test_sdam_target_partition_device_and_injection_guards(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            real_nv = td_path / "sdam7100.nvmem"
            real_nv.write_bytes(bytes(128))
            boot_a = td_path / "boot_a"
            boot_a.write_bytes(bytes(128))
            boot_b = td_path / "boot_b.img"
            boot_b.write_bytes(bytes(128))
            sym_nv = td_path / "link.nvmem"
            sym_nv.symlink_to(real_nv)
            subdir = td_path / "subdir"
            subdir.mkdir()

            rejected_paths = [
                "/dev/block/by-name/boot_a",
                "/dev/block/by-name/boot_b",
                "/dev/null",
                str(boot_a),
                str(boot_b),
                str(sym_nv),
                str(subdir),
                f"{td}/../sdam7100.nvmem",
                f"{td}/sdam\n7100.nvmem",
            ]
            for bad in rejected_paths:
                r = self._run(["--mode", "sdam", "--dry-run"], {"SDAM_NVMEM_PATH": bad})
                self.assertEqual(r.returncode, 2, f"expected exit 2 for {bad!r}, got {r.returncode}: {r.stderr}")
            # Ensure neither boot_a nor boot_b was modified
            self.assertEqual(boot_a.read_bytes()[0x54], 0x00)
            self.assertEqual(boot_b.read_bytes()[0x54], 0x00)

            # Short / truncated nvmem rejected cleanly (exit 4)
            short_nv = td_path / "short.nvmem"
            short_nv.write_bytes(bytes(16))
            r = self._run(["--check-only"], {"SDAM_NVMEM_PATH": str(short_nv)})
            self.assertEqual(r.returncode, 4, r.stderr)
            self.assertIn("failed to read valid byte", r.stderr)
            self.assertEqual(len(short_nv.read_bytes()), 16)

    def test_missing_and_invalid_reboot_bin_never_dirties_sdam(self):
        with tempfile.TemporaryDirectory() as td:
            nv = pathlib.Path(td) / "sdam7100.nvmem"
            nv.write_bytes(bytes(128))
            missing = pathlib.Path(td) / "nonexistent-reboot"

            # Missing REBOOT_BIN in sdam mode must fail with exit 7 BEFORE touching SDAM[0x54]
            r = self._run(
                ["--mode", "sdam"],
                {"SDAM_NVMEM_PATH": str(nv), "REBOOT_BIN": str(missing), "ZIZHAN_EFFECTIVE_UID": "0"},
            )
            self.assertEqual(r.returncode, 7, r.stderr)
            self.assertIn("required command not found", r.stderr)
            self.assertEqual(nv.read_bytes()[0x54], 0x00)

            # Missing REBOOT_BIN in recovery mode exits 7
            r = self._run(
                ["--mode", "recovery"],
                {"REBOOT_BIN": str(missing), "ZIZHAN_EFFECTIVE_UID": "0"},
            )
            self.assertEqual(r.returncode, 7, r.stderr)

            # Shell injection / spaces in REBOOT_BIN rejected with exit 2 even in dry-run
            for bad_rb in ("reboot; id", "reboot recovery", "reboot|cat"):
                r = self._run(["--mode", "recovery", "--dry-run"], {"REBOOT_BIN": bad_rb})
                self.assertEqual(r.returncode, 2, f"expected exit 2 for REBOOT_BIN={bad_rb!r}")

            # Read-only nvmem file refused before dd with exit 4
            ro_nv = pathlib.Path(td) / "ro.nvmem"
            ro_nv.write_bytes(bytes(128))
            ro_nv.chmod(stat.S_IRUSR)
            fake = pathlib.Path(td) / "fake-reboot.sh"
            fake.write_text("#!/usr/bin/env sh\nexit 0\n")
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            try:
                r = self._run(
                    ["--mode", "sdam"],
                    {"SDAM_NVMEM_PATH": str(ro_nv), "REBOOT_BIN": str(fake), "ZIZHAN_EFFECTIVE_UID": "0"},
                )
                self.assertEqual(r.returncode, 4, r.stderr)
                self.assertIn("cannot write", r.stderr)
            finally:
                ro_nv.chmod(stat.S_IRUSR | stat.S_IWUSR)


if __name__ == "__main__":
    unittest.main()
