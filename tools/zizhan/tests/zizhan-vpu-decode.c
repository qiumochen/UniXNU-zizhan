/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3 (VPU-02): Exhaustive ASan/UBSan host unit test suite for SM8475 Iris2 H.264 single-frame
 * hardware decode plan (ZizhanVpuDecodePlan.h + ZizhanVpuPlan.h Step 8B integration):
 *   1. Annex-B SPS/PPS/IDR bitstream validator & negative syntax controls;
 *   2. Authoritative Iris2 H.264 internal / QC08C DPB / Linear NV12 buffer size formulas;
 *   3. 50-slice guard-spaced IOVA layout [0x26000000, 0xe0000000), UC_REGION [0x25800000, 0x25c00000)
 *      non-overlap, 4 KiB unmapped SMMU guard enforcement & scattered 4K physical page splitting;
 *   4. Full 10-step zizhan_vpu_probe=3 mock Iris2 firmware state machine:
 *      - Normal FirstIpsc + split-mode DPB + HFI_CMD_DRAIN + solid NV12 decode + STOP/CLOSE + Step 10;
 *      - Direct non-IPSC decode & dynamic 192x128 -> 160x128 cropped reconfig within bounds;
 *   5. Adversarial & fault-injection controls (timeout, HFI_SESSION_ERROR, A2HWD/SYS_ERROR + SFR,
 *      oversized/truncated packets, out-of-bounds data_offset/data_size, forged IOVA, DATA_CORRUPT,
 *      untouched 0xA5 sentinel, wrong pixel color, and Step 10d SMMU unmap failure quarantine),
 *      proving unconditional SESSION_CLOSE + Step 10 two-phase power-off & zero resource leaks. */

#include <assert.h>
#include <inttypes.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../../../drivers/PongPower/ZizhanVpuDecodePlan.h"

static void test_bitstream_validator(void) {
    assert(zizhan_vpu_h264_bitstream_valid(
               kZizhanVpuH264Idr128x128, sizeof(kZizhanVpuH264Idr128x128)) == 1);
    assert(zizhan_vpu_h264_bitstream_valid(NULL, sizeof(kZizhanVpuH264Idr128x128)) == 0);
    assert(zizhan_vpu_h264_bitstream_valid(kZizhanVpuH264Idr128x128, 15u) == 0);
    assert(zizhan_vpu_h264_bitstream_valid(
               kZizhanVpuH264Idr128x128, ZIZHAN_VPU_DEC_BITSTREAM_ALLOC + 1u) == 0);

    uint8_t bad[sizeof(kZizhanVpuH264Idr128x128)];

    /* Bad initial start code */
    memcpy(bad, kZizhanVpuH264Idr128x128, sizeof(bad));
    bad[2] = 0x01u;
    assert(zizhan_vpu_h264_bitstream_valid(bad, sizeof(bad)) == 0);

    /* forbidden_zero_bit == 1 in SPS NAL header */
    memcpy(bad, kZizhanVpuH264Idr128x128, sizeof(bad));
    bad[4] |= 0x80u;
    assert(zizhan_vpu_h264_bitstream_valid(bad, sizeof(bad)) == 0);

    /* Wrong profile_idc (not Baseline 66) */
    memcpy(bad, kZizhanVpuH264Idr128x128, sizeof(bad));
    bad[5] = 100u;
    assert(zizhan_vpu_h264_bitstream_valid(bad, sizeof(bad)) == 0);

    /* Truncated before IDR slice */
    assert(zizhan_vpu_h264_bitstream_valid(kZizhanVpuH264Idr128x128, 34u) == 0);

    /* Non-canonical 3-byte start code inside stream */
    memcpy(bad, kZizhanVpuH264Idr128x128, sizeof(bad));
    bad[25] = 0x00u;
    bad[26] = 0x00u;
    bad[27] = 0x01u;
    bad[28] = 0x68u;
    assert(zizhan_vpu_h264_bitstream_valid(bad, sizeof(bad)) == 0);

    /* Cross-codec rejection between H.264 and HEVC validators */
    assert(zizhan_vpu_hevc_bitstream_valid(
               kZizhanVpuH264Idr128x128, sizeof(kZizhanVpuH264Idr128x128)) == 0);
    assert(zizhan_vpu_h264_bitstream_valid(
               kZizhanVpuHevcIdr128x128, sizeof(kZizhanVpuHevcIdr128x128)) == 0);

    /* Canonical 124-byte HEVC Main Profile 8-bit IDR stream & negative controls */
    assert(zizhan_vpu_hevc_bitstream_valid(
               kZizhanVpuHevcIdr128x128, sizeof(kZizhanVpuHevcIdr128x128)) == 1);
    assert(zizhan_vpu_hevc_bitstream_valid(NULL, sizeof(kZizhanVpuHevcIdr128x128)) == 0);
    assert(zizhan_vpu_hevc_bitstream_valid(kZizhanVpuHevcIdr128x128, 23u) == 0);
    assert(zizhan_vpu_hevc_bitstream_valid(
               kZizhanVpuHevcIdr128x128, ZIZHAN_VPU_DEC_BITSTREAM_ALLOC + 1u) == 0);

    uint8_t bad_hevc[sizeof(kZizhanVpuHevcIdr128x128)];

    /* Bad initial start code */
    memcpy(bad_hevc, kZizhanVpuHevcIdr128x128, sizeof(bad_hevc));
    bad_hevc[2] = 0x01u;
    assert(zizhan_vpu_hevc_bitstream_valid(bad_hevc, sizeof(bad_hevc)) == 0);

    /* forbidden_zero_bit == 1 in VPS NAL header */
    memcpy(bad_hevc, kZizhanVpuHevcIdr128x128, sizeof(bad_hevc));
    bad_hevc[4] |= 0x80u;
    assert(zizhan_vpu_hevc_bitstream_valid(bad_hevc, sizeof(bad_hevc)) == 0);

    /* Non-zero nuh_layer_id or zero nuh_temporal_id_plus1 */
    memcpy(bad_hevc, kZizhanVpuHevcIdr128x128, sizeof(bad_hevc));
    bad_hevc[5] |= 0x08u;
    assert(zizhan_vpu_hevc_bitstream_valid(bad_hevc, sizeof(bad_hevc)) == 0);
    memcpy(bad_hevc, kZizhanVpuHevcIdr128x128, sizeof(bad_hevc));
    bad_hevc[5] = 0x00u;
    assert(zizhan_vpu_hevc_bitstream_valid(bad_hevc, sizeof(bad_hevc)) == 0);

    /* Wrong VPS general_profile_idc (e.g. Main Still Picture == 3 instead of Main == 1) */
    memcpy(bad_hevc, kZizhanVpuHevcIdr128x128, sizeof(bad_hevc));
    bad_hevc[10] = 0x03u;
    assert(zizhan_vpu_hevc_bitstream_valid(bad_hevc, sizeof(bad_hevc)) == 0);

    /* Wrong SPS general_profile_idc (e.g. Rext == 4 instead of Main == 1) */
    memcpy(bad_hevc, kZizhanVpuHevcIdr128x128, sizeof(bad_hevc));
    bad_hevc[35] = 0x04u;
    assert(zizhan_vpu_hevc_bitstream_valid(bad_hevc, sizeof(bad_hevc)) == 0);

    /* Truncated before IDR slice */
    assert(zizhan_vpu_hevc_bitstream_valid(kZizhanVpuHevcIdr128x128, 84u) == 0);

    /* IDR slice missing first_slice_segment_in_pic_flag */
    memcpy(bad_hevc, kZizhanVpuHevcIdr128x128, sizeof(bad_hevc));
    bad_hevc[90] &= 0x7fu;
    assert(zizhan_vpu_hevc_bitstream_valid(bad_hevc, sizeof(bad_hevc)) == 0);

    /* Non-canonical 3-byte start code inside HEVC stream */
    memcpy(bad_hevc, kZizhanVpuHevcIdr128x128, sizeof(bad_hevc));
    bad_hevc[28] = 0x00u;
    bad_hevc[29] = 0x00u;
    bad_hevc[30] = 0x01u;
    bad_hevc[31] = 0x42u;
    assert(zizhan_vpu_hevc_bitstream_valid(bad_hevc, sizeof(bad_hevc)) == 0);
}

static void test_buffer_calculators_and_layout(void) {
    /* Exact mainline iris_vpu_buffer.c / IrisBuffers.c numbers for 128x128, 4 VPP pipes */
    assert(zizhan_vpu_h264d_persist_size() == 498176u);
    assert(zizhan_vpu_h264d_bin_size(128u, 128u, 4u) == 5652480u);
    assert(zizhan_vpu_h264d_comv_size(128u, 128u, 4u) == 37376u);
    assert(zizhan_vpu_h264d_comv_size(128u, 128u, 20u) == 184832u);
    assert(zizhan_vpu_h264d_non_comv_size(128u, 128u, 4u) == 311296u);
    assert(zizhan_vpu_h264d_line_size(128u, 128u, 1, 4u) == 288512u);
    assert(zizhan_vpu_h264d_dpb_qc08c_size(128u, 128u) == 32768u);
    assert(zizhan_vpu_h264d_raw_nv12_size(128u, 128u) == 24576u);

    /* Invalid dimensions return 0 */
    assert(zizhan_vpu_h264d_bin_size(0u, 128u, 4u) == 0u);
    assert(zizhan_vpu_h264d_comv_size(128u, 128u, 0u) == 0u);
    assert(zizhan_vpu_h264d_dpb_qc08c_size(9000u, 128u) == 0u);
    assert(zizhan_vpu_h264d_raw_nv12_size(128u, 9000u) == 0u);

    ZizhanVpuDecodeLayout *ly = (ZizhanVpuDecodeLayout *)calloc(1u, sizeof(*ly));
    assert(ly != NULL);
    assert(zizhan_vpu_decode_layout_init(ly, ZIZHAN_VPU_DEC_IOVA_BASE) == 0);
    assert(ly->slice_count == ZIZHAN_VPU_DEC_SLICE_COUNT);
    assert(ly->iova_base == 0x26000000u);
    assert(ly->iova_end > ly->iova_base && ly->iova_end < ZIZHAN_VPU_IOVA_LIMIT);
    assert(zizhan_vpu_decode_layout_valid(
               ly, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE) == 1);

    /* Negative: base_iova overlapping UC_REGION [0x25800000, 0x25c00000) */
    ZizhanVpuDecodeLayout bad_ly;
    assert(zizhan_vpu_decode_layout_init(&bad_ly, 0x25be0000u) != 0);

    bad_ly = *ly;
    bad_ly.all_slices[0].iova = 0x25bf0000u; /* overlaps SFR inside UC_REGION */
    assert(zizhan_vpu_decode_layout_valid(
               &bad_ly, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE) == 0);

    /* Negative: missing 4 KiB SMMU guard page between slice 0 and slice 1 */
    bad_ly = *ly;
    bad_ly.all_slices[1].iova = bad_ly.all_slices[0].iova + bad_ly.all_slices[0].alloc_bytes;
    assert(zizhan_vpu_decode_layout_valid(
               &bad_ly, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE) == 0);

    /* Negative: slice exceeding 0xe0000000 non-secure ceiling */
    bad_ly = *ly;
    bad_ly.all_slices[ly->slice_count - 1u].iova = 0xdffff000u;
    assert(zizhan_vpu_decode_layout_valid(
               &bad_ly, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE) == 0);

    /* Scattered 4 KiB physical page splitting across all 50 guard-spaced IOVA slices */
    const uint32_t total_pages = ly->total_backing_bytes / 4096u;
    ZizhanVpuPhysRange *pages =
        (ZizhanVpuPhysRange *)calloc(total_pages, sizeof(ZizhanVpuPhysRange));
    ZizhanVpuIovaPhysSpan *spans =
        (ZizhanVpuIovaPhysSpan *)calloc(total_pages + 64u, sizeof(ZizhanVpuIovaPhysSpan));
    assert(pages != NULL && spans != NULL);

    /* Alternate non-contiguous 4 KiB physical pages above 4 GiB but < 64 GiB (36-bit PA) */
    for (uint32_t i = 0u; i < total_pages; ++i) {
        pages[i].pa = 0x120000000ULL + (uint64_t)i * 8192ULL;
        pages[i].bytes = 4096ULL;
    }
    uint32_t span_count = 0u;
    assert(zizhan_vpu_decode_build_iova_spans(
               ly, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE,
               pages, total_pages, spans, total_pages + 64u, &span_count) == 0);
    assert(span_count == total_pages);

    uint64_t mapped_sum = 0ULL;
    for (uint32_t i = 0u; i < span_count; ++i) {
        assert(zizhan_vpu_iova_range_valid(spans[i].iova, spans[i].bytes) == 1);
        assert(zizhan_vpu_pa_range_valid(spans[i].pa, spans[i].bytes) == 1);
        mapped_sum += spans[i].bytes;
    }
    assert(mapped_sum == ly->total_backing_bytes);

    /* Negative: physical page >= 64 GiB (violates 36-bit SMMU PA ceiling) */
    pages[total_pages / 2u].pa = ZIZHAN_VPU_PA_LIMIT;
    assert(zizhan_vpu_decode_build_iova_spans(
               ly, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE,
               pages, total_pages, spans, total_pages + 64u, &span_count) != 0);

    /* Negative: physical page inside Stage-2 XPU video_region@0x85700000 */
    pages[total_pages / 2u].pa = ZIZHAN_VPU_REGION_BASE + 0x10000ULL;
    assert(zizhan_vpu_decode_build_iova_spans(
               ly, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE,
               pages, total_pages, spans, total_pages + 64u, &span_count) != 0);

    free(spans);
    free(pages);
    free(ly);

    /* Exact Iris2 HEVC (h265d) internal buffer sizes & 50-slice layout within kDecodePagesMax */
    assert(zizhan_vpu_h265d_persist_size() == 422144u);
    assert(zizhan_vpu_h265d_bin_size(128u, 128u, 4u) == 5652480u);
    assert(zizhan_vpu_h265d_comv_size(128u, 128u, 4u) == 66048u);
    assert(zizhan_vpu_h265d_comv_size(128u, 128u, 18u) == 295424u);
    assert(zizhan_vpu_h265d_comv_size(128u, 128u, 20u) == 328192u);
    assert(zizhan_vpu_h265d_comv_size(256u, 256u, 20u) == 1311232u);
    assert(zizhan_vpu_h265d_non_comv_size(128u, 128u, 4u) == 1436928u);
    assert(zizhan_vpu_h265d_line_size(128u, 128u, 1, 4u) == 227072u);

    assert(zizhan_vpu_h265d_bin_size(0u, 128u, 4u) == 0u);
    assert(zizhan_vpu_h265d_comv_size(128u, 128u, 0u) == 0u);
    assert(zizhan_vpu_h265d_comv_size(8192u, 8192u, 64u) == 0u);
    assert(zizhan_vpu_h265d_non_comv_size(9000u, 128u, 4u) == 0u);
    assert(zizhan_vpu_h265d_line_size(128u, 9000u, 1, 4u) == 0u);

    ZizhanVpuDecodeLayout *ly_hevc = (ZizhanVpuDecodeLayout *)calloc(1u, sizeof(*ly_hevc));
    assert(ly_hevc != NULL);
    assert(zizhan_vpu_decode_layout_init_for_codec(ly_hevc, ZIZHAN_VPU_DEC_IOVA_BASE, 99u) != 0);
    assert(zizhan_vpu_decode_layout_init_for_codec(
               ly_hevc, ZIZHAN_VPU_DEC_IOVA_BASE, ZIZHAN_HFI_CODEC_DECODE_HEVC) == 0);
    assert(ly_hevc->slice_count == ZIZHAN_VPU_DEC_SLICE_COUNT);
    assert(ly_hevc->iova_base == 0x26000000u);
    assert(ly_hevc->iova_end > ly_hevc->iova_base && ly_hevc->iova_end < ZIZHAN_VPU_IOVA_LIMIT);
    /* Must fit inside ZizhanVpuBringup.h kDecodePagesMax == 6144 (24.0 MiB) */
    const uint32_t hevc_pages = ly_hevc->total_backing_bytes / 4096u;
    assert(hevc_pages > 0u && hevc_pages <= 6144u);
    assert(zizhan_vpu_decode_layout_valid(
               ly_hevc, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE) == 1);

    ZizhanVpuPhysRange *hpages =
        (ZizhanVpuPhysRange *)calloc(hevc_pages, sizeof(ZizhanVpuPhysRange));
    ZizhanVpuIovaPhysSpan *hspans =
        (ZizhanVpuIovaPhysSpan *)calloc(hevc_pages + 64u, sizeof(ZizhanVpuIovaPhysSpan));
    assert(hpages != NULL && hspans != NULL);
    for (uint32_t i = 0u; i < hevc_pages; ++i) {
        hpages[i].pa = 0x180000000ULL + (uint64_t)i * 8192ULL;
        hpages[i].bytes = 4096ULL;
    }
    uint32_t hspan_count = 0u;
    assert(zizhan_vpu_decode_build_iova_spans(
               ly_hevc, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE,
               hpages, hevc_pages, hspans, hevc_pages + 64u, &hspan_count) == 0);
    assert(hspan_count == hevc_pages);
    free(hspans);
    free(hpages);
    free(ly_hevc);
}

/* =========================================================================
 * Mock SM8475 Hardware + Iris2 HFI Gen2 Firmware Simulator for Probe=3
 * ========================================================================= */

enum MockDecBehavior {
    MOCK_DEC_NORMAL_IPSC = 0,          /* FirstIpsc (128x128, min=4->18) -> DRAIN -> solid NV12 */
    MOCK_DEC_DIRECT_NO_IPSC = 1,       /* Skips FirstIpsc, emits solid NV12 upon DRAIN */
    MOCK_DEC_CROPPED_192X128 = 2,      /* FirstIpsc 192x128 coded, right=32 crop -> 160x128 NV12 */
    MOCK_DEC_TIMEOUT_NO_FRAME = 3,     /* Never emits RAW buffer -> TIMEOUT -> STOP/CLOSE */
    MOCK_DEC_SESSION_ERROR = 4,        /* Emits HFI_ERROR_STREAM_UNSUPPORTED -> STOP/CLOSE */
    MOCK_DEC_SYS_WD_TIMEOUT = 5,       /* Raises A2HWD + writes SFR crash reason */
    MOCK_DEC_OVERSIZED_MSG = 6,        /* Corrupts MSG_Q with 4100 B (>4096 B) packet */
    MOCK_DEC_TRUNCATED_BUF_PKT = 7,    /* Sends HFI_CMD_BUFFER with 8-byte payload (<64 B) */
    MOCK_DEC_BAD_RAW_INDEX = 8,        /* Sends HFI_BUFFER_RAW index=19 when only 18 queued */
    MOCK_DEC_FORGED_RAW_IOVA = 9,      /* Sends HFI_BUFFER_RAW with wrong base_address */
    MOCK_DEC_OOB_DATA_SIZE = 10,       /* Sends data_offset=4096, data_size=24576 (>alloc) */
    MOCK_DEC_DATA_CORRUPT_INFO = 11,   /* Sends HFI_INFO_DATA_CORRUPT alongside RAW buffer */
    MOCK_DEC_LEAVE_SENTINEL = 12,      /* Reports data_size=24576 without overwriting 0xA5 */
    MOCK_DEC_WRONG_PIXEL_COLOR = 13,   /* Writes Y=0x10 (outside 0x52 +- 8 tolerance) */
    MOCK_DEC_CLOSE_TIMEOUT = 14,       /* Frame passes, but firmware never answers HFI_CMD_CLOSE */
    MOCK_DEC_STAGE3_ERR_THEN_CLOSE_FATAL = 15, /* Stage 3 SESSION_ERROR + Stage 6 CLOSE 0x05000003 */
    MOCK_DEC_OPEN_REJECTED = 16,       /* Firmware rejects HFI_CMD_OPEN before properties */
    MOCK_DEC_BUF_ERROR_LATCH = 17,     /* Firmware rejects DPB HFI_CMD_BUFFER with 0x04000003 */
    MOCK_DEC_CROPPED_136X128 = 18      /* 8-pixel-aligned 136x128 coded (valid HEVC, bad AVC) */
};

typedef struct {
    int behavior;
    uint32_t codec;
    int fail_smmu_unmap;

    uint32_t gcc_regs[0x40 / 4];
    uint32_t vcc_regs[ZIZHAN_VPU_VIDEO_CC_SIZE / 4];
    uint32_t vidc_regs[ZIZHAN_VPU_VIDC_SIZE / 4];

    uint8_t *uc_mem;
    uint8_t *carveout_mem;
    uint8_t *decode_mem;
    ZizhanVpuDecodeLayout layout;
    ZizhanVpuDecodeState dec_state;

    /* Resource & SMMU ownership tracking */
    int rpmh_votes;
    int mvs0c_gdsc_on;
    int mvs0_gdsc_on;
    int smmu_lock_depth;
    int smmu_ns_mapped;
    int smmu_pixel_mapped;
    int smmu_quarantined_sim;
    int wc_mapped;
    int pas_initialized;
    int pas_running;
    int pas_shutdown_calls;
    int vidc_running;

    /* Firmware session tracking */
    int fw_sys_inited;
    uint32_t fw_msg_hdr_id;
    int fw_sess_open;
    int fw_prop_codec_seen;
    uint32_t fw_codec_val;
    int fw_input_started;
    int fw_output_started;
    int fw_out_psc_subscribed;
    int fw_out_prop_subscribed;
    uint32_t fw_in_psc_count;
    uint32_t fw_out_psc_count;
    uint32_t fw_out_prop_count;
    uint32_t fw_stage1_tier_payinfo;
    uint32_t fw_stage1_raw_tier_payinfo;
    uint32_t fw_stage3_raw_profile_payinfo;
    uint32_t fw_stage3_raw_level_payinfo;
    uint32_t fw_stage3_raw_tier_payinfo;
    uint32_t fw_stage3_raw_tier_val;
    uint32_t fw_stage3_raw_color_info_payinfo;
    uint32_t fw_stage3_raw_min_out;
    uint32_t fw_ipsc_min_out;
    int fw_stage3_raw_host_max_seen;
    int fw_ipsc_sent;
    int fw_resumed_after_ipsc;
    uint64_t fw_bank0_reg_iova[4];
    uint32_t fw_bank0_reg_sz[4];
    int fw_bank0_reg_valid[4];
    struct zizhan_hfi_buffer fw_deferred_rel[4];
    uint32_t fw_deferred_rel_port[4];
    uint32_t fw_deferred_rel_count;
    int fw_bank0_release_cmds;
    int fw_bank0_released;
    int fw_bank1_queued;
    uint32_t fw_dpb_queued;
    uint32_t fw_raw_queued;
    uint32_t fw_raw_iova[ZIZHAN_VPU_DEC_MAX_SLOTS];
    uint32_t fw_raw_buf_sz[ZIZHAN_VPU_DEC_MAX_SLOTS];
    int fw_bitstream_queued;
    int fw_drain_received;
    int fw_frame_emitted;
    int fw_stop_raw_seen;
    int fw_stop_bs_seen;
    int fw_close_seen;
} SimP3Hw;

static void sim_msgq_push(SimP3Hw *s, const uint8_t *pkt, uint32_t bytes) {
    assert((bytes & 3u) == 0u && bytes <= ZIZHAN_IRIS_CORE_PKT_SIZE);
    struct qcom_iris_queue_table *tbl = (struct qcom_iris_queue_table *)(void *)s->uc_mem;
    struct qcom_iris_queue_header *h = &tbl->q_hdr[ZIZHAN_IRIS_MSG_Q];
    uint8_t *ring = s->uc_mem + zizhan_vpu_queue_offset(ZIZHAN_IRIS_MSG_Q);
    const uint32_t wr_byte = h->write_idx * 4u;
    assert(wr_byte + bytes < ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE);
    memcpy(ring + wr_byte, pkt, bytes);
    h->write_idx = (wr_byte + bytes) / 4u;
    s->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] |= ZIZHAN_VPU_WRAPPER_INTR_A2H;
}

static uint32_t sim_pkt_append(uint8_t *msg, uint32_t off, uint32_t type, uint32_t flags,
                               uint32_t payload_info, uint32_t port,
                               const void *payload, uint32_t payload_bytes) {
    const uint32_t psz = 32u + payload_bytes;
    memset(msg + off, 0, 32u);
    zizhan_vpu_le32_put(msg + off + 0x00u, psz);
    zizhan_vpu_le32_put(msg + off + 0x04u, type);
    zizhan_vpu_le32_put(msg + off + 0x08u, flags);
    zizhan_vpu_le32_put(msg + off + 0x0cu, payload_info);
    zizhan_vpu_le32_put(msg + off + 0x10u, port);
    if (payload_bytes > 0u && payload != NULL) {
        memcpy(msg + off + 32u, payload, payload_bytes);
    }
    return off + psz;
}

static void sim_emit_simple_ack(SimP3Hw *s, uint32_t sid, uint32_t type, uint32_t port) {
    uint8_t msg[64];
    zizhan_vpu_hfi_write_header(msg, 64u, sid, ++s->fw_msg_hdr_id, 1u);
    (void)sim_pkt_append(msg, 32u, type, ZIZHAN_HFI_FW_FLAGS_SUCCESS,
                         ZIZHAN_HFI_PAYLOAD_NONE, port, NULL, 0u);
    sim_msgq_push(s, msg, 64u);
}

static void sim_emit_ipsc(SimP3Hw *s, uint32_t coded_w, uint32_t coded_h,
                          uint32_t crop_right, uint32_t crop_bot, uint32_t min_out) {
    uint8_t msg[512];
    uint32_t off = 32u;
    uint32_t npkts = 0u;
    uint8_t u4[4];
    uint8_t u8[8];

    zizhan_vpu_le32_put(u4, (coded_w << 16) | coded_h);
    off = sim_pkt_append(msg, off, ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION, 0u,
                         ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, u4, 4u);
    ++npkts;

    zizhan_vpu_le32_put(u8 + 0u, 0u);
    zizhan_vpu_le32_put(u8 + 4u, (crop_right << 16) | crop_bot);
    off = sim_pkt_append(msg, off, ZIZHAN_HFI_PROP_CROP_OFFSETS, 0u,
                         ZIZHAN_HFI_PAYLOAD_64_PACKED, ZIZHAN_HFI_PORT_BITSTREAM, u8, 8u);
    ++npkts;

    zizhan_vpu_le32_put(u4, ZIZHAN_HFI_BIT_DEPTH_8);
    off = sim_pkt_append(msg, off, ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH, 0u,
                         ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, u4, 4u);
    ++npkts;

    if (s->codec == ZIZHAN_HFI_CODEC_DECODE_HEVC) {
        /* h265DecSendIPSC in SM8475 vpu20_4v.mbn omits CODED_FRAMES and emits
         * PROFILE / LEVEL / TIER with HFI_PAYLOAD_U32_ENUM (0x9). */
        zizhan_vpu_le32_put(u4, min_out);
        off = sim_pkt_append(msg, off, ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT, 0u,
                             ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, u4, 4u);
        ++npkts;

        zizhan_vpu_le32_put(u4, ZIZHAN_HFI_H265_PROFILE_MAIN);
        off = sim_pkt_append(msg, off, ZIZHAN_HFI_PROP_PROFILE, 0u,
                             ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, u4, 4u);
        ++npkts;

        zizhan_vpu_le32_put(u4, 4u /* HFI_H265_LEVEL_3_1 */);
        off = sim_pkt_append(msg, off, ZIZHAN_HFI_PROP_LEVEL, 0u,
                             ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, u4, 4u);
        ++npkts;

        zizhan_vpu_le32_put(u4, ZIZHAN_HFI_H265_TIER_MAIN);
        off = sim_pkt_append(msg, off, ZIZHAN_HFI_PROP_TIER, 0u,
                             ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, u4, 4u);
        ++npkts;
    } else {
        zizhan_vpu_le32_put(u4, ZIZHAN_HFI_BITMASK_FRAME_MBS_ONLY_FLAG);
        off = sim_pkt_append(msg, off, ZIZHAN_HFI_PROP_CODED_FRAMES, 0u,
                             ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, u4, 4u);
        ++npkts;

        zizhan_vpu_le32_put(u4, min_out);
        off = sim_pkt_append(msg, off, ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT, 0u,
                             ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, u4, 4u);
        ++npkts;
    }

    off = sim_pkt_append(msg, off, ZIZHAN_HFI_CMD_SETTINGS_CHANGE, ZIZHAN_HFI_FW_FLAGS_SUCCESS,
                         ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u);
    ++npkts;

    zizhan_vpu_hfi_write_header(msg, off, ZIZHAN_VPU_DEC_SESSION_ID, ++s->fw_msg_hdr_id, npkts);
    sim_msgq_push(s, msg, off);
}

static void sim_write_decoded_nv12(SimP3Hw *s, uint32_t slot, uint32_t coded_w, uint32_t coded_h,
                                   uint8_t y_val, uint8_t u_val, uint8_t v_val) {
    assert(slot < ZIZHAN_VPU_DEC_MAX_SLOTS);
    uint8_t *dst = s->decode_mem + s->layout.raw[slot].backing_offset;
    /* Confirm caller pre-filled the RAW buffer with 0xA5 sentinel before DMA! */
    assert(dst[0] == ZIZHAN_VPU_DEC_SENTINEL_BYTE);
    assert(dst[4095] == ZIZHAN_VPU_DEC_SENTINEL_BYTE);

    const uint32_t dst_w = zizhan_vpu_align_u32(coded_w, 128u);
    const uint32_t dst_h = zizhan_vpu_align_u32(coded_h, 32u);
    const uint32_t y_stride = dst_w;
    const uint32_t y_scan = dst_h;
    const uint32_t uv_scan = zizhan_vpu_align_u32((dst_h + 1u) >> 1, 16u);

    for (uint32_t r = 0u; r < y_scan; ++r) {
        for (uint32_t c = 0u; c < y_stride; ++c) {
            /* Include realistic +-1 reconstruction jitter around y_val */
            const int delta = ((r + c) & 1u) ? 1 : -1;
            dst[r * y_stride + c] = (uint8_t)((int)y_val + delta);
        }
    }
    uint8_t *uv = dst + y_stride * y_scan;
    for (uint32_t r = 0u; r < uv_scan; ++r) {
        for (uint32_t c = 0u; c < y_stride / 2u; ++c) {
            uv[r * y_stride + 2u * c] = u_val;
            uv[r * y_stride + 2u * c + 1u] = v_val;
        }
    }
}

static void sim_try_emit_decoded_frame(SimP3Hw *s) {
    if (s->fw_frame_emitted || !s->fw_bitstream_queued || !s->fw_output_started ||
        s->fw_raw_queued == 0u || s->fw_dpb_queued == 0u || !s->fw_drain_received) {
        return;
    }
    if (s->behavior == MOCK_DEC_NORMAL_IPSC || s->behavior == MOCK_DEC_CROPPED_192X128 ||
        s->behavior == MOCK_DEC_CROPPED_136X128) {
        assert(s->fw_resumed_after_ipsc == 1);
        assert(s->fw_bank0_released == 4);
        assert(s->fw_bank1_queued == 4);
    }

    s->fw_frame_emitted = 1;
    if (s->behavior == MOCK_DEC_TIMEOUT_NO_FRAME) {
        return;
    }
    if (s->behavior == MOCK_DEC_OVERSIZED_MSG) {
        struct qcom_iris_queue_table *tbl = (struct qcom_iris_queue_table *)(void *)s->uc_mem;
        struct qcom_iris_queue_header *h = &tbl->q_hdr[ZIZHAN_IRIS_MSG_Q];
        uint8_t *ring = s->uc_mem + zizhan_vpu_queue_offset(ZIZHAN_IRIS_MSG_Q);
        zizhan_vpu_le32_put(ring + h->write_idx * 4u, 4100u); /* > 4096 B */
        h->write_idx += 16u;
        return;
    }
    if (s->behavior == MOCK_DEC_TRUNCATED_BUF_PKT) {
        uint8_t msg[128];
        uint8_t short_pay[8] = {0};
        zizhan_vpu_hfi_write_header(msg, 72u, ZIZHAN_VPU_DEC_SESSION_ID, ++s->fw_msg_hdr_id, 1u);
        (void)sim_pkt_append(msg, 32u, ZIZHAN_HFI_CMD_BUFFER, ZIZHAN_HFI_FW_FLAGS_SUCCESS,
                             ZIZHAN_HFI_PAYLOAD_STRUCTURE, ZIZHAN_HFI_PORT_RAW, short_pay, 8u);
        sim_msgq_push(s, msg, 72u);
        return;
    }

    uint32_t coded_w = 128u;
    if (s->behavior == MOCK_DEC_CROPPED_192X128) {
        coded_w = 192u;
    } else if (s->behavior == MOCK_DEC_CROPPED_136X128) {
        coded_w = 136u;
    }
    const uint32_t coded_h = 128u;
    const uint32_t filled = zizhan_vpu_h264d_raw_nv12_size(
        zizhan_vpu_align_u32(coded_w, 128u), zizhan_vpu_align_u32(coded_h, 32u));

    if (s->behavior == MOCK_DEC_WRONG_PIXEL_COLOR) {
        sim_write_decoded_nv12(s, 0u, coded_w, coded_h, 0x10u, 0x68u, 0x98u);
    } else if (s->behavior != MOCK_DEC_LEAVE_SENTINEL) {
        sim_write_decoded_nv12(s, 0u, coded_w, coded_h,
                               ZIZHAN_VPU_DEC_EXPECTED_Y,
                               ZIZHAN_VPU_DEC_EXPECTED_U,
                               ZIZHAN_VPU_DEC_EXPECTED_V);
    }

    struct zizhan_hfi_buffer out_b;
    memset(&out_b, 0, sizeof(out_b));
    out_b.type = ZIZHAN_HFI_BUFFER_RAW;
    out_b.index = (s->behavior == MOCK_DEC_BAD_RAW_INDEX) ? 19u : 0u;
    out_b.base_address = (s->behavior == MOCK_DEC_FORGED_RAW_IOVA)
                             ? 0x27ffff00ULL
                             : (uint64_t)s->fw_raw_iova[0];
    out_b.buffer_size = s->fw_raw_buf_sz[0];
    out_b.data_offset = (s->behavior == MOCK_DEC_OOB_DATA_SIZE)
                            ? (s->layout.raw[0].alloc_bytes - 4096u)
                            : 0u;
    out_b.data_size = (s->behavior == MOCK_DEC_OOB_DATA_SIZE) ? 8192u : filled;
    out_b.timestamp = 1000ULL;
    out_b.flags = ZIZHAN_HFI_BUF_FW_FLAG_LAST;

    uint8_t raw_b[64];
    zizhan_vpu_hfi_encode_buffer(raw_b, &out_b);

    uint8_t msg[256];
    uint32_t off = 32u;
    uint32_t npkts = 0u;
    uint8_t pic_u4[4];
    zizhan_vpu_le32_put(pic_u4, ZIZHAN_HFI_PICTURE_IDR);

    if (s->behavior == MOCK_DEC_DATA_CORRUPT_INFO) {
        off = sim_pkt_append(msg, off, ZIZHAN_HFI_INFO_DATA_CORRUPT,
                             ZIZHAN_HFI_FW_FLAGS_INFORMATION,
                             ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u);
        ++npkts;
    }
    off = sim_pkt_append(msg, off, ZIZHAN_HFI_PROP_PICTURE_TYPE, 0u,
                         ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW, pic_u4, 4u);
    ++npkts;
    off = sim_pkt_append(msg, off, ZIZHAN_HFI_CMD_BUFFER, ZIZHAN_HFI_FW_FLAGS_SUCCESS,
                         ZIZHAN_HFI_PAYLOAD_STRUCTURE, ZIZHAN_HFI_PORT_RAW, raw_b, 64u);
    ++npkts;
    zizhan_vpu_hfi_write_header(msg, off, ZIZHAN_VPU_DEC_SESSION_ID, ++s->fw_msg_hdr_id, npkts);
    sim_msgq_push(s, msg, off);
}

static int sim_internal_buf_slot(uint32_t buf_type) {
    if (buf_type == ZIZHAN_HFI_BUFFER_BIN) {
        return 0;
    }
    if (buf_type == ZIZHAN_HFI_BUFFER_COMV) {
        return 1;
    }
    if (buf_type == ZIZHAN_HFI_BUFFER_NON_COMV) {
        return 2;
    }
    if (buf_type == ZIZHAN_HFI_BUFFER_LINE) {
        return 3;
    }
    return -1;
}

static void sim_emit_buf_fatal(SimP3Hw *s, uint32_t port, const struct zizhan_hfi_buffer *b) {
    uint8_t raw_err[64];
    zizhan_vpu_hfi_encode_buffer(raw_err, b);
    uint8_t emsg[160];
    uint32_t eoff = 32u;
    eoff = sim_pkt_append(
        emsg, eoff, ZIZHAN_HFI_CMD_BUFFER, ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR,
        ZIZHAN_HFI_PAYLOAD_STRUCTURE, port, raw_err, 64u);
    eoff = sim_pkt_append(
        emsg, eoff, ZIZHAN_HFI_ERROR_FATAL, ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR,
        ZIZHAN_HFI_PAYLOAD_NONE, port, NULL, 0u);
    zizhan_vpu_hfi_write_header(
        emsg, eoff, ZIZHAN_VPU_DEC_SESSION_ID, ++s->fw_msg_hdr_id, 2u);
    sim_msgq_push(s, emsg, eoff);
}

static void sim_flush_deferred_releases(SimP3Hw *s) {
    for (uint32_t i = 0u; i < s->fw_deferred_rel_count; ++i) {
        uint8_t raw_r[64];
        zizhan_vpu_hfi_encode_buffer(raw_r, &s->fw_deferred_rel[i]);
        uint8_t rmsg[128];
        const uint32_t roff = sim_pkt_append(
            rmsg, 32u, ZIZHAN_HFI_CMD_BUFFER, ZIZHAN_HFI_FW_FLAGS_SUCCESS,
            ZIZHAN_HFI_PAYLOAD_STRUCTURE, s->fw_deferred_rel_port[i], raw_r, 64u);
        zizhan_vpu_hfi_write_header(
            rmsg, roff, ZIZHAN_VPU_DEC_SESSION_ID, ++s->fw_msg_hdr_id, 1u);
        sim_msgq_push(s, rmsg, roff);
        s->fw_bank0_released++;
    }
    s->fw_deferred_rel_count = 0u;
}

static void sim_process_cmdq(SimP3Hw *s) {
    struct qcom_iris_queue_table *tbl = (struct qcom_iris_queue_table *)(void *)s->uc_mem;
    struct qcom_iris_queue_header *h = &tbl->q_hdr[ZIZHAN_IRIS_CMD_Q];
    const uint8_t *ring = s->uc_mem + zizhan_vpu_queue_offset(ZIZHAN_IRIS_CMD_Q);

    while (h->read_idx != h->write_idx) {
        const uint32_t rd_byte = h->read_idx * 4u;
        const uint32_t msg_sz = zizhan_vpu_le32_get(ring + rd_byte);
        assert(msg_sz >= 64u && rd_byte + msg_sz <= ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE);
        const uint8_t *msg = ring + rd_byte;
        assert(zizhan_vpu_hfi_session_msg_valid(msg, msg_sz) == 1);

        const uint32_t hdr_sid = zizhan_vpu_le32_get(msg + 0x04u);
        const uint32_t num_pkts = zizhan_vpu_le32_get(msg + 0x1cu);
        uint32_t off = 32u;
        for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
            const uint8_t *p = msg + off;
            const uint32_t psz = zizhan_vpu_le32_get(p + 0x00u);
            const uint32_t ptype = zizhan_vpu_le32_get(p + 0x04u);
            const uint32_t pay_info = zizhan_vpu_le32_get(p + 0x0cu);
            const uint32_t pport = zizhan_vpu_le32_get(p + 0x10u);
            const struct qcom_iris_queue_header *msg_hdr = &tbl->q_hdr[ZIZHAN_IRIS_MSG_Q];

            if (ptype == ZIZHAN_HFI_CMD_INIT) {
                assert(hdr_sid == 0u);
                s->fw_sys_inited = 1;
                sim_emit_simple_ack(s, 0u, ZIZHAN_HFI_CMD_INIT, ZIZHAN_HFI_PORT_NONE);
            } else if (ptype == ZIZHAN_HFI_PROP_IMAGE_VERSION) {
                const char ver[] =
                    "14:video-firmware.2.4-e54eca1aab44fc7d566690b7a743d0df968cbf93 PROD :pwlabld78";
                uint8_t padded[128];
                memset(padded, 0, sizeof(padded));
                memcpy(padded, ver, sizeof(ver) - 1u);
                uint8_t rmsg[256];
                uint32_t roff = sim_pkt_append(
                    rmsg, 32u, ZIZHAN_HFI_PROP_IMAGE_VERSION, ZIZHAN_HFI_FW_FLAGS_SUCCESS,
                    ZIZHAN_HFI_PAYLOAD_STRING, ZIZHAN_HFI_PORT_NONE, padded, 128u);
                zizhan_vpu_hfi_write_header(rmsg, roff, 0u, ++s->fw_msg_hdr_id, 1u);
                sim_msgq_push(s, rmsg, roff);
            } else if (ptype == ZIZHAN_HFI_CMD_OPEN) {
                assert(hdr_sid == 0u && psz == 36u && pay_info == ZIZHAN_HFI_PAYLOAD_U32);
                assert(zizhan_vpu_le32_get(p + 32u) == ZIZHAN_VPU_DEC_SESSION_ID);
                if (s->behavior == MOCK_DEC_OPEN_REJECTED) {
                    uint8_t emsg[64];
                    zizhan_vpu_hfi_write_header(
                        emsg, 64u, ZIZHAN_VPU_DEC_SESSION_ID, ++s->fw_msg_hdr_id, 1u);
                    (void)sim_pkt_append(
                        emsg, 32u, ZIZHAN_HFI_CMD_OPEN, ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR,
                        ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_NONE, NULL, 0u);
                    sim_msgq_push(s, emsg, 64u);
                } else {
                    s->fw_sess_open = 1;
                    sim_emit_simple_ack(s, ZIZHAN_VPU_DEC_SESSION_ID,
                                        ZIZHAN_HFI_CMD_OPEN, ZIZHAN_HFI_PORT_NONE);
                }
            } else if (ptype >= 0x03000100u && ptype < ZIZHAN_HFI_PROP_END) {
                /* Host MUST wait for and drain HFI_CMD_OPEN ack BEFORE sending any session property! */
                assert(hdr_sid == ZIZHAN_VPU_DEC_SESSION_ID);
                assert(s->fw_sess_open == 1);
                if (!s->fw_prop_codec_seen) {
                    assert(msg_hdr->read_idx == msg_hdr->write_idx);
                    assert(ptype == ZIZHAN_HFI_PROP_CODEC);
                    s->fw_prop_codec_seen = 1;
                }
                /* Enforce SM8475 vpu20_4v.mbn vDec_SetProperty_c2 [0x03000100..0x03000177] range
                 * (rejecting SM8550 VPU3-only OPB_ENABLE=0x03000184 & COMV_BUFFER_COUNT=0x03000193)
                 * and exact payload_info / port types across Stages 1..5. */
                assert(ptype != ZIZHAN_HFI_PROP_OPB_ENABLE);
                assert(ptype != ZIZHAN_HFI_PROP_COMV_BUFFER_COUNT);
                assert(ptype >= 0x03000100u && ptype <= 0x03000177u);
                if (ptype == ZIZHAN_HFI_PROP_CODEC) {
                    assert(pport == ZIZHAN_HFI_PORT_NONE &&
                           pay_info == ZIZHAN_HFI_PAYLOAD_U32_ENUM && psz == 36u);
                    s->fw_codec_val = zizhan_vpu_le32_get(p + 32u);
                    assert(s->fw_codec_val == s->codec);
                } else if (ptype == ZIZHAN_HFI_PROP_COLOR_FORMAT) {
                    assert(pport == ZIZHAN_HFI_PORT_RAW && pay_info == ZIZHAN_HFI_PAYLOAD_U32_ENUM);
                } else if (ptype == ZIZHAN_HFI_PROP_LINEAR_STRIDE_SCANLINE) {
                    assert(pport == ZIZHAN_HFI_PORT_RAW && pay_info == ZIZHAN_HFI_PAYLOAD_64_PACKED);
                } else if (ptype == ZIZHAN_HFI_PROP_CROP_OFFSETS) {
                    assert((pport == ZIZHAN_HFI_PORT_BITSTREAM || pport == ZIZHAN_HFI_PORT_RAW) &&
                           pay_info == ZIZHAN_HFI_PAYLOAD_64_PACKED);
                } else if (ptype == ZIZHAN_HFI_PROP_PROFILE) {
                    assert((pport == ZIZHAN_HFI_PORT_BITSTREAM || pport == ZIZHAN_HFI_PORT_RAW) &&
                           pay_info == ZIZHAN_HFI_PAYLOAD_U32_ENUM);
                    if (s->fw_out_psc_subscribed && pport == ZIZHAN_HFI_PORT_RAW) {
                        s->fw_stage3_raw_profile_payinfo = pay_info;
                    }
                } else if (ptype == ZIZHAN_HFI_PROP_LEVEL) {
                    assert((pport == ZIZHAN_HFI_PORT_BITSTREAM || pport == ZIZHAN_HFI_PORT_RAW) &&
                           pay_info == ZIZHAN_HFI_PAYLOAD_U32_ENUM);
                    if (s->fw_out_psc_subscribed && pport == ZIZHAN_HFI_PORT_RAW) {
                        s->fw_stage3_raw_level_payinfo = pay_info;
                    }
                } else if (ptype == ZIZHAN_HFI_PROP_TIER) {
                    /* SM8475 vpu20_4v.mbn descriptor @ 0x0f28f8 requires PAYLOAD_U32_ENUM (0x9) */
                    assert(s->codec == ZIZHAN_HFI_CODEC_DECODE_HEVC);
                    assert((pport == ZIZHAN_HFI_PORT_BITSTREAM || pport == ZIZHAN_HFI_PORT_RAW) &&
                           pay_info == ZIZHAN_HFI_PAYLOAD_U32_ENUM && psz == 36u);
                    if (pport == ZIZHAN_HFI_PORT_BITSTREAM) {
                        s->fw_stage1_tier_payinfo = pay_info;
                    } else if (s->fw_out_psc_subscribed && pport == ZIZHAN_HFI_PORT_RAW) {
                        s->fw_stage3_raw_tier_payinfo = pay_info;
                        s->fw_stage3_raw_tier_val = zizhan_vpu_le32_get(p + 32u);
                    } else if (pport == ZIZHAN_HFI_PORT_RAW) {
                        s->fw_stage1_raw_tier_payinfo = pay_info;
                    }
                } else if (ptype == ZIZHAN_HFI_PROP_CODED_FRAMES ||
                           ptype == ZIZHAN_HFI_PROP_PIC_ORDER_CNT_TYPE) {
                    /* AVC-only properties: never emitted in dec_in_hevc */
                    assert(s->codec == ZIZHAN_HFI_CODEC_DECODE_AVC);
                    assert((pport == ZIZHAN_HFI_PORT_BITSTREAM || pport == ZIZHAN_HFI_PORT_RAW) &&
                           pay_info == ZIZHAN_HFI_PAYLOAD_U32);
                } else if (ptype == ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO) {
                    assert((pport == ZIZHAN_HFI_PORT_BITSTREAM || pport == ZIZHAN_HFI_PORT_RAW) &&
                           pay_info == ZIZHAN_HFI_PAYLOAD_32_PACKED);
                    if (s->fw_out_psc_subscribed && pport == ZIZHAN_HFI_PORT_RAW) {
                        s->fw_stage3_raw_color_info_payinfo = pay_info;
                    }
                } else if (ptype == ZIZHAN_HFI_PROP_STAGE || ptype == ZIZHAN_HFI_PROP_PIPE) {
                    assert(pport == ZIZHAN_HFI_PORT_NONE && pay_info == ZIZHAN_HFI_PAYLOAD_U32);
                } else if (ptype == ZIZHAN_HFI_PROP_BUFFER_HOST_MAX_COUNT) {
                    assert((pport == ZIZHAN_HFI_PORT_BITSTREAM || pport == ZIZHAN_HFI_PORT_RAW) &&
                           pay_info == ZIZHAN_HFI_PAYLOAD_U32);
                    if (pport == ZIZHAN_HFI_PORT_RAW) {
                        s->fw_stage3_raw_host_max_seen = 1;
                    }
                } else if (ptype == ZIZHAN_HFI_PROP_DEC_DEFAULT_HEADER ||
                           ptype == ZIZHAN_HFI_PROP_DEC_START_FROM_RAP_FRAME) {
                    assert(pport == ZIZHAN_HFI_PORT_BITSTREAM && pay_info == ZIZHAN_HFI_PAYLOAD_U32);
                } else {
                    assert((pport == ZIZHAN_HFI_PORT_BITSTREAM || pport == ZIZHAN_HFI_PORT_RAW) &&
                           pay_info == ZIZHAN_HFI_PAYLOAD_U32);
                    if (ptype == ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT &&
                        pport == ZIZHAN_HFI_PORT_RAW) {
                        assert(psz == 36u);
                        s->fw_stage3_raw_min_out = zizhan_vpu_le32_get(p + 32u);
                    }
                }
            } else if (ptype == ZIZHAN_HFI_CMD_SUBSCRIBE_MODE) {
                assert(s->fw_sess_open == 1 && pay_info == ZIZHAN_HFI_PAYLOAD_U32_ARRAY && psz >= 40u);
                assert(pport == ZIZHAN_HFI_PORT_BITSTREAM || pport == ZIZHAN_HFI_PORT_RAW);
                const uint32_t mode = zizhan_vpu_le32_get(p + 32u);
                const uint32_t nprops = (psz - 36u) / 4u;
                if (pport == ZIZHAN_HFI_PORT_BITSTREAM &&
                    mode == ZIZHAN_HFI_MODE_PORT_SETTINGS_CHANGE) {
                    s->fw_in_psc_count = nprops;
                    assert(nprops == ((s->codec == ZIZHAN_HFI_CODEC_DECODE_HEVC) ? 8u : 9u));
                } else if (pport == ZIZHAN_HFI_PORT_RAW &&
                           mode == ZIZHAN_HFI_MODE_PORT_SETTINGS_CHANGE) {
                    s->fw_out_psc_subscribed = 1;
                    s->fw_out_psc_count = nprops;
                    assert(nprops == ((s->codec == ZIZHAN_HFI_CODEC_DECODE_HEVC) ? 8u : 9u));
                } else if (pport == ZIZHAN_HFI_PORT_RAW && mode == ZIZHAN_HFI_MODE_PROPERTY) {
                    s->fw_out_prop_subscribed = 1;
                    s->fw_out_prop_count = nprops;
                    if (s->codec == ZIZHAN_HFI_CODEC_DECODE_HEVC) {
                        /* CABAC_SESSION is H.264-only; HEVC subscribes solely PICTURE_TYPE */
                        assert(nprops == 1u &&
                               zizhan_vpu_le32_get(p + 36u) == ZIZHAN_HFI_PROP_PICTURE_TYPE);
                    } else {
                        assert(nprops == 2u);
                    }
                }
                sim_emit_simple_ack(s, ZIZHAN_VPU_DEC_SESSION_ID,
                                    ZIZHAN_HFI_CMD_SUBSCRIBE_MODE, pport);
            } else if (ptype == ZIZHAN_HFI_CMD_START) {
                assert(hdr_sid == ZIZHAN_VPU_DEC_SESSION_ID &&
                       pay_info == ZIZHAN_HFI_PAYLOAD_NONE && psz == 32u);
                if (pport == ZIZHAN_HFI_PORT_RAW &&
                    s->behavior == MOCK_DEC_STAGE3_ERR_THEN_CLOSE_FATAL) {
                    uint8_t emsg[128];
                    uint32_t eoff = 32u;
                    eoff = sim_pkt_append(
                        emsg, eoff, ZIZHAN_HFI_CMD_START, ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR,
                        ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u);
                    eoff = sim_pkt_append(
                        emsg, eoff, ZIZHAN_HFI_ERROR_INVALID_STATE,
                        ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR, ZIZHAN_HFI_PAYLOAD_NONE,
                        ZIZHAN_HFI_PORT_RAW, NULL, 0u);
                    zizhan_vpu_hfi_write_header(
                        emsg, eoff, ZIZHAN_VPU_DEC_SESSION_ID, ++s->fw_msg_hdr_id, 2u);
                    sim_msgq_push(s, emsg, eoff);
                } else {
                    if (pport == ZIZHAN_HFI_PORT_BITSTREAM) {
                        s->fw_input_started = 1;
                    } else if (pport == ZIZHAN_HFI_PORT_RAW) {
                        assert(s->fw_out_psc_subscribed == 1 && s->fw_out_prop_subscribed == 1);
                        if (s->fw_ipsc_sent) {
                            assert(s->fw_bank1_queued == 4);
                        }
                        s->fw_output_started = 1;
                    }
                    sim_emit_simple_ack(s, ZIZHAN_VPU_DEC_SESSION_ID, ZIZHAN_HFI_CMD_START, pport);
                }
            } else if (ptype == ZIZHAN_HFI_CMD_RESUME) {
                /* vpu20_4v.mbn vCmd_ParseC2Command (0x76d33) & vDec_Resume_c2 (0x36628):
                 * requires HFI_PAYLOAD_NONE, PORT_RAW already started, and DPB+RAW pools queued!
                 * Upon RESUME, SM8475 firmware emits the 32B RESUME ACK and asynchronously sends
                 * the 4 deferred 96B HFI_BUF_FW_FLAG_RELEASE_DONE notifications for Bank 0. */
                assert(hdr_sid == ZIZHAN_VPU_DEC_SESSION_ID);
                assert(pport == ZIZHAN_HFI_PORT_BITSTREAM);
                assert(pay_info == ZIZHAN_HFI_PAYLOAD_NONE && psz == 32u);
                assert(s->fw_output_started == 1);
                assert(s->fw_dpb_queued == s->fw_stage3_raw_min_out);
                assert(s->fw_raw_queued == s->fw_stage3_raw_min_out);
                assert(s->fw_deferred_rel_count == 4u && s->fw_bank0_released == 0);
                s->fw_resumed_after_ipsc = 1;
                sim_emit_simple_ack(s, ZIZHAN_VPU_DEC_SESSION_ID, ZIZHAN_HFI_CMD_RESUME, pport);
                sim_flush_deferred_releases(s);
            } else if (ptype == ZIZHAN_HFI_CMD_BUFFER) {
                assert(s->fw_sess_open == 1 && pay_info == ZIZHAN_HFI_PAYLOAD_STRUCTURE && psz == 96u);
                struct zizhan_hfi_buffer b;
                zizhan_vpu_hfi_decode_buffer(p + 32u, &b);
                assert((b.flags & ZIZHAN_HFI_BUF_HOST_FLAGS_CB_NON_SECURE) != 0u);
                assert(b.base_address >= ZIZHAN_VPU_DEC_IOVA_BASE &&
                       b.base_address < ZIZHAN_VPU_IOVA_LIMIT);

                if ((b.flags & ZIZHAN_HFI_BUF_HOST_FLAG_RELEASE) != 0u) {
                    /* Match exact SM8475 vpu02-h264-r3-1130 hardware behavior:
                     *   1. Verify exact Stage 1 (base_address, buffer_size) signature (0x04000003
                     *      on mismatch);
                     *   2. Immediately emit a 32-byte PAYLOAD_NONE command ACK;
                     *   3. While paused in FirstIpsc, defer the 96-byte HFI_BUF_FW_FLAG_RELEASE_DONE
                     *      until HFI_CMD_RESUME(PORT_BITSTREAM) or HFI_CMD_STOP(PORT_BITSTREAM)! */
                    const int slot = sim_internal_buf_slot(b.type);
                    assert(slot >= 0 && slot < 4);
                    if (!s->fw_bank0_reg_valid[slot] ||
                        b.base_address != s->fw_bank0_reg_iova[slot] ||
                        b.buffer_size != s->fw_bank0_reg_sz[slot]) {
                        sim_emit_buf_fatal(s, pport, &b);
                    } else {
                        s->fw_bank0_reg_valid[slot] = 0;
                        s->fw_bank0_release_cmds++;
                        sim_emit_simple_ack(
                            s, ZIZHAN_VPU_DEC_SESSION_ID, ZIZHAN_HFI_CMD_BUFFER, pport);
                        struct zizhan_hfi_buffer rel = b;
                        rel.flags = ZIZHAN_HFI_BUF_FW_FLAG_RELEASE_DONE;
                        assert(s->fw_deferred_rel_count < 4u);
                        s->fw_deferred_rel[s->fw_deferred_rel_count] = rel;
                        s->fw_deferred_rel_port[s->fw_deferred_rel_count] = pport;
                        s->fw_deferred_rel_count++;
                        if (!s->fw_ipsc_sent || s->fw_resumed_after_ipsc) {
                            sim_flush_deferred_releases(s);
                        }
                    }
                } else if (b.type == ZIZHAN_HFI_BUFFER_PERSIST) {
                    assert(pport == ZIZHAN_HFI_PORT_NONE);
                    const uint32_t exp_persist =
                        (s->codec == ZIZHAN_HFI_CODEC_DECODE_HEVC)
                            ? zizhan_vpu_h265d_persist_size()
                            : zizhan_vpu_h264d_persist_size();
                    assert(b.buffer_size == exp_persist);
                } else if (b.type == ZIZHAN_HFI_BUFFER_BITSTREAM) {
                    /* Host MUST wait for and drain HFI_CMD_START(BITSTREAM) ack before queuing! */
                    assert(s->fw_input_started == 1);
                    assert(msg_hdr->read_idx == msg_hdr->write_idx);
                    assert((b.buffer_size & 255u) == 0u);
                    const uint32_t exp_bs_sz =
                        (s->codec == ZIZHAN_HFI_CODEC_DECODE_HEVC)
                            ? (uint32_t)sizeof(kZizhanVpuHevcIdr128x128)
                            : (uint32_t)sizeof(kZizhanVpuH264Idr128x128);
                    assert(b.data_size == exp_bs_sz);
                    s->fw_bitstream_queued = 1;
                    if (s->behavior == MOCK_DEC_SESSION_ERROR) {
                        uint8_t emsg[64];
                        zizhan_vpu_hfi_write_header(
                            emsg, 64u, ZIZHAN_VPU_DEC_SESSION_ID, ++s->fw_msg_hdr_id, 1u);
                        (void)sim_pkt_append(
                            emsg, 32u, ZIZHAN_HFI_ERROR_STREAM_UNSUPPORTED,
                            ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR, ZIZHAN_HFI_PAYLOAD_NONE,
                            ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u);
                        sim_msgq_push(s, emsg, 64u);
                    } else if (s->behavior == MOCK_DEC_SYS_WD_TIMEOUT) {
                        const char crash[] = "SFR: Iris2 Vcodec hardware watchdog test";
                        uint8_t *sfr = s->uc_mem + ZIZHAN_IRIS_SFR_OFFSET;
                        zizhan_vpu_le32_put(sfr, (uint32_t)(4u + sizeof(crash)));
                        memcpy(sfr + 4u, crash, sizeof(crash));
                        s->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] |=
                            ZIZHAN_VPU_WRAPPER_INTR_A2HWD;
                    } else if (!s->fw_ipsc_sent && s->behavior != MOCK_DEC_DIRECT_NO_IPSC) {
                        s->fw_ipsc_sent = 1;
                        if (s->behavior == MOCK_DEC_CROPPED_192X128) {
                            s->fw_ipsc_min_out = 8u;
                            sim_emit_ipsc(s, 192u, 128u, 32u, 0u, 8u);
                        } else if (s->behavior == MOCK_DEC_CROPPED_136X128) {
                            s->fw_ipsc_min_out = 8u;
                            sim_emit_ipsc(s, 136u, 128u, 8u, 0u, 8u);
                        } else {
                            /* Match real SM8475 FirstIpsc: fw_min_count = 18 (<= MAX_SLOTS=20) */
                            s->fw_ipsc_min_out = 18u;
                            sim_emit_ipsc(s, 128u, 128u, 0u, 0u, 18u);
                        }
                    }
                } else if (b.type == ZIZHAN_HFI_BUFFER_DPB) {
                    /* Host MUST wait for and drain HFI_CMD_START(RAW) ack before DPB/RAW queue! */
                    assert(s->fw_output_started == 1);
                    if (s->fw_dpb_queued == 0u) {
                        assert(msg_hdr->read_idx == msg_hdr->write_idx);
                    }
                    s->fw_dpb_queued++;
                    if (s->behavior == MOCK_DEC_BUF_ERROR_LATCH && s->fw_dpb_queued == 1u) {
                        struct zizhan_hfi_buffer bad_b = b;
                        bad_b.flags |= 0x200u;
                        sim_emit_buf_fatal(s, pport, &bad_b);
                    }
                } else if (b.type == ZIZHAN_HFI_BUFFER_RAW) {
                    assert(s->fw_output_started == 1);
                    assert(b.index < ZIZHAN_VPU_DEC_MAX_SLOTS);
                    s->fw_raw_iova[b.index] = (uint32_t)b.base_address;
                    s->fw_raw_buf_sz[b.index] = b.buffer_size;
                    s->fw_raw_queued++;
                } else if (!s->fw_ipsc_sent &&
                           (b.type == ZIZHAN_HFI_BUFFER_BIN ||
                            b.type == ZIZHAN_HFI_BUFFER_COMV ||
                            b.type == ZIZHAN_HFI_BUFFER_NON_COMV ||
                            b.type == ZIZHAN_HFI_BUFFER_LINE)) {
                    const int slot = sim_internal_buf_slot(b.type);
                    assert(slot >= 0 && slot < 4);
                    if (b.type == ZIZHAN_HFI_BUFFER_COMV) {
                        const uint32_t exp_comv0 =
                            (s->codec == ZIZHAN_HFI_CODEC_DECODE_HEVC)
                                ? zizhan_vpu_h265d_comv_size(128u, 128u, 4u)
                                : zizhan_vpu_h264d_comv_size(128u, 128u, 4u);
                        assert(b.buffer_size == exp_comv0);
                    }
                    s->fw_bank0_reg_iova[slot] = b.base_address;
                    s->fw_bank0_reg_sz[slot] = b.buffer_size;
                    s->fw_bank0_reg_valid[slot] = 1;
                } else if (s->fw_ipsc_sent &&
                           (b.type == ZIZHAN_HFI_BUFFER_BIN ||
                            b.type == ZIZHAN_HFI_BUFFER_COMV ||
                            b.type == ZIZHAN_HFI_BUFFER_NON_COMV ||
                            b.type == ZIZHAN_HFI_BUFFER_LINE)) {
                    /* Host MUST send all 4 Bank 0 HOST_FLAG_RELEASE commands and drain the 4x 32B
                     * command ACKs + PORT_RAW FW_MIN_OUTPUT_COUNT / SUBSCRIBE_MODE acks BEFORE
                     * queuing Bank 1, WITHOUT deadlocking on deferred 96B RELEASE_DONEs! */
                    assert(s->fw_bank0_release_cmds == 4);
                    assert(s->fw_bank0_released == 0 && s->fw_deferred_rel_count == 4u);
                    if (s->fw_bank1_queued == 0) {
                        assert(msg_hdr->read_idx == msg_hdr->write_idx);
                    }
                    assert(s->fw_stage3_raw_min_out == s->fw_ipsc_min_out);
                    assert(s->fw_out_psc_subscribed == 1 && s->fw_out_prop_subscribed == 1);
                    if (b.type == ZIZHAN_HFI_BUFFER_COMV) {
                        uint32_t exp_w = 128u;
                        if (s->behavior == MOCK_DEC_CROPPED_192X128) {
                            exp_w = 192u;
                        } else if (s->behavior == MOCK_DEC_CROPPED_136X128) {
                            exp_w = 136u;
                        }
                        const uint32_t exp_comv1 =
                            (s->codec == ZIZHAN_HFI_CODEC_DECODE_HEVC)
                                ? zizhan_vpu_h265d_comv_size(exp_w, 128u, s->fw_stage3_raw_min_out)
                                : zizhan_vpu_h264d_comv_size(exp_w, 128u, s->fw_stage3_raw_min_out);
                        assert(b.buffer_size == exp_comv1);
                    }
                    assert(b.base_address != s->layout.bin[0].iova &&
                           b.base_address != s->layout.comv[0].iova &&
                           b.base_address != s->layout.non_comv[0].iova &&
                           b.base_address != s->layout.line[0].iova);
                    s->fw_bank1_queued++;
                }
            } else if (ptype == ZIZHAN_HFI_CMD_DRAIN) {
                assert(pay_info == ZIZHAN_HFI_PAYLOAD_NONE && pport == ZIZHAN_HFI_PORT_BITSTREAM);
                s->fw_drain_received = 1;
                sim_emit_simple_ack(
                    s, ZIZHAN_VPU_DEC_SESSION_ID, ZIZHAN_HFI_CMD_DRAIN, ZIZHAN_HFI_PORT_BITSTREAM);
                sim_try_emit_decoded_frame(s);
            } else if (ptype == ZIZHAN_HFI_CMD_STOP) {
                if (pport == ZIZHAN_HFI_PORT_RAW) {
                    s->fw_stop_raw_seen = 1;
                    s->fw_output_started = 0;
                } else if (pport == ZIZHAN_HFI_PORT_BITSTREAM) {
                    s->fw_stop_bs_seen = 1;
                    s->fw_input_started = 0;
                    sim_flush_deferred_releases(s);
                }
                sim_emit_simple_ack(s, ZIZHAN_VPU_DEC_SESSION_ID, ZIZHAN_HFI_CMD_STOP, pport);
            } else if (ptype == ZIZHAN_HFI_CMD_CLOSE) {
                s->fw_close_seen = 1;
                s->fw_sess_open = 0;
                if (s->behavior == MOCK_DEC_STAGE3_ERR_THEN_CLOSE_FATAL) {
                    const char fatal_sfr[] =
                        "14:video-firmware.2.4-e54eca1aab44fc7d566690b7a743d0df968cbf93 PROD :pwlabld78 "
                        "Err_Fatal - venus_c2_parsing.c:1520:0x3000107:0x1:0x9";
                    uint8_t *sfr = s->uc_mem + ZIZHAN_IRIS_SFR_OFFSET;
                    zizhan_vpu_le32_put(sfr, (uint32_t)(4u + sizeof(fatal_sfr)));
                    memcpy(sfr + 4u, fatal_sfr, sizeof(fatal_sfr));

                    uint8_t fmsg[64];
                    zizhan_vpu_hfi_write_header(fmsg, 64u, 0u, ++s->fw_msg_hdr_id, 1u);
                    (void)sim_pkt_append(
                        fmsg, 32u, ZIZHAN_HFI_SYS_ERROR_FATAL, ZIZHAN_HFI_FW_FLAGS_SYSTEM_ERROR,
                        ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_NONE, NULL, 0u);
                    sim_msgq_push(s, fmsg, 64u);
                } else if (s->behavior != MOCK_DEC_CLOSE_TIMEOUT) {
                    sim_emit_simple_ack(
                        s, ZIZHAN_VPU_DEC_SESSION_ID, ZIZHAN_HFI_CMD_CLOSE, ZIZHAN_HFI_PORT_NONE);
                }
            }
            off += psz;
        }
        h->read_idx = (rd_byte + msg_sz) / 4u;
    }
}

static uint32_t sim_gcc_r32(void *ctx, uint32_t off) {
    SimP3Hw *s = (SimP3Hw *)ctx;
    return s->gcc_regs[off / 4u];
}

static void sim_gcc_w32(void *ctx, uint32_t off, uint32_t val) {
    SimP3Hw *s = (SimP3Hw *)ctx;
    if ((val & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u) {
        val &= ~ZIZHAN_VPU_CBCR_CLK_OFF;
    } else {
        val |= ZIZHAN_VPU_CBCR_CLK_OFF;
    }
    s->gcc_regs[off / 4u] = val;
}

static uint32_t sim_vcc_r32(void *ctx, uint32_t off) {
    SimP3Hw *s = (SimP3Hw *)ctx;
    return s->vcc_regs[off / 4u];
}

static void sim_vcc_w32(void *ctx, uint32_t off, uint32_t val) {
    SimP3Hw *s = (SimP3Hw *)ctx;
    if (off == ZIZHAN_VPU_PLL0_OFF_OPMODE) {
        if (val == ZIZHAN_VPU_PLL_OPMODE_RUN) {
            s->vcc_regs[ZIZHAN_VPU_PLL0_OFF_MODE / 4u] |= ZIZHAN_VPU_PLL_LOCK_DET;
        } else {
            s->vcc_regs[ZIZHAN_VPU_PLL0_OFF_MODE / 4u] &= ~ZIZHAN_VPU_PLL_LOCK_DET;
        }
    } else if (off == ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR) {
        if ((val & ZIZHAN_VPU_RCGR_ROOT_EN) != 0u) {
            val &= ~ZIZHAN_VPU_RCGR_ROOT_OFF;
        } else if (s->mvs0_gdsc_on == 0 && s->mvs0c_gdsc_on == 0) {
            val |= ZIZHAN_VPU_RCGR_ROOT_OFF;
        }
        val &= ~ZIZHAN_VPU_RCGR_CMD_UPDATE;
    } else if (off == ZIZHAN_VPU_VIDEO_CC_MVS0C_GDSCR) {
        if ((val & ZIZHAN_VPU_GDSCR_SW_COLLAPSE) == 0u) {
            val |= ZIZHAN_VPU_GDSCR_PWR_ON;
            s->mvs0c_gdsc_on = 1;
        } else {
            val &= ~ZIZHAN_VPU_GDSCR_PWR_ON;
            s->mvs0c_gdsc_on = 0;
        }
    } else if (off == ZIZHAN_VPU_VIDEO_CC_MVS0_GDSCR) {
        if ((val & ZIZHAN_VPU_GDSCR_SW_COLLAPSE) == 0u) {
            val |= ZIZHAN_VPU_GDSCR_PWR_ON;
            s->mvs0_gdsc_on = 1;
            s->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CORE_POWER_STATUS / 4u] =
                ZIZHAN_VPU_CORE_POWER_MVS0_ON;
        } else {
            val &= ~ZIZHAN_VPU_GDSCR_PWR_ON;
            s->mvs0_gdsc_on = 0;
            s->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CORE_POWER_STATUS / 4u] = 0u;
        }
    } else if (off == ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR || off == ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR ||
               off == ZIZHAN_VPU_VIDEO_CC_AHB_CBCR || off == ZIZHAN_VPU_VIDEO_CC_XO_CBCR ||
               off == ZIZHAN_VPU_VIDEO_CC_SLEEP_CBCR) {
        if ((val & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u) {
            val &= ~ZIZHAN_VPU_CBCR_CLK_OFF;
        } else {
            val |= ZIZHAN_VPU_CBCR_CLK_OFF;
        }
    }
    s->vcc_regs[off / 4u] = val;
}

static uint32_t sim_vidc_r32(void *ctx, uint32_t off) {
    SimP3Hw *s = (SimP3Hw *)ctx;
    return s->vidc_regs[off / 4u];
}

static void sim_vidc_w32(void *ctx, uint32_t off, uint32_t val) {
    SimP3Hw *s = (SimP3Hw *)ctx;
    s->vidc_regs[off / 4u] = val;
    if (off == ZIZHAN_VPU_REG_CTRL_INIT && val == 1u) {
        s->vidc_regs[ZIZHAN_VPU_REG_CTRL_STATUS / 4u] = ZIZHAN_VPU_CTRL_PC_READY;
        s->vidc_running = 1;
    } else if (off == ZIZHAN_VPU_REG_CPU_CS_A2HSOFTINTCLR && val == 1u) {
        s->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] &= ~ZIZHAN_VPU_WRAPPER_INTR_A2H;
    } else if (off == ZIZHAN_VPU_REG_CPU_IC_SOFTINT && val == 1u) {
        sim_process_cmdq(s);
    } else if (off == ZIZHAN_VPU_REG_AON_MVP_NOC_RESET_REQ) {
        s->vidc_regs[ZIZHAN_VPU_REG_AON_MVP_NOC_RESET_ACK / 4u] = val;
    } else if (off == ZIZHAN_VPU_REG_AON_MVP_NOC_LPI_CTRL) {
        s->vidc_regs[ZIZHAN_VPU_REG_AON_MVP_NOC_LPI_STATUS / 4u] = val & 1u;
    } else if (off == ZIZHAN_VPU_REG_WRAPPER_CPU_NOC_LPI_CTRL) {
        s->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CPU_NOC_LPI_STATUS / 4u] = val & 1u;
    } else if (off == ZIZHAN_VPU_REG_WRAPPER_DBG_LPI_CTRL) {
        s->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_DBG_LPI_STATUS / 4u] = val & ZIZHAN_VPU_DBG_LPI_BITS;
    }
}

static void sim_noop_delay(void *ctx, uint32_t us) {
    (void)ctx;
    (void)us;
}

static int sim_rpmh_vote(void *ctx, int enable) {
    SimP3Hw *s = (SimP3Hw *)ctx;
    s->rpmh_votes = enable ? 3 : 0;
    return 0;
}

static int sim_smmu_lock(void *ctx) {
    SimP3Hw *s = (SimP3Hw *)ctx;
    assert(s->smmu_lock_depth == 0);
    s->smmu_lock_depth = 1;
    return 0;
}

static void sim_smmu_unlock(void *ctx) {
    SimP3Hw *s = (SimP3Hw *)ctx;
    assert(s->smmu_lock_depth == 1);
    s->smmu_lock_depth = 0;
}

static int sim_smmu_map(void *ctx, uint16_t sid_ns, uint16_t sid_pixel,
                        uint32_t queue_iova, uint32_t uc_bytes,
                        const ZizhanVpuPhysRange *pages, uint32_t page_count,
                        volatile uint8_t **uc_va_out, volatile uint32_t **sfr_va_out,
                        uint32_t *sfr_iova_out) {
    SimP3Hw *s = (SimP3Hw *)ctx;
    assert(s->smmu_lock_depth == 1);
    assert(sid_ns == ZIZHAN_VPU_SID_VENUS_NS && sid_pixel == ZIZHAN_VPU_SID_VENUS_PIXEL);
    assert(zizhan_vpu_dma_pages_valid(pages, page_count, uc_bytes) == 1);
    s->smmu_ns_mapped = 1;
    s->smmu_pixel_mapped = 1;
    *uc_va_out = (volatile uint8_t *)s->uc_mem;
    *sfr_va_out = (volatile uint32_t *)(void *)(s->uc_mem + ZIZHAN_IRIS_SFR_OFFSET);
    *sfr_iova_out = queue_iova + ZIZHAN_IRIS_SFR_OFFSET;
    return 0;
}

static int sim_smmu_unmap(void *ctx) {
    SimP3Hw *s = (SimP3Hw *)ctx;
    assert(s->smmu_lock_depth == 1);
    if (s->fail_smmu_unmap) {
        /* Quarantine both queueBuf and decodeBuf on SMMU disable failure! */
        s->smmu_quarantined_sim = 1;
        return -1;
    }
    s->smmu_ns_mapped = 0;
    s->smmu_pixel_mapped = 0;
    return 0;
}

static int sim_pas_init(void *ctx, uint32_t pas_id, uint64_t meta_pa, uint64_t meta_bytes) {
    SimP3Hw *s = (SimP3Hw *)ctx;
    assert(pas_id == ZIZHAN_VPU_PAS_ID && meta_pa != 0ULL && meta_bytes > 0ULL);
    s->pas_initialized = 1;
    return 0;
}

static int sim_pas_mem_setup(void *ctx, uint32_t pas_id, uint64_t region_pa, uint64_t span) {
    (void)ctx;
    assert(pas_id == ZIZHAN_VPU_PAS_ID && region_pa == ZIZHAN_VPU_REGION_BASE && span > 0ULL);
    return 0;
}

static int sim_map_wc(void *ctx, uint64_t pa, uint64_t bytes, volatile uint8_t **va_out) {
    SimP3Hw *s = (SimP3Hw *)ctx;
    assert(pa == ZIZHAN_VPU_REGION_BASE && bytes == ZIZHAN_VPU_REGION_SIZE);
    s->wc_mapped = 1;
    *va_out = (volatile uint8_t *)s->carveout_mem;
    return 0;
}

static int sim_read_seg(void *ctx, uint32_t idx, uint64_t foff,
                        volatile uint8_t *dst, uint64_t fsize) {
    (void)ctx;
    (void)idx;
    (void)foff;
    for (uint64_t i = 0ULL; i < fsize; ++i) {
        dst[i] = 0x5au;
    }
    return 0;
}

static int sim_unmap_wc(void *ctx, volatile uint8_t *va, uint64_t bytes) {
    SimP3Hw *s = (SimP3Hw *)ctx;
    assert(va == (volatile uint8_t *)s->carveout_mem && bytes == ZIZHAN_VPU_REGION_SIZE);
    s->wc_mapped = 0;
    return 0;
}

static int sim_pas_auth(void *ctx, uint32_t pas_id) {
    SimP3Hw *s = (SimP3Hw *)ctx;
    assert(pas_id == ZIZHAN_VPU_PAS_ID && s->wc_mapped == 0);
    s->pas_running = 1;
    return 0;
}

static int sim_pas_shutdown(void *ctx, uint32_t pas_id, int64_t *x0_out) {
    SimP3Hw *s = (SimP3Hw *)ctx;
    assert(pas_id == ZIZHAN_VPU_PAS_ID);
    /* Verify session was closed (or watchdog crashed) BEFORE TZ PAS_SHUTDOWN(9)! */
    assert(s->fw_sess_open == 0 || s->behavior == MOCK_DEC_SYS_WD_TIMEOUT);
    s->pas_running = 0;
    s->pas_initialized = 0;
    s->pas_shutdown_calls++;
    if (x0_out) {
        *x0_out = 0LL;
    }
    return 0;
}

static int sim_mp_video_var(void *ctx, uint32_t s0, uint32_t z0, uint32_t s1, uint32_t z1) {
    (void)ctx;
    assert(s0 == ZIZHAN_VPU_CP_START && z0 == ZIZHAN_VPU_CP_SIZE);
    assert(s1 == ZIZHAN_VPU_CP_NONPIXEL_START && z1 == ZIZHAN_VPU_CP_NONPIXEL_SIZE);
    return 0;
}

static int sim_record_pass(void *ctx, const ZizhanVpuProbeSummary *sum) {
    (void)ctx;
    return (sum && sum->fw_version[0] != '\0') ? 0 : -1;
}

static int sim_run_decode_session(void *ctx, volatile uint8_t *uc_va,
                                  const volatile uint8_t *sfr_va,
                                  uint32_t *io_hdr_id, uint32_t *io_pkt_id) {
    (void)sfr_va;
    SimP3Hw *s = (SimP3Hw *)ctx;
    ZizhanVpuDecodeRequest dreq;
    memset(&dreq, 0, sizeof(dreq));
    dreq.codec = s->codec;
    dreq.layout = &s->layout;
    dreq.decode_backing_va = (volatile uint8_t *)s->decode_mem;
    dreq.decode_backing_bytes = s->layout.total_backing_bytes;
    dreq.uc_iova = ZIZHAN_VPU_IOVA_BASE;
    dreq.uc_bytes = ZIZHAN_IRIS_UC_REGION_SIZE;
    if (s->codec == ZIZHAN_HFI_CODEC_DECODE_HEVC) {
        dreq.bitstream = kZizhanVpuHevcIdr128x128;
        dreq.bitstream_bytes = (uint32_t)sizeof(kZizhanVpuHevcIdr128x128);
    } else {
        dreq.bitstream = kZizhanVpuH264Idr128x128;
        dreq.bitstream_bytes = (uint32_t)sizeof(kZizhanVpuH264Idr128x128);
    }
    dreq.expected_y = ZIZHAN_VPU_DEC_EXPECTED_Y;
    dreq.expected_u = ZIZHAN_VPU_DEC_EXPECTED_U;
    dreq.expected_v = ZIZHAN_VPU_DEC_EXPECTED_V;
    dreq.pixel_tolerance = ZIZHAN_VPU_DEC_PIXEL_TOLERANCE;
    dreq.ipsc_poll_limit = 8u;
    dreq.frame_poll_limit = 16u;
    dreq.close_poll_limit = 8u;
    dreq.vidc_io.context = s;
    dreq.vidc_io.read32 = sim_vidc_r32;
    dreq.vidc_io.write32 = sim_vidc_w32;
    dreq.vidc_io.delay_us = sim_noop_delay;
    dreq.poll_pause_us = sim_noop_delay;
    dreq.pause_context = s;
    if (s->codec == ZIZHAN_HFI_CODEC_DECODE_HEVC) {
        return zizhan_vpu_decode_hevc_probe4_run(
            &dreq, uc_va, io_hdr_id, io_pkt_id, &s->dec_state);
    }
    return zizhan_vpu_decode_h264_probe3_run(
        &dreq, uc_va, io_hdr_id, io_pkt_id, &s->dec_state);
}

static SimP3Hw *sim_create_codec(int behavior, uint32_t codec) {
    SimP3Hw *s = (SimP3Hw *)calloc(1u, sizeof(*s));
    assert(s != NULL);
    s->behavior = behavior;
    s->codec = codec;
    assert(zizhan_vpu_decode_layout_init_for_codec(
               &s->layout, ZIZHAN_VPU_DEC_IOVA_BASE, codec) == 0);
    s->uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
    s->carveout_mem = (uint8_t *)calloc(1u, (size_t)ZIZHAN_VPU_REGION_SIZE);
    s->decode_mem = (uint8_t *)calloc(1u, s->layout.total_backing_bytes);
    assert(s->uc_mem && s->carveout_mem && s->decode_mem);

    s->gcc_regs[ZIZHAN_VPU_GCC_OFF_AHB_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF | ZIZHAN_VPU_CBCR_HWCG;
    s->gcc_regs[ZIZHAN_VPU_GCC_OFF_AXI0_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF | ZIZHAN_VPU_CBCR_HWCG;
    s->gcc_regs[ZIZHAN_VPU_GCC_OFF_XO_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF;
    s->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR / 4u] = ZIZHAN_VPU_RCGR_ROOT_OFF;
    s->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CFG_RCGR / 4u] = ZIZHAN_VPU_RCGR_CFG_TCXO_DIV1;
    s->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0C_GDSCR / 4u] = ZIZHAN_VPU_GDSCR_SW_COLLAPSE;
    s->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_GDSCR / 4u] = ZIZHAN_VPU_GDSCR_SW_COLLAPSE;
    s->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF;
    s->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF | ZIZHAN_VPU_CBCR_HWCG;
    for (uint32_t p = 0u; p < ZIZHAN_VPU_VPP_PIPES; ++p) {
        s->vidc_regs[(ZIZHAN_VPU_REG_VCODEC_SS_IDLE0 + 4u * p) / 4u] = ZIZHAN_VPU_VCODEC_SS_IDLE_BIT;
    }
    return s;
}

static SimP3Hw *sim_create(int behavior) {
    return sim_create_codec(behavior, ZIZHAN_HFI_CODEC_DECODE_AVC);
}

static void sim_destroy(SimP3Hw *s) {
    if (!s) {
        return;
    }
    free(s->decode_mem);
    free(s->carveout_mem);
    free(s->uc_mem);
    free(s);
}

static int run_full_probe3_sim(SimP3Hw *s, ZizhanVpuProbeState *st_out) {
    ZizhanVpuFwSegment seg;
    memset(&seg, 0, sizeof(seg));
    seg.file_offset = 0x1000ULL;
    seg.file_size = 0x4000ULL;
    seg.mem_size = 0x8000ULL;
    seg.region_offset = 0ULL;
    seg.loadable = 1u;

    ZizhanVpuPhysRange qpage;
    qpage.pa = 0x90000000ULL;
    qpage.bytes = ZIZHAN_IRIS_UC_REGION_SIZE;

    ZizhanVpuProbeRequest req;
    memset(&req, 0, sizeof(req));
    req.fw_segments = &seg;
    req.fw_segment_count = 1u;
    req.fw_span_bytes = 0x100000ULL;
    req.meta_pa = 0x91000000ULL;
    req.meta_bytes = 4096ULL;
    req.relocatable = 1;
    req.queue_iova = ZIZHAN_VPU_IOVA_BASE;
    req.queue_pages = &qpage;
    req.queue_page_count = 1u;
    req.pll0_cfg = zizhan_vpu_sm8475_pll0_default();
    req.mmio_poll_limit = 64u;
    req.hfi_poll_limit = 16u;

    ZizhanVpuProbeOps ops;
    memset(&ops, 0, sizeof(ops));
    ops.context = s;
    ops.gcc_io.context = s;
    ops.gcc_io.read32 = sim_gcc_r32;
    ops.gcc_io.write32 = sim_gcc_w32;
    ops.gcc_io.delay_us = sim_noop_delay;
    ops.videocc_io.context = s;
    ops.videocc_io.read32 = sim_vcc_r32;
    ops.videocc_io.write32 = sim_vcc_w32;
    ops.videocc_io.delay_us = sim_noop_delay;
    ops.vidc_io.context = s;
    ops.vidc_io.read32 = sim_vidc_r32;
    ops.vidc_io.write32 = sim_vidc_w32;
    ops.vidc_io.delay_us = sim_noop_delay;
    ops.rpmh_vote = sim_rpmh_vote;
    ops.smmu_lease_lock = sim_smmu_lock;
    ops.smmu_lease_unlock = sim_smmu_unlock;
    ops.smmu_map_queues = sim_smmu_map;
    ops.smmu_unmap_queues = sim_smmu_unmap;
    ops.pas_init_image = sim_pas_init;
    ops.pas_mem_setup = sim_pas_mem_setup;
    ops.map_carveout_wc = sim_map_wc;
    ops.read_fw_segment = sim_read_seg;
    ops.unmap_carveout_wc = sim_unmap_wc;
    ops.pas_auth_and_reset = sim_pas_auth;
    ops.pas_shutdown = sim_pas_shutdown;
    ops.mp_video_var = sim_mp_video_var;
    ops.poll_pause_us = sim_noop_delay;
    ops.record_pass = sim_record_pass;
    ops.run_session = sim_run_decode_session;

    return zizhan_vpu_probe2_run(&req, &ops, st_out);
}

static void assert_step10_clean(const SimP3Hw *s, const ZizhanVpuProbeState *st) {
    assert(s->pas_shutdown_calls == 1);
    assert(s->rpmh_votes == 0);
    assert(s->mvs0_gdsc_on == 0 && s->mvs0c_gdsc_on == 0);
    assert(s->smmu_lock_depth == 0);
    assert(s->wc_mapped == 0);
    assert(st->rpmh_votes_held == 0);
    assert(st->clocks_enabled == 0);
    assert(st->smmu_lock_held == 0);
    assert(st->carveout_wc_mapped == 0);
    assert(st->pas_running == 0 && st->pas_initialized == 0);
}

static void test_e2e_decode_and_fault_matrix(void) {
    ZizhanVpuProbeState *st = (ZizhanVpuProbeState *)calloc(1u, sizeof(*st));
    assert(st != NULL);

    /* 1. Standard FirstIpsc + split-mode DPB + DRAIN + solid NV12 decode + clean teardown */
    {
        SimP3Hw *s = sim_create(MOCK_DEC_NORMAL_IPSC);
        const int rc = run_full_probe3_sim(s, st);
        assert(rc == ZIZHAN_VPU_OK && st->probe_passed == 1);
        assert(st->last_step_reached == ZIZHAN_VPU_STEP_10_TEARDOWN);
        assert(s->dec_state.result_code == ZIZHAN_VPU_DEC_OK);
        assert(s->dec_state.open_acked == 1);
        assert(s->dec_state.start_bitstream_acked == 1);
        assert(s->dec_state.resume_acked == 1);
        assert(s->dec_state.subscribe_raw_ack_count == 2);
        assert(s->dec_state.start_raw_acked == 1);
        assert(s->fw_stage3_raw_profile_payinfo == ZIZHAN_HFI_PAYLOAD_U32_ENUM);
        assert(s->fw_stage3_raw_level_payinfo == ZIZHAN_HFI_PAYLOAD_U32_ENUM);
        assert(s->fw_stage3_raw_color_info_payinfo == ZIZHAN_HFI_PAYLOAD_32_PACKED);
        assert(s->fw_stage3_raw_min_out == 18u);
        assert(s->fw_stage3_raw_host_max_seen == 1);
        assert(s->dec_state.bank_comv_sz[0] == zizhan_vpu_h264d_comv_size(128u, 128u, 4u));
        assert(s->dec_state.bank_comv_sz[1] == zizhan_vpu_h264d_comv_size(128u, 128u, 18u));
        assert(s->dec_state.bank_queued[0] == 0 && s->dec_state.bank_queued[1] == 1);
        assert(s->dec_state.fail_stage == 0u && s->dec_state.first_error_code == 0u);
        assert(s->dec_state.rx_pkt_count > 0u);
        assert(s->dec_state.ipsc_received == 1);
        assert(s->dec_state.drain_sent == 1 && s->dec_state.drain_acked == 1);
        assert(s->dec_state.release_cmd_ack_count == 4);
        assert(s->dec_state.release_done_count == 4);
        assert(s->dec_state.queued_dpb_count == 18u && s->dec_state.queued_raw_count == 18u);
        assert(s->dec_state.verify.width == 128u && s->dec_state.verify.height == 128u);
        assert(s->dec_state.verify.filled_bytes == 24576u);
        assert(s->dec_state.verify.sentinel_remaining == 0u);
        assert(s->dec_state.verify.y_avg == ZIZHAN_VPU_DEC_EXPECTED_Y);
        assert(s->dec_state.verify.u_avg == ZIZHAN_VPU_DEC_EXPECTED_U);
        assert(s->dec_state.verify.v_avg == ZIZHAN_VPU_DEC_EXPECTED_V);
        assert(s->dec_state.stop_raw_acked == 1 && s->dec_state.stop_bitstream_acked == 1);
        assert(s->dec_state.session_closed == 1 && s->fw_close_seen == 1);
        assert(st->smmu_mapped == 0 && s->smmu_ns_mapped == 0 && s->smmu_pixel_mapped == 0);
        assert_step10_clean(s, st);
        sim_destroy(s);
    }

    /* 2. Direct decode when firmware skips FirstIpsc */
    {
        SimP3Hw *s = sim_create(MOCK_DEC_DIRECT_NO_IPSC);
        const int rc = run_full_probe3_sim(s, st);
        assert(rc == ZIZHAN_VPU_OK && st->probe_passed == 1);
        assert(s->dec_state.ipsc_received == 0);
        assert(s->dec_state.verify.width == 128u && s->dec_state.verify.height == 128u);
        assert(s->dec_state.session_closed == 1);
        assert_step10_clean(s, st);
        sim_destroy(s);
    }

    /* 3. Dynamic resolution/crop reconfig (192x128 coded -> 160x128 cropped, fw_min_count=8) */
    {
        SimP3Hw *s = sim_create(MOCK_DEC_CROPPED_192X128);
        const int rc = run_full_probe3_sim(s, st);
        assert(rc == ZIZHAN_VPU_OK && st->probe_passed == 1);
        assert(s->dec_state.ipsc_received == 1);
        assert(s->dec_state.queued_dpb_count == 8u && s->dec_state.queued_raw_count == 8u);
        assert(s->dec_state.verify.width == 160u && s->dec_state.verify.height == 128u);
        assert(s->dec_state.verify.y_stride == 256u);
        assert(s->dec_state.session_closed == 1);
        assert_step10_clean(s, st);
        sim_destroy(s);
    }

    /* 4. Exhaustive fault-injection & adversarial firmware rejection matrix */
    const struct {
        int behavior;
        int expected_dec_rc;
        int expect_close_cmd;
    } fault_cases[] = {
        {MOCK_DEC_TIMEOUT_NO_FRAME, ZIZHAN_VPU_DEC_ERR_TIMEOUT, 1},
        {MOCK_DEC_SESSION_ERROR, ZIZHAN_VPU_DEC_ERR_SESSION_ERR, 1},
        {MOCK_DEC_SYS_WD_TIMEOUT, ZIZHAN_VPU_DEC_ERR_SYS_ERR, 0},
        {MOCK_DEC_OVERSIZED_MSG, ZIZHAN_VPU_DEC_ERR_HFI_PROTO, 1},
        {MOCK_DEC_TRUNCATED_BUF_PKT, ZIZHAN_VPU_DEC_ERR_HFI_PROTO, 1},
        {MOCK_DEC_BAD_RAW_INDEX, ZIZHAN_VPU_DEC_ERR_BUF_BOUNDS, 1},
        {MOCK_DEC_FORGED_RAW_IOVA, ZIZHAN_VPU_DEC_ERR_BUF_BOUNDS, 1},
        {MOCK_DEC_OOB_DATA_SIZE, ZIZHAN_VPU_DEC_ERR_BUF_BOUNDS, 1},
        {MOCK_DEC_DATA_CORRUPT_INFO, ZIZHAN_VPU_DEC_ERR_FRAME_CORRUPT, 1},
        {MOCK_DEC_LEAVE_SENTINEL, ZIZHAN_VPU_DEC_ERR_PIXEL_VERIFY, 1},
        {MOCK_DEC_WRONG_PIXEL_COLOR, ZIZHAN_VPU_DEC_ERR_PIXEL_VERIFY, 1},
        {MOCK_DEC_CLOSE_TIMEOUT, ZIZHAN_VPU_DEC_ERR_CLOSE, 1}
    };

    for (size_t i = 0u; i < sizeof(fault_cases) / sizeof(fault_cases[0]); ++i) {
        SimP3Hw *s = sim_create(fault_cases[i].behavior);
        const int rc = run_full_probe3_sim(s, st);
        assert(rc == ZIZHAN_VPU_ERR_HFI_SESSION);
        assert(st->probe_passed == 0);
        assert(st->failed_step == ZIZHAN_VPU_STEP_8B_SESSION);
        assert(s->dec_state.result_code == fault_cases[i].expected_dec_rc);
        if (fault_cases[i].expect_close_cmd) {
            assert(s->fw_close_seen == 1);
        }
        if (fault_cases[i].behavior == MOCK_DEC_SYS_WD_TIMEOUT) {
            assert(strstr(st->sfr_message, "watchdog") != NULL);
        }
        assert(st->smmu_mapped == 0);
        assert_step10_clean(s, st);
        sim_destroy(s);
    }

    /* 5. Step 10d SMMU unmap failure after probe=3 decode quarantines DMA buffers safely */
    {
        SimP3Hw *s = sim_create(MOCK_DEC_NORMAL_IPSC);
        s->fail_smmu_unmap = 1;
        const int rc = run_full_probe3_sim(s, st);
        assert(rc == ZIZHAN_VPU_ERR_TEARDOWN);
        assert(st->probe_passed == 0);
        assert(st->failed_step == ZIZHAN_VPU_STEP_10_TEARDOWN);
        assert(st->smmu_quarantined == 1 && s->smmu_quarantined_sim == 1);
        assert_step10_clean(s, st);
        sim_destroy(s);
    }

    /* 6. Stage 3 error + subsequent Stage 6 CLOSE 0x05000003 preserves primary fail_stage &
     *    first_error_code AND extracts full SFR assertion tail beyond 78-byte fw_version! */
    {
        SimP3Hw *s = sim_create(MOCK_DEC_STAGE3_ERR_THEN_CLOSE_FATAL);
        const int rc = run_full_probe3_sim(s, st);
        assert(rc == ZIZHAN_VPU_ERR_HFI_SESSION);
        assert(st->probe_passed == 0);
        assert(st->failed_step == ZIZHAN_VPU_STEP_8B_SESSION);
        assert(s->dec_state.result_code == ZIZHAN_VPU_DEC_ERR_SESSION_ERR);
        assert(s->dec_state.stage == ZIZHAN_VPU_DEC_STAGE_STOP_CLOSE);
        assert(s->dec_state.hfi_error_code == ZIZHAN_HFI_SYS_ERROR_FATAL);
        assert(s->dec_state.fail_stage == ZIZHAN_VPU_DEC_STAGE_START_OUTPUT);
        assert(s->dec_state.first_error_code == ZIZHAN_HFI_ERROR_INVALID_STATE);
        assert(s->dec_state.first_error_pkt_type == ZIZHAN_HFI_CMD_START);
        assert(s->dec_state.rx_pkt_count >= 5u);
        assert(s->fw_stop_raw_seen == 0);
        assert(s->fw_stop_bs_seen == 1);
        assert(s->fw_close_seen == 1);

        char tail[160];
        zizhan_vpu_extract_sfr_tail(
            s->uc_mem + ZIZHAN_IRIS_SFR_OFFSET, st->summary.fw_version, tail);
        assert(strcmp(tail, "Err_Fatal - venus_c2_parsing.c:1520:0x3000107:0x1:0x9") == 0);

        char fallback_tail[160];
        zizhan_vpu_extract_sfr_tail(s->uc_mem + ZIZHAN_IRIS_SFR_OFFSET, "", fallback_tail);
        assert(strcmp(fallback_tail, "Err_Fatal - venus_c2_parsing.c:1520:0x3000107:0x1:0x9") == 0);

        assert_step10_clean(s, st);
        sim_destroy(s);
    }

    /* 7. Rejected HFI_CMD_OPEN aborts immediately in Stage 1 before sending any properties */
    {
        SimP3Hw *s = sim_create(MOCK_DEC_OPEN_REJECTED);
        const int rc = run_full_probe3_sim(s, st);
        assert(rc == ZIZHAN_VPU_ERR_HFI_SESSION);
        assert(s->dec_state.result_code == ZIZHAN_VPU_DEC_ERR_SESSION_ERR);
        assert(s->dec_state.fail_stage == ZIZHAN_VPU_DEC_STAGE_OPEN_INPUT);
        assert(s->dec_state.first_error_code == ZIZHAN_HFI_CMD_OPEN);
        assert(s->fw_prop_codec_seen == 0);
        assert(s->fw_close_seen == 0);
        assert_step10_clean(s, st);
        sim_destroy(s);
    }

    /* 8. HFI_CMD_BUFFER error packet (SESSION_ERROR + 0x04000003) latches offending buffer type,
     *    flags, and FirstIpsc fw_min_count, AND mock firmware rejects mismatched RELEASE size */
    {
        SimP3Hw *s = sim_create(MOCK_DEC_BUF_ERROR_LATCH);
        const int rc = run_full_probe3_sim(s, st);
        assert(rc == ZIZHAN_VPU_ERR_HFI_SESSION);
        assert(s->dec_state.result_code == ZIZHAN_VPU_DEC_ERR_SESSION_ERR);
        assert(s->dec_state.fail_stage == ZIZHAN_VPU_DEC_STAGE_START_OUTPUT);
        assert(s->dec_state.first_error_code == ZIZHAN_HFI_ERROR_FATAL);
        assert(s->dec_state.first_error_pkt_type == ZIZHAN_HFI_CMD_BUFFER);
        assert(s->dec_state.first_err_buf_type == ZIZHAN_HFI_BUFFER_DPB);
        assert(s->dec_state.first_err_buf_flags ==
               (ZIZHAN_HFI_BUF_HOST_FLAGS_CB_NON_SECURE | 0x200u));
        assert(s->dec_state.src_subcr.fw_min_count == 18u);
        assert(s->fw_stop_raw_seen == 1 && s->fw_stop_bs_seen == 1 && s->fw_close_seen == 1);
        assert_step10_clean(s, st);

        /* Direct negative control: verify mock vDec_QBuf rejects mismatched Bank 0 COMV RELEASE
         * buffer_size (74240 vs 37376) with 0x04000003 + HFI_CMD_BUFFER(SESSION_ERROR) */
        struct qcom_iris_queue_table *qtbl = (struct qcom_iris_queue_table *)(void *)s->uc_mem;
        qtbl->q_hdr[ZIZHAN_IRIS_MSG_Q].read_idx = qtbl->q_hdr[ZIZHAN_IRIS_MSG_Q].write_idx;
        ZizhanVpuDecodeState bad_st;
        memset(&bad_st, 0, sizeof(bad_st));
        bad_st.session_id = ZIZHAN_VPU_DEC_SESSION_ID;
        bad_st.stage = ZIZHAN_VPU_DEC_STAGE_START_OUTPUT;
        s->fw_sess_open = 1;
        s->fw_bank0_reg_iova[1] = s->layout.comv[0].iova;
        s->fw_bank0_reg_sz[1] = zizhan_vpu_h264d_comv_size(128u, 128u, 4u);
        s->fw_bank0_reg_valid[1] = 1;
        uint32_t hid = 10u;
        uint32_t pid = 10u;
        assert(zizhan_vpu_dec_send_buffer(
                   s->uc_mem, &bad_st, &hid, &pid, ZIZHAN_HFI_PORT_BITSTREAM,
                   ZIZHAN_HFI_BUFFER_COMV, 0u, s->layout.comv[0].iova,
                   zizhan_vpu_h264d_comv_size(128u, 128u, 8u), 0u, 0u, 0ULL, 1) ==
               ZIZHAN_VPU_DEC_OK);
        sim_process_cmdq(s);
        const int mlen = zizhan_vpu_queue_read(
            s->uc_mem, ZIZHAN_IRIS_MSG_Q, bad_st.msg_buf, sizeof(bad_st.msg_buf));
        assert(mlen > 0);
        assert(zizhan_vpu_hfi_parse_session_response(
                   bad_st.msg_buf, (uint32_t)mlen, &s->layout, &bad_st) ==
               ZIZHAN_VPU_DEC_ERR_SESSION_ERR);
        assert(bad_st.first_error_code == ZIZHAN_HFI_ERROR_FATAL);
        assert(bad_st.first_error_pkt_type == ZIZHAN_HFI_CMD_BUFFER);
        assert(bad_st.first_err_buf_type == ZIZHAN_HFI_BUFFER_COMV);
        assert(bad_st.first_err_buf_flags ==
               (ZIZHAN_HFI_BUF_HOST_FLAGS_CB_NON_SECURE | ZIZHAN_HFI_BUF_HOST_FLAG_RELEASE));
        sim_destroy(s);
    }

    free(st);
}

static void test_hevc_probe4_e2e_and_fault_matrix(void) {
    ZizhanVpuProbeState *st = (ZizhanVpuProbeState *)calloc(1u, sizeof(*st));
    assert(st != NULL);

    /* 1. HEVC (probe=4, HFI_CODEC_DECODE_HEVC=3u) FirstIpsc + Bank 0 original-size RELEASE +
     *    deferred 96B RELEASE_DONE after RESUME + DRAIN + solid NV12 decode + clean Step 10 */
    {
        SimP3Hw *s = sim_create_codec(MOCK_DEC_NORMAL_IPSC, ZIZHAN_HFI_CODEC_DECODE_HEVC);
        const int rc = run_full_probe3_sim(s, st);
        assert(rc == ZIZHAN_VPU_OK && st->probe_passed == 1);
        assert(st->last_step_reached == ZIZHAN_VPU_STEP_10_TEARDOWN);
        assert(s->fw_codec_val == ZIZHAN_HFI_CODEC_DECODE_HEVC);
        assert(s->dec_state.codec == ZIZHAN_HFI_CODEC_DECODE_HEVC);
        assert(s->dec_state.result_code == ZIZHAN_VPU_DEC_OK);
        assert(s->fw_in_psc_count == 8u && s->fw_out_psc_count == 8u && s->fw_out_prop_count == 1u);
        assert(s->fw_stage1_tier_payinfo == ZIZHAN_HFI_PAYLOAD_U32_ENUM);
        assert(s->fw_stage1_raw_tier_payinfo == ZIZHAN_HFI_PAYLOAD_U32_ENUM);
        assert(s->fw_stage3_raw_profile_payinfo == ZIZHAN_HFI_PAYLOAD_U32_ENUM);
        assert(s->fw_stage3_raw_level_payinfo == ZIZHAN_HFI_PAYLOAD_U32_ENUM);
        assert(s->fw_stage3_raw_tier_payinfo == ZIZHAN_HFI_PAYLOAD_U32_ENUM);
        assert(s->fw_stage3_raw_tier_val == ZIZHAN_HFI_H265_TIER_MAIN);
        assert(s->fw_stage3_raw_color_info_payinfo == ZIZHAN_HFI_PAYLOAD_32_PACKED);
        assert(s->fw_stage3_raw_min_out == 18u);
        assert(s->dec_state.bank_comv_sz[0] == zizhan_vpu_h265d_comv_size(128u, 128u, 4u));
        assert(s->dec_state.bank_comv_sz[1] == zizhan_vpu_h265d_comv_size(128u, 128u, 18u));
        assert(s->dec_state.bank_queued[0] == 0 && s->dec_state.bank_queued[1] == 1);
        assert(s->dec_state.release_cmd_ack_count == 4);
        assert(s->dec_state.release_done_count == 4);
        assert(s->dec_state.drain_sent == 1 && s->dec_state.drain_acked == 1);
        assert(s->dec_state.drain_last_seen == 1);
        assert(s->dec_state.verify.width == 128u && s->dec_state.verify.height == 128u);
        assert(s->dec_state.verify.filled_bytes == 24576u);
        assert(s->dec_state.verify.sentinel_remaining == 0u);
        assert(s->dec_state.verify.y_avg == ZIZHAN_VPU_DEC_EXPECTED_Y);
        assert(s->dec_state.verify.u_avg == ZIZHAN_VPU_DEC_EXPECTED_U);
        assert(s->dec_state.verify.v_avg == ZIZHAN_VPU_DEC_EXPECTED_V);
        assert(s->dec_state.verify.y_med == ZIZHAN_VPU_DEC_EXPECTED_Y - 1u ||
               s->dec_state.verify.y_med == ZIZHAN_VPU_DEC_EXPECTED_Y + 1u);
        assert(s->dec_state.verify.u_med == ZIZHAN_VPU_DEC_EXPECTED_U);
        assert(s->dec_state.verify.v_med == ZIZHAN_VPU_DEC_EXPECTED_V);
        assert(s->dec_state.stop_raw_acked == 1 && s->dec_state.stop_bitstream_acked == 1);
        assert(s->dec_state.session_closed == 1 && s->fw_close_seen == 1);
        assert_step10_clean(s, st);
        sim_destroy(s);
    }

    /* 2. HEVC direct decode (no FirstIpsc) and 8-pixel-aligned 136x128 -> 128x128 crop
     *    (while AVC still rejects non-16-aligned 136x128!) */
    {
        SimP3Hw *s = sim_create_codec(MOCK_DEC_DIRECT_NO_IPSC, ZIZHAN_HFI_CODEC_DECODE_HEVC);
        assert(run_full_probe3_sim(s, st) == ZIZHAN_VPU_OK && st->probe_passed == 1);
        assert(s->dec_state.ipsc_received == 0 && s->dec_state.session_closed == 1);
        assert_step10_clean(s, st);
        sim_destroy(s);

        SimP3Hw *s_crop = sim_create_codec(MOCK_DEC_CROPPED_136X128, ZIZHAN_HFI_CODEC_DECODE_HEVC);
        assert(run_full_probe3_sim(s_crop, st) == ZIZHAN_VPU_OK && st->probe_passed == 1);
        assert(s_crop->dec_state.ipsc_received == 1);
        assert(s_crop->dec_state.verify.width == 128u && s_crop->dec_state.verify.height == 128u);
        assert(s_crop->dec_state.verify.y_stride == 256u);
        assert_step10_clean(s_crop, st);
        sim_destroy(s_crop);

        SimP3Hw *s_avc_reject =
            sim_create_codec(MOCK_DEC_CROPPED_136X128, ZIZHAN_HFI_CODEC_DECODE_AVC);
        assert(run_full_probe3_sim(s_avc_reject, st) == ZIZHAN_VPU_ERR_HFI_SESSION);
        assert(s_avc_reject->dec_state.result_code == ZIZHAN_VPU_DEC_ERR_UNSUPPORTED_STREAM);
        assert(s_avc_reject->fw_close_seen == 1);
        assert_step10_clean(s_avc_reject, st);
        sim_destroy(s_avc_reject);
    }

    /* 3. HEVC fault-injection, sentinel interception, wrong pixel color & SMMU quarantine */
    const struct {
        int behavior;
        int expected_dec_rc;
        int expect_close_cmd;
    } hevc_faults[] = {
        {MOCK_DEC_TIMEOUT_NO_FRAME, ZIZHAN_VPU_DEC_ERR_TIMEOUT, 1},
        {MOCK_DEC_SESSION_ERROR, ZIZHAN_VPU_DEC_ERR_SESSION_ERR, 1},
        {MOCK_DEC_SYS_WD_TIMEOUT, ZIZHAN_VPU_DEC_ERR_SYS_ERR, 0},
        {MOCK_DEC_BAD_RAW_INDEX, ZIZHAN_VPU_DEC_ERR_BUF_BOUNDS, 1},
        {MOCK_DEC_DATA_CORRUPT_INFO, ZIZHAN_VPU_DEC_ERR_FRAME_CORRUPT, 1},
        {MOCK_DEC_LEAVE_SENTINEL, ZIZHAN_VPU_DEC_ERR_PIXEL_VERIFY, 1},
        {MOCK_DEC_WRONG_PIXEL_COLOR, ZIZHAN_VPU_DEC_ERR_PIXEL_VERIFY, 1},
        {MOCK_DEC_STAGE3_ERR_THEN_CLOSE_FATAL, ZIZHAN_VPU_DEC_ERR_SESSION_ERR, 1},
        {MOCK_DEC_BUF_ERROR_LATCH, ZIZHAN_VPU_DEC_ERR_SESSION_ERR, 1}
    };

    for (size_t i = 0u; i < sizeof(hevc_faults) / sizeof(hevc_faults[0]); ++i) {
        SimP3Hw *s = sim_create_codec(hevc_faults[i].behavior, ZIZHAN_HFI_CODEC_DECODE_HEVC);
        const int rc = run_full_probe3_sim(s, st);
        assert(rc == ZIZHAN_VPU_ERR_HFI_SESSION);
        assert(st->probe_passed == 0);
        assert(s->dec_state.result_code == hevc_faults[i].expected_dec_rc);
        if (hevc_faults[i].expect_close_cmd) {
            assert(s->fw_close_seen == 1);
        }
        assert_step10_clean(s, st);
        sim_destroy(s);
    }

    /* 4. HEVC Step 10d SMMU unmap failure quarantines all DMA buffers safely */
    {
        SimP3Hw *s = sim_create_codec(MOCK_DEC_NORMAL_IPSC, ZIZHAN_HFI_CODEC_DECODE_HEVC);
        s->fail_smmu_unmap = 1;
        assert(run_full_probe3_sim(s, st) == ZIZHAN_VPU_ERR_TEARDOWN);
        assert(st->probe_passed == 0 && st->smmu_quarantined == 1 && s->smmu_quarantined_sim == 1);
        assert_step10_clean(s, st);
        sim_destroy(s);
    }

    free(st);
}

static void test_du214_malformed_bitstream_and_4k_fuzz(void) {
    /* 1. Exhaustive truncation fuzz across all lengths 0..len-1 for H.264 and HEVC */
    for (size_t n = 0u; n < sizeof(kZizhanVpuH264Idr128x128); ++n) {
        int v = zizhan_vpu_h264_bitstream_valid(kZizhanVpuH264Idr128x128, n);
        if (n < 35u) {
            assert(v == 0);
        }
    }
    for (size_t n = 0u; n < sizeof(kZizhanVpuHevcIdr128x128); ++n) {
        int v = zizhan_vpu_hevc_bitstream_valid(kZizhanVpuHevcIdr128x128, n);
        if (n < 90u) {
            assert(v == 0);
        }
    }
    /* 2. 10-bit High10 (profile_idc=110) & HEVC Main10 (profile_idc=2) must be rejected */
    uint8_t h264_10b[sizeof(kZizhanVpuH264Idr128x128)];
    memcpy(h264_10b, kZizhanVpuH264Idr128x128, sizeof(h264_10b));
    h264_10b[5] = 110u; /* High 10 */
    assert(zizhan_vpu_h264_bitstream_valid(h264_10b, sizeof(h264_10b)) == 0);

    uint8_t hevc_10b[sizeof(kZizhanVpuHevcIdr128x128)];
    memcpy(hevc_10b, kZizhanVpuHevcIdr128x128, sizeof(hevc_10b));
    hevc_10b[10] = 0x02u; /* Main 10 */
    assert(zizhan_vpu_hevc_bitstream_valid(hevc_10b, sizeof(hevc_10b)) == 0);

    /* 3. Deterministic PRNG malformed NAL / random start-code fuzz (256 vectors, 0 OOB) */
    uint32_t seed = 0x51a7c0deu;
    uint8_t fuzz_buf[256];
    for (unsigned round = 0u; round < 256u; ++round) {
        size_t flen = (size_t)(round + 1u);
        for (size_t i = 0u; i < flen; ++i) {
            seed = seed * 1664525u + 1013904223u;
            fuzz_buf[i] = (uint8_t)(seed >> 24);
        }
        if ((round & 3u) == 0u && flen >= 4u) {
            fuzz_buf[0] = 0u;
            fuzz_buf[1] = 0u;
            fuzz_buf[2] = 0u;
            fuzz_buf[3] = 1u;
        }
        (void)zizhan_vpu_h264_bitstream_valid(fuzz_buf, flen);
        (void)zizhan_vpu_hevc_bitstream_valid(fuzz_buf, flen);
    }

    /* 4. 4K / oversized & abrupt resolution jump buffer sizing bounds (0 overflow) */
    assert(zizhan_vpu_h264d_dpb_qc08c_size(1920u, 1088u) > 0u);
    assert(zizhan_vpu_h264d_raw_nv12_size(1920u, 1088u) > 0u);
    assert(zizhan_vpu_h264d_dpb_qc08c_size(3840u, 2160u) > 0u);
    assert(zizhan_vpu_h264d_dpb_qc08c_size(8193u, 4320u) == 0u);
    assert(zizhan_vpu_h264d_raw_nv12_size(8193u, 4320u) == 0u);
    assert(zizhan_vpu_h264d_bin_size(0u, 0u, 4u) == 0u);
}

static void test_du243_multistream_h264_hevc_alternating_churn(void) {
    ZizhanVpuProbeState *st = (ZizhanVpuProbeState *)calloc(1u, sizeof(*st));
    assert(st != NULL);
    /* 6 alternating H.264 <-> HEVC full decode sessions must tear down cleanly with 0 quarantine */
    for (unsigned i = 0u; i < 6u; ++i) {
        const uint32_t codec = (i & 1u) ? ZIZHAN_HFI_CODEC_DECODE_HEVC : ZIZHAN_HFI_CODEC_DECODE_AVC;
        SimP3Hw *s = sim_create_codec(MOCK_DEC_NORMAL_IPSC, codec);
        assert(run_full_probe3_sim(s, st) == ZIZHAN_VPU_OK);
        assert(st->probe_passed == 1);
        assert(st->smmu_quarantined == 0);
        assert_step10_clean(s, st);
        sim_destroy(s);
    }
    /* Alternating timeout/fault session followed by clean recovery session must not leak state */
    {
        SimP3Hw *s_bad = sim_create_codec(MOCK_DEC_TIMEOUT_NO_FRAME, ZIZHAN_HFI_CODEC_DECODE_AVC);
        assert(run_full_probe3_sim(s_bad, st) == ZIZHAN_VPU_ERR_HFI_SESSION);
        assert(st->probe_passed == 0 && st->smmu_quarantined == 0);
        assert_step10_clean(s_bad, st);
        sim_destroy(s_bad);

        SimP3Hw *s_ok = sim_create_codec(MOCK_DEC_NORMAL_IPSC, ZIZHAN_HFI_CODEC_DECODE_HEVC);
        assert(run_full_probe3_sim(s_ok, st) == ZIZHAN_VPU_OK);
        assert(st->probe_passed == 1 && st->smmu_quarantined == 0);
        assert_step10_clean(s_ok, st);
        sim_destroy(s_ok);
    }
    free(st);
}

int main(void) {
    test_bitstream_validator();
    test_buffer_calculators_and_layout();
    test_e2e_decode_and_fault_matrix();
    test_hevc_probe4_e2e_and_fault_matrix();
    test_du214_malformed_bitstream_and_4k_fuzz();
    test_du243_multistream_h264_hevc_alternating_churn();
    printf("PASS zizhan-vpu-decode\n");
    return 0;
}
