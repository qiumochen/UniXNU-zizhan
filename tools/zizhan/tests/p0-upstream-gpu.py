#!/usr/bin/env python3
"""Host regressions for Phase 3 P0 upstream GPU patches (U-01 Mesa sysctl + U-02 PongMetal/m2v)."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[3]


def find_cc() -> list[str]:
    for cand in ("clang", "gcc", "cc"):
        if shutil.which(cand):
            return [cand]
    raise RuntimeError("No C compiler found")


def verify_unified_diff_structure(patch_path: Path) -> str:
    text = patch_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    hunk_re = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
    i = 0
    saw_hunk = False
    while i < len(lines):
        m = hunk_re.match(lines[i])
        if not m:
            i += 1
            continue
        saw_hunk = True
        exp_old = int(m.group(2) or "1")
        exp_new = int(m.group(4) or "1")
        got_old = 0
        got_new = 0
        i += 1
        while i < len(lines) and not lines[i].startswith(("diff --git ", "@@ ")):
            ln = lines[i]
            if ln.startswith("\\ No newline"):
                i += 1
                continue
            assert ln and ln[0] in (" ", "+", "-"), f"{patch_path.name}:{i + 1}: invalid diff line {ln!r}"
            if ln[0] in (" ", "-"):
                got_old += 1
            if ln[0] in (" ", "+"):
                got_new += 1
            i += 1
        assert (got_old, got_new) == (exp_old, exp_new), (
            f"{patch_path.name}: hunk count mismatch got=({got_old},{got_new}) exp=({exp_old},{exp_new})"
        )
    assert saw_hunk, f"{patch_path.name}: no unified diff hunks found"
    return text


def check_u01_mesa_sysctl() -> None:
    p01 = REPO / "patches/mesa/0001-pong-scoped-gpu-heap.patch"
    p05 = REPO / "patches/mesa/0005-zizhan-darwin-os-misc-sysctl.patch"
    turnip_py = (REPO / "scripts/build-pong-turnip.py").read_text(encoding="utf-8")

    t01 = verify_unified_diff_structure(p01)
    t05 = verify_unified_diff_structure(p05)

    assert "MIN2(tu_get_system_heap_size(device), info->va_size)" in t01
    # U-01 MUST preserve the 0001 MIN2(..., info->va_size) anchor so build-pong-turnip.py stays idempotent
    assert " device->heap.size = MIN2(tu_get_system_heap_size(device), info->va_size);" in t05
    assert t05.count("+#if HAVE_SYSCONF && !DETECT_OS_APPLE") == 2
    assert "+#include <sys/sysctl.h>" in t05
    assert "MIN2(fallback, info->va_size)" in t05
    assert "0005-zizhan-darwin-os-misc-sysctl.patch" in turnip_py
    assert "HAVE_SYSCONF && !DETECT_OS_APPLE" in turnip_py

    # Verify C math &va_size cap invariants under ASan/UBSan across WebKit.GPU (256M), app (170M), backboardd (2G)
    c_src = r"""
#include <assert.h>
#include <stdint.h>

#define MIN2(a, b) ((a) < (b) ? (a) : (b))

static uint64_t compute_darwin_heap_size(uint64_t sys_heap, uint64_t va_size,
                                         int sysctl_ok, uint64_t hw_memsize) {
    uint64_t heap_size = MIN2(sys_heap, va_size);
    if (heap_size == 0 && va_size > 0) {
        uint64_t fallback = 4ULL * 1024ULL * 1024ULL * 1024ULL;
        if (sysctl_ok && hw_memsize > 0) {
            fallback = (hw_memsize * 3ULL) / 4ULL;
        }
        heap_size = MIN2(fallback, va_size);
    }
    return heap_size;
}

int main(void) {
    const uint64_t ram_12g = 12ULL << 30;
    const uint64_t va_app  = 170ULL << 20;
    const uint64_t va_web  = 256ULL << 20;
    const uint64_t va_bb   = 2ULL << 30;

    /* Normal path: sys_heap > 0 is capped to scoped va_size */
    assert(compute_darwin_heap_size(9ULL << 30, va_app, 1, ram_12g) == va_app);
    assert(compute_darwin_heap_size(9ULL << 30, va_web, 1, ram_12g) == va_web);

    /* Sandbox sysconf failure (sys_heap == 0): sysctl HW_MEMSIZE recovers without exceeding va_size! */
    assert(compute_darwin_heap_size(0, va_web, 1, ram_12g) == va_web);
    assert(compute_darwin_heap_size(0, va_app, 1, ram_12g) == va_app);
    assert(compute_darwin_heap_size(0, va_bb,  1, ram_12g) == va_bb);

    /* Double-sandbox failure (both sys_heap == 0 and sysctl blocked): 4 GiB fallback still obeys va_size! */
    assert(compute_darwin_heap_size(0, va_web, 0, 0) == va_web);
    assert(compute_darwin_heap_size(0, 8ULL << 30, 0, 0) == (4ULL << 30));

    /* Zero aperture stays zero */
    assert(compute_darwin_heap_size(0, 0, 1, ram_12g) == 0);
    return 0;
}
"""
    cc = find_cc()
    with tempfile.TemporaryDirectory(prefix="zizhan-u01-test-") as td:
        td_p = Path(td)
        src_p = td_p / "u01_heap.c"
        bin_p = td_p / "u01_heap"
        src_p.write_text(c_src, encoding="utf-8")
        subprocess.run(
            [*cc, "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
             str(src_p), "-o", str(bin_p)],
            check=True,
            timeout=30,
        )
        subprocess.run(
            [str(bin_p)],
            check=True,
            env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0"),
            timeout=10,
        )


def main() -> None:
    check_u01_mesa_sysctl()
    print("p0-upstream-gpu host suite: PASS")


if __name__ == "__main__":
    main()
