/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* UAT-03 / Host Task #57: ASan/UBSan boundary & integer-overflow regression for the pure-host
 * PongPower audio & amplifier headers:
 *   - ZizhanAudioRing.h
 *   - ZizhanAudioCapture.h
 *   - ZizhanAudioFlow.h (and ZizhanAudioWrite.h)
 *   - ZizhanAudioServiceGate.h
 *   - ZizhanAudioTone48.h
 *   - ZizhanAudioTone.h
 *   - ZizhanAmpPulse.h
 *   - ZizhanAmpSha256.h
 *   - ZizhanAmpOutputPlan.h (audit invariant verification)
 *   - ZizhanAmpReset.h (audit invariant verification)
 *
 * Uses exact-size heap allocations so ASan detects any 1-byte OOB access,
 * plus UBSan (-fno-sanitize-recover=undefined) for shift/signed/alignment UB,
 * and explicitly verifies zizhan_pulse_dry=1 / PRM 42 silence safety invariants. */

#include <climits>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

#include "ZizhanAmpOutputPlan.h"
#include "ZizhanAmpPulse.h"
#include "ZizhanAmpReset.h"
#include "ZizhanAmpSha256.h"
#include "ZizhanAudioCapture.h"
#include "ZizhanAudioFlow.h"
#include "ZizhanAudioRing.h"
#include "ZizhanAudioServiceGate.h"
#include "ZizhanAudioTone.h"
#include "ZizhanAudioTone48.h"

static int g_checks = 0;

#define CHECK(cond)                                                                       \
    do {                                                                                  \
        ++g_checks;                                                                       \
        if (!(cond)) {                                                                    \
            std::fprintf(stderr, "CHECK FAILED %s:%d: %s\n", __FILE__, __LINE__, #cond);  \
            std::exit(1);                                                                 \
        }                                                                                 \
    } while (0)

/* ------------------------------------------------------------------ ZizhanAudioRing.h */
static void test_audio_ring(void)
{
    /* NULL safety & negative sample 24-bit packing (unsigned right-shift, no signed-shift UB). */
    zizhan_ring_put24(nullptr, -8388608);
    uint8_t *p3 = static_cast<uint8_t *>(std::malloc(3u));
    CHECK(p3 != nullptr);
    zizhan_ring_put24(p3, -32768 * 256); /* -0x800000 = 0x800000 in low 24 bits */
    CHECK(p3[0] == 0x00u && p3[1] == 0x00u && p3[2] == 0x80u);
    std::free(p3);

    ZizhanRingReceipt r;
    CHECK(zizhan_ring_ready(480ull, 0ull, nullptr) == 0);
    CHECK(zizhan_ring_ready(479ull, 0ull, &r) == 0 && r.underruns == 1u && r.reason == 2u);
    CHECK(zizhan_ring_ready(10ull, 20ull, &r) == 0 && r.underruns == 1u); /* backward watermark */
    CHECK(zizhan_ring_ready(UINT64_MAX, UINT64_MAX - 480ull, &r) == 1);

    /* Exact-size stereo int16 ring and 2880-byte packed output; wrap around ring boundary & INT16_MIN/MAX. */
    int16_t *ring = static_cast<int16_t *>(std::calloc(ZizhanRingFrames * ZizhanRingChannels, sizeof(int16_t)));
    uint8_t *out = static_cast<uint8_t *>(std::malloc(ZizhanRingPcmBytes));
    CHECK(ring != nullptr && out != nullptr);

    /* Reject NULLs, wrong ring_frames, and frame overflow near UINT64_MAX. */
    CHECK(zizhan_ring_pack(nullptr, ZizhanRingFrames, 0ull, out, &r) == 0 && r.reason == 1u);
    CHECK(zizhan_ring_pack(ring, ZizhanRingFrames - 1u, 0ull, out, &r) == 0 && r.reason == 1u);
    CHECK(zizhan_ring_pack(ring, ZizhanRingFrames, 0ull, nullptr, &r) == 0 && r.reason == 1u);
    CHECK(zizhan_ring_pack(ring, ZizhanRingFrames, 0ull, out, nullptr) == 0);
    CHECK(zizhan_ring_pack(ring, ZizhanRingFrames, UINT64_MAX - ZizhanRingPcmFrames + 1ull, out, &r) == 0 && r.reason == 1u);

    /* Wrap across index 65535 -> 0 with INT16_MIN (-32768) and INT16_MAX (+32767). */
    ring[2u * 65535u] = INT16_MIN;
    ring[2u * 65535u + 1u] = INT16_MAX;
    ring[0] = -1;
    ring[1] = 1;
    CHECK(zizhan_ring_pack(ring, ZizhanRingFrames, 65535ull, out, &r) == 1);
    CHECK(r.packed == ZizhanRingPcmBytes && r.nonzero == 2u);
    CHECK(r.max_abs == 32768u && r.max_abs_l == 32768u && r.max_abs_r == 32767u);
    CHECK(out[0] == 0x00u && out[1] == 0x00u && out[2] == 0x80u); /* -32768 << 8 */
    CHECK(out[3] == 0x00u && out[4] == 0xffu && out[5] == 0x7fu); /* +32767 << 8 */

    std::free(out);
    std::free(ring);
}

/* ------------------------------------------------------------------ ZizhanAudioCapture.h */
static void test_audio_capture(void)
{
    CHECK(zizhan_audio_capture_slot(nullptr) == nullptr);
    CHECK(zizhan_audio_capture_slot_const(nullptr) == nullptr);
    CHECK(zizhan_audio_capture_valid(nullptr) == 0);
    CHECK(zizhan_audio_capture_init(nullptr, 4096u, 1234ull) == 0);
    zizhan_audio_capture_publish_written(nullptr, 10ull);
    zizhan_audio_capture_notify_client(nullptr);
    uint64_t w_out = 99ull;
    CHECK(zizhan_audio_capture_written_stable(nullptr, &w_out) == 0);

    uint8_t *page_mem = static_cast<uint8_t *>(std::calloc(1u, 4096u));
    CHECK(page_mem != nullptr);
    auto *page = reinterpret_cast<volatile ZizhanAudioControl *>(page_mem);
    /* Page too small for capture block at offset 128 must be rejected cleanly. */
    CHECK(zizhan_audio_capture_init(page, ZIZHAN_AUDIO_CAPTURE_OFFSET + sizeof(ZizhanAudioCaptureControl) - 1u, 100ull) == 0);
    CHECK(zizhan_audio_capture_init(page, 4096u, 100ull) == 1);
    volatile ZizhanAudioCaptureControl *cap = zizhan_audio_capture_slot(page);
    CHECK(cap != nullptr && zizhan_audio_capture_valid(cap) == 1);
    CHECK(zizhan_audio_capture_written_stable(cap, nullptr) == 0);

    int16_t *ring = static_cast<int16_t *>(std::calloc(ZIZHAN_AUDIO_RING_FRAMES, sizeof(int16_t)));
    CHECK(ring != nullptr);

    /* Watermark wraparound guard on 48k mono push. */
    const int16_t mono4[4] = {INT16_MIN, -1, 1, INT16_MAX};
    CHECK(zizhan_audio_capture_push_48k_mono(nullptr, ring, mono4, 4u) == 0u);
    CHECK(zizhan_audio_capture_push_48k_mono(cap, nullptr, mono4, 4u) == 0u);
    CHECK(zizhan_audio_capture_push_48k_mono(cap, ring, nullptr, 4u) == 0u);
    CHECK(zizhan_audio_capture_push_48k_mono(cap, ring, mono4, 0u) == 0u);
    cap->cap_written = UINT64_MAX - 2ull;
    CHECK(zizhan_audio_capture_push_48k_mono(cap, ring, mono4, 4u) == 0u);
    CHECK(cap->cap_written == UINT64_MAX - 2ull);

    /* Watermark wraparound guard on 96k stereo 2:1 box-filter decimation + extreme INT16_MIN/MAX rounding. */
    const int16_t stereo_ext[8] = {
        INT16_MIN, INT16_MIN, INT16_MIN, INT16_MIN,
        INT16_MAX, INT16_MAX, INT16_MAX, INT16_MAX
    };
    CHECK(zizhan_audio_capture_push_96k_stereo(cap, ring, stereo_ext, 1u, 1) == 0u);
    cap->cap_written = UINT64_MAX - 1ull;
    CHECK(zizhan_audio_capture_push_96k_stereo(cap, ring, stereo_ext, 4u, 1) == 0u);
    CHECK(cap->cap_written == UINT64_MAX - 1ull);

    /* Exact-size 3 stereo frames (odd) -> 1 output frame, reads exactly indices 0..3 without OOB. */
    cap->cap_written = 65535ull;
    int16_t *odd_src = static_cast<int16_t *>(std::malloc(6u * sizeof(int16_t)));
    CHECK(odd_src != nullptr);
    odd_src[0] = INT16_MIN;
    odd_src[1] = INT16_MIN;
    odd_src[2] = INT16_MIN;
    odd_src[3] = INT16_MIN;
    odd_src[4] = 0;
    odd_src[5] = 0;
    CHECK(zizhan_audio_capture_push_96k_stereo(cap, ring, odd_src, 3u, 1) == 1u);
    CHECK(cap->cap_written == 65536ull && ring[65535u] == INT16_MIN);
    std::free(odd_src);

    CHECK(zizhan_audio_capture_push_96k_stereo(cap, ring, stereo_ext, 4u, 0) == 2u);
    CHECK(cap->cap_written == 65538ull && ring[0] == INT16_MIN && ring[1] == INT16_MAX);

    /* Float32 HAL consumer: NULL dst, 0 frames, inactive zero-fill, torn seq, sample_time overflow, overflow/underrun window. */
    float *fbuf = static_cast<float *>(std::malloc(4u * sizeof(float)));
    CHECK(fbuf != nullptr);
    CHECK(zizhan_audio_capture_read_f32(cap, ring, 0ull, 4u, 1, nullptr) == 0u);
    CHECK(zizhan_audio_capture_read_f32(cap, ring, 0ull, 0u, 1, fbuf) == 0u);
    fbuf[0] = 1.0f;
    CHECK(zizhan_audio_capture_read_f32(cap, ring, 65535ull, 4u, 0, fbuf) == 0u && fbuf[0] == 0.0f);
    /* Torn seqlock (odd cap_seq) zero-fills and records underrun. */
    cap->cap_seq = 1u;
    fbuf[0] = 1.0f;
    CHECK(zizhan_audio_capture_read_f32(cap, ring, 65535ull, 4u, 1, fbuf) == 0u && fbuf[0] == 0.0f);
    cap->cap_seq = 2u;
    /* sample_time near UINT64_MAX must not wrap around. */
    CHECK(zizhan_audio_capture_read_f32(cap, ring, UINT64_MAX - 1ull, 4u, 1, fbuf) == 0u);
    /* Reading across oldest/written boundary copies exactly 3 valid frames (65535, 65536, 65537) and zero-fills 65538. */
    CHECK(zizhan_audio_capture_read_f32(cap, ring, 65535ull, 4u, 1, fbuf) == 3u);
    CHECK(fbuf[0] == -1.0f && fbuf[1] == -1.0f && fbuf[2] > 0.99f && fbuf[3] == 0.0f);

    std::free(fbuf);
    std::free(ring);
    std::free(page_mem);
}

/* ------------------------------------------------------------------ ZizhanAudioFlow.h + ZizhanAudioWrite.h */
static void test_audio_flow_and_write(void)
{
    /* ZizhanAudioWrite.h NULL safety across all entry points. */
    zizhan_write_put32(nullptr, 0x12345678u);
    zizhan_write_fail(nullptr, 1u);
    uint8_t pkt[512];
    ZizhanWriteState ws = {};
    CHECK(zizhan_write_next(nullptr, 0ull, pkt) == 0u);
    CHECK(zizhan_write_next(&ws, 0ull, nullptr) == 0u);
    CHECK(zizhan_write_receive(nullptr, pkt, 32u) == 0);
    CHECK(zizhan_write_receive(&ws, nullptr, 32u) == 0);
    zizhan_write_tick(nullptr, 0ull);

    /* ZizhanAudioFlow.h NULL safety & slot bounds. */
    ZizhanAudioFlow f = {};
    CHECK(zizhan_flow_init(nullptr, 0x100001000ull, 1u, 2u, 2880u, 480u, 0ull, 1000000ull, 0ull) == 0);
    CHECK(zizhan_flow_slot_address(nullptr, 0u) == 0ull);
    CHECK(zizhan_flow_slot_address(&f, 0u) == 0ull); /* uninitialized flow */
    zizhan_flow_finish_if_drained(nullptr);
    CHECK(zizhan_flow_claim(nullptr, nullptr) == -1);
    CHECK(zizhan_flow_submit(nullptr, 0u, 0ull, pkt) == 0u);
    CHECK(zizhan_flow_receive(nullptr, pkt, 64u, 0ull) == 0);
    zizhan_flow_tick(nullptr, 0ull);
    zizhan_flow_stop(nullptr);
    CHECK(zizhan_flow_returned(nullptr) == 0);

    /* Valid initialization + out-of-range slot rejection. */
    const uint64_t dma_base = 0x100010000ull;
    CHECK(zizhan_flow_init(&f, dma_base, 0x22u, 2u, 2880u, 480u, 0ull, 1000000ull, 100ull) == 1);
    CHECK(zizhan_flow_slot_address(&f, 0u) == dma_base);
    CHECK(zizhan_flow_slot_address(&f, 3u) == dma_base + 3ull * ZizhanFlowStride);
    CHECK(zizhan_flow_slot_address(&f, ZizhanFlowSlots) == 0ull);
    CHECK(zizhan_flow_slot_address(&f, UINT_MAX) == 0ull);

    /* Corrupted next_slot >= ZizhanFlowSlots must NOT OOB read/write f.slot[next_slot]. */
    f.next_slot = ZizhanFlowSlots;
    CHECK(zizhan_flow_claim(&f, nullptr) == -1);
    CHECK(zizhan_flow_submit(&f, ZizhanFlowSlots, 110ull, pkt) == 0u);
    f.next_slot = UINT_MAX;
    CHECK(zizhan_flow_claim(&f, nullptr) == -1);
    CHECK(zizhan_flow_submit(&f, UINT_MAX, 110ull, pkt) == 0u);
    f.next_slot = 0u;

    /* Frame counter near UINT64_MAX must fail cleanly instead of wrapping next_frame to small value. */
    f.next_frame = UINT64_MAX - 100ull;
    CHECK(zizhan_flow_submit(&f, 0u, 110ull, pkt) == 0u && f.phase == ZizhanFlowFailed);

    /* Normal submit + synthetic DONE completion + inflight==0 underflow defense. */
    std::memset(&f, 0, sizeof(f));
    CHECK(zizhan_flow_init_unbounded(&f, dma_base, 0x33u, 2u, 2880u, 480u, 480ull, 1000ull) == 1);
    uint64_t claimed_frame = 0ull;
    const int slot = zizhan_flow_claim(&f, &claimed_frame);
    CHECK(slot == 0 && claimed_frame == 480ull);
    const unsigned wr_len = zizhan_flow_submit(&f, 0u, 1000ull, pkt);
    CHECK(wr_len > 0u && f.inflight == 1u && f.slot[0].busy == 1u);

    /* Synthesize exact AR_OP_WRITE_DONE reply for slot 0. */
    uint8_t done_body[32] = {0};
    zizhan_write_put32(done_body, static_cast<uint32_t>(dma_base));
    zizhan_write_put32(done_body + 4, static_cast<uint32_t>(dma_base >> 32));
    zizhan_write_put32(done_body + 8, 0x33u);
    GprPacket gp = {};
    gp.src_domain = 2u;
    gp.dst_domain = 3u;
    gp.src_port = ZizhanPcmShmem;
    gp.dst_port = ZizhanPcmPort;
    gp.token = f.slot[0].write.token;
    gp.opcode = AR_OP_WRITE_DONE;
    uint8_t done_pkt[512];
    const unsigned done_len = gpr_encode(done_pkt, sizeof(done_pkt), &gp, done_body, sizeof(done_body));
    CHECK(done_len > 0u);
    /* Corrupt inflight=0 before receive to verify no unsigned underflow to UINT_MAX. */
    f.inflight = 0u;
    f.confirmed_frames = UINT64_MAX - 100ull;
    CHECK(zizhan_flow_receive(&f, done_pkt, done_len, 1500ull) == 1);
    CHECK(f.inflight == 0u && f.confirmed_frames == UINT64_MAX && f.slot[0].busy == 0u);
    zizhan_flow_stop(&f);
    CHECK(zizhan_flow_returned(&f) == 1);
}

/* ------------------------------------------------------------------ ZizhanAudioServiceGate.h */
static void test_audio_service_gate(void)
{
    /* PRM 42 / unattended silence safety invariant: dry_mode!=0 OR attended==0 MUST always return 0. */
    for (int wake = 0; wake < 2; ++wake) {
        CHECK(zizhan_audio_dry_lock_allows_hw_output(1, 0, wake) == 0);
        CHECK(zizhan_audio_dry_lock_allows_hw_output(1, 1, wake) == 0);
        CHECK(zizhan_audio_dry_lock_allows_hw_output(2, 1, wake) == 0);
        CHECK(zizhan_audio_dry_lock_allows_hw_output(0, 0, wake) == 0);
        CHECK(zizhan_audio_dry_lock_allows_hw_output(0, 1, wake) == 1);
    }

    /* Mode-42 start-frame arithmetic near UINT64_MAX: fl + back MUST NOT wrap around! */
    const uint64_t max_aligned = UINT64_MAX - (UINT64_MAX % ZIZHAN_AUDIO_PERIOD_FRAMES);
    CHECK(zizhan_service_start_frame(UINT64_MAX) == max_aligned);
    CHECK(zizhan_service_start_frame(UINT64_MAX - 10ull) == max_aligned);
    /* Regression: first_written near max_aligned, cur_written = UINT64_MAX, cushion = 4 periods.
     * Previously fl + back overflowed uint64_t and returned newest - back < fl! */
    const uint64_t first_near_max = max_aligned - ZIZHAN_AUDIO_PERIOD_FRAMES;
    const uint64_t start = zizhan_service_daemon_start_frame(first_near_max, UINT64_MAX, 4u);
    CHECK(start == first_near_max);
    CHECK(zizhan_service_daemon_start_frame(max_aligned, UINT64_MAX, UINT_MAX) == max_aligned);
    /* Normal Mode-42 cushion still works identically. */
    CHECK(zizhan_service_daemon_start_frame(480ull, 480ull * 10ull, 3u) == 480ull * 7ull);
    CHECK(zizhan_service_daemon_start_frame(480ull, 480ull * 2ull, 5u) == 480ull);

    /* Control page init extreme hz and NULL safety. */
    ZizhanAudioControl ctrl;
    CHECK(zizhan_service_control_init(nullptr, sizeof(ctrl), 19200000ull, 0ull) == 0);
    CHECK(zizhan_service_control_init(&ctrl, sizeof(ctrl) - 1u, 19200000ull, 0ull) == 0);
    CHECK(zizhan_service_control_init(&ctrl, sizeof(ctrl), 0ull, 0ull) == 0);
    CHECK(zizhan_service_control_init(&ctrl, sizeof(ctrl), (1ull << 32), 0ull) == 0);
    CHECK(zizhan_service_control_init(&ctrl, sizeof(ctrl), 19200000ull, 77ull) == 1);
    CHECK(zizhan_audio_has_frames(&ctrl, UINT64_MAX - 10ull, 480u) == 0);

    /* Handoff NULL safety. */
    CHECK(zizhan_handoff_register(nullptr) == 0);
    CHECK(zizhan_handoff_request_start(nullptr) == 0);
    zizhan_handoff_request_stop(nullptr);
    CHECK(zizhan_handoff_take(nullptr) == 0);
    CHECK(zizhan_handoff_stopping(nullptr) == 0);
    zizhan_handoff_finish(nullptr, 1);
    CHECK(zizhan_handoff_reset(nullptr) == 0);
}

/* ------------------------------------------------------------------ ZizhanAudioTone48.h & ZizhanAudioTone.h */
static void test_audio_tones(void)
{
    /* ZizhanAudioTone48.h: out-of-range frame must return 0 (no tail unsigned underflow!). */
    CHECK(zizhan_tone48_frame(0u) == 0);
    CHECK(zizhan_tone48_frame(ZizhanTone48Frames - 1u) == 0);
    CHECK(zizhan_tone48_frame(ZizhanTone48Frames) == 0);
    CHECK(zizhan_tone48_frame(ZizhanTone48Frames + 12u) == 0);
    CHECK(zizhan_tone48_frame(UINT_MAX) == 0);

    /* Negative sine half-cycle bytes extract cleanly with no signed right-shift UB. */
    for (unsigned off = 0u; off < ZizhanTone48Bytes; off += 4u) {
        (void)zizhan_tone48_word(off);
    }
    /* Word offset near UINT_MAX must return 0 instead of wrapping into slot 0 bytes! */
    CHECK(zizhan_tone48_word(UINT_MAX) == 0u);
    CHECK(zizhan_tone48_word(UINT_MAX - 1u) == 0u);
    CHECK(zizhan_tone48_word(UINT_MAX - 2u) == 0u);
    CHECK(zizhan_tone48_word(UINT_MAX - 3u) == 0u);

    /* ZizhanAudioTone.h: tone_shift >= 63 (or > 3) must clamp to <= 3 (no signed shift UB / speaker overdrive!). */
    const unsigned saved_shift = zizhan_audio_tone::tone_shift;
    zizhan_audio_tone::tone_shift = 3u;
    const uint32_t peak_x8 = zizhan_audio_tone::sample(24u * 3u); /* frame 24 = +sine peak, ramp=24 */
    zizhan_audio_tone::tone_shift = 63u;
    CHECK(zizhan_audio_tone::sample(24u * 3u) == peak_x8);
    zizhan_audio_tone::tone_shift = UINT_MAX;
    CHECK(zizhan_audio_tone::sample(24u * 3u) == peak_x8);
    CHECK(zizhan_audio_tone::sample(zizhan_audio_tone::Bytes / 4u) == 0u);
    CHECK(zizhan_audio_tone::sample(UINT_MAX) == 0u);
    zizhan_audio_tone::tone_shift = saved_shift;

    /* ZizhanAudioTone.h buffer(): backward clock safely times out with reason=5. */
    uint64_t fake_t = 1000000ull;
    zizhan_audio_tone::Receipt tr;
    const bool ok = zizhan_audio_tone::buffer(
        0x10000ull, zizhan_audio_tone::Extent, false,
        [](uint64_t) { return false; },
        [](unsigned, uint32_t *v) { *v = 0u; return true; },
        [](unsigned, uint32_t) { return true; },
        [&]() { uint64_t cur = fake_t; fake_t = 500000ull; return cur; },
        tr);
    CHECK(!ok && tr.reason == 5u);
}

/* ------------------------------------------------------------------ ZizhanAmpPulse.h */
struct FakeAmp {
    uint32_t regs[16];
    uint32_t addrs[16];
    unsigned nregs;
    unsigned writes;
    uint64_t clock_us;
    int backward_on_next;
    int uncertain_flag;
};

static int fake_amp_read(void *ctx, uint32_t reg, uint32_t *val)
{
    auto *a = static_cast<FakeAmp *>(ctx);
    for (unsigned i = 0u; i < a->nregs; ++i) {
        if (a->addrs[i] == reg) {
            *val = a->regs[i];
            return 1;
        }
    }
    *val = 0u;
    return 1;
}

static int fake_amp_write(void *ctx, uint32_t reg, uint32_t val)
{
    auto *a = static_cast<FakeAmp *>(ctx);
    ++a->writes;
    for (unsigned i = 0u; i < a->nregs; ++i) {
        if (a->addrs[i] == reg) {
            a->regs[i] = val;
            return 1;
        }
    }
    return 1;
}

static uint64_t fake_amp_now(void *ctx)
{
    auto *a = static_cast<FakeAmp *>(ctx);
    if (a->backward_on_next) {
        a->backward_on_next = 0;
        return a->clock_us > 100ull ? a->clock_us - 100ull : 0ull;
    }
    return a->clock_us;
}

static int fake_amp_uncertain(void *ctx)
{
    return static_cast<FakeAmp *>(ctx)->uncertain_flag;
}

static int fake_amp_transfer(void *)
{
    return 1;
}

static void init_fake_amp(FakeAmp *a)
{
    std::memset(a, 0, sizeof(*a));
    const uint32_t init_addrs[] = {
        0x2014u, 0x2018u, 0x2bc1000u, 0x4800u, 0x13004u, 0x28007d0u,
        0x4c48u, 0x4c4cu, 0x6000u, 0x6c04u, 0x4c00u, 0x10010u, 0x10090u, 0x2084u
    };
    const uint32_t init_vals[] = {
        1u, 0x3300u, 1u, 0x10000u, 0u, 2u,
        0x18u, 0x19u, 0x267cu, 0x13u, 0u, 0u, 0u, 0u
    };
    a->nregs = static_cast<unsigned>(sizeof(init_addrs) / sizeof(init_addrs[0]));
    for (unsigned i = 0u; i < a->nregs; ++i) {
        a->addrs[i] = init_addrs[i];
        a->regs[i] = init_vals[i];
    }
    a->clock_us = 10000ull;
}

static void test_amp_pulse(void)
{
    FakeAmp amp;
    init_fake_amp(&amp);
    ZizhanPulseOps ops = {};
    ops.context = &amp;
    ops.read = fake_amp_read;
    ops.write = fake_amp_write;
    ops.now = fake_amp_now;
    ops.uncertain = fake_amp_uncertain;
    ops.transfer = fake_amp_transfer;
    ops.dry = 1u;

    ZizhanPulseReceipt rec = {};
    uint32_t val = 0u;

    /* NULL pointer & callback guards across every function. */
    CHECK(zizhan_pulse_read(nullptr, &rec, 0x2014u, &val) == ZizhanPulseGuard);
    CHECK(zizhan_pulse_read(&ops, nullptr, 0x2014u, &val) == ZizhanPulseGuard);
    CHECK(zizhan_pulse_read(&ops, &rec, 0x2014u, nullptr) == ZizhanPulseGuard);
    CHECK(zizhan_pulse_write(nullptr, &rec, 0x2014u, 0u) == ZizhanPulseGuard);
    CHECK(zizhan_pulse_write(&ops, nullptr, 0x2014u, 0u) == ZizhanPulseGuard);
    CHECK(zizhan_pulse_patch(&ops, nullptr, 1u) == ZizhanPulseGuard);
    CHECK(zizhan_pulse_run(&ops, nullptr) == ZizhanPulseGuard);
    CHECK(zizhan_pulse_arm(&ops, nullptr) == ZizhanPulseGuard);

    /* OOB array index on fault_sticky[2] / fault_raw[2] must be rejected! */
    CHECK(zizhan_pulse_faults(&ops, &rec, 2u) == ZizhanPulseGuard);
    CHECK(zizhan_pulse_faults(&ops, &rec, UINT_MAX) == ZizhanPulseGuard);
    CHECK(zizhan_pulse_faults(&ops, nullptr, 0u) == ZizhanPulseGuard);

    /* Missing callbacks in set_level / hold_check / disarm must return ZizhanPulseGuard instead of crashing. */
    rec.patch_on = 1u;
    rec.armed = 1u;
    ZizhanPulseOps bad_ops = ops;
    bad_ops.uncertain = nullptr;
    CHECK(zizhan_pulse_set_level(&bad_ops, &rec, 1u) == ZizhanPulseGuard);
    CHECK(zizhan_pulse_hold_check(&bad_ops, &rec) == ZizhanPulseGuard);
    CHECK(zizhan_pulse_disarm(&bad_ops, &rec, 1) == ZizhanPulseGuard);
    bad_ops = ops;
    bad_ops.read = nullptr;
    CHECK(zizhan_pulse_set_level(&bad_ops, &rec, 1u) == ZizhanPulseGuard);
    CHECK(zizhan_pulse_hold_check(&bad_ops, &rec) == ZizhanPulseGuard);
    bad_ops = ops;
    bad_ops.now = nullptr;
    CHECK(zizhan_pulse_disarm(&bad_ops, &rec, 1) == ZizhanPulseGuard);

    /* Dry-mode silence invariant (zizhan_pulse_dry=1): arm -> set_level -> hold_check -> disarm = ZERO I2C writes!
     * Also verify backward clock during disarm clamps enabled_us to 0 instead of underflowing to ~UINT64_MAX. */
    std::memset(&rec, 0, sizeof(rec));
    rec.patch_on = 1u;
    ops.dry = 1u;
    ops.android_level = 1u;
    amp.writes = 0u;
    CHECK(zizhan_pulse_arm(&ops, &rec) == 0);
    CHECK(zizhan_pulse_set_level(&ops, &rec, 1u) == 0);
    CHECK(zizhan_pulse_hold_check(&ops, &rec) == 0);
    amp.backward_on_next = 1;
    CHECK(zizhan_pulse_disarm(&ops, &rec, 1) == 0);
    CHECK(amp.writes == 0u); /* CRITICAL: zero I2C writes in dry mode */
    CHECK(rec.enabled == 0u && rec.disabled == 1u && rec.complete == 1u && rec.enabled_us == 0ull);

    /* Dry-mode zizhan_pulse_run: zero I2C writes + backward clock safety. */
    std::memset(&rec, 0, sizeof(rec));
    rec.patch_on = 1u;
    amp.writes = 0u;
    amp.clock_us = 20000ull;
    CHECK(zizhan_pulse_run(&ops, &rec) == 0);
    CHECK(amp.writes == 0u && rec.enabled == 0u && rec.disabled == 1u && rec.complete == 1u);
}

/* ------------------------------------------------------------------ ZizhanAmpSha256.h, OutputPlan.h, Reset.h */
static void test_amp_sha_plan_reset(void)
{
    /* ZizhanAmpSha256.h: NULL safety, rotr(count=0/32) shift safety, FIPS 180-4 empty & "abc" vectors. */
    CHECK(zizhan_amp_sha_rotr(0x12345678u, 0u) == 0x12345678u);
    CHECK(zizhan_amp_sha_rotr(0x12345678u, 32u) == 0x12345678u);
    CHECK(zizhan_amp_sha_rotr(0x12345678u, 4u) == 0x81234567u);
    zizhan_amp_sha256(nullptr, 0u, nullptr);
    uint8_t *digest = static_cast<uint8_t *>(std::malloc(32u));
    CHECK(digest != nullptr);
    /* NULL bytes with length > 0 safely zeroes digest without dereferencing NULL. */
    std::memset(digest, 0xaau, 32u);
    zizhan_amp_sha256(nullptr, 16u, digest);
    CHECK(digest[0] == 0u && digest[31] == 0u);
    /* Empty string SHA-256 = e3b0c442...b855 */
    zizhan_amp_sha256(nullptr, 0u, digest);
    CHECK(digest[0] == 0xe3u && digest[1] == 0xb0u && digest[30] == 0xb8u && digest[31] == 0x55u);
    /* Exact-size 3-byte heap buffer "abc" -> ba7816bf...15ad */
    uint8_t *abc = static_cast<uint8_t *>(std::malloc(3u));
    CHECK(abc != nullptr);
    abc[0] = 'a';
    abc[1] = 'b';
    abc[2] = 'c';
    zizhan_amp_sha256(abc, 3u, digest);
    CHECK(digest[0] == 0xbau && digest[1] == 0x78u && digest[30] == 0x15u && digest[31] == 0xadu);
    std::free(abc);
    /* Exact-size 56-byte boundary (forces extra padding block). */
    uint8_t *b56 = static_cast<uint8_t *>(std::malloc(56u));
    CHECK(b56 != nullptr);
    std::memset(b56, 'A', 56u);
    zizhan_amp_sha256(b56, 56u, digest);
    std::free(b56);
    std::free(digest);

    /* ZizhanAmpOutputPlan.h (CLEAN): verify all 14 entries stay strictly within mask & never touch enable regs. */
    for (unsigned i = 0u; i < ZizhanOutputFields; ++i) {
        const ZizhanOutputField f = zizhan_output_fields[i];
        CHECK((f.top & ~f.mask) == 0u);
        CHECK((f.bottom & ~f.mask) == 0u);
        CHECK(f.reg != 0x2014u && f.reg != 0x2018u && f.reg != 0x4800u);
    }

    /* ZizhanAmpReset.h (CLEAN): verify foreign-owner guard, release sequence, and assert_and_retain. */
    struct FakePin {
        uint32_t cfg = 1u;
        uint32_t io = 0u;
        uint32_t read(unsigned off) const { return off == 0u ? cfg : io; }
        void write(unsigned off, uint32_t v)
        {
            if (off == 0u) {
                cfg = v;
            } else {
                io = (v & 2u) ? 3u : 0u;
            }
        }
    };
    FakePin pin;
    zizhan_amp_reset::State st;
    unsigned pauses = 0u;
    /* Foreign owner (bit11 set, bit12 clear) rejected without modifying pin. */
    pin.cfg = 1u | (1u << 11);
    CHECK(zizhan_amp_reset::release(pin, st, [&](unsigned) { ++pauses; }) == zizhan_amp_reset::ForeignOwner);
    CHECK(!st.claimed && pauses == 0u);
    /* Clean release & retain-on-exit. */
    pin.cfg = 1u;
    pin.io = 0u;
    CHECK(zizhan_amp_reset::release(pin, st, [&](unsigned us) { CHECK(us == 2100u); ++pauses; }) == zizhan_amp_reset::Ok);
    CHECK(st.claimed && st.released && pauses == 2u);
    CHECK(zizhan_amp_reset::assert_and_retain(pin, st) && !st.released);
}

int main(void)
{
    test_audio_ring();
    test_audio_capture();
    test_audio_flow_and_write();
    test_audio_service_gate();
    test_audio_tones();
    test_amp_pulse();
    test_amp_sha_plan_reset();
    std::printf("pongpower-audio-amp-asan: PASS (%d checks)\n", g_checks);
    return 0;
}
