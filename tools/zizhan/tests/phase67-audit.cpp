// SPDX-License-Identifier: BSD-2-Clause-Patent
// Phase 67 pure-host C++17 ASan/UBSan regressions for PongPower remaining drivers:
//   - ZizhanAudioBatch.c (stride overlap check)
//   - ZizhanAudioCapture.h (64-bit sample_time + i wraparound)
//   - ZizhanAudioMemory.h (failed MAP/UNMAP never resurrected to Done by late reply)
//   - ZizhanAudioStream.h (ZizhanStreamWaiting + batch timeout propagation)
//   - ZizhanVpuNalConvert.h (AVCC/HVCC Pass-2 TOCTOU re-check + Annex-B AUD/SEI keyframe param prepend)
//   - ZizhanVpuPlan.h (queue_read pkt_sz <= avail_bytes + preemption-safe final poll)
//   - ZizhanVpuDecodePlan.h (hfi_build_single_pkt overflow + push_slice underflow + final poll)
//   - ZizhanSlpiSensors.h (dimming exits user_override + step_quiesce pending_off clear + seed updates)
//   - ZizhanQmiLoc.h (clock rollback guard + cap validation before mutating stage/next_txn)

#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <vector>

#include "ZizhanAudioBatch.h"
#include "ZizhanAudioCapture.h"
#include "ZizhanAudioMemory.h"
#include "ZizhanAudioStream.h"
#include "ZizhanVpuNalConvert.h"
#include "ZizhanVpuPlan.h"
#include "ZizhanVpuDecodePlan.h"
#include "ZizhanSlpiSensors.h"
#include "ZizhanQmiLoc.h"

static void put_le32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xffu);
    p[1] = (uint8_t)((v >> 8) & 0xffu);
    p[2] = (uint8_t)((v >> 16) & 0xffu);
    p[3] = (uint8_t)((v >> 24) & 0xffu);
}

static unsigned make_mem_reply(const ZizhanMemoryState *s, uint8_t *out,
                               uint32_t op, uint32_t first, uint32_t second) {
    GprPacket p = {};
    p.src_domain = 2;
    p.dst_domain = 3;
    p.src_port = 1;
    p.dst_port = ZizhanMemoryPort;
    p.token = s->token;
    p.opcode = op;
    uint8_t payload[8] = {};
    put_le32(payload, first);
    put_le32(payload + 4, second);
    return gpr_encode(out, 512, &p, payload, op == AR_OP_MEM_MAP_DONE ? 4u : 8u);
}

static unsigned make_write_done(const ZizhanWriteState *w, uint8_t *out, uint32_t status) {
    GprPacket p = {};
    p.src_domain = 2;
    p.dst_domain = 3;
    p.src_port = ZizhanPcmShmem;
    p.dst_port = ZizhanPcmPort;
    p.token = w->token;
    p.opcode = AR_OP_WRITE_DONE;
    uint8_t payload[32] = {};
    put_le32(payload + 0, (uint32_t)w->address);
    put_le32(payload + 4, (uint32_t)(w->address >> 32));
    put_le32(payload + 8, w->handle);
    put_le32(payload + 12, status);
    return gpr_encode(out, 512, &p, payload, 32u);
}

static void test_audio_batch_stride_overlap() {
    ZizhanAudioBatch b = {};
    // count=4, bytes=16384 (> stride=0x3000=12288), 3*0x3000+0x4000=0xd000<=65536 must be rejected
    assert(zizhan_batch_init_ex(&b, 0x1f0000000ull, 0x123u, 65536u, 16384u, 480u, 4u, 100u) == 0);
    assert(b.phase == ZizhanBatchFailed && b.reason == 1u);

    // count=1 with bytes=16384 is still permitted (single slot cannot overlap itself)
    ZizhanAudioBatch b1 = {};
    assert(zizhan_batch_init_ex(&b1, 0x1f0000000ull, 0x123u, 65536u, 16384u, 512u, 1u, 100u) == 1);
    assert(b1.phase == ZizhanBatchReady);

    // Normal 4x 2880-byte batch still passes
    ZizhanAudioBatch b2 = {};
    assert(zizhan_batch_init_ex(&b2, 0x1f0000000ull, 0x123u, 65536u, 2880u, 480u, 4u, 100u) == 1);
    assert(b2.phase == ZizhanBatchReady);
}

static void test_audio_capture_wraparound() {
    ZizhanAudioCaptureControl cap = {};
    cap.magic = ZIZHAN_AUDIO_CAPTURE_MAGIC;
    cap.version = ZIZHAN_AUDIO_CAPTURE_VERSION;
    cap.rate = 48000u;
    cap.channels = ZIZHAN_AUDIO_CAPTURE_CHANNELS;
    cap.period_frames = ZIZHAN_AUDIO_PERIOD_FRAMES;
    cap.ring_frames = ZIZHAN_AUDIO_RING_FRAMES;
    cap.cap_written = 100u;
    cap.cap_seq = 2u;

    std::vector<int16_t> ring(ZIZHAN_AUDIO_RING_FRAMES, 16384);
    float dst[8] = {1.0f, 1.0f, 1.0f, 1.0f, 1.0f, 1.0f, 1.0f, 1.0f};
    // UINT64_MAX - 2 + i wraps to 0..5 for i>=3; must be zero-filled as underrun, not read ring[0..5]
    uint32_t copied = zizhan_audio_capture_read_f32(&cap, ring.data(), UINT64_MAX - 2ull, 8u, 1, dst);
    assert(copied == 0u);
    assert(cap.underruns == 1u);
    for (int i = 0; i < 8; ++i) {
        assert(dst[i] == 0.0f);
    }
}

static void test_audio_memory_no_resurrection() {
    uint8_t tx[512] = {}, rx[512] = {};
    // Path A: MAP timeout -> Failed(reason=4, waiting=0, uncertain=1), late BASIC_RESULT(MAP, 0) must be ignored
    ZizhanMemoryState s = {};
    s.address = 0x1f0000000ull;
    assert(zizhan_memory_next(&s, 100u, tx) > 0u);
    zizhan_memory_tick(&s, 2000100u);
    assert(s.phase == ZizhanMemoryFailed && s.waiting == 0u && s.uncertain == 1u && s.reason == 4u);
    unsigned len = make_mem_reply(&s, rx, GPR_OP_BASIC_RESULT, AR_OP_MEM_MAP, 0u);
    assert(zizhan_memory_receive(&s, rx, len) == 0);
    assert(s.phase == ZizhanMemoryFailed && s.uncertain == 1u && s.reason == 4u);

    // Path B: bad MAP_DONE (handle=0) -> Failed(reason=2, waiting=0), tick must not overwrite reason to 4
    ZizhanMemoryState s2 = {};
    s2.address = 0x1f0000000ull;
    assert(zizhan_memory_next(&s2, 100u, tx) > 0u);
    len = make_mem_reply(&s2, rx, AR_OP_MEM_MAP_DONE, 0u, 0u);
    assert(zizhan_memory_receive(&s2, rx, len) == -1);
    assert(s2.phase == ZizhanMemoryFailed && s2.waiting == 0u && s2.reason == 2u);
    zizhan_memory_tick(&s2, 5000000u);
    assert(s2.reason == 2u);
    len = make_mem_reply(&s2, rx, GPR_OP_BASIC_RESULT, AR_OP_MEM_MAP, 0u);
    assert(zizhan_memory_receive(&s2, rx, len) == 0);
    assert(s2.phase == ZizhanMemoryFailed && s2.uncertain == 1u);

    // Path C: UNMAP timeout -> Failed(reason=4), late BASIC_RESULT(UNMAP, 0) must not resurrect to Done
    ZizhanMemoryState s3 = {};
    s3.address = 0x1f0000000ull;
    assert(zizhan_memory_next(&s3, 100u, tx) > 0u);
    len = make_mem_reply(&s3, rx, AR_OP_MEM_MAP_DONE, 0x567u, 0u);
    assert(zizhan_memory_receive(&s3, rx, len) == 1 && s3.phase == ZizhanMemoryHeld);
    s3.phase = ZizhanMemoryUnmap;
    assert(zizhan_memory_next(&s3, 200u, tx) > 0u);
    zizhan_memory_tick(&s3, 2000200u);
    assert(s3.phase == ZizhanMemoryFailed && s3.waiting == 0u && s3.uncertain == 1u);
    len = make_mem_reply(&s3, rx, GPR_OP_BASIC_RESULT, AR_OP_MEM_UNMAP, 0u);
    assert(zizhan_memory_receive(&s3, rx, len) == 0);
    assert(s3.phase == ZizhanMemoryFailed && s3.uncertain == 1u);
}

static void test_audio_stream_waiting_and_timeout() {
    std::vector<int16_t> ring(ZizhanRingFrames * 2, 1000);
    uint8_t dma_slot[ZizhanRingPcmBytes] = {};
    uint8_t tx[512] = {}, rx[512] = {};

    // Case 1: commit transitions to Waiting; early stage is rejected without bricking stream
    ZizhanAudioStream st = {};
    assert(zizhan_stream_init(&st, 0x1f0000000ull, 0x111u, 2u, ZizhanRingFrames, 0u, 100u) == 1);
    assert(zizhan_stream_stage(&st, ring.data(), 1000u, 0u, dma_slot) == 1);
    assert(st.phase == ZizhanStreamStaged);
    assert(zizhan_stream_commit(&st, 0u, 110u, tx) > 0u);
    assert(st.phase == ZizhanStreamWaiting);
    // Staging slot 1 while slot 0 is in flight must be cleanly refused (stay Waiting, not Failed)
    assert(zizhan_stream_stage(&st, ring.data(), 2000u, 1u, dma_slot) == 0);
    assert(st.phase == ZizhanStreamWaiting);

    // Complete slot 0 -> transitions back to Ready
    unsigned rlen = make_write_done(&st.batch.write, rx, 0u);
    assert(zizhan_stream_receive(&st, rx, rlen, 150u) == 1);
    assert(st.phase == ZizhanStreamReady);

    // Complete slot 1 -> transitions to Done; out-of-range slot 2 stage refused
    assert(zizhan_stream_stage(&st, ring.data(), 2000u, 1u, dma_slot) == 1);
    assert(zizhan_stream_commit(&st, 1u, 160u, tx) > 0u);
    assert(st.phase == ZizhanStreamWaiting);
    rlen = make_write_done(&st.batch.write, rx, 0u);
    assert(zizhan_stream_receive(&st, rx, rlen, 200u) == 1);
    assert(st.phase == ZizhanStreamDone && zizhan_stream_done(&st) == 1);
    assert(zizhan_stream_stage(&st, ring.data(), 3000u, 2u, dma_slot) == 0);
    assert(st.phase == ZizhanStreamDone);

    // Case 2: batch timeout inside receive() propagates -1 and Failed
    ZizhanAudioStream st2 = {};
    assert(zizhan_stream_init(&st2, 0x1f0000000ull, 0x222u, 2u, ZizhanRingFrames, 0u, 100u) == 1);
    assert(zizhan_stream_stage(&st2, ring.data(), 1000u, 0u, dma_slot) == 1);
    assert(zizhan_stream_commit(&st2, 0u, 110u, tx) > 0u);
    uint8_t dummy[4] = {};
    assert(zizhan_stream_receive(&st2, dummy, 4u, 200000u) == -1);
    assert(st2.phase == ZizhanStreamFailed && st2.reason == ZizhanStreamBatch);
}

static void test_vpu_nal_convert_annexb_aud_keyframe() {
    ZizhanVpuNalState st = {};
    // Minimal H.264 Annex-B SPS(0x67) + PPS(0x68)
    const uint8_t extradata[] = {0, 0, 0, 1, 0x67, 0x42, 0x00, 0x1e, 0, 0, 0, 1, 0x68, 0xce, 0x3c, 0x80};
    assert(zizhan_vpu_nal_configure(&st, ZIZHAN_VPU_CODEC_H264, ZIZHAN_VPU_NAL_FMT_ANNEXB,
                                    extradata, sizeof(extradata)) == ZIZHAN_VPU_STATUS_OK);
    st.sent_params = 1; // Already sent on frame 0

    // Frame N: Annex-B AU starting with AUD (0x09) followed by IDR (0x65) without in-band SPS/PPS
    const uint8_t au[] = {0, 0, 0, 1, 0x09, 0x10, 0, 0, 0, 1, 0x65, 0x88, 0x84};
    uint8_t dst[128] = {};
    size_t out_bytes = 0;
    int is_key = 0;
    assert(zizhan_vpu_nal_to_annexb(&st, au, sizeof(au), dst, sizeof(dst), &out_bytes, &is_key) == ZIZHAN_VPU_STATUS_OK);
    assert(is_key == 1);
    assert(out_bytes == sizeof(extradata) + sizeof(au));
    assert(std::memcmp(dst, extradata, sizeof(extradata)) == 0);
}

static void test_vpu_queue_read_avail_bounds() {
    std::vector<uint8_t> uc(ZIZHAN_IRIS_UC_REGION_SIZE, 0u);
    auto *tbl = reinterpret_cast<struct qcom_iris_queue_table *>(uc.data());
    auto *h = &tbl->q_hdr[ZIZHAN_IRIS_MSG_Q];
    uint8_t *ring = uc.data() + zizhan_vpu_queue_offset(ZIZHAN_IRIS_MSG_Q);

    // Firmware advanced write_idx by 16 words (64 bytes), but packet header claims 1024 bytes!
    h->read_idx = 0u;
    h->write_idx = 16u;
    put_le32(ring, 1024u);
    uint8_t out[4096] = {};
    int rc = zizhan_vpu_queue_read(uc.data(), ZIZHAN_IRIS_MSG_Q, out, sizeof(out));
    assert(rc == -1);
    // Queue must snap read_idx to write_idx instead of advancing past write_idx
    assert(h->read_idx == 16u);

    // Valid 64-byte packet succeeds cleanly
    h->read_idx = 0u;
    h->write_idx = 16u;
    put_le32(ring, 64u);
    rc = zizhan_vpu_queue_read(uc.data(), ZIZHAN_IRIS_MSG_Q, out, sizeof(out));
    assert(rc == 64);
    assert(h->read_idx == 16u);
}

struct MockVpuMmio {
    int reads = 0;
    int delays = 0;
    uint32_t ready_after_delays = 1u;
};

static uint32_t mock_vpu_r32(void *ctx, uint32_t off) {
    auto *m = static_cast<MockVpuMmio *>(ctx);
    if (off == ZIZHAN_VPU_REG_CTRL_STATUS) {
        ++m->reads;
        return (static_cast<uint32_t>(m->delays) >= m->ready_after_delays) ? 0x1u : 0u;
    }
    return 0u;
}
static void mock_vpu_w32(void *, uint32_t, uint32_t) {}
static void mock_vpu_delay(void *ctx, uint32_t) {
    auto *m = static_cast<MockVpuMmio *>(ctx);
    ++m->delays;
}

static void test_vpu_preset_and_decode_bounds() {
    // 1. Preemption-safe final read after max_polls=1 delay in zizhan_vpu_vidc_preset_and_boot
    MockVpuMmio m;
    m.ready_after_delays = 1u;
    ZizhanVpuMmioOps ops = {&m, mock_vpu_r32, mock_vpu_w32, mock_vpu_delay};
    uint32_t status = 0u;
    int rc = zizhan_vpu_vidc_preset_and_boot(
        &ops, 0x25800000u, ZIZHAN_IRIS_UC_REGION_SIZE, 0x25900000u, 1u, &status);
    assert(rc == 0 && status == 1u && m.delays == 1 && m.reads == 2);

    // 2. zizhan_vpu_hfi_build_single_pkt rejects 32-bit wraparound payload_bytes=0xffffffc0u
    uint8_t buf[256] = {};
    uint32_t hid = 1u, pid = 1u;
    const uint8_t payload[4] = {1, 2, 3, 4};
    uint32_t n = zizhan_vpu_hfi_build_single_pkt(
        buf, sizeof(buf), 1u, &hid, &pid, 0x100u, 0u, 0u, 0u, payload, 0xffffffc0u);
    assert(n == 0u);

    // 3. zizhan_vpu_decode_push_slice rejects raw_bytes > 0x40000000u (no unsigned underflow)
    ZizhanVpuDecodeLayout ly = {};
    uint32_t cur_iova = 0x25c00000u;
    uint32_t cur_off = 0u;
    int ovf = 0;
    (void)zizhan_vpu_decode_push_slice(&ly, 0x50000000u, &cur_iova, &cur_off, &ovf);
    assert(ovf == 1 && ly.slice_count == 0u);
}

static void test_slpi_sensors_override_and_quiesce() {
    using namespace zizhan_slpi_sensors;
    // 1. User override in bright room (2000 lux) MUST exit when dimming to dark room (100 lux)
    AutoBrightness ab;
    uint32_t target = 0u;
    // Seed at 2000 lux (2,000,000 ml)
    (void)step_autobright(ab, 2000000, 1000u, 1000u, &target);
    assert(ab.seeded);
    // Simulate manual user override (+200 DBV)
    assert(!step_autobright(ab, 2000000, target + 200u, 2000u, &target));
    assert(ab.user_override);
    // Mild dim (1000 lux = 2x darker, < 4x) keeps user override
    assert(!step_autobright(ab, 1000000, target + 200u, 3000u, &target));
    assert(ab.user_override);
    // Strong dim (100 lux = 20x darker, >= 4x) MUST exit user_override!
    (void)step_autobright(ab, 100000, target + 200u, 4000u, &target);
    assert(!ab.user_override);

    // 2. Seed returning false (within 24 DBV) must not inflate updates or misreport last_set_bl
    AutoBrightness ab2;
    uint32_t want0 = lux_to_dbv(100000);
    bool applied = step_autobright(ab2, 100000, want0 + 5u, 1000u, &target);
    assert(!applied);
    assert(ab2.updates == 0u && ab2.last_set_bl == want0 + 5u);

    // 3. step_quiesce clears pending_off when disabled mid-debounce
    QuiesceState q;
    assert(step_quiesce(q, true, 0, 1000u) == QuiesceAction::None);
    assert(q.pending_off);
    assert(step_quiesce(q, false, 0, 1200u) == QuiesceAction::None);
    assert(!q.pending_off);
    // Re-enabling at t=5000 must start fresh 500ms debounce, not immediately Pause
    assert(step_quiesce(q, true, 0, 5000u) == QuiesceAction::None);
    assert(q.pending_off && q.off_since_ms == 5000u && !q.quiesced);
}

static void test_qmi_loc_rollback_and_cap() {
    ZizhanQmiLoc loc = {};
    zizhan_qmi_loc_init(&loc);
    loc.stage_since_ms = 1000u;
    uint8_t tiny[4] = {};
    uint32_t out_len = 0u;
    // Insufficient cap in IDLE must NOT advance stage or next_txn
    assert(zizhan_qmi_loc_step(&loc, 1000u, tiny, sizeof(tiny), &out_len) == 0);
    assert(loc.stage == ZIZHAN_QMI_LOC_STAGE_IDLE && loc.next_txn == 1u);

    uint8_t buf[128] = {};
    assert(zizhan_qmi_loc_step(&loc, 1000u, buf, sizeof(buf), &out_len) == 1 && out_len > 0u);
    assert(loc.stage == ZIZHAN_QMI_LOC_STAGE_WAIT_REG && loc.next_txn == 2u);

    // Clock rollback (now_ms=500 < stage_since_ms=1000) must NOT underflow and trigger immediate retry!
    assert(zizhan_qmi_loc_step(&loc, 500u, buf, sizeof(buf), &out_len) == 0);
    assert(loc.reg_retries == 0u && loc.stage_since_ms == 500u);

    // Advance into WAIT_MODE with insufficient cap must NOT mutate stage
    loc.reg_ok = 1u;
    assert(zizhan_qmi_loc_step(&loc, 600u, tiny, sizeof(tiny), &out_len) == 0);
    assert(loc.stage == ZIZHAN_QMI_LOC_STAGE_WAIT_REG && loc.next_txn == 2u);

    // Sufficient cap enters WAIT_MODE; rollback there must NOT jump to WAIT_START
    assert(zizhan_qmi_loc_step(&loc, 600u, buf, sizeof(buf), &out_len) == 1);
    assert(loc.stage == ZIZHAN_QMI_LOC_STAGE_WAIT_MODE);
    assert(zizhan_qmi_loc_step(&loc, 100u, buf, sizeof(buf), &out_len) == 0);
    assert(loc.stage == ZIZHAN_QMI_LOC_STAGE_WAIT_MODE && loc.stage_since_ms == 100u);
}

int main() {
    test_audio_batch_stride_overlap();
    test_audio_capture_wraparound();
    test_audio_memory_no_resurrection();
    test_audio_stream_waiting_and_timeout();
    test_vpu_nal_convert_annexb_aud_keyframe();
    test_vpu_queue_read_avail_bounds();
    test_vpu_preset_and_decode_bounds();
    test_slpi_sensors_override_and_quiesce();
    test_qmi_loc_rollback_and_cap();
    std::printf("PASS phase67-audit C++17 ASan/UBSan (9/9 suites)\n");
    return 0;
}
