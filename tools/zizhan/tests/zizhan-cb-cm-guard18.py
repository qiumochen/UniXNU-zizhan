#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host regression test for 22H374 CoreBrightness CBSliderCommitTelemetry & CoreMotion guards."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def section(text: str, start: str, end: str) -> str:
    a = text.index(start)
    return text[a:text.index(end, a)]


def check_wiring() -> None:
    ui = read("userland/ui_compat18.c")
    assert '#include "zizhan-cb-cm-guard18.h"' in ui
    comp = section(ui, "static void compositor_image(", "if((!software_composition")
    assert "cb_slider_telemetry_policy();" in comp
    assert "coremotion18_image(header,slide);" in comp

    cb = section(ui, "static bool cb_telemetry_props_unsafe(id self)", "typedef void (*zizhan_cm_send_config_fn)(void *);")
    assert 'CFSTR("DisplayBrightness")' in cb
    assert 'CFSTR("RLuxStats")' in cb
    assert 'sel_registerName("release")' in cb
    assert 'boot_option("zizhan_cb_telemetry_guard=0")' in cb
    assert 'objc_lookUpClass("CBSliderCommitTelemetry")' in cb
    assert '"_displayContainer"' in cb

    cm = section(ui, "typedef void (*zizhan_cm_send_config_fn)(void *);", "/* This build's generated deviceSupportsDynamicIsland")
    assert 'boot_option("zizhan_coremotion_guard=0")' in cm
    assert "ZIZHAN_CM_22H374_UUID" in cm
    assert "ZIZHAN_CM_22H374_SEND_CONFIG_OFF" in cm
    assert "zizhan_coremotion_code_matches" in cm
    assert "ZIZHAN_LOC_22H374_UUID" in cm
    assert "ZIZHAN_LOC_22H374_SEND_CONFIG_OFF" in cm
    assert "zizhan_locationd_code_matches" in cm
    assert "zizhan_coremotion_should_skip_send_config(" in cm
    assert "install_compositor_code(" in cm
    assert 'boot_option("zizhan_cametal_xr_guard=0")' in cm
    assert "zizhan_cametal_xr_fallback_format(" in cm

    # Enforce braced control statements in newly added code (-Werror=misleading-indentation).
    for block in (cb, cm):
        for line in block.splitlines():
            stripped = line.strip()
            if re.match(r"^(if|for|while)\s*\(.*\)\s*[^{;]*;$", stripped) or re.match(r"^(if|for|while)\s*\(.*\)\s*$", stripped):
                raise AssertionError("brace-less control statement: " + stripped)

    touch = read("userland/touch.c")
    assert '#include "zizhan-cb-cm-guard18.h"' in touch
    assert "tenths < ZIZHAN_TOUCH_OPEN_TENTHS" in touch


def compile_and_run() -> None:
    cc = os.environ.get("CC") or shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not cc:
        if os.environ.get("ZIZHAN_HOST_NO_CC") == "1":
            print("zizhan-cb-cm-guard18.py: static checks PASS; compile SKIP (ZIZHAN_HOST_NO_CC=1)")
            return
        raise SystemExit("no C compiler available")
    with tempfile.TemporaryDirectory(prefix="zizhan-cb-cm-guard18-") as td:
        exe = Path(td) / "cb-cm-guard18"
        subprocess.run([cc, "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror", "-Werror=misleading-indentation",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        "-I" + str(ROOT / "userland"),
                        str(ROOT / "tools/zizhan/tests/zizhan-cb-cm-guard18.c"), "-o", str(exe)],
                       check=True, timeout=60)
        subprocess.run([str(exe)], check=True, timeout=30)


def main() -> None:
    check_wiring()
    compile_and_run()
    print("zizhan-cb-cm-guard18.py: PASS")


if __name__ == "__main__":
    main()
