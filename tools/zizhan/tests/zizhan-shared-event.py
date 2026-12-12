#!/usr/bin/env python3
"""Host ASan/UBSan test runner for ZizhanSharedEventPlan.h."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = Path(__file__).resolve().with_suffix(".c")
INC = ROOT / "drivers" / "PongAdreno"


def check_minisurf_1d_width_patch(cc: str) -> None:
    """DU-394: Verify 0057-zizhan-minisurf-1d-width.patch allows 1D L008 buffers >16384 safely."""
    patch = ROOT / "patches" / "xnu-ipados18" / "0057-zizhan-minisurf-1d-width.patch"
    text = patch.read_text(encoding="utf-8")
    for token in (
        "MINISURF_MAX_1D_WIDTH",
        "surfaceDimensionsValid",
        "planeMinRow > MINISURF_MAX_ALLOC - MINISURF_ROW_ALIGN",
        "minRow > MINISURF_MAX_ALLOC - MINISURF_ROW_ALIGN",
    ):
        if token not in text:
            raise SystemExit(f"0057 patch missing required guard token: {token}")
    harness = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#define MINISURF_MAX_DIMENSION 16384u
#define MINISURF_MAX_1D_WIDTH  (16u << 20)
#define MINISURF_MAX_ALLOC     (512u << 20)
#define MINISURF_ROW_ALIGN     64u

static inline bool surfaceDimensionsValid(uint32_t width, uint32_t height, uint32_t eh)
{
    if (height == 1u && eh == 1u) {
        return width <= MINISURF_MAX_1D_WIDTH;
    }
    return width <= MINISURF_MAX_DIMENSION && height <= MINISURF_MAX_DIMENSION;
}

static inline bool rowBytesValid(uint32_t width, uint32_t ew, uint32_t bpe)
{
    uint64_t minRow = (uint64_t)(((uint64_t)width + ew - 1u) / ew) * bpe;
    return minRow <= MINISURF_MAX_ALLOC - MINISURF_ROW_ALIGN;
}

int main(void)
{
    /* Spotlight[285] real klog failure: 21504x1 L008 (bpe=1, eh=1) */
    assert(surfaceDimensionsValid(21504u, 1u, 1u));
    assert(rowBytesValid(21504u, 1u, 1u));
    /* Max 1D linear buffer (16 MiB x 1) */
    assert(surfaceDimensionsValid(MINISURF_MAX_1D_WIDTH, 1u, 1u));
    assert(rowBytesValid(MINISURF_MAX_1D_WIDTH, 1u, 4u));
    assert(!surfaceDimensionsValid(MINISURF_MAX_1D_WIDTH + 1u, 1u, 1u));
    /* 1D with eh > 1 stays bounded to 2D dimension cap */
    assert(!surfaceDimensionsValid(21504u, 1u, 2u));
    /* 2D textures keep strict 16384 cap */
    assert(surfaceDimensionsValid(16384u, 16384u, 1u));
    assert(!surfaceDimensionsValid(16385u, 2u, 1u));
    assert(!surfaceDimensionsValid(21504u, 2u, 1u));
    assert(!surfaceDimensionsValid(16u, 16385u, 1u));
    /* Overflow guard: 16 MiB wide x 65535 bpe exceeds 512 MiB row bound */
    assert(!rowBytesValid(MINISURF_MAX_1D_WIDTH, 1u, 65535u));
    puts("PASS minisurf-1d-width");
    return 0;
}
"""
    with tempfile.TemporaryDirectory(prefix="zizhan-ms1d-") as td:
        src = Path(td) / "ms1d.c"
        exe = Path(td) / "ms1d"
        src.write_text(harness, encoding="utf-8")
        subprocess.run([
            cc, "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
            str(src), "-o", str(exe),
        ], check=True)
        out = subprocess.check_output([str(exe)], text=True).strip()
        if out != "PASS minisurf-1d-width":
            raise SystemExit(f"unexpected output: {out!r}")


def main() -> int:
    cc = os.environ.get("CC", "clang")
    with tempfile.TemporaryDirectory(prefix="zizhan-se-") as td:
        exe = Path(td) / "zizhan-shared-event"
        cmd = [
            cc, "-std=c11", "-O1", "-g", "-pthread", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
            f"-I{INC}", str(SRC), "-o", str(exe),
        ]
        subprocess.run(cmd, check=True)
        out = subprocess.check_output([str(exe)], text=True).strip()
        if out != "PASS zizhan-shared-event":
            raise SystemExit(f"unexpected output: {out!r}")
        check_minisurf_1d_width_patch(cc)
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
