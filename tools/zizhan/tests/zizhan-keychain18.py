#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DU-373 / UAT-45: Host ASan/UBSan + TSan test for userland/zizhan-keychain18.h."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def _run_build(cc: str, src: Path, exe: Path, san_flags: list[str], darwin: bool) -> str:
    cmd = [
        cc,
        "-std=c11",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-Werror=misleading-indentation",
        *san_flags,
        "-fno-sanitize-recover=all",
        "-pthread",
        str(src),
    ]
    if darwin:
        cmd.extend(["-framework", "CoreFoundation"])
    cmd.extend(["-o", str(exe)])
    subprocess.run(cmd, check=True, timeout=60)
    env = dict(os.environ)
    env.setdefault("ASAN_OPTIONS", "detect_leaks=0")
    out = subprocess.check_output([str(exe)], text=True, env=env, timeout=120)
    assert "PASS zizhan-keychain18" in out, out
    return out.strip()


def main() -> None:
    hdr = (ROOT / "userland/zizhan-keychain18.h").read_text(encoding="utf-8")
    ui = (ROOT / "userland/ui_compat18.c").read_text(encoding="utf-8")
    assert '#include "zizhan-keychain18.h"' in ui
    for sym in (
        "zizhan_kc_item_key",
        "zizhan_kc_parse_persistent_ref",
        "zizhan_kc_plist_bytes_sane",
        "zizhan_kc_is_plist_safe",
        "zizhan_kc_strip_non_plist",
        "zizhan_kc_format_copy_result",
        "zizhan_kc_load_file_at_path",
        "ZizhanKcStore",
        "m_LimitAll",
    ):
        assert sym in hdr, f"missing {sym} in zizhan-keychain18.h"

    cc = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
    if not cc:
        if sys.platform != "darwin":
            print("PASS zizhan-keychain18 (non-darwin static contract check)")
            return
        raise SystemExit("no C compiler available")

    src = Path(__file__).resolve().with_name("zizhan-keychain18.c")
    darwin = (sys.platform == "darwin")
    with tempfile.TemporaryDirectory(prefix="zizhan-kc18-") as td:
        td_path = Path(td)
        out_asan = _run_build(cc, src, td_path / "zizhan-keychain18-asan", ["-fsanitize=address,undefined"], darwin)
        print(f"[ASan+UBSan] {out_asan}")
        if darwin:
            out_tsan = _run_build(cc, src, td_path / "zizhan-keychain18-tsan", ["-fsanitize=thread"], darwin)
            print(f"[TSan]       {out_tsan}")


if __name__ == "__main__":
    main()
