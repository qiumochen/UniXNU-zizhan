/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3 (VPU-03b-1): Host ASan/UBSan regression suite for ZizhanVpuServiceProto.h
 * (ZizhanVpuAbi.h, ZizhanVpuNalConvert.h, ZizhanVpuMultiPlan.h), ArmSmmu4KLive per-session
 * mapping/unmapping & failure quarantine, abnormal clientClose teardown, 1500 ms idle
 * two-phase Step 10 autosuspend, and ZizhanSleep WillSleep preemption. */

#include <assert.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ZizhanVpuServiceProto.h"
#include "../../ArmDTPlatform/ZizhanSleepPlan.h"
#include "../../PongAdreno/ArmSmmu4K/ArmSmmu4KLive.h"

/* =========================================================================
 * 1. ABI Structure Sizes, Selector Shapes, Ring Bounds & 1080p60 Budget Gate
 * ========================================================================= */

static void test_abi_and_budget_gates(void) {
    assert(sizeof(ZizhanVpuOpenArgs) == 32u);
    assert(sizeof(ZizhanVpuOpenOut) == 32u);
    assert(sizeof(ZizhanVpuConfigArgs) == 1088u);
    assert(sizeof(ZizhanVpuDecodeArgs) == 64u);
    assert(sizeof(ZizhanVpuDecodeOut) == 96u);
    assert(sizeof(ZizhanVpuFlushArgs) == 16u);
    assert(sizeof(ZizhanVpuFlushOut) == 32u);
    assert(sizeof(ZizhanVpuStatsOut) == 256u);

    /* Exact selector shape validation */
    assert(zizhan_vpu_validate_selector_io(ZizhanVpuSelOpenSession, 0u, 32u, 0u, 32u) == ZIZHAN_VPU_STATUS_OK);
    assert(zizhan_vpu_validate_selector_io(ZizhanVpuSelConfigure, 0u, 1088u, 1u, 0u) == ZIZHAN_VPU_STATUS_OK);
    assert(zizhan_vpu_validate_selector_io(ZizhanVpuSelDecodeFrame, 0u, 64u, 0u, 96u) == ZIZHAN_VPU_STATUS_OK);
    assert(zizhan_vpu_validate_selector_io(ZizhanVpuSelFlush, 0u, 16u, 0u, 32u) == ZIZHAN_VPU_STATUS_OK);
    assert(zizhan_vpu_validate_selector_io(ZizhanVpuSelCloseSession, 1u, 0u, 0u, 0u) == ZIZHAN_VPU_STATUS_OK);
    assert(zizhan_vpu_validate_selector_io(ZizhanVpuSelQueryStats, 1u, 0u, 0u, 256u) == ZIZHAN_VPU_STATUS_OK);

    /* Reject invalid selectors & mismatched scalar/struct sizes */
    assert(zizhan_vpu_validate_selector_io(6u, 0u, 0u, 0u, 0u) == ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED);
    assert(zizhan_vpu_validate_selector_io(0xffffffffu, 0u, 0u, 0u, 0u) == ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED);
    assert(zizhan_vpu_validate_selector_io(ZizhanVpuSelOpenSession, 1u, 32u, 0u, 32u) == ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vpu_validate_selector_io(ZizhanVpuSelConfigure, 0u, 1087u, 1u, 0u) == ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vpu_validate_selector_io(ZizhanVpuSelDecodeFrame, 0u, 64u, 0u, 64u) == ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vpu_validate_selector_io(ZizhanVpuSelQueryStats, 0u, 0u, 0u, 256u) == ZIZHAN_VPU_STATUS_ERR_BAD_ARG);

    /* Ring slice overflow & out-of-bounds checks */
    assert(zizhan_vpu_validate_ring_slice(0u, 106u, ZIZHAN_VPU_INPUT_RING_BYTES, ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT) ==
           ZIZHAN_VPU_STATUS_OK);
    assert(zizhan_vpu_validate_ring_slice(3u * 1024u * 1024u, 1024u * 1024u, ZIZHAN_VPU_INPUT_RING_BYTES, 0u) ==
           ZIZHAN_VPU_STATUS_OK);
    assert(zizhan_vpu_validate_ring_slice(0u, 0u, ZIZHAN_VPU_INPUT_RING_BYTES, ZIZHAN_VPU_DEC_FLAG_EOS) ==
           ZIZHAN_VPU_STATUS_OK);
    assert(zizhan_vpu_validate_ring_slice(0u, 0u, ZIZHAN_VPU_INPUT_RING_BYTES, 0u) ==
           ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vpu_validate_ring_slice(ZIZHAN_VPU_INPUT_RING_BYTES - 16u, 32u, ZIZHAN_VPU_INPUT_RING_BYTES, 0u) ==
           ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vpu_validate_ring_slice(0xffffffffu, 16u, ZIZHAN_VPU_INPUT_RING_BYTES, 0u) ==
           ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vpu_validate_ring_slice(0u, ZIZHAN_VPU_INPUT_SLOT_BYTES + 1u, ZIZHAN_VPU_INPUT_RING_BYTES, 0u) ==
           ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vpu_validate_ring_slice(0u, 64u, ZIZHAN_VPU_INPUT_RING_BYTES, 0x8000u) ==
           ZIZHAN_VPU_STATUS_ERR_BAD_ARG);

    /* 1920x1088@60 hardware admission budget checks */
    uint64_t est = 0ULL;
    assert(zizhan_vpu_decode_budget_allow(ZIZHAN_VPU_CODEC_H264, 128u, 128u, 30u, 1u, 0u, 0ULL, &est) ==
           ZIZHAN_VPU_STATUS_OK && est > 0ULL);
    assert(zizhan_vpu_decode_budget_allow(ZIZHAN_VPU_CODEC_H264, 1920u, 1080u, 60000u, 1001u, 1u, est, &est) ==
           ZIZHAN_VPU_STATUS_OK);
    assert(zizhan_vpu_decode_budget_allow(ZIZHAN_VPU_CODEC_HEVC, 1920u, 1088u, 60u, 1u, 0u, 0ULL, &est) ==
           ZIZHAN_VPU_STATUS_OK);

    /* Reject > 1920x1088, > 60 fps (including fractional 6001/100 = 60.01 fps!), odd dims, div-by-zero, concurrency */
    assert(zizhan_vpu_decode_budget_allow(ZIZHAN_VPU_CODEC_H264, 3840u, 2160u, 30u, 1u, 0u, 0ULL, NULL) ==
           ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED);
    assert(zizhan_vpu_decode_budget_allow(ZIZHAN_VPU_CODEC_H264, 1922u, 1080u, 30u, 1u, 0u, 0ULL, NULL) ==
           ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED);
    assert(zizhan_vpu_decode_budget_allow(ZIZHAN_VPU_CODEC_H264, 1920u, 1090u, 30u, 1u, 0u, 0ULL, NULL) ==
           ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED);
    assert(zizhan_vpu_decode_budget_allow(ZIZHAN_VPU_CODEC_H264, 1920u, 1080u, 61u, 1u, 0u, 0ULL, NULL) ==
           ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED);
    assert(zizhan_vpu_decode_budget_allow(ZIZHAN_VPU_CODEC_H264, 1920u, 1080u, 6001u, 100u, 0u, 0ULL, NULL) ==
           ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED);
    assert(zizhan_vpu_decode_budget_allow(ZIZHAN_VPU_CODEC_H264, 129u, 128u, 30u, 1u, 0u, 0ULL, NULL) ==
           ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vpu_decode_budget_allow(ZIZHAN_VPU_CODEC_H264, 128u, 128u, 30u, 0u, 0u, 0ULL, NULL) ==
           ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vpu_decode_budget_allow(99u, 128u, 128u, 30u, 1u, 0u, 0ULL, NULL) ==
           ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED);
    assert(zizhan_vpu_decode_budget_allow(
               ZIZHAN_VPU_CODEC_H264, 128u, 128u, 30u, 1u, ZIZHAN_VPU_MAX_HW_SESSIONS, 0ULL, NULL) ==
           ZIZHAN_VPU_STATUS_ERR_BUSY);
}

/* =========================================================================
 * 2. AVCC / HVCC -> Annex-B Converter & Adversarial Malformed Input Tests
 * ========================================================================= */

static void test_nal_converter(void) {
    ZizhanVpuNalState nal;
    uint8_t out[4096];
    size_t out_len = 0u;
    int is_key = 0;

    /* Valid avcC + 8-frame AVCC sequence -> exact match with canonical Annex-B vectors! */
    assert(zizhan_vpu_nal_configure(
               &nal, ZIZHAN_VPU_CODEC_H264, ZIZHAN_VPU_NAL_FMT_AVCC,
               kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC)) == ZIZHAN_VPU_STATUS_OK);
    assert(nal.nal_length_bytes == 4u && nal.param_bytes == 35u);

    for (uint32_t i = 0u; i < 8u; ++i) {
        const ZizhanVpuTestFrameVec *v = &kZizhanVpuH264MultiVecs[i];
        assert(zizhan_vpu_nal_to_annexb(
                   &nal, v->avcc, v->avcc_bytes, out, sizeof(out), &out_len, &is_key) ==
               ZIZHAN_VPU_STATUS_OK);
        assert(is_key == (int)v->is_idr);
        assert(out_len == v->annexb_bytes);
        assert(memcmp(out, v->annexb, out_len) == 0);
    }

    /* 1-byte and 2-byte AVCC length prefix support */
    {
        uint8_t avcc_1b[sizeof(kZizhanVpuSampleAvcC)];
        memcpy(avcc_1b, kZizhanVpuSampleAvcC, sizeof(avcc_1b));
        avcc_1b[4] = 0xfcu; /* lengthSizeMinusOne = 0 -> 1 byte */
        assert(zizhan_vpu_nal_configure(
                   &nal, ZIZHAN_VPU_CODEC_H264, ZIZHAN_VPU_NAL_FMT_AVCC,
                   avcc_1b, sizeof(avcc_1b)) == ZIZHAN_VPU_STATUS_OK);
        assert(nal.nal_length_bytes == 1u);

        uint8_t sample_1b[128];
        const uint32_t slice_len = kZizhanVpuH264MultiVecs[0].avcc_bytes - 4u;
        sample_1b[0] = (uint8_t)slice_len;
        memcpy(sample_1b + 1u, kZizhanVpuH264MultiVecs[0].avcc + 4u, slice_len);
        assert(zizhan_vpu_nal_to_annexb(
                   &nal, sample_1b, 1u + slice_len, out, sizeof(out), &out_len, &is_key) ==
               ZIZHAN_VPU_STATUS_OK);
        assert(out_len == kZizhanVpuH264MultiVecs[0].annexb_bytes);
        assert(memcmp(out, kZizhanVpuH264MultiVecs[0].annexb, out_len) == 0);
    }

    /* Valid hvcC + HVCC -> canonical Annex-B match */
    assert(zizhan_vpu_nal_configure(
               &nal, ZIZHAN_VPU_CODEC_HEVC, ZIZHAN_VPU_NAL_FMT_HVCC,
               kZizhanVpuSampleHvcC, sizeof(kZizhanVpuSampleHvcC)) == ZIZHAN_VPU_STATUS_OK);
    assert(nal.nal_length_bytes == 4u && nal.param_bytes > 60u);
    assert(zizhan_vpu_nal_to_annexb(
               &nal, kZizhanVpuHevcAu0Hvcc, sizeof(kZizhanVpuHevcAu0Hvcc),
               out, sizeof(out), &out_len, &is_key) == ZIZHAN_VPU_STATUS_OK);
    assert(is_key == 1 && out_len == sizeof(kZizhanVpuHevcAu0AnnexB));
    assert(memcmp(out, kZizhanVpuHevcAu0AnnexB, out_len) == 0);
    assert(zizhan_vpu_nal_to_annexb(
               &nal, kZizhanVpuHevcAu1Hvcc, sizeof(kZizhanVpuHevcAu1Hvcc),
               out, sizeof(out), &out_len, &is_key) == ZIZHAN_VPU_STATUS_OK);
    assert(is_key == 0 && out_len == sizeof(kZizhanVpuHevcAu1AnnexB));
    assert(memcmp(out, kZizhanVpuHevcAu1AnnexB, out_len) == 0);

    /* Adversarial malformed avcC / hvcC & length-overflow attacks */
    {
        uint8_t bad_avcc[sizeof(kZizhanVpuSampleAvcC)];
        memcpy(bad_avcc, kZizhanVpuSampleAvcC, sizeof(bad_avcc));
        bad_avcc[4] = 0xfeu; /* lengthSizeMinusOne = 2 -> illegal 3-byte NAL length! */
        assert(zizhan_vpu_nal_configure(
                   &nal, ZIZHAN_VPU_CODEC_H264, ZIZHAN_VPU_NAL_FMT_AVCC,
                   bad_avcc, sizeof(bad_avcc)) == ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT);

        /* Truncated SPS length inside avcC */
        memcpy(bad_avcc, kZizhanVpuSampleAvcC, sizeof(bad_avcc));
        bad_avcc[6] = 0x07u;
        bad_avcc[7] = 0xffu;
        assert(zizhan_vpu_nal_configure(
                   &nal, ZIZHAN_VPU_CODEC_H264, ZIZHAN_VPU_NAL_FMT_AVCC,
                   bad_avcc, sizeof(bad_avcc)) == ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT);

        /* Oversized 0xffffffff 4-byte NAL length prefix attack (must not wrap 32-bit pos + len!) */
        assert(zizhan_vpu_nal_configure(
                   &nal, ZIZHAN_VPU_CODEC_H264, ZIZHAN_VPU_NAL_FMT_AVCC,
                   kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC)) == ZIZHAN_VPU_STATUS_OK);
        const uint8_t ovf_pkt[8] = {0xffu, 0xffu, 0xffu, 0xffu, 0x65u, 0x88u, 0x00u, 0x00u};
        assert(zizhan_vpu_nal_to_annexb(&nal, ovf_pkt, sizeof(ovf_pkt), out, sizeof(out), &out_len, NULL) ==
               ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT);

        /* Zero-length NAL attack */
        const uint8_t zero_pkt[4] = {0x00u, 0x00u, 0x00u, 0x00u};
        assert(zizhan_vpu_nal_to_annexb(&nal, zero_pkt, sizeof(zero_pkt), out, sizeof(out), &out_len, NULL) ==
               ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT);

        /* forbidden_zero_bit == 1 attack */
        const uint8_t fbit_pkt[6] = {0x00u, 0x00u, 0x00u, 0x02u, 0xe5u, 0x88u};
        assert(zizhan_vpu_nal_to_annexb(&nal, fbit_pkt, sizeof(fbit_pkt), out, sizeof(out), &out_len, NULL) ==
               ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT);

        /* Output capacity 1 byte too small -> cleanly rejected without buffer write overflow */
        assert(zizhan_vpu_nal_to_annexb(
                   &nal, kZizhanVpuH264Au0Avcc, sizeof(kZizhanVpuH264Au0Avcc),
                   out, sizeof(kZizhanVpuH264Au0AnnexB) - 1u, &out_len, NULL) ==
               ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT);

        /* Annex-B first frame with P-slice only and no extradata -> rejected */
        assert(zizhan_vpu_nal_configure(
                   &nal, ZIZHAN_VPU_CODEC_H264, ZIZHAN_VPU_NAL_FMT_ANNEXB, NULL, 0u) ==
               ZIZHAN_VPU_STATUS_OK);
        assert(zizhan_vpu_nal_to_annexb(
                   &nal, kZizhanVpuH264Au1AnnexB, sizeof(kZizhanVpuH264Au1AnnexB),
                   out, sizeof(out), &out_len, NULL) == ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT);
    }
}

/* =========================================================================
 * 3. ArmSmmu4KLive Dual-Session Dynamic Mapping, Unmap & Quarantine Guard
 * ========================================================================= */

typedef struct {
    uint8_t regs[0x200000];
    uint64_t *table_mem;
    size_t table_pages;
    int fail_tlb_sync;
} MockSmmuHw;

static int mock_smmu_rd32(void *c, size_t off, uint32_t *out) {
    MockSmmuHw *m = (MockSmmuHw *)c;
    if (off + 4u > sizeof(m->regs)) {
        return 1;
    }
    if (off >= 0x100000u && (off & 0xfffu) == 0x7f4u) {
        /* CBn_TLBSTATUS (+0x7f4): SACTIVE (bit 0) == 1 when simulating stuck TLB sync */
        *out = m->fail_tlb_sync ? 1u : 0u;
        return 0;
    }
    memcpy(out, m->regs + off, 4u);
    return 0;
}

static int mock_smmu_rd64(void *c, size_t off, uint64_t *out) {
    MockSmmuHw *m = (MockSmmuHw *)c;
    if (off + 8u > sizeof(m->regs)) {
        return 1;
    }
    memcpy(out, m->regs + off, 8u);
    return 0;
}

static int mock_smmu_wr32(void *c, size_t off, uint32_t v) {
    MockSmmuHw *m = (MockSmmuHw *)c;
    if (off + 4u > sizeof(m->regs)) {
        return 1;
    }
    if (off >= 0x100000u && (off & 0xfffu) == 0x058u) {
        /* CBn_FSR (+0x58) is Write-1-to-Clear in SMMUv2 hardware */
        uint32_t cur = 0u;
        memcpy(&cur, m->regs + off, 4u);
        cur &= ~v;
        memcpy(m->regs + off, &cur, 4u);
        return 0;
    }
    memcpy(m->regs + off, &v, 4u);
    return 0;
}

static int mock_smmu_wr64(void *c, size_t off, uint64_t v) {
    MockSmmuHw *m = (MockSmmuHw *)c;
    if (off + 8u > sizeof(m->regs)) {
        return 1;
    }
    memcpy(m->regs + off, &v, 8u);
    return 0;
}

static int mock_smmu_barrier(void *c) {
    (void)c;
    return 0;
}

static int mock_publish_page(void *c, volatile uint64_t *page, size_t bytes) {
    MockSmmuHw *m = (MockSmmuHw *)c;
    if (!page || bytes != 4096u) {
        return 1;
    }
    const uintptr_t base = (uintptr_t)m->table_mem;
    const uintptr_t at = (uintptr_t)page;
    if (at < base || at + bytes > base + m->table_pages * 4096u) {
        return 1;
    }
    return 0;
}

static void test_smmu_live_and_quarantine(void) {
    MockSmmuHw *hw = (MockSmmuHw *)calloc(1u, sizeof(*hw));
    assert(hw != NULL);
    hw->table_pages = ZIZHAN_VPU_SMMU_TABLE_PAGES;
    hw->table_mem = (uint64_t *)aligned_alloc(4096u, hw->table_pages * 4096u);
    assert(hw->table_mem != NULL);
    memset(hw->table_mem, 0, hw->table_pages * 4096u);

    /* Configure mock SMMUv2 ID0/ID1/ID2 matching SM8475 APPS SMMU (36-bit OAS, 4K granule, S1TS) */
    const uint32_t id0 = (1u << 30) /* S1TS */ | (1u << 8) /* EXIDS */ | 120u;
    const uint32_t id1 = (7u << 28) /* NUMPAGENDXB=7 -> 256 pages */ | 72u /* 72 CBs */;
    const uint32_t id2_real = (1u << 4) | (5u << 8) | (1u << 12); /* OAS=36, UBS=48, PTFS_4K */
    mock_smmu_wr32(hw, 0x20u, id0);
    mock_smmu_wr32(hw, 0x24u, id1);
    mock_smmu_wr32(hw, 0x28u, id2_real);

    const uint64_t table_pa = 0x90000000ULL;
    ArmSmmu4KLiveArena arena = {
        {32u, 36u, table_pa, (size_t)(ZIZHAN_VPU_SMMU_APERTURE_BYTES / 4096ULL)},
        ZIZHAN_VPU_SMMU_APERTURE_BASE,
        ZIZHAN_VPU_SMMU_APERTURE_BYTES,
        0u,
        hw->table_mem,
        hw->table_pages,
        NULL,
        0u
    };
    ArmSmmu4KLiveState state;
    memset(&state, 0, sizeof(state));
    assert(ArmSmmu4KLivePrepare(&arena, &state) == ArmSmmu4KSuccess);

    ArmSmmu4KContextConfig cc;
    memset(&cc, 0, sizeof(cc));
    cc.lower = &arena.config;
    cc.lower_tables = &state.tables;
    cc.id0 = id0;
    cc.id2 = id2_real;
    cc.asid = ZIZHAN_VPU_ASID;
    cc.coherent_walk = 1u;
    cc.polled_faults = 1u;
    cc.ignore_top_byte = 1u;
    cc.shared_asid = 1u;

    ArmSmmu4KIo io = {hw, sizeof(hw->regs), mock_smmu_rd32, mock_smmu_rd64, mock_smmu_wr32, mock_smmu_wr64, mock_smmu_barrier, 1u};
    ArmSmmu4KProgramResult prog;
    assert(ArmSmmu4KProgramDisabledContext(&io, 71u, &cc, 256u, &prog) == ArmSmmu4KSuccess);

    /* Build layouts for Session 0 (128x128) and Session 1 (1920x1080) */
    ZizhanVpuMultiLayout *ly0 = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly0));
    ZizhanVpuMultiLayout *ly1 = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly1));
    assert(ly0 && ly1);
    assert(zizhan_vpu_multi_layout_init(ly0, 0u, 128u, 128u, 8u) == 0);
    assert(zizhan_vpu_multi_layout_init(ly1, 1u, 1920u, 1080u, 8u) == 0);
    assert(zizhan_vpu_multi_layout_valid(ly0) == 1);
    assert(zizhan_vpu_multi_layout_valid(ly1) == 1);

    const ZizhanVpuPhysRange in0 = {0xa0000000ULL, ly0->input_backing_bytes};
    const ZizhanVpuPhysRange dec0 = {0xa1000000ULL, ly0->decode_backing_bytes};
    ZizhanVpuIovaPhysSpan spans0[64];
    uint32_t cnt0 = 0u;
    assert(zizhan_vpu_multi_build_iova_spans(ly0, &in0, 1u, &dec0, 1u, spans0, 64u, &cnt0) == 0);
    assert(cnt0 == ly0->slice_count);

    ArmSmmu4KRange r0[64];
    for (uint32_t i = 0u; i < cnt0; ++i) {
        r0[i].iova = spans0[i].iova;
        r0[i].physical = spans0[i].pa;
        r0[i].bytes = spans0[i].bytes;
        r0[i].permissions = ArmSmmu4KRead | ArmSmmu4KWrite;
        r0[i].writeback = 0u;
        r0[i].shareability = 2u;
    }

    ArmSmmu4KLiveVisibility vis = {hw, mock_publish_page};
    ArmSmmu4KLiveRegion lower = {&arena, &state, NULL, 0u};
    ArmSmmu4KLiveResult lres;
    assert(ArmSmmu4KLiveMapContextBatchExclusive(
               &io, 71u, &cc, &lower, NULL, 0u, &vis, r0, cnt0, 256u, &lres) == ArmSmmu4KSuccess);
    assert(lres.complete == 1u && lres.must_retain_resources == 0u);

    /* Clean unmap of Session 0 succeeds with translation_removed == 1 and must_retain == 0 */
    lower.ranges = r0;
    lower.count = cnt0;
    assert(ArmSmmu4KLiveUpdateContextBatch(
               &io, 71u, &cc, &lower, NULL, 0u, &vis, r0, cnt0, 0u, 256u, &lres) == ArmSmmu4KSuccess);
    assert(lres.translation_removed == 1u && lres.must_retain_resources == 0u);

    /* Re-map Session 0, then inject TLB sync timeout during unmap -> MUST poison & retain resources! */
    lower.ranges = NULL;
    lower.count = 0u;
    assert(ArmSmmu4KLiveMapContextBatchExclusive(
               &io, 71u, &cc, &lower, NULL, 0u, &vis, r0, cnt0, 256u, &lres) == ArmSmmu4KSuccess);

    hw->fail_tlb_sync = 1;
    lower.ranges = r0;
    lower.count = cnt0;
    const ArmSmmu4KStatus fail_st = ArmSmmu4KLiveUpdateContextBatch(
        &io, 71u, &cc, &lower, NULL, 0u, &vis, r0, cnt0, 0u, 8u, &lres);
    assert(fail_st != ArmSmmu4KSuccess);
    assert(state.poisoned == 1u);
    assert(lres.must_retain_resources == 1u);

    /* [P0-3] Verify mid-batch map failure (descriptor_writes > 0) & close/teardown quarantine predicates! */
    memset(&state, 0, sizeof(state));
    memset(hw->table_mem, 0, hw->table_pages * 4096u);
    assert(ArmSmmu4KLivePrepare(&arena, &state) == ArmSmmu4KSuccess);
    hw->fail_tlb_sync = 1; /* TLB sync fails AFTER leaf PTEs are written into live tables! */
    lower.ranges = NULL;
    lower.count = 0u;
    const ArmSmmu4KStatus map_fail_st = ArmSmmu4KLiveMapContextBatchExclusive(
        &io, 71u, &cc, &lower, NULL, 0u, &vis, r0, cnt0, 8u, &lres);
    assert(map_fail_st != ArmSmmu4KSuccess);
    assert(lres.descriptor_writes > 0u);
    assert(zizhan_vpu_smmu_map_failure_requires_quarantine(
               (int)state.poisoned, lres.must_retain_resources, lres.descriptor_writes) == 1);
    assert(zizhan_vpu_smmu_map_failure_requires_quarantine(0, 0u, 0u) == 0);
    assert(zizhan_vpu_smmu_map_failure_requires_quarantine(0, 0u, 1u) == 1);

    /* [P0-3b] Close fault containment: lone session powers off hardware first; peer session quarantines DMA */
    assert(zizhan_vpu_close_fault_action(ZIZHAN_VPU_STATUS_OK, 0, 0, 0) == ZIZHAN_VPU_CLOSE_FAULT_NONE);
    assert(zizhan_vpu_close_fault_action(ZIZHAN_VPU_STATUS_ERR_TIMEOUT, 0, 0, 0) ==
           ZIZHAN_VPU_CLOSE_FAULT_POWER_OFF_NOW);
    assert(zizhan_vpu_close_fault_action(ZIZHAN_VPU_STATUS_ERR_TIMEOUT, 0, 0, 1) ==
           ZIZHAN_VPU_CLOSE_FAULT_QUARANTINE_SESSION);
    assert(zizhan_vpu_close_fault_action(ZIZHAN_VPU_STATUS_OK, 1, 0, 0) ==
           ZIZHAN_VPU_CLOSE_FAULT_POWER_OFF_NOW);
    assert(zizhan_vpu_close_fault_action(ZIZHAN_VPU_STATUS_OK, 0, 1, 1) ==
           ZIZHAN_VPU_CLOSE_FAULT_QUARANTINE_SESSION);

    /* [P0-3c] Mid-program ArmSmmu4KProgramDisabledContext failure sets cb_active/retain_tables -> MUST enter teardown */
    assert(zizhan_vpu_hw_smmu_needs_teardown(0, 0, 0, 0u, 0u, 0u) == 0);
    assert(zizhan_vpu_hw_smmu_needs_teardown(0, 0, 0, 0u, 1u, 0u) == 1);
    assert(zizhan_vpu_hw_smmu_needs_teardown(0, 0, 0, 0u, 0u, 1u) == 1);

    free(ly0);
    free(ly1);
    free(hw->table_mem);
    free(hw);
}

/* =========================================================================
 * 4. Mock Iris2 Firmware Engine: Multi-Frame, DynamicIpsc, Crash & 1500ms PM
 * ========================================================================= */

typedef struct {
    uint32_t regs[0x40000];
    uint8_t *uc_mem;
    uint8_t *in_ring;
    uint8_t *dec_mem;
    const ZizhanVpuMultiLayout *ly;

    uint32_t fw_hdr_id;
    uint32_t fw_pkt_id;
    uint32_t open_sid;
    int      decode_order;
    int      sent_first_ipsc;
    int      inject_dynamic_ipsc_at;
    uint32_t cur_w;
    uint32_t cur_h;

    uint32_t reg_bank_sz[2][4];
    int      bank_active[2];
    uint32_t delayed_rel_count;
    uint64_t dyn_dpb_iova[64];

    uint32_t free_raw_slots[64];
    uint32_t free_raw_count;

    /* Pending reorder queue for DISPLAY_ORDER simulation */
    struct {
        int valid;
        uint64_t tag;
        uint8_t y, u, v;
        int is_idr;
    } reorder_q[8];
    uint32_t reorder_count;
    uint32_t frames_decoded_hw;
    uint32_t drain_cmd_count;
    uint32_t resume_cmd_count;
    int      ipsc_paused;
    int      stall_drain;
    uint32_t delay_calls;
    uint32_t delay_first_frame_polls;

    /* [P0-1], [P0-2] & [P2-1] Observable hooks */
    uint32_t clean_poc_calls;
    const volatile void *last_clean_va;
    size_t last_clean_len;
    int irq_watchdog_latched;
    int sleep_in_progress_flag;
    uint32_t a2h_clr_writes;
    uint32_t persistent_spurious_intr;
} MockIris2Fw;

static void mock_fw_push_msg(MockIris2Fw *fw, uint32_t sid, uint32_t type,
                             uint32_t flags, uint32_t pay_info, uint32_t port,
                             const void *pay, uint32_t pay_bytes) {
    uint8_t pkt[512];
    const uint32_t n = zizhan_vpu_hfi_build_single_pkt(
        pkt, sizeof(pkt), sid, &fw->fw_hdr_id, &fw->fw_pkt_id,
        type, flags, pay_info, port, (const uint8_t *)pay, pay_bytes);
    assert(n > 0u);

    volatile struct qcom_iris_queue_table *tbl =
        (volatile struct qcom_iris_queue_table *)(uintptr_t)fw->uc_mem;
    volatile struct qcom_iris_queue_header *h = &tbl->q_hdr[ZIZHAN_IRIS_MSG_Q];
    uint8_t *ring = fw->uc_mem + zizhan_vpu_queue_offset(ZIZHAN_IRIS_MSG_Q);
    const uint32_t wr_byte = h->write_idx * 4u;
    assert(wr_byte + n < ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE);
    memcpy(ring + wr_byte, pkt, n);
    h->write_idx = (wr_byte + n) / 4u;
    fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] |= ZIZHAN_VPU_WRAPPER_INTR_A2H;
}

static void mock_fw_emit_frame(MockIris2Fw *fw, uint64_t tag, uint8_t y, uint8_t u, uint8_t v, int is_idr) {
    assert(fw->free_raw_count > 0u);
    const uint32_t slot = fw->free_raw_slots[0];
    for (uint32_t i = 1u; i < fw->free_raw_count; ++i) {
        fw->free_raw_slots[i - 1u] = fw->free_raw_slots[i];
    }
    fw->free_raw_count--;

    const uint32_t dst_w = zizhan_vpu_align_u32(fw->cur_w, 128u);
    const uint32_t dst_h = zizhan_vpu_align_u32(fw->cur_h, 32u);
    const uint32_t raw_sz = zizhan_vpu_h264d_raw_nv12_size(dst_w, dst_h);
    uint8_t *dst = fw->dec_mem + fw->ly->raw[slot].backing_offset;
    memset(dst, y, dst_w * dst_h);
    uint8_t *uv = dst + dst_w * dst_h;
    for (uint32_t i = 0u; i < (dst_w * (dst_h / 2u)) / 2u; ++i) {
        uv[2u * i] = u;
        uv[2u * i + 1u] = v;
    }

    const uint32_t pic = is_idr ? ZIZHAN_HFI_PICTURE_IDR : 0x2u;
    uint8_t pic_pay[4];
    zizhan_vpu_le32_put(pic_pay, pic);
    mock_fw_push_msg(fw, fw->open_sid, ZIZHAN_HFI_PROP_PICTURE_TYPE,
                     ZIZHAN_HFI_FW_FLAGS_INFORMATION, ZIZHAN_HFI_PAYLOAD_U32,
                     ZIZHAN_HFI_PORT_RAW, pic_pay, 4u);

    struct zizhan_hfi_buffer rb;
    memset(&rb, 0, sizeof(rb));
    rb.type = ZIZHAN_HFI_BUFFER_RAW;
    rb.index = slot;
    rb.base_address = fw->ly->raw[slot].iova;
    rb.buffer_size = raw_sz;
    rb.data_size = raw_sz;
    rb.timestamp = tag;
    uint8_t raw64[64];
    zizhan_vpu_hfi_encode_buffer(raw64, &rb);
    mock_fw_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_BUFFER,
                     ZIZHAN_HFI_FW_FLAGS_INFORMATION, ZIZHAN_HFI_PAYLOAD_STRUCTURE,
                     ZIZHAN_HFI_PORT_RAW, raw64, 64u);
}

static void mock_fw_emit_ipsc(MockIris2Fw *fw, uint32_t new_w, uint32_t new_h, uint32_t fw_min) {
    /* [VPU-04 P0-1] Match SM8475 vpu20_4v.mbn h264DecSendIPSC@0x49d58 / h265DecSendIPSC@0x55450
     * exact wire packet order: pkt[0]=SETTINGS_CHANGE followed by pkt[1..N]=HFI_PROP_*! */
    uint8_t msg[256];
    const uint32_t res_val = (new_w << 16) | new_h;
    uint32_t off = 32u;
    off += zizhan_vpu_hfi_write_packet_u32(
        msg + off, ZIZHAN_HFI_CMD_SETTINGS_CHANGE, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
        ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, fw->fw_pkt_id++, 0, 0u);
    off += zizhan_vpu_hfi_write_packet_u32(
        msg + off, ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
        ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, fw->fw_pkt_id++, 1, res_val);
    off += zizhan_vpu_hfi_write_packet_u32(
        msg + off, ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
        ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, fw->fw_pkt_id++, 1, fw_min);
    zizhan_vpu_hfi_write_header(msg, off, fw->open_sid, fw->fw_hdr_id++, 3u);

    volatile struct qcom_iris_queue_table *tbl =
        (volatile struct qcom_iris_queue_table *)(uintptr_t)fw->uc_mem;
    volatile struct qcom_iris_queue_header *h = &tbl->q_hdr[ZIZHAN_IRIS_MSG_Q];
    uint8_t *ring = fw->uc_mem + zizhan_vpu_queue_offset(ZIZHAN_IRIS_MSG_Q);
    const uint32_t wr_byte = h->write_idx * 4u;
    memcpy(ring + wr_byte, msg, off);
    h->write_idx = (wr_byte + off) / 4u;
    fw->cur_w = new_w;
    fw->cur_h = new_h;
    fw->ipsc_paused = 1;
}

static void mock_fw_process_cmds(MockIris2Fw *fw) {
    volatile struct qcom_iris_queue_table *tbl =
        (volatile struct qcom_iris_queue_table *)(uintptr_t)fw->uc_mem;
    volatile struct qcom_iris_queue_header *h = &tbl->q_hdr[ZIZHAN_IRIS_CMD_Q];
    const uint8_t *ring = fw->uc_mem + zizhan_vpu_queue_offset(ZIZHAN_IRIS_CMD_Q);

    while (h->read_idx != h->write_idx) {
        const uint32_t rd_byte = h->read_idx * 4u;
        const uint32_t msg_sz = zizhan_vpu_le32_get(ring + rd_byte);
        const uint32_t num_pkts = zizhan_vpu_le32_get(ring + rd_byte + 0x1cu);
        uint32_t off = 32u;

        for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
            const uint8_t *p = ring + rd_byte + off;
            const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
            const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
            const uint32_t pkt_port = zizhan_vpu_le32_get(p + 0x10u);

            if (pkt_type == ZIZHAN_HFI_CMD_OPEN) {
                fw->open_sid = zizhan_vpu_le32_get(p + 32u);
                mock_fw_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_OPEN,
                                 ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, 0u, NULL, 0u);
            } else if (pkt_type == ZIZHAN_HFI_PROP_DECODE_ORDER_OUTPUT) {
                fw->decode_order = (int)zizhan_vpu_le32_get(p + 32u);
            } else if (pkt_type == ZIZHAN_HFI_CMD_SUBSCRIBE_MODE) {
                mock_fw_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_SUBSCRIBE_MODE,
                                 ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, pkt_port, NULL, 0u);
            } else if (pkt_type == ZIZHAN_HFI_CMD_START) {
                mock_fw_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_START,
                                 ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, pkt_port, NULL, 0u);
            } else if (pkt_type == ZIZHAN_HFI_CMD_RESUME) {
                /* [P0-R2-1] SM8475 vpu20_4v.mbn vCmd_ParseC2Command@0x76d33 & vDec_Resume_c2@0x36628:
                 * payload_info != HFI_PAYLOAD_NONE triggers 0x05000003 HFI_SYS_ERROR_FATAL, and
                 * RESUME when not paused in IPSC triggers 0x04000004 HFI_ERROR_INVALID_STATE! */
                const uint32_t hdr_sid = zizhan_vpu_le32_get(ring + rd_byte + 0x04u);
                const uint32_t pay_info = zizhan_vpu_le32_get(p + 0x0cu);
                assert(hdr_sid == fw->open_sid);
                assert(pkt_port == ZIZHAN_HFI_PORT_BITSTREAM);
                assert(pay_info == ZIZHAN_HFI_PAYLOAD_NONE && pkt_sz == 32u);
                assert(fw->ipsc_paused == 1);
                fw->ipsc_paused = 0;
                fw->resume_cmd_count++;
                while (fw->delayed_rel_count > 0u) {
                    mock_fw_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_BUFFER,
                                     ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE,
                                     ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u);
                    fw->delayed_rel_count--;
                }
                mock_fw_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_RESUME,
                                 ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, pkt_port, NULL, 0u);
                /* After RESUME, process any frame held during IPSC */
                while (fw->reorder_count > 0u && fw->decode_order && fw->delay_first_frame_polls == 0u) {
                    mock_fw_emit_frame(fw, fw->reorder_q[0].tag,
                                       fw->reorder_q[0].y, fw->reorder_q[0].u, fw->reorder_q[0].v,
                                       fw->reorder_q[0].is_idr);
                    for (uint32_t k = 1u; k < fw->reorder_count; ++k) {
                        fw->reorder_q[k - 1u] = fw->reorder_q[k];
                    }
                    fw->reorder_count--;
                }
            } else if (pkt_type == ZIZHAN_HFI_CMD_STOP) {
                if (pkt_port == ZIZHAN_HFI_PORT_RAW) {
                    fw->free_raw_count = 0u;
                    memset(fw->dyn_dpb_iova, 0, sizeof(fw->dyn_dpb_iova));
                } else if (pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                    fw->reorder_count = 0u;
                    fw->ipsc_paused = 0;
                    fw->delayed_rel_count = 0u;
                }
                mock_fw_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_STOP,
                                 ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, pkt_port, NULL, 0u);
            } else if (pkt_type == ZIZHAN_HFI_CMD_CLOSE) {
                memset(fw->dyn_dpb_iova, 0, sizeof(fw->dyn_dpb_iova));
                fw->delayed_rel_count = 0u;
                mock_fw_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_CLOSE,
                                 ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, 0u, NULL, 0u);
            } else if (pkt_type == ZIZHAN_HFI_CMD_DRAIN) {
                /* [P0-R2-1] & [P1-R2-1] SM8475 vpu20_4v.mbn vDec_Drain@0x36472 never pauses ports
                 * and has NO 0x06000006 (DRAIN_LAST); EmptyBufDone emits HFI_CMD_DRAIN(SUCCESS)! */
                const uint32_t pay_info = zizhan_vpu_le32_get(p + 0x0cu);
                assert(pkt_port == ZIZHAN_HFI_PORT_BITSTREAM);
                assert(pay_info == ZIZHAN_HFI_PAYLOAD_NONE && pkt_sz == 32u);
                fw->drain_cmd_count++;
                if (!fw->stall_drain) {
                    mock_fw_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_DRAIN,
                                     ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, pkt_port, NULL, 0u);
                    while (fw->reorder_count > 0u && fw->free_raw_count > 0u) {
                        mock_fw_emit_frame(fw, fw->reorder_q[0].tag,
                                           fw->reorder_q[0].y, fw->reorder_q[0].u, fw->reorder_q[0].v,
                                           fw->reorder_q[0].is_idr);
                        for (uint32_t k = 1u; k < fw->reorder_count; ++k) {
                            fw->reorder_q[k - 1u] = fw->reorder_q[k];
                        }
                        fw->reorder_count--;
                    }
                }
            } else if (pkt_type == ZIZHAN_HFI_CMD_BUFFER && pkt_sz >= 96u) {
                struct zizhan_hfi_buffer b;
                zizhan_vpu_hfi_decode_buffer(p + 32u, &b);
                const int rel = (b.flags & ZIZHAN_HFI_BUF_HOST_FLAG_RELEASE) != 0u;
                if (b.type == ZIZHAN_HFI_BUFFER_BIN || b.type == ZIZHAN_HFI_BUFFER_COMV ||
                    b.type == ZIZHAN_HFI_BUFFER_NON_COMV || b.type == ZIZHAN_HFI_BUFFER_LINE) {
                    const uint32_t kind =
                        (b.type == ZIZHAN_HFI_BUFFER_BIN) ? 0u :
                        (b.type == ZIZHAN_HFI_BUFFER_COMV) ? 1u :
                        (b.type == ZIZHAN_HFI_BUFFER_NON_COMV) ? 2u : 3u;
                    const uint32_t bank =
                        (b.base_address == fw->ly->bin[1].iova ||
                         b.base_address == fw->ly->comv[1].iova ||
                         b.base_address == fw->ly->non_comv[1].iova ||
                         b.base_address == fw->ly->line[1].iova) ? 1u : 0u;
                    if (rel) {
                        /* Enforce SM8475 vpu20_4v.mbn exact buffer signature & delayed release invariant! */
                        assert(fw->reg_bank_sz[bank][kind] == b.buffer_size);
                        if (fw->ipsc_paused != 0) {
                            fw->delayed_rel_count++;
                        } else {
                            mock_fw_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_BUFFER,
                                             ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE,
                                             pkt_port, NULL, 0u);
                        }
                    } else {
                        fw->reg_bank_sz[bank][kind] = b.buffer_size;
                        fw->bank_active[bank] = 1;
                    }
                } else if (b.type == ZIZHAN_HFI_BUFFER_RAW && !rel) {
                    assert(b.index < 64u);
                    int dup_iova = 0;
                    for (uint32_t j = 0u; j < 64u; ++j) {
                        if (j != b.index && fw->dyn_dpb_iova[j] != 0ULL &&
                            fw->dyn_dpb_iova[j] == b.base_address) {
                            dup_iova = 1;
                            break;
                        }
                    }
                    if (dup_iova) {
                        mock_fw_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_BUFFER,
                                         ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR, ZIZHAN_HFI_PAYLOAD_NONE,
                                         pkt_port, NULL, 0u);
                    } else {
                        fw->dyn_dpb_iova[b.index] = b.base_address;
                        assert(fw->free_raw_count < 64u);
                        fw->free_raw_slots[fw->free_raw_count++] = b.index;
                    }
                } else if (b.type == ZIZHAN_HFI_BUFFER_BITSTREAM && !rel) {
                    assert(fw->ipsc_paused == 0);
                    /* [P0-1] Verify clean_poc was ALREADY called on this exact input slot & length BEFORE HFI_CMD_BUFFER! */
                    const uint8_t *bs = fw->in_ring + fw->ly->input_slots[b.index].backing_offset;
                    assert(fw->clean_poc_calls == fw->frames_decoded_hw + 1u);
                    assert(fw->last_clean_va == (const volatile void *)bs);
                    assert(fw->last_clean_len == (size_t)b.data_size);
                    assert(b.data_size >= 5u);
                    assert(bs[0] == 0u && bs[1] == 0u && bs[2] == 0u && bs[3] == 1u);

                    /* Return input buffer done immediately */
                    uint8_t in64[64];
                    zizhan_vpu_hfi_encode_buffer(in64, &b);
                    mock_fw_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_BUFFER,
                                     ZIZHAN_HFI_FW_FLAGS_INFORMATION, ZIZHAN_HFI_PAYLOAD_STRUCTURE,
                                     ZIZHAN_HFI_PORT_BITSTREAM, in64, 64u);

                    const uint32_t v_idx = fw->frames_decoded_hw % 8u;
                    const ZizhanVpuTestFrameVec *tv = &kZizhanVpuH264MultiVecs[v_idx];
                    fw->frames_decoded_hw++;

                    if (!fw->sent_first_ipsc) {
                        fw->sent_first_ipsc = 1;
                        fw->reorder_q[fw->reorder_count].valid = 1;
                        fw->reorder_q[fw->reorder_count].tag = b.timestamp;
                        fw->reorder_q[fw->reorder_count].y = tv->exp_y;
                        fw->reorder_q[fw->reorder_count].u = tv->exp_u;
                        fw->reorder_q[fw->reorder_count].v = tv->exp_v;
                        fw->reorder_q[fw->reorder_count].is_idr = tv->is_idr;
                        fw->reorder_count++;
                        mock_fw_emit_ipsc(fw, 128u, 128u, 8u);
                    } else if (fw->inject_dynamic_ipsc_at > 0 &&
                               (int)fw->frames_decoded_hw == fw->inject_dynamic_ipsc_at) {
                        fw->inject_dynamic_ipsc_at = 0;
                        fw->reorder_q[fw->reorder_count].valid = 1;
                        fw->reorder_q[fw->reorder_count].tag = b.timestamp;
                        fw->reorder_q[fw->reorder_count].y = tv->exp_y;
                        fw->reorder_q[fw->reorder_count].u = tv->exp_u;
                        fw->reorder_q[fw->reorder_count].v = tv->exp_v;
                        fw->reorder_q[fw->reorder_count].is_idr = tv->is_idr;
                        fw->reorder_count++;
                        mock_fw_emit_ipsc(fw, 256u, 256u, 10u);
                    } else if (fw->decode_order) {
                        mock_fw_emit_frame(fw, b.timestamp, tv->exp_y, tv->exp_u, tv->exp_v, tv->is_idr);
                    } else {
                        /* DISPLAY_ORDER holds up to 2 frames in reorder window */
                        fw->reorder_q[fw->reorder_count].valid = 1;
                        fw->reorder_q[fw->reorder_count].tag = b.timestamp;
                        fw->reorder_q[fw->reorder_count].y = tv->exp_y;
                        fw->reorder_q[fw->reorder_count].u = tv->exp_u;
                        fw->reorder_q[fw->reorder_count].v = tv->exp_v;
                        fw->reorder_q[fw->reorder_count].is_idr = tv->is_idr;
                        fw->reorder_count++;
                        if (fw->reorder_count >= 3u) {
                            mock_fw_emit_frame(fw, fw->reorder_q[0].tag,
                                               fw->reorder_q[0].y, fw->reorder_q[0].u,
                                               fw->reorder_q[0].v, fw->reorder_q[0].is_idr);
                            for (uint32_t k = 1u; k < fw->reorder_count; ++k) {
                                fw->reorder_q[k - 1u] = fw->reorder_q[k];
                            }
                            fw->reorder_count--;
                        }
                    }
                }
            }
            off += pkt_sz;
        }
        h->read_idx = (rd_byte + msg_sz) / 4u;
    }
}

static uint32_t mock_vidc_read32(void *c, uint32_t off) {
    MockIris2Fw *fw = (MockIris2Fw *)c;
    if (off == ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS && fw->persistent_spurious_intr != 0u) {
        return fw->regs[off / 4u] | fw->persistent_spurious_intr;
    }
    return fw->regs[off / 4u];
}

static void mock_vidc_write32(void *c, uint32_t off, uint32_t val) {
    MockIris2Fw *fw = (MockIris2Fw *)c;
    fw->regs[off / 4u] = val;
    if (off == ZIZHAN_VPU_REG_CPU_CS_A2HSOFTINTCLR && val != 0u) {
        fw->a2h_clr_writes++;
        fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] &= ~ZIZHAN_VPU_WRAPPER_INTR_A2H;
    }
    if (off == ZIZHAN_VPU_REG_CTRL_INIT && val == 1u) {
        fw->regs[ZIZHAN_VPU_REG_CTRL_STATUS / 4u] = 0x1u | ZIZHAN_VPU_CTRL_IDLE_MSG;
    }
    if (off == ZIZHAN_VPU_REG_CPU_IC_SOFTINT && val != 0u) {
        mock_fw_process_cmds(fw);
    }
}

static void mock_vidc_delay(void *c, uint32_t us) {
    MockIris2Fw *fw = (MockIris2Fw *)c;
    (void)us;
    if (fw) {
        fw->delay_calls++;
    }
    if (fw && fw->delay_first_frame_polls > 0u) {
        fw->delay_first_frame_polls--;
        if (fw->delay_first_frame_polls == 0u) {
            while (fw->reorder_count > 0u && fw->decode_order) {
                mock_fw_emit_frame(fw, fw->reorder_q[0].tag,
                                   fw->reorder_q[0].y, fw->reorder_q[0].u, fw->reorder_q[0].v,
                                   fw->reorder_q[0].is_idr);
                for (uint32_t k = 1u; k < fw->reorder_count; ++k) {
                    fw->reorder_q[k - 1u] = fw->reorder_q[k];
                }
                fw->reorder_count--;
            }
        }
    }
}

static void mock_clean_poc(void *c, const volatile void *va, size_t len) {
    MockIris2Fw *fw = (MockIris2Fw *)c;
    fw->clean_poc_calls++;
    fw->last_clean_va = va;
    fw->last_clean_len = len;
}

static int mock_watchdog_fired(void *c) {
    MockIris2Fw *fw = (MockIris2Fw *)c;
    return fw->irq_watchdog_latched;
}

static int mock_sleep_in_progress(void *c) {
    MockIris2Fw *fw = (MockIris2Fw *)c;
    return fw->sleep_in_progress_flag;
}

static void test_multiframe_dynamic_ipsc_and_pm(void) {
    ZizhanVpuMultiLayout *ly = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly));
    ZizhanVpuMultiSession *ms = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms));
    MockIris2Fw *fw = (MockIris2Fw *)calloc(1u, sizeof(*fw));
    assert(ly && ms && fw);

    /* Size layout up to 256x256 so mid-stream 128x128 -> 256x256 DynamicIpsc fits cleanly */
    assert(zizhan_vpu_multi_layout_init(ly, 0u, 256u, 256u, 8u) == 0);
    fw->uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
    fw->in_ring = (uint8_t *)calloc(1u, ly->input_backing_bytes);
    fw->dec_mem = (uint8_t *)calloc(1u, ly->decode_backing_bytes);
    uint8_t *shared_raw = (uint8_t *)calloc(1u, ZIZHAN_VPU_SHARED_RAW_BYTES);
    uint8_t *scratch = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u);
    uint32_t (*hist)[256] = (uint32_t (*)[256])calloc(3u, sizeof(uint32_t[256]));
    assert(fw->uc_mem && fw->in_ring && fw->dec_mem && shared_raw && scratch && hist);

    fw->ly = ly;
    fw->fw_hdr_id = 1u;
    fw->fw_pkt_id = 1u;
    fw->cur_w = 128u;
    fw->cur_h = 128u;
    fw->inject_dynamic_ipsc_at = 9; /* Trigger DynamicIpsc 128x128 -> 256x256 on frame 9! */
    zizhan_vpu_queues_init(fw->uc_mem, ZIZHAN_VPU_IOVA_BASE,
                           (volatile uint32_t *)(uintptr_t)(fw->uc_mem + ZIZHAN_IRIS_SFR_OFFSET));

    uint32_t host_hdr_id = 1u;
    uint32_t host_pkt_id = 1u;
    ZizhanVpuMultiIo io;
    memset(&io, 0, sizeof(io));
    io.uc_va = fw->uc_mem;
    io.io_header_id = &host_hdr_id;
    io.io_packet_id = &host_pkt_id;
    io.vidc_io.context = fw;
    io.vidc_io.read32 = mock_vidc_read32;
    io.vidc_io.write32 = mock_vidc_write32;
    io.vidc_io.delay_us = mock_vidc_delay;
    io.poll_pause_us = mock_vidc_delay;
    io.clean_poc = mock_clean_poc;
    io.clean_ctx = fw;
    io.watchdog_fired = mock_watchdog_fired;
    io.sleep_in_progress = mock_sleep_in_progress;
    io.status_ctx = fw;
    io.cmd_poll_limit = 16u;
    io.ipsc_poll_limit = 16u;
    io.frame_poll_limit = 32u;

    /* 1. Open + Configure (AVCC + DECODE_ORDER 0x0300015b) + 24 continuous frames (3x RAW slots!) */
    assert(zizhan_vpu_multi_open(
               ms, 7u, ZIZHAN_VPU_CODEC_H264, 128u, 128u,
               ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER, &io, ly) == ZIZHAN_VPU_STATUS_OK);

    ZizhanVpuConfigArgs *cfg = (ZizhanVpuConfigArgs *)calloc(1u, sizeof(*cfg));
    assert(cfg != NULL);
    cfg->abi_version = ZIZHAN_VPU_ABI_VERSION;
    cfg->session_id = 7u;
    cfg->nal_format = ZIZHAN_VPU_NAL_FMT_AVCC;
    cfg->pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
    cfg->output_order = ZIZHAN_VPU_ORDER_DECODE;
    cfg->extradata_bytes = sizeof(kZizhanVpuSampleAvcC);
    memcpy(cfg->extradata, kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC));

    uint32_t min_bufs = 0u;
    assert(zizhan_vpu_multi_configure(ms, cfg, &io, ly, fw->dec_mem, &min_bufs) == ZIZHAN_VPU_STATUS_OK);
    assert(min_bufs == 8u && fw->decode_order == 1);

    for (uint32_t f = 0u; f < 24u; ++f) {
        const ZizhanVpuTestFrameVec *tv = &kZizhanVpuH264MultiVecs[f % 8u];
        ZizhanVpuDecodeArgs d_in;
        ZizhanVpuDecodeOut d_out;
        memset(&d_in, 0, sizeof(d_in));
        d_in.session_id = 7u;
        d_in.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
        d_in.frame_id = 5000ULL + f;
        /* Test negative and non-monotonic B-frame style PTS preservation */
        d_in.pts_us = (f == 0u) ? -33333LL : ((int64_t)(f ^ 1u) * 16666LL);
        d_in.bitstream_bytes = tv->avcc_bytes;

        assert(zizhan_vpu_multi_decode_frame(
                   ms, &d_in, tv->avcc, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
                   &io, ly, fw->in_ring, fw->dec_mem,
                   shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES, &d_out) == ZIZHAN_VPU_STATUS_OK);
        assert((d_out.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u);
        assert(d_out.out_frame_id == d_in.frame_id);
        assert(d_out.out_pts_us == d_in.pts_us);
        assert(d_out.coded_width == ((f >= 8u) ? 256u : 128u));

        ZizhanVpuNv12VerifyReport rep;
        assert(zizhan_vpu_nv12_verify_solid(
                   shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES, 0u, d_out.filled_bytes,
                   d_out.coded_width, d_out.coded_height, 0u, 0u,
                   d_out.crop_width, d_out.crop_height,
                   ZIZHAN_VPU_DEC_SENTINEL_BYTE, tv->exp_y, tv->exp_u, tv->exp_v,
                   2u, hist, &rep) == 0);
    }
    assert(ms->ipsc_count == 2u); /* FirstIpsc + DynamicIpsc both handled cleanly! */
    assert(ms->frames_in == 24u && ms->frames_out == 24u);

    /* 2. Seek RESET followed by DISPLAY_ORDER + DRAIN */
    ZizhanVpuFlushArgs f_in;
    ZizhanVpuFlushOut f_out;
    memset(&f_in, 0, sizeof(f_in));
    f_in.session_id = 7u;
    f_in.mode = ZIZHAN_VPU_FLUSH_RESET;
    assert(zizhan_vpu_multi_flush(
               ms, &f_in, &io, ly, fw->dec_mem,
               shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES, &f_out) == ZIZHAN_VPU_STATUS_OK);

    fw->decode_order = 0;
    ms->output_order = ZIZHAN_VPU_ORDER_DISPLAY;
    const uint32_t drains_before_display = fw->drain_cmd_count;
    uint32_t got_display = 0u;
    for (uint32_t f = 0u; f < 4u; ++f) {
        const ZizhanVpuTestFrameVec *tv = &kZizhanVpuH264MultiVecs[f];
        ZizhanVpuDecodeArgs d_in;
        ZizhanVpuDecodeOut d_out;
        memset(&d_in, 0, sizeof(d_in));
        d_in.session_id = 7u;
        /* [P1-1] Pass SYNC_WAIT in DISPLAY_ORDER -> must NEVER emit per-frame HFI_CMD_DRAIN! */
        d_in.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
        d_in.frame_id = 9000ULL + f;
        d_in.pts_us = (int64_t)f * 40000LL;
        d_in.bitstream_bytes = tv->avcc_bytes;
        const int r = zizhan_vpu_multi_decode_frame(
            ms, &d_in, tv->avcc, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
            &io, ly, fw->in_ring, fw->dec_mem,
            shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES, &d_out);
        assert(r == ZIZHAN_VPU_STATUS_OK || r == ZIZHAN_VPU_STATUS_NEED_MORE);
        if ((d_out.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u) {
            ++got_display;
        }
    }
    assert(fw->drain_cmd_count == drains_before_display); /* [P1-1] 0 DRAIN commands sent during DISPLAY_ORDER! */
    assert(got_display == 2u); /* 2 frames emitted, 2 frames still held in reorder window */

    /* [P1-2] Pop the 2 remaining buffered frames one at a time via Flush(DRAIN, flags=1):
     * MUST send HFI_CMD_DRAIN ONLY ONCE across all 3 Flush(DRAIN, flags=1) calls! */
    f_in.mode = ZIZHAN_VPU_FLUSH_DRAIN;
    f_in.timeout_ms = 200u;
    f_in.flags = 1u;
    uint32_t popped_one_by_one = 0u;
    for (uint32_t p = 0u; p < 3u; ++p) {
        assert(zizhan_vpu_multi_flush(
                   ms, &f_in, &io, ly, fw->dec_mem,
                   shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES, &f_out) == ZIZHAN_VPU_STATUS_OK);
        popped_one_by_one += f_out.drained_count;
    }
    assert(popped_one_by_one == 2u && got_display + popped_one_by_one == 4u);
    assert(fw->drain_cmd_count == drains_before_display + 1u); /* [P1-2] Exactly 1 HFI_CMD_DRAIN! */
    assert(fw->resume_cmd_count == 2u); /* [P0-R2-1] Strictly FirstIpsc + DynamicIpsc; 0 DRAIN RESUME! */
    assert(ms->drain_inflight == 0 && ms->drain_completed == 1);

    /* [P1-2] & [P1-R2-1] Verify dfin -> dfrm -> dfin via drain_acked convergence + 0 illegal RESUME,
     * plus timeout drain_inflight=0 reset and empty DECODE_ORDER 2x 'dfin' 0-DRAIN fast path! */
    {
        for (uint32_t f = 0u; f < 3u; ++f) {
            const ZizhanVpuTestFrameVec *tv = &kZizhanVpuH264MultiVecs[f];
            ZizhanVpuDecodeArgs d_in;
            ZizhanVpuDecodeOut d_out;
            memset(&d_in, 0, sizeof(d_in));
            d_in.session_id = 7u;
            d_in.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
            d_in.frame_id = 9200ULL + f;
            d_in.pts_us = (int64_t)f * 33333LL;
            d_in.bitstream_bytes = tv->avcc_bytes;
            const int r = zizhan_vpu_multi_decode_frame(
                ms, &d_in, tv->avcc, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
                &io, ly, fw->in_ring, fw->dec_mem,
                shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES, &d_out);
            assert(r == ZIZHAN_VPU_STATUS_OK || r == ZIZHAN_VPU_STATUS_NEED_MORE);
        }
        assert(ms->drain_completed == 0);

        /* Inject a stalled DRAIN timeout first -> MUST clear ms->drain_inflight = 0 so retry succeeds! */
        fw->stall_drain = 1;
        {
            ZizhanVpuDecodeOut t_out;
            int t_done = 0;
            assert(zizhan_vpu_multi_drain_step(
                       ms, &io, ly, fw->dec_mem, shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES,
                       4u, &t_out, &t_done) == ZIZHAN_VPU_STATUS_ERR_TIMEOUT);
            assert(t_done == 0 && ms->drain_inflight == 0);
        }
        fw->stall_drain = 0;

        /* Now run incremental dfin (zizhan_vpu_multi_drain_step) via drain_acked and then feed another frame! */
        uint32_t step_drained = 0u;
        for (uint32_t step = 0u; step < 8u; ++step) {
            ZizhanVpuDecodeOut d_out;
            int done = 0;
            assert(zizhan_vpu_multi_drain_step(
                       ms, &io, ly, fw->dec_mem, shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES,
                       200u, &d_out, &done) == ZIZHAN_VPU_STATUS_OK);
            if ((d_out.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u) {
                step_drained++;
            }
            if (done) {
                break;
            }
        }
        assert(step_drained == 2u);
        assert(ms->drain_completed == 1 && ms->drain_inflight == 0);
        assert(fw->resume_cmd_count == 2u); /* [P0-R2-1] 0 HFI_CMD_RESUME sent on DRAIN! */

        /* Feed post-dfin frame in DECODE_ORDER with 6-poll slow IDR -> 0 premature DRAIN! */
        fw->decode_order = 1;
        ms->output_order = ZIZHAN_VPU_ORDER_DECODE;
        fw->delay_first_frame_polls = 6u;
        const uint32_t drains_before_slow = fw->drain_cmd_count;
        const ZizhanVpuTestFrameVec *tv0 = &kZizhanVpuH264MultiVecs[0];
        ZizhanVpuDecodeArgs d_in;
        ZizhanVpuDecodeOut d_out;
        memset(&d_in, 0, sizeof(d_in));
        d_in.session_id = 7u;
        d_in.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
        d_in.frame_id = 9400ULL;
        d_in.pts_us = 123456LL;
        d_in.bitstream_bytes = tv0->avcc_bytes;
        assert(zizhan_vpu_multi_decode_frame(
                   ms, &d_in, tv0->avcc, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
                   &io, ly, fw->in_ring, fw->dec_mem,
                   shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES, &d_out) == ZIZHAN_VPU_STATUS_OK);
        assert((d_out.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u);
        assert(fw->drain_cmd_count == drains_before_slow); /* 0 premature poll>=4 DRAIN! */

        /* [P1-R2-1] Empty-queue DECODE_ORDER: two consecutive 'dfin' calls complete with 0-timeout & 0 DRAIN! */
        const uint32_t delays_before_empty_dfin = fw->delay_calls;
        for (uint32_t k = 0u; k < 2u; ++k) {
            ZizhanVpuDecodeOut empty_out;
            int empty_done = 0;
            assert(zizhan_vpu_multi_drain_step(
                       ms, &io, ly, fw->dec_mem, shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES,
                       250u, &empty_out, &empty_done) == ZIZHAN_VPU_STATUS_OK);
            assert(empty_done == 1);
            assert((empty_out.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) == 0u);
            assert(ms->drain_inflight == 0 && ms->drain_completed == 1);
        }
        assert(fw->drain_cmd_count == drains_before_slow);
        assert(fw->delay_calls == delays_before_empty_dfin);
        assert(fw->resume_cmd_count == 2u);

        fw->decode_order = 0;
        ms->output_order = ZIZHAN_VPU_ORDER_DISPLAY;
    }

    /* [P2-1] WillSleep fast abort during active DecodeFrame wait returns ZIZHAN_VPU_STATUS_ERR_SLEEPING immediately */
    fw->sleep_in_progress_flag = 1;
    {
        const ZizhanVpuTestFrameVec *tv0 = &kZizhanVpuH264MultiVecs[0];
        ZizhanVpuDecodeArgs d_in;
        ZizhanVpuDecodeOut d_out;
        memset(&d_in, 0, sizeof(d_in));
        d_in.session_id = 7u;
        d_in.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
        d_in.frame_id = 9500ULL;
        d_in.pts_us = 0LL;
        d_in.bitstream_bytes = tv0->avcc_bytes;
        assert(zizhan_vpu_multi_decode_frame(
                   ms, &d_in, tv0->avcc, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
                   &io, ly, fw->in_ring, fw->dec_mem,
                   shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES, &d_out) == ZIZHAN_VPU_STATUS_ERR_SLEEPING);
    }
    fw->sleep_in_progress_flag = 0;

    /* 3. Clean idempotent close (also covers abnormal clientClose calling zizhan_vpu_multi_close) */
    assert(zizhan_vpu_multi_close(ms, &io, ly) == ZIZHAN_VPU_STATUS_OK);
    assert(ms->hfi.session_closed == 1);
    assert(zizhan_vpu_multi_close(ms, &io, ly) == ZIZHAN_VPU_STATUS_OK); /* idempotent second call */

    /* [P0-2] ISR-latched A2HWD watchdog flag & hardware WRAPPER_INTR_MASK storm suppression -> immediate controlled exit */
    fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] = ZIZHAN_VPU_WRAPPER_INTR_A2HWD;
    fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_MASK / 4u] = 0u;
    assert(zizhan_vpu_multi_poll(&io, ly, ms) == ZIZHAN_VPU_DEC_ERR_SYS_ERR);
    assert(ms->hfi.sys_error == 1 && ms->hfi.hfi_error_code == ZIZHAN_HFI_SYS_ERROR_WD_TIMEOUT);
    assert((fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_MASK / 4u] & ZIZHAN_VPU_WRAPPER_INTR_A2HWD) != 0u);

    ms->hfi.sys_error = 0;
    ms->hfi.hfi_error_code = 0u;
    fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] = 0u;
    fw->irq_watchdog_latched = 1;
    assert(zizhan_vpu_multi_poll(&io, ly, ms) == ZIZHAN_VPU_DEC_ERR_SYS_ERR);
    assert(ms->hfi.sys_error == 1 && ms->hfi.hfi_error_code == ZIZHAN_HFI_SYS_ERROR_WD_TIMEOUT);
    fw->irq_watchdog_latched = 0;

    /* 4. 1500 ms dynamic idle autosuspend + <1500 ms hot reuse + ZizhanSleep WillSleep preemption */
    ZizhanVpuPmState pm;
    zizhan_vpu_pm_init(&pm, ZIZHAN_VPU_IDLE_OFF_TIMEOUT_MS);
    assert(pm.powered == 0 && pm.active_sessions == 0u);
    assert(zizhan_autosleep_due_vpu(1, 0, 0, 0, 0, 0, 0, 5u, 4u) == 1);

    /* Open Session A at t=1000 ms -> cold power on */
    assert(zizhan_vpu_pm_acquire(&pm, 1000ULL) == ZIZHAN_VPU_PM_ACT_POWER_ON);
    assert(pm.power_on_count == 1u && pm.active_sessions == 1u);
    assert(zizhan_autosleep_due_vpu(1, 0, 0, 0, 0, 1, 0, 5u, 4u) == 0); /* VPU busy blocks autosleep */

    /* Client A crashes (kill -9 -> clientClose) at t=2000 ms -> arms 1500 ms idle timer (deadline 3500 ms) */
    assert(zizhan_vpu_pm_release(&pm, 2000ULL) == ZIZHAN_VPU_PM_ACT_NONE);
    assert(pm.active_sessions == 0u && pm.idle_timer_armed == 1 && pm.idle_deadline_ms == 3500ULL);
    assert(zizhan_vpu_pm_poll_idle(&pm, 3499ULL) == ZIZHAN_VPU_PM_ACT_NONE);

    /* Hot reuse at t=3200 ms (< 1500 ms): cancels timer with 0 extra power-on! */
    assert(zizhan_vpu_pm_acquire(&pm, 3200ULL) == ZIZHAN_VPU_PM_ACT_NONE);
    assert(pm.power_on_count == 1u && pm.idle_timer_armed == 0);

    /* Close Session B at t=4000 ms -> deadline 5500 ms -> fires Step 10 power-off at t=5500 ms! */
    assert(zizhan_vpu_pm_release(&pm, 4000ULL) == ZIZHAN_VPU_PM_ACT_NONE);
    assert(zizhan_vpu_pm_poll_idle(&pm, 5500ULL) == ZIZHAN_VPU_PM_ACT_POWER_OFF);
    assert(pm.powered == 0 && pm.autosuspend_count == 1u);

    /* Re-open Session C at t=8000 ms -> WillSleep preempts active session immediately -> wakes in OFF */
    assert(zizhan_vpu_pm_acquire(&pm, 8000ULL) == ZIZHAN_VPU_PM_ACT_POWER_ON);
    assert(pm.power_on_count == 2u);
    assert(zizhan_vpu_pm_on_system_sleep(&pm) == ZIZHAN_VPU_PM_ACT_POWER_OFF);
    assert(pm.powered == 0 && pm.sleep_force_suspend_count == 1u);
    assert(zizhan_vpu_pm_acquire(&pm, 8100ULL) == ZIZHAN_VPU_PM_ACT_REJECT_SLEEPING);
    assert(zizhan_vpu_pm_on_system_wake(&pm) == ZIZHAN_VPU_PM_ACT_NONE);
    assert(pm.powered == 0); /* 0 mW on wake until demand */

    free(cfg);
    free(hist);
    free(scratch);
    free(shared_raw);
    free(fw->dec_mem);
    free(fw->in_ring);
    free(fw->uc_mem);
    free(fw);
    free(ms);
    free(ly);
}

/* [P1-1] Verify 1920x1080 HEVC uses CTB 32-pixel alignment (1920x1088 <= ZIZHAN_VPU_MAX_HEIGHT) */
static void test_hevc_1080p_ctb32_alignment(void) {
    ZizhanVpuMultiLayout *ly = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly));
    ZizhanVpuMultiSession *ms = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms));
    MockIris2Fw *fw = (MockIris2Fw *)calloc(1u, sizeof(*fw));
    ZizhanVpuConfigArgs *cfg = (ZizhanVpuConfigArgs *)calloc(1u, sizeof(*cfg));
    assert(ly && ms && fw && cfg);

    assert(zizhan_vpu_multi_layout_init_codec(
               ly, 0u, ZIZHAN_VPU_CODEC_HEVC, 1920u, 1080u, 8u) == 0);
    assert(zizhan_vpu_multi_layout_valid(ly) == 1);
    assert(ly->max_coded_width == 1920u && ly->max_coded_height == 1088u);

    /* Non-128-multiple width e.g. 854x480 HEVC: CTB-32 aligns to 864x480 -> max 896x480 */
    ZizhanVpuMultiLayout *ly_sub = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly_sub));
    assert(ly_sub != NULL);
    assert(zizhan_vpu_multi_layout_init_codec(
               ly_sub, 1u, ZIZHAN_VPU_CODEC_HEVC, 854u, 480u, 8u) == 0);
    assert(ly_sub->max_coded_width == 896u && ly_sub->max_coded_height == 480u);
    free(ly_sub);

    fw->uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
    fw->dec_mem = (uint8_t *)calloc(1u, ly->decode_backing_bytes);
    assert(fw->uc_mem && fw->dec_mem);
    fw->ly = ly;
    fw->fw_hdr_id = 1u;
    fw->fw_pkt_id = 1u;
    zizhan_vpu_queues_init(fw->uc_mem, ZIZHAN_VPU_IOVA_BASE,
                           (volatile uint32_t *)(uintptr_t)(fw->uc_mem + ZIZHAN_IRIS_SFR_OFFSET));

    uint32_t hdr_id = 1u;
    uint32_t pkt_id = 1u;
    ZizhanVpuMultiIo io;
    memset(&io, 0, sizeof(io));
    io.uc_va = fw->uc_mem;
    io.io_header_id = &hdr_id;
    io.io_packet_id = &pkt_id;
    io.vidc_io.context = fw;
    io.vidc_io.read32 = mock_vidc_read32;
    io.vidc_io.write32 = mock_vidc_write32;
    io.vidc_io.delay_us = mock_vidc_delay;
    io.poll_pause_us = mock_vidc_delay;
    io.cmd_poll_limit = 16u;

    assert(zizhan_vpu_multi_open(
               ms, 44u, ZIZHAN_VPU_CODEC_HEVC, 1920u, 1080u,
               ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER, &io, ly) == ZIZHAN_VPU_STATUS_OK);
    assert(ms->hfi.src_width == 1920u && ms->hfi.src_height == 1088u);

    cfg->abi_version = ZIZHAN_VPU_ABI_VERSION;
    cfg->session_id = 44u;
    cfg->nal_format = ZIZHAN_VPU_NAL_FMT_HVCC;
    cfg->pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
    cfg->output_order = ZIZHAN_VPU_ORDER_DECODE;
    cfg->width = 1920u;
    cfg->height = 1080u;
    cfg->extradata_bytes = sizeof(kZizhanVpuSampleHvcC);
    memcpy(cfg->extradata, kZizhanVpuSampleHvcC, sizeof(kZizhanVpuSampleHvcC));
    assert(zizhan_vpu_multi_configure(ms, cfg, &io, ly, fw->dec_mem, NULL) == ZIZHAN_VPU_STATUS_OK);
    assert(ms->hfi.src_width == 1920u && ms->hfi.src_height == 1088u);
    assert(fw->reg_bank_sz[0][0] == zizhan_vpu_h265d_bin_size(1920u, 1088u, ZIZHAN_VPU_VPP_PIPES));
    assert(fw->reg_bank_sz[0][1] == zizhan_vpu_h265d_comv_size(1920u, 1088u, ZIZHAN_VPU_DEC_MIN_OUTPUT_COUNT));

    /* Verify SETTINGS_CHANGE accepts both 32-aligned 1920x1088 AND 8-aligned 1920x1080 from FW */
    fw->open_sid = 44u;
    mock_fw_emit_ipsc(fw, 1920u, 1088u, 8u);
    assert(zizhan_vpu_multi_poll(&io, ly, ms) == ZIZHAN_VPU_DEC_OK);
    assert(ms->hfi.ipsc_received == 1 && ms->hfi.src_height == 1088u);
    ms->hfi.ipsc_received = 0;
    mock_fw_emit_ipsc(fw, 1920u, 1080u, 8u);
    assert(zizhan_vpu_multi_poll(&io, ly, ms) == ZIZHAN_VPU_DEC_OK);
    assert(ms->hfi.ipsc_received == 1 && ms->hfi.src_height == 1080u && ms->hfi.dst_height == 1088u);

    free(fw->dec_mem);
    free(fw->uc_mem);
    free(cfg);
    free(fw);
    free(ms);
    free(ly);
}

/* [P1-2] Dual-session shared ZIZHAN_IRIS_MSG_Q demux test: interleaved OPEN/BUFFER/CLOSE responses
 * for session A (101) and session B (202) never drop each other's packets, and hdr_sid==0 broadcasts! */
typedef struct {
    volatile uint8_t *uc_va;
    uint8_t scratch[ZIZHAN_IRIS_CORE_PKT_SIZE];
    ZizhanVpuMultiSession *sessions[2];
    const ZizhanVpuMultiLayout *layouts[2];
} DualDispatchCtx;

static int dual_dispatch_cb(void *ctx) {
    DualDispatchCtx *d = (DualDispatchCtx *)ctx;
    return zizhan_vpu_multi_dispatch_msg_queue(
        d->uc_va, d->scratch, (uint32_t)sizeof(d->scratch), d->sessions, d->layouts, 2u);
}

static uint32_t noop_r32(void *c, uint32_t off) {
    (void)c;
    (void)off;
    return 0u;
}

static void noop_w32(void *c, uint32_t off, uint32_t val) {
    (void)c;
    (void)off;
    (void)val;
}

static void test_dual_session_interleaved_msg_q_routing(void) {
    ZizhanVpuMultiLayout *ly_a = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly_a));
    ZizhanVpuMultiLayout *ly_b = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly_b));
    ZizhanVpuMultiSession *ms_a = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms_a));
    ZizhanVpuMultiSession *ms_b = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms_b));
    uint8_t *uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
    DualDispatchCtx *dctx = (DualDispatchCtx *)calloc(1u, sizeof(*dctx));
    assert(ly_a && ly_b && ms_a && ms_b && uc_mem && dctx);

    assert(zizhan_vpu_multi_layout_init(ly_a, 0u, 128u, 128u, 8u) == 0);
    assert(zizhan_vpu_multi_layout_init(ly_b, 1u, 128u, 128u, 8u) == 0);
    zizhan_vpu_queues_init(uc_mem, ZIZHAN_VPU_IOVA_BASE,
                           (volatile uint32_t *)(uintptr_t)(uc_mem + ZIZHAN_IRIS_SFR_OFFSET));

    ms_a->hfi.session_id = 101u;
    ms_a->hfi.session_opened = 1;
    ms_a->hfi.dst_width = 128u;
    ms_a->hfi.dst_height = 128u;
    ms_a->hfi.crop_width = 128u;
    ms_a->hfi.crop_height = 128u;
    ms_a->raw_slot_in_fw[0] = 1u;

    ms_b->hfi.session_id = 202u;
    ms_b->hfi.session_opened = 1;
    ms_b->hfi.dst_width = 128u;
    ms_b->hfi.dst_height = 128u;
    ms_b->hfi.crop_width = 128u;
    ms_b->hfi.crop_height = 128u;
    ms_b->raw_slot_in_fw[0] = 1u;

    dctx->uc_va = uc_mem;
    dctx->sessions[0] = ms_a;
    dctx->sessions[1] = ms_b;
    dctx->layouts[0] = ly_a;
    dctx->layouts[1] = ly_b;

    uint32_t host_hdr = 1u;
    uint32_t host_pkt = 1u;
    ZizhanVpuMultiIo io;
    memset(&io, 0, sizeof(io));
    io.uc_va = uc_mem;
    io.io_header_id = &host_hdr;
    io.io_packet_id = &host_pkt;
    io.vidc_io.read32 = noop_r32;
    io.vidc_io.write32 = noop_w32;
    io.vidc_io.delay_us = mock_vidc_delay;
    io.poll_pause_us = mock_vidc_delay;
    io.poll_dispatch = dual_dispatch_cb;
    io.dispatch_ctx = dctx;
    io.cmd_poll_limit = 8u;

    MockIris2Fw push_helper;
    memset(&push_helper, 0, sizeof(push_helper));
    push_helper.uc_mem = uc_mem;
    push_helper.fw_hdr_id = 1u;
    push_helper.fw_pkt_id = 1u;

    /* Enqueue Session B's OPEN, RAW BUFFER, and CLOSE acks BEFORE Session A's OPEN ack! */
    mock_fw_push_msg(&push_helper, 202u, ZIZHAN_HFI_CMD_OPEN,
                     ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, 0u, NULL, 0u);
    struct zizhan_hfi_buffer rb_b;
    memset(&rb_b, 0, sizeof(rb_b));
    rb_b.type = ZIZHAN_HFI_BUFFER_RAW;
    rb_b.index = 0u;
    rb_b.base_address = ly_b->raw[0].iova;
    rb_b.buffer_size = 24576u;
    rb_b.data_size = 24576u;
    rb_b.timestamp = 777ULL;
    uint8_t raw64[64];
    zizhan_vpu_hfi_encode_buffer(raw64, &rb_b);
    mock_fw_push_msg(&push_helper, 202u, ZIZHAN_HFI_CMD_BUFFER,
                     ZIZHAN_HFI_FW_FLAGS_INFORMATION, ZIZHAN_HFI_PAYLOAD_STRUCTURE,
                     ZIZHAN_HFI_PORT_RAW, raw64, 64u);
    mock_fw_push_msg(&push_helper, 101u, ZIZHAN_HFI_CMD_OPEN,
                     ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, 0u, NULL, 0u);
    mock_fw_push_msg(&push_helper, 202u, ZIZHAN_HFI_CMD_CLOSE,
                     ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, 0u, NULL, 0u);

    /* Session A polls -> MUST deliver all of Session B's messages into ms_b without dropping! */
    assert(zizhan_vpu_multi_poll(&io, ly_a, ms_a) == ZIZHAN_VPU_DEC_OK);
    assert(ms_a->hfi.open_acked == 1);
    assert(ms_b->hfi.open_acked == 1);
    assert(ms_b->ready_count == 1u && ms_b->ready_fifo[0].hw_tag == 777ULL);
    assert(ms_b->hfi.session_closed == 1);

    /* Broadcast hdr_sid == 0 SYSTEM_ERROR -> MUST mark sys_error on BOTH sessions! */
    mock_fw_push_msg(&push_helper, 0u, ZIZHAN_HFI_SYS_ERROR_WD_TIMEOUT,
                     ZIZHAN_HFI_FW_FLAGS_SYSTEM_ERROR, ZIZHAN_HFI_PAYLOAD_NONE, 0u, NULL, 0u);
    assert(zizhan_vpu_multi_poll(&io, ly_a, ms_a) == ZIZHAN_VPU_DEC_ERR_SYS_ERR);
    assert(ms_a->hfi.sys_error == 1 && ms_b->hfi.sys_error == 1);
    assert(zizhan_vpu_multi_poll(&io, ly_b, ms_b) == ZIZHAN_VPU_DEC_ERR_SYS_ERR);

    free(dctx);
    free(uc_mem);
    free(ms_b);
    free(ms_a);
    free(ly_b);
    free(ly_a);
}

/* [VPU-04] 1920x1080 H.264 + HEVC (1920x1088) dual-session SMMU/IOVA/Bank0/32xZC budget,
 * >=1 MiB IDR parameter-set expansion, HEVC 1080p crop carryover fix, FirstIpsc pre-dispatch
 * race fix, wc_read helper, and 2-session staggered PM lifecycle (1 close stays ON -> 2 close 1500 ms OFF). */
static void test_vpu04_1080p_dual_session_smmu_bank0_zc_and_pm(void) {
    /* 1. Verify zizhan_vpu_wc_read across 8-byte aligned + unaligned tail */
    {
        volatile uint8_t src_buf[73];
        uint8_t dst_buf[73];
        for (size_t i = 0u; i < sizeof(src_buf); ++i) {
            src_buf[i] = (uint8_t)((i * 37u + 11u) & 0xffu);
            dst_buf[i] = 0u;
        }
        zizhan_vpu_wc_read(dst_buf, src_buf, sizeof(src_buf));
        for (size_t i = 0u; i < sizeof(src_buf); ++i) {
            assert(dst_buf[i] == src_buf[i]);
        }
    }

    /* 2. Dual 1080p layouts (Slot 0 = H.264 1920x1080, Slot 1 = HEVC 1920x1080) + 2x32 ZC surfaces in SMMU */
    ZizhanVpuMultiLayout *ly_h264 = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly_h264));
    ZizhanVpuMultiLayout *ly_hevc = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly_hevc));
    assert(ly_h264 && ly_hevc);
    assert(zizhan_vpu_multi_layout_init_codec(
               ly_h264, 0u, ZIZHAN_VPU_CODEC_H264, 1920u, 1080u, 8u) == 0);
    assert(zizhan_vpu_multi_layout_init_codec(
               ly_hevc, 1u, ZIZHAN_VPU_CODEC_HEVC, 1920u, 1080u, 8u) == 0);
    assert(zizhan_vpu_multi_layout_valid(ly_h264) == 1);
    assert(zizhan_vpu_multi_layout_valid(ly_hevc) == 1);
    assert(ly_h264->max_coded_width == 1920u && ly_h264->max_coded_height == 1088u);
    assert(ly_hevc->max_coded_width == 1920u && ly_hevc->max_coded_height == 1088u);
    assert(ly_h264->iova_base == 0x26000000u);
    assert(ly_hevc->iova_base == 0x26000000u + ZIZHAN_VPU_SESSION_ARENA_STRIDE);
    assert(ly_h264->iova_end < ly_hevc->iova_base);
    assert(ly_hevc->iova_end < ZIZHAN_VPU_SMMU_APERTURE_END);

    /* Verify Bank 0 internal buffer sizes match exact 1920x1088 H.264 & HEVC formulas */
    assert(ly_h264->bin[0].alloc_bytes >= zizhan_vpu_h264d_bin_size(1920u, 1088u, ZIZHAN_VPU_VPP_PIPES));
    assert(ly_h264->comv[0].alloc_bytes >= zizhan_vpu_h264d_comv_size(1920u, 1088u, ly_h264->dpb_slot_cap));
    assert(ly_hevc->bin[0].alloc_bytes >= zizhan_vpu_h265d_bin_size(1920u, 1088u, ZIZHAN_VPU_VPP_PIPES));
    assert(ly_hevc->comv[0].alloc_bytes >= zizhan_vpu_h265d_comv_size(1920u, 1088u, ly_hevc->dpb_slot_cap));

    const uint32_t raw_1080p_sz = zizhan_vpu_h264d_raw_nv12_size(1920u, 1088u);
    assert(raw_1080p_sz == 3133440u);

    /* Map Queue + Session 0 (1080p H.264 + 32 ZC surfaces) + Session 1 (1080p HEVC + 32 ZC surfaces) */
    {
        MockSmmuHw *hw = (MockSmmuHw *)calloc(1u, sizeof(*hw));
        assert(hw != NULL);
        hw->table_pages = ZIZHAN_VPU_SMMU_TABLE_PAGES;
        hw->table_mem = (uint64_t *)aligned_alloc(4096u, hw->table_pages * 4096u);
        assert(hw->table_mem != NULL);
        memset(hw->table_mem, 0, hw->table_pages * 4096u);

        const uint32_t id0 = (1u << 30) | (1u << 8) | 120u;
        const uint32_t id1 = (7u << 28) | 72u;
        const uint32_t id2_real = (1u << 4) | (5u << 8) | (1u << 12);
        mock_smmu_wr32(hw, 0x20u, id0);
        mock_smmu_wr32(hw, 0x24u, id1);
        mock_smmu_wr32(hw, 0x28u, id2_real);

        ArmSmmu4KLiveArena arena = {
            {32u, 36u, 0x90000000ULL, (size_t)(ZIZHAN_VPU_SMMU_APERTURE_BYTES / 4096ULL)},
            ZIZHAN_VPU_SMMU_APERTURE_BASE,
            ZIZHAN_VPU_SMMU_APERTURE_BYTES,
            0u,
            hw->table_mem,
            hw->table_pages,
            NULL,
            0u
        };
        ArmSmmu4KLiveState state;
        memset(&state, 0, sizeof(state));
        assert(ArmSmmu4KLivePrepare(&arena, &state) == ArmSmmu4KSuccess);
        assert(state.tables.table_pages <= ZIZHAN_VPU_SMMU_TABLE_PAGES);

        ArmSmmu4KContextConfig cc;
        memset(&cc, 0, sizeof(cc));
        cc.lower = &arena.config;
        cc.lower_tables = &state.tables;
        cc.id0 = id0;
        cc.id2 = id2_real;
        cc.asid = ZIZHAN_VPU_ASID;
        cc.coherent_walk = 1u;
        cc.polled_faults = 1u;
        cc.ignore_top_byte = 1u;
        cc.shared_asid = 1u;

        ArmSmmu4KIo sio = {hw, sizeof(hw->regs), mock_smmu_rd32, mock_smmu_rd64, mock_smmu_wr32, mock_smmu_wr64, mock_smmu_barrier, 1u};
        ArmSmmu4KProgramResult prog;
        assert(ArmSmmu4KProgramDisabledContext(&sio, 71u, &cc, 256u, &prog) == ArmSmmu4KSuccess);
        ArmSmmu4KLiveVisibility vis = {hw, mock_publish_page};

        ArmSmmu4KRange *active = (ArmSmmu4KRange *)calloc(256u, sizeof(ArmSmmu4KRange));
        ZizhanVpuIovaPhysSpan *sp0 = (ZizhanVpuIovaPhysSpan *)calloc(64u, sizeof(*sp0));
        ZizhanVpuIovaPhysSpan *sp1 = (ZizhanVpuIovaPhysSpan *)calloc(64u, sizeof(*sp1));
        ArmSmmu4KRange *r0 = (ArmSmmu4KRange *)calloc(96u, sizeof(*r0));
        ArmSmmu4KRange *r1 = (ArmSmmu4KRange *)calloc(96u, sizeof(*r1));
        assert(active && sp0 && sp1 && r0 && r1);
        size_t active_cnt = 0u;

        ZizhanVpuPhysRange in_p0 = {0x110000000ULL, ZIZHAN_VPU_INPUT_RING_BYTES};
        ZizhanVpuPhysRange dec_p0 = {0x120000000ULL, ly_h264->decode_backing_bytes};
        ZizhanVpuPhysRange in_p1 = {0x140000000ULL, ZIZHAN_VPU_INPUT_RING_BYTES};
        ZizhanVpuPhysRange dec_p1 = {0x150000000ULL, ly_hevc->decode_backing_bytes};
        uint32_t n0 = 0u;
        uint32_t n1 = 0u;
        assert(zizhan_vpu_multi_build_iova_spans(ly_h264, &in_p0, 1u, &dec_p0, 1u, sp0, 64u, &n0) == 0);
        assert(zizhan_vpu_multi_build_iova_spans(ly_hevc, &in_p1, 1u, &dec_p1, 1u, sp1, 64u, &n1) == 0);

        for (uint32_t i = 0u; i < n0; ++i) {
            r0[i] = (ArmSmmu4KRange){sp0[i].iova, sp0[i].pa, sp0[i].bytes, ArmSmmu4KRead | ArmSmmu4KWrite, 0u, 2u};
        }
        uint32_t surf_iova0 = zizhan_vpu_align_u32(ly_h264->iova_end + ZIZHAN_VPU_DEC_GUARD_BYTES, 4096u);
        for (uint32_t k = 0u; k < 32u; ++k) {
            assert(surf_iova0 + raw_1080p_sz <= ly_h264->iova_base + ZIZHAN_VPU_SESSION_ARENA_STRIDE - ZIZHAN_VPU_DEC_GUARD_BYTES);
            r0[n0 + k] = (ArmSmmu4KRange){surf_iova0, 0x180000000ULL + (uint64_t)k * 0x400000ULL, raw_1080p_sz, ArmSmmu4KRead | ArmSmmu4KWrite, 0u, 2u};
            surf_iova0 += raw_1080p_sz + ZIZHAN_VPU_DEC_GUARD_BYTES;
        }

        for (uint32_t i = 0u; i < n1; ++i) {
            r1[i] = (ArmSmmu4KRange){sp1[i].iova, sp1[i].pa, sp1[i].bytes, ArmSmmu4KRead | ArmSmmu4KWrite, 0u, 2u};
        }
        uint32_t surf_iova1 = zizhan_vpu_align_u32(ly_hevc->iova_end + ZIZHAN_VPU_DEC_GUARD_BYTES, 4096u);
        for (uint32_t k = 0u; k < 32u; ++k) {
            assert(surf_iova1 + raw_1080p_sz <= ly_hevc->iova_base + ZIZHAN_VPU_SESSION_ARENA_STRIDE - ZIZHAN_VPU_DEC_GUARD_BYTES);
            r1[n1 + k] = (ArmSmmu4KRange){surf_iova1, 0x1a0000000ULL + (uint64_t)k * 0x400000ULL, raw_1080p_sz, ArmSmmu4KRead | ArmSmmu4KWrite, 0u, 2u};
            surf_iova1 += raw_1080p_sz + ZIZHAN_VPU_DEC_GUARD_BYTES;
        }

        ArmSmmu4KLiveRegion lreg = {&arena, &state, active, active_cnt};
        ArmSmmu4KLiveResult mres;
        assert(ArmSmmu4KLiveMapContextBatchExclusive(
                   &sio, 71u, &cc, &lreg, NULL, 0u, &vis, r0, n0 + 32u, 256u, &mres) == ArmSmmu4KSuccess);
        assert(mres.complete && mres.must_retain_resources == 0u);
        memcpy(active, r0, (n0 + 32u) * sizeof(ArmSmmu4KRange));
        active_cnt = n0 + 32u;

        lreg = (ArmSmmu4KLiveRegion){&arena, &state, active, active_cnt};
        assert(ArmSmmu4KLiveMapContextBatchExclusive(
                   &sio, 71u, &cc, &lreg, NULL, 0u, &vis, r1, n1 + 32u, 256u, &mres) == ArmSmmu4KSuccess);
        assert(mres.complete && mres.must_retain_resources == 0u);
        memcpy(active + active_cnt, r1, (n1 + 32u) * sizeof(ArmSmmu4KRange));
        active_cnt += n1 + 32u;

        ArmSmmu4KLiveResult ares;
        assert(ArmSmmu4KLiveAudit(&arena, &state, active, active_cnt, &ares) == ArmSmmu4KSuccess);

        /* Unmap Session 0 while Session 1 remains live, then audit Session 1 alone! */
        lreg = (ArmSmmu4KLiveRegion){&arena, &state, active, active_cnt};
        assert(ArmSmmu4KLiveUpdateContextBatch(
                   &sio, 71u, &cc, &lreg, NULL, 0u, &vis, r0, n0 + 32u, 0u, 256u, &mres) == ArmSmmu4KSuccess);
        assert(mres.complete && mres.translation_removed && mres.must_retain_resources == 0u);
        assert(ArmSmmu4KLiveAudit(&arena, &state, r1, n1 + 32u, &ares) == ArmSmmu4KSuccess);

        free(r1);
        free(r0);
        free(sp1);
        free(sp0);
        free(active);
        free(hw->table_mem);
        free(hw);
    }

    /* 3. >= 1 MiB (1.25 MiB) 1080p IDR AVCC frame + SPS/PPS prepending succeeds in 2 MiB slot */
    {
        const uint32_t big_slice_len = 1250000u;
        const uint32_t big_avcc_len = 4u + big_slice_len;
        assert(zizhan_vpu_validate_ring_slice(
                   0u, big_avcc_len, ZIZHAN_VPU_INPUT_RING_BYTES, ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT) ==
               ZIZHAN_VPU_STATUS_OK);

        ZizhanVpuNalState *nst = (ZizhanVpuNalState *)calloc(1u, sizeof(*nst));
        uint8_t *big_avcc = (uint8_t *)calloc(1u, big_avcc_len);
        uint8_t *big_annexb = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_SLOT_BYTES + 16384u);
        assert(nst && big_avcc && big_annexb);
        assert(zizhan_vpu_nal_configure(
                   nst, ZIZHAN_VPU_CODEC_H264, ZIZHAN_VPU_NAL_FMT_AVCC,
                   kZizhanVpu1080pAvcC, sizeof(kZizhanVpu1080pAvcC)) == ZIZHAN_VPU_STATUS_OK);
        big_avcc[0] = (uint8_t)(big_slice_len >> 24);
        big_avcc[1] = (uint8_t)(big_slice_len >> 16);
        big_avcc[2] = (uint8_t)(big_slice_len >> 8);
        big_avcc[3] = (uint8_t)(big_slice_len & 0xffu);
        big_avcc[4] = 0x65u; /* IDR slice NAL header */
        big_avcc[5] = 0x88u;
        size_t out_len = 0u;
        int is_key = 0;
        assert(zizhan_vpu_nal_to_annexb(
                   nst, big_avcc, big_avcc_len, big_annexb, ZIZHAN_VPU_INPUT_SLOT_BYTES + 16384u,
                   &out_len, &is_key) == ZIZHAN_VPU_STATUS_OK);
        assert(is_key == 1 && out_len > big_avcc_len && out_len <= ZIZHAN_VPU_INPUT_SLOT_BYTES);
        free(big_annexb);
        free(big_avcc);
        free(nst);
    }

    /* 4. HEVC 1080p SETTINGS_CHANGE without CROP_OFFSETS must yield crop_height=1080 (not 1072!)
     *    AND pre-dispatched FirstIpsc (ipsc_received=1 before !output_started) must setup in 0 polls! */
    {
        ZizhanVpuMultiLayout *ly_mini = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly_mini));
        ZizhanVpuMultiSession *ms = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms));
        MockIris2Fw *fw = (MockIris2Fw *)calloc(1u, sizeof(*fw));
        ZizhanVpuConfigArgs *cfg = (ZizhanVpuConfigArgs *)calloc(1u, sizeof(*cfg));
        uint8_t *scratch = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_SLOT_BYTES + 16384u);
        assert(ly_mini && ms && fw && cfg && scratch);

        assert(zizhan_vpu_multi_layout_init_codec(
                   ly_mini, 0u, ZIZHAN_VPU_CODEC_HEVC, 1920u, 1080u, 4u) == 0);
        fw->uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
        fw->in_ring = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_RING_BYTES);
        fw->dec_mem = (uint8_t *)calloc(1u, ly_mini->decode_backing_bytes);
        assert(fw->uc_mem && fw->in_ring && fw->dec_mem);
        fw->ly = ly_mini;
        fw->fw_hdr_id = 1u;
        fw->fw_pkt_id = 1u;
        fw->decode_order = 1;
        zizhan_vpu_queues_init(fw->uc_mem, ZIZHAN_VPU_IOVA_BASE,
                               (volatile uint32_t *)(uintptr_t)(fw->uc_mem + ZIZHAN_IRIS_SFR_OFFSET));

        uint32_t hdr_id = 1u;
        uint32_t pkt_id = 1u;
        ZizhanVpuMultiIo io;
        memset(&io, 0, sizeof(io));
        io.uc_va = fw->uc_mem;
        io.io_header_id = &hdr_id;
        io.io_packet_id = &pkt_id;
        io.vidc_io.context = fw;
        io.vidc_io.read32 = mock_vidc_read32;
        io.vidc_io.write32 = mock_vidc_write32;
        io.vidc_io.delay_us = mock_vidc_delay;
        io.poll_pause_us = mock_vidc_delay;
        io.cmd_poll_limit = 16u;
        io.ipsc_poll_limit = 8u;
        io.frame_poll_limit = 16u;

        assert(zizhan_vpu_multi_open(
                   ms, 91u, ZIZHAN_VPU_CODEC_HEVC, 1920u, 1080u,
                   ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER, &io, ly_mini) == ZIZHAN_VPU_STATUS_OK);
        cfg->abi_version = ZIZHAN_VPU_ABI_VERSION;
        cfg->session_id = 91u;
        cfg->nal_format = ZIZHAN_VPU_NAL_FMT_HVCC;
        cfg->pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
        cfg->output_order = ZIZHAN_VPU_ORDER_DECODE;
        cfg->width = 1920u;
        cfg->height = 1080u;
        cfg->extradata_bytes = sizeof(kZizhanVpu1080pHvcC);
        memcpy(cfg->extradata, kZizhanVpu1080pHvcC, sizeof(kZizhanVpu1080pHvcC));
        assert(zizhan_vpu_multi_configure(ms, cfg, &io, ly_mini, fw->dec_mem, NULL) == ZIZHAN_VPU_STATUS_OK);
        assert(ms->hfi.crop_height == 1080u);

        /* Push authentic vpu20_4v.mbn h265DecSendIPSC@0x55450 packet order:
         * pkt[0]=SETTINGS_CHANGE, pkt[1]=BITSTREAM_RESOLUTION(1920x1080),
         * pkt[2]=BUFFER_FW_MIN_OUTPUT_COUNT(8 > initial 4), and NO CROP_OFFSETS packet! */
        fw->open_sid = 91u;
        fw->sent_first_ipsc = 1;
        mock_fw_emit_ipsc(fw, 1920u, 1080u, 8u);

        /* Simulate peer Session A polling shared MSG_Q BEFORE Session B enters !output_started! */
        assert(zizhan_vpu_multi_poll(&io, ly_mini, ms) == ZIZHAN_VPU_DEC_OK);
        assert(ms->hfi.ipsc_received == 1);
        assert(ms->hfi.src_width == 1920u && ms->hfi.src_height == 1080u);
        assert(ms->hfi.dst_width == 1920u && ms->hfi.dst_height == 1088u);
        assert(ms->hfi.crop_width == 1920u && ms->hfi.crop_height == 1080u);
        assert(ms->hfi.src_subcr.crop_offsets[0] == 0u && ms->hfi.src_subcr.crop_offsets[1] == 0u);
        assert(ms->hfi.output_min_count == 8u && ms->hfi.src_subcr.fw_min_count == 8u);

        /* Bind a zero-copy 1080p surface and enter zizhan_vpu_multi_decode_frame with ipsc_poll_limit=0:
         * Before VPU-04 fix, ms->hfi.ipsc_received = 0 clobbered the pre-dispatched IPSC! */
        uint32_t zc_slot = 0u;
        const uint32_t zc_iova = zizhan_vpu_align_u32(ly_mini->iova_end + ZIZHAN_VPU_DEC_GUARD_BYTES, 4096u);
        assert(zizhan_vpu_multi_bind_zc_slot(
                   ms, &io, ly_mini, fw->dec_mem, zc_iova, raw_1080p_sz, 501u, &zc_slot) == ZIZHAN_VPU_STATUS_OK);

        io.ipsc_poll_limit = 0u;
        ZizhanVpuDecodeArgs d_in;
        ZizhanVpuDecodeOut d_out;
        memset(&d_in, 0, sizeof(d_in));
        d_in.session_id = 91u;
        d_in.flags = ZIZHAN_VPU_DEC_FLAG_ASYNC;
        d_in.bitstream_bytes = 0u;
        assert(zizhan_vpu_multi_decode_frame(
                   ms, &d_in, NULL, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 16384u,
                   &io, ly_mini, fw->in_ring, fw->dec_mem, NULL, 0u, &d_out) == ZIZHAN_VPU_STATUS_NEED_MORE);
        assert(ms->hfi.output_started == 1 && ms->hfi.resume_acked == 1 && fw->resume_cmd_count == 1u);
        assert(ms->active_bank == 1u);
        assert(fw->reg_bank_sz[1][1] == zizhan_vpu_h265d_comv_size(1920u, 1080u, 8u));
        assert(ms->hfi.queued_dpb_count == 8u);

        /* [VPU-04 P0-1] Multi-pass CMD/PROP/INFO/ERROR ordering checks inside a single HFI message:
         * (a) pkt[0]=CMD_BUFFER(PORT_RAW) before pkt[1]=PROP_PICTURE_TYPE(IDR) + pkt[2]=INFO_FLAG_DRAIN_LAST
         * (b) pkt[0]=CMD_BUFFER(PORT_RAW) before pkt[1]=INFO_DATA_CORRUPT (dropped, not enqueued!)
         * (c) pkt[0]=CMD_OPEN(FW_FLAGS_SESSION_ERROR) before pkt[1]=0x04000005 (explicit code wins!) */
        {
            uint8_t mmsg[256];
            struct zizhan_hfi_buffer rb;
            uint8_t raw64[64];

            /* (a) CMD_BUFFER(slot 1) first, then PICTURE_TYPE(IDR) + DRAIN_LAST */
            memset(&rb, 0, sizeof(rb));
            rb.type = ZIZHAN_HFI_BUFFER_RAW;
            rb.index = 1u;
            rb.base_address = ly_mini->raw[1].iova;
            rb.buffer_size = raw_1080p_sz;
            rb.data_size = raw_1080p_sz;
            rb.timestamp = 777u;
            zizhan_vpu_hfi_encode_buffer(raw64, &rb);
            memset(mmsg, 0, sizeof(mmsg));
            uint32_t moff = 32u;
            zizhan_vpu_le32_put(mmsg + moff + 0x00u, 96u);
            zizhan_vpu_le32_put(mmsg + moff + 0x04u, ZIZHAN_HFI_CMD_BUFFER);
            zizhan_vpu_le32_put(mmsg + moff + 0x08u, ZIZHAN_HFI_FW_FLAGS_INFORMATION);
            zizhan_vpu_le32_put(mmsg + moff + 0x0cu, ZIZHAN_HFI_PAYLOAD_STRUCTURE);
            zizhan_vpu_le32_put(mmsg + moff + 0x10u, ZIZHAN_HFI_PORT_RAW);
            zizhan_vpu_le32_put(mmsg + moff + 0x14u, fw->fw_pkt_id++);
            memcpy(mmsg + moff + 32u, raw64, 64u);
            moff += 96u;
            moff += zizhan_vpu_hfi_write_packet_u32(
                mmsg + moff, ZIZHAN_HFI_PROP_PICTURE_TYPE, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW, fw->fw_pkt_id++, 1, ZIZHAN_HFI_PICTURE_IDR);
            moff += zizhan_vpu_hfi_write_packet_u32(
                mmsg + moff, ZIZHAN_HFI_INFO_FLAG_DRAIN_LAST, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
                ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, fw->fw_pkt_id++, 0, 0u);
            zizhan_vpu_hfi_write_header(mmsg, moff, 91u, fw->fw_hdr_id++, 3u);

            ms->hfi.picture_type = 0x2u; /* stale P-frame type before message */
            assert(zizhan_vpu_multi_parse_msg(mmsg, moff, ly_mini, ms) == ZIZHAN_VPU_DEC_OK);
            assert(ms->ready_count == 1u);
            assert(ms->ready_fifo[ms->ready_head].pic_type == ZIZHAN_HFI_PICTURE_IDR);
            assert(ms->hfi.drain_last_seen == 1 && ms->drain_completed == 1);

            /* (b) CMD_BUFFER(slot 2) first, then INFO_DATA_CORRUPT -> dropped */
            rb.index = 2u;
            rb.base_address = ly_mini->raw[2].iova;
            rb.timestamp = 778u;
            zizhan_vpu_hfi_encode_buffer(raw64, &rb);
            memset(mmsg, 0, sizeof(mmsg));
            moff = 32u;
            zizhan_vpu_le32_put(mmsg + moff + 0x00u, 96u);
            zizhan_vpu_le32_put(mmsg + moff + 0x04u, ZIZHAN_HFI_CMD_BUFFER);
            zizhan_vpu_le32_put(mmsg + moff + 0x08u, ZIZHAN_HFI_FW_FLAGS_INFORMATION);
            zizhan_vpu_le32_put(mmsg + moff + 0x0cu, ZIZHAN_HFI_PAYLOAD_STRUCTURE);
            zizhan_vpu_le32_put(mmsg + moff + 0x10u, ZIZHAN_HFI_PORT_RAW);
            zizhan_vpu_le32_put(mmsg + moff + 0x14u, fw->fw_pkt_id++);
            memcpy(mmsg + moff + 32u, raw64, 64u);
            moff += 96u;
            moff += zizhan_vpu_hfi_write_packet_u32(
                mmsg + moff, ZIZHAN_HFI_INFO_DATA_CORRUPT, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
                ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, fw->fw_pkt_id++, 0, 0u);
            zizhan_vpu_hfi_write_header(mmsg, moff, 91u, fw->fw_hdr_id++, 2u);
            assert(zizhan_vpu_multi_parse_msg(mmsg, moff, ly_mini, ms) == ZIZHAN_VPU_DEC_OK);
            assert(ms->ready_count == 1u && ms->frames_dropped == 1u);
            assert(ms->raw_slot_requeue_pending[2] == 1u);

            /* (c) Flag-marked CMD_OPEN before explicit 0x04000005 -> hfi_error_code == 0x04000005 */
            memset(mmsg, 0, sizeof(mmsg));
            moff = 32u;
            moff += zizhan_vpu_hfi_write_packet_u32(
                mmsg + moff, ZIZHAN_HFI_CMD_OPEN, ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR,
                ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_NONE, fw->fw_pkt_id++, 0, 0u);
            moff += zizhan_vpu_hfi_write_packet_u32(
                mmsg + moff, ZIZHAN_HFI_ERROR_INSUFFICIENT_RESOURCES, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
                ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, fw->fw_pkt_id++, 0, 0u);
            zizhan_vpu_hfi_write_header(mmsg, moff, 91u, fw->fw_hdr_id++, 2u);
            assert(zizhan_vpu_multi_parse_msg(mmsg, moff, ly_mini, ms) == ZIZHAN_VPU_DEC_ERR_SESSION_ERR);
            assert(ms->hfi.session_error == 1);
            assert(ms->hfi.hfi_error_code == ZIZHAN_HFI_ERROR_INSUFFICIENT_RESOURCES);
        }

        free(fw->dec_mem);
        free(fw->in_ring);
        free(fw->uc_mem);
        free(scratch);
        free(cfg);
        free(fw);
        free(ms);
        free(ly_mini);
    }

    /* 5. Dual-session PM lifecycle: 1 close + 1 active stays ON even >1500 ms; both close -> 1500 ms PM_OFF */
    {
        ZizhanVpuPmState pm;
        zizhan_vpu_pm_init(&pm, ZIZHAN_VPU_IDLE_OFF_TIMEOUT_MS);
        assert(zizhan_vpu_pm_acquire(&pm, 1000ULL) == ZIZHAN_VPU_PM_ACT_POWER_ON);
        assert(zizhan_vpu_pm_acquire(&pm, 1050ULL) == ZIZHAN_VPU_PM_ACT_NONE);
        assert(pm.active_sessions == 2u && pm.powered == 1 && pm.power_on_count == 1u);

        /* Close Session A at t=2000 ms while Session B remains open */
        assert(zizhan_vpu_pm_release(&pm, 2000ULL) == ZIZHAN_VPU_PM_ACT_NONE);
        assert(pm.active_sessions == 1u && pm.idle_timer_armed == 0 && pm.powered == 1);
        /* Poll well past 1500 ms (t=5000 ms): MUST NOT power off while Session B is active! */
        assert(zizhan_vpu_pm_poll_idle(&pm, 5000ULL) == ZIZHAN_VPU_PM_ACT_NONE);
        assert(pm.powered == 1 && pm.autosuspend_count == 0u);

        /* Close Session B at t=5200 ms -> arms 1500 ms timer (deadline = 6700 ms) */
        assert(zizhan_vpu_pm_release(&pm, 5200ULL) == ZIZHAN_VPU_PM_ACT_NONE);
        assert(pm.active_sessions == 0u && pm.idle_timer_armed == 1 && pm.idle_deadline_ms == 6700ULL);
        assert(zizhan_vpu_pm_poll_idle(&pm, 6699ULL) == ZIZHAN_VPU_PM_ACT_NONE);
        assert(pm.powered == 1);
        assert(zizhan_vpu_pm_poll_idle(&pm, 6700ULL) == ZIZHAN_VPU_PM_ACT_POWER_OFF);
        assert(pm.powered == 0 && pm.autosuspend_count == 1u);
    }

    free(ly_hevc);
    free(ly_h264);
}

static void test_vpu05_bframe_vecs_and_ready_fifo_guard(void) {
    assert(ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE == 2);
    assert(ZIZHAN_VPU_STATUS_ERR_ABORTED == -114);
    assert(ZIZHAN_VPU_MULTI_MAX_DPB_SLOTS == 20u);
    assert(ZIZHAN_VPU_MULTI_PTS_RING_SIZE == 256u);

    /* 1. Verify NAL converter handles 720p High Profile H.264 & Main Profile HEVC B-frame vectors */
    ZizhanVpuNalState *nst = (ZizhanVpuNalState *)calloc(1u, sizeof(*nst));
    uint8_t *annexb = (uint8_t *)calloc(1u, 65536u);
    assert(nst && annexb);

    assert(zizhan_vpu_nal_configure(
               nst, ZIZHAN_VPU_CODEC_H264, ZIZHAN_VPU_NAL_FMT_AVCC,
               kZizhanVpu720pBframeAvcC, sizeof(kZizhanVpu720pBframeAvcC)) == ZIZHAN_VPU_STATUS_OK);
    for (uint32_t i = 0u; i < 6u; ++i) {
        size_t out_len = 0u;
        int is_key = 0;
        assert(zizhan_vpu_nal_to_annexb(
                   nst, kZizhanVpuH264_720pBframeVecs[i].sample,
                   kZizhanVpuH264_720pBframeVecs[i].sample_bytes,
                   annexb, 65536u, &out_len, &is_key) == ZIZHAN_VPU_STATUS_OK);
        assert(is_key == (int)kZizhanVpuH264_720pBframeVecs[i].is_idr);
        assert(out_len > kZizhanVpuH264_720pBframeVecs[i].sample_bytes - 4u);
    }

    assert(zizhan_vpu_nal_configure(
               nst, ZIZHAN_VPU_CODEC_HEVC, ZIZHAN_VPU_NAL_FMT_HVCC,
               kZizhanVpu720pBframeHvcC, sizeof(kZizhanVpu720pBframeHvcC)) == ZIZHAN_VPU_STATUS_OK);
    for (uint32_t i = 0u; i < 6u; ++i) {
        size_t out_len = 0u;
        int is_key = 0;
        assert(zizhan_vpu_nal_to_annexb(
                   nst, kZizhanVpuHevc_720pBframeVecs[i].sample,
                   kZizhanVpuHevc_720pBframeVecs[i].sample_bytes,
                   annexb, 65536u, &out_len, &is_key) == ZIZHAN_VPU_STATUS_OK);
        assert(is_key == (int)kZizhanVpuHevc_720pBframeVecs[i].is_idr);
        assert(out_len > kZizhanVpuHevc_720pBframeVecs[i].sample_bytes - 4u);
    }

    /* 2. Verify unpopped internal ready_fifo slot is never clobbered by 0xA5 sentinel fill */
    ZizhanVpuMultiLayout *ly = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly));
    ZizhanVpuMultiSession *ms = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms));
    assert(ly && ms);
    assert(zizhan_vpu_multi_layout_init(ly, 0u, 128u, 128u, 4u) == 0);
    uint8_t *dec_va = (uint8_t *)calloc(1u, ly->decode_backing_bytes);
    uint8_t *uc_va = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
    assert(dec_va && uc_va);
    zizhan_vpu_queues_init(uc_va, ZIZHAN_VPU_IOVA_BASE,
                           (volatile uint32_t *)(uintptr_t)(uc_va + ZIZHAN_IRIS_SFR_OFFSET));
    ms->hfi.session_id = 77u;
    ms->hfi.dst_width = 128u;
    ms->hfi.dst_height = 128u;
    ms->ready_head = 0u;
    ms->ready_count = 1u;
    ms->ready_fifo[0].slot = 0u;
    dec_va[ly->raw[0].backing_offset] = 0x52u; /* Decoded pixel byte */

    uint32_t hdr = 1u;
    uint32_t pkt = 1u;
    ZizhanVpuMultiIo io;
    memset(&io, 0, sizeof(io));
    io.uc_va = uc_va;
    io.io_header_id = &hdr;
    io.io_packet_id = &pkt;
    assert(zizhan_vpu_multi_requeue_raw_slot(&io, ly, dec_va, ms, 0u) == ZIZHAN_VPU_DEC_OK);
    assert(dec_va[ly->raw[0].backing_offset] == 0x52u); /* Preserved, NOT overwritten with 0xA5! */
    assert(ms->raw_slot_in_fw[0] == 0u);

    free(uc_va);
    free(dec_va);
    free(ms);
    free(ly);
    free(annexb);
    free(nst);
}

static int svc_mock_flag_cb(void *ctx) {
    const int *p = (const int *)ctx;
    if (p && *p != 0) {
        return 1;
    }
    return 0;
}

static void svc_noop_vidc_w32(void *ctx, uint32_t off, uint32_t val) {
    (void)ctx;
    (void)off;
    (void)val;
}

static void test_vpu05_gate_a_close_no_output_abort_and_drain_drc(void) {
    /* 1. [P0-1] Close IO policy & QUARANTINE_SESSION no-unmap-before-PAS_SHUTDOWN invariants */
    {
        int use_preempt = 1;
        uint32_t polls = 0u;
        /* Normal close while WillSleep is NOT running: sleep_in_progress=NULL, normal polls */
        zizhan_vpu_close_select_io_policy(0ULL, 0, 120u, 50u, &use_preempt, &polls);
        assert(use_preempt == 0 && polls == 120u);
        /* User/SIGKILL close concurrent with WillSleep (deadline==0): NEVER mount sleepInProgressUserCb! */
        zizhan_vpu_close_select_io_policy(0ULL, 1, 120u, 50u, &use_preempt, &polls);
        assert(use_preempt == 0 && polls == 50u);
        /* Active zizhan_vpu_sleep_preempt (deadline!=0): mount sleepPreemptExpiredCb + sleep polls */
        zizhan_vpu_close_select_io_policy(5000ULL, 1, 120u, 50u, &use_preempt, &polls);
        assert(use_preempt == 1 && polls == 50u);

        assert(zizhan_vpu_close_may_unmap_slot_smmu(ZIZHAN_VPU_CLOSE_FAULT_NONE, 0) == 1);
        assert(zizhan_vpu_close_may_unmap_slot_smmu(ZIZHAN_VPU_CLOSE_FAULT_NONE, 1) == 0);
        assert(zizhan_vpu_close_may_unmap_slot_smmu(ZIZHAN_VPU_CLOSE_FAULT_QUARANTINE_SESSION, 0) == 0);
        assert(zizhan_vpu_close_may_unmap_slot_smmu(ZIZHAN_VPU_CLOSE_FAULT_POWER_OFF_NOW, 0) == 0);
    }

    /* 2. [P0-1 + P1-4] zizhan_vpu_multi_close under concurrent WillSleep + owner_aborted=1 does NOT
     *    early-exit at 0 ms, waits boundedly for STOP(RAW)->STOP(BS)->CLOSE ACKs, and wait_flag
     *    distinguishes ERR_ABORTED vs ERR_SLEEPING vs ERR_TIMEOUT across setup_output/open/configure */
    {
        ZizhanVpuMultiLayout *ly = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly));
        ZizhanVpuMultiSession *ms = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms));
        MockIris2Fw *fw = (MockIris2Fw *)calloc(1u, sizeof(*fw));
        ZizhanVpuConfigArgs *cfg = (ZizhanVpuConfigArgs *)calloc(1u, sizeof(*cfg));
        uint8_t *scratch = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u);
        assert(ly && ms && fw && cfg && scratch);
        assert(zizhan_vpu_multi_layout_init(ly, 0u, 128u, 128u, 8u) == 0);

        fw->uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
        fw->in_ring = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_RING_BYTES);
        fw->dec_mem = (uint8_t *)calloc(1u, ly->decode_backing_bytes);
        assert(fw->uc_mem && fw->in_ring && fw->dec_mem);
        fw->ly = ly;
        fw->fw_hdr_id = 1u;
        fw->fw_pkt_id = 1u;
        zizhan_vpu_queues_init(fw->uc_mem, ZIZHAN_VPU_IOVA_BASE,
                               (volatile uint32_t *)(uintptr_t)(fw->uc_mem + ZIZHAN_IRIS_SFR_OFFSET));

        uint32_t hdr = 1u;
        uint32_t pkt = 1u;
        int owner_abort = 0;
        int sleep_abort = 0;
        ZizhanVpuMultiIo io;
        memset(&io, 0, sizeof(io));
        io.uc_va = fw->uc_mem;
        io.io_header_id = &hdr;
        io.io_packet_id = &pkt;
        io.vidc_io.context = fw;
        io.vidc_io.read32 = mock_vidc_read32;
        io.vidc_io.write32 = mock_vidc_write32;
        io.vidc_io.delay_us = mock_vidc_delay;
        io.poll_pause_us = mock_vidc_delay;
        io.clean_poc = mock_clean_poc;
        io.clean_ctx = fw;
        io.owner_aborted = svc_mock_flag_cb;
        io.owner_abort_ctx = &owner_abort;
        io.sleep_in_progress = svc_mock_flag_cb;
        io.status_ctx = &sleep_abort;
        io.cmd_poll_limit = 16u;
        io.ipsc_poll_limit = 16u;
        io.frame_poll_limit = 16u;

        /* Verify wait_fail_status classification directly */
        owner_abort = 1;
        sleep_abort = 0;
        assert(zizhan_vpu_multi_wait_fail_status(&io, ZIZHAN_VPU_DEC_ERR_TIMEOUT) ==
               ZIZHAN_VPU_STATUS_ERR_ABORTED);
        owner_abort = 0;
        sleep_abort = 1;
        assert(zizhan_vpu_multi_wait_fail_status(&io, ZIZHAN_VPU_DEC_ERR_TIMEOUT) ==
               ZIZHAN_VPU_STATUS_ERR_SLEEPING);
        sleep_abort = 0;
        assert(zizhan_vpu_multi_wait_fail_status(&io, ZIZHAN_VPU_DEC_ERR_TIMEOUT) ==
               ZIZHAN_VPU_STATUS_ERR_TIMEOUT);
        assert(zizhan_vpu_multi_wait_fail_status(&io, ZIZHAN_VPU_DEC_ERR_UNSUPPORTED_STREAM) ==
               ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED);
        assert(zizhan_vpu_multi_wait_fail_status(&io, ZIZHAN_VPU_DEC_ERR_SESSION_ERR) ==
               ZIZHAN_VPU_STATUS_ERR_HFI_SESSION);

        /* Verify setup_output subscribe_raw_ack_count < 2 loop fast-aborts on owner_abort & sleep_abort */
        assert(zizhan_vpu_multi_open(
                   ms, 91u, ZIZHAN_VPU_CODEC_H264, 128u, 128u,
                   ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER, &io, ly) == ZIZHAN_VPU_STATUS_OK);
        cfg->abi_version = ZIZHAN_VPU_ABI_VERSION;
        cfg->session_id = 91u;
        cfg->nal_format = ZIZHAN_VPU_NAL_FMT_AVCC;
        cfg->pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
        cfg->output_order = ZIZHAN_VPU_ORDER_DECODE;
        cfg->extradata_bytes = sizeof(kZizhanVpuSampleAvcC);
        memcpy(cfg->extradata, kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC));
        assert(zizhan_vpu_multi_configure(ms, cfg, &io, ly, fw->dec_mem, NULL) == ZIZHAN_VPU_STATUS_OK);

        /* Replace write32 with a silent sink temporarily to test subscribe_raw_ack_count < 2 abort */
        ZizhanVpuMultiIo mute_io = io;
        mute_io.vidc_io.write32 = svc_noop_vidc_w32;
        owner_abort = 1;
        const uint32_t d0 = fw->delay_calls;
        assert(zizhan_vpu_multi_setup_output(ms, &mute_io, ly, fw->dec_mem, 0) ==
               ZIZHAN_VPU_STATUS_ERR_ABORTED);
        assert(fw->delay_calls == d0);
        owner_abort = 0;
        sleep_abort = 1;
        assert(zizhan_vpu_multi_setup_output(ms, &mute_io, ly, fw->dec_mem, 0) ==
               ZIZHAN_VPU_STATUS_ERR_SLEEPING);
        assert(fw->delay_calls == d0);
        sleep_abort = 0;

        /* Re-init queues cleanly and decode 1 frame so both input_started=1 and output_started=1 */
        zizhan_vpu_queues_init(fw->uc_mem, ZIZHAN_VPU_IOVA_BASE,
                               (volatile uint32_t *)(uintptr_t)(fw->uc_mem + ZIZHAN_IRIS_SFR_OFFSET));
        memset(ms, 0, sizeof(*ms));
        assert(zizhan_vpu_multi_open(
                   ms, 92u, ZIZHAN_VPU_CODEC_H264, 128u, 128u,
                   ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER, &io, ly) == ZIZHAN_VPU_STATUS_OK);
        cfg->session_id = 92u;
        assert(zizhan_vpu_multi_configure(ms, cfg, &io, ly, fw->dec_mem, NULL) == ZIZHAN_VPU_STATUS_OK);
        ZizhanVpuDecodeArgs da;
        ZizhanVpuDecodeOut dout;
        memset(&da, 0, sizeof(da));
        da.session_id = 92u;
        da.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
        da.frame_id = 1ULL;
        da.pts_us = 1000LL;
        da.bitstream_bytes = kZizhanVpuH264MultiVecs[0].avcc_bytes;
        assert(zizhan_vpu_multi_decode_frame(
                   ms, &da, kZizhanVpuH264MultiVecs[0].avcc, scratch,
                   ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u, &io, ly,
                   fw->in_ring, fw->dec_mem, NULL, 0u, &dout) == ZIZHAN_VPU_STATUS_OK);

        /* [P0-1] Close while WillSleep is active (deadline==0 -> sleep_in_progress=NULL) AND
         * owner_abort==1: MUST NOT 0ms-abort, MUST complete STOP(RAW)->STOP(BS)->CLOSE cleanly! */
        owner_abort = 1;
        int use_preempt = 0;
        uint32_t close_polls = 0u;
        zizhan_vpu_close_select_io_policy(0ULL, 1 /* sleep_in_progress */, 16u, 8u, &use_preempt, &close_polls);
        assert(use_preempt == 0 && close_polls == 8u);
        ZizhanVpuMultiIo close_io = io;
        close_io.sleep_in_progress = NULL;
        close_io.cmd_poll_limit = close_polls;
        assert(zizhan_vpu_multi_close(ms, &close_io, ly) == ZIZHAN_VPU_STATUS_OK);
        assert(ms->hfi.stop_raw_acked == 1 && ms->hfi.stop_bitstream_acked == 1 && ms->hfi.session_closed == 1);

        free(scratch);
        free(cfg);
        free(fw->dec_mem);
        free(fw->in_ring);
        free(fw->uc_mem);
        free(fw);
        free(ms);
        free(ly);
    }

    /* 3. [P1-1 + P2-1] Port-isolated HFI_PROP_NO_OUTPUT + non-LAST empty corrupt RAW accounting +
     *    DECODE_ORDER 0-poll dropped-frame early exit + drain_step/flush DynamicIpsc handling */
    {
        ZizhanVpuMultiLayout *ly = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly));
        ZizhanVpuMultiSession *ms = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms));
        uint8_t *uc_va = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
        uint8_t *in_ring = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_RING_BYTES);
        assert(ly && ms && uc_va && in_ring);
        assert(zizhan_vpu_multi_layout_init(ly, 0u, 128u, 128u, 4u) == 0);
        uint8_t *dec_va = (uint8_t *)calloc(1u, ly->decode_backing_bytes);
        uint8_t *scratch = (uint8_t *)calloc(1u, 65536u);
        assert(dec_va && scratch);
        zizhan_vpu_queues_init(uc_va, ZIZHAN_VPU_IOVA_BASE,
                               (volatile uint32_t *)(uintptr_t)(uc_va + ZIZHAN_IRIS_SFR_OFFSET));

        ms->abi_codec = ZIZHAN_VPU_CODEC_H264;
        ms->output_order = ZIZHAN_VPU_ORDER_DECODE;
        ms->configured = 1;
        ms->hfi.session_id = 61u;
        ms->hfi.session_opened = 1;
        ms->hfi.input_started = 1;
        ms->hfi.output_started = 1;
        ms->hfi.src_width = 128u;
        ms->hfi.src_height = 128u;
        ms->hfi.dst_width = 128u;
        ms->hfi.dst_height = 128u;
        ms->hfi.crop_width = 128u;
        ms->hfi.crop_height = 128u;
        ms->next_hw_tag = 1000ULL;

        /* Record tag=1000 (valid output on PORT_RAW) and tag=1001 (dropped on PORT_BITSTREAM) */
        zizhan_vpu_pts_record(ms, 1000ULL, 10ULL, 33333LL);
        zizhan_vpu_pts_record(ms, 1001ULL, 11ULL, 66666LL);
        ms->in_slot_busy[0] = 1u;
        ms->raw_slot_in_fw[0] = 1u;
        ms->frames_in = 2ULL;
        ms->hfi.input_done_count = 1;

        /* Build ONE bundled HFI message containing:
         *   pkt[0] = HFI_PROP_NO_OUTPUT on PORT_BITSTREAM
         *   pkt[1] = HFI_CMD_BUFFER(BITSTREAM, slot=0, tag=1001) on PORT_BITSTREAM
         *   pkt[2] = HFI_CMD_BUFFER(RAW, slot=0, data_size=24576, tag=1000) on PORT_RAW */
        uint8_t msg[512];
        uint32_t off = 32u;
        uint32_t p_id = 1u;
        off += zizhan_vpu_hfi_write_packet_u32(
            msg + off, ZIZHAN_HFI_PROP_NO_OUTPUT, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
            ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, p_id++, 0, 0u);

        struct zizhan_hfi_buffer bb;
        uint8_t b64[64];
        memset(&bb, 0, sizeof(bb));
        bb.type = ZIZHAN_HFI_BUFFER_BITSTREAM;
        bb.index = 0u;
        bb.base_address = ly->input_slots[0].iova;
        bb.buffer_size = ly->input_slots[0].alloc_bytes;
        bb.data_size = 64u;
        bb.timestamp = 1001ULL;
        zizhan_vpu_hfi_encode_buffer(b64, &bb);
        zizhan_vpu_le32_put(msg + off + 0x00u, 96u);
        zizhan_vpu_le32_put(msg + off + 0x04u, ZIZHAN_HFI_CMD_BUFFER);
        zizhan_vpu_le32_put(msg + off + 0x08u, ZIZHAN_HFI_FW_FLAGS_INFORMATION);
        zizhan_vpu_le32_put(msg + off + 0x0cu, ZIZHAN_HFI_PAYLOAD_STRUCTURE);
        zizhan_vpu_le32_put(msg + off + 0x10u, ZIZHAN_HFI_PORT_BITSTREAM);
        zizhan_vpu_le32_put(msg + off + 0x14u, p_id++);
        zizhan_vpu_le32_put(msg + off + 0x18u, 0u);
        zizhan_vpu_le32_put(msg + off + 0x1cu, 0u);
        memcpy(msg + off + 32u, b64, 64u);
        off += 96u;

        memset(&bb, 0, sizeof(bb));
        bb.type = ZIZHAN_HFI_BUFFER_RAW;
        bb.index = 0u;
        bb.base_address = ly->raw[0].iova;
        bb.buffer_size = 24576u;
        bb.data_size = 24576u;
        bb.timestamp = 1000ULL;
        zizhan_vpu_hfi_encode_buffer(b64, &bb);
        zizhan_vpu_le32_put(msg + off + 0x00u, 96u);
        zizhan_vpu_le32_put(msg + off + 0x04u, ZIZHAN_HFI_CMD_BUFFER);
        zizhan_vpu_le32_put(msg + off + 0x08u, ZIZHAN_HFI_FW_FLAGS_INFORMATION);
        zizhan_vpu_le32_put(msg + off + 0x0cu, ZIZHAN_HFI_PAYLOAD_STRUCTURE);
        zizhan_vpu_le32_put(msg + off + 0x10u, ZIZHAN_HFI_PORT_RAW);
        zizhan_vpu_le32_put(msg + off + 0x14u, p_id++);
        zizhan_vpu_le32_put(msg + off + 0x18u, 0u);
        zizhan_vpu_le32_put(msg + off + 0x1cu, 0u);
        memcpy(msg + off + 32u, b64, 64u);
        off += 96u;
        zizhan_vpu_hfi_write_header(msg, off, 61u, 1u, 3u);

        assert(zizhan_vpu_multi_parse_msg(msg, off, ly, ms) == ZIZHAN_VPU_DEC_OK);
        assert(ms->frames_dropped == 1ULL);
        assert(ms->pts_ring[1001ULL % ZIZHAN_VPU_MULTI_PTS_RING_SIZE].valid == 0); /* 1001 discarded */
        assert(ms->ready_count == 1u); /* PORT_RAW tag=1000 preserved, NOT dropped! */

        uint32_t hdr = 1u;
        uint32_t pkt = 1u;
        MockIris2Fw dummy_fw;
        memset(&dummy_fw, 0, sizeof(dummy_fw));
        dummy_fw.uc_mem = uc_va;
        dummy_fw.fw_hdr_id = 2u;
        dummy_fw.fw_pkt_id = 10u;
        ZizhanVpuMultiIo io;
        memset(&io, 0, sizeof(io));
        io.uc_va = uc_va;
        io.io_header_id = &hdr;
        io.io_packet_id = &pkt;
        io.vidc_io.context = &dummy_fw;
        io.vidc_io.read32 = mock_vidc_read32;
        io.vidc_io.write32 = svc_noop_vidc_w32;
        io.vidc_io.delay_us = mock_vidc_delay;
        io.poll_pause_us = mock_vidc_delay;
        io.cmd_poll_limit = 8u;
        io.frame_poll_limit = 64u;

        ZizhanVpuDecodeOut out0;
        assert(zizhan_vpu_multi_pop_ready(ms, &io, ly, dec_va, NULL, 0u, &out0) == 1);
        assert(out0.out_frame_id == 10ULL && out0.out_pts_us == 33333LL);
        assert(zizhan_vpu_multi_all_frames_accounted(ms) == 1);

        /* Non-LAST empty RAW buffer with DATA_CORRUPT increments frames_dropped & cleans pts_ring */
        zizhan_vpu_pts_record(ms, 1002ULL, 12ULL, 99999LL);
        ms->frames_in = 3ULL;
        ms->hfi.input_done_count = 3;
        ms->raw_slot_in_fw[1] = 1u;
        off = 32u;
        off += zizhan_vpu_hfi_write_packet_u32(
            msg + off, ZIZHAN_HFI_INFO_DATA_CORRUPT, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
            ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, p_id++, 0, 0u);
        memset(&bb, 0, sizeof(bb));
        bb.type = ZIZHAN_HFI_BUFFER_RAW;
        bb.index = 1u;
        bb.base_address = ly->raw[1].iova;
        bb.buffer_size = 24576u;
        bb.data_size = 0u; /* Empty non-LAST corrupt RAW buffer */
        bb.timestamp = 1002ULL;
        zizhan_vpu_hfi_encode_buffer(b64, &bb);
        zizhan_vpu_le32_put(msg + off + 0x00u, 96u);
        zizhan_vpu_le32_put(msg + off + 0x04u, ZIZHAN_HFI_CMD_BUFFER);
        zizhan_vpu_le32_put(msg + off + 0x08u, ZIZHAN_HFI_FW_FLAGS_INFORMATION);
        zizhan_vpu_le32_put(msg + off + 0x0cu, ZIZHAN_HFI_PAYLOAD_STRUCTURE);
        zizhan_vpu_le32_put(msg + off + 0x10u, ZIZHAN_HFI_PORT_RAW);
        zizhan_vpu_le32_put(msg + off + 0x14u, p_id++);
        zizhan_vpu_le32_put(msg + off + 0x18u, 0u);
        zizhan_vpu_le32_put(msg + off + 0x1cu, 0u);
        memcpy(msg + off + 32u, b64, 64u);
        off += 96u;
        zizhan_vpu_hfi_write_header(msg, off, 61u, 2u, 2u);
        assert(zizhan_vpu_multi_parse_msg(msg, off, ly, ms) == ZIZHAN_VPU_DEC_OK);
        assert(ms->frames_dropped == 2ULL);
        assert(ms->pts_ring[1002ULL % ZIZHAN_VPU_MULTI_PTS_RING_SIZE].valid == 0);

        /* DECODE_ORDER early-exit when firmware drops frame via NO_OUTPUT: 0 pause stalls + DROPPED flag! */
        zizhan_vpu_pts_record(ms, 1003ULL, 13ULL, 120000LL);
        ms->frames_in = 4ULL;
        ms->in_slot_busy[2] = 1u;
        off = 32u;
        off += zizhan_vpu_hfi_write_packet_u32(
            msg + off, ZIZHAN_HFI_PROP_NO_OUTPUT, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
            ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, p_id++, 0, 0u);
        memset(&bb, 0, sizeof(bb));
        bb.type = ZIZHAN_HFI_BUFFER_BITSTREAM;
        bb.index = 2u;
        bb.base_address = ly->input_slots[2].iova;
        bb.buffer_size = ly->input_slots[2].alloc_bytes;
        bb.data_size = 32u;
        bb.timestamp = 1003ULL;
        zizhan_vpu_hfi_encode_buffer(b64, &bb);
        zizhan_vpu_le32_put(msg + off + 0x00u, 96u);
        zizhan_vpu_le32_put(msg + off + 0x04u, ZIZHAN_HFI_CMD_BUFFER);
        zizhan_vpu_le32_put(msg + off + 0x08u, ZIZHAN_HFI_FW_FLAGS_INFORMATION);
        zizhan_vpu_le32_put(msg + off + 0x0cu, ZIZHAN_HFI_PAYLOAD_STRUCTURE);
        zizhan_vpu_le32_put(msg + off + 0x10u, ZIZHAN_HFI_PORT_BITSTREAM);
        zizhan_vpu_le32_put(msg + off + 0x14u, p_id++);
        zizhan_vpu_le32_put(msg + off + 0x18u, 0u);
        zizhan_vpu_le32_put(msg + off + 0x1cu, 0u);
        memcpy(msg + off + 32u, b64, 64u);
        off += 96u;
        zizhan_vpu_hfi_write_header(msg, off, 61u, 3u, 2u);
        {
            volatile struct qcom_iris_queue_table *tbl =
                (volatile struct qcom_iris_queue_table *)(uintptr_t)uc_va;
            volatile struct qcom_iris_queue_header *qh = &tbl->q_hdr[ZIZHAN_IRIS_MSG_Q];
            uint8_t *ring = uc_va + zizhan_vpu_queue_offset(ZIZHAN_IRIS_MSG_Q);
            memcpy(ring + qh->write_idx * 4u, msg, off);
            qh->write_idx += off / 4u;
        }
        dummy_fw.delay_calls = 0u;
        ZizhanVpuDecodeArgs da;
        ZizhanVpuDecodeOut dout;
        memset(&da, 0, sizeof(da));
        da.session_id = 61u;
        da.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
        da.bitstream_bytes = 0u;
        assert(zizhan_vpu_multi_decode_frame(
                   ms, &da, NULL, scratch, 65536u, &io, ly,
                   in_ring, dec_va, NULL, 0u, &dout) == ZIZHAN_VPU_STATUS_NEED_MORE);
        assert((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_DROPPED) != 0u);
        assert(dummy_fw.delay_calls == 0u); /* Exited immediately without burning 64 polls! */
        assert(ms->frames_dropped == 3ULL);

        /* [P2-1] drain_step & flush with ready_count==0 && dynamic_ipsc_pending!=0 in zero-copy:
         * sends real HFI_CMD_STOP(PORT_RAW), drains ACK, and returns DYNAMIC_RES_CHANGE! */
        dummy_fw.ly = ly;
        dummy_fw.open_sid = 61u;
        io.vidc_io.write32 = mock_vidc_write32;
        ms->zero_copy_mode = 1;
        ms->dynamic_ipsc_pending = 1;
        ms->hfi.ipsc_received = 1;
        ms->hfi.output_started = 1;
        ms->hfi.dst_width = 256u;
        ms->hfi.dst_height = 256u;
        ms->hfi.crop_width = 256u;
        ms->hfi.crop_height = 256u;
        assert(zizhan_vpu_multi_drain_already_idle(ms) == 0);
        int done = 0;
        assert(zizhan_vpu_multi_drain_step(
                   ms, &io, ly, dec_va, NULL, 0u, 50u, &dout, &done) ==
               ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE);
        assert(done == 0 && ms->hfi.output_started == 0 &&
               dout.crop_width == 256u && dout.crop_height == 256u);

        ms->dynamic_ipsc_pending = 1;
        ms->hfi.output_started = 1;
        ZizhanVpuFlushArgs fa;
        ZizhanVpuFlushOut fo;
        memset(&fa, 0, sizeof(fa));
        fa.session_id = 61u;
        fa.mode = ZIZHAN_VPU_FLUSH_DRAIN;
        assert(zizhan_vpu_multi_flush(ms, &fa, &io, ly, dec_va, NULL, 0u, &fo) ==
               ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE);
        assert(ms->hfi.output_started == 0);

        free(scratch);
        free(dec_va);
        free(in_ring);
        free(uc_va);
        free(ms);
        free(ly);
    }
}

/* VPU-05 R3 regression: non-A2H/A2HWD sub-block status bits (BIT(0)/BIT(1)/BIT(4)/BIT(8)/BIT(30))
 * MUST NEVER trigger false 0x05000001 SYS_ERROR across ISR, SYS_INIT or session poll paths, while
 * WRAPPER_INTR_MASK keeps ONLY BIT(2) (A2H) + BIT(3) (A2HWD) unmasked and BIT(3) (A2HWD) still
 * 100% triggers watchdog interception and storm masking. */
static void test_vpu05_r3_wrapper_intr_spurious_bits_vs_a2hwd(void) {
    ZizhanVpuMultiLayout *ly = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly));
    ZizhanVpuMultiSession *ms = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms));
    MockIris2Fw *fw = (MockIris2Fw *)calloc(1u, sizeof(*fw));
    assert(ly && ms && fw);

    assert(zizhan_vpu_multi_layout_init_codec(
               ly, 0u, ZIZHAN_VPU_CODEC_HEVC, 1280u, 720u, 8u) == 0);
    fw->uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
    fw->in_ring = (uint8_t *)calloc(1u, ly->input_backing_bytes);
    fw->dec_mem = (uint8_t *)calloc(1u, ly->decode_backing_bytes);
    uint8_t *shared_raw = (uint8_t *)calloc(1u, ZIZHAN_VPU_SHARED_RAW_BYTES);
    uint8_t *scratch = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u);
    assert(fw->uc_mem && fw->in_ring && fw->dec_mem && shared_raw && scratch);

    fw->ly = ly;
    fw->fw_hdr_id = 1u;
    fw->fw_pkt_id = 1u;
    fw->cur_w = 1280u;
    fw->cur_h = 720u;
    zizhan_vpu_queues_init(fw->uc_mem, ZIZHAN_VPU_IOVA_BASE,
                           (volatile uint32_t *)(uintptr_t)(fw->uc_mem + ZIZHAN_IRIS_SFR_OFFSET));

    uint32_t host_hdr_id = 1u;
    uint32_t host_pkt_id = 1u;
    ZizhanVpuMultiIo io;
    memset(&io, 0, sizeof(io));
    io.uc_va = fw->uc_mem;
    io.io_header_id = &host_hdr_id;
    io.io_packet_id = &host_pkt_id;
    io.vidc_io.context = fw;
    io.vidc_io.read32 = mock_vidc_read32;
    io.vidc_io.write32 = mock_vidc_write32;
    io.vidc_io.delay_us = mock_vidc_delay;
    io.poll_pause_us = mock_vidc_delay;
    io.clean_poc = mock_clean_poc;
    io.clean_ctx = fw;
    io.watchdog_fired = mock_watchdog_fired;
    io.sleep_in_progress = mock_sleep_in_progress;
    io.status_ctx = fw;
    io.cmd_poll_limit = 16u;
    io.ipsc_poll_limit = 16u;
    io.frame_poll_limit = 32u;

    /* 1. WRAPPER_INTR_MASK boot init: regardless of reset value (0x0 or 0x7fffff), ONLY BIT(2) (A2H)
     *    and BIT(3) (A2HWD) are unmasked (0) and all ~0xCu bits are masked (1 -> 0xfffffff3). */
    const uint32_t reset_masks[] = {0x00000000u, 0x007fffffu, 0xffffffffu};
    for (size_t i = 0u; i < sizeof(reset_masks) / sizeof(reset_masks[0]); ++i) {
        uint32_t ctrl_st = 0u;
        fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_MASK / 4u] = reset_masks[i];
        fw->regs[ZIZHAN_VPU_REG_CTRL_STATUS / 4u] = 0u;
        assert(zizhan_vpu_vidc_preset_and_boot(
                   &io.vidc_io, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE,
                   ZIZHAN_VPU_IOVA_BASE + ZIZHAN_IRIS_SFR_OFFSET, 16u, &ctrl_st) == 0);
        assert(fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_MASK / 4u] == ZIZHAN_VPU_WRAPPER_INTR_HOST_MASK);
        assert(ZIZHAN_VPU_WRAPPER_INTR_HOST_MASK == 0xfffffff3u);
    }

    /* 2. Inject benign non-A2H/A2HWD bits (BIT(0), BIT(1), BIT(4), BIT(8), BIT(30), combined, and
     *    co-asserted with A2H BIT(2)) into both ISR helper and session poll: NEVER 0x05000001! */
    const uint32_t benign_bits[] = {
        (1u << 0),
        (1u << 1),
        (1u << 4),
        (1u << 8),
        ZIZHAN_VPU_CTRL_IDLE_MSG,
        (1u << 0) | (1u << 1) | (1u << 4) | (1u << 8) | ZIZHAN_VPU_CTRL_IDLE_MSG,
    };
    for (size_t i = 0u; i < sizeof(benign_bits) / sizeof(benign_bits[0]); ++i) {
        fw->a2h_clr_writes = 0u;
        fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_MASK / 4u] = 0u; /* Even if drifted unmasked */
        fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] = benign_bits[i];
        assert(zizhan_vpu_handle_wrapper_intr(&io.vidc_io) == 0);
        assert(fw->a2h_clr_writes == 0u); /* BIT(2) not set -> must not write A2HSOFTINTCLR */
        assert(fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_MASK / 4u] == ZIZHAN_VPU_WRAPPER_INTR_HOST_MASK);

        ms->hfi.sys_error = 0;
        ms->hfi.hfi_error_code = 0u;
        assert(zizhan_vpu_multi_poll(&io, ly, ms) == ZIZHAN_VPU_DEC_OK);
        assert(ms->hfi.sys_error == 0 && ms->hfi.hfi_error_code == 0u);
        assert(fw->a2h_clr_writes == 0u);

        /* Co-asserted with A2H (BIT(2)): clears BIT(2) via A2HSOFTINTCLR without false 0x05000001 */
        fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] =
            benign_bits[i] | ZIZHAN_VPU_WRAPPER_INTR_A2H;
        assert(zizhan_vpu_multi_poll(&io, ly, ms) == ZIZHAN_VPU_DEC_OK);
        assert(ms->hfi.sys_error == 0 && ms->hfi.hfi_error_code == 0u);
        assert(fw->a2h_clr_writes == 1u);
        assert((fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] & ZIZHAN_VPU_WRAPPER_INTR_A2H) == 0u);
        assert(fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] == benign_bits[i]);
    }
    fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] = 0u;

    /* 3. Reproduce R3 Stage 9 HEVC 720p B-frame decode with BIT(0)|BIT(1)|BIT(4)|BIT(8) persistently
     *    high in WRAPPER_INTR_STATUS on every poll: all 6 B-frame packets decode & close cleanly! */
    fw->persistent_spurious_intr = (1u << 0) | (1u << 1) | (1u << 4) | (1u << 8);
    assert(zizhan_vpu_multi_open(
               ms, 9u, ZIZHAN_VPU_CODEC_HEVC, 1280u, 720u,
               ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER, &io, ly) == ZIZHAN_VPU_STATUS_OK);
    ZizhanVpuConfigArgs *cfg = (ZizhanVpuConfigArgs *)calloc(1u, sizeof(*cfg));
    assert(cfg != NULL);
    cfg->abi_version = ZIZHAN_VPU_ABI_VERSION;
    cfg->session_id = 9u;
    cfg->nal_format = ZIZHAN_VPU_NAL_FMT_HVCC;
    cfg->pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
    cfg->output_order = ZIZHAN_VPU_ORDER_DECODE;
    cfg->width = 1280u;
    cfg->height = 720u;
    cfg->extradata_bytes = sizeof(kZizhanVpu720pBframeHvcC);
    memcpy(cfg->extradata, kZizhanVpu720pBframeHvcC, sizeof(kZizhanVpu720pBframeHvcC));
    uint32_t min_bufs = 0u;
    assert(zizhan_vpu_multi_configure(ms, cfg, &io, ly, fw->dec_mem, &min_bufs) == ZIZHAN_VPU_STATUS_OK);
    for (uint32_t i = 0u; i < 6u; ++i) {
        const ZizhanVpuBframeVec *bv = &kZizhanVpuHevc_720pBframeVecs[i];
        ZizhanVpuDecodeArgs d_in;
        ZizhanVpuDecodeOut d_out;
        memset(&d_in, 0, sizeof(d_in));
        d_in.session_id = 9u;
        d_in.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
        d_in.frame_id = (uint64_t)(i + 1u);
        d_in.pts_us = (int64_t)(bv->pts_idx + 1u) * 33333LL;
        d_in.bitstream_bytes = bv->sample_bytes;
        assert(zizhan_vpu_multi_decode_frame(
                   ms, &d_in, bv->sample, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
                   &io, ly, fw->in_ring, fw->dec_mem,
                   shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES, &d_out) == ZIZHAN_VPU_STATUS_OK);
        assert((d_out.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u);
        assert(ms->hfi.sys_error == 0 && ms->hfi.hfi_error_code == 0u);
    }
    const int close_rc = zizhan_vpu_multi_close(ms, &io, ly);
    assert(close_rc == ZIZHAN_VPU_STATUS_OK);
    assert(zizhan_vpu_close_fault_action(close_rc, ms->hfi.sys_error, 0, 0) ==
           ZIZHAN_VPU_CLOSE_FAULT_NONE);
    fw->persistent_spurious_intr = 0u;

    /* 4. Inject BIT(3) (A2HWD) standalone and co-asserted with A2H (BIT(2)) + BIT(0)|BIT(4):
     *    both ISR helper and session poll MUST 100% intercept watchdog 0x05000001 and mask BIT(3)! */
    const uint32_t wd_vectors[] = {
        ZIZHAN_VPU_WRAPPER_INTR_A2HWD,
        ZIZHAN_VPU_WRAPPER_INTR_A2H | ZIZHAN_VPU_WRAPPER_INTR_A2HWD | (1u << 0) | (1u << 4),
    };
    for (size_t i = 0u; i < sizeof(wd_vectors) / sizeof(wd_vectors[0]); ++i) {
        fw->a2h_clr_writes = 0u;
        fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_MASK / 4u] = ZIZHAN_VPU_WRAPPER_INTR_HOST_MASK;
        fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] = wd_vectors[i];
        assert(zizhan_vpu_handle_wrapper_intr(&io.vidc_io) == 1);
        assert((fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_MASK / 4u] & ZIZHAN_VPU_WRAPPER_INTR_A2HWD) != 0u);
        assert((fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_MASK / 4u] & ZIZHAN_VPU_WRAPPER_INTR_HOST_MASK) ==
               ZIZHAN_VPU_WRAPPER_INTR_HOST_MASK);
        if ((wd_vectors[i] & ZIZHAN_VPU_WRAPPER_INTR_A2H) != 0u) {
            assert(fw->a2h_clr_writes == 1u);
            assert((fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] & ZIZHAN_VPU_WRAPPER_INTR_A2H) == 0u);
        } else {
            assert(fw->a2h_clr_writes == 0u);
        }
        /* BIT(3) (A2HWD) remains latched in status until hardware teardown, masked in INTR_MASK */
        assert((fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] & ZIZHAN_VPU_WRAPPER_INTR_A2HWD) != 0u);

        ms->hfi.sys_error = 0;
        ms->hfi.hfi_error_code = 0u;
        fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_MASK / 4u] = ZIZHAN_VPU_WRAPPER_INTR_HOST_MASK;
        fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] = wd_vectors[i];
        assert(zizhan_vpu_multi_poll(&io, ly, ms) == ZIZHAN_VPU_DEC_ERR_SYS_ERR);
        assert(ms->hfi.sys_error == 1 && ms->hfi.hfi_error_code == ZIZHAN_HFI_SYS_ERROR_WD_TIMEOUT);
        assert((fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_MASK / 4u] & ZIZHAN_VPU_WRAPPER_INTR_A2HWD) != 0u);
    }

    free(cfg);
    free(scratch);
    free(shared_raw);
    free(fw->dec_mem);
    free(fw->in_ring);
    free(fw->uc_mem);
    free(fw);
    free(ms);
    free(ly);
}

/* Gate B 6.0 regression:
 *   1. Trailing PORT_BITSTREAM input_done arriving in MSG_Q right after DECODE_ORDER PORT_RAW
 *      output MUST be harvested by zizhan_vpu_multi_drain_step ('dfin') with 0 spurious
 *      HFI_CMD_DRAIN commands.
 *   2. PORT_RAW OPSC property packets + HFI_INFO_FLAG_PSC_LAST (0x06000007) / BUF_FW_FLAG_PSC_LAST
 *      (0x20000000) MUST NOT overwrite st->src_subcr.* or increment frames_dropped.
 *   3. Zero-copy DynamicIpsc resume with 0 bound guest ZC surfaces MUST fall back cleanly to
 *      internal PORT_RAW DMA buffers rather than starting PORT_RAW with queued_raw_count == 0.
 *   4. In-slot HFI session re-init (close -> open(new_sid) + configure on identical DMA layout)
 *      MUST cleanly decode the new resolution via FirstIpsc zero-copy with 0 reallocation. */
static void test_gateb6_dynres_opsc_isolation_fallback_and_inslot_reinit(void) {
    ZizhanVpuMultiLayout *ly = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly));
    ZizhanVpuMultiSession *ms = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms));
    MockIris2Fw *fw = (MockIris2Fw *)calloc(1u, sizeof(*fw));
    assert(ly && ms && fw);
    assert(zizhan_vpu_multi_layout_init(ly, 0u, 384u, 384u, 4u) == 0);

    fw->ly = ly;
    fw->decode_order = 1;
    fw->uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
    fw->in_ring = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_RING_BYTES);
    fw->dec_mem = (uint8_t *)calloc(1u, ly->decode_backing_bytes);
    uint8_t *shared_raw = (uint8_t *)calloc(1u, ZIZHAN_VPU_SHARED_RAW_BYTES);
    uint8_t *scratch = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u);
    assert(fw->uc_mem && fw->in_ring && fw->dec_mem && shared_raw && scratch);
    zizhan_vpu_queues_init(fw->uc_mem, ZIZHAN_VPU_IOVA_BASE,
                           (volatile uint32_t *)(uintptr_t)(fw->uc_mem + ZIZHAN_IRIS_SFR_OFFSET));

    uint32_t hdr_id = 1u;
    uint32_t pkt_id = 1u;
    ZizhanVpuMultiIo io;
    memset(&io, 0, sizeof(io));
    io.uc_va = fw->uc_mem;
    io.io_header_id = &hdr_id;
    io.io_packet_id = &pkt_id;
    io.vidc_io.context = fw;
    io.vidc_io.read32 = mock_vidc_read32;
    io.vidc_io.write32 = mock_vidc_write32;
    io.vidc_io.delay_us = mock_vidc_delay;
    io.poll_pause_us = mock_vidc_delay;
    io.pause_ctx = fw;
    io.clean_poc = mock_clean_poc;
    io.clean_ctx = fw;
    io.cmd_poll_limit = 64u;
    io.ipsc_poll_limit = 64u;
    io.frame_poll_limit = 64u;

    assert(zizhan_vpu_multi_open(
               ms, 12u, ZIZHAN_VPU_CODEC_H264, 384u, 384u,
               ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER | ZIZHAN_VPU_OPEN_FLAG_ZERO_COPY_SURFACE,
               &io, ly) == ZIZHAN_VPU_STATUS_OK);

    ZizhanVpuConfigArgs *cfg = (ZizhanVpuConfigArgs *)calloc(1u, sizeof(*cfg));
    assert(cfg != NULL);
    cfg->abi_version = ZIZHAN_VPU_ABI_VERSION;
    cfg->session_id = 12u;
    cfg->nal_format = ZIZHAN_VPU_NAL_FMT_AVCC;
    cfg->pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
    cfg->output_order = ZIZHAN_VPU_ORDER_DECODE;
    cfg->width = 128u;
    cfg->height = 128u;
    cfg->extradata_bytes = sizeof(kZizhanVpuSampleAvcC);
    memcpy(cfg->extradata, kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC));
    uint32_t min_bufs = 0u;
    assert(zizhan_vpu_multi_configure(ms, cfg, &io, ly, fw->dec_mem, &min_bufs) == ZIZHAN_VPU_STATUS_OK);

    /* Bind 2 initial 128x128 ZC surfaces and decode frame 0 */
    const uint32_t zc128_bytes = zizhan_vpu_h264d_raw_nv12_size(128u, 128u);
    for (uint32_t s = 0u; s < 2u; ++s) {
        uint32_t out_slot = 0u;
        assert(zizhan_vpu_multi_bind_zc_slot(
                   ms, &io, ly, fw->dec_mem,
                   ly->raw[s].iova, zc128_bytes, 500u + s, &out_slot) == ZIZHAN_VPU_STATUS_OK);
    }

    {
        const ZizhanVpuTestFrameVec *tv0 = &kZizhanVpuH264MultiVecs[0];
        ZizhanVpuDecodeArgs d_in;
        ZizhanVpuDecodeOut d_out;
        memset(&d_in, 0, sizeof(d_in));
        d_in.session_id = 12u;
        d_in.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
        d_in.frame_id = 1ULL;
        d_in.pts_us = 1000LL;
        d_in.bitstream_bytes = tv0->avcc_bytes;
        assert(zizhan_vpu_multi_decode_frame(
                   ms, &d_in, tv0->avcc, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
                   &io, ly, fw->in_ring, fw->dec_mem,
                   shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES, &d_out) == ZIZHAN_VPU_STATUS_OK);
        assert((d_out.out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u);
    }

    /* 1. Simulate trailing PORT_BITSTREAM input_done arriving in MSG_Q after PORT_RAW output */
    ms->hfi.input_done_count = 0;
    ms->in_slot_busy[0] = 1u;
    ms->drain_completed = 0;
    {
        struct zizhan_hfi_buffer b;
        memset(&b, 0, sizeof(b));
        b.type = ZIZHAN_HFI_BUFFER_BITSTREAM;
        b.index = 0u;
        b.base_address = ly->input_slots[0].iova;
        b.buffer_size = ly->input_slots[0].alloc_bytes;
        b.data_size = 32u;
        b.timestamp = 1000ULL;
        uint8_t in64[64];
        zizhan_vpu_hfi_encode_buffer(in64, &b);
        mock_fw_push_msg(fw, 12u, ZIZHAN_HFI_CMD_BUFFER,
                         ZIZHAN_HFI_FW_FLAGS_INFORMATION, ZIZHAN_HFI_PAYLOAD_STRUCTURE,
                         ZIZHAN_HFI_PORT_BITSTREAM, in64, 64u);
    }
    const uint32_t drains_before = fw->drain_cmd_count;
    {
        ZizhanVpuDecodeOut dr_out;
        int dr_done = 0;
        assert(zizhan_vpu_multi_drain_step(
                   ms, &io, ly, fw->dec_mem, shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES,
                   200u, &dr_out, &dr_done) == ZIZHAN_VPU_STATUS_OK);
        assert(dr_done == 1);
        assert(ms->in_slot_busy[0] == 0u);
        assert(ms->hfi.input_done_count == 1);
        assert(ms->drain_completed == 1 && ms->drain_inflight == 0);
        assert(fw->drain_cmd_count == drains_before);
    }

    /* 2. Inject PORT_RAW OPSC property + PSC_LAST sentinel buffer + HFI_INFO_FLAG_PSC_LAST:
     *    st->src_subcr MUST remain untouched (128x128) and frames_dropped MUST remain 0! */
    {
        const uint32_t saved_subcr_res = ms->hfi.src_subcr.bitstream_resolution;
        const uint32_t bogus_res = (384u << 16) | 384u;
        uint8_t res4[4];
        zizhan_vpu_le32_put(res4, bogus_res);
        mock_fw_push_msg(fw, 12u, ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION,
                         ZIZHAN_HFI_FW_FLAGS_INFORMATION, ZIZHAN_HFI_PAYLOAD_U32,
                         ZIZHAN_HFI_PORT_RAW, res4, 4u);
        mock_fw_push_msg(fw, 12u, ZIZHAN_HFI_INFO_FLAG_PSC_LAST,
                         ZIZHAN_HFI_FW_FLAGS_INFORMATION, ZIZHAN_HFI_PAYLOAD_NONE,
                         ZIZHAN_HFI_PORT_RAW, NULL, 0u);
        struct zizhan_hfi_buffer psc_buf;
        memset(&psc_buf, 0, sizeof(psc_buf));
        psc_buf.type = ZIZHAN_HFI_BUFFER_RAW;
        psc_buf.index = 1u;
        psc_buf.base_address = ly->raw[1].iova;
        psc_buf.buffer_size = zc128_bytes;
        psc_buf.data_size = 0u;
        psc_buf.flags = ZIZHAN_HFI_BUF_FW_FLAG_PSC_LAST;
        uint8_t raw64[64];
        zizhan_vpu_hfi_encode_buffer(raw64, &psc_buf);
        mock_fw_push_msg(fw, 12u, ZIZHAN_HFI_CMD_BUFFER,
                         ZIZHAN_HFI_FW_FLAGS_INFORMATION, ZIZHAN_HFI_PAYLOAD_STRUCTURE,
                         ZIZHAN_HFI_PORT_RAW, raw64, 64u);
        ms->drain_completed = 0;
        ZizhanVpuDecodeOut dr_out;
        int dr_done = 0;
        assert(zizhan_vpu_multi_drain_step(
                   ms, &io, ly, fw->dec_mem, shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES,
                   200u, &dr_out, &dr_done) == ZIZHAN_VPU_STATUS_OK);
        assert(ms->hfi.src_subcr.bitstream_resolution == saved_subcr_res);
        assert(ms->frames_dropped == 0ULL);
    }

    /* 3. Trigger zero-copy DynamicIpsc on frame 2, then resume WITHOUT binding any ZC surfaces:
     *    zizhan_vpu_multi_setup_output MUST fall back to internal ly->raw slots (queued_raw_count > 0)
     *    and emit the decoded 256x256 frame cleanly via SHARED_RAW! */
    fw->inject_dynamic_ipsc_at = (int)fw->frames_decoded_hw + 1;
    {
        const ZizhanVpuTestFrameVec *tv1 = &kZizhanVpuH264MultiVecs[0];
        ZizhanVpuDecodeArgs d_in;
        ZizhanVpuDecodeOut d_out;
        memset(&d_in, 0, sizeof(d_in));
        d_in.session_id = 12u;
        d_in.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
        d_in.frame_id = 2ULL;
        d_in.pts_us = 2000LL;
        d_in.bitstream_bytes = tv1->avcc_bytes;
        assert(zizhan_vpu_multi_decode_frame(
                   ms, &d_in, tv1->avcc, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
                   &io, ly, fw->in_ring, fw->dec_mem,
                   shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES, &d_out) == ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE);
        assert(ms->hfi.output_started == 0);
        assert(ms->zero_copy_mode == 1);

        /* Pass 1 with 0 bound ZC surfaces (simulating guest Dbuf contention/timeout) */
        d_in.bitstream_bytes = 0u;
        memset(&d_out, 0, sizeof(d_out));
        assert(zizhan_vpu_multi_decode_frame(
                   ms, &d_in, NULL, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
                   &io, ly, fw->in_ring, fw->dec_mem,
                   shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES, &d_out) == ZIZHAN_VPU_STATUS_OK);
        assert(ms->zero_copy_mode == 0);
        assert(ms->hfi.output_started == 1);
        assert(ms->hfi.queued_raw_count == ly->raw_slot_cap);
        assert((d_out.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u);
        assert((d_out.out_flags & ZIZHAN_VPU_OUT_FLAG_SHARED_RAW) != 0u);
        assert(d_out.crop_width == 256u && d_out.crop_height == 256u);
    }

    /* 4. Zero-allocation in-slot HFI re-initialization (matching zizhan_vpu_kern_update_nal_params
     *    on 'fdsc' dimension switch): close old HFI session, re-open on identical DMA layout with a
     *    fresh HFI session_id, bind ZC surfaces, and decode cleanly via FirstIpsc zero-copy! */
    assert(zizhan_vpu_multi_close(ms, &io, ly) == ZIZHAN_VPU_STATUS_OK);
    memset(fw->in_ring, 0, ZIZHAN_VPU_INPUT_RING_BYTES);
    memset(fw->dyn_dpb_iova, 0, sizeof(fw->dyn_dpb_iova));
    fw->free_raw_count = 0u;
    fw->sent_first_ipsc = 0;
    assert(zizhan_vpu_multi_open(
               ms, 13u, ZIZHAN_VPU_CODEC_H264, 384u, 384u,
               ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER,
               &io, ly) == ZIZHAN_VPU_STATUS_OK);
    cfg->session_id = 13u;
    cfg->width = 128u;
    cfg->height = 128u;
    assert(zizhan_vpu_multi_configure(ms, cfg, &io, ly, fw->dec_mem, &min_bufs) == ZIZHAN_VPU_STATUS_OK);
    for (uint32_t s = 0u; s < 2u; ++s) {
        uint32_t out_slot = 0u;
        assert(zizhan_vpu_multi_bind_zc_slot(
                   ms, &io, ly, fw->dec_mem,
                   ly->raw[s].iova, zc128_bytes, 600u + s, &out_slot) == ZIZHAN_VPU_STATUS_OK);
    }
    {
        const ZizhanVpuTestFrameVec *tv2 = &kZizhanVpuH264MultiVecs[0];
        ZizhanVpuDecodeArgs d_in;
        ZizhanVpuDecodeOut d_out;
        memset(&d_in, 0, sizeof(d_in));
        d_in.session_id = 13u;
        d_in.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
        d_in.frame_id = 1ULL;
        d_in.pts_us = 3000LL;
        d_in.bitstream_bytes = tv2->avcc_bytes;
        assert(zizhan_vpu_multi_decode_frame(
                   ms, &d_in, tv2->avcc, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
                   &io, ly, fw->in_ring, fw->dec_mem,
                   shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES, &d_out) == ZIZHAN_VPU_STATUS_OK);
        assert((d_out.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u);
        assert((d_out.out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u);
        assert(d_out.crop_width == 128u && d_out.crop_height == 128u);
    }

    assert(zizhan_vpu_multi_close(ms, &io, ly) == ZIZHAN_VPU_STATUS_OK);
    free(cfg);
    free(scratch);
    free(shared_raw);
    free(fw->dec_mem);
    free(fw->in_ring);
    free(fw->uc_mem);
    free(fw);
    free(ms);
    free(ly);
}

static void test_vpu_service_default_on_and_probe_yield_gate(void) {
    /* 1. Default omitted boot-arg -> ON (= 1), including when zizhan_vpu_probe=0 is explicit */
    assert(zizhan_vpu_service_gate(0, 0u, 0, 0u) == 1);
    assert(zizhan_vpu_service_gate(0, 1u, 0, 0u) == 1);
    assert(zizhan_vpu_service_gate(0, 0u, 1, 0u) == 1);

    /* 2. Explicit zizhan_vpu_service=0 (or invalid value != 1) -> OFF (= 0) unconditionally */
    assert(zizhan_vpu_service_gate(1, 0u, 0, 0u) == 0);
    assert(zizhan_vpu_service_gate(1, 0u, 1, 0u) == 0);
    assert(zizhan_vpu_service_gate(1, 0u, 1, 5u) == 0);
    assert(zizhan_vpu_service_gate(1, 2u, 0, 0u) == 0);
    assert(zizhan_vpu_service_gate(1, 0xffffffffu, 0, 0u) == 0);

    /* 3. Active low-level probe (zizhan_vpu_probe=1..5+) without explicit zizhan_vpu_service=1
     *    MUST automatically yield hardware (OFF = 0) so probes never contend with service/VT! */
    for (uint32_t p = 1u; p <= 6u; ++p) {
        assert(zizhan_vpu_service_gate(0, 0u, 1, p) == 0);
    }
    assert(zizhan_vpu_service_gate(0, 0u, 1, 99u) == 0);

    /* 4. Explicit zizhan_vpu_service=1 remains honored (openSessionCore enforces runtime hw_busy) */
    assert(zizhan_vpu_service_gate(1, 1u, 0, 0u) == 1);
    assert(zizhan_vpu_service_gate(1, 1u, 1, 0u) == 1);
    assert(zizhan_vpu_service_gate(1, 1u, 1, 2u) == 1);
    assert(zizhan_vpu_service_gate(1, 1u, 1, 5u) == 1);

    /* 5. Default-ON cold boot initializes PM state strictly unpowered (0 RPMh votes, 0 sleep busy) */
    ZizhanVpuPmState pm;
    zizhan_vpu_pm_init(&pm, ZIZHAN_VPU_IDLE_OFF_TIMEOUT_MS);
    assert(pm.powered == 0);
    assert(pm.active_sessions == 0u);
    assert(zizhan_vpu_pm_rpmh_votes_wanted(&pm) == 0);
    assert(zizhan_autosleep_due_vpu(1, 0, 0, 0, 0, 0, 0, 15u, 15u) == 1);

    /* 6. Phase 59 P0-2 regression: failed zizhan_vpu_multi_close MUST keep session_opened==1
     *    so a second close attempt cannot falsely return OK and bypass DMA/SMMU quarantine. */
    {
        ZizhanVpuMultiSession ms_fail;
        memset(&ms_fail, 0, sizeof(ms_fail));
        ms_fail.hfi.session_opened = 1;
        ms_fail.hfi.session_closed = 0;
        ZizhanVpuMultiLayout ly_fail;
        memset(&ly_fail, 0, sizeof(ly_fail));
        ZizhanVpuMultiIo io_fail;
        memset(&io_fail, 0, sizeof(io_fail)); /* uc_va == NULL -> HFI_CMD_CLOSE send fails */
        const int rc1 = zizhan_vpu_multi_close(&ms_fail, &io_fail, &ly_fail);
        assert(rc1 < 0);
        assert(ms_fail.hfi.session_opened == 1);
        assert(ms_fail.hfi.session_closed == 0);
        const int rc2 = zizhan_vpu_multi_close(&ms_fail, &io_fail, &ly_fail);
        assert(rc2 < 0);
        assert(zizhan_vpu_close_fault_action(rc2, 0, 0, 0) == ZIZHAN_VPU_CLOSE_FAULT_POWER_OFF_NOW);
    }
}

int main(void) {
    test_abi_and_budget_gates();
    test_nal_converter();
    test_smmu_live_and_quarantine();
    test_multiframe_dynamic_ipsc_and_pm();
    test_hevc_1080p_ctb32_alignment();
    test_dual_session_interleaved_msg_q_routing();
    test_vpu04_1080p_dual_session_smmu_bank0_zc_and_pm();
    test_vpu05_bframe_vecs_and_ready_fifo_guard();
    test_vpu05_gate_a_close_no_output_abort_and_drain_drc();
    test_vpu05_r3_wrapper_intr_spurious_bits_vs_a2hwd();
    test_gateb6_dynres_opsc_isolation_fallback_and_inslot_reinit();
    test_vpu_service_default_on_and_probe_yield_gate();
    puts("PASS zizhan-vpu-service");
    return 0;
}
