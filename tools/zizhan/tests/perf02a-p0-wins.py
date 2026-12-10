#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Standalone host ASan/UBSan regression suite for PERF-02A (P0-1 .. P0-6)."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def find_cc() -> str:
    env_cc = os.environ.get("CC")
    if env_cc:
        return env_cc
    for cand in ("cc", "clang", "gcc"):
        if shutil.which(cand):
            return cand
    raise RuntimeError("No C compiler found")


def extract_file_patch(patch_text: str, rel_path: str) -> str:
    chunks = []
    lines = patch_text.splitlines(keepends=True)
    i = 0
    target_b = f"+++ b/{rel_path}\n"
    while i < len(lines):
        if lines[i].startswith("--- ") and i + 1 < len(lines) and lines[i + 1] == target_b:
            start = i
            if start > 0 and lines[start - 1].startswith("index "):
                start -= 1
            if start > 0 and lines[start - 1].startswith("new file mode "):
                start -= 1
            if start > 0 and lines[start - 1].startswith("diff --git "):
                start -= 1
            i += 2
            while i < len(lines) and not lines[i].startswith("diff --git ") and not (
                lines[i].startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ ")
            ):
                i += 1
            chunks.append("".join(lines[start:i]))
        else:
            i += 1
    assert chunks, f"{rel_path} not found in patch"
    return "".join(chunks)


def check_source_invariants() -> None:
    ath11k = (ROOT / "drivers/PongWifi/ath11k/PongAth11k.c").read_text(encoding="utf-8")
    assert "lx_irq_raise_all();" not in ath11k, "PongAth11k.c must not unconditionally call lx_irq_raise_all()"
    assert "lx_pump();" in ath11k

    pub = (ROOT / "drivers/PongAdreno/submit/NativeAdrenoPublish.cpp").read_text(encoding="utf-8")
    assert "gActiveMailboxMaps" in pub and "pong_gpu_mailbox_eager" in pub
    assert ".detach()" not in pub

    cp = (ROOT / "drivers/PongAdreno/PongAdrenoCp.cpp").read_text(encoding="utf-8")
    scanout = (ROOT / "drivers/PongAdreno/PongAdrenoScanout.cpp").read_text(encoding="utf-8")
    assert "pong_adreno_wait_fence_kern" in cp and "pong_adreno_wait_fence_kern" in scanout
    assert "zcWaitDbLatched" in scanout and "pong_zc_spin" in scanout
    assert ".detach()" not in cp and ".detach()" not in scanout

    ufs = (ROOT / "drivers/NativeUfs/PongUfsTransport.cpp").read_text(encoding="utf-8")
    assert "ufsWindowApfsReady" in ufs and "ufsClassHasApfs" in ufs and "pong_ufs_settle_ms" in ufs
    assert "strstr(" not in ufs
    assert "if (i) IOSleep(1500);" not in ufs
    assert ".detach()" not in ufs

    bt = (ROOT / "userland/bt_compat18.c").read_text(encoding="utf-8")
    assert 'bt_has_bootarg_flag(args, "zizhan_bt_oilog=1")' in bt
    assert 'strstr(args, "zizhan_bt_oilog=0") == NULL' not in bt

    series = (ROOT / "patches/xnu-ipados18/series").read_text(encoding="utf-8").splitlines()
    assert "0051-zizhan-ramoops-linebuf.patch" in series


def main() -> None:
    check_source_invariants()
    rel = "osfmk/arm64/pong_ramoops_console.h"
    p0001 = (ROOT / "patches/xnu-ipados18/0001-pong-darwin24.patch").read_text(encoding="utf-8")
    p0049 = (ROOT / "patches/xnu-ipados18/0049-zizhan-live-debug-bridge.patch").read_text(encoding="utf-8")
    p0051 = (ROOT / "patches/xnu-ipados18/0051-zizhan-ramoops-linebuf.patch").read_text(encoding="utf-8")
    p0056 = (ROOT / "patches/xnu-ipados18/0056-zizhan-ramoops-spam-throttle.patch").read_text(encoding="utf-8")
    assert "CleanPoC_DcacheRegion_Force" not in p0051.split("+++ b/osfmk/arm64/pong_ramoops_console.h")[1].split("diff --git")[0] or (
        "\n-\tCleanPoC_DcacheRegion_Force" in p0051
    )

    cc = find_cc()
    with tempfile.TemporaryDirectory(prefix="zizhan-perf02a-") as td:
        td_p = Path(td)
        for idx, sub in enumerate((
            extract_file_patch(p0001, rel),
            extract_file_patch(p0049, rel),
            extract_file_patch(p0051, rel),
            extract_file_patch(p0056, rel),
        )):
            pf = td_p / f"step_{idx}.patch"
            pf.write_text(sub, encoding="utf-8")
            subprocess.run(["patch", "-s", "--forward", "-p1", "-d", str(td_p), "-i", str(pf)],
                           check=True, timeout=15)

        reconstructed = (td_p / rel).read_text(encoding="utf-8")
        assert "CleanPoC_DcacheRegion_Force(" not in reconstructed
        assert "pong_ramoops_console_sync_panic" in reconstructed

        binary = td_p / "perf02a-p0-wins"
        subprocess.run([
            cc, "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
            f"-I{td_p / 'osfmk/arm64'}",
            f"-I{ROOT / 'drivers/PongWifi'}",
            f"-I{ROOT / 'drivers/PongAdreno'}",
            f"-I{ROOT / 'drivers/ArmDTPlatform'}",
            str(ROOT / "tools/zizhan/tests/perf02a-p0-wins.c"),
            "-o", str(binary),
        ], check=True, timeout=30)
        subprocess.run(
            [str(binary)],
            env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0"),
            check=True,
            timeout=20,
        )

        # On macOS with iPhoneOS SDK, also compile real ARM64 -mkernel paths + bt_compat18.c with -Werror
        if os.uname().sysname == "Darwin" and shutil.which("xcrun"):
            sdk_r = subprocess.run(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"],
                                   capture_output=True, text=True, timeout=10)
            if sdk_r.returncode == 0:
                ios_sdk = sdk_r.stdout.strip()
                # Mock minimal XNU stub headers so real ARM64 (!PONG_RAMOOPS_HOST_TEST) inline asm & prototypes compile
                for stub_rel, stub_txt in (
                    ("arm/caches_internal.h", "/* stub */\n"),
                    ("machine/machine_routines.h",
                     "#include <stdint.h>\ntypedef uintptr_t vm_offset_t;\n"
                     "extern vm_offset_t ml_io_map_wcomb(uint64_t, uint64_t);\n"),
                    ("pexpert/pexpert.h",
                     "extern int PE_parse_boot_argn(const char *, void *, int);\n"),
                ):
                    sp = td_p / "xnu_stubs" / stub_rel
                    sp.parent.mkdir(parents=True, exist_ok=True)
                    sp.write_text(stub_txt, encoding="utf-8")
                arm_tu = td_p / "mkernel_ramoops_tu.c"
                arm_tu.write_text(
                    "#include <stddef.h>\n#include <stdint.h>\n#include \"pong_ramoops_console.h\"\n",
                    encoding="utf-8",
                )
                subprocess.run([
                    "xcrun", "--sdk", "iphoneos", "clang",
                    "-target", "arm64-apple-ios18.0", "-isysroot", ios_sdk,
                    "-mkernel", "-ffreestanding", "-fno-builtin", "-mgeneral-regs-only",
                    "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Wmissing-prototypes", "-Werror",
                    f"-I{td_p / 'xnu_stubs'}", f"-I{td_p / 'osfmk/arm64'}",
                    "-c", str(arm_tu), "-o", str(td_p / "mkernel_ramoops_tu.o"),
                ], check=True, timeout=20)

                cpp_tu = td_p / "mkernel_headers_tu.cpp"
                cpp_tu.write_text(
                    "#define ZIZHAN_THERMAL_HOST_TEST 1\n"
                    "#include \"PongWifiMsi.h\"\n"
                    "#include \"ZizhanGpuDcvs.h\"\n"
                    "#include \"ZizhanThermalService.h\"\n",
                    encoding="utf-8",
                )
                subprocess.run([
                    "xcrun", "--sdk", "iphoneos", "clang++",
                    "-target", "arm64-apple-ios18.0", "-isysroot", ios_sdk,
                    "-mkernel", "-ffreestanding", "-fno-builtin", "-fno-exceptions", "-fno-rtti",
                    "-mgeneral-regs-only", "-std=gnu++17", "-O2", "-Wall", "-Wextra", "-Werror",
                    f"-I{ROOT / 'drivers/PongWifi'}",
                    f"-I{ROOT / 'drivers/PongAdreno'}",
                    f"-I{ROOT / 'drivers/ArmDTPlatform'}",
                    "-c", str(cpp_tu), "-o", str(td_p / "mkernel_headers_tu.o"),
                ], check=True, timeout=20)

                subprocess.run([
                    "xcrun", "--sdk", "iphoneos", "clang",
                    "-target", "arm64-apple-ios18.0", "-isysroot", ios_sdk,
                    "-Os", "-dynamiclib", "-Wall", "-Wextra", "-Werror",
                    "-Wl,-no_fixup_chains", "-Wl,-undefined,dynamic_lookup",
                    "-framework", "CoreFoundation",
                    str(ROOT / "userland/bt_compat18.c"),
                    "-o", str(td_p / "bt.dylib"),
                ], check=True, timeout=20)


if __name__ == "__main__":
    main()
