#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DAILY-02 (D2-02): Host unit tests for wifi-service18/sleepd 16 MiB Jetsam overrides,
refresh_jobs preservation of org.unixnu.zizhan.*, and SNIPPET_*_AUTORUN=0 cleanup."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "userland"))
import service_policy18 as policy  # noqa: E402
import wifi_service_stage as ws  # noqa: E402

_spec = importlib.util.spec_from_file_location("userland18", ROOT / "userland/build-ipados18.py")
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)


def _write_bplist(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps(obj, fmt=plistlib.FMT_BINARY))


def _make_jetsam_plist_dict() -> dict:
    return {
        "Version4": {
            "Daemon": {
                "Override": {
                    "Global": {
                        "ActiveSoftMemoryLimit": 6,
                        "InactiveHardMemoryLimit": 6,
                    }
                }
            }
        }
    }


class JetsamStagePolicyTests(unittest.TestCase):
    def test_wifi_service_keepalive_and_dual_layer_16mib_jetsam(self):
        with tempfile.TemporaryDirectory(prefix="zizhan-jetsam-wifi-") as td:
            base = Path(td)
            root = base / "os-root"
            stock = base / "stock"
            fake_bin = base / "wifi-service18"
            fake_bin.write_bytes(b"fixture-wifi-service18")

            _write_bplist(
                stock / ws.NAMER_INFO,
                {"CFBundleIdentifier": "com.apple.SystemConfiguration.InterfaceNamer"},
            )
            wifid_rel = "/System/Library/LaunchDaemons/com.apple.wifid.plist"
            wifid_job = {"Label": "com.apple.wifid", "MachServices": {"com.apple.wifi-xpc": True}}
            _write_bplist(root / wifid_rel.lstrip("/"), wifid_job)
            _write_bplist(root / ws.CACHE, {"VersionNumber": 7, "LaunchDaemons": {wifid_rel: wifid_job}})
            _write_bplist(root / "System/Library/CoreServices/SystemVersion.plist", {"ProductBuildVersion": "22H374"})
            for board in ("J171", "J172"):
                _write_bplist(
                    root / f"System/Library/LaunchDaemons/com.apple.jetsamproperties.{board}.plist",
                    _make_jetsam_plist_dict(),
                )

            ws.stage_service(root, fake_bin, stock)

            job = plistlib.loads((root / ws.DAEMON).read_bytes())
            cache = plistlib.loads((root / ws.CACHE).read_bytes())
            self.assertEqual(job, cache["LaunchDaemons"]["/" + ws.DAEMON])
            self.assertEqual(job["KeepAlive"], {"SuccessfulExit": False})
            self.assertEqual(job["ThrottleInterval"], 5)
            self.assertEqual(job["POSIXSpawnType"], "Interactive")
            self.assertEqual(
                job["JetsamProperties"],
                {"JetsamMemoryLimit": 16384, "JetsamPriority": 18},
            )

            for board in ("J171", "J172"):
                jp = plistlib.loads(
                    (root / f"System/Library/LaunchDaemons/com.apple.jetsamproperties.{board}.plist").read_bytes()
                )
                ov = jp["Version4"]["Daemon"]["Override"]
                self.assertEqual(ov["Global"]["InactiveHardMemoryLimit"], 6)
                self.assertEqual(
                    ov[ws.LABEL],
                    {"ActiveSoftMemoryLimit": 16, "InactiveHardMemoryLimit": 16, "JetsamPriority": 140},
                )

    def test_refresh_jobs_preserves_zizhan_daemons_and_sleepd_jetsam(self):
        with tempfile.TemporaryDirectory(prefix="zizhan-refresh-jobs-") as td:
            base = Path(td)
            source = base / "source"
            _write_bplist(source / ws.CACHE, {"VersionNumber": 7, "LaunchDaemons": {}})
            _write_bplist(
                source / "System/Library/LaunchDaemons/com.apple.wifid.plist",
                {"Label": "com.apple.wifid", "Program": "/usr/sbin/wifid", "MachServices": {"com.apple.wifi-xpc": True}},
            )
            (source / "usr/sbin").mkdir(parents=True)
            (source / "usr/sbin/wifid").write_bytes(b"stock-wifid")
            _write_bplist(
                source / "System/Library/LaunchDaemons/com.apple.jetsamproperties.J171.plist",
                _make_jetsam_plist_dict(),
            )

            out = base / "out"
            out.mkdir()
            build.jobs(source, source, out / "overlay", out, service_policy=policy.resolve(None, build.EXCLUDED18))

            # Verify overlay jetsamproperties automatically includes com.apple.sleepd & wifi-service 16 MiB overrides
            overlay_jp = plistlib.loads(
                (out / "overlay/System/Library/LaunchDaemons/com.apple.jetsamproperties.J171.plist").read_bytes()
            )
            ov0 = overlay_jp["Version4"]["Daemon"]["Override"]
            self.assertEqual(ov0["com.apple.sleepd"]["InactiveHardMemoryLimit"], 16)
            self.assertEqual(ov0[ws.LABEL]["InactiveHardMemoryLimit"], 16)

            # Simulate mounted target OS that already had wifi-service18 + custom zizhan daemon staged via os-trial-edit
            mounted = base / "mounted"
            _write_bplist(mounted / "System/Library/CoreServices/SystemVersion.plist", {"ProductBuildVersion": "22H374"})
            _write_bplist(
                mounted / "System/Library/LaunchDaemons/com.apple.wifid.plist",
                {"Label": "com.apple.wifid", "Program": "/usr/sbin/wifid", "MachServices": {"com.apple.wifi-xpc": True}},
            )
            _write_bplist(
                mounted / ws.CACHE,
                {
                    "VersionNumber": 7,
                    "LaunchDaemons": {
                        "/System/Library/LaunchDaemons/com.apple.wifid.plist": {
                            "Label": "com.apple.wifid",
                            "Program": "/usr/sbin/wifid",
                            "MachServices": {"com.apple.wifi-xpc": True},
                        }
                    },
                },
            )
            _write_bplist(
                mounted / "System/Library/LaunchDaemons/com.apple.jetsamproperties.J171.plist",
                _make_jetsam_plist_dict(),
            )
            _write_bplist(
                base / "stock" / ws.NAMER_INFO,
                {"CFBundleIdentifier": "com.apple.SystemConfiguration.InterfaceNamer"},
            )
            fake_bin = base / "wifi-bin"
            fake_bin.write_bytes(b"wifi-bin")
            ws.stage_service(mounted, fake_bin, base / "stock")

            # Run refresh_jobs's directory sync (set_root_owner=False for unprivileged host test)
            build.sync_refreshed_launchdaemons(
                mounted / "System/Library/LaunchDaemons",
                mounted / ws.CACHE,
                out / "overlay/System/Library/LaunchDaemons",
                out / "overlay" / ws.CACHE,
                set_root_owner=False,
            )

            # Assert org.unixnu.zizhan.wifi-service survived both on-disk and in launchd cache + jetsam override!
            self.assertTrue((mounted / ws.DAEMON).is_file())
            refreshed_cache = plistlib.loads((mounted / ws.CACHE).read_bytes())
            self.assertIn("/" + ws.DAEMON, refreshed_cache["LaunchDaemons"])
            wifid_after = refreshed_cache["LaunchDaemons"]["/System/Library/LaunchDaemons/com.apple.wifid.plist"]
            self.assertTrue(wifid_after["MachServices"]["com.apple.wifi.manager"]["HideUntilCheckIn"])
            jp_after = plistlib.loads(
                (mounted / "System/Library/LaunchDaemons/com.apple.jetsamproperties.J171.plist").read_bytes()
            )
            ov_after = jp_after["Version4"]["Daemon"]["Override"]
            self.assertEqual(ov_after[ws.LABEL]["InactiveHardMemoryLimit"], 16)
            self.assertEqual(ov_after["com.apple.sleepd"]["InactiveHardMemoryLimit"], 16)

    def test_snippet_autorun_toggle_idempotent_cleanup(self):
        with tempfile.TemporaryDirectory(prefix="zizhan-autorun-clean-") as td:
            mount = Path(td) / "mnt"
            (mount / "pong").mkdir(parents=True)
            _write_bplist(mount / ws.CACHE, {"VersionNumber": 7, "LaunchDaemons": {}})
            _write_bplist(
                mount / "System/Library/LaunchDaemons/com.apple.jetsamproperties.J171.plist",
                _make_jetsam_plist_dict(),
            )
            ws.stage_jetsam_override(mount, ws.LABEL, ws.WIFI_SERVICE_JETSAM_OVERRIDE)

            for script_name, env_key, label, limit_mb in (
                ("vpu-bench-stage.sh", "SNIPPET_VPU_AUTORUN", "org.unixnu.zizhan.vpu-bench18", 64),
                ("vt-bench-stage.sh", "SNIPPET_VT_AUTORUN", "org.unixnu.zizhan.vt-bench18", 256),
            ):
                script = ROOT / "tools/zizhan/mac/os-snippets" / script_name
                rel_plist = f"/System/Library/LaunchDaemons/{label}.plist"

                # 1. AUTORUN=1 stages plist, cache entry, and Jetsam override
                subprocess.run(
                    ["bash", str(script)],
                    env=dict(os.environ, M=str(mount), SNIPPET_SKIP_COMPILE="1", **{env_key: "1"}),
                    check=True,
                )
                self.assertTrue((mount / rel_plist.lstrip("/")).is_file())
                cache1 = plistlib.loads((mount / ws.CACHE).read_bytes())
                self.assertIn(rel_plist, cache1["LaunchDaemons"])
                jp1 = plistlib.loads(
                    (mount / "System/Library/LaunchDaemons/com.apple.jetsamproperties.J171.plist").read_bytes()
                )
                self.assertEqual(jp1["Version4"]["Daemon"]["Override"][label]["InactiveHardMemoryLimit"], limit_mb)

                # 2. Re-running with AUTORUN=0 cleanly removes stale plist, cache entry, and Jetsam override
                subprocess.run(
                    ["bash", str(script)],
                    env=dict(os.environ, M=str(mount), SNIPPET_SKIP_COMPILE="1", **{env_key: "0"}),
                    check=True,
                )
                self.assertFalse((mount / rel_plist.lstrip("/")).exists())
                cache0 = plistlib.loads((mount / ws.CACHE).read_bytes())
                self.assertNotIn(rel_plist, cache0["LaunchDaemons"])
                jp0 = plistlib.loads(
                    (mount / "System/Library/LaunchDaemons/com.apple.jetsamproperties.J171.plist").read_bytes()
                )
                self.assertNotIn(label, jp0["Version4"]["Daemon"]["Override"])
                # Unrelated wifi-service override remains untouched
                self.assertEqual(jp0["Version4"]["Daemon"]["Override"][ws.LABEL]["InactiveHardMemoryLimit"], 16)

    def test_arm64_ios18_compile_and_memorystatus_entitlement_macos(self):
        if sys.platform != "darwin" or not shutil.which("xcrun"):
            return
        dev = subprocess.check_output(["xcode-select", "-p"], text=True).strip()
        with tempfile.TemporaryDirectory(prefix="zizhan-jetsam-ent-") as td:
            out = Path(td)
            wifi_bin = out / "wifi-service18"
            ws.compile_service(wifi_bin, dev)
            ent_raw = subprocess.check_output(
                ["codesign", "-d", "--entitlements", ":-", str(wifi_bin)],
                stderr=subprocess.DEVNULL,
            )
            ent = plistlib.loads(ent_raw)
            self.assertIs(ent.get("com.apple.private.memorystatus"), True)

            sleep_bin = build.compile_sleep(out, dev)
            sleep_ent_raw = subprocess.check_output(
                ["codesign", "-d", "--entitlements", ":-", str(sleep_bin)],
                stderr=subprocess.DEVNULL,
            )
            sleep_ent = plistlib.loads(sleep_ent_raw)
            self.assertIs(sleep_ent.get("com.apple.private.memorystatus"), True)
            sleep_job = plistlib.loads((out / "com.apple.sleepd.plist").read_bytes())
            self.assertEqual(sleep_job["KeepAlive"], {"SuccessfulExit": False})
            self.assertEqual(sleep_job["JetsamProperties"]["JetsamMemoryLimit"], 16384)


if __name__ == "__main__":
    unittest.main()
