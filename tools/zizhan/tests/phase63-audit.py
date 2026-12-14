#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Phase 63 host ASan/UBSan regressions, iOS 18 installer arm64 -Werror syntax checks, and source invariants."""
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
SRC = Path(__file__).resolve().with_suffix(".cpp")


def run_cpp_asan() -> None:
    with tempfile.TemporaryDirectory() as td:
        exe = Path(td) / "phase63-audit"
        subprocess.run(
            [
                "c++", "-std=c++17", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                "-I", str(ROOT / "drivers/PongWifi"),
                "-I", str(ROOT / "drivers/DarwinBoot24/DarwinBootPkg/Driver"),
                "-I", str(ROOT / "userland"),
                str(SRC), "-o", str(exe),
            ],
            check=True,
        )
        subprocess.run([str(exe)], check=True)


def run_pong_autoreset_asan() -> None:
    """Extract and ASan/UBSan-test the exact PongAutoResetWanted() implementation on any host arch."""
    hdr = (ROOT / "drivers/DarwinBoot24/DarwinBootPkg/Driver/PongAutoReset.h").read_text()
    m = re.search(
        r"STATIC\s+BOOLEAN\s+PongAutoResetWanted\s*\([^\)]*\)\s*\{.*?\n\}",
        hdr,
        re.DOTALL,
    )
    assert m, "PongAutoResetWanted() not found in PongAutoReset.h"
    func_src = m.group(0)
    c_src = f"""
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef char CHAR8;
typedef int BOOLEAN;
typedef size_t UINTN;
#define STATIC static
#define CONST const
#define IN
#define TRUE 1
#define FALSE 0
static int CompareMem(const void *a, const void *b, size_t n) {{ return memcmp(a, b, n); }}

{func_src}

int main(void) {{
    assert(PongAutoResetWanted(NULL) == FALSE);
    assert(PongAutoResetWanted("") == FALSE);
    assert(PongAutoResetWanted("no_pong_autoreset=1") == FALSE);
    assert(PongAutoResetWanted("foo=1 no_pong_autoreset=60") == FALSE);
    assert(PongAutoResetWanted("pong_autoreset=1x") == FALSE);
    assert(PongAutoResetWanted("pong_autoreset=") == FALSE);
    assert(PongAutoResetWanted("pong_autoreset=0") == FALSE);
    assert(PongAutoResetWanted("pong_autoreset=000") == FALSE);
    assert(PongAutoResetWanted("pong_autoreset=1") == TRUE);
    assert(PongAutoResetWanted("pong_autoreset=01") == TRUE);
    assert(PongAutoResetWanted("foo=1 pong_autoreset=60 bar=2") == TRUE);
    assert(PongAutoResetWanted("pong_autoreset=60 pong_autoreset=0") == FALSE);
    assert(PongAutoResetWanted("pong_autoreset=0\\tpong_autoreset=45") == TRUE);
    assert(PongAutoResetWanted("pong_autoreset=60 pong_autoreset=bad") == TRUE);
    printf("phase63-audit PongAutoResetWanted ASan/UBSan: PASS\\n");
    return 0;
}}
"""
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "autoreset_test.c"
        exe = Path(td) / "autoreset_test"
        src.write_text(c_src)
        subprocess.run(
            [
                "cc", "-std=c11", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                str(src), "-o", str(exe),
            ],
            check=True,
        )
        subprocess.run([str(exe)], check=True)


def run_app_diag_signal_formatter_asan() -> None:
    """ASan/UBSan-test app_diag_format_fatal() directly from userland/zizhan-app-diagnostic18.h."""
    hdr = (ROOT / "userland/zizhan-app-diagnostic18.h").read_text()
    m = re.search(
        r"/\* Async-signal-safe formatters.*?static size_t app_diag_format_fatal\([^\)]*\)\s*\{.*?\n\}",
        hdr,
        re.DOTALL,
    )
    assert m, "app_diag_format_fatal() not found in zizhan-app-diagnostic18.h"
    c_src = f"""
#include <assert.h>
#include <limits.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

{m.group(0)}

int main(void) {{
    char got[320];
    char want[320];
    size_t n = app_diag_format_fatal(
        got, sizeof got, 11,
        0x1020304050607080ULL, 0xdeadbeefULL, 0x16fdff000ULL,
        0ULL, 1ULL, 0xffffffffffffffffULL, 0xabcdefULL);
    int wn = snprintf(
        want, sizeof want,
        "Zizhan App18 fatal signal=%d pc=%llx lr=%llx sp=%llx x0=%llx x1=%llx x2=%llx x3=%llx\\n",
        11, 0x1020304050607080ULL, 0xdeadbeefULL, 0x16fdff000ULL,
        0ULL, 1ULL, 0xffffffffffffffffULL, 0xabcdefULL);
    assert((int)n == wn);
    assert(strcmp(got, want) == 0);

    // Negative / INT_MIN formatting must not UB
    n = app_diag_format_fatal(got, sizeof got, INT_MIN, 0, 0, 0, 0, 0, 0, 0);
    wn = snprintf(want, sizeof want,
        "Zizhan App18 fatal signal=%d pc=%llx lr=%llx sp=%llx x0=%llx x1=%llx x2=%llx x3=%llx\\n",
        INT_MIN, 0ULL, 0ULL, 0ULL, 0ULL, 0ULL, 0ULL, 0ULL);
    assert((int)n == wn);
    assert(strcmp(got, want) == 0);

    // Tiny buffer truncation must stay NUL-terminated without overflow
    char tiny[24];
    memset(tiny, 'X', sizeof tiny);
    n = app_diag_format_fatal(tiny, sizeof tiny, 6, 1, 2, 3, 4, 5, 6, 7);
    assert(n == sizeof tiny - 1);
    assert(tiny[sizeof tiny - 1] == '\\0');
    assert(strncmp(tiny, "Zizhan App18 fatal sign", sizeof tiny - 1) == 0);

    assert(app_diag_format_fatal(NULL, 10, 11, 0, 0, 0, 0, 0, 0, 0) == 0);
    assert(app_diag_format_fatal(tiny, 0, 11, 0, 0, 0, 0, 0, 0, 0) == 0);
    printf("phase63-audit app_diag_format_fatal ASan/UBSan: PASS\\n");
    return 0;
}}
"""
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "diag_test.c"
        exe = Path(td) / "diag_test"
        src.write_text(c_src)
        subprocess.run(
            [
                "cc", "-std=c11", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                str(src), "-o", str(exe),
            ],
            check=True,
        )
        subprocess.run([str(exe)], check=True)


def run_ios_installer_syntax_check() -> None:
    if sys.platform != "darwin" or shutil.which("xcrun") is None:
        return
    sdk_proc = subprocess.run(
        ["xcrun", "--sdk", "iphoneos", "--show-sdk-path"],
        capture_output=True, text=True, check=False,
    )
    if sdk_proc.returncode != 0 or not sdk_proc.stdout.strip():
        return
    sdk = sdk_proc.stdout.strip()
    cc = subprocess.run(
        ["xcrun", "--sdk", "iphoneos", "-f", "clang"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    for rel in (
        "userland/installer/ZizhanInstaller.m",
        "userland/installer/ZizhanCompatSuite.m",
        "userland/installer/ZizhanDemoApp.m",
    ):
        subprocess.run(
            [
                cc, "-arch", "arm64", "-isysroot", sdk,
                "-miphoneos-version-min=17.0",
                "-fobjc-arc", "-fsyntax-only",
                "-Wall", "-Wextra", "-Werror",
                str(ROOT / rel),
            ],
            check=True,
        )
    print("phase63-audit iOS 18 arm64 installer -Wall -Wextra -Werror syntax: PASS (3/3)")


def check_source_invariants() -> None:
    net = (ROOT / "drivers/PongWifi/PongWifiNet.cpp").read_text()
    assert "mhz >= 5955u && mhz <= 7115u" in net, "6GHz band support missing in fill_channel"
    assert "if (mhz >= 2412u && mhz <= 2472u)" in net, "fill_channel underflow guard missing"
    assert "ev |= NotifyLinkDown;" in net, "kPower OFF must notify link-down"
    assert "if (count <= 0 ||" in net, "kScanResult negative bss count guard missing"

    plat = (ROOT / "drivers/PongWifi/PongWifiPlatform.cpp").read_text()
    assert "batchState.uncertain=true;" in plat, "PongWifiPlatform rawVote must mark batchState.uncertain"
    assert "else if(batchState.uncertain)" in plat, "pong_rpmh_vote must gate completionJournal.fail on batchState.uncertain"
    assert "ensureRpmhLock" in plat, "pong_rpmh_init must atomically initialize RPMh locks"
    assert "__atomic_store_n(&gWifiWorkerLoopActive,0,__ATOMIC_RELEASE);" in plat, "halt() must release-clear gWifiWorkerLoopActive"
    assert "st.state!=NW_STA_UP" in plat and "psShown=-1;" in plat, "psShown must reset when not NW_STA_UP"
    assert "resolveCfgOff" in plat, "PCIe config space accessor must use resolveCfgOff overflow guard"

    dboot = (ROOT / "drivers/DarwinBoot24/DarwinBootPkg/Driver/DarwinBoot.c").read_text()
    assert "PongAutoResetWanted16" in dboot, "DarwinBoot.c must use token-boundary PongAutoResetWanted16"
    assert "Descriptor->NumberOfPages > (MAX_UINT64 - Descriptor->PhysicalStart) / EFI_PAGE_SIZE" in dboot
    assert "DescBytes" in dboot and "32 * DescBytes" in dboot, "GetMap headroom must scale with descriptor stride"

    snap = (ROOT / "userland/boot_snapshot18.c").read_text()
    assert "__atomic_exchange_n(&snapshot_started,1u,__ATOMIC_ACQ_REL)" in snap, "boot_snapshot18 must guard double start atomically"
    assert "strlcpy(process_name_buf" in snap, "boot_snapshot18 must copy caller process name into static buffer"

    inst = (ROOT / "userland/installer/ZizhanInstaller.m").read_text()
    assert "kMaxExtractBytes = (16ull << 30)" in inst, "ZIP extractor must cap total extracted bytes"
    assert "ncmds > 4096u" in inst and "cmdsize > cmds_end - off" in inst, "Mach-O resigner load-command overflow guard missing"
    assert "zizhan_ipa_check_free_space" in inst, "POST /install free-space multiplication overflow guard missing"
    assert "O_CLOEXEC" in inst, "fsync_file_and_parent_dir must use O_CLOEXEC"

    demo = (ROOT / "userland/installer/ZizhanDemoApp.m").read_text()
    assert "- (void)dealloc" in demo, "ZizhanDemoApp must remove notification observers in dealloc"
    assert "if ([dev lockForConfiguration:nil])" in demo, "ZizhanDemoApp must check lockForConfiguration return"

    suite = (ROOT / "userland/installer/ZizhanCompatSuite.m").read_text()
    assert "_Atomic int disposing;" in suite, "ZizhanToneState must guard async dispose with atomic flag"
    assert "atomic_exchange(&st->disposing, 1) == 0" in suite, "AudioQueue callback must dispose asynchronously once"
    assert "waitLoops < 200" in suite and "waitLoops < 500" in suite, "AVAssetWriter readiness waits must be bounded"
    assert "O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC" in suite and "errno == EINTR" in suite, "dirtywrite must handle EINTR/partial writes with O_CLOEXEC"
    assert "__block _Atomic int p1Acc" in suite, "sensors40 p1 counters must be atomic"
    assert "- (void)dealloc" in suite, "ZizhanCompatController must remove notification observers in dealloc"

    diag = (ROOT / "userland/zizhan-app-diagnostic18.h").read_text()
    fatal_m = re.search(r"static void app_diag_fatal\(.*?\n\}", diag, re.DOTALL)
    assert fatal_m and "snprintf" not in fatal_m.group(0), "app_diag_fatal must not call async-signal-unsafe snprintf"

    avc = (ROOT / "userland/zizhan-avcapture18.h").read_text()
    assert avc.count("bool enc2Ok = true;") >= 2, "zizhan-avcapture18 must track pass-2 Metal encoder allocation in warmup and convert"

    print("phase63-audit source invariants: PASS")


def main() -> None:
    run_cpp_asan()
    run_pong_autoreset_asan()
    run_app_diag_signal_formatter_asan()
    run_ios_installer_syntax_check()
    check_source_invariants()
    print("phase63-audit: ALL PASS")


if __name__ == "__main__":
    main()
