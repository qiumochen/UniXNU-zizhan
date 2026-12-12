#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DU-373: Host CoreFoundation ASan/UBSan test for userland/zizhan-keychain18.h."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def main() -> None:
    hdr = (ROOT / "userland/zizhan-keychain18.h").read_text(encoding="utf-8")
    ui = (ROOT / "userland/ui_compat18.c").read_text(encoding="utf-8")
    assert '#include "zizhan-keychain18.h"' in ui
    for sym in (
        "zizhan_kc_item_key",
        "zizhan_kc_is_plist_safe",
        "zizhan_kc_strip_non_plist",
        "zizhan_kc_format_copy_result",
        "m_LimitAll",
    ):
        assert sym in hdr, f"missing {sym} in zizhan-keychain18.h"

    if sys.platform != "darwin":
        print("PASS zizhan-keychain18 (non-darwin static contract check)")
        return

    cc = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc")
    if not cc:
        raise SystemExit("no C compiler available")
    src = Path(__file__).resolve().with_name("zizhan-keychain18.c")
    with tempfile.TemporaryDirectory(prefix="zizhan-kc18-") as td:
        exe = Path(td) / "zizhan-keychain18"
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
                "-framework",
                "CoreFoundation",
                "-o",
                str(exe),
            ],
            check=True,
            timeout=30,
        )
        out = subprocess.check_output([str(exe)], text=True, timeout=15)
        assert "PASS zizhan-keychain18" in out, out
        print(out.strip())


if __name__ == "__main__":
    main()
