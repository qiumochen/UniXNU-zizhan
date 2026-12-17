#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DAILY-02 (D2-04): Host & ARM64 iOS 18 SDK verification for zizhan-tz-wake18.h and userland/init.c."""
from __future__ import annotations

import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def main() -> None:
    cc = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
    if not cc:
        raise SystemExit("no C compiler available")
    src = Path(__file__).resolve().with_name("tz-wake-sync.c")

    with tempfile.TemporaryDirectory(prefix="zizhan-tz-wake-") as td:
        base = Path(td)
        exe = base / "tz-wake-sync"
        mock_root = base / "root"
        mock_root.mkdir()

        subprocess.run(
            [
                cc,
                "-std=c11",
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-Werror=misleading-indentation",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=all",
                str(src),
                "-o",
                str(exe),
            ],
            check=True,
            timeout=30,
        )
        out = subprocess.check_output([str(exe), str(mock_root)], text=True, timeout=10)
        assert "PASS tz-wake-sync" in out, out

        # Parse the C-emitted binary plist with Python's canonical plistlib to verify byte-exact Apple bplist00!
        mplist = mock_root / "private/var/Managed Preferences/mobile/.GlobalPreferences.plist"
        assert mplist.is_file(), "Managed .GlobalPreferences.plist was not created"
        raw = mplist.read_bytes()
        assert raw[:8] == b"bplist00"
        parsed = plistlib.loads(raw)
        assert parsed == {"AppleTimeZone": "Asia/Shanghai"}, parsed

        link_path = mock_root / "private/var/db/timezone/localtime"
        assert link_path.is_symlink()
        assert os.readlink(link_path) == "/var/db/timezone/zoneinfo/Asia/Shanghai"

        # On macOS with Xcode iOS 18 SDK, cross-compile BOTH freestanding init.c AND SpringBoard ZIZHAN_TZ_WAKE_UI18!
        if sys.platform == "darwin" and shutil.which("xcrun"):
            sdk = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
            init_bin = base / "init-ios18"
            subprocess.run(
                [
                    "xcrun",
                    "--sdk",
                    "iphoneos",
                    "clang",
                    "-target",
                    "arm64-apple-ios18.0",
                    "-isysroot",
                    sdk,
                    "-Os",
                    "-static",
                    "-nostdlib",
                    "-ffreestanding",
                    "-fno-stack-protector",
                    "-fno-stack-check",
                    "-fno-builtin",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-I" + str(ROOT / "userland/libmini"),
                    '-DPONG_SYSTEM_VERSION="18.7.10"',
                    '-DPONG_SYSTEM_BUILD="22H374"',
                    "-DPONG_NATIVE_APFS18=1",
                    '-DPONG_UI_LIBRARY_PATH="/pong/libpong-ui18.dylib"',
                    '-DPONG_UI_EXTRA_PROCESSES=" usermanagerd lsd installd pkd runningboardd PosterBoard Photos MobileSlideShow com.apple.WebKit.GPU mediaplaybackd mediaanalysisd-service mediaanalysisd photoanalysisd Spotlight searchd corespotlightd MediaRemoteUI"',
                    "-Wl,-e,_start",
                    "-Wl,-pagezero_size,0x100000000",
                    "-Wl,-no_fixup_chains",
                    str(ROOT / "userland/libmini/start.S"),
                    str(ROOT / "userland/libmini/mini.c"),
                    str(ROOT / "userland/init.c"),
                    "-o",
                    str(init_bin),
                ],
                check=True,
                timeout=30,
            )

            sb_probe = base / "sb_wake_probe.c"
            sb_probe.write_text(
                '#define ZIZHAN_TZ_WAKE_UI18 1\n'
                '#include "zizhan-tz-wake18.h"\n'
                'void test_entry(void) { zizhan_sb_install_wake_clock_sync(); }\n'
            )
            subprocess.run(
                [
                    "xcrun",
                    "--sdk",
                    "iphoneos",
                    "clang",
                    "-target",
                    "arm64-apple-ios18.0",
                    "-isysroot",
                    sdk,
                    "-Os",
                    "-fblocks",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-I" + str(ROOT / "userland"),
                    "-c",
                    str(sb_probe),
                    "-o",
                    str(base / "sb_wake_probe.o"),
                ],
                check=True,
                timeout=30,
            )

    print(out.strip())


if __name__ == "__main__":
    main()
