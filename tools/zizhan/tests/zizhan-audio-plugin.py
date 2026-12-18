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
assert "RequestDeviceConfigurationChange" not in io, "RT IO thread must never call RequestDeviceConfigurationChange"
assert re.search(r'void \*ZizhanAudio_Create\(', source) and "PongAudio_Create" not in source
# Phase 81 hardening checks: CAS Release, NULL data guard, finite sampleTime cast, short mapType unmap
assert "atomic_compare_exchange_weak(&gRefs" in source, "Release() must use CAS loop to avoid refcount underflow"
assert "if (!data)" in source, "setPropertyData() must guard NULL data pointer"
assert "isfinite(raw_sample_time) && raw_sample_time > 0.0" in io, "DoIOOperation() must guard negative/NaN sampleTime cast"
assert "IOConnectUnmapMemory64(gConnect, type, mach_task_self(), address);" in source, "mapType() must unmap short mapping"

# Phase 94 / Carbon R11 builtin Codec contract (iPad7,12 Device_Codec_Aspen) + single-arg rollback
assert '#define kBuiltinDeviceUID "Codec"' in source, "default UID must be BuiltIn Codec"
assert "kAudioDeviceTransportTypeBuiltIn" in source, "default transport type must be BuiltIn ('bltn')"
assert "zizhan_audio_legacy_thun=1" in source, "single-arg rollback zizhan_audio_legacy_thun=1 required"
assert "kAudioMuteControlClassID" in source, "speaker/mic mute sub-controls required"
assert "kAudioDataSourceControlClassID" in source, "mic/speaker data source sub-controls required"
assert "kCodecSpeakerElement = 4" in source, "BuiltIn Codec speaker element must be 4"
assert "AudioObjectID list[10];" in source, "object list buffer must hold all builtin sub-controls (>=8)"
assert "o <= kMaxObject" in source, "CustomPropertyInfoList guard must cover all sub-control IDs up to kMaxObject"
assert "kDataSourceInternalMic = 'imic'" in source and "kDataSourceInternalSpeaker = 'ispk'" in source
assert "gOutMuted" in io and "gInMuted" in io, "DoIOOperation must honor builtin mute controls"

# Phase 98A / 98B / 98C 'vdef' & hidden-device full probe + generalized drain contracts
assert "zizhan_vdef_guard=0" in source, "single-arg rollback zizhan_vdef_guard=0 required"
assert "ZIZHAN_STRIP_PAC_FN" in source, "arm64 dlsym PAC stripping required for CoreAudio DSC exports"
assert '"AudioObjectGetPropertyDataSize"' in source, "must dlsym AudioObjectGetPropertyDataSize with PAC strip"
assert "gVdefGuardQueue" in source, "serial dispatch queue required so drain never re-enters StopIO lock"
assert "zizhan_hdev_should_drain" in source, "generalized non-Codec hidden/visible drain gate required"
assert "kZizhanAudioPropDevices = 'dev#'" in source
assert "kZizhanAudioPropOwnedObjects = 'ownd'" in source
assert "kZizhanAudioPropObjectClass = 'clas'" in source
assert "kZizhanAudioPropDeviceIsHidden = 'hidn'" in source
assert "kZizhanAudioPropDefaultOutputDevice = 'dOut'" in source
assert "kZizhanAudioPropDefaultSystemOutputDevice = 'sOut'" in source
assert "kZizhanAudioPropDeviceIsRunningSomewhere = 'gone'" in source
assert "kZizhanAudioPropNominalSampleRate = 'nsrt'" in source
assert "kZizhanAudioPropBufferFrameSize = 'fsiz'" in source
assert "kZizhanAudioPropAggregateActiveSubDevices = 'agrp'" in source
assert "kZizhanAudioPropAggregateFullSubDevices = 'grup'" in source
assert "CFRelease(uid_ref);" in source and "CFRelease(arr);" in source, "must release CFStringRef/CFArrayRef"
assert "notify_register_dispatch" in source and "ZIZHAN_VDEF_NOTIFY_NAME" in source
assert "gStartIOInFlight" in source, "must guard against draining while StartIO is in flight"
assert 'ZizhanAudio HAL: hdev_guard_drain reason=%s dev=%u uid=%s hidn=%u pre_running=%u stops=%u post_running=%u io_users=%d' in source
assert 'ZizhanAudio HAL: hdev id=%u cls=0x%08x hidn=%u uid=%s livn=%u goin=%u gone=%u tran=0x%08x sr=%.0f fsiz=%u agrp=[%s] grup=[%s]' in source
# Phase 98D (OBS-17 / C2): 'cfsz'/'fsiz'/'fsz#' contract + idle fsiz_reset + zizhan_fsiz_fix=0 rollback
assert "zizhan_fsiz_fix=0" in source, "single-arg rollback zizhan_fsiz_fix=0 required"
assert "kZizhanAudioPropCalculateBufferFrameSize = 'cfsz'" in source, "must implement 'cfsz' property"
assert "kZizhanAudioPropBufferFrameSizeRange = 'fsz#'" in source, "must implement 'fsz#' property"
assert '"AudioObjectSetPropertyData"' in source, "must dlsym AudioObjectSetPropertyData with PAC strip"
assert "ZizhanAudio HAL: fsiz_reset dev=%u uid=%s pre=%u st=%d post=%u" in source, "must log fsiz_reset telemetry"
assert "ZizhanAudio HAL: cfsz query req=%u reply=%u pid=%d" in source, "must log cfsz negotiation"
assert "ZizhanAudio HAL: fsiz set req=%u prev=%u cur=%u pid=%d" in source, "must log fsiz set calls"
assert "zizhan_hal_fsiz_should_reset" in source, "must gate idle fsiz_reset via shared pure-C helper"
assert '"init_ready"' in source, "must schedule init_ready device table dump"
dump_fn = source[source.index("static void zizhan_hal_dump_and_guard"):source.index("static void initVdefGuard")]
assert dump_fn.index("ZizhanAudio HAL: hdev id=%u") < dump_fn.index("zizhan_hdev_should_drain"), "must log full read-only hdev state BEFORE draining"
assert dump_fn.index("ZizhanAudio HAL: hdev id=%u") < dump_fn.index("zizhan_hal_fsiz_should_reset"), "must log full read-only hdev state BEFORE fsiz_reset"
stop_io = source[source.index("static OSStatus StopIO"):source.index("static OSStatus GetZeroTimeStamp")]
assert "dispatch_after" in stop_io and '"post_stopio"' in stop_io, "StopIO must schedule async post_stopio drain"
assert "zizhan_hal_dump_and_guard" in stop_io and stop_io.index("pthread_mutex_unlock(&gLock)") < stop_io.index("dispatch_after")

# D2-08: Cross-platform C ASan/UBSan test of ZizhanAudioWakeSync.h (runs on both Linux GCC/Clang and macOS)
wake_harness = r"""
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#include "ZizhanAudioWakeSync.h"
#include "ZizhanAudioVdefGuard.h"

typedef struct {
    uint32_t io_users;
    uint32_t start_in_flight;
    uint32_t prewarm_refs;
    uint32_t stop_calls;
    uint32_t become_busy_after_stop;
    int read_err;
} MockVdefCtx;

static int mock_is_busy(void *p)
{
    MockVdefCtx *m = (MockVdefCtx *)p;
    return (m->io_users != 0u || m->start_in_flight != 0u) ? 1 : 0;
}
static uint32_t mock_io_users(void *p)
{
    return ((MockVdefCtx *)p)->io_users;
}
static int mock_read_running(void *p, uint32_t *out)
{
    MockVdefCtx *m = (MockVdefCtx *)p;
    if (m->read_err != 0) {
        return m->read_err;
    }
    *out = (m->prewarm_refs > 0u || m->io_users > 0u) ? 1u : 0u;
    return 0;
}
static int mock_stop_null(void *p)
{
    MockVdefCtx *m = (MockVdefCtx *)p;
    m->stop_calls++;
    if (m->prewarm_refs > 0u) {
        m->prewarm_refs--;
    }
    if (m->become_busy_after_stop > 0u && m->stop_calls == m->become_busy_after_stop) {
        m->io_users = 1u;
    }
    return 0;
}

static void test_vdef_guard_state_machine(void)
{
    /* Boot-arg token boundary parsing */
    assert(zizhan_bootarg_has_token("zizhan_vdef_guard=0", "zizhan_vdef_guard=0"));
    assert(zizhan_bootarg_has_token("foo=1 zizhan_vdef_guard=0 bar=2", "zizhan_vdef_guard=0"));
    assert(!zizhan_bootarg_has_token("zizhan_vdef_guard=01", "zizhan_vdef_guard=0"));
    assert(!zizhan_bootarg_has_token("xzizhan_vdef_guard=0", "zizhan_vdef_guard=0"));
    assert(!zizhan_bootarg_has_token("", "zizhan_vdef_guard=0"));

    const ZizhanVdefGuardOps ops = {
        .is_busy = mock_is_busy,
        .read_running = mock_read_running,
        .stop_null = mock_stop_null,
        .read_io_users = mock_io_users
    };

    /* 1. Active playback (io_users=1): skip immediately with 0 stops */
    MockVdefCtx m1 = { .io_users = 1u, .prewarm_refs = 2u };
    ZizhanVdefDrainResult r1 = zizhan_vdef_guard_drain(&ops, &m1, ZIZHAN_VDEF_GUARD_MAX_STOPS);
    assert(r1.status == ZIZHAN_VDEF_DRAIN_SKIPPED_BUSY && r1.stops == 0u && m1.stop_calls == 0u);

    /* 2. StartIO in flight (io_users=0, start_in_flight=1): skip immediately with 0 stops */
    MockVdefCtx m2 = { .start_in_flight = 1u, .prewarm_refs = 1u };
    ZizhanVdefDrainResult r2 = zizhan_vdef_guard_drain(&ops, &m2, ZIZHAN_VDEF_GUARD_MAX_STOPS);
    assert(r2.status == ZIZHAN_VDEF_DRAIN_SKIPPED_BUSY && r2.stops == 0u && m2.stop_calls == 0u);

    /* 3. Clean idle (io_users=0, pre_running=0): ALREADY_IDLE with 0 stops */
    MockVdefCtx m3 = { 0 };
    ZizhanVdefDrainResult r3 = zizhan_vdef_guard_drain(&ops, &m3, ZIZHAN_VDEF_GUARD_MAX_STOPS);
    assert(r3.status == ZIZHAN_VDEF_DRAIN_ALREADY_IDLE && r3.pre_running == 0u && r3.stops == 0u);

    /* 4. Single leaked prewarm ref (io_users=0, prewarm_refs=1): 1 stop -> post_running=0 */
    MockVdefCtx m4 = { .prewarm_refs = 1u };
    ZizhanVdefDrainResult r4 = zizhan_vdef_guard_drain(&ops, &m4, ZIZHAN_VDEF_GUARD_MAX_STOPS);
    assert(r4.status == ZIZHAN_VDEF_DRAIN_EXECUTED && r4.pre_running == 1u &&
           r4.stops == 1u && r4.post_running == 0u && r4.io_users == 0u);

    /* 5. Multiple leaked refs (3): 3 stops -> post_running=0 */
    MockVdefCtx m5 = { .prewarm_refs = 3u };
    ZizhanVdefDrainResult r5 = zizhan_vdef_guard_drain(&ops, &m5, ZIZHAN_VDEF_GUARD_MAX_STOPS);
    assert(r5.status == ZIZHAN_VDEF_DRAIN_EXECUTED && r5.stops == 3u && r5.post_running == 0u);

    /* 6. Bounded cap (6 leaked refs, cap=4): stops cleanly at 4 */
    MockVdefCtx m6 = { .prewarm_refs = 6u };
    ZizhanVdefDrainResult r6 = zizhan_vdef_guard_drain(&ops, &m6, ZIZHAN_VDEF_GUARD_MAX_STOPS);
    assert(r6.status == ZIZHAN_VDEF_DRAIN_EXECUTED && r6.stops == 4u && r6.post_running == 1u);

    /* 7. Concurrent playback starts mid-drain: aborts after stop #1 */
    MockVdefCtx m7 = { .prewarm_refs = 3u, .become_busy_after_stop = 1u };
    ZizhanVdefDrainResult r7 = zizhan_vdef_guard_drain(&ops, &m7, ZIZHAN_VDEF_GUARD_MAX_STOPS);
    assert(r7.status == ZIZHAN_VDEF_DRAIN_EXECUTED && r7.stops == 1u && r7.io_users == 1u && m7.stop_calls == 1u);

    /* 8. Read error safely returns READ_ERR without calling stop */
    MockVdefCtx m8 = { .prewarm_refs = 1u, .read_err = -10851 };
    ZizhanVdefDrainResult r8 = zizhan_vdef_guard_drain(&ops, &m8, ZIZHAN_VDEF_GUARD_MAX_STOPS);
    assert(r8.status == ZIZHAN_VDEF_DRAIN_READ_ERR && r8.last_err == -10851 && m8.stop_calls == 0u);

    /* 9. Phase 98B: generalized VirtualAudioDevice_* matching & bounded dump budgets */
    assert(zizhan_vdef_uid_is_virtual("VirtualAudioDevice_Default"));
    assert(zizhan_vdef_uid_is_virtual("VirtualAudioDevice_Media"));
    assert(zizhan_vdef_uid_is_virtual("VirtualAudioDevice_LowLatency"));
    assert(!zizhan_vdef_uid_is_virtual("Codec"));
    assert(!zizhan_vdef_uid_is_virtual("ZizhanAudioDevice"));
    assert(!zizhan_vdef_uid_is_virtual("VirtualAudioDevice"));
    assert(!zizhan_vdef_uid_is_virtual(""));
    assert(!zizhan_vdef_uid_is_virtual(NULL));

    uint32_t budget = 0u;
    assert(zizhan_hal_dump_budget_allow(&budget, 2u) && budget == 1u);
    assert(zizhan_hal_dump_budget_allow(&budget, 2u) && budget == 2u);
    assert(!zizhan_hal_dump_budget_allow(&budget, 2u) && budget == 2u);
    assert(!zizhan_hal_dump_budget_allow(NULL, 2u));

    /* 10. Phase 98C: hidden-device deduplicated ID list, sorting, state hashing & non-Codec drain gate */
    assert(zizhan_hdev_is_physical_codec_uid("Codec"));
    assert(zizhan_hdev_is_physical_codec_uid("ZizhanAudioDevice"));
    assert(!zizhan_hdev_is_physical_codec_uid("VirtualAudioDevice_Default"));
    assert(!zizhan_hdev_is_physical_codec_uid("VAD [vdef] AggDev 2"));
    assert(!zizhan_hdev_is_physical_codec_uid("?"));
    assert(!zizhan_hdev_is_physical_codec_uid(NULL));

    assert(!zizhan_hdev_should_drain("Codec", 1u));
    assert(!zizhan_hdev_should_drain("ZizhanAudioDevice", 1u));
    assert(!zizhan_hdev_should_drain("VirtualAudioDevice_Default", 0u));
    assert(!zizhan_hdev_should_drain(NULL, 1u));
    assert(zizhan_hdev_should_drain("VirtualAudioDevice_Default", 1u));
    assert(zizhan_hdev_should_drain("VAD [vdef] AggDev 2", 1u));
    assert(zizhan_hdev_should_drain("VirtualAudioDevice_SystemLocal", 1u));
    assert(zizhan_hdev_should_drain("?", 1u));

    uint32_t ids[6] = { 0 };
    uint32_t cnt = 0u;
    assert(!zizhan_hal_id_list_add(ids, &cnt, 6u, 0u) && cnt == 0u);
    assert(zizhan_hal_id_list_add(ids, &cnt, 6u, 71u) && cnt == 1u);
    assert(zizhan_hal_id_list_add(ids, &cnt, 6u, 47u) && cnt == 2u);
    assert(!zizhan_hal_id_list_add(ids, &cnt, 6u, 47u) && cnt == 2u);
    assert(zizhan_hal_id_list_add(ids, &cnt, 6u, 35u) && cnt == 3u);
    assert(zizhan_hal_id_list_add(ids, &cnt, 6u, 61u) && cnt == 4u);
    assert(zizhan_hal_id_list_contains(ids, cnt, 47u));
    assert(!zizhan_hal_id_list_contains(ids, cnt, 99u));
    zizhan_hal_id_list_sort(ids, cnt);
    assert(ids[0] == 35u && ids[1] == 47u && ids[2] == 61u && ids[3] == 71u);

    uint64_t h1 = zizhan_hal_hash_mix_str(zizhan_hal_hash_mix_u32(ZIZHAN_HAL_FNV1A_OFFSET, 47u), "35");
    uint64_t h2 = zizhan_hal_hash_mix_str(zizhan_hal_hash_mix_u32(ZIZHAN_HAL_FNV1A_OFFSET, 47u), "35");
    uint64_t h3 = zizhan_hal_hash_mix_str(zizhan_hal_hash_mix_u32(ZIZHAN_HAL_FNV1A_OFFSET, 47u), "36");
    assert(h1 == h2 && h1 != h3);

    /* 11. Phase 98D: 'cfsz'/'fsiz'/'fsz#' calculation & idle fsiz_reset gating */
    assert(zizhan_bootarg_has_token("zizhan_fsiz_fix=0", "zizhan_fsiz_fix=0"));
    assert(!zizhan_bootarg_has_token("zizhan_fsiz_fix=01", "zizhan_fsiz_fix=0"));
    assert(!zizhan_hal_valid_buffer_frame_size(0u));
    assert(!zizhan_hal_valid_buffer_frame_size(255u));
    assert(zizhan_hal_valid_buffer_frame_size(256u));
    assert(zizhan_hal_valid_buffer_frame_size(1024u));
    assert(zizhan_hal_valid_buffer_frame_size(4096u));
    assert(!zizhan_hal_valid_buffer_frame_size(4097u));

    assert(zizhan_hal_calc_buffer_frame_size(4096u, 1024u, true) == 1024u);
    assert(zizhan_hal_calc_buffer_frame_size(4096u, 1024u, false) == 4096u);
    assert(zizhan_hal_calc_buffer_frame_size(1024u, 1024u, true) == 1024u);
    assert(zizhan_hal_calc_buffer_frame_size(512u, 1024u, true) == 512u);
    assert(zizhan_hal_calc_buffer_frame_size(64u, 1024u, true) == 256u);
    assert(zizhan_hal_calc_buffer_frame_size(0u, 512u, true) == 512u);
    assert(zizhan_hal_calc_buffer_frame_size(0u, 0u, true) == 1024u);

    assert(zizhan_hal_fsiz_should_reset("VirtualAudioDevice_Default", 4096u, true));
    assert(zizhan_hal_fsiz_should_reset("VAD [vdef] AggDev 2", 4096u, true));
    assert(!zizhan_hal_fsiz_should_reset("VirtualAudioDevice_Default", 1024u, true));
    assert(!zizhan_hal_fsiz_should_reset("VAD [vdef] AggDev 2", 512u, true));
    assert(!zizhan_hal_fsiz_should_reset("Null_Device", 0u, true));
    assert(!zizhan_hal_fsiz_should_reset("Codec", 4096u, true));
    assert(!zizhan_hal_fsiz_should_reset("ZizhanAudioDevice", 4096u, true));
    assert(!zizhan_hal_fsiz_should_reset("VirtualAudioDevice_Default", 4096u, false));
    assert(!zizhan_hal_fsiz_should_reset(NULL, 4096u, true));
}

typedef struct {
    ZizhanAudioControl ctrl;
    ZizhanAudioHalSyncState st;
    uint32_t done;
} AudioRaceCtx;

static void *clock_reader_thread(void *arg)
{
    AudioRaceCtx *ctx = (AudioRaceCtx *)arg;
    uint64_t s_time = 0ull, h_time = 0ull, seed = 0ull;
    for (unsigned i = 0u; i < 4000u; ++i) {
        uint64_t now = __atomic_load_n(&ctx->ctrl.out_anchor_host, __ATOMIC_ACQUIRE) + 480ull * 400ull;
        zizhan_audio_hal_get_zero_timestamp(&ctx->ctrl, &ctx->st, now, 400.0, &s_time, &h_time, &seed);
        assert(seed >= 1ull);
        if (__atomic_load_n(&ctx->done, __ATOMIC_ACQUIRE) != 0u) {
            break;
        }
    }
    return NULL;
}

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
    assert(st.clock_initialized == 1u && st.io_initialized == 1u);
    assert(st.clock_out_seq == 2u && st.io_out_seq == 2u);
    assert(st.zero_origin == 960ull);
    assert(st.zero_seed == 1ull);

    /* Steady streaming advances out_written to 480000 frames (10 s) */
    zizhan_audio_publish_written(&ctrl, 480000ull);
    uint64_t t1 = zizhan_audio_hal_reconcile_write_cursor(&ctrl, &st, 480000ull, 480u, 1000000ull + 480000ull * 400ull, tpf);
    assert(t1 == 480000ull);
    zizhan_audio_publish_written(&ctrl, t1 + 480ull);

    /* 2. Deep-sleep wake / ADSP restart Case A (DoIOOperation first): kernel resets out_written=0, out_seq=4 */
    ctrl.out_seq = 3u; /* odd update */
    ctrl.out_anchor_host = 900000000ull;
    zizhan_audio_publish_written(&ctrl, 0ull);
    ctrl.out_seq = 4u; /* even committed */

    uint64_t wake_now = 900000000ull + 480ull * 400ull;
    uint64_t t2 = zizhan_audio_hal_reconcile_write_cursor(&ctrl, &st, 480480ull, 480u, wake_now, tpf);
    assert(st.clock_out_seq == 4u && st.io_out_seq == 4u);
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
    assert(st.clock_out_seq == 6u && st.io_out_seq == 6u);
    assert(st.zero_seed == 3ull);
    assert(t3 == 960000ull);
    assert(zizhan_audio_written_stable(&ctrl, &cur_w) && (t3 + 480ull) > cur_w);
    zizhan_audio_publish_written(&ctrl, t3 + 480ull);
    assert(zizhan_audio_written_stable(&ctrl, &cur_w) && cur_w == 960480ull);

    /* 4. Gate A P1 regression: GetZeroTimeStamp observes new out_seq=8 FIRST (with out_written=0),
     * followed by DoIOOperation carrying a stale pre-seed mSampleTime=960960 -> MUST NOT pollute out_written! */
    uint64_t pre_wake_ts_sample = 0ull, pre_wake_ts_host = 0ull, pre_wake_seed = 0ull;
    zizhan_audio_hal_get_zero_timestamp(&ctrl, &st, 950000000ull + 960480ull * 400ull, tpf,
                                        &pre_wake_ts_sample, &pre_wake_ts_host, &pre_wake_seed);

    ctrl.out_seq = 7u;
    ctrl.out_anchor_host = 1200000000ull;
    zizhan_audio_publish_written(&ctrl, 0ull);
    ctrl.out_seq = 8u;

    uint64_t gzt_now = 1200000000ull + 480ull * 400ull;
    uint64_t post_wake_ts_sample = 0ull, post_wake_ts_host = 0ull, post_wake_seed = 0ull;
    zizhan_audio_hal_get_zero_timestamp(&ctrl, &st, gzt_now, tpf,
                                        &post_wake_ts_sample, &post_wake_ts_host, &post_wake_seed);
    assert(st.clock_out_seq == 8u && st.io_out_seq == 6u); /* io_out_seq stays independent! */
    assert(post_wake_ts_sample == 480ull);
    assert(post_wake_seed > pre_wake_seed);
    assert(st.zero_seed == 4ull);

    /* Now DoIOOperation arrives with stale pre-wake sampleTime=960960: cursor resets to 480 (NOT 960960!) */
    uint64_t t4 = zizhan_audio_hal_reconcile_write_cursor(&ctrl, &st, 960960ull, 480u, gzt_now, tpf);
    assert(t4 == 480ull);
    assert(st.io_out_seq == 8u);
    assert(st.zero_seed == 4ull); /* no redundant double seed bump */

    /* Second pre-seed queued cycle while written==0 (seq_changed==0, cursor > zero_origin + RING_FRAMES) ALSO resets to 480! */
    uint64_t t4_second = zizhan_audio_hal_reconcile_write_cursor(&ctrl, &st, 961440ull, 480u, gzt_now, tpf);
    assert(t4_second == 480ull);
    zizhan_audio_publish_written(&ctrl, t4_second + 480ull);
    assert(zizhan_audio_written_stable(&ctrl, &cur_w) && cur_w == 960ull);

    /* Phase 55 regression: third & fourth pre-seed queued callbacks AFTER written became non-zero (960)
     * MUST NOT jump out_written forward by 20s! Instead clamp contiguously to timeline_head and bump zero_seed. */
    uint64_t seed_before_jump = st.zero_seed;
    uint64_t t4_third = zizhan_audio_hal_reconcile_write_cursor(&ctrl, &st, 961920ull, 480u, gzt_now + 480ull * 400ull, tpf);
    assert(t4_third == 960ull);
    assert(st.zero_seed == seed_before_jump + 1ull);
    zizhan_audio_publish_written(&ctrl, t4_third + 480ull); /* written=1440 */
    uint64_t t4_fourth = zizhan_audio_hal_reconcile_write_cursor(&ctrl, &st, 962400ull, 480u, gzt_now + 960ull * 400ull, tpf);
    assert(t4_fourth == 1440ull);
    assert(st.zero_seed == seed_before_jump + 2ull);
    zizhan_audio_publish_written(&ctrl, t4_fourth + 480ull); /* written=1920 */
    /* Genuine 5-second wall-clock scheduling pause on the same anchor (elapsed catches up to cursor) MUST pass through! */
    uint64_t stall_now = 1200000000ull + 240000ull * 400ull;
    uint64_t t4_stall = zizhan_audio_hal_reconcile_write_cursor(&ctrl, &st, 240000ull, 480u, stall_now, tpf);
    assert(t4_stall == 240000ull);

    /* 5. Concurrent GetZeroTimeStamp + DoIOOperation across out_seq transitions */
    AudioRaceCtx race;
    memset(&race, 0, sizeof(race));
    race.ctrl = ctrl;
    zizhan_audio_hal_sync_start(&race.ctrl, &race.st, 1200000000ull + 480ull * 400ull, tpf);
    pthread_t reader_tid;
    assert(pthread_create(&reader_tid, NULL, clock_reader_thread, &race) == 0);
    for (uint32_t step = 1u; step <= 200u; ++step) {
        uint32_t next_seq = 10u + step * 2u;
        __atomic_store_n(&race.ctrl.out_anchor_host, 1200000000ull + (uint64_t)step * 1000000ull, __ATOMIC_RELEASE);
        zizhan_audio_publish_written(&race.ctrl, 0ull);
        __atomic_store_n(&race.ctrl.out_seq, next_seq, __ATOMIC_RELEASE);
        uint64_t io_now = 1200000000ull + (uint64_t)step * 1000000ull + 480ull * 400ull;
        uint64_t cur = zizhan_audio_hal_reconcile_write_cursor(&race.ctrl, &race.st, 900000ull, 480u, io_now, tpf);
        assert(cur == 480ull);
    }
    __atomic_store_n(&race.done, 1u, __ATOMIC_RELEASE);
    assert(pthread_join(reader_tid, NULL) == 0);

    /* 6. DU-747: Multi-client idle-stop/sleep-wake session re-entry + invalid tpf<=0 safety */
    for (uint32_t sess = 0u; sess < 16u; ++sess) {
        ctrl.out_seq = 500u + sess * 2u;
        ctrl.out_anchor_host = 2000000000ull + (uint64_t)sess * 5000000ull;
        zizhan_audio_publish_written(&ctrl, 0ull);
        uint64_t s_now = ctrl.out_anchor_host + 480ull * 400ull;
        zizhan_audio_hal_sync_start(&ctrl, &st, s_now, tpf);
        assert(st.clock_out_seq == ctrl.out_seq && st.io_out_seq == ctrl.out_seq);
        assert(st.zero_origin == 480ull);
        uint64_t tc = zizhan_audio_hal_reconcile_write_cursor(&ctrl, &st, 480ull, 480u, s_now, tpf);
        assert(tc == 480ull);
        zizhan_audio_publish_written(&ctrl, tc + 480ull);
    }
    /* Guard: tpf <= 0.0 must never divide-by-zero or produce UB float->u64 conversion */
    uint64_t bad_s = 0ull, bad_h = 0ull, bad_seed = 0ull;
    zizhan_audio_hal_get_zero_timestamp(&ctrl, &st, ctrl.out_anchor_host + 1000ull, 0.0, &bad_s, &bad_h, &bad_seed);
    assert(bad_seed >= 1ull);
    uint64_t t_bad = zizhan_audio_hal_reconcile_write_cursor(&ctrl, &st, 960ull, 480u, ctrl.out_anchor_host + 1000ull, -1.0);
    assert(t_bad >= 960ull);

    /* 7. Phase 59 P1-4 regression: preempted reader carrying stale seq=2 MUST NOT roll back
     *    clock_out_seq=4 or push origin_host into the future. */
    {
        ZizhanAudioHalSyncState mono;
        memset(&mono, 0, sizeof(mono));
        ctrl.out_seq = 4u;
        ctrl.out_anchor_host = 5000000000ull;
        zizhan_audio_publish_written(&ctrl, 0ull);
        zizhan_audio_hal_sync_start(&ctrl, &mono, 5000000000ull + 480ull * 400ull, tpf);
        assert(mono.clock_out_seq == 4u && mono.zero_origin == 480ull);
        const uint64_t seed_before = mono.zero_seed;
        /* Stale seq=2 from 200 seconds earlier tries to rebase -> must be rejected */
        int rebased = zizhan_audio_hal_try_rebase_clock_newer(
            &mono, 2u, 1000000ull, 0ull, 5000000000ull + 480ull * 400ull, tpf);
        assert(rebased == 0);
        assert(mono.clock_out_seq == 4u);
        assert(mono.zero_origin == 480ull);
        assert(mono.zero_seed == seed_before);
        uint64_t gs = 0ull, gh = 0ull, gseed = 0ull;
        uint64_t now_ts = 5000000000ull + 960ull * 400ull;
        zizhan_audio_hal_get_zero_timestamp(&ctrl, &mono, now_ts, tpf, &gs, &gh, &gseed);
        assert(gh <= now_ts);
    }

    /* 8. Phase 81 regressions: (a) odd-bit lock-free rebase prevents concurrent DoIOOperation from
     *    observing stale zero_origin=500000 after GetZeroTimeStamp starts rebasing out_seq;
     *    (b) UINT64_MAX - 100 requested_sample_time must not wrap around in cursor + frames <= written. */
    {
        AudioRaceCtx drop;
        memset(&drop, 0, sizeof(drop));
        drop.ctrl = ctrl;
        drop.ctrl.out_seq = 1000u;
        drop.ctrl.out_anchor_host = 6000000000ull;
        zizhan_audio_publish_written(&drop.ctrl, 500000ull);
        zizhan_audio_hal_sync_start(&drop.ctrl, &drop.st, 6000000000ull + 500000ull * 400ull, tpf);
        assert(drop.st.zero_origin == 500000ull);

        pthread_t r_tid;
        assert(pthread_create(&r_tid, NULL, clock_reader_thread, &drop) == 0);
        for (uint32_t step = 1u; step <= 200u; ++step) {
            uint32_t next_seq = 1000u + step * 2u;
            __atomic_store_n(&drop.ctrl.out_anchor_host, 7000000000ull + (uint64_t)step * 2000000ull, __ATOMIC_RELEASE);
            zizhan_audio_publish_written(&drop.ctrl, 0ull);
            __atomic_store_n(&drop.ctrl.out_seq, next_seq, __ATOMIC_RELEASE);
            uint64_t io_now = 7000000000ull + (uint64_t)step * 2000000ull + 480ull * 400ull;
            uint64_t cur = zizhan_audio_hal_reconcile_write_cursor(&drop.ctrl, &drop.st, 500480ull, 480u, io_now, tpf);
            assert(cur == 480ull);
            assert((__atomic_load_n(&drop.st.clock_out_seq, __ATOMIC_ACQUIRE) & 1u) == 0u);
        }
        __atomic_store_n(&drop.done, 1u, __ATOMIC_RELEASE);
        assert(pthread_join(r_tid, NULL) == 0);

        /* Unsigned wraparound guard: UINT64_MAX - 100 + 480 wraps to 379, must clamp to timeline_head, never treat as <= written */
        ctrl.out_seq = 2000u;
        ctrl.out_anchor_host = 8000000000ull;
        zizhan_audio_publish_written(&ctrl, 2000ull);
        zizhan_audio_hal_sync_start(&ctrl, &st, 8000000000ull + 2000ull * 400ull, tpf);
        uint64_t t_wrap = zizhan_audio_hal_reconcile_write_cursor(
            &ctrl, &st, UINT64_MAX - 100ull, 480u, 8000000000ull + 2000ull * 400ull, tpf);
        assert(t_wrap == 2000ull);
    }

    test_vdef_guard_state_machine();
    puts("PASS zizhan-audio-wake-sync: split clock/IO out_seq, GetZeroTimeStamp-first safety, multi-session re-entry, atomic zero_origin/seed, and vdef_guard state machine");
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
            cc, "-std=c11", "-O2", "-pthread", "-Wall", "-Wextra", "-Werror", "-Werror=misleading-indentation",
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
        "-fvisibility=hidden", "-Wall", "-Wextra", "-Werror", "-Werror=misleading-indentation",
        "-Wl,-no_fixup_chains",
        "-I" + temp, "-I" + str(R / "userland"), "-I" + str(R / "drivers/PongPower"),
        "-framework", "CoreFoundation", "-framework", "IOKit",
        str(R / "userland/ZizhanAudioPlugIn.c"), "-o", str(out),
    ], check=True, timeout=120)
    syms = subprocess.check_output(["xcrun", "nm", "-gU", str(out)], text=True)
    assert "_ZizhanAudio_Create" in syms and "_PongAudio_Create" not in syms, syms
print("zizhan-audio-plugin.py: PASS (protocol + wake-sync + iOS 18 bundle compile)")
