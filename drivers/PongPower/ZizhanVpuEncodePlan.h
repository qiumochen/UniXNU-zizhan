/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 4 (VPU-ENC-A): Pure-C SM8475 Iris2 HFI Gen2 H.264 / HEVC hardware video encode plan,
 * internal/DPB buffer calculators, 4 KiB guard-spaced IOVA layout validator, synthetic 128x128
 * solid-color NV12 generator, Annex-B SPS+PPS+IDR bitstream validator, 8-step bounded encode
 * session state machine (3-pass response parser), and same-boot hardware decode loopback verifier
 * for opt-in zizhan_vpu_probe=5.
 *
 * Authoritative protocol & buffer size references:
 *   - SM8475 vpu20_4v.mbn disassembly (VenusHostDriver_CreateSession @ 0x75498, venc_c2QBuf @
 *     0x83d98, venc_c2EmptyBufferDone @ 0x83ed0, venc_c2FillBufferDone @ 0x840d8, venc_c2Start @
 *     0x8462c, venc_c2Stop @ 0x84e28, venc_c2Drain @ 0x856a0, venc_c2SetProperty @ 0x858f0)
 *   - Xiaomi SM8475 vendor kernel techpack/video/driver/{vidc/src/msm_venc.c,vidc/inc/hfi_property.h,
 *     platform/waipio/src/msm_vidc_waipio.c} (@ 39382bf760cc)
 *   - Linux mainline drivers/media/platform/qcom/iris/{iris_hfi_gen2_defines.h,
 *     iris_hfi_gen2_command.c,iris_ctrls.c,iris_vpu_buffer.h,iris_vpu_buffer.c,iris_venc.c}
 *
 * Zero IOKit dependencies; shared by XNU kernel glue and host ASan/UBSan unit tests. */
#ifndef ZIZHAN_VPU_ENCODE_PLAN_H
#define ZIZHAN_VPU_ENCODE_PLAN_H

#include "ZizhanVpuDecodePlan.h"
#include "ZizhanVpuSecureArp.h"

#ifdef __cplusplus
extern "C" {
#endif

/* =========================================================================
 * 1. HFI Gen2 Hardware Encode Constants, Properties & Probe=5 Parameters
 * ========================================================================= */

#define ZIZHAN_HFI_CODEC_ENCODE_AVC                         2u
#define ZIZHAN_HFI_CODEC_ENCODE_HEVC                        4u

#define ZIZHAN_HFI_BUFFER_ARP                               0x00000009u
#define ZIZHAN_HFI_BUFFER_VPSS                              0x0000000du

#define ZIZHAN_HFI_PROP_RATE_CONTROL                        0x0300012au
#define ZIZHAN_HFI_PROP_TOTAL_BITRATE                       0x0300013bu
#define ZIZHAN_HFI_PROP_REQUEST_SYNC_FRAME                  0x03000145u
#define ZIZHAN_HFI_PROP_MAX_GOP_FRAMES                      0x03000146u
#define ZIZHAN_HFI_PROP_MAX_B_FRAMES                        0x03000147u
#define ZIZHAN_HFI_PROP_SEQ_HEADER_MODE                     0x03000149u
#define ZIZHAN_HFI_PROP_RAW_RESOLUTION                      0x03000178u
#define ZIZHAN_HFI_PROP_TOTAL_PEAK_BITRATE                  0x0300017cu

#define ZIZHAN_HFI_RC_VBR_CFR                               0u
#define ZIZHAN_HFI_RC_CBR_CFR                               1u
#define ZIZHAN_HFI_RC_CQ                                    2u
#define ZIZHAN_HFI_RC_OFF                                   3u
#define ZIZHAN_HFI_RC_CBR_VFR                               4u
#define ZIZHAN_HFI_RC_LOSSLESS                              5u

#define ZIZHAN_HFI_SEQ_HEADER_SEPARATE_FRAME                1u
#define ZIZHAN_HFI_SEQ_HEADER_JOINED_WITH_1ST_FRAME         2u
#define ZIZHAN_HFI_SEQ_HEADER_PREFIX_WITH_SYNC_FRAME        4u

#define ZIZHAN_HFI_SYNC_FRAME_REQUEST_WITHOUT_SEQ_HDR       1u
#define ZIZHAN_HFI_SYNC_FRAME_REQUEST_WITH_PREFIX_SEQ_HDR   2u

#define ZIZHAN_HFI_H264_PROFILE_BASELINE                    0u
#define ZIZHAN_HFI_H264_PROFILE_CONSTRAINED_BASE            1u
#define ZIZHAN_HFI_H264_PROFILE_MAIN                        2u
/* HFI Gen2 AVC level enum: 0=1_0, 1=1b, 2=1_1, 3=1_2, 4=1_3, 5=2_0 (vpu20_4v.mbn 0x82b72) */
#define ZIZHAN_HFI_H264_LEVEL_2_0                           5u

#define ZIZHAN_HFI_PICTURE_P                                0x00000002u
#define ZIZHAN_HFI_PICTURE_B                                0x00000004u

#define ZIZHAN_HFI_BUFFER_ARP_ENC                           204800u
ZIZHAN_VPU_STATIC_ASSERT(ZIZHAN_HFI_BUFFER_ARP_ENC == ZIZHAN_VPU_SEC_ARP_BYTES,
                         "secure ARP size must equal HFI_BUFFER_ARP_ENC");
/* waipio hfi_property.h HFI_PROP_SECURE (msm_vidc_session_set_secure_mode, PORT_NONE, U32). */
#ifndef ZIZHAN_HFI_PROP_SECURE
#define ZIZHAN_HFI_PROP_SECURE                              0x03000102u
#endif
#define ZIZHAN_HFI_MAX_COL_FRAME                            6u
#define ZIZHAN_VPU_ENC_NUM_MBS_720P                         (((1280u >> 4) * (736u >> 4)))
#define ZIZHAN_VPU_ENC_NUM_MBS_4K                           (((4096u >> 4) * (2304u >> 4)))
#define ZIZHAN_VPU_ENC_SIZE_SLICE_CMD_BUFFER                20480u
#define ZIZHAN_VPU_ENC_SIZE_SPS_PPS_SLICE_HDR               (2048u + 4096u)
#define ZIZHAN_VPU_ENC_SIZE_BSE_SLICE_CMD_BUF               (((((8192u << 2) + 7u) & ~7u) * 3u))
#define ZIZHAN_VPU_ENC_SIZE_LAMBDA_LUT                      (256u * 11u)
#define ZIZHAN_VPU_ENC_SIZE_ONE_SLICE_BUF                   256u

#define ZIZHAN_VPU_ENC_DEFAULT_WIDTH                        128u
#define ZIZHAN_VPU_ENC_DEFAULT_HEIGHT                       128u
#define ZIZHAN_VPU_ENC_DEFAULT_FPS                          30u
#define ZIZHAN_VPU_ENC_DEFAULT_GOP                          30u
#define ZIZHAN_VPU_ENC_DEFAULT_B_FRAMES                     0u
#define ZIZHAN_VPU_ENC_DEFAULT_BITRATE                      500000u
#define ZIZHAN_VPU_ENC_SESSION_ID                           2u

#define ZIZHAN_VPU_ENC_BS_SLOTS                             4u
#define ZIZHAN_VPU_ENC_RAW_SLOTS                            2u
/* Phase 5A: ARP is NOT a venus_ns slice any more (secure non-pixel SID 0x2184, see
 * ZizhanVpuSecureArp.h), so the non-secure layout holds BIN/COMV/NON_COMV/LINE + BS + DPB + RAW. */
#define ZIZHAN_VPU_ENC_BASE_SLICE_COUNT \
    (4u + ZIZHAN_VPU_ENC_BS_SLOTS + 1u + ZIZHAN_VPU_ENC_RAW_SLOTS) /* 11 */
#define ZIZHAN_VPU_ENC_MAX_SLICES                           (ZIZHAN_VPU_ENC_BASE_SLICE_COUNT + 1u)

/* Encode DMA IOVA window for probe=5 starts at 0x27600000, leaving > 2.5 MiB unmapped SMMU guard
 * space above the 50-slice decode window [0x26000000, ~0x27350000) and UC_REGION [0x25800000,
 * 0x25c00000), strictly below the non-secure IOVA ceiling 0xe0000000. */
#define ZIZHAN_VPU_ENC_IOVA_BASE                            0x27600000u
#define ZIZHAN_VPU_ENC_GUARD_BYTES                          4096u
#define ZIZHAN_VPU_ENC_MIN_BS_BYTES                         32u
#define ZIZHAN_VPU_ENC_MAX_BS_BYTES                         65536u

/* =========================================================================
 * 2. Exact Iris2 Encoder Internal, SCRATCH_2 (DPB) & Bitstream Calculators
 *    (iris_vpu_buffer.h / iris_vpu_buffer.c & SM8475 vpu20_4v.mbn 0xb8c46)
 * ========================================================================= */

ZIZHAN_VPU_INLINE uint64_t zizhan_vpu_align_u64(uint64_t v, uint64_t a) {
    return (v + (a - 1ULL)) & ~(a - 1ULL);
}

ZIZHAN_VPU_INLINE int zizhan_vpu_enc_is_hevc(uint32_t codec) {
    return (codec == ZIZHAN_HFI_CODEC_ENCODE_HEVC) ? 1 : 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_enc_codec_valid(uint32_t codec) {
    return (codec == ZIZHAN_HFI_CODEC_ENCODE_AVC ||
            codec == ZIZHAN_HFI_CODEC_ENCODE_HEVC) ? 1 : 0;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_enc_lcu_for_codec(uint32_t codec) {
    if (codec == ZIZHAN_HFI_CODEC_ENCODE_HEVC) {
        return 32u;
    }
    if (codec == ZIZHAN_HFI_CODEC_ENCODE_AVC) {
        return 16u;
    }
    return 0u;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_arp_enc_size(void) {
    return ZIZHAN_HFI_BUFFER_ARP_ENC;
}

ZIZHAN_VPU_INLINE uint32_t size_bin_bitstream_enc(uint32_t width,
                                                  uint32_t height,
                                                  uint32_t rc_type) {
    if (width == 0u || height == 0u || width > 8192u || height > 8192u) {
        return 0u;
    }
    const uint64_t aligned_w = zizhan_vpu_align_u64((uint64_t)width, 32ULL);
    const uint64_t aligned_h = zizhan_vpu_align_u64((uint64_t)height, 32ULL);
    uint64_t frame_size = (uint64_t)width * (uint64_t)height * 3ULL;
    const uint64_t mbs_per_frame =
        (zizhan_vpu_align_u64(aligned_h, 16ULL) * zizhan_vpu_align_u64(aligned_w, 16ULL)) / 256ULL;

    if (mbs_per_frame < (uint64_t)ZIZHAN_VPU_ENC_NUM_MBS_720P) {
        frame_size <<= 1;
    } else if (mbs_per_frame <= (uint64_t)ZIZHAN_VPU_ENC_NUM_MBS_4K) {
        frame_size >>= 2;
    } else {
        frame_size >>= 3;
    }

    if (rc_type == ZIZHAN_HFI_RC_OFF || rc_type == ZIZHAN_HFI_RC_CQ) {
        frame_size <<= 1;
    }

    frame_size = (frame_size * 5ULL) / 4ULL;
    frame_size = zizhan_vpu_align_u64(frame_size, 4096ULL);
    if (frame_size == 0ULL || frame_size > 0x7fffffffULL) {
        return 0u;
    }
    return (uint32_t)frame_size;
}

ZIZHAN_VPU_INLINE uint32_t hfi_buffer_bin_enc(uint32_t width,
                                              uint32_t height,
                                              uint32_t work_mode,
                                              uint32_t lcu_size,
                                              uint32_t num_vpp_pipes,
                                              uint32_t rc_type) {
    if (width == 0u || height == 0u || width > 8192u || height > 8192u ||
        (lcu_size != 16u && lcu_size != 32u) ||
        num_vpp_pipes == 0u || num_vpp_pipes > 8u ||
        (work_mode != ZIZHAN_HFI_STAGE_1 && work_mode != ZIZHAN_HFI_STAGE_2)) {
        return 0u;
    }
    const uint64_t aligned_h = zizhan_vpu_align_u64((uint64_t)height, (uint64_t)lcu_size);
    const uint64_t aligned_w = zizhan_vpu_align_u64((uint64_t)width, (uint64_t)lcu_size);
    const uint32_t bs_u32 = size_bin_bitstream_enc(width, height, rc_type);
    if (bs_u32 == 0u) {
        return 0u;
    }

    uint64_t bitstream_size = zizhan_vpu_align_u64((uint64_t)bs_u32, 256ULL);
    uint64_t total_bitbin_buffers = 1ULL;
    uint64_t bitbin_size = 0ULL;

    if (work_mode == ZIZHAN_HFI_STAGE_2) {
        total_bitbin_buffers = 3ULL;
        bitbin_size = zizhan_vpu_align_u64((bitstream_size * 17ULL) / 10ULL, 256ULL);
    } else {
        total_bitbin_buffers = 1ULL;
        bitstream_size = aligned_w * aligned_h * 3ULL;
        bitbin_size = zizhan_vpu_align_u64(bitstream_size, 256ULL);
    }

    uint64_t size_single_pipe = (num_vpp_pipes > 2u) ? (bitbin_size / 2ULL) : bitbin_size;
    size_single_pipe = zizhan_vpu_align_u64(size_single_pipe, 256ULL);

    const uint64_t sao_bin =
        (64ULL * ((((uint64_t)width + 32ULL) * ((uint64_t)height + 32ULL)) >> 10)) + 384ULL;
    const uint64_t padded_bin = zizhan_vpu_align_u64(size_single_pipe, 256ULL);
    size_single_pipe = zizhan_vpu_align_u64(sao_bin + padded_bin, 256ULL);
    bitbin_size = size_single_pipe * (uint64_t)num_vpp_pipes;

    const uint64_t total =
        zizhan_vpu_align_u64(bitbin_size, 256ULL) * total_bitbin_buffers + 512ULL;
    if (total == 0ULL || total > 0x7fffffffULL) {
        return 0u;
    }
    return (uint32_t)total;
}

ZIZHAN_VPU_INLINE uint32_t hfi_buffer_comv_enc(uint32_t frame_width,
                                               uint32_t frame_height,
                                               uint32_t lcu_size,
                                               uint32_t num_recon,
                                               uint32_t standard) {
    if (frame_width == 0u || frame_height == 0u ||
        frame_width > 8192u || frame_height > 8192u ||
        (lcu_size != 16u && lcu_size != 32u) ||
        num_recon == 0u || num_recon > 32u ||
        !zizhan_vpu_enc_codec_valid(standard)) {
        return 0u;
    }
    const uint64_t h_lcus = ((uint64_t)frame_height + (uint64_t)lcu_size - 1ULL) / (uint64_t)lcu_size;
    const uint64_t w_lcus = ((uint64_t)frame_width + (uint64_t)lcu_size - 1ULL) / (uint64_t)lcu_size;
    const uint64_t num_lcu = w_lcus * h_lcus;
    const uint64_t mb_h = ((uint64_t)frame_height + 15ULL) >> 4;
    const uint64_t mb_w = ((uint64_t)frame_width + 15ULL) >> 4;

    uint64_t size_colloc_mv = (standard == ZIZHAN_HFI_CODEC_ENCODE_HEVC)
                                  ? (16ULL * ((num_lcu << 2) + 32ULL))
                                  : (3ULL * 16ULL * (num_lcu + 32ULL));
    size_colloc_mv = zizhan_vpu_align_u64(size_colloc_mv, 256ULL) * (uint64_t)num_recon;

    uint64_t size_colloc_rc = (((mb_w + 7ULL) >> 3) * 16ULL * 2ULL * mb_h);
    size_colloc_rc = zizhan_vpu_align_u64(size_colloc_rc, 256ULL) * (uint64_t)ZIZHAN_HFI_MAX_COL_FRAME;

    const uint64_t total = size_colloc_mv + size_colloc_rc;
    if (total == 0ULL || total > 0x7fffffffULL) {
        return 0u;
    }
    return (uint32_t)total;
}

ZIZHAN_VPU_INLINE uint32_t hfi_buffer_non_comv_enc(uint32_t frame_width,
                                                   uint32_t frame_height,
                                                   uint32_t num_vpp_pipes_enc,
                                                   uint32_t lcu_size,
                                                   uint32_t standard) {
    if (frame_width == 0u || frame_height == 0u ||
        frame_width > 8192u || frame_height > 8192u ||
        (lcu_size != 16u && lcu_size != 32u) ||
        num_vpp_pipes_enc == 0u || num_vpp_pipes_enc > 8u ||
        !zizhan_vpu_enc_codec_valid(standard)) {
        return 0u;
    }
    const uint64_t h_lcus = ((uint64_t)frame_height + (uint64_t)lcu_size - 1ULL) / (uint64_t)lcu_size;
    const uint64_t w_lcus = ((uint64_t)frame_width + (uint64_t)lcu_size - 1ULL) / (uint64_t)lcu_size;
    const uint64_t num_lcu = w_lcus * h_lcus;
    const uint64_t h_coded = h_lcus * (uint64_t)lcu_size;
    const uint64_t w_coded = w_lcus * (uint64_t)lcu_size;
    const uint64_t num_lcumb =
        (h_coded / (uint64_t)lcu_size) * ((w_coded + (uint64_t)lcu_size * 8ULL) / (uint64_t)lcu_size);

    uint64_t frame_rc_sz =
        (standard == ZIZHAN_HFI_CODEC_ENCODE_HEVC)
            ? (256ULL + 16ULL * (14ULL + (((h_coded >> 5) + 7ULL) >> 3)))
            : (256ULL + 16ULL * (14ULL + (((h_coded >> 4) + 7ULL) >> 3)));
    frame_rc_sz *= 11ULL;
    if (num_vpp_pipes_enc > 1u) {
        frame_rc_sz = zizhan_vpu_align_u64(frame_rc_sz, 256ULL) * (uint64_t)num_vpp_pipes_enc;
    }
    frame_rc_sz = zizhan_vpu_align_u64(frame_rc_sz, 512ULL) * (uint64_t)ZIZHAN_HFI_MAX_COL_FRAME;

    const uint64_t slice_info_sz = zizhan_vpu_align_u64(256ULL + (num_lcu << 4), 256ULL);
    const uint64_t bitcnt_sz = zizhan_vpu_align_u64(256ULL + (4ULL * num_lcu), 256ULL);
    const uint64_t bitmap_sz = zizhan_vpu_align_u64(256ULL + (num_lcu >> 3), 256ULL);
    const uint64_t override_sz =
        zizhan_vpu_align_u64(16ULL * ((num_lcumb + 7ULL) >> 3), 256ULL) * 2ULL;
    const uint64_t ir_sz = zizhan_vpu_align_u64((((num_lcu << 1) + 7ULL) & ~7ULL) * 3ULL, 256ULL);

    uint64_t total = slice_info_sz +
                     (uint64_t)ZIZHAN_VPU_ENC_SIZE_SLICE_CMD_BUFFER +
                     (uint64_t)ZIZHAN_VPU_ENC_SIZE_SPS_PPS_SLICE_HDR +
                     frame_rc_sz +
                     bitcnt_sz +
                     bitmap_sz +
                     (uint64_t)ZIZHAN_VPU_ENC_SIZE_BSE_SLICE_CMD_BUF +
                     (uint64_t)ZIZHAN_VPU_ENC_SIZE_LAMBDA_LUT +
                     override_sz +
                     ir_sz;
    if (standard == ZIZHAN_HFI_CODEC_ENCODE_HEVC) {
        /* iris_vpu_enc_non_comv_size adds SIZE_ONE_SLICE_BUF (256 B) for HEVC */
        total += (uint64_t)ZIZHAN_VPU_ENC_SIZE_ONE_SLICE_BUF;
    }
    if (total == 0ULL || total > 0x7fffffffULL) {
        return 0u;
    }
    return (uint32_t)total;
}

ZIZHAN_VPU_INLINE uint32_t hfi_buffer_line_enc(uint32_t frame_width,
                                               uint32_t frame_height,
                                               int is_ten_bit,
                                               uint32_t num_vpp_pipes_enc,
                                               uint32_t lcu_size,
                                               uint32_t standard) {
    if (frame_width == 0u || frame_height == 0u ||
        frame_width > 8192u || frame_height > 8192u ||
        (lcu_size != 16u && lcu_size != 32u) ||
        num_vpp_pipes_enc == 0u || num_vpp_pipes_enc > 8u ||
        !zizhan_vpu_enc_codec_valid(standard)) {
        return 0u;
    }
    const uint64_t ten = (is_ten_bit != 0) ? 1ULL : 0ULL;
    const uint64_t bdepth = ten ? 10ULL : 8ULL;
    const uint64_t w_lcus = ((uint64_t)frame_width + (uint64_t)lcu_size - 1ULL) / (uint64_t)lcu_size;
    const uint64_t h_lcus = ((uint64_t)frame_height + (uint64_t)lcu_size - 1ULL) / (uint64_t)lcu_size;
    const uint64_t w_coded = w_lcus * (uint64_t)lcu_size;
    const uint64_t h_coded = h_lcus * (uint64_t)lcu_size;
    const uint64_t pipes = (uint64_t)num_vpp_pipes_enc;
    const uint64_t pipe_align = 256ULL << (num_vpp_pipes_enc - 1u);

    const uint64_t lb_data =
        zizhan_vpu_align_u64(bdepth * w_coded + 1024ULL, 256ULL) +
        zizhan_vpu_align_u64((bdepth * w_coded + 1024ULL) >> 1, 256ULL) * 2ULL;

    uint64_t llb_ctrl = (standard == ZIZHAN_HFI_CODEC_ENCODE_HEVC)
                            ? (((h_coded + 32ULL) / 32ULL) * 4ULL * 16ULL)
                            : (((h_coded + 15ULL) / 16ULL) * 5ULL * 16ULL);
    if (pipes > 1ULL) {
        llb_ctrl = zizhan_vpu_align_u64(llb_ctrl + 512ULL, 512ULL) * pipes;
    }
    llb_ctrl = zizhan_vpu_align_u64(llb_ctrl, 256ULL);

    const uint64_t llb_recon_pix =
        zizhan_vpu_align_u64((ten + 1ULL) * 2ULL * h_coded + 256ULL, pipe_align);
    const uint64_t tlb_ctrl_fe =
        (standard == ZIZHAN_HFI_CODEC_ENCODE_HEVC)
            ? zizhan_vpu_align_u64(64ULL * (w_coded >> 5), 256ULL)
            : zizhan_vpu_align_u64(256ULL + 16ULL * (w_coded >> 4), 256ULL);
    const uint64_t llb_ctrl_fe =
        zizhan_vpu_align_u64(256ULL + 64ULL * (h_coded >> 4), pipe_align) * pipes;
    const uint64_t llb_meta_y =
        zizhan_vpu_align_u64(256ULL + 64ULL * (h_coded / (8ULL * (ten ? 4ULL : 8ULL))), 256ULL) * pipes;
    const uint64_t llb_meta_uv =
        zizhan_vpu_align_u64(256ULL + 64ULL * (h_coded / (4ULL * (ten ? 4ULL : 8ULL))), 256ULL) * pipes;
    const uint64_t lb_recon_pix = zizhan_vpu_align_u64((ten ? 3ULL : 2ULL) * w_coded, 256ULL);
    const uint64_t lb_ctrl = zizhan_vpu_align_u64(w_coded, 256ULL);
    const uint64_t lb_ctrl_id2 = zizhan_vpu_align_u64(w_coded, 256ULL);
    const uint64_t lb_sde = zizhan_vpu_align_u64(256ULL + 16ULL * (w_coded >> 4), 256ULL);
    const uint64_t tlb_sao = zizhan_vpu_align_u64(16ULL * (w_coded >> 5), 256ULL);

    const uint64_t max_wh = (w_coded >= h_coded) ? w_coded : h_coded;
    const uint64_t vpss_lb = zizhan_vpu_align_u64(
        ((((8192ULL >> 2) << 5) * pipes) + 64ULL) +
            (((((max_wh + 3ULL) >> 2) << 5) + 256ULL) * 16ULL),
        256ULL);

    const uint64_t total = lb_ctrl + lb_ctrl_id2 + lb_data + llb_ctrl + llb_recon_pix +
                           tlb_ctrl_fe + llb_meta_y + llb_meta_uv + lb_recon_pix +
                           llb_ctrl_fe + lb_sde + tlb_sao + vpss_lb;
    if (total == 0ULL || total > 0x7fffffffULL) {
        return 0u;
    }
    return (uint32_t)total;
}

ZIZHAN_VPU_INLINE uint32_t hfi_buffer_scratch2_enc(uint32_t frame_width,
                                                   uint32_t frame_height,
                                                   uint32_t num_ref,
                                                   int is_ten_bit) {
    if (frame_width == 0u || frame_height == 0u ||
        frame_width > 8192u || frame_height > 8192u || num_ref > 16u) {
        return 0u;
    }
    uint64_t per_frame = 0ULL;
    if (is_ten_bit == 0) {
        const uint64_t aligned_h = zizhan_vpu_align_u64((uint64_t)frame_height, 32ULL);
        const uint64_t chroma_h = zizhan_vpu_align_u64((uint64_t)(frame_height >> 1), 32ULL);
        const uint64_t aligned_w = zizhan_vpu_align_u64((uint64_t)frame_width, 128ULL);
        const uint64_t meta_stride =
            zizhan_vpu_align_u64(((uint64_t)frame_width + 31ULL) / 32ULL, 64ULL);
        const uint64_t meta_buf_h =
            zizhan_vpu_align_u64(((uint64_t)frame_height + 7ULL) / 8ULL, 16ULL);
        const uint64_t meta_y = zizhan_vpu_align_u64(meta_stride * meta_buf_h, 4096ULL);
        const uint64_t meta_c = meta_y;
        per_frame = (aligned_h + chroma_h) * aligned_w + meta_y + meta_c;
    } else {
        const uint64_t ref_buf_h = zizhan_vpu_align_u64((uint64_t)frame_height, 32ULL);
        const uint64_t ref_luma_stride_bytes = (((uint64_t)frame_width + 191ULL) / 192ULL) * 192ULL;
        const uint64_t ref_stride =
            zizhan_vpu_align_u64(4ULL * (ref_luma_stride_bytes / 3ULL), 128ULL);
        const uint64_t luma_sz = zizhan_vpu_align_u64(ref_buf_h * ref_stride, 4096ULL);
        const uint64_t ref_chroma_h =
            zizhan_vpu_align_u64(((uint64_t)frame_height + 1ULL) >> 1, 32ULL);
        const uint64_t chroma_sz = zizhan_vpu_align_u64(ref_stride * ref_chroma_h, 4096ULL);
        const uint64_t meta_stride =
            zizhan_vpu_align_u64(((uint64_t)frame_width + 47ULL) / 48ULL, 64ULL);
        const uint64_t meta_buf_h =
            zizhan_vpu_align_u64(((uint64_t)frame_height + 3ULL) / 4ULL, 16ULL);
        const uint64_t meta_y = zizhan_vpu_align_u64(meta_stride * meta_buf_h, 4096ULL);
        const uint64_t meta_c = meta_y;
        per_frame = luma_sz + chroma_sz + meta_y + meta_c;
    }

    const uint64_t total = per_frame * ((uint64_t)num_ref + 3ULL) + 4096ULL;
    if (total == 0ULL || total > 0x7fffffffULL) {
        return 0u;
    }
    return (uint32_t)total;
}

ZIZHAN_VPU_INLINE uint32_t hfi_buffer_dpb_enc_size(uint32_t frame_width,
                                                   uint32_t frame_height,
                                                   int is_ten_bit) {
    if (frame_width == 0u || frame_height == 0u ||
        frame_width > 8192u || frame_height > 8192u) {
        return 0u;
    }
    if (is_ten_bit == 0) {
        const uint64_t u_ch_h = zizhan_vpu_align_u64((uint64_t)(frame_height >> 1), 32ULL);
        const uint64_t u_h = zizhan_vpu_align_u64((uint64_t)frame_height, 32ULL);
        const uint64_t u_w = zizhan_vpu_align_u64((uint64_t)frame_width, 32ULL);
        const uint64_t ref_sz = (u_h + u_ch_h) * u_w;
        const uint64_t m_stride =
            zizhan_vpu_align_u64(((uint64_t)frame_width + 31ULL) / 32ULL, 64ULL);
        const uint64_t m_h =
            zizhan_vpu_align_u64(((uint64_t)frame_height + 7ULL) / 8ULL, 16ULL);
        const uint64_t m_sz = zizhan_vpu_align_u64(m_stride * m_h, 4096ULL);
        const uint64_t total = ref_sz + m_sz + m_sz;
        return (total > 0x7fffffffULL) ? 0u : (uint32_t)total;
    }
    const uint64_t ref_luma_stride = (((uint64_t)frame_width + 191ULL) / 192ULL) * 192ULL;
    const uint64_t u_ref_stride = zizhan_vpu_align_u64(4ULL * (ref_luma_stride / 3ULL), 128ULL);
    const uint64_t ref_h = zizhan_vpu_align_u64((uint64_t)frame_height, 32ULL);
    const uint64_t luma_sz = zizhan_vpu_align_u64(ref_h * u_ref_stride, 4096ULL);
    const uint64_t ch_h = zizhan_vpu_align_u64(((uint64_t)frame_height + 1ULL) >> 1, 32ULL);
    const uint64_t ch_sz = zizhan_vpu_align_u64(u_ref_stride * ch_h, 4096ULL);
    const uint64_t m_stride =
        zizhan_vpu_align_u64(((uint64_t)frame_width + 47ULL) / 48ULL, 64ULL);
    const uint64_t m_h =
        zizhan_vpu_align_u64(((uint64_t)frame_height + 3ULL) / 4ULL, 16ULL);
    const uint64_t m_sz = zizhan_vpu_align_u64(m_stride * m_h, 4096ULL);
    const uint64_t total = luma_sz + ch_sz + m_sz + m_sz;
    return (total > 0x7fffffffULL) ? 0u : (uint32_t)total;
}

ZIZHAN_VPU_INLINE uint32_t hfi_buffer_vpss_enc(uint32_t src_w,
                                               uint32_t src_h,
                                               uint32_t dst_w,
                                               uint32_t dst_h,
                                               int blur,
                                               int is_ten_bit) {
    if (src_w == 0u || src_h == 0u || dst_w == 0u || dst_h == 0u ||
        src_w > 8192u || src_h > 8192u || dst_w > 8192u || dst_h > 8192u) {
        return 0u;
    }
    if (src_w == dst_w && src_h == dst_h && blur == 0) {
        return 0u;
    }
    return hfi_buffer_dpb_enc_size(dst_w, dst_h, is_ten_bit);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_enc_raw_nv12_size(uint32_t width, uint32_t height) {
    return zizhan_vpu_h264d_raw_nv12_size(width, height);
}

/* =========================================================================
 * 3. 4 KiB Guard-Spaced Encode DMA IOVA Layout & Scattered Page Splitter
 * ========================================================================= */

typedef struct {
    uint32_t iova;
    uint32_t backing_offset;
    uint32_t raw_bytes;
    uint32_t alloc_bytes;
    uint16_t smmu_sid;
    uint16_t buf_type;
} ZizhanVpuEncodeSlice;

typedef struct {
    uint32_t codec;
    uint32_t width;
    uint32_t height;
    uint32_t iova_base;
    uint32_t iova_end;
    uint32_t total_backing_bytes;
    uint32_t bank0_backing_bytes;
    uint32_t bank1_backing_bytes;
    uint32_t slice_count;

    /* Secure non-pixel (SID 0x2184, VMID 0xb): descriptor only, never in all_slices[] nor in the
     * venus_ns backing; its pages are owned by the probe's ZizhanVpuSecArp. */
    ZizhanVpuEncodeSlice arp;

    /* Bank 0 (SID 0x2180 Non-Pixel) */
    ZizhanVpuEncodeSlice bin;
    ZizhanVpuEncodeSlice comv;
    ZizhanVpuEncodeSlice non_comv;
    ZizhanVpuEncodeSlice line;
    ZizhanVpuEncodeSlice bitstream[ZIZHAN_VPU_ENC_BS_SLOTS];

    /* Bank 1 (SID 0x2187 Pixel) */
    ZizhanVpuEncodeSlice dpb;
    ZizhanVpuEncodeSlice vpss;
    ZizhanVpuEncodeSlice raw[ZIZHAN_VPU_ENC_RAW_SLOTS];

    ZizhanVpuEncodeSlice all_slices[ZIZHAN_VPU_ENC_MAX_SLICES];
} ZizhanVpuEncodeLayout;

ZIZHAN_VPU_INLINE ZizhanVpuEncodeSlice zizhan_vpu_encode_push_slice(ZizhanVpuEncodeLayout *ly,
                                                                    uint32_t raw_bytes,
                                                                    uint16_t smmu_sid,
                                                                    uint16_t buf_type,
                                                                    uint32_t *cur_iova,
                                                                    uint32_t *cur_off,
                                                                    int *overflow) {
    ZizhanVpuEncodeSlice s;
    s.iova = 0u;
    s.backing_offset = 0u;
    s.raw_bytes = 0u;
    s.alloc_bytes = 0u;
    s.smmu_sid = 0u;
    s.buf_type = 0u;
    if (!ly || !cur_iova || !cur_off || !overflow || *overflow != 0 ||
        raw_bytes == 0u || raw_bytes > 0x40000000u) {
        if (overflow) {
            *overflow = 1;
        }
        return s;
    }
    const uint32_t aligned = zizhan_vpu_align_u32(raw_bytes, 4096u);
    if (aligned < raw_bytes ||
        *cur_iova > ZIZHAN_VPU_IOVA_LIMIT - aligned ||
        *cur_iova + aligned > ZIZHAN_VPU_IOVA_LIMIT - ZIZHAN_VPU_ENC_GUARD_BYTES ||
        *cur_off > 0x40000000u - aligned ||
        ly->slice_count >= ZIZHAN_VPU_ENC_MAX_SLICES) {
        *overflow = 1;
        return s;
    }
    s.iova = *cur_iova;
    s.backing_offset = *cur_off;
    s.raw_bytes = raw_bytes;
    s.alloc_bytes = aligned;
    s.smmu_sid = smmu_sid;
    s.buf_type = buf_type;
    *cur_iova += aligned + ZIZHAN_VPU_ENC_GUARD_BYTES;
    *cur_off += aligned;
    if (smmu_sid == ZIZHAN_VPU_SID_VENUS_NS) {
        ly->bank0_backing_bytes += aligned;
    } else {
        ly->bank1_backing_bytes += aligned;
    }
    ly->all_slices[ly->slice_count++] = s;
    return s;
}

/* Plans 11 page-aligned venus_ns/pixel encode sub-buffers (BIN + COMV + NON_COMV + LINE + 4x BITSTREAM
 * on Bank 0 SID 0x2180; single-slice SCRATCH_2 DPB + 2x RAW NV12 bounce on Bank 1 SID 0x2187)
 * separated by 4 KiB unmapped SMMU guard pages (2,547,712 B for 128x128 H.264), plus the fixed
 * secure ARP descriptor at ZIZHAN_VPU_SEC_ARP_IOVA (SID 0x2184, 204,800 B, outside this backing). */
ZIZHAN_VPU_INLINE int zizhan_vpu_encode_layout_init(ZizhanVpuEncodeLayout *ly,
                                                    uint32_t base_iova,
                                                    uint32_t width,
                                                    uint32_t height,
                                                    uint32_t codec,
                                                    uint32_t work_mode,
                                                    uint32_t rc_type) {
    if (!ly || (base_iova & 4095u) != 0u ||
        base_iova < ZIZHAN_VPU_IOVA_BASE + ZIZHAN_IRIS_UC_REGION_SIZE ||
        width < ZIZHAN_VPU_MIN_DIM || height < ZIZHAN_VPU_MIN_DIM ||
        width > ZIZHAN_VPU_MAX_WIDTH || height > ZIZHAN_VPU_MAX_HEIGHT ||
        (width & 1u) != 0u || (height & 1u) != 0u ||
        !zizhan_vpu_enc_codec_valid(codec)) {
        return -1;
    }
    zizhan_vpu_mem_zero_local(ly, sizeof(*ly));
    ly->codec = codec;
    ly->width = width;
    ly->height = height;
    ly->iova_base = base_iova;

    const uint32_t lcu = zizhan_vpu_enc_lcu_for_codec(codec);
    if (lcu == 0u) {
        return -1;
    }
    const uint32_t align_w = zizhan_vpu_align_u32(width, lcu);
    const uint32_t align_h = zizhan_vpu_align_u32(height, lcu);
    if (align_w < width || align_h < height ||
        align_w > ZIZHAN_VPU_MAX_WIDTH || align_h > ZIZHAN_VPU_MAX_HEIGHT) {
        return -1;
    }
    const uint32_t arp_sz = zizhan_vpu_arp_enc_size();
    const uint32_t bin_sz =
        hfi_buffer_bin_enc(align_w, align_h, work_mode, lcu, ZIZHAN_VPU_VPP_PIPES, rc_type);
    const uint32_t comv_sz =
        hfi_buffer_comv_enc(align_w, align_h, lcu, 2u /* num_ref=1 + 1 */, codec);
    const uint32_t non_comv_sz =
        hfi_buffer_non_comv_enc(align_w, align_h, ZIZHAN_VPU_VPP_PIPES, lcu, codec);
    const uint32_t line_sz =
        hfi_buffer_line_enc(align_w, align_h, 0, ZIZHAN_VPU_VPP_PIPES, lcu, codec);
    const uint32_t bs_sz = size_bin_bitstream_enc(align_w, align_h, rc_type);
    const uint32_t dpb_sz =
        hfi_buffer_scratch2_enc(align_w, align_h, 1u /* P-only num_ref=1 */, 0);
    const uint32_t raw_sz = zizhan_vpu_enc_raw_nv12_size(width, height);

    if (arp_sz == 0u || bin_sz == 0u || comv_sz == 0u || non_comv_sz == 0u ||
        line_sz == 0u || bs_sz == 0u || dpb_sz == 0u || raw_sz == 0u) {
        return -1;
    }

    uint32_t cur_iova = base_iova;
    uint32_t cur_off = 0u;
    int ovf = 0;

    if (arp_sz != ZIZHAN_VPU_SEC_ARP_BYTES ||
        !zizhan_vpu_sec_arp_iova_valid(ZIZHAN_VPU_SEC_ARP_IOVA, arp_sz)) {
        return -1;
    }
    ly->arp.iova = ZIZHAN_VPU_SEC_ARP_IOVA;
    ly->arp.backing_offset = 0u;
    ly->arp.raw_bytes = arp_sz;
    ly->arp.alloc_bytes = arp_sz;
    ly->arp.smmu_sid = (uint16_t)ZIZHAN_VPU_SID_VENUS_SEC_NON_PIXEL;
    ly->arp.buf_type = (uint16_t)ZIZHAN_HFI_BUFFER_ARP;
    ly->bin = zizhan_vpu_encode_push_slice(
        ly, bin_sz, ZIZHAN_VPU_SID_VENUS_NS, ZIZHAN_HFI_BUFFER_BIN, &cur_iova, &cur_off, &ovf);
    ly->comv = zizhan_vpu_encode_push_slice(
        ly, comv_sz, ZIZHAN_VPU_SID_VENUS_NS, ZIZHAN_HFI_BUFFER_COMV, &cur_iova, &cur_off, &ovf);
    ly->non_comv = zizhan_vpu_encode_push_slice(
        ly, non_comv_sz, ZIZHAN_VPU_SID_VENUS_NS, ZIZHAN_HFI_BUFFER_NON_COMV,
        &cur_iova, &cur_off, &ovf);
    ly->line = zizhan_vpu_encode_push_slice(
        ly, line_sz, ZIZHAN_VPU_SID_VENUS_NS, ZIZHAN_HFI_BUFFER_LINE, &cur_iova, &cur_off, &ovf);

    for (uint32_t i = 0u; i < ZIZHAN_VPU_ENC_BS_SLOTS; ++i) {
        ly->bitstream[i] = zizhan_vpu_encode_push_slice(
            ly, bs_sz, ZIZHAN_VPU_SID_VENUS_NS, ZIZHAN_HFI_BUFFER_BITSTREAM,
            &cur_iova, &cur_off, &ovf);
    }

    ly->dpb = zizhan_vpu_encode_push_slice(
        ly, dpb_sz, ZIZHAN_VPU_SID_VENUS_PIXEL, ZIZHAN_HFI_BUFFER_DPB, &cur_iova, &cur_off, &ovf);

    for (uint32_t i = 0u; i < ZIZHAN_VPU_ENC_RAW_SLOTS; ++i) {
        ly->raw[i] = zizhan_vpu_encode_push_slice(
            ly, raw_sz, ZIZHAN_VPU_SID_VENUS_PIXEL, ZIZHAN_HFI_BUFFER_RAW,
            &cur_iova, &cur_off, &ovf);
    }

    if (ovf != 0 || ly->slice_count != ZIZHAN_VPU_ENC_BASE_SLICE_COUNT) {
        return -1;
    }
    ly->iova_end = cur_iova;
    ly->total_backing_bytes = cur_off;
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_encode_layout_valid(const ZizhanVpuEncodeLayout *ly,
                                                     uint32_t uc_iova,
                                                     uint32_t uc_bytes) {
    if (!ly || ly->slice_count < ZIZHAN_VPU_ENC_BASE_SLICE_COUNT ||
        ly->slice_count > ZIZHAN_VPU_ENC_MAX_SLICES ||
        ly->total_backing_bytes == 0u ||
        (ly->total_backing_bytes & 4095u) != 0u ||
        !zizhan_vpu_enc_codec_valid(ly->codec)) {
        return 0;
    }
    if ((uint64_t)ly->bank0_backing_bytes + (uint64_t)ly->bank1_backing_bytes !=
        (uint64_t)ly->total_backing_bytes) {
        return 0;
    }
    if (!zizhan_vpu_sec_arp_iova_valid(ly->arp.iova, ly->arp.raw_bytes) ||
        ly->arp.alloc_bytes != ly->arp.raw_bytes || ly->arp.backing_offset != 0u ||
        ly->arp.smmu_sid != ZIZHAN_VPU_SID_VENUS_SEC_NON_PIXEL ||
        ly->arp.buf_type != ZIZHAN_HFI_BUFFER_ARP) {
        return 0;
    }
    if (!zizhan_vpu_iova_range_valid(uc_iova, uc_bytes)) {
        return 0;
    }
    const uint64_t uc_end = (uint64_t)uc_iova + (uint64_t)uc_bytes;
    uint64_t sum_alloc = 0ULL;

    for (uint32_t i = 0u; i < ly->slice_count; ++i) {
        const ZizhanVpuEncodeSlice *a = &ly->all_slices[i];
        if (!zizhan_vpu_iova_range_valid(a->iova, a->alloc_bytes)) {
            return 0;
        }
        if (a->raw_bytes == 0u || a->raw_bytes > a->alloc_bytes ||
            zizhan_vpu_align_u32(a->raw_bytes, 4096u) != a->alloc_bytes) {
            return 0;
        }
        if (a->smmu_sid != ZIZHAN_VPU_SID_VENUS_NS &&
            a->smmu_sid != ZIZHAN_VPU_SID_VENUS_PIXEL) {
            return 0;
        }
        if ((a->backing_offset & 4095u) != 0u ||
            a->backing_offset > ly->total_backing_bytes ||
            a->alloc_bytes > ly->total_backing_bytes - a->backing_offset) {
            return 0;
        }
        const uint64_t a_end = (uint64_t)a->iova + (uint64_t)a->alloc_bytes;
        if ((uint64_t)a->iova < uc_end && a_end > (uint64_t)uc_iova) {
            return 0;
        }
        sum_alloc += (uint64_t)a->alloc_bytes;

        for (uint32_t j = 0u; j < i; ++j) {
            const ZizhanVpuEncodeSlice *b = &ly->all_slices[j];
            const uint64_t b_end = (uint64_t)b->iova + (uint64_t)b->alloc_bytes;
            if ((uint64_t)a->iova < b_end + ZIZHAN_VPU_ENC_GUARD_BYTES &&
                a_end + ZIZHAN_VPU_ENC_GUARD_BYTES > (uint64_t)b->iova) {
                return 0;
            }
            const uint64_t a_boff_end = (uint64_t)a->backing_offset + (uint64_t)a->alloc_bytes;
            const uint64_t b_boff_end = (uint64_t)b->backing_offset + (uint64_t)b->alloc_bytes;
            if ((uint64_t)a->backing_offset < b_boff_end &&
                a_boff_end > (uint64_t)b->backing_offset) {
                return 0;
            }
        }
    }
    return (sum_alloc == (uint64_t)ly->total_backing_bytes) ? 1 : 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_encode_layout_disjoint_from_decode(
    const ZizhanVpuEncodeLayout *enc_ly,
    const ZizhanVpuDecodeLayout *dec_ly) {
    if (!enc_ly || !dec_ly || enc_ly->slice_count == 0u || dec_ly->slice_count == 0u) {
        return 0;
    }
    for (uint32_t i = 0u; i < enc_ly->slice_count; ++i) {
        const ZizhanVpuEncodeSlice *es = &enc_ly->all_slices[i];
        const uint64_t e_end = (uint64_t)es->iova + (uint64_t)es->alloc_bytes;
        for (uint32_t j = 0u; j < dec_ly->slice_count; ++j) {
            const ZizhanVpuDecodeSlice *ds = &dec_ly->all_slices[j];
            const uint64_t d_end = (uint64_t)ds->iova + (uint64_t)ds->alloc_bytes;
            if ((uint64_t)es->iova < d_end + ZIZHAN_VPU_ENC_GUARD_BYTES &&
                e_end + ZIZHAN_VPU_ENC_GUARD_BYTES > (uint64_t)ds->iova) {
                return 0;
            }
        }
    }
    return 1;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_encode_build_iova_spans(const ZizhanVpuEncodeLayout *ly,
                                                         uint32_t uc_iova,
                                                         uint32_t uc_bytes,
                                                         const ZizhanVpuPhysRange *backing_pages,
                                                         uint32_t backing_page_count,
                                                         ZizhanVpuIovaPhysSpan *out_spans,
                                                         uint32_t max_spans,
                                                         uint32_t *out_span_count) {
    if (!ly || !backing_pages || !out_spans || !out_span_count || max_spans == 0u) {
        return -1;
    }
    *out_span_count = 0u;
    if (!zizhan_vpu_encode_layout_valid(ly, uc_iova, uc_bytes) ||
        !zizhan_vpu_dma_pages_valid(backing_pages, backing_page_count, ly->total_backing_bytes)) {
        return -1;
    }

    uint32_t emitted = 0u;
    uint32_t seg_idx = 0u;
    uint64_t seg_base_off = 0ULL;

    for (uint32_t s = 0u; s < ly->slice_count; ++s) {
        const ZizhanVpuEncodeSlice *sl = &ly->all_slices[s];
        uint64_t cur_off = (uint64_t)sl->backing_offset;
        uint64_t rem = (uint64_t)sl->alloc_bytes;
        uint64_t cur_iova = (uint64_t)sl->iova;

        while (seg_idx < backing_page_count &&
               seg_base_off + backing_pages[seg_idx].bytes <= cur_off) {
            seg_base_off += backing_pages[seg_idx].bytes;
            ++seg_idx;
        }

        while (rem > 0ULL) {
            if (seg_idx >= backing_page_count || cur_off < seg_base_off) {
                return -1;
            }
            const uint64_t in_seg_off = cur_off - seg_base_off;
            const uint64_t seg_avail = backing_pages[seg_idx].bytes - in_seg_off;
            const uint64_t chunk = (rem < seg_avail) ? rem : seg_avail;
            const uint64_t chunk_pa = backing_pages[seg_idx].pa + in_seg_off;
            if (chunk == 0ULL || (chunk & 4095ULL) != 0ULL ||
                !zizhan_vpu_iova_range_valid(cur_iova, chunk) ||
                !zizhan_vpu_pa_range_valid(chunk_pa, chunk)) {
                return -1;
            }
            if (emitted > 0u &&
                out_spans[emitted - 1u].iova + out_spans[emitted - 1u].bytes == cur_iova &&
                out_spans[emitted - 1u].pa + out_spans[emitted - 1u].bytes == chunk_pa) {
                out_spans[emitted - 1u].bytes += chunk;
            } else {
                if (emitted >= max_spans) {
                    return -1;
                }
                out_spans[emitted].iova = cur_iova;
                out_spans[emitted].pa = chunk_pa;
                out_spans[emitted].bytes = chunk;
                ++emitted;
            }
            cur_off += chunk;
            cur_iova += chunk;
            rem -= chunk;
            if (in_seg_off + chunk == backing_pages[seg_idx].bytes) {
                seg_base_off += backing_pages[seg_idx].bytes;
                ++seg_idx;
            }
        }
    }

    *out_span_count = emitted;
    return (emitted > 0u) ? 0 : -1;
}

/* =========================================================================
 * 4. Synthetic Solid-Color NV12 Frame Generator & Annex-B H.264 Validator
 * ========================================================================= */

ZIZHAN_VPU_INLINE int zizhan_vpu_enc_fill_solid_nv12(volatile uint8_t *dst,
                                                     size_t alloc_bytes,
                                                     uint32_t width,
                                                     uint32_t height,
                                                     uint8_t y_val,
                                                     uint8_t u_val,
                                                     uint8_t v_val) {
    if (!dst || width < ZIZHAN_VPU_MIN_DIM || height < ZIZHAN_VPU_MIN_DIM ||
        width > ZIZHAN_VPU_MAX_WIDTH || height > ZIZHAN_VPU_MAX_HEIGHT ||
        (width & 1u) != 0u || (height & 1u) != 0u) {
        return -1;
    }
    const uint32_t needed = zizhan_vpu_enc_raw_nv12_size(width, height);
    if (needed == 0u || alloc_bytes < (size_t)needed) {
        return -1;
    }

    const uint32_t y_stride = zizhan_vpu_align_u32(width, 128u);
    const uint32_t y_scanlines = zizhan_vpu_align_u32(height, 32u);
    const uint32_t uv_stride = y_stride;
    const uint32_t uv_rows = height / 2u;

    zizhan_vpu_wc_zero(dst, needed);

    for (uint32_t r = 0u; r < height; ++r) {
        volatile uint8_t *row = dst + (size_t)r * (size_t)y_stride;
        for (uint32_t c = 0u; c < width; ++c) {
            row[c] = y_val;
        }
    }

    volatile uint8_t *chroma = dst + (size_t)y_stride * (size_t)y_scanlines;
    for (uint32_t r = 0u; r < uv_rows; ++r) {
        volatile uint8_t *row = chroma + (size_t)r * (size_t)uv_stride;
        for (uint32_t c = 0u; c < width; c += 2u) {
            row[c] = u_val;
            row[c + 1u] = v_val;
        }
    }
    zizhan_vpu_fence_seq_cst();
    return 0;
}

/* Pure-C Annex-B H.264 encoder output validator:
 *   - Enforces bounds [20, ZIZHAN_VPU_ENC_MAX_BS_BYTES], canonical 4-byte 00 00 00 01 start codes
 *     (rejecting bare 3-byte 00 00 01 start codes and trailing empty start codes without reading
 *     out of bounds), forbidden_zero_bit == 0, non-empty RBSP per NAL, and ordered presence of
 *     SPS(7) -> PPS(8) -> IDR(5) NAL units. */
ZIZHAN_VPU_INLINE int zizhan_vpu_h264_enc_bitstream_valid(const uint8_t *bs, size_t len) {
    if (!bs || len < 20u || len > ZIZHAN_VPU_ENC_MAX_BS_BYTES) {
        return 0;
    }
    if (bs[0] != 0x00u || bs[1] != 0x00u || bs[2] != 0x00u || bs[3] != 0x01u) {
        return 0;
    }

    uint32_t seen_mask = 0u;
    size_t i = 0u;
    while (i < len) {
        if (i + 4u >= len) {
            return 0; /* trailing truncated / empty start code */
        }
        if (bs[i] != 0x00u || bs[i + 1u] != 0x00u ||
            bs[i + 2u] != 0x00u || bs[i + 3u] != 0x01u) {
            return 0;
        }
        const uint8_t nal_hdr = bs[i + 4u];
        if ((nal_hdr & 0x80u) != 0u) {
            return 0; /* forbidden_zero_bit must be 0 */
        }
        const uint8_t nal_ref = (uint8_t)((nal_hdr >> 5) & 0x3u);
        const uint8_t nal_type = (uint8_t)(nal_hdr & 0x1fu);
        if (nal_type == 0u) {
            return 0;
        }

        size_t next = i + 5u;
        int found_next = 0;
        while (next + 2u < len) {
            if (next + 3u < len &&
                bs[next] == 0x00u && bs[next + 1u] == 0x00u &&
                bs[next + 2u] == 0x00u && bs[next + 3u] == 0x01u) {
                found_next = 1;
                break;
            }
            if (bs[next] == 0x00u && bs[next + 1u] == 0x00u && bs[next + 2u] == 0x01u) {
                return 0; /* reject non-canonical 3-byte start codes */
            }
            ++next;
        }

        const size_t nal_end = found_next ? next : len;
        if (nal_end <= i + 5u) {
            return 0; /* empty RBSP payload */
        }
        const size_t rbsp_bytes = nal_end - (i + 5u);

        if (nal_type == 7u) {
            const uint8_t profile_idc = bs[i + 5u];
            if (nal_ref == 0u || rbsp_bytes < 4u ||
                (profile_idc != 66u && profile_idc != 77u && profile_idc != 100u)) {
                return 0;
            }
            seen_mask |= 1u;
        } else if (nal_type == 8u) {
            if ((seen_mask & 1u) == 0u || nal_ref == 0u || rbsp_bytes < 1u) {
                return 0;
            }
            seen_mask |= 2u;
        } else if (nal_type == 5u) {
            if ((seen_mask & 3u) != 3u || nal_ref == 0u || rbsp_bytes < 4u) {
                return 0;
            }
            seen_mask |= 4u;
        }

        i = nal_end;
    }

    return ((seen_mask & 7u) == 7u) ? 1 : 0;
}

/* =========================================================================
 * 5. 8-Step HFI Gen2 Encode Session State Machine & 3-Pass Response Parser
 * ========================================================================= */

enum ZizhanVpuEncodeErr {
    ZIZHAN_VPU_ENC_OK = 0,
    ZIZHAN_VPU_ENC_ERR_ARG = -1,
    ZIZHAN_VPU_ENC_ERR_LAYOUT = -2,
    ZIZHAN_VPU_ENC_ERR_ORDER = -3,
    ZIZHAN_VPU_ENC_ERR_CMD_WRITE = -4,
    ZIZHAN_VPU_ENC_ERR_HFI_PROTO = -5,
    ZIZHAN_VPU_ENC_ERR_SYS_ERR = -6,
    ZIZHAN_VPU_ENC_ERR_SESSION_ERR = -7,
    ZIZHAN_VPU_ENC_ERR_TIMEOUT = -8,
    ZIZHAN_VPU_ENC_ERR_FRAME_CORRUPT = -9,
    ZIZHAN_VPU_ENC_ERR_BUF_BOUNDS = -10,
    ZIZHAN_VPU_ENC_ERR_BITSTREAM_OUT = -11,
    ZIZHAN_VPU_ENC_ERR_CLOSE = -12,
    ZIZHAN_VPU_ENC_ERR_LOOPBACK_DEC = -13,
    ZIZHAN_VPU_ENC_ERR_ARP_SECURE = -14
};

enum ZizhanVpuEncodeStage {
    ZIZHAN_VPU_ENC_STAGE_NONE = 0,
    ZIZHAN_VPU_ENC_STAGE_E1_OPEN = 1,
    ZIZHAN_VPU_ENC_STAGE_E2_RAW_ARP = 2,
    ZIZHAN_VPU_ENC_STAGE_E3_BS_INT = 3,
    ZIZHAN_VPU_ENC_STAGE_E4_SUB_START = 4,
    ZIZHAN_VPU_ENC_STAGE_E5_QUEUE_BS = 5,
    ZIZHAN_VPU_ENC_STAGE_E6_ENCODE_FRAME = 6,
    ZIZHAN_VPU_ENC_STAGE_E7_DRAIN_VERIFY = 7,
    ZIZHAN_VPU_ENC_STAGE_E8_STOP_CLOSE = 8,
    ZIZHAN_VPU_ENC_STAGE_DONE = 9
};

/* Heap-resident encoder session state (NEVER allocate on a 16 KiB kernel stack). */
typedef struct {
    uint32_t codec;
    uint32_t stage;
    int result_code;
    int close_rc;

    uint32_t session_id;
    uint32_t width;
    uint32_t height;
    uint32_t fps;
    uint32_t gop_frames;
    uint32_t b_frames;
    uint32_t bitrate_bps;
    uint32_t peak_bitrate_bps;
    uint32_t rc_type;
    uint32_t work_mode;
    uint32_t profile;
    uint32_t level;
    uint32_t tier;

    int session_opened;
    int open_acked;
    int arp_send_attempted; /* HFI_CMD_BUFFER(ARP) handed to the queue writer (maybe partially) */
    int arp_queued;         /* stays 1 through CLOSE: ARP is never HFI-released (waipio/iris) */
    int internals_queued;
    int subscribe_bs_acked;
    int start_bitstream_acked;
    int start_raw_acked;
    int bitstream_started;
    int raw_started;
    uint32_t queued_bs_count;
    uint32_t frames_in_flight;

    int drain_sent;
    int drain_acked;
    int drain_last_seen;
    int ebd_count;
    int fbd_received;
    int arp_release_acked;
    int release_done_count;
    int stop_raw_acked;
    int stop_bitstream_acked;
    int session_closed;

    int sys_error;
    int session_error;
    uint32_t hfi_error_code;
    uint32_t fail_stage;
    uint32_t first_error_pkt_type;
    uint32_t first_error_code;
    uint32_t first_err_buf_type;
    uint32_t first_err_buf_flags;
    uint32_t rx_pkt_count;
    uint32_t last_rx_pkt_type;
    int data_corrupt;
    int buffer_overflow;
    int no_output;

    uint32_t picture_type;
    uint32_t out_slot;
    uint32_t out_data_offset;
    uint32_t out_data_size;
    uint32_t out_flags;
    uint64_t out_timestamp;

    uint32_t clean_input_calls;
    uint32_t inv_output_calls;

    uint8_t cmd_buf[256];
    uint8_t msg_buf[ZIZHAN_IRIS_CORE_PKT_SIZE];
    uint8_t encoded_bs[ZIZHAN_VPU_ENC_MAX_BS_BYTES];
} ZizhanVpuEncodeState;

typedef struct {
    uint32_t codec;
    uint32_t session_id;
    const ZizhanVpuEncodeLayout *layout;
    volatile uint8_t *encode_backing_va;
    uint32_t encode_backing_bytes;
    uint32_t uc_iova;
    uint32_t uc_bytes;

    uint32_t width;
    uint32_t height;
    uint32_t fps;
    uint32_t gop_frames;
    uint32_t b_frames;
    uint32_t bitrate_bps;
    uint32_t peak_bitrate_bps;
    uint32_t rc_type;
    uint32_t work_mode;
    uint32_t profile;
    uint32_t level;
    uint32_t tier;
    uint32_t color_info;
    int request_sync_frame;

    /* Phase 5A: 1 only when ZizhanVpuSecArp reports tables {HLOS RW, 0xb R} + ARP {0xb RW} assigned
     * and the SID 0x2184 context bank installed; the ARP is otherwise never queued. */
    int arp_secure_ready;

    uint8_t src_y;
    uint8_t src_u;
    uint8_t src_v;

    uint32_t cmd_poll_limit;
    uint32_t frame_poll_limit;
    uint32_t close_poll_limit;

    ZizhanVpuMmioOps vidc_io;
    void (*poll_pause_us)(void *context, uint32_t us);
    void *pause_context;

    /* Asymmetric DMA cache maintenance hooks:
     *   - clean_input_poc: executes 'dc cvac' + 'dsb sy' before PORT_RAW DMA read;
     *   - invalidate_output_poc: executes 'dc civac' + 'dsb sy' after PORT_BITSTREAM FBD write. */
    void (*clean_input_poc)(void *context, const volatile void *va, size_t bytes);
    void (*invalidate_output_poc)(void *context, const volatile void *va, size_t bytes);
    void *cache_context;
} ZizhanVpuEncodeRequest;

ZIZHAN_VPU_INLINE void zizhan_vpu_enc_latch_error(ZizhanVpuEncodeState *st,
                                                  uint32_t pkt_type,
                                                  uint32_t err_code) {
    if (st && st->fail_stage == 0u) {
        st->fail_stage = (st->stage != 0u) ? st->stage : 1u;
        st->first_error_pkt_type = pkt_type;
        st->first_error_code = err_code;
    }
}

ZIZHAN_VPU_INLINE void zizhan_vpu_enc_latch_buf_error(ZizhanVpuEncodeState *st,
                                                      const uint8_t *pkt,
                                                      uint32_t pkt_sz) {
    if (st && st->first_err_buf_type == 0u && pkt && pkt_sz >= 96u) {
        struct zizhan_hfi_buffer b;
        zizhan_vpu_hfi_decode_buffer(pkt + 32u, &b);
        st->first_err_buf_type = b.type;
        st->first_err_buf_flags = b.flags;
    }
}

ZIZHAN_VPU_INLINE int zizhan_vpu_enc_send_pkt(volatile uint8_t *uc_va,
                                              ZizhanVpuEncodeState *st,
                                              uint32_t hdr_session_id,
                                              uint32_t *io_hdr_id,
                                              uint32_t *io_pkt_id,
                                              uint32_t type,
                                              uint32_t flags,
                                              uint32_t payload_info,
                                              uint32_t port,
                                              const void *payload,
                                              uint32_t payload_bytes) {
    if (!st) {
        return ZIZHAN_VPU_ENC_ERR_ARG;
    }
    const uint32_t n = zizhan_vpu_hfi_build_single_pkt(
        st->cmd_buf, sizeof(st->cmd_buf), hdr_session_id, io_hdr_id, io_pkt_id,
        type, flags, payload_info, port, (const uint8_t *)payload, payload_bytes);
    if (n == 0u || !zizhan_vpu_hfi_session_msg_valid(st->cmd_buf, n)) {
        return ZIZHAN_VPU_ENC_ERR_CMD_WRITE;
    }
    if (zizhan_vpu_queue_write(uc_va, st->cmd_buf, n) != 0) {
        return ZIZHAN_VPU_ENC_ERR_CMD_WRITE;
    }
    return ZIZHAN_VPU_ENC_OK;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_enc_send_u32(volatile uint8_t *uc_va,
                                              ZizhanVpuEncodeState *st,
                                              uint32_t hdr_session_id,
                                              uint32_t *io_hdr_id,
                                              uint32_t *io_pkt_id,
                                              uint32_t type,
                                              uint32_t flags,
                                              uint32_t payload_info,
                                              uint32_t port,
                                              uint32_t val) {
    uint8_t raw[4];
    zizhan_vpu_le32_put(raw, val);
    return zizhan_vpu_enc_send_pkt(uc_va, st, hdr_session_id, io_hdr_id, io_pkt_id,
                                   type, flags, payload_info, port, raw, 4u);
}

ZIZHAN_VPU_INLINE int zizhan_vpu_enc_send_u32x2(volatile uint8_t *uc_va,
                                                ZizhanVpuEncodeState *st,
                                                uint32_t *io_hdr_id,
                                                uint32_t *io_pkt_id,
                                                uint32_t type,
                                                uint32_t payload_info,
                                                uint32_t port,
                                                uint32_t v0,
                                                uint32_t v1) {
    uint8_t raw[8];
    zizhan_vpu_le32_put(raw + 0u, v0);
    zizhan_vpu_le32_put(raw + 4u, v1);
    return zizhan_vpu_enc_send_pkt(uc_va, st, st->session_id, io_hdr_id, io_pkt_id,
                                   type, ZIZHAN_HFI_HOST_FLAGS_NONE, payload_info, port, raw, 8u);
}

/* Enforces SM8475 vpu20_4v.mbn venc_c2QBuf (0x83d98..0x83ec8) & venc_c2Start (0x84888) invariants:
 *   - Internal buffers (ARP on PORT_NONE; BIN/COMV/NON_COMV/LINE/DPB on PORT_BITSTREAM; VPSS on
 *     PORT_RAW) MUST be queued BEFORE HFI_CMD_START when !release;
 *   - Data buffers (HFI_BUFFER_BITSTREAM on PORT_BITSTREAM, HFI_BUFFER_RAW on PORT_RAW) MUST ONLY
 *     be queued AFTER the respective port's HFI_CMD_START has been ACKed by firmware.
 * Note: SM8475 vpu20_4v.mbn (VPU2) derives encoder COMV sizing from num_recon and does NOT define
 * SM8550 VPU3's HFI_PROP_COMV_BUFFER_COUNT (0x03000193) in hfi_property.h / 0xf2880; never emit
 * 0x03000193 on SM8475 (verified in vpu02-h264-1130). */
ZIZHAN_VPU_INLINE int zizhan_vpu_enc_send_buffer(volatile uint8_t *uc_va,
                                                 ZizhanVpuEncodeState *st,
                                                 uint32_t *io_hdr_id,
                                                 uint32_t *io_pkt_id,
                                                 uint32_t port,
                                                 uint32_t buf_type,
                                                 uint32_t index,
                                                 uint32_t iova,
                                                 uint32_t buf_size,
                                                 uint32_t data_offset,
                                                 uint32_t data_size,
                                                 uint64_t timestamp,
                                                 int release) {
    if (!st || !st->session_opened || iova == 0u || buf_size == 0u) {
        return ZIZHAN_VPU_ENC_ERR_ARG;
    }
    if (buf_type == ZIZHAN_HFI_BUFFER_BITSTREAM) {
        if (port != ZIZHAN_HFI_PORT_BITSTREAM || release != 0 || !st->bitstream_started) {
            return ZIZHAN_VPU_ENC_ERR_ORDER;
        }
    } else if (buf_type == ZIZHAN_HFI_BUFFER_RAW) {
        if (port != ZIZHAN_HFI_PORT_RAW || release != 0 || !st->raw_started) {
            return ZIZHAN_VPU_ENC_ERR_ORDER;
        }
    } else if (buf_type == ZIZHAN_HFI_BUFFER_ARP) {
        if (port != ZIZHAN_HFI_PORT_NONE) {
            return ZIZHAN_VPU_ENC_ERR_ORDER;
        }
        /* Queued once before any START; never HFI-released (msm_vidc_destroy_buffers after CLOSE). */
        if (release != 0 || st->arp_queued || st->bitstream_started || st->raw_started ||
            !zizhan_vpu_sec_arp_iova_valid(iova, buf_size)) {
            return ZIZHAN_VPU_ENC_ERR_ORDER;
        }
    } else if (buf_type == ZIZHAN_HFI_BUFFER_BIN ||
               buf_type == ZIZHAN_HFI_BUFFER_COMV ||
               buf_type == ZIZHAN_HFI_BUFFER_NON_COMV ||
               buf_type == ZIZHAN_HFI_BUFFER_LINE ||
               buf_type == ZIZHAN_HFI_BUFFER_DPB) {
        if (port != ZIZHAN_HFI_PORT_BITSTREAM) {
            return ZIZHAN_VPU_ENC_ERR_ORDER;
        }
        if (release == 0 && st->bitstream_started) {
            return ZIZHAN_VPU_ENC_ERR_ORDER;
        }
    } else if (buf_type == ZIZHAN_HFI_BUFFER_VPSS) {
        if (port != ZIZHAN_HFI_PORT_RAW || (release == 0 && st->raw_started)) {
            return ZIZHAN_VPU_ENC_ERR_ORDER;
        }
    } else {
        return ZIZHAN_VPU_ENC_ERR_ARG;
    }

    struct zizhan_hfi_buffer b;
    zizhan_vpu_mem_zero_local(&b, sizeof(b));
    b.type = buf_type;
    b.index = index;
    b.base_address = (uint64_t)iova;
    b.buffer_size = buf_size;
    b.data_offset = data_offset;
    b.data_size = data_size;
    b.timestamp = timestamp;
    /* waipio hfi_command.h has no 0x200 buffer flag; the device-verified decoder tolerates it on
     * venus_ns/pixel buffers, but the secure non-pixel ARP carries none (get_hfi_buffer()). */
    b.flags = ((buf_type == ZIZHAN_HFI_BUFFER_ARP) ? 0u : ZIZHAN_HFI_BUF_HOST_FLAGS_CB_NON_SECURE) |
              (release ? ZIZHAN_HFI_BUF_HOST_FLAG_RELEASE : 0u);

    uint8_t raw[64];
    zizhan_vpu_hfi_encode_buffer(raw, &b);
    const uint32_t flags = release
                               ? (ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                                  ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED)
                               : ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED;
    return zizhan_vpu_enc_send_pkt(uc_va, st, st->session_id, io_hdr_id, io_pkt_id,
                                   ZIZHAN_HFI_CMD_BUFFER, flags, ZIZHAN_HFI_PAYLOAD_STRUCTURE,
                                   port, raw, 64u);
}

/* Enforces SM8475 vpu20_4v.mbn venc_c2Drain (0x856a0) invariant:
 * HFI_CMD_DRAIN for encoder sessions MUST target ZIZHAN_HFI_PORT_RAW (2) — NEVER PORT_BITSTREAM (1)! */
ZIZHAN_VPU_INLINE int zizhan_vpu_enc_send_drain(volatile uint8_t *uc_va,
                                                ZizhanVpuEncodeState *st,
                                                uint32_t *io_hdr_id,
                                                uint32_t *io_pkt_id,
                                                uint32_t port) {
    if (!st || !st->session_opened) {
        return ZIZHAN_VPU_ENC_ERR_ARG;
    }
    if (port != ZIZHAN_HFI_PORT_RAW || !st->raw_started) {
        return ZIZHAN_VPU_ENC_ERR_ORDER;
    }
    return zizhan_vpu_enc_send_pkt(
        uc_va, st, st->session_id, io_hdr_id, io_pkt_id,
        ZIZHAN_HFI_CMD_DRAIN,
        ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
            ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
            ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
        ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u);
}

ZIZHAN_VPU_INLINE int zizhan_vpu_enc_subscribe_u32_list(volatile uint8_t *uc_va,
                                                        ZizhanVpuEncodeState *st,
                                                        uint32_t *io_hdr_id,
                                                        uint32_t *io_pkt_id,
                                                        uint32_t port,
                                                        uint32_t mode,
                                                        const uint32_t *props,
                                                        uint32_t prop_count) {
    if (!st || !props || prop_count == 0u || prop_count > 16u) {
        return ZIZHAN_VPU_ENC_ERR_ARG;
    }
    uint8_t raw[4u * 17u];
    zizhan_vpu_le32_put(raw, mode);
    for (uint32_t i = 0u; i < prop_count; ++i) {
        zizhan_vpu_le32_put(raw + 4u * (i + 1u), props[i]);
    }
    /* SM8475 vpu20_4v.mbn venc_c2SetSubscribeMode (0x08ca28..0x08ccc3) sets [ctx+0x538] for
     * HFI_PROP_PICTURE_TYPE and returns 0 at 0x08cc89 without emitting an MSG_Q ACK packet
     * (only sending 0x1ab0c error response on failure); omit RESPONSE_REQUIRED per iris_hfi_gen2. */
    return zizhan_vpu_enc_send_pkt(
        uc_va, st, st->session_id, io_hdr_id, io_pkt_id,
        ZIZHAN_HFI_CMD_SUBSCRIBE_MODE,
        ZIZHAN_HFI_HOST_FLAGS_NONE,
        ZIZHAN_HFI_PAYLOAD_U32_ARRAY, port, raw, (prop_count + 1u) * 4u);
}

/* 3-pass HFI Gen2 encoder response parser (aligned with vpu20_4v.mbn venc_c2FillBufferDone @
 * 0x840d8 & ZizhanVpuMultiPlan.h VPU-04 3-pass ordering):
 *   Pass 0: SYSTEM_ERROR (0x050000xx / FW_FLAGS_SYSTEM_ERROR) on any session_id
 *   Pass 1: SESSION_ERROR (explicit 0x040000xx first, then FW_FLAGS_SESSION_ERROR)
 *   Pass 2: INFORMATION (0x060000xx) + PROPERTY (0x030000xx, WITHOUT filtering FW_FLAGS_INFORMATION
 *           so companion HFI_PROP_PICTURE_TYPE appended after FBD in the same message is latched first)
 *   Pass 3: COMMAND responses & buffer EBD/FBD notifications (0x010000xx) */
ZIZHAN_VPU_INLINE int zizhan_vpu_enc_parse_response(const uint8_t *msg,
                                                    uint32_t msg_len,
                                                    const ZizhanVpuEncodeLayout *ly,
                                                    ZizhanVpuEncodeState *st) {
    if (!ly || !st || !zizhan_vpu_hfi_session_msg_valid(msg, msg_len)) {
        if (st) {
            zizhan_vpu_enc_latch_error(
                st, st->last_rx_pkt_type, (uint32_t)(-ZIZHAN_VPU_ENC_ERR_HFI_PROTO));
        }
        return ZIZHAN_VPU_ENC_ERR_HFI_PROTO;
    }
    const uint32_t msg_sz = zizhan_vpu_le32_get(msg + 0x00u);
    const uint32_t hdr_sid = zizhan_vpu_le32_get(msg + 0x04u);
    const uint32_t num_pkts = zizhan_vpu_le32_get(msg + 0x1cu);

    /* Pass 0: count packets & check system-level errors across any session_id */
    uint32_t off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        const uint32_t pkt_flags = zizhan_vpu_le32_get(p + 0x08u);
        st->rx_pkt_count++;
        st->last_rx_pkt_type = pkt_type;
        if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SYSTEM_ERROR) != 0u ||
            (pkt_type > ZIZHAN_HFI_SYSTEM_ERROR_BEGIN &&
             pkt_type < ZIZHAN_HFI_SYSTEM_ERROR_END)) {
            st->sys_error = 1;
            st->hfi_error_code = pkt_type;
            zizhan_vpu_enc_latch_error(st, pkt_type, pkt_type);
            return ZIZHAN_VPU_ENC_ERR_SYS_ERR;
        }
        off += pkt_sz;
    }

    if (hdr_sid != st->session_id && hdr_sid != 0u) {
        zizhan_vpu_enc_latch_error(
            st, st->last_rx_pkt_type, (uint32_t)(-ZIZHAN_VPU_ENC_ERR_HFI_PROTO));
        return ZIZHAN_VPU_ENC_ERR_HFI_PROTO;
    }

    /* Pass 1a: explicit 0x040000xx SESSION_ERROR packets */
    off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        if (pkt_type > ZIZHAN_HFI_SESSION_ERROR_BEGIN &&
            pkt_type < ZIZHAN_HFI_SESSION_ERROR_END) {
            uint32_t offending_pkt = pkt_type;
            uint32_t scan_off = 32u;
            for (uint32_t j = 0u; j < num_pkts && scan_off < msg_sz; ++j) {
                const uint8_t *sp = msg + scan_off;
                const uint32_t s_sz = zizhan_vpu_le32_get(sp + 0x00u);
                const uint32_t s_type = zizhan_vpu_le32_get(sp + 0x04u);
                const uint32_t s_flags = zizhan_vpu_le32_get(sp + 0x08u);
                if (s_type == ZIZHAN_HFI_CMD_BUFFER && s_sz >= 96u) {
                    zizhan_vpu_enc_latch_buf_error(st, sp, s_sz);
                }
                if ((s_flags & ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR) != 0u &&
                    !(s_type > ZIZHAN_HFI_SESSION_ERROR_BEGIN &&
                      s_type < ZIZHAN_HFI_SESSION_ERROR_END)) {
                    offending_pkt = s_type;
                    if (s_type == ZIZHAN_HFI_CMD_BUFFER) {
                        zizhan_vpu_enc_latch_buf_error(st, sp, s_sz);
                    }
                    break;
                }
                scan_off += s_sz;
            }
            st->session_error = 1;
            st->hfi_error_code = pkt_type;
            zizhan_vpu_enc_latch_error(st, offending_pkt, pkt_type);
            return ZIZHAN_VPU_ENC_ERR_SESSION_ERR;
        }
        off += pkt_sz;
    }

    /* Pass 1b: flag-marked FW_FLAGS_SESSION_ERROR packets */
    off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        const uint32_t pkt_flags = zizhan_vpu_le32_get(p + 0x08u);
        if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR) != 0u) {
            if (pkt_type == ZIZHAN_HFI_CMD_BUFFER) {
                zizhan_vpu_enc_latch_buf_error(st, p, pkt_sz);
            }
            st->session_error = 1;
            if (st->hfi_error_code == 0u) {
                st->hfi_error_code = pkt_type;
            }
            zizhan_vpu_enc_latch_error(st, pkt_type, st->hfi_error_code);
            return ZIZHAN_VPU_ENC_ERR_SESSION_ERR;
        }
        off += pkt_sz;
    }

    int msg_data_corrupt = 0;
    int msg_overflow = 0;
    uint32_t msg_pic_type = st->picture_type;
    int msg_has_pic_type = 0;

    /* Pass 2: INFORMATION + PROPERTY (do NOT filter ZIZHAN_HFI_FW_FLAGS_INFORMATION!) */
    off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        if (pkt_type > ZIZHAN_HFI_INFORMATION_BEGIN && pkt_type < ZIZHAN_HFI_INFORMATION_END) {
            if (pkt_type == ZIZHAN_HFI_INFO_DATA_CORRUPT) {
                msg_data_corrupt = 1;
                st->data_corrupt = 1;
            } else if (pkt_type == ZIZHAN_HFI_INFO_BUFFER_OVERFLOW) {
                msg_overflow = 1;
                st->buffer_overflow = 1;
            } else if (pkt_type == ZIZHAN_HFI_INFO_FLAG_DRAIN_LAST) {
                st->drain_last_seen = 1;
            }
        } else if (pkt_type > ZIZHAN_HFI_PROP_BEGIN && pkt_type < ZIZHAN_HFI_PROP_END &&
                   pkt_sz >= 36u) {
            const uint32_t v0 = zizhan_vpu_le32_get(p + 32u);
            if (pkt_type == ZIZHAN_HFI_PROP_PICTURE_TYPE) {
                msg_pic_type = v0;
                msg_has_pic_type = 1;
                if (!st->fbd_received) {
                    st->picture_type = v0;
                }
            } else if (pkt_type == ZIZHAN_HFI_PROP_NO_OUTPUT) {
                st->no_output = 1;
            }
        }
        off += pkt_sz;
    }

    /* Pass 3: COMMAND responses & notifications */
    off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        const uint32_t pkt_flags = zizhan_vpu_le32_get(p + 0x08u);
        const uint32_t payload_info = zizhan_vpu_le32_get(p + 0x0cu);
        const uint32_t pkt_port = zizhan_vpu_le32_get(p + 0x10u);

        if (pkt_type == ZIZHAN_HFI_CMD_OPEN) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                st->session_error = 1;
                st->hfi_error_code = pkt_type;
                zizhan_vpu_enc_latch_error(st, pkt_type, pkt_type);
                return ZIZHAN_VPU_ENC_ERR_SESSION_ERR;
            }
            st->open_acked = 1;
        } else if (pkt_type == ZIZHAN_HFI_CMD_SUBSCRIBE_MODE) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                st->session_error = 1;
                st->hfi_error_code = pkt_type;
                zizhan_vpu_enc_latch_error(st, pkt_type, pkt_type);
                return ZIZHAN_VPU_ENC_ERR_SESSION_ERR;
            }
            if (pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                st->subscribe_bs_acked = 1;
            }
        } else if (pkt_type == ZIZHAN_HFI_CMD_START) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                st->session_error = 1;
                st->hfi_error_code = pkt_type;
                zizhan_vpu_enc_latch_error(st, pkt_type, pkt_type);
                return ZIZHAN_VPU_ENC_ERR_SESSION_ERR;
            }
            if (pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                st->start_bitstream_acked = 1;
            } else if (pkt_port == ZIZHAN_HFI_PORT_RAW) {
                st->start_raw_acked = 1;
            }
        } else if (pkt_type == ZIZHAN_HFI_CMD_DRAIN) {
            /* venc_c2EmptyBufferDone (0x0840b0..0x0840c1 'Send DRAIN Done') writes pkt_flags = 0
             * (not FW_FLAGS_SUCCESS), while venc_c2Drain (0x08574b) sets FW_FLAGS_SESSION_ERROR
             * on failure (already rejected in Pass 1b); match HFI_CMD_STOP port check below. */
            if (pkt_port != ZIZHAN_HFI_PORT_RAW) {
                st->session_error = 1;
                st->hfi_error_code = pkt_type;
                zizhan_vpu_enc_latch_error(st, pkt_type, pkt_type);
                return ZIZHAN_VPU_ENC_ERR_SESSION_ERR;
            }
            st->drain_acked = 1;
        } else if (pkt_type == ZIZHAN_HFI_CMD_STOP) {
            if (pkt_port == ZIZHAN_HFI_PORT_RAW) {
                st->stop_raw_acked = 1;
            } else if (pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                st->stop_bitstream_acked = 1;
            }
        } else if (pkt_type == ZIZHAN_HFI_CMD_CLOSE) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                st->session_error = 1;
                st->hfi_error_code = pkt_type;
                zizhan_vpu_enc_latch_error(st, pkt_type, pkt_type);
                return ZIZHAN_VPU_ENC_ERR_CLOSE;
            }
            st->session_closed = 1;
        } else if (pkt_type == ZIZHAN_HFI_CMD_BUFFER &&
                   payload_info == ZIZHAN_HFI_PAYLOAD_NONE && pkt_sz == 32u) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                st->session_error = 1;
                st->hfi_error_code = pkt_type;
                zizhan_vpu_enc_latch_error(st, pkt_type, pkt_type);
                return ZIZHAN_VPU_ENC_ERR_SESSION_ERR;
            }
            st->arp_release_acked = 1;
        } else if (pkt_type == ZIZHAN_HFI_CMD_BUFFER &&
                   payload_info == ZIZHAN_HFI_PAYLOAD_STRUCTURE && pkt_sz >= 96u) {
            struct zizhan_hfi_buffer b;
            zizhan_vpu_hfi_decode_buffer(p + 32u, &b);

            if ((b.flags & ZIZHAN_HFI_BUF_FW_FLAG_RELEASE_DONE) != 0u) {
                st->release_done_count++;
                if (b.type == ZIZHAN_HFI_BUFFER_ARP && pkt_port == ZIZHAN_HFI_PORT_NONE) {
                    st->arp_release_acked = 1;
                }
            } else if (b.type == ZIZHAN_HFI_BUFFER_RAW && pkt_port == ZIZHAN_HFI_PORT_RAW) {
                if (b.index >= ZIZHAN_VPU_ENC_RAW_SLOTS ||
                    b.base_address != (uint64_t)ly->raw[b.index].iova) {
                    zizhan_vpu_enc_latch_error(
                        st, pkt_type, (uint32_t)(-ZIZHAN_VPU_ENC_ERR_BUF_BOUNDS));
                    return ZIZHAN_VPU_ENC_ERR_BUF_BOUNDS;
                }
                st->ebd_count++;
                if (st->frames_in_flight > 0u) {
                    st->frames_in_flight--;
                }
            } else if (b.type == ZIZHAN_HFI_BUFFER_BITSTREAM &&
                       pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                if (b.index >= st->queued_bs_count ||
                    b.index >= ZIZHAN_VPU_ENC_BS_SLOTS ||
                    b.base_address != (uint64_t)ly->bitstream[b.index].iova) {
                    zizhan_vpu_enc_latch_error(
                        st, pkt_type, (uint32_t)(-ZIZHAN_VPU_ENC_ERR_BUF_BOUNDS));
                    return ZIZHAN_VPU_ENC_ERR_BUF_BOUNDS;
                }
                const uint32_t cap = ly->bitstream[b.index].alloc_bytes;
                if (b.data_offset > cap || b.data_size > cap - b.data_offset) {
                    zizhan_vpu_enc_latch_error(
                        st, pkt_type, (uint32_t)(-ZIZHAN_VPU_ENC_ERR_BUF_BOUNDS));
                    return ZIZHAN_VPU_ENC_ERR_BUF_BOUNDS;
                }
                if ((b.flags & ZIZHAN_HFI_BUF_FW_FLAG_LAST) != 0u) {
                    st->drain_last_seen = 1;
                }
                if (b.data_size > 0u) {
                    if (msg_data_corrupt || msg_overflow) {
                        zizhan_vpu_enc_latch_error(
                            st, pkt_type, (uint32_t)(-ZIZHAN_VPU_ENC_ERR_FRAME_CORRUPT));
                        return ZIZHAN_VPU_ENC_ERR_FRAME_CORRUPT;
                    }
                    if (!st->fbd_received) {
                        st->fbd_received = 1;
                        st->out_slot = b.index;
                        st->out_data_offset = b.data_offset;
                        st->out_data_size = b.data_size;
                        st->out_flags = b.flags;
                        st->out_timestamp = b.timestamp;
                        if (msg_has_pic_type) {
                            st->picture_type = msg_pic_type;
                        }
                    }
                } else if ((b.flags & ZIZHAN_HFI_BUF_FW_FLAG_LAST) == 0u &&
                           !st->drain_last_seen && !st->fbd_received) {
                    zizhan_vpu_enc_latch_error(
                        st, pkt_type, (uint32_t)(-ZIZHAN_VPU_ENC_ERR_FRAME_CORRUPT));
                    return ZIZHAN_VPU_ENC_ERR_FRAME_CORRUPT;
                }
            }
        }
        off += pkt_sz;
    }

    return ZIZHAN_VPU_ENC_OK;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_enc_poll_step(const ZizhanVpuEncodeRequest *req,
                                               volatile uint8_t *uc_va,
                                               ZizhanVpuEncodeState *st) {
    const uint32_t intr =
        req->vidc_io.read32(req->vidc_io.context, ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS);
    if (intr != 0u) {
        req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_CS_A2HSOFTINTCLR, 1u);
    }
    if ((intr & ZIZHAN_VPU_WRAPPER_INTR_A2HWD) != 0u) {
        st->sys_error = 1;
        st->hfi_error_code = ZIZHAN_HFI_SYS_ERROR_WD_TIMEOUT;
        zizhan_vpu_enc_latch_error(st, 0u, ZIZHAN_HFI_SYS_ERROR_WD_TIMEOUT);
        return ZIZHAN_VPU_ENC_ERR_SYS_ERR;
    }
    for (uint32_t drain = 0u; drain < 16u; ++drain) {
        const int msg_len =
            zizhan_vpu_queue_read(uc_va, ZIZHAN_IRIS_MSG_Q, st->msg_buf, sizeof(st->msg_buf));
        if (msg_len == 0) {
            break;
        }
        if (msg_len < 0) {
            zizhan_vpu_enc_latch_error(
                st, st->last_rx_pkt_type, (uint32_t)(-ZIZHAN_VPU_ENC_ERR_HFI_PROTO));
            return ZIZHAN_VPU_ENC_ERR_HFI_PROTO;
        }
        const int pr = zizhan_vpu_enc_parse_response(
            st->msg_buf, (uint32_t)msg_len, req->layout, st);
        if (pr != ZIZHAN_VPU_ENC_OK) {
            return pr;
        }
    }
    return ZIZHAN_VPU_ENC_OK;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_enc_wait_ack(const ZizhanVpuEncodeRequest *req,
                                              volatile uint8_t *uc_va,
                                              ZizhanVpuEncodeState *st,
                                              const int *acked_flag,
                                              uint32_t expected_pkt_type,
                                              uint32_t poll_limit) {
    for (uint32_t poll = 0u; poll < poll_limit; ++poll) {
        const int pr = zizhan_vpu_enc_poll_step(req, uc_va, st);
        if (pr != ZIZHAN_VPU_ENC_OK) {
            return pr;
        }
        if (*acked_flag != 0) {
            return ZIZHAN_VPU_ENC_OK;
        }
        req->poll_pause_us(req->pause_context, 5000u);
    }
    zizhan_vpu_enc_latch_error(
        st, expected_pkt_type, (uint32_t)(-ZIZHAN_VPU_ENC_ERR_TIMEOUT));
    return ZIZHAN_VPU_ENC_ERR_TIMEOUT;
}

/* Executes the 8-step bounded HFI Gen2 H.264/HEVC single-frame hardware encode session:
 *   Step E1: HFI_CMD_OPEN(session_id) -> PORT_NONE {CODEC, STAGE, PIPE=4}
 *   Step E2: PORT_RAW {COLOR_FORMAT=NV12, RAW_RESOLUTION, CROP_OFFSETS, LINEAR_STRIDE_SCANLINE,
 *            SIGNAL_COLOR_INFO, BUFFER_HOST_MAX_COUNT=64} + HFI_BUFFER_ARP(PORT_NONE)
 *   Step E3: PORT_BITSTREAM {BITSTREAM_RESOLUTION, CROP_OFFSETS, FRAME_RATE, PROFILE, LEVEL,
 *            [TIER / CABAC_SESSION], SEQ_HEADER_MODE=4, RATE_CONTROL, TOTAL_BITRATE,
 *            [TOTAL_PEAK_BITRATE], MAX_GOP_FRAMES, MAX_B_FRAMES=0, BUFFER_HOST_MAX_COUNT=64}
 *            + internal buffers {BIN, COMV, NON_COMV, LINE, DPB} BEFORE HFI_CMD_START
 *   Step E4: SUBSCRIBE_MODE(PORT_BITSTREAM, PROPERTY={PICTURE_TYPE}) + START(BITSTREAM) + START(RAW)
 *   Step E5: Pre-mount 4x HFI_BUFFER_BITSTREAM on PORT_BITSTREAM AFTER START ACK
 *   Step E6: Synthesize 128x128 solid NV12 -> clean_input_poc (dc cvac + dsb sy) -> queue PORT_RAW
 *   Step E7: HFI_CMD_DRAIN(PORT_RAW=2) -> wait EBD + FBD + DRAIN ACK -> invalidate_output_poc
 *            (dc civac + dsb sy) -> validate 32 <= bs_bytes <= 65536 & Annex-B SPS+PPS+IDR
 *   Step E8: Unconditional STOP(RAW) -> STOP(BITSTREAM) -> ARP HOST_FLAG_RELEASE -> CLOSE */
ZIZHAN_VPU_INLINE int zizhan_vpu_encode_session_run(const ZizhanVpuEncodeRequest *req,
                                                    volatile uint8_t *uc_va,
                                                    uint32_t *io_header_id,
                                                    uint32_t *io_packet_id,
                                                    ZizhanVpuEncodeState *st) {
    if (!st) {
        return ZIZHAN_VPU_ENC_ERR_ARG;
    }
    zizhan_vpu_mem_zero_local(st, sizeof(*st));
    if (!req || !uc_va || !io_header_id || !io_packet_id ||
        !req->layout || !req->encode_backing_va ||
        !zizhan_vpu_mmio_valid(&req->vidc_io) || !req->poll_pause_us ||
        req->cmd_poll_limit == 0u || req->frame_poll_limit == 0u || req->close_poll_limit == 0u) {
        st->result_code = ZIZHAN_VPU_ENC_ERR_ARG;
        return st->result_code;
    }

    const uint32_t codec = (req->codec != 0u) ? req->codec : ZIZHAN_HFI_CODEC_ENCODE_AVC;
    if (!zizhan_vpu_enc_codec_valid(codec)) {
        st->result_code = ZIZHAN_VPU_ENC_ERR_ARG;
        return st->result_code;
    }

    const ZizhanVpuEncodeLayout *ly = req->layout;
    if (!zizhan_vpu_encode_layout_valid(ly, req->uc_iova, req->uc_bytes) ||
        ly->codec != codec ||
        req->encode_backing_bytes < ly->total_backing_bytes) {
        st->result_code = ZIZHAN_VPU_ENC_ERR_LAYOUT;
        return st->result_code;
    }

    const uint32_t width = (req->width != 0u) ? req->width : ly->width;
    const uint32_t height = (req->height != 0u) ? req->height : ly->height;
    if (width != ly->width || height != ly->height) {
        st->result_code = ZIZHAN_VPU_ENC_ERR_LAYOUT;
        return st->result_code;
    }
    /* Phase 5A: without the secure non-pixel ARP the session is never opened (zero HFI writes). */
    if (!req->arp_secure_ready) {
        st->result_code = ZIZHAN_VPU_ENC_ERR_ARP_SECURE;
        return st->result_code;
    }

    const int is_hevc = zizhan_vpu_enc_is_hevc(codec);
    const uint32_t lcu = zizhan_vpu_enc_lcu_for_codec(codec);
    const uint32_t align_w = zizhan_vpu_align_u32(width, lcu);
    const uint32_t align_h = zizhan_vpu_align_u32(height, lcu);
    const uint32_t y_stride = zizhan_vpu_align_u32(width, 128u);
    const uint32_t y_scanlines = zizhan_vpu_align_u32(height, 32u);
    const uint32_t raw_bytes = zizhan_vpu_enc_raw_nv12_size(width, height);
    if (raw_bytes == 0u || raw_bytes > ly->raw[0].alloc_bytes) {
        st->result_code = ZIZHAN_VPU_ENC_ERR_LAYOUT;
        return st->result_code;
    }

    st->codec = codec;
    st->session_id = (req->session_id != 0u) ? req->session_id : ZIZHAN_VPU_ENC_SESSION_ID;
    st->width = width;
    st->height = height;
    st->fps = (req->fps != 0u) ? req->fps : ZIZHAN_VPU_ENC_DEFAULT_FPS;
    st->gop_frames = (req->gop_frames != 0u) ? req->gop_frames : ZIZHAN_VPU_ENC_DEFAULT_GOP;
    st->b_frames = req->b_frames;
    st->bitrate_bps = (req->bitrate_bps != 0u) ? req->bitrate_bps : ZIZHAN_VPU_ENC_DEFAULT_BITRATE;
    st->rc_type = req->rc_type;
    st->peak_bitrate_bps = (req->peak_bitrate_bps != 0u)
                               ? req->peak_bitrate_bps
                               : ((st->rc_type == ZIZHAN_HFI_RC_CBR_CFR ||
                                   st->rc_type == ZIZHAN_HFI_RC_CBR_VFR)
                                      ? st->bitrate_bps
                                      : 0u);
    st->work_mode = (req->work_mode != 0u)
                        ? req->work_mode
                        : ((st->rc_type == ZIZHAN_HFI_RC_CBR_CFR ||
                            st->rc_type == ZIZHAN_HFI_RC_CBR_VFR)
                               ? ZIZHAN_HFI_STAGE_1
                               : ZIZHAN_HFI_STAGE_2);
    st->profile = is_hevc ? req->profile
                          : ((req->profile != 0u || req->codec != 0u)
                                 ? req->profile
                                 : ZIZHAN_HFI_H264_PROFILE_CONSTRAINED_BASE);
    st->level = (req->level != 0u) ? req->level : ZIZHAN_HFI_H264_LEVEL_2_0;
    st->tier = req->tier;
    const uint32_t color_info =
        (req->color_info != 0u) ? req->color_info : ZIZHAN_HFI_DEFAULT_COLOR_INFO;

    /* Zero all internal/DPB/bitstream/RAW slices and flush dirty zero lines to PoC before DMA */
    zizhan_vpu_wc_zero(req->encode_backing_va, ly->total_backing_bytes);
    if (req->invalidate_output_poc) {
        req->invalidate_output_poc(
            req->cache_context, req->encode_backing_va, ly->total_backing_bytes);
    }
    if (zizhan_vpu_enc_fill_solid_nv12(
            req->encode_backing_va + ly->raw[0].backing_offset,
            ly->raw[0].alloc_bytes,
            width, height,
            req->src_y, req->src_u, req->src_v) != 0) {
        st->result_code = ZIZHAN_VPU_ENC_ERR_ARG;
        return st->result_code;
    }

    int rc = ZIZHAN_VPU_ENC_OK;

    /* Step E1: HFI_CMD_OPEN(session_id) -> wait ACK -> PORT_NONE {CODEC, STAGE, PIPE} */
    st->stage = ZIZHAN_VPU_ENC_STAGE_E1_OPEN;
    rc = zizhan_vpu_enc_send_u32(
        uc_va, st, 0u, io_header_id, io_packet_id,
        ZIZHAN_HFI_CMD_OPEN,
        ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
        ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE, st->session_id);
    if (rc != ZIZHAN_VPU_ENC_OK) {
        goto session_teardown;
    }
    req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    rc = zizhan_vpu_enc_wait_ack(
        req, uc_va, st, &st->open_acked, ZIZHAN_HFI_CMD_OPEN, req->cmd_poll_limit);
    if (rc != ZIZHAN_VPU_ENC_OK) {
        goto session_teardown;
    }
    st->session_opened = 1;

    rc = zizhan_vpu_enc_send_u32(
        uc_va, st, st->session_id, io_header_id, io_packet_id,
        ZIZHAN_HFI_PROP_CODEC, ZIZHAN_HFI_HOST_FLAGS_NONE,
        ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_NONE, codec);
    /* waipio msm_vidc_session_set_secure_mode(): HFI_PROP_SECURE = 0 (non-secure session) on PORT_NONE,
     * sent once per session right after CODEC and before the ARP. */
    if (rc == ZIZHAN_VPU_ENC_OK) {
        rc = zizhan_vpu_enc_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_SECURE, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE, 0u);
    }
    if (rc == ZIZHAN_VPU_ENC_OK) {
        rc = zizhan_vpu_enc_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_STAGE, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE, st->work_mode);
    }
    if (rc == ZIZHAN_VPU_ENC_OK) {
        rc = zizhan_vpu_enc_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_PIPE, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE, ZIZHAN_VPU_VPP_PIPES);
    }
    if (rc != ZIZHAN_VPU_ENC_OK) {
        goto session_teardown;
    }

    /* Step E2: Configure PORT_RAW (2) mandatory & stride/color properties + queue ARP (PORT_NONE).
     * PORT_RAW uses unpadded RAW_RESOLUTION (width x height), so CROP_OFFSETS is (0u, 0u);
     * output LCU/MB alignment padding crop_rb is sent strictly on PORT_BITSTREAM (1). */
    st->stage = ZIZHAN_VPU_ENC_STAGE_E2_RAW_ARP;
    {
        const uint32_t raw_res = (width << 16) | height;
        const uint32_t y_stride_scan = (y_stride << 16) | y_scanlines;
        const uint32_t uv_stride_scan = (y_stride << 16) | (y_scanlines / 2u);

        rc = zizhan_vpu_enc_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_COLOR_FORMAT, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW, ZIZHAN_HFI_COLOR_FMT_NV12);
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_RAW_RESOLUTION, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_32_PACKED, ZIZHAN_HFI_PORT_RAW, raw_res);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32x2(
                uc_va, st, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_CROP_OFFSETS, ZIZHAN_HFI_PAYLOAD_64_PACKED,
                ZIZHAN_HFI_PORT_RAW, 0u, 0u);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32x2(
                uc_va, st, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_LINEAR_STRIDE_SCANLINE, ZIZHAN_HFI_PAYLOAD_64_PACKED,
                ZIZHAN_HFI_PORT_RAW, y_stride_scan, uv_stride_scan);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_32_PACKED, ZIZHAN_HFI_PORT_RAW, color_info);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_BUFFER_HOST_MAX_COUNT, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW,
                ZIZHAN_HFI_DEFAULT_HOST_MAX_BUF_COUNT);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            /* Secure non-pixel ARP: IOVA 0x01000000 via SID 0x2184, pages owned by VMID 0xb. */
            st->arp_send_attempted = 1;
            rc = zizhan_vpu_enc_send_buffer(
                uc_va, st, io_header_id, io_packet_id,
                ZIZHAN_HFI_PORT_NONE, ZIZHAN_HFI_BUFFER_ARP,
                0u, ly->arp.iova, ly->arp.raw_bytes, 0u, 0u, 0ULL, 0);
            if (rc == ZIZHAN_VPU_ENC_OK) {
                st->arp_queued = 1;
            }
        }
    }
    if (rc != ZIZHAN_VPU_ENC_OK) {
        goto session_teardown;
    }

    /* Step E3: Configure PORT_BITSTREAM (1) properties + queue internal buffers BEFORE START */
    st->stage = ZIZHAN_VPU_ENC_STAGE_E3_BS_INT;
    {
        const uint32_t bs_res = (align_w << 16) | align_h;
        const uint32_t crop_rb = ((align_w - width) << 16) | (align_h - height);
        const uint32_t fps_q16 = st->fps << 16;
        const uint32_t cabac =
            (st->profile == ZIZHAN_HFI_H264_PROFILE_BASELINE ||
             st->profile == ZIZHAN_HFI_H264_PROFILE_CONSTRAINED_BASE)
                ? 0u
                : 1u;

        rc = zizhan_vpu_enc_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_32_PACKED, ZIZHAN_HFI_PORT_BITSTREAM, bs_res);
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32x2(
                uc_va, st, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_CROP_OFFSETS, ZIZHAN_HFI_PAYLOAD_64_PACKED,
                ZIZHAN_HFI_PORT_BITSTREAM, 0u, crop_rb);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_FRAME_RATE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_Q16, ZIZHAN_HFI_PORT_BITSTREAM, fps_q16);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_PROFILE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, st->profile);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_LEVEL, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, st->level);
        }
        if (is_hevc && rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_TIER, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, st->tier);
        }
        if (!is_hevc && rc == ZIZHAN_VPU_ENC_OK) {
            /* Verified against SM8475 msm_vidc_waipio.c:973 (msm_vidc_set_u32) & mainline
             * iris_ctrls.c:875 (iris_set_entropy_mode_gen2): HFI_PROP_CABAC_SESSION uses
             * HFI_PAYLOAD_U32 (0x1), NOT HFI_PAYLOAD_U32_ENUM. */
            rc = zizhan_vpu_enc_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_CABAC_SESSION, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, cabac);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_SEQ_HEADER_MODE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM,
                ZIZHAN_HFI_SEQ_HEADER_PREFIX_WITH_SYNC_FRAME);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_RATE_CONTROL, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, st->rc_type);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_TOTAL_BITRATE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, st->bitrate_bps);
        }
        if (st->peak_bitrate_bps != 0u && rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_TOTAL_PEAK_BITRATE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, st->peak_bitrate_bps);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_MAX_GOP_FRAMES, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, st->gop_frames);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_MAX_B_FRAMES, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, st->b_frames);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_BUFFER_HOST_MAX_COUNT, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM,
                ZIZHAN_HFI_DEFAULT_HOST_MAX_BUF_COUNT);
        }

        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_buffer(
                uc_va, st, io_header_id, io_packet_id,
                ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_BIN,
                0u, ly->bin.iova, ly->bin.raw_bytes, 0u, 0u, 0ULL, 0);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_buffer(
                uc_va, st, io_header_id, io_packet_id,
                ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_COMV,
                0u, ly->comv.iova, ly->comv.raw_bytes, 0u, 0u, 0ULL, 0);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_buffer(
                uc_va, st, io_header_id, io_packet_id,
                ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_NON_COMV,
                0u, ly->non_comv.iova, ly->non_comv.raw_bytes, 0u, 0u, 0ULL, 0);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_buffer(
                uc_va, st, io_header_id, io_packet_id,
                ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_LINE,
                0u, ly->line.iova, ly->line.raw_bytes, 0u, 0u, 0ULL, 0);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            rc = zizhan_vpu_enc_send_buffer(
                uc_va, st, io_header_id, io_packet_id,
                ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_DPB,
                0u, ly->dpb.iova, ly->dpb.raw_bytes, 0u, 0u, 0ULL, 0);
        }
        if (rc == ZIZHAN_VPU_ENC_OK) {
            st->internals_queued = 1;
        }
    }
    if (rc != ZIZHAN_VPU_ENC_OK) {
        goto session_teardown;
    }

    /* Step E4: Subscribe HFI_PROP_PICTURE_TYPE on PORT_BITSTREAM (no MSG_Q ACK emitted by
     * venc_c2SetSubscribeMode@0x08ca28), batch immediately with START(BITSTREAM), then START(RAW) */
    st->stage = ZIZHAN_VPU_ENC_STAGE_E4_SUB_START;
    {
        const uint32_t out_sub_props[1] = {ZIZHAN_HFI_PROP_PICTURE_TYPE};
        rc = zizhan_vpu_enc_subscribe_u32_list(
            uc_va, st, io_header_id, io_packet_id,
            ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_MODE_PROPERTY, out_sub_props, 1u);
        if (rc != ZIZHAN_VPU_ENC_OK) {
            goto session_teardown;
        }

        rc = zizhan_vpu_enc_send_pkt(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_CMD_START,
            ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
            ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u);
        if (rc != ZIZHAN_VPU_ENC_OK) {
            goto session_teardown;
        }
        req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
        rc = zizhan_vpu_enc_wait_ack(
            req, uc_va, st, &st->start_bitstream_acked,
            ZIZHAN_HFI_CMD_START, req->cmd_poll_limit);
        if (rc != ZIZHAN_VPU_ENC_OK) {
            goto session_teardown;
        }
        st->bitstream_started = 1;

        rc = zizhan_vpu_enc_send_pkt(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_CMD_START,
            ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
            ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u);
        if (rc != ZIZHAN_VPU_ENC_OK) {
            goto session_teardown;
        }
        req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
        rc = zizhan_vpu_enc_wait_ack(
            req, uc_va, st, &st->start_raw_acked,
            ZIZHAN_HFI_CMD_START, req->cmd_poll_limit);
        if (rc != ZIZHAN_VPU_ENC_OK) {
            goto session_teardown;
        }
        st->raw_started = 1;
    }

    /* Step E5: Pre-mount 4x output bitstream buffers on PORT_BITSTREAM AFTER START(BITSTREAM) */
    st->stage = ZIZHAN_VPU_ENC_STAGE_E5_QUEUE_BS;
    for (uint32_t i = 0u; i < ZIZHAN_VPU_ENC_BS_SLOTS; ++i) {
        rc = zizhan_vpu_enc_send_buffer(
            uc_va, st, io_header_id, io_packet_id,
            ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_BITSTREAM,
            i, ly->bitstream[i].iova, ly->bitstream[i].alloc_bytes, 0u, 0u, 0ULL, 0);
        if (rc != ZIZHAN_VPU_ENC_OK) {
            goto session_teardown;
        }
        st->queued_bs_count = i + 1u;
    }
    req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);

    /* Step E6: Clean input NV12 to PoC (dc cvac + dsb sy) & queue PORT_RAW frame */
    st->stage = ZIZHAN_VPU_ENC_STAGE_E6_ENCODE_FRAME;
    if (req->request_sync_frame != 0) {
        rc = zizhan_vpu_enc_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_REQUEST_SYNC_FRAME, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW,
            ZIZHAN_HFI_SYNC_FRAME_REQUEST_WITH_PREFIX_SEQ_HDR);
        if (rc != ZIZHAN_VPU_ENC_OK) {
            goto session_teardown;
        }
    }
    if (req->clean_input_poc) {
        req->clean_input_poc(
            req->cache_context,
            req->encode_backing_va + ly->raw[0].backing_offset,
            raw_bytes);
        st->clean_input_calls++;
    }
    rc = zizhan_vpu_enc_send_buffer(
        uc_va, st, io_header_id, io_packet_id,
        ZIZHAN_HFI_PORT_RAW, ZIZHAN_HFI_BUFFER_RAW,
        0u, ly->raw[0].iova, raw_bytes, 0u, raw_bytes, 1000ULL, 0);
    if (rc != ZIZHAN_VPU_ENC_OK) {
        goto session_teardown;
    }
    st->frames_in_flight = 1u;

    /* Step E7: Issue HFI_CMD_DRAIN strictly on PORT_RAW (2), wait for EBD + FBD + DRAIN ACK,
     * invalidate output bitstream slot (dc civac + dsb sy), and validate Annex-B IDR stream. */
    st->stage = ZIZHAN_VPU_ENC_STAGE_E7_DRAIN_VERIFY;
    rc = zizhan_vpu_enc_send_drain(uc_va, st, io_header_id, io_packet_id, ZIZHAN_HFI_PORT_RAW);
    if (rc != ZIZHAN_VPU_ENC_OK) {
        goto session_teardown;
    }
    st->drain_sent = 1;
    req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);

    for (uint32_t poll = 0u; poll < req->frame_poll_limit; ++poll) {
        rc = zizhan_vpu_enc_poll_step(req, uc_va, st);
        if (rc != ZIZHAN_VPU_ENC_OK) {
            goto session_teardown;
        }
        if (st->ebd_count >= 1 && st->fbd_received != 0 && st->drain_acked != 0) {
            break;
        }
        req->poll_pause_us(req->pause_context, 5000u);
    }
    if (st->ebd_count < 1 || !st->fbd_received || !st->drain_acked) {
        rc = ZIZHAN_VPU_ENC_ERR_TIMEOUT;
        goto session_teardown;
    }

    {
        const volatile uint8_t *slot_va =
            req->encode_backing_va +
            ly->bitstream[st->out_slot].backing_offset +
            st->out_data_offset;
        const uint32_t max_in_slot =
            ly->bitstream[st->out_slot].alloc_bytes - st->out_data_offset;
        uint32_t inv_bytes = zizhan_vpu_align_u32(st->out_data_size, 64u);
        if (inv_bytes > max_in_slot) {
            inv_bytes = max_in_slot;
        }
        if (req->invalidate_output_poc && inv_bytes > 0u) {
            req->invalidate_output_poc(req->cache_context, slot_va, inv_bytes);
            st->inv_output_calls++;
        }

        if (st->out_data_size < ZIZHAN_VPU_ENC_MIN_BS_BYTES ||
            st->out_data_size > ZIZHAN_VPU_ENC_MAX_BS_BYTES) {
            rc = ZIZHAN_VPU_ENC_ERR_BITSTREAM_OUT;
            goto session_teardown;
        }
        zizhan_vpu_wc_read(st->encoded_bs, slot_va, st->out_data_size);

        if (!is_hevc) {
            if (!zizhan_vpu_h264_enc_bitstream_valid(st->encoded_bs, st->out_data_size)) {
                rc = ZIZHAN_VPU_ENC_ERR_BITSTREAM_OUT;
                goto session_teardown;
            }
        }
        if (st->picture_type != ZIZHAN_HFI_PICTURE_IDR) {
            rc = ZIZHAN_VPU_ENC_ERR_BITSTREAM_OUT;
            goto session_teardown;
        }
    }

session_teardown:
    if (rc != ZIZHAN_VPU_ENC_OK) {
        zizhan_vpu_enc_latch_error(
            st,
            st->last_rx_pkt_type,
            (st->hfi_error_code != 0u) ? st->hfi_error_code : (uint32_t)(-rc));
    }

    /* Step E8: Unconditional STOP(PORT_RAW=2) -> STOP(PORT_BITSTREAM=1) -> CLOSE.
     * The ARP is NOT HFI-released (waipio msm_vidc / mainline iris keep it outside both port tables
     * until msm_vidc_destroy_buffers() after CLOSE): its SID 0x2184 mapping and VMID 0xb ownership
     * stay intact here and are only reclaimed by the probe's Step 10 secure teardown. */
    if (st->session_opened) {
        st->stage = ZIZHAN_VPU_ENC_STAGE_E8_STOP_CLOSE;
        if (st->raw_started && !st->sys_error) {
            if (zizhan_vpu_enc_send_pkt(
                    uc_va, st, st->session_id, io_header_id, io_packet_id,
                    ZIZHAN_HFI_CMD_STOP,
                    ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                        ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
                        ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
                    ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u) == ZIZHAN_VPU_ENC_OK) {
                req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
                for (uint32_t p = 0u;
                     p < req->close_poll_limit && !st->stop_raw_acked && !st->sys_error;
                     ++p) {
                    (void)zizhan_vpu_enc_poll_step(req, uc_va, st);
                    if (st->stop_raw_acked || st->sys_error) {
                        break;
                    }
                    req->poll_pause_us(req->pause_context, 5000u);
                }
            }
            st->raw_started = 0;
        }

        if (st->bitstream_started && !st->sys_error) {
            if (zizhan_vpu_enc_send_pkt(
                    uc_va, st, st->session_id, io_header_id, io_packet_id,
                    ZIZHAN_HFI_CMD_STOP,
                    ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                        ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
                        ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
                    ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM,
                    NULL, 0u) == ZIZHAN_VPU_ENC_OK) {
                req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
                for (uint32_t p = 0u;
                     p < req->close_poll_limit && !st->stop_bitstream_acked && !st->sys_error;
                     ++p) {
                    (void)zizhan_vpu_enc_poll_step(req, uc_va, st);
                    if (st->stop_bitstream_acked || st->sys_error) {
                        break;
                    }
                    req->poll_pause_us(req->pause_context, 5000u);
                }
            }
            st->bitstream_started = 0;
        }


        if (!st->sys_error) {
            if (zizhan_vpu_enc_send_pkt(
                    uc_va, st, st->session_id, io_header_id, io_packet_id,
                    ZIZHAN_HFI_CMD_CLOSE,
                    ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                        ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
                        ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
                    ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_NONE, NULL, 0u) == ZIZHAN_VPU_ENC_OK) {
                req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
                for (uint32_t p = 0u;
                     p < req->close_poll_limit && !st->session_closed && !st->sys_error;
                     ++p) {
                    const int cpr = zizhan_vpu_enc_poll_step(req, uc_va, st);
                    if (cpr == ZIZHAN_VPU_ENC_ERR_CLOSE) {
                        st->close_rc = ZIZHAN_VPU_ENC_ERR_CLOSE;
                        break;
                    }
                    if (st->session_closed || st->sys_error) {
                        break;
                    }
                    req->poll_pause_us(req->pause_context, 5000u);
                }
            } else {
                st->close_rc = ZIZHAN_VPU_ENC_ERR_CMD_WRITE;
            }
            if (!st->session_closed && st->close_rc == 0) {
                st->close_rc = ZIZHAN_VPU_ENC_ERR_CLOSE;
            }
        } else {
            st->close_rc = ZIZHAN_VPU_ENC_ERR_SYS_ERR;
        }
    }

    if (rc == ZIZHAN_VPU_ENC_OK && st->close_rc != 0) {
        rc = ZIZHAN_VPU_ENC_ERR_CLOSE;
        zizhan_vpu_enc_latch_error(
            st,
            ZIZHAN_HFI_CMD_CLOSE,
            (st->hfi_error_code != 0u) ? st->hfi_error_code : (uint32_t)(-rc));
    }
    if (rc == ZIZHAN_VPU_ENC_OK) {
        st->stage = ZIZHAN_VPU_ENC_STAGE_DONE;
    }
    st->result_code = rc;
    return rc;
}

/* =========================================================================
 * 6. Same-Boot Hardware Encode -> Hardware Decode Loopback Runner (probe=5)
 * ========================================================================= */

ZIZHAN_VPU_INLINE const char *zizhan_vpu_probe5_fail_reason(int enc_rc, int dec_rc) {
    if (enc_rc != ZIZHAN_VPU_ENC_OK) {
        switch (enc_rc) {
        case ZIZHAN_VPU_ENC_ERR_ARG:
            return "enc-bad-arg";
        case ZIZHAN_VPU_ENC_ERR_LAYOUT:
            return "enc-layout-invalid";
        case ZIZHAN_VPU_ENC_ERR_ORDER:
            return "enc-port-order";
        case ZIZHAN_VPU_ENC_ERR_CMD_WRITE:
            return "enc-cmdq-write";
        case ZIZHAN_VPU_ENC_ERR_HFI_PROTO:
            return "enc-hfi-proto";
        case ZIZHAN_VPU_ENC_ERR_SYS_ERR:
            return "enc-fw-sys-error";
        case ZIZHAN_VPU_ENC_ERR_SESSION_ERR:
            return "enc-fw-session-error";
        case ZIZHAN_VPU_ENC_ERR_TIMEOUT:
            return "enc-timeout";
        case ZIZHAN_VPU_ENC_ERR_FRAME_CORRUPT:
            return "enc-frame-corrupt";
        case ZIZHAN_VPU_ENC_ERR_BUF_BOUNDS:
            return "enc-buf-bounds";
        case ZIZHAN_VPU_ENC_ERR_BITSTREAM_OUT:
            return "enc-bitstream-invalid";
        case ZIZHAN_VPU_ENC_ERR_CLOSE:
            return "enc-close-failed";
        case ZIZHAN_VPU_ENC_ERR_ARP_SECURE:
            return "enc-arp-secure-not-ready";
        default:
            return "enc-failed";
        }
    }
    if (dec_rc != ZIZHAN_VPU_DEC_OK) {
        switch (dec_rc) {
        case ZIZHAN_VPU_DEC_ERR_BITSTREAM:
            return "loopback-bs-rejected";
        case ZIZHAN_VPU_DEC_ERR_SYS_ERR:
            return "dec-fw-sys-error";
        case ZIZHAN_VPU_DEC_ERR_SESSION_ERR:
            return "dec-fw-session-error";
        case ZIZHAN_VPU_DEC_ERR_TIMEOUT:
            return "dec-timeout";
        case ZIZHAN_VPU_DEC_ERR_PIXEL_VERIFY:
            return "loopback-pixel-mismatch";
        case ZIZHAN_VPU_DEC_ERR_CLOSE:
            return "dec-close-failed";
        default:
            return "loopback-dec-failed";
        }
    }
    return "unknown";
}

/* Runs the full VPU-ENC-A same-boot hardware encode + hardware decode self-check:
 *   1. Encodes 128x128 solid NV12 (Y=0x52, U=0x68, V=0x98) with HFI_CODEC_ENCODE_AVC (2) at
 *      30 fps, Constrained Baseline L2.0, SEQ_HEADER_MODE=4, GOP=30, B=0, 500 kbps, validates
 *      32 <= bs_bytes <= 65536 + Annex-B SPS+PPS+IDR + pic_type==1, and closes the encoder;
 *   2. Feeds the hardware-encoded Annex-B byte stream directly into HFI_CODEC_DECODE_AVC (1)
 *      (with 0xA5 sentinel pre-fill) in the same PAS 9 power cycle and verifies decoded NV12
 *      |y - 82| <= 8, |u - 104| <= 8, |v - 152| <= 8 before closing the decoder. */
ZIZHAN_VPU_INLINE int zizhan_vpu_encode_decode_loopback_run(
    const ZizhanVpuEncodeRequest *enc_req,
    const ZizhanVpuDecodeLayout *dec_layout,
    volatile uint8_t *decode_backing_va,
    uint32_t decode_backing_bytes,
    uint32_t ipsc_poll_limit,
    volatile uint8_t *uc_va,
    uint32_t *io_header_id,
    uint32_t *io_packet_id,
    ZizhanVpuEncodeState *enc_st,
    ZizhanVpuDecodeState *dec_st) {
    if (!enc_st || !dec_st) {
        return ZIZHAN_VPU_ENC_ERR_ARG;
    }
    zizhan_vpu_mem_zero_local(dec_st, sizeof(*dec_st));
    if (!enc_req || !dec_layout || !decode_backing_va ||
        !zizhan_vpu_encode_layout_disjoint_from_decode(enc_req->layout, dec_layout)) {
        zizhan_vpu_mem_zero_local(enc_st, sizeof(*enc_st));
        enc_st->result_code = ZIZHAN_VPU_ENC_ERR_LAYOUT;
        return ZIZHAN_VPU_ENC_ERR_LAYOUT;
    }

    const int erc = zizhan_vpu_encode_session_run(
        enc_req, uc_va, io_header_id, io_packet_id, enc_st);
    if (erc != ZIZHAN_VPU_ENC_OK) {
        return erc;
    }

    ZizhanVpuDecodeRequest dreq;
    zizhan_vpu_mem_zero_local(&dreq, sizeof(dreq));
    dreq.codec = ZIZHAN_HFI_CODEC_DECODE_AVC;
    dreq.layout = dec_layout;
    dreq.decode_backing_va = decode_backing_va;
    dreq.decode_backing_bytes = decode_backing_bytes;
    dreq.uc_iova = enc_req->uc_iova;
    dreq.uc_bytes = enc_req->uc_bytes;
    dreq.bitstream = enc_st->encoded_bs;
    dreq.bitstream_bytes = enc_st->out_data_size;
    dreq.expected_y = enc_req->src_y;
    dreq.expected_u = enc_req->src_u;
    dreq.expected_v = enc_req->src_v;
    dreq.pixel_tolerance = ZIZHAN_VPU_DEC_PIXEL_TOLERANCE;
    dreq.ipsc_poll_limit = (ipsc_poll_limit != 0u) ? ipsc_poll_limit : 40u;
    dreq.frame_poll_limit = enc_req->frame_poll_limit;
    dreq.close_poll_limit = enc_req->close_poll_limit;
    dreq.vidc_io = enc_req->vidc_io;
    dreq.poll_pause_us = enc_req->poll_pause_us;
    dreq.pause_context = enc_req->pause_context;

    const int drc = zizhan_vpu_decode_h264_probe3_run(
        &dreq, uc_va, io_header_id, io_packet_id, dec_st);
    if (drc != ZIZHAN_VPU_DEC_OK) {
        return ZIZHAN_VPU_ENC_ERR_LOOPBACK_DEC;
    }

    /* If decode_backing_va is Normal WB or WC, verify y_avg/u_avg/v_avg within +-8 explicitly */
    if (zizhan_vpu_abs_diff_u32(dec_st->verify.y_avg, enc_req->src_y) > ZIZHAN_VPU_DEC_PIXEL_TOLERANCE ||
        zizhan_vpu_abs_diff_u32(dec_st->verify.u_avg, enc_req->src_u) > ZIZHAN_VPU_DEC_PIXEL_TOLERANCE ||
        zizhan_vpu_abs_diff_u32(dec_st->verify.v_avg, enc_req->src_v) > ZIZHAN_VPU_DEC_PIXEL_TOLERANCE) {
        dec_st->result_code = ZIZHAN_VPU_DEC_ERR_PIXEL_VERIFY;
        return ZIZHAN_VPU_ENC_ERR_LOOPBACK_DEC;
    }

    return ZIZHAN_VPU_ENC_OK;
}

#ifdef __cplusplus
} /* extern "C" */
#endif

#endif /* ZIZHAN_VPU_ENCODE_PLAN_H */
