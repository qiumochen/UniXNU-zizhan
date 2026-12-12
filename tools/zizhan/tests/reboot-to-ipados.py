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


if __name__ == "__main__":
    unittest.main()
