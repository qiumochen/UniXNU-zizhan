#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""zizhan F-03b: zizhan_webkit_gpu_inject=0 keeps the UI library out of com.apple.WebKit.GPU.

Static wiring of userland/init.c (the filtered list is what reaches kern.exec_inject) and of the
ui_compat18.c guard, then userland/zizhan-inject18.h under ASan/UBSan with the list init is built with.
ZIZHAN_HOST_NO_CC=1 skips only the compile step on a host without a C compiler; CI always compiles."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def section(text: str, start: str, end: str) -> str:
    a = text.index(start)
    return text[a:text.index(end, a)]


def built_list() -> str:
    build = (ROOT / "userland/build-ipados18.py").read_text(encoding="utf-8")
    extra = re.search(r'-DPONG_UI_EXTRA_PROCESSES=" ([^"]*)"', build).group(1)
    init = (ROOT / "userland/init.c").read_text(encoding="utf-8")
    base = re.search(r'PONG_UI_LIBRARY_PATH " ([^"]*)" PONG_UI_EXTRA_PROCESSES', init).group(1)
    path = re.search(r"'-DPONG_UI_LIBRARY_PATH=\"([^\"]+)\"'", build).group(1)
    return f"{path} {base} {extra}"


def check_static() -> None:
    init = (ROOT / "userland/init.c").read_text(encoding="utf-8")
    assert '#include "zizhan-inject18.h"' in init
    rb = section(init, "read_bootargs(char *buf, size_t cap)", "\nstatic int\ncopy_new(")
    assert rb.index('sysctlbyname("kern.zizhan_bootargs"') < rb.index('sysctlbyname("kern.bootargs"'), (
        "read_bootargs() must try kern.zizhan_bootargs before kern.bootargs"
    )
    conf = section(init, "configure_ui_library(void)", "\nint\nmain(")
    order = [conf.index(x) for x in ("read_bootargs(args, sizeof(args))",
                                     "zizhan_inject_filter(args, base, list, sizeof(list))",
                                     'sysctlbyname("kern.exec_inject",NULL,NULL,(void *)conf,strlen(conf)+1)')]
    assert order == sorted(order), ("boot-args read like ui_compat18.c boot_option() (kern.zizhan_bootargs, then "
                                    "kern.bootargs), list filtered, then the filtered list handed to the kernel")
    assert "conf = base;" in conf, "a filter failure falls back to the built list"
    ui = (ROOT / "userland/ui_compat18.c").read_text(encoding="utf-8")
    gpu = section(ui, "if(zizhan_audio_is_media_route_daemon(name)) {", "if(!strcmp(name,\"weatherd\"))")
    assert gpu.index('boot_option("zizhan_webkit_gpu_inject=0")') < gpu.index("zizhan_audio_session_policy(false)")
    # DU-777: XNU 0047 allowlists Maps so NBRenderEncoder setDepthClipMode: guard activates cleanly.
    p0047 = (ROOT / "patches/xnu-ipados18/0047-zizhan-app-inject-and-cam-sysctl.patch").read_text(encoding="utf-8")
    assert 'strncmp(name, "Maps", 4) == 0' in p0047


def compile_and_run() -> None:
    cc = os.environ.get("CC") or shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not cc:
        if os.environ.get("ZIZHAN_HOST_NO_CC") == "1":
            print("zizhan-inject18.py: static checks PASS; compile SKIP (ZIZHAN_HOST_NO_CC=1)")
            return
        raise SystemExit("no C compiler available")
    with tempfile.TemporaryDirectory(prefix="zizhan-inject18-") as td:
        exe = Path(td) / "inject18"
        subprocess.run([cc, "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror", "-Werror=misleading-indentation",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        "-I" + str(ROOT / "userland"),
                        str(ROOT / "tools/zizhan/tests/zizhan-inject18.c"), "-o", str(exe)],
                       check=True, timeout=60)
        subprocess.run([str(exe), built_list()], check=True, timeout=30)


def main() -> None:
    check_static()
    compile_and_run()
    print("zizhan-inject18.py: PASS")


if __name__ == "__main__":
    main()
