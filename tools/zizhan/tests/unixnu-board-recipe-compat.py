#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline compatibility tests for UniXNU format-2 board.toml, scripts/package.sh,
and Darwin24 ci_boot_ufs.sh packaging contracts (UAT-65).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import py_compile
import stat
import subprocess
import sys
import tempfile
import unittest

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore[no-redef]

REPO = Path(__file__).resolve().parents[3]


def _load_toml(path: Path) -> dict:
    with path.open("rb") as fh:
        return tomllib.load(fh)


class UnixnuBoardRecipeCompatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.board = _load_toml(REPO / "board.toml")
        cls.porting = _load_toml(REPO / "porting.toml")
        cls.feeds = _load_toml(REPO / "feeds.toml")
        cls.lock = _load_toml(REPO / "unixnu.lock")
        cls.components = _load_toml(REPO / "migration/format2/components.toml")

    def test_board_format2_identity_matches_porting(self) -> None:
        self.assertEqual(self.board.get("schema_version"), 2)
        b = self.board["board"]
        dev = self.porting["device"]
        self.assertEqual(b["name"], "zizhan")
        self.assertEqual(b["soc"], "SM8475")
        self.assertEqual(b["soc_source"], "sm8475")
        self.assertEqual(b["os_profile"], "ipados-18.7.10-22H374")
        self.assertEqual(b["kit"], "pong")
        self.assertEqual(b["name"], dev["name"])
        self.assertEqual(b["soc"], dev["soc"])
        self.assertEqual(b["os_profile"], dev["os_profile"])

        ipsw = self.board["ipsw"]
        self.assertEqual(ipsw["version"], "18.7.10")
        self.assertEqual(ipsw["build"], "22H374")
        self.assertEqual(ipsw["product"], "iPad7,11")
        self.assertEqual(ipsw["device_class"], "j171ap")
        for required_asset in ("KernelCache", "DeviceTree", "StaticTrustCache", "OS"):
            self.assertIn(required_asset, ipsw["fetch"])

    def test_components_and_device_tree_paths(self) -> None:
        self.assertIn("PongPlatform24", self.board["components"]["include"])
        comp_ids = {c["id"]: c for c in self.components.get("component", [])}
        self.assertIn("PongPlatform24", comp_ids)
        self.assertIn(self.board["board"]["os_profile"], comp_ids["PongPlatform24"]["os_abi"])

        dt_src = self.board["device_tree"]["source"]
        self.assertTrue(dt_src.startswith("device:"))
        dts_path = REPO / dt_src.split(":", 1)[1]
        self.assertTrue(dts_path.is_file() and dts_path.stat().st_size > 0, f"missing {dts_path}")
        self.assertIn("soc:dts", self.board["device_tree"]["include_dirs"])
        self.assertTrue((REPO / "migration/format2/soc-seed/dts/sm8475.dtsi").is_file())

    def test_kernel_defconfig_fragments_and_patch_series_exist(self) -> None:
        kernel = self.board["kernel"]
        defconfig_name = kernel["defconfig"]
        self.assertEqual(defconfig_name, "zizhan_ipados18_gpu_defconfig")

        defconfig_path = REPO / "configs" / defconfig_name
        self.assertTrue(defconfig_path.is_file(), f"missing {defconfig_path}")
        defconfig_text = defconfig_path.read_text(encoding="utf-8")
        for opt in (
            "CONFIG_XNU_PONG_ADRENO_PLATFORM=y",
            "CONFIG_XNU_PONG_POWER=y",
            "CONFIG_XNU_PONG_WIFI=y",
            "CONFIG_XNU_PONG_BACKLIGHT=y",
        ):
            self.assertIn(opt, defconfig_text)

        # Compatibility symlink for wifi defconfig resolves to canonical GPU defconfig.
        wifi_link = REPO / "configs/zizhan_ipados18_wifi_defconfig"
        self.assertTrue(wifi_link.is_symlink())
        self.assertEqual(wifi_link.resolve(), defconfig_path.resolve())

        os_profile = self.board["board"]["os_profile"]
        os_profile_dir = REPO / "migration/format2/profiles/os" / os_profile
        self.assertTrue((os_profile_dir / "profile.toml").is_file())
        self.assertTrue((REPO / "migration/format2/soc-seed/soc.toml").is_file())

        def resolve_ref(ref: str) -> Path | None:
            scope, rel = ref.split(":", 1)
            if scope == "device":
                return REPO / rel
            if scope == "soc":
                return REPO / "migration/format2/soc-seed" / rel
            if scope == "os":
                return os_profile_dir / rel
            return None  # arch:* lives in external UniXNU checkout

        for item in kernel["config_fragments"] + kernel["patch_series"]:
            resolved = resolve_ref(item)
            if resolved is not None:
                self.assertTrue(resolved.exists(), f"referenced format-2 path missing: {item} -> {resolved}")

        self.assertEqual(self.board["package"]["defconfig"][os_profile], defconfig_name)

    def test_memory_and_board_json_configs_valid(self) -> None:
        for rel in (
            "configs/zizhan-memory-sm8475.json",
            "configs/zizhan-thermal-sm8475.json",
            "configs/zizhan-display-sm8475.json",
            "configs/zizhan-wifi-sm8475.json",
        ):
            p = REPO / rel
            self.assertTrue(p.is_file(), f"missing {rel}")
            data = json.loads(p.read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict)

    def test_pong_build_entries_and_firmware_defines(self) -> None:
        pb = self.board["pong_build"]
        self.assertEqual(pb["cpus"], 8)
        for key in ("entry", "kernel_entry", "boot_entry"):
            script_path = REPO / pb[key]
            self.assertTrue(script_path.is_file(), f"missing pong_build.{key}: {script_path}")
            py_compile.compile(str(script_path), doraise=True)

        fw = self.board["firmware"]
        self.assertEqual(fw["config"], "zizhan")
        self.assertTrue(fw["dsc"].endswith("zizhan.dsc"))
        self.assertEqual(fw["defines"]["BUILDID_STRING"], "UniXNU-Zizhan")
        self.assertEqual(fw["defines"]["PONG_INITRD_DISK_ENABLED"], "1")

    def test_feeds_and_lockfile_darwin24_alignment(self) -> None:
        lock_sources = self.lock["source"]
        feeds_by_name = {s["name"]: s for s in self.feeds["source"]}
        self.assertIn("xnu", feeds_by_name)
        self.assertEqual(feeds_by_name["xnu"]["darwin"], "24.6.0")
        for name, src in feeds_by_name.items():
            self.assertIn(name, lock_sources, f"{name} missing from unixnu.lock")
            self.assertEqual(src["commit"], lock_sources[name]["commit"], f"commit mismatch for {name}")
            if "path" in src:
                self.assertTrue((REPO / src["path"]).exists(), f"missing feed path {src['path']}")

    def test_package_sh_syntax_and_argument_forwarding(self) -> None:
        pkg_sh = REPO / "scripts/package.sh"
        self.assertTrue(pkg_sh.is_file())
        self.assertTrue(bool(pkg_sh.stat().st_mode & stat.S_IXUSR), "scripts/package.sh must be executable")
        subprocess.run(["bash", "-n", str(pkg_sh)], check=True, capture_output=True, text=True, timeout=10)

        # Verify end-to-end relative [package].unixnu resolution and `unixnu release -D <device>` handoff
        # using an isolated temporary workspace with a fake unixnu stub.
        with tempfile.TemporaryDirectory(prefix="zizhan-pkg-compat-") as td:
            root = Path(td)
            fake_unixnu = root / "UniXNU"
            fake_dev = root / "UniXNU-zizhan"
            (fake_unixnu).mkdir()
            (fake_dev / "scripts").mkdir(parents=True)

            stub = fake_unixnu / "unixnu"
            stub.write_text(
                "import json, sys\nprint(json.dumps(sys.argv[1:]))\n",
                encoding="utf-8",
            )
            (fake_dev / "board.toml").write_text((REPO / "board.toml").read_text(encoding="utf-8"), encoding="utf-8")
            dst_pkg = fake_dev / "scripts/package.sh"
            dst_pkg.write_text(pkg_sh.read_text(encoding="utf-8"), encoding="utf-8")
            os.chmod(dst_pkg, 0o755)

            cp = subprocess.run(
                [str(dst_pkg), "--os", "ipados-18.7.10-22H374", "--check"],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            )
            argv = json.loads(cp.stdout.strip())
            self.assertEqual(argv[0], "release")
            self.assertEqual(argv[1], "-D")
            self.assertEqual(Path(argv[2]).resolve(), fake_dev.resolve())
            self.assertEqual(argv[3:], ["--os", "ipados-18.7.10-22H374", "--check"])

    def test_ci_boot_ufs_darwin24_contract_intact(self) -> None:
        ci_boot = REPO / "tools/zizhan/mac/ci_boot_ufs.sh"
        self.assertTrue(ci_boot.is_file())
        subprocess.run(["bash", "-n", str(ci_boot)], check=True, capture_output=True, text=True, timeout=10)
        text = ci_boot.read_text(encoding="utf-8")

        # Profile default aligns with board.toml defconfig prefix (zizhan_ipados18_gpu).
        expected_prof = self.board["kernel"]["defconfig"].removesuffix("_defconfig")
        self.assertIn(f"PROF=${{PROFILE:-{expected_prof}}}", text)
        self.assertIn('CPU_GUARD_ARGS=(check-cpus "${CPUS:-8}")', text)
        self.assertIn("scripts/zizhan_boot_guards.py", text)
        self.assertIn("normalize_memory_profile", text)
        self.assertIn('[ "$LEN" -le 1020 ]', text)


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(UnixnuBoardRecipeCompatTests)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)
    print(f"unixnu-board-recipe-compat: PASS ({result.testsRun} checks)")
