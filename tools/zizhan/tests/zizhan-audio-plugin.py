#!/usr/bin/env python3
"""ZizhanAudio HAL bundle: verify protocol, deep-sleep/ADSP wake watermark resync (C ASan/UBSan), and iOS 18 bundle compile."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

R = Path(__file__).resolve().parents[3]
source = (R / "userland/ZizhanAudioPlugIn.c").read_text()

# Protocol checks (docs/plan/2026-11-17-zizhan-audio-service.md): presence is the valid v2 page, IO waits
# for Running, the watermark is published only after the copy loop, and nothing uses the Pong ABI.
assert "ShengAudio" not in source.replace("UniXNU-sheng", "") and "SHENG_AUDIO" not in source
assert "ZizhanAudioOutputReady" not in source, "the bundle must not gate on (or set) Ready"
assert "zizhan_audio_control_valid(gControl)" in source and "!running()" in source
io = source[source.index("static OSStatus DoIOOperation"):source.index("static OSStatus EndIOOperation")]
assert io.index("toS16(src[2 * i + 1]") < io.index("zizhan_audio_publish_written(gControl, t)"), "watermark after the copy"
assert "t > written" in io, "watermark never moves backwards"
assert re.search(r'void \*ZizhanAudio_Create\(', source) and "PongAudio_Create" not in source

# D2-08: Cross-platform C ASan/UBSan test of ZizhanAudioWakeSync.h (runs on both Linux GCC/Clang and macOS)
wake_harness = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "ZizhanAudioWakeSync.h"

int main(void)
{
    ZizhanAudioControl ctrl;
    memset(&ctrl, 0, sizeof(ctrl));
    ctrl.magic = ZIZHAN_AUDIO_MAGIC;
    ctrl.version = ZIZHAN_AUDIO_VERSION;
    ctrl.rate = ZIZHAN_AUDIO_RATE;
    ctrl.out_channels = ZIZHAN_AUDIO_OUT_CHANNELS;
    ctrl.in_channels = ZIZHAN_AUDIO_IN_CHANNELS;
    ctrl.period_frames = ZIZHAN_AUDIO_PERIOD_FRAMES;
    ctrl.ring_frames = ZIZHAN_AUDIO_RING_FRAMES;
    ctrl.lead_frames = ZIZHAN_AUDIO_LEAD_FRAMES;
    ctrl.ticks_per_frame_q32 = 400ull << 32; /* 400 ticks/frame (19.2 MHz / 48 kHz) */
    ctrl.state = ZizhanAudioOutputRunning;
    ctrl.out_anchor_host = 1000000ull;
    ctrl.out_seq = 2u;

    const double tpf = 400.0;
    ZizhanAudioHalSyncState st;
    memset(&st, 0, sizeof(st));

    /* 1. Initial StartIO sync */
    zizhan_audio_hal_sync_start(&ctrl, &st, 1000000ull + 960ull * 400ull, tpf);
    assert(st.initialized == 1u);
    assert(st.observed_out_seq == 2u);
    assert(st.zero_origin == 960ull);
    assert(st.zero_seed == 1ull);

    /* Steady streaming advances out_written to 480000 frames (10 s) */
    zizhan_audio_publish_written(&ctrl, 480000ull);
    uint64_t t1 = zizhan_audio_hal_reconcile_write_cursor(&ctrl, &st, 480000ull, 480u, 1000000ull + 480000ull * 400ull, tpf);
    assert(t1 == 480000ull);
    zizhan_audio_publish_written(&ctrl, t1 + 480ull);

    /* 2. Deep-sleep wake / ADSP restart Case A: kernel resets out_written=0, bumps out_seq=4 and new out_anchor_host */
    ctrl.out_seq = 3u; /* odd update */
    ctrl.out_anchor_host = 900000000ull;
    zizhan_audio_publish_written(&ctrl, 0ull);
    ctrl.out_seq = 4u; /* even committed */

    uint64_t wake_now = 900000000ull + 480ull * 400ull;
    uint64_t t2 = zizhan_audio_hal_reconcile_write_cursor(&ctrl, &st, 480480ull, 480u, wake_now, tpf);
    assert(st.observed_out_seq == 4u);
    assert(st.zero_seed == 2ull);
    assert(t2 == 480ull);
    uint64_t cur_w = 0ull;
    assert(zizhan_audio_written_stable(&ctrl, &cur_w) && (t2 + 480ull) > cur_w);
    zizhan_audio_publish_written(&ctrl, t2 + 480ull);
    assert(zizhan_audio_written_stable(&ctrl, &cur_w) && cur_w == 960ull);

    /* 3. Deep-sleep wake Case B: out_written stayed at 960000 while audiomxd sent stale sampleTime=960 -> no silent stall! */
    ctrl.out_seq = 6u;
    ctrl.out_anchor_host = 950000000ull;
    zizhan_audio_publish_written(&ctrl, 960000ull);
    uint64_t t3 = zizhan_audio_hal_reconcile_write_cursor(&ctrl, &st, 960ull, 480u, 950000000ull + 480ull * 400ull, tpf);
    assert(st.observed_out_seq == 6u);
    assert(st.zero_seed == 3ull);
    assert(t3 == 960000ull);
    assert(zizhan_audio_written_stable(&ctrl, &cur_w) && (t3 + 480ull) > cur_w);
    zizhan_audio_publish_written(&ctrl, t3 + 480ull);
    assert(zizhan_audio_written_stable(&ctrl, &cur_w) && cur_w == 960480ull);

    puts("PASS zizhan-audio-wake-sync: immediate first-cycle out_written progress across deep-sleep/ADSP out_seq resets");
    return 0;
}
"""

cc = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
if cc:
    with tempfile.TemporaryDirectory(prefix="zizhan-audio-wake-") as td:
        c_file = Path(td) / "wake_sync_test.c"
        exe_file = Path(td) / "wake_sync_test"
        c_file.write_text(wake_harness)
        subprocess.run([
            cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-Werror=misleading-indentation",
            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
            "-I" + str(R / "userland"), "-I" + str(R / "drivers/PongPower"),
            str(c_file), "-o", str(exe_file),
        ], check=True, timeout=30)
        subprocess.run([str(exe_file)], check=True, timeout=10)

if not shutil.which("xcrun"):
    print("zizhan-audio-plugin.py: protocol + wake-sync PASS; compile SKIP (no xcrun)")
    sys.exit(0)

sdk = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
mac = subprocess.check_output(["xcrun", "--sdk", "macosx", "--show-sdk-path"], text=True).strip()
with tempfile.TemporaryDirectory(prefix="zizhan-audio-plugin-") as temp:
    inc = Path(temp) / "CoreAudio"
    inc.mkdir()
    for name in ("AudioServerPlugIn.h", "AudioHardwareBase.h"):
        shutil.copyfile(Path(mac) / "System/Library/Frameworks/CoreAudio.framework/Headers" / name, inc / name)
    out = Path(temp) / "ZizhanAudio"
    subprocess.run([
        "xcrun", "clang", "-target", "arm64-apple-ios18.0", "-isysroot", sdk, "-Os", "-fblocks", "-bundle",
        "-fvisibility=hidden", "-Wall", "-Wextra", "-Werror", "-Wl,-no_fixup_chains",
        "-I" + temp, "-I" + str(R / "userland"), "-I" + str(R / "drivers/PongPower"),
        "-framework", "CoreFoundation", "-framework", "IOKit",
        str(R / "userland/ZizhanAudioPlugIn.c"), "-o", str(out),
    ], check=True, timeout=120)
    syms = subprocess.check_output(["xcrun", "nm", "-gU", str(out)], text=True)
    assert "_ZizhanAudio_Create" in syms and "_PongAudio_Create" not in syms, syms
print("zizhan-audio-plugin.py: PASS (protocol + wake-sync + iOS 18 bundle compile)")
