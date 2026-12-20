#!/usr/bin/env python3
"""Host Task #53: pure-host static and ASan/UBSan/TSan invariants for init.c,
boot_snapshot18.c and PongAudioPlugIn.c."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
INIT = ROOT / "userland/init.c"
SNAPSHOT = ROOT / "userland/boot_snapshot18.c"
PONG_AUDIO = ROOT / "userland/PongAudioPlugIn.c"

PONG_GUARD_HARNESS = r'''
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>
#include "PongAudioPlugIn.c"

static ShengAudioControl fake_ctrl;
static int16_t fake_ring[SHENG_AUDIO_RING_FRAMES * 2];

static void setup(void) {
    memset(&fake_ctrl, 0, sizeof fake_ctrl);
    fake_ctrl.magic = SHENG_AUDIO_MAGIC;
    fake_ctrl.version = SHENG_AUDIO_VERSION;
    fake_ctrl.rate = SHENG_AUDIO_RATE;
    fake_ctrl.out_channels = 2;
    fake_ctrl.in_channels = 0;
    fake_ctrl.ring_frames = SHENG_AUDIO_RING_FRAMES;
    fake_ctrl.ticks_per_frame_q32 = 400ull << 32;
    fake_ctrl.state = ShengAudioOutputReady;
    fake_ctrl.out_seq = 2;
    fake_ctrl.out_anchor_host = mach_absolute_time();
    gControl = &fake_ctrl;
    gOut = fake_ring;
    gHostTicksPerFrame = 400.0;
    gZeroOrigin = 0;
    gZeroSeed = 0;
    gVolume = 1.0f;
    atomic_store(&gOutActive, 1u);
}

static int check(int cond, const char *name) {
    if (!cond) {
        printf("FAIL %s\n", name);
        return 1;
    }
    return 0;
}

int main(void) {
    setup();
    AudioObjectPropertyAddress addr = {kAudioObjectPropertyClass, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain};
    AudioObjectPropertyAddress vol_addr = {kAudioLevelControlPropertyScalarValue, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain};
    UInt32 written = 0;
    Float32 v = 0.5f;
    Boolean settable = 0;
    int fail = 0;
    fail |= check(GetPropertyDataSize(NULL, kDevice, 0, NULL, 0, NULL, NULL) == kAudioHardwareIllegalOperationError, "size-null");
    fail |= check(GetPropertyDataSize(NULL, kDevice, 0, &addr, 0, NULL, NULL) == kAudioHardwareIllegalOperationError, "size-out-null");
    fail |= check(GetPropertyDataSize(NULL, kDevice, 0, NULL, 0, NULL, &written) == kAudioHardwareIllegalOperationError, "size-addr-null");
    fail |= check(propertyData(NULL, kDevice, 0, NULL, 0, NULL, 0, NULL, NULL) == kAudioHardwareIllegalOperationError, "prop-null");
    fail |= check(propertyData(NULL, kDevice, 0, &addr, 0, NULL, 0, NULL, NULL) == kAudioHardwareIllegalOperationError, "prop-outsize-null");
    fail |= check(propertyData(NULL, kDevice, 0, &addr, 0, NULL, 0, &written, NULL) == kAudioHardwareIllegalOperationError, "prop-reply-null");
    fail |= check(propertyData(NULL, kDevice, 0, &addr, 0, NULL, sizeof(UInt32), &written, NULL) == kAudioHardwareIllegalOperationError, "prop-outdata-null");
    fail |= check(GetPropertyData(NULL, kDevice, 0, NULL, 0, NULL, 0, &written, NULL) == kAudioHardwareIllegalOperationError, "get-addr-null");
    fail |= check(IsPropertySettable(NULL, kDevice, 0, NULL, &settable) == kAudioHardwareIllegalOperationError, "settable-addr-null");
    fail |= check(IsPropertySettable(NULL, kDevice, 0, &addr, NULL) == kAudioHardwareIllegalOperationError, "settable-out-null");
    fail |= check(SetPropertyData(NULL, kVolume, 0, NULL, 0, NULL, sizeof v, &v) == kAudioHardwareIllegalOperationError, "set-addr-null");
    fail |= check(SetPropertyData(NULL, kVolume, 0, &vol_addr, 0, NULL, sizeof v, NULL) == kAudioHardwareIllegalOperationError, "set-data-null");
    Float32 buf[4] = {1.0f, -1.0f, 0.0f, 0.5f};
    fail |= check(DoIOOperation(NULL, kDevice, kOutStream, 0, kAudioServerPlugInIOOperationWriteMix, 8, NULL, buf, NULL) == kAudioHardwareNotRunningError, "io-info-null");
    AudioServerPlugInIOCycleInfo info;
    memset(&info, 0, sizeof info);
    fail |= check(DoIOOperation(NULL, kDevice, kOutStream, 0, kAudioServerPlugInIOOperationWriteMix, 8, &info, NULL, NULL) == kAudioHardwareNotRunningError, "io-main-null");
    info.mOutputTime.mSampleTime = NAN;
    fail |= check(DoIOOperation(NULL, kDevice, kOutStream, 0, kAudioServerPlugInIOOperationWriteMix, 0, &info, buf, NULL) == 0, "io-nan");
    info.mOutputTime.mSampleTime = 100.0;
    fail |= check(DoIOOperation(NULL, kDevice, kOutStream, 0, kAudioServerPlugInIOOperationWriteMix, 2, &info, buf, NULL) == 0, "io-valid");
    fail |= check(fake_ring[2 * 100] == 32767, "io-sample-0");
    fail |= check(fake_ring[2 * 100 + 1] == -32767, "io-sample-1");
    fail |= check(fake_ring[2 * 101] == 0, "io-sample-2");
    fail |= check(fake_ring[2 * 101 + 1] == (int16_t)(0.5f * 32767.0f), "io-sample-3");
    pid_t pid = fork();
    if (pid < 0) {
        puts("FAIL fork");
        return 1;
    }
    if (pid == 0) {
        fake_ctrl.out_seq = 1;
        Float64 st = 0; UInt64 ht = 0, sd = 0;
        OSStatus r = GetZeroTimeStamp(NULL, kDevice, 0, &st, &ht, &sd);
        _exit(r == 0 ? 0 : 2);
    }
    int status = 0, exited = 0;
    for (int i = 0; i < 200; i++) {
        pid_t w = waitpid(pid, &status, WNOHANG);
        if (w == pid) { exited = 1; break; }
        usleep(10000);
    }
    if (!exited) {
        kill(pid, SIGKILL);
        waitpid(pid, &status, 0);
        puts("FAIL odd-seq-hang");
        return 1;
    }
    fail |= check(WIFEXITED(status) && WEXITSTATUS(status) == 0, "odd-seq");
    if (fail) {
        return 1;
    }
    puts("PASS pong-audio-guards");
    return 0;
}
'''

PONG_TSAN_HARNESS = r'''
#include <math.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include "PongAudioPlugIn.c"

static ShengAudioControl fake_ctrl;
static int16_t fake_ring[SHENG_AUDIO_RING_FRAMES * 2];

#define REF_THREADS 8
#define REF_ROUNDS 200
static atomic_int ref_go;
static atomic_ulong ref_bad;

static void *releaser(void *unused) {
    (void)unused;
    while (!atomic_load_explicit(&ref_go, memory_order_acquire)) sched_yield();
    ULONG r = Release(NULL);
    if (r != 0) atomic_fetch_add(&ref_bad, 1);
    return NULL;
}

static int test_release_race(void) {
    for (int round = 0; round < REF_ROUNDS; round++) {
        atomic_store(&gRefs, 1u);
        atomic_store(&ref_bad, 0);
        atomic_store_explicit(&ref_go, 0, memory_order_release);
        pthread_t th[REF_THREADS];
        for (int i = 0; i < REF_THREADS; i++) {
            if (pthread_create(&th[i], NULL, releaser, NULL) != 0) return 2;
        }
        atomic_store_explicit(&ref_go, 1, memory_order_release);
        for (int i = 0; i < REF_THREADS; i++) pthread_join(th[i], NULL);
        if (atomic_load(&gRefs) != 0 || atomic_load(&ref_bad) != 0) {
            printf("FAIL refcount round=%d gRefs=%u bad=%lu\n", round,
                   (unsigned)atomic_load(&gRefs), (unsigned long)atomic_load(&ref_bad));
            return 1;
        }
    }
    puts("PASS refcount");
    return 0;
}

static int stamp_go;
static atomic_uint stamp_reads, stamp_writes;

static void *stamp_writer(void *unused) {
    (void)unused;
    while (!__atomic_load_n(&stamp_go, __ATOMIC_ACQUIRE)) sched_yield();
    for (unsigned i = 0; i < 1000000; i++) {
        if ((i & 0xffffu) == 0u) atomic_fetch_add(&stamp_writes, 1u);
        gHostTicksPerFrame = (i & 1u) ? 400.0 : 399.0;
        gZeroOrigin = i;
        gZeroSeed = i;
    }
    return NULL;
}

static void *stamp_reader(void *unused) {
    (void)unused;
    while (!__atomic_load_n(&stamp_go, __ATOMIC_ACQUIRE)) sched_yield();
    UInt64 acc = 0;
    for (unsigned i = 0; i < 1000000; i++) {
        if ((i & 0xffffu) == 0u) atomic_fetch_add(&stamp_reads, 1u);
        Float64 st = 0; UInt64 ht = 0, sd = 0;
        if (GetZeroTimeStamp(NULL, kDevice, 0, &st, &ht, &sd) != 0) return (void *)1;
        if (!isfinite(st)) return (void *)1;
        acc += ht + sd + (UInt64)st;
    }
    return (void *)(uintptr_t)(acc | 1u);
}

static int test_zero_timestamp_race(void) {
    memset(&fake_ctrl, 0, sizeof fake_ctrl);
    fake_ctrl.magic = SHENG_AUDIO_MAGIC;
    fake_ctrl.version = SHENG_AUDIO_VERSION;
    fake_ctrl.rate = SHENG_AUDIO_RATE;
    fake_ctrl.out_channels = 2;
    fake_ctrl.in_channels = 0;
    fake_ctrl.ring_frames = SHENG_AUDIO_RING_FRAMES;
    fake_ctrl.ticks_per_frame_q32 = 400ull << 32;
    fake_ctrl.state = ShengAudioOutputReady;
    fake_ctrl.out_seq = 2;
    fake_ctrl.out_anchor_host = mach_absolute_time();
    gControl = &fake_ctrl;
    gOut = fake_ring;
    gHostTicksPerFrame = 400.0;
    gZeroOrigin = 0;
    gZeroSeed = 0;
    __atomic_store_n(&stamp_go, 0, __ATOMIC_RELEASE);
    pthread_t tw, tr;
    if (pthread_create(&tw, NULL, stamp_writer, NULL) || pthread_create(&tr, NULL, stamp_reader, NULL)) return 2;
    __atomic_store_n(&stamp_go, 1, __ATOMIC_RELEASE);
    void *r1 = NULL, *r2 = NULL;
    pthread_join(tw, &r1);
    pthread_join(tr, &r2);
    if (r1 || !r2) {
        puts("FAIL zero-timestamp-reader");
        return 1;
    }
    puts("PASS zero-timestamp-race");
    return 0;
}

int main(void) {
    int rc = test_release_race();
    if (rc) return rc;
    return test_zero_timestamp_race();
}
'''

SNAPSHOT_SLEEP_HARNESS = r'''
#include <stdio.h>
#include <string.h>
#include <unistd.h>

static unsigned simulated_slept;
unsigned sim_sleep(unsigned seconds) {
    if (seconds > 1u) {
        simulated_slept += 1u;
        return seconds - 1u;
    }
    simulated_slept += seconds;
    return 0u;
}

#include "boot_snapshot18.c"

int main(void) {
    strcpy(process_name_buf, "SpringBoard");
    worker(NULL);
    printf("simulated_slept=%u\n", simulated_slept);
    return simulated_slept == 90u ? 0 : 1;
}
'''


class InitSnapshotAudioAuditTests(unittest.TestCase):
    def test_init_boot_path_bounds_and_fd_hygiene(self) -> None:
        src = INIT.read_text(encoding="utf-8")
        for needle in (
            "if (!path || !buf || cap < 2) {",
            "while (used + 1 < cap && (n = read(fd, buf + used, cap - used - 1)) > 0) {",
            "if (used + 1 == cap) {",
            "if (more != 0) {",
            "buf[used] = 0;",
            "if (!buf || cap < 2) {",
            'sysctlbyname("kern.zizhan_bootargs", buf, &len, NULL, 0)',
            'sysctlbyname("kern.bootargs", buf, &len, NULL, 0)',
            "buf[len < cap ? len : cap - 1] = 0;",
            "if (out < 0) { close(in); return errno == 17 ? 0 : -1; }",
            "close(in); close(out);",
            "if (ok || chown(dest, uid, gid) != 0 || chmod(dest, mode) != 0) {",
            "if (close(out) != 0) ok = -1;",
            "if (!ok && rename(temporary, dest) == 0) return 0;",
            "char *end = strchr(line, '\\n'), *field[6] = {line};",
            "if (*p == '\\t' && count < 6) {",
            "int dropped = zizhan_inject_filter(args, base, list, sizeof(list));",
            "conf = base;",
            "if (nullfd < 0 || dup2(nullfd, 0) < 0 || dup2(nullfd, 1) < 0) {",
            "if (nullfd > 2) close(nullfd);",
            'execve("/sbin/launchd.ios", next, env);',
        ):
            self.assertIn(needle, src)
        self.assertNotRegex(src, r"\b(?:len|used|n|off|pos)\s*\+=\s*snprintf\s*\(")

    def test_boot_snapshot_bounds_and_eintr_retry(self) -> None:
        src = SNAPSHOT.read_text(encoding="utf-8")
        for needle in (
            "static char process_name_buf[64];",
            "static uint32_t snapshot_started;",
            "if(__atomic_exchange_n(&snapshot_started,1u,__ATOMIC_ACQ_REL)!=0u) {",
            "strlcpy(process_name_buf,name,sizeof(process_name_buf));",
            "__atomic_store_n(&snapshot_started,0u,__ATOMIC_RELEASE);",
            "if(result==KERN_SUCCESS && n>0 && (size_t)n<sizeof(line)) {",
            "int used=snprintf(line+n,sizeof(line)-(size_t)n,\" %llx\",(unsigned long long)pair[1]);",
            "if(used<0 || (size_t)used>=sizeof(line)-(size_t)n) { break; }",
            "if(n>0) {",
            "static void sleep_seconds(unsigned seconds)",
            "unsigned unslept = sleep(seconds);",
            "if (unslept == 0u) {",
            "seconds = unslept;",
            "sleep_seconds(35);snapshot(fd,35);",
            "sleep_seconds(55);snapshot(fd,90);",
            "if (!name) {",
        ):
            self.assertIn(needle, src)
        self.assertNotRegex(src, r"\b(?:n|used|len|off|pos)\s*\+=\s*snprintf\s*\(")

    def test_pong_audio_property_null_guards(self) -> None:
        src = PONG_AUDIO.read_text(encoding="utf-8")
        self.assertIn(
            "#define REPLY(type, value) do { if (!outData || !outDataSize) { return kAudioHardwareIllegalOperationError; }",
            src,
        )
        size_fn = src.index("static OSStatus GetPropertyDataSize(")
        size_guard = src.index("if (!a || !size) {", size_fn)
        scratch = src.index("UInt8 scratch[1024] = {0};", size_fn)
        self.assertLess(size_guard, scratch)

        prop_fn = src.index("static OSStatus propertyData(")
        prop_guard = src.index("if (!a || !outDataSize || (inDataSize > 0u && !outData)) {", prop_fn)
        selector_read = src.index("const AudioObjectPropertySelector s = a->mSelector;", prop_fn)
        self.assertLess(prop_guard, selector_read)

        get_fn = src.rindex("static OSStatus GetPropertyData(")
        self.assertIn("if(r && a) {", src[get_fn:get_fn + 400])

        settable_fn = src.index("static OSStatus IsPropertySettable(")
        settable_guard = src.index("if (!a || !out) {", settable_fn)
        self.assertLess(settable_guard, src.index("*out = ", settable_fn))

        set_fn = src.index("static OSStatus SetPropertyData(")
        set_guard = src.index("if (!a || !data) {", set_fn)
        self.assertLess(set_guard, src.index("if (o == kVolume && size >= sizeof(Float32)) {", set_fn))

    def test_pong_audio_concurrency_and_io_guards(self) -> None:
        src = PONG_AUDIO.read_text(encoding="utf-8")
        for needle in (
            "static _Atomic(Float64) gHostTicksPerFrame;",
            "static _Atomic(uint64_t) gZeroOrigin, gZeroSeed;",
            "static ULONG Release(void *self) {",
            "atomic_compare_exchange_weak(&gRefs, &r, r - 1u)",
            "__atomic_thread_fence(__ATOMIC_ACQUIRE);",
            "&& guard < 1024u);",
            "atomic_load_explicit(&gHostTicksPerFrame, memory_order_acquire)",
            "atomic_store_explicit(&gZeroOrigin,origin,memory_order_release);",
            "atomic_fetch_add_explicit(&gZeroSeed,1u,memory_order_acq_rel);",
            "if (!ready() || !main || !info) {",
            "if (!gOut) {",
            "isfinite(raw_sample_time) && raw_sample_time > 0.0",
        ):
            self.assertIn(needle, src)
        conn = src.index("static int connectService(void)")
        ticks = src.index("gHostTicksPerFrame=(Float64)c->ticks_per_frame_q32/4294967296.0;", conn)
        publish = src.index("gOut=out;gControl=c;", conn)
        self.assertLess(ticks, publish)
        self.assertLess(publish, src.index("setHostClock();", conn))

    @unittest.skipUnless(
        sys.platform == "darwin" and shutil.which("clang"),
        "requires macOS clang with Address/UndefinedBehavior sanitizers",
    )
    def test_pong_audio_property_io_guards_asan_ubsan(self) -> None:
        clang = shutil.which("clang") or "clang"
        with tempfile.TemporaryDirectory(prefix="host-task53-pong-guard-") as td:
            harness = Path(td) / "pong_guard.c"
            exe = Path(td) / "pong_guard"
            harness.write_text(PONG_GUARD_HARNESS, encoding="utf-8")
            subprocess.run(
                [
                    clang, "-O1", "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                    "-I", str(ROOT / "userland"), "-I", str(ROOT / "drivers/PongPower"),
                    "-framework", "CoreFoundation", "-framework", "IOKit",
                    str(harness), "-o", str(exe),
                ],
                check=True,
                timeout=60,
            )
            proc = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
            out = proc.stdout + proc.stderr
            self.assertEqual(proc.returncode, 0, out)
            self.assertNotIn("runtime error:", out)
            self.assertIn("PASS pong-audio-guards", proc.stdout)

    @unittest.skipUnless(
        sys.platform == "darwin" and shutil.which("clang"),
        "requires macOS clang with ThreadSanitizer",
    )
    def test_pong_audio_tsan_refcount_and_zero_timestamp(self) -> None:
        clang = shutil.which("clang") or "clang"
        with tempfile.TemporaryDirectory(prefix="host-task53-pong-tsan-") as td:
            harness = Path(td) / "pong_tsan.c"
            exe = Path(td) / "pong_tsan"
            harness.write_text(PONG_TSAN_HARNESS, encoding="utf-8")
            subprocess.run(
                [
                    clang, "-O1", "-g", "-fsanitize=thread",
                    "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                    "-I", str(ROOT / "userland"), "-I", str(ROOT / "drivers/PongPower"),
                    "-framework", "CoreFoundation", "-framework", "IOKit",
                    str(harness), "-o", str(exe),
                ],
                check=True,
                timeout=60,
            )
            proc = subprocess.run(
                [str(exe)],
                capture_output=True,
                text=True,
                env=dict(os.environ, TSAN_OPTIONS="halt_on_error=1"),
                timeout=60,
            )
            out = proc.stdout + proc.stderr
            self.assertEqual(proc.returncode, 0, out)
            self.assertNotIn("ThreadSanitizer", out)
            self.assertIn("PASS refcount", proc.stdout)
            self.assertIn("PASS zero-timestamp-race", proc.stdout)

    @unittest.skipUnless(
        sys.platform == "darwin" and shutil.which("clang"),
        "requires macOS clang with Address/UndefinedBehavior sanitizers",
    )
    def test_boot_snapshot_sleep_retries_eintr(self) -> None:
        clang = shutil.which("clang") or "clang"
        with tempfile.TemporaryDirectory(prefix="host-task53-snapshot-") as td:
            harness = Path(td) / "snapshot_sleep.c"
            exe = Path(td) / "snapshot_sleep"
            harness.write_text(SNAPSHOT_SLEEP_HARNESS, encoding="utf-8")
            subprocess.run(
                [
                    clang, "-O1", "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                    "-I", str(ROOT / "userland"), "-Dsleep=sim_sleep",
                    str(harness), "-o", str(exe),
                ],
                check=True,
                timeout=60,
            )
            proc = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
            out = proc.stdout + proc.stderr
            self.assertEqual(proc.returncode, 0, out)
            self.assertNotIn("runtime error:", out)
            self.assertIn("simulated_slept=90", proc.stdout)


if __name__ == "__main__":
    unittest.main()
