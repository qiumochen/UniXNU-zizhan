/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3 (VPU-02 / VPU-03a): Pure-C SM8475 Iris2 HFI Gen2 H.264 & HEVC (H.265) single-frame
 * hardware decode plan, buffer calculator, guard-spaced IOVA layout validator, strict session wire
 * codec, copyright-free 128x128 Annex-B IDR test streams, NV12 sentinel/pixel verifier, and bounded
 * SESSION_CLOSE state machine for opt-in zizhan_vpu_probe=3 (AVC) and zizhan_vpu_probe=4 (HEVC).
 *
 * Authoritative protocol & buffer size references:
 *   - Linux mainline drivers/media/platform/qcom/iris/{iris_hfi_gen2_defines.h,
 *     iris_hfi_gen2_command.c,iris_hfi_gen2_response.c,iris_vpu_buffer.h,iris_vpu_buffer.c,
 *     iris_buffer.c}
 *   - UniXNU-sheng drivers/QcomIris/{include/QcomIrisHfi.h,src/IrisSession.c,src/IrisBuffers.c}
 *
 * Zero IOKit dependencies; shared by XNU kernel glue and host ASan/UBSan unit tests. */
#ifndef ZIZHAN_VPU_DECODE_PLAN_H
#define ZIZHAN_VPU_DECODE_PLAN_H

#include "ZizhanVpuPlan.h"

#ifdef __cplusplus
extern "C" {
#endif

/* =========================================================================
 * 1. Copyright-Free 128x128 Constrained Baseline L2.0 H.264 Annex-B IDR
 *    Generated from synthetic solid NV12 frame (Y=0x52, U=0x68, V=0x98);
 *    verified 0-warning with ffprobe & ffmpeg -v warning -xerror.
 * ========================================================================= */

#define ZIZHAN_VPU_DEC_DEFAULT_WIDTH        128u
#define ZIZHAN_VPU_DEC_DEFAULT_HEIGHT       128u
#define ZIZHAN_VPU_DEC_MAX_CODED_WIDTH      256u
#define ZIZHAN_VPU_DEC_MAX_CODED_HEIGHT     256u
#define ZIZHAN_VPU_DEC_MIN_OUTPUT_COUNT     4u
#define ZIZHAN_VPU_DEC_MAX_SLOTS            20u
#define ZIZHAN_VPU_DEC_SESSION_ID           1u

#define ZIZHAN_VPU_DEC_EXPECTED_Y           0x52u /* 82 */
#define ZIZHAN_VPU_DEC_EXPECTED_U           0x68u /* 104 */
#define ZIZHAN_VPU_DEC_EXPECTED_V           0x98u /* 152 */
#define ZIZHAN_VPU_DEC_SENTINEL_BYTE        0xa5u /* 165 */
#define ZIZHAN_VPU_DEC_PIXEL_TOLERANCE      8u

/* Decode DMA IOVA window starts at 0x26000000 (4 MiB guard gap above 4 MiB UC_REGION
 * [0x25800000, 0x25c00000), strictly below non-secure ceiling 0xe0000000). */
#define ZIZHAN_VPU_DEC_IOVA_BASE            0x26000000u
#define ZIZHAN_VPU_DEC_GUARD_BYTES          4096u
#define ZIZHAN_VPU_DEC_BITSTREAM_ALLOC      65536u

#if defined(__GNUC__) || defined(__clang__)
#define ZIZHAN_VPU_UNUSED __attribute__((unused))
#else
#define ZIZHAN_VPU_UNUSED
#endif

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Idr128x128[] = {
    /* SPS (NAL type 7: Constrained Baseline Profile idc=66, Level 2.0, 128x128 progressive) */
    0x00u, 0x00u, 0x00u, 0x01u, 0x67u, 0x42u, 0xc0u, 0x14u, 0xdcu, 0x20u, 0x46u, 0x84u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x04u, 0x00u, 0x00u, 0x03u, 0x00u, 0xf0u, 0x3cu, 0x50u,
    0xaeu,
    /* PPS (NAL type 8: CAVLC) */
    0x00u, 0x00u, 0x00u, 0x01u, 0x68u, 0xceu, 0x01u, 0x4cu, 0xb2u,
    /* IDR Slice (NAL type 5: solid Y=0x52, U=0x68, V=0x98) */
    0x00u, 0x00u, 0x00u, 0x01u, 0x65u, 0x88u, 0x84u, 0x3au, 0x11u, 0x8au, 0x00u, 0x02u,
    0xceu, 0x31u, 0xc0u, 0x00u, 0x48u, 0x0eu, 0x38u, 0x00u, 0x09u, 0x01u, 0x49u, 0xc9u,
    0xc9u, 0xc9u, 0xc9u, 0xc9u, 0xc9u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u,
    0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u,
    0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u,
    0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xe0u
};

ZIZHAN_VPU_STATIC_ASSERT(sizeof(kZizhanVpuH264Idr128x128) == 106u,
                         "Canonical 128x128 H.264 Annex-B IDR stream must be 106 bytes");

/* Pure-C Annex-B NAL / SPS header sanity validator (verifies canonical 4-byte start codes and
 * SPS(7) -> PPS(8) -> IDR(5) NAL sequence within bitstream buffer capacity). */
ZIZHAN_VPU_INLINE int zizhan_vpu_h264_bitstream_valid(const uint8_t *bs, size_t len) {
    if (!bs || len < 16u || len > ZIZHAN_VPU_DEC_BITSTREAM_ALLOC) {
        return 0;
    }
    if (bs[0] != 0x00u || bs[1] != 0x00u || bs[2] != 0x00u || bs[3] != 0x01u) {
        return 0;
    }
    uint32_t seen_mask = 0u;
    size_t i = 0u;
    while (i + 4u < len) {
        if (bs[i] == 0x00u && bs[i + 1u] == 0x00u &&
            bs[i + 2u] == 0x00u && bs[i + 3u] == 0x01u) {
            const uint8_t nal_hdr = bs[i + 4u];
            if ((nal_hdr & 0x80u) != 0u) {
                return 0; /* forbidden_zero_bit must be 0 */
            }
            const uint8_t nal_ref = (uint8_t)((nal_hdr >> 5) & 0x3u);
            const uint8_t nal_type = (uint8_t)(nal_hdr & 0x1fu);
            size_t next = i + 5u;
            while (next + 3u < len) {
                if (bs[next] == 0x00u && bs[next + 1u] == 0x00u &&
                    bs[next + 2u] == 0x00u && bs[next + 3u] == 0x01u) {
                    break;
                }
                if (bs[next] == 0x00u && bs[next + 1u] == 0x00u && bs[next + 2u] == 0x01u) {
                    return 0; /* require canonical 4-byte start codes */
                }
                ++next;
            }
            const size_t nal_end = (next + 3u < len) ? next : len;
            const size_t rbsp_bytes = nal_end - (i + 5u);
            if (rbsp_bytes == 0u) {
                return 0;
            }
            if (nal_type == 7u) {
                if (nal_ref == 0u || rbsp_bytes < 4u || bs[i + 5u] != 66u) {
                    return 0; /* Baseline profile_idc = 66 */
                }
                seen_mask |= 1u;
            } else if (nal_type == 8u) {
                if ((seen_mask & 1u) == 0u || nal_ref == 0u) {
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
        } else {
            ++i;
        }
    }
    return (seen_mask == 7u) ? 1 : 0;
}

/* Copyright-free synthetic 128x128 solid-color (Y=0x52, U=0x68, V=0x98) HEVC (H.265 Main Profile
 * general_profile_idc=1, Main Tier, Level 3.1, 8-bit 4:2:0) Annex-B IDR stream;
 * verified 0-warning/0-error with ffprobe & ffmpeg -v warning -xerror (exact Y=82, U=104, V=152). */
ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuHevcIdr128x128[] = {
    /* VPS (NAL type 32: Main Profile idc=1, Main Tier, Level 3.1, max_sub_layers=1) */
    0x00u, 0x00u, 0x00u, 0x01u, 0x40u, 0x01u, 0x0cu, 0x01u, 0xffu, 0xffu, 0x01u, 0x60u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x90u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x5du, 0xbau, 0x02u, 0x40u,
    /* SPS (NAL type 33: Main Profile idc=1, chroma_format_idc=1, 128x128, 8-bit) */
    0x00u, 0x00u, 0x00u, 0x01u, 0x42u, 0x01u, 0x01u, 0x01u, 0x60u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x90u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x5du, 0xa0u, 0x10u,
    0x20u, 0x20u, 0x59u, 0x6eu, 0xa4u, 0x93u, 0x2bu, 0x9au, 0x80u, 0x80u, 0x80u, 0x82u,
    0x00u, 0x00u, 0x07u, 0xd0u, 0x00u, 0x00u, 0xc3u, 0x50u, 0x10u,
    /* PPS (NAL type 34) */
    0x00u, 0x00u, 0x00u, 0x01u, 0x44u, 0x01u, 0xc1u, 0x72u, 0xb4u, 0x22u, 0x40u,
    /* IDR_N_LP Slice (NAL type 20: solid Y=0x52, U=0x68, V=0x98) */
    0x00u, 0x00u, 0x00u, 0x01u, 0x28u, 0x01u, 0xafu, 0x04u, 0x78u, 0x3cu, 0x12u, 0x9au,
    0x79u, 0xfcu, 0xddu, 0xffu, 0xffu, 0xfeu, 0x1au, 0xffu, 0x65u, 0xf1u, 0x68u, 0x66u,
    0x5au, 0x25u, 0x98u, 0x44u, 0x18u, 0x5fu, 0x31u, 0xbau, 0x64u, 0xe0u, 0x54u, 0x3cu,
    0x50u, 0x00u, 0x01u, 0x7fu
};

ZIZHAN_VPU_STATIC_ASSERT(sizeof(kZizhanVpuHevcIdr128x128) == 124u,
                         "Canonical 128x128 HEVC Annex-B IDR stream must be 124 bytes");

/* Pure-C HEVC Annex-B NAL / VPS / SPS / PPS / IDR validator (verifies canonical 4-byte start codes,
 * 2-byte NAL headers, Main profile_idc == 1, and VPS(32) -> SPS(33) -> PPS(34) -> IDR(19/20)). */
ZIZHAN_VPU_INLINE int zizhan_vpu_hevc_bitstream_valid(const uint8_t *bs, size_t len) {
    if (!bs || len < 24u || len > ZIZHAN_VPU_DEC_BITSTREAM_ALLOC) {
        return 0;
    }
    if (bs[0] != 0x00u || bs[1] != 0x00u || bs[2] != 0x00u || bs[3] != 0x01u) {
        return 0;
    }
    uint32_t seen_mask = 0u;
    size_t i = 0u;
    while (i + 5u < len) {
        if (bs[i] == 0x00u && bs[i + 1u] == 0x00u &&
            bs[i + 2u] == 0x00u && bs[i + 3u] == 0x01u) {
            const uint8_t hdr0 = bs[i + 4u];
            const uint8_t hdr1 = bs[i + 5u];
            if ((hdr0 & 0x80u) != 0u) {
                return 0; /* forbidden_zero_bit must be 0 */
            }
            const uint8_t layer_id = (uint8_t)(((hdr0 & 0x01u) << 5) | ((hdr1 >> 3) & 0x1fu));
            const uint8_t tid_plus1 = (uint8_t)(hdr1 & 0x07u);
            if (layer_id != 0u || tid_plus1 == 0u) {
                return 0;
            }
            const uint8_t nal_type = (uint8_t)((hdr0 >> 1) & 0x3fu);
            size_t next = i + 6u;
            while (next + 3u < len) {
                if (bs[next] == 0x00u && bs[next + 1u] == 0x00u &&
                    bs[next + 2u] == 0x00u && bs[next + 3u] == 0x01u) {
                    break;
                }
                if (bs[next] == 0x00u && bs[next + 1u] == 0x00u && bs[next + 2u] == 0x01u) {
                    return 0; /* require canonical 4-byte start codes */
                }
                ++next;
            }
            const size_t nal_end = (next + 3u < len) ? next : len;
            const size_t rbsp_bytes = nal_end - (i + 6u);
            if (rbsp_bytes == 0u) {
                return 0;
            }
            if (nal_type == 32u) {
                /* VPS: profile_tier_level starts at RBSP byte 4 (bs[i + 10]) */
                if (rbsp_bytes < 6u || (bs[i + 10u] & 0x1fu) != 1u) {
                    return 0; /* HEVC Main profile_idc == 1 */
                }
                seen_mask |= 1u;
            } else if (nal_type == 33u) {
                /* SPS: profile_tier_level starts at RBSP byte 1 (bs[i + 7]) */
                if ((seen_mask & 1u) == 0u || rbsp_bytes < 12u ||
                    (bs[i + 7u] & 0x1fu) != 1u) {
                    return 0; /* HEVC Main profile_idc == 1 */
                }
                seen_mask |= 2u;
            } else if (nal_type == 34u) {
                if ((seen_mask & 3u) != 3u || rbsp_bytes < 2u) {
                    return 0;
                }
                seen_mask |= 4u;
            } else if (nal_type == 19u || nal_type == 20u) {
                /* IDR_W_RADL (19) or IDR_N_LP (20): first_slice_segment_in_pic_flag == 1 */
                if ((seen_mask & 7u) != 7u || rbsp_bytes < 4u ||
                    (bs[i + 6u] & 0x80u) == 0u) {
                    return 0;
                }
                seen_mask |= 8u;
            }
            i = nal_end;
        } else {
            ++i;
        }
    }
    return (seen_mask == 15u) ? 1 : 0;
}

/* =========================================================================
 * 2. HFI Gen2 Session Commands, Properties, Buffer Descriptor & Error Codes
 *    (iris_hfi_gen2_defines.h / iris_hfi_common.h)
 * ========================================================================= */

#define ZIZHAN_HFI_PORT_BITSTREAM                   0x1u
#define ZIZHAN_HFI_PORT_RAW                         0x2u

#define ZIZHAN_HFI_PAYLOAD_S32                      0x2u
#define ZIZHAN_HFI_PAYLOAD_U64                      0x3u
#define ZIZHAN_HFI_PAYLOAD_S64                      0x4u
#define ZIZHAN_HFI_PAYLOAD_STRUCTURE                0x5u
#define ZIZHAN_HFI_PAYLOAD_BLOB                     0x6u
#define ZIZHAN_HFI_PAYLOAD_Q16                      0x8u
#define ZIZHAN_HFI_PAYLOAD_32_PACKED                0xau
#define ZIZHAN_HFI_PAYLOAD_U32_ARRAY                0xbu
#define ZIZHAN_HFI_PAYLOAD_S32_ARRAY                0xcu
#define ZIZHAN_HFI_PAYLOAD_64_PACKED                0xdu

#define ZIZHAN_HFI_CMD_OPEN                         0x01000003u
#define ZIZHAN_HFI_CMD_CLOSE                        0x01000004u
#define ZIZHAN_HFI_CMD_START                        0x01000005u
#define ZIZHAN_HFI_CMD_STOP                         0x01000006u
#define ZIZHAN_HFI_CMD_DRAIN                        0x01000007u
#define ZIZHAN_HFI_CMD_RESUME                       0x01000008u
#define ZIZHAN_HFI_CMD_BUFFER                       0x01000009u
#define ZIZHAN_HFI_CMD_SUBSCRIBE_MODE               0x0100000bu
#define ZIZHAN_HFI_CMD_SETTINGS_CHANGE              0x0100000cu
#define ZIZHAN_HFI_CMD_PAUSE                        0x01000011u

#define ZIZHAN_HFI_BITMASK_BITSTREAM_WIDTH          0xffff0000u
#define ZIZHAN_HFI_BITMASK_BITSTREAM_HEIGHT         0x0000ffffu
#define ZIZHAN_HFI_BITMASK_FRAME_MBS_ONLY_FLAG      0x00000001u

#define ZIZHAN_HFI_PROP_CODEC                       0x03000100u
#define ZIZHAN_HFI_PROP_COLOR_FORMAT                0x03000101u
#define ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION        0x03000103u
#define ZIZHAN_HFI_PROP_LINEAR_STRIDE_SCANLINE      0x03000104u
#define ZIZHAN_HFI_PROP_CROP_OFFSETS                0x03000105u
#define ZIZHAN_HFI_PROP_PROFILE                     0x03000107u
#define ZIZHAN_HFI_PROP_LEVEL                       0x03000108u
#define ZIZHAN_HFI_PROP_TIER                        0x03000109u
#define ZIZHAN_HFI_PROP_STAGE                       0x0300010au
#define ZIZHAN_HFI_PROP_PIPE                        0x0300010bu
#define ZIZHAN_HFI_PROP_FRAME_RATE                  0x0300010cu
#define ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH       0x0300010fu
#define ZIZHAN_HFI_PROP_CODED_FRAMES                0x03000120u
#define ZIZHAN_HFI_PROP_CABAC_SESSION               0x03000121u
#define ZIZHAN_HFI_PROP_BUFFER_HOST_MAX_COUNT       0x03000123u
#define ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT  0x03000124u
#define ZIZHAN_HFI_PROP_PIC_ORDER_CNT_TYPE          0x03000128u
#define ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO           0x03000155u
#define ZIZHAN_HFI_PROP_PICTURE_TYPE                0x03000162u
#define ZIZHAN_HFI_PROP_DEC_DEFAULT_HEADER          0x03000168u
#define ZIZHAN_HFI_PROP_DEC_START_FROM_RAP_FRAME    0x03000169u
#define ZIZHAN_HFI_PROP_NO_OUTPUT                   0x0300016au
#define ZIZHAN_HFI_PROP_OPB_ENABLE                  0x03000184u
#define ZIZHAN_HFI_PROP_COMV_BUFFER_COUNT           0x03000193u

#ifndef ZIZHAN_HFI_SYS_ERROR_FATAL
#define ZIZHAN_HFI_SYS_ERROR_FATAL                  0x05000003u
#endif

#define ZIZHAN_HFI_SESSION_ERROR_BEGIN              0x04000000u
#define ZIZHAN_HFI_ERROR_UNKNOWN_SESSION            0x04000001u
#define ZIZHAN_HFI_ERROR_MAX_SESSIONS               0x04000002u
#define ZIZHAN_HFI_ERROR_FATAL                      0x04000003u
#define ZIZHAN_HFI_ERROR_INVALID_STATE              0x04000004u
#define ZIZHAN_HFI_ERROR_INSUFFICIENT_RESOURCES     0x04000005u
#define ZIZHAN_HFI_ERROR_BUFFER_NOT_SET             0x04000006u
#define ZIZHAN_HFI_ERROR_STREAM_UNSUPPORTED         0x04000008u
#define ZIZHAN_HFI_SESSION_ERROR_END                0x04ffffffu

#define ZIZHAN_HFI_INFORMATION_BEGIN                0x06000000u
#define ZIZHAN_HFI_INFO_UNSUPPORTED                 0x06000001u
#define ZIZHAN_HFI_INFO_DATA_CORRUPT                0x06000002u
#define ZIZHAN_HFI_INFO_BUFFER_OVERFLOW             0x06000004u
#define ZIZHAN_HFI_INFO_FLAG_DRAIN_LAST             0x06000006u
#define ZIZHAN_HFI_INFO_FLAG_PSC_LAST               0x06000007u
#define ZIZHAN_HFI_INFORMATION_END                  0x06ffffffu

#define ZIZHAN_HFI_MODE_PORT_SETTINGS_CHANGE        0x1u
#define ZIZHAN_HFI_MODE_PROPERTY                    0x2u

#define ZIZHAN_HFI_COLOR_FMT_NV12                   0x1u
#define ZIZHAN_HFI_BIT_DEPTH_8                      ((8u << 16) | 8u)
/* Default HFI_PROP_SIGNAL_COLOR_INFO when stream carries no VUI colour description:
 * MATRIX_COEFF_RESERVED(3) | (UNSPECIFIED_COLOR_FORMAT(5) << 26) = 0x14000003u (IrisSession.c:562) */
#define ZIZHAN_HFI_DEFAULT_COLOR_INFO               0x14000003u

/* VPU2 H.264 & HEVC default capability values (hfi_property.h / msm_vidc_waipio.c / iris_hfi_gen2.c) */
#define ZIZHAN_HFI_H264_PROFILE_HIGH                4u
#define ZIZHAN_HFI_H264_LEVEL_5_1                   15u
#define ZIZHAN_HFI_H265_PROFILE_MAIN                0u
#define ZIZHAN_HFI_H265_LEVEL_5                     7u
#define ZIZHAN_HFI_H265_TIER_MAIN                   0u
#define ZIZHAN_HFI_H265_TIER_HIGH                   1u
#define ZIZHAN_HFI_DEFAULT_HOST_MAX_BUF_COUNT       64u
#define ZIZHAN_HFI_STAGE_1                          1u
#define ZIZHAN_HFI_STAGE_2                          2u

#define ZIZHAN_HFI_PICTURE_IDR                      0x00000001u
#define ZIZHAN_HFI_PICTURE_I                        0x00000008u
#define ZIZHAN_HFI_PICTURE_NOSHOW                   0x00000040u

#define ZIZHAN_HFI_BUFFER_BITSTREAM                 0x00000001u
#define ZIZHAN_HFI_BUFFER_RAW                       0x00000002u
#define ZIZHAN_HFI_BUFFER_DPB                       0x00000006u
#define ZIZHAN_HFI_BUFFER_BIN                       0x00000007u
#define ZIZHAN_HFI_BUFFER_LINE                      0x00000008u
#define ZIZHAN_HFI_BUFFER_COMV                      0x0000000au
#define ZIZHAN_HFI_BUFFER_NON_COMV                  0x0000000bu
#define ZIZHAN_HFI_BUFFER_PERSIST                   0x0000000cu

#define ZIZHAN_HFI_BUF_HOST_FLAG_RELEASE            0x00000001u
#define ZIZHAN_HFI_BUF_HOST_FLAGS_CB_NON_SECURE     0x00000200u

#define ZIZHAN_HFI_BUF_FW_FLAG_RELEASE_DONE         0x00000001u
#define ZIZHAN_HFI_BUF_FW_FLAG_LAST                 0x10000000u
#define ZIZHAN_HFI_BUF_FW_FLAG_PSC_LAST             0x20000000u

struct zizhan_hfi_buffer {
    uint32_t type;
    uint32_t index;
    uint64_t base_address;
    uint32_t addr_offset;
    uint32_t buffer_size;
    uint32_t data_offset;
    uint32_t data_size;
    uint64_t timestamp;
    uint32_t flags;
    uint32_t reserved[5];
};

ZIZHAN_VPU_STATIC_ASSERT(sizeof(struct zizhan_hfi_buffer) == 64u,
                         "zizhan_hfi_buffer must match 64-byte HFI Gen2 wire layout");

/* =========================================================================
 * 3. Exact Iris2 H.264 Internal, DPB (QC08C) & NV12 Buffer Calculators
 *    (iris_vpu_buffer.h / iris_vpu_buffer.c / IrisBuffers.c)
 * ========================================================================= */

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_align_u32(uint32_t v, uint32_t a) {
    return (v + (a - 1u)) & ~(a - 1u);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_div_round_up_u32(uint32_t v, uint32_t d) {
    return (v + d - 1u) / d;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_h264d_persist_size(void) {
    /* hfi_buffer_persist_h264d(): ALIGN(512*288 + 3328*66 + 32*4096, 256) == 498176 */
    return zizhan_vpu_align_u32(512u * 288u + 3328u * 66u + 32u * 4096u, 256u);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_h264d_bin_size(uint32_t width, uint32_t height,
                                                     uint32_t num_vpp_pipes) {
    if (width == 0u || height == 0u || num_vpp_pipes == 0u || width > 8192u || height > 8192u) {
        return 0u;
    }
    const uint32_t aw = zizhan_vpu_align_u32(width, 16u);
    const uint32_t ah = zizhan_vpu_align_u32(height, 16u);
    const uint32_t thresh = 1280u * 736u;
    const uint32_t prod = aw * ah;
    const uint32_t size_yuv = (prod <= thresh) ? ((thresh * 3u) >> 1) : ((prod * 3u) >> 1);
    const uint32_t hdr = zizhan_vpu_align_u32((size_yuv * 1u) / num_vpp_pipes, 256u) * num_vpp_pipes;
    const uint32_t res = zizhan_vpu_align_u32((size_yuv * 3u) / num_vpp_pipes, 256u) * num_vpp_pipes;
    return hdr + res;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_h264d_comv_size(uint32_t width, uint32_t height,
                                                      uint32_t comv_bufcount) {
    if (width == 0u || height == 0u || comv_bufcount == 0u ||
        width > 8192u || height > 8192u || comv_bufcount > 64u) {
        return 0u;
    }
    const uint32_t hmbs = zizhan_vpu_div_round_up_u32(height, 16u);
    const uint32_t wmbs = zizhan_vpu_div_round_up_u32(width, 16u);
    const uint32_t half_hmbs = (hmbs + 1u) >> 1;
    const uint32_t col_zero_w = zizhan_vpu_align_u32(wmbs << 2, 16u);
    const uint32_t col_mv_w = zizhan_vpu_align_u32(wmbs << 7, 16u);
    uint32_t col_zero = zizhan_vpu_align_u32(col_zero_w * half_hmbs, 64u) << 1;
    col_zero = zizhan_vpu_align_u32(col_zero, 512u);
    uint32_t colloc = zizhan_vpu_align_u32(col_mv_w * half_hmbs, 64u) << 1;
    colloc = zizhan_vpu_align_u32(colloc, 512u);
    colloc += col_zero + 256u * 2u;
    return colloc * comv_bufcount + 512u;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_h264d_non_comv_size(uint32_t width, uint32_t height,
                                                          uint32_t num_vpp_pipes) {
    (void)num_vpp_pipes;
    if (width == 0u || height == 0u || width > 8192u || height > 8192u) {
        return 0u;
    }
    const uint32_t h32 = zizhan_vpu_align_u32(height, 32u);
    uint32_t slices = zizhan_vpu_div_round_up_u32(h32, 16u) * 48u;
    if (slices > 1800u) {
        slices = 1800u;
    }
    const uint32_t size_bse = slices * 128u;
    uint32_t size_vpp = slices * 512u;
    if (size_vpp > (1u << 20)) {
        size_vpp = (1u << 20);
    }
    const uint32_t size_hw_pic = 32u * 2048u;
    const uint32_t total = zizhan_vpu_align_u32(size_bse, 256u) +
                           zizhan_vpu_align_u32(size_vpp, 256u) +
                           zizhan_vpu_align_u32(size_hw_pic, 256u);
    return zizhan_vpu_align_u32(total, 256u);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_vpss_lb_size(uint32_t width, uint32_t height) {
    uint32_t luma = (zizhan_vpu_align_u32(width, 32u) / 32u) * 256u;
    luma = zizhan_vpu_align_u32(luma, 256u) + (32u - 1u) * 256u;
    const uint32_t alt = 32u * zizhan_vpu_align_u32(height, 8u);
    if (alt > luma) {
        luma = alt;
    }
    const uint32_t chroma = luma;
    const uint32_t llb = zizhan_vpu_align_u32((zizhan_vpu_align_u32(height, 8u) / 2u) * 64u, 32u);
    return luma + chroma + llb + llb;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_h264d_line_size(uint32_t width, uint32_t height,
                                                      int is_opb, uint32_t num_vpp_pipes) {
    if (width == 0u || height == 0u || num_vpp_pipes == 0u || width > 8192u || height > 8192u) {
        return 0u;
    }
    const uint32_t wmbs = zizhan_vpu_div_round_up_u32(width, 16u);
    const uint32_t hmbs = zizhan_vpu_div_round_up_u32(height, 16u);
    const uint32_t fe_top_data = 640u * zizhan_vpu_align_u32(width, 16u) * 3u;
    const uint32_t fe_top_ctrl = 64u * wmbs;
    const uint32_t fe_left_ctrl = 64u * hmbs;
    const uint32_t se_top_ctrl = 16u * wmbs;
    const uint32_t se_left_ctrl = 16u * hmbs;
    const uint32_t pe_top_data = 384u * wmbs;
    const uint32_t vsp_top = wmbs << 7;
    const uint32_t recon_meta = zizhan_vpu_align_u32(height, 16u) * 32u;
    const uint32_t qp = zizhan_vpu_div_round_up_u32(width, 64u) *
                        zizhan_vpu_div_round_up_u32(height, 64u) * 128u;
    uint32_t sz = zizhan_vpu_align_u32(fe_top_data, 256u) +
                  zizhan_vpu_align_u32(fe_top_ctrl, 256u) +
                  zizhan_vpu_align_u32(fe_left_ctrl, 256u) * num_vpp_pipes +
                  zizhan_vpu_align_u32(se_top_ctrl, 256u) +
                  zizhan_vpu_align_u32(se_left_ctrl, 256u) * num_vpp_pipes +
                  zizhan_vpu_align_u32(pe_top_data, 256u) +
                  zizhan_vpu_align_u32(vsp_top, 256u) +
                  zizhan_vpu_align_u32(recon_meta, 256u) * 2u +
                  zizhan_vpu_align_u32(qp, 256u);
    sz = zizhan_vpu_align_u32(sz, 256u);
    const uint32_t vpss_lb = is_opb ? zizhan_vpu_vpss_lb_size(width, height) : 0u;
    return zizhan_vpu_align_u32(sz + vpss_lb, 256u);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_h264d_dpb_qc08c_size(uint32_t dst_w, uint32_t dst_h) {
    if (dst_w == 0u || dst_h == 0u || dst_w > 8192u || dst_h > 8192u) {
        return 0u;
    }
    const uint32_t y_meta_stride = zizhan_vpu_align_u32(zizhan_vpu_div_round_up_u32(dst_w, 32u), 64u);
    const uint32_t y_meta_lines = zizhan_vpu_align_u32(zizhan_vpu_div_round_up_u32(dst_h, 8u), 16u);
    const uint32_t y_meta = zizhan_vpu_align_u32(y_meta_stride * y_meta_lines, 4096u);
    const uint32_t y_stride = zizhan_vpu_align_u32(dst_w, 128u);
    const uint32_t y_plane = zizhan_vpu_align_u32(y_stride * zizhan_vpu_align_u32(dst_h, 32u), 4096u);
    const uint32_t uv_meta_stride = zizhan_vpu_align_u32(zizhan_vpu_div_round_up_u32(dst_w / 2u, 16u), 64u);
    const uint32_t uv_meta_lines = zizhan_vpu_align_u32(zizhan_vpu_div_round_up_u32(dst_h / 2u, 8u), 16u);
    const uint32_t uv_meta = zizhan_vpu_align_u32(uv_meta_stride * uv_meta_lines, 4096u);
    const uint32_t uv_stride = zizhan_vpu_align_u32(dst_w, 128u);
    const uint32_t uv_plane = zizhan_vpu_align_u32(uv_stride * zizhan_vpu_align_u32(dst_h / 2u, 32u), 4096u);
    return zizhan_vpu_align_u32(y_meta + y_plane + uv_meta + uv_plane, 4096u);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_h264d_raw_nv12_size(uint32_t dst_w, uint32_t dst_h) {
    if (dst_w == 0u || dst_h == 0u || dst_w > 8192u || dst_h > 8192u) {
        return 0u;
    }
    const uint32_t y_stride = zizhan_vpu_align_u32(dst_w, 128u);
    const uint32_t uv_stride = zizhan_vpu_align_u32(dst_w, 128u);
    const uint32_t y_scanlines = zizhan_vpu_align_u32(dst_h, 32u);
    const uint32_t uv_scanlines = zizhan_vpu_align_u32((dst_h + 1u) >> 1, 16u);
    return zizhan_vpu_align_u32(y_stride * y_scanlines + uv_stride * uv_scanlines, 4096u);
}

/* Iris2 HEVC (h265d) internal buffer calculators verified against SM8475 vpu20_4v.mbn
 * (h265Dec_LoadResources @ 0x4d908, literal H265D_MAX_SLICE=3600 @ 0x26374), mainline
 * iris_vpu_buffer.c, hfi_buffer_iris2.h, and UniXNU-sheng IrisBuffers.c. */
ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_h265d_persist_size(void) {
    /* ALIGN(1024*100 + 48*3072 + 4097*4 + 32*4096 + 32*768, 256) == 422144 */
    return zizhan_vpu_align_u32(
        1024u * 100u + 48u * 3072u + 4097u * 4u + 32u * 4096u + 32u * 768u, 256u);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_h265d_bin_size(uint32_t width, uint32_t height,
                                                     uint32_t num_vpp_pipes) {
    if (width == 0u || height == 0u || num_vpp_pipes == 0u || width > 8192u || height > 8192u) {
        return 0u;
    }
    const uint32_t aw = zizhan_vpu_align_u32(width, 16u);
    const uint32_t ah = zizhan_vpu_align_u32(height, 16u);
    const uint32_t thresh = 1280u * 736u;
    const uint32_t prod = aw * ah;
    const uint32_t size_yuv = (prod <= thresh) ? ((thresh * 3u) >> 1) : ((prod * 3u) >> 1);
    /* H265_CABAC_HDR_RATIO_HD_TOT == 2, H265_CABAC_RES_RATIO_HD_TOT == 2 */
    const uint32_t hdr = zizhan_vpu_align_u32((size_yuv * 2u) / num_vpp_pipes, 256u) * num_vpp_pipes;
    const uint32_t res = zizhan_vpu_align_u32((size_yuv * 2u) / num_vpp_pipes, 256u) * num_vpp_pipes;
    return hdr + res;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_h265d_comv_size(uint32_t width, uint32_t height,
                                                      uint32_t comv_bufcount) {
    if (width == 0u || height == 0u || comv_bufcount == 0u ||
        width > 8192u || height > 8192u || comv_bufcount > 64u) {
        return 0u;
    }
    const uint32_t wmbs = (width + 15u) >> 4;
    const uint32_t hmbs = (height + 15u) >> 4;
    const uint32_t per_buf = zizhan_vpu_align_u32((wmbs * hmbs) << 8, 512u);
    const uint64_t total = (uint64_t)per_buf * (uint64_t)comv_bufcount + 512ULL;
    if (total > 0x7fffffffULL) {
        return 0u;
    }
    return (uint32_t)total;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_h265d_non_comv_size(uint32_t width, uint32_t height,
                                                          uint32_t num_vpp_pipes) {
    (void)num_vpp_pipes;
    if (width == 0u || height == 0u || width > 8192u || height > 8192u) {
        return 0u;
    }
    const uint32_t lcu = (zizhan_vpu_align_u32(width, 64u) / 16u) *
                         (zizhan_vpu_align_u32(height, 64u) / 16u);
    uint32_t slices = zizhan_vpu_align_u32(lcu * 32u, 256u);
    if (slices > 3601u) {
        slices = 3601u; /* H265D_MAX_SLICE (3600) + 1 */
    }
    const uint32_t size_bse = 2u * slices * 64u;
    uint32_t size_vpp = 2u * zizhan_vpu_align_u32(slices, 4u) * 256u;
    if (size_vpp > (1u << 20)) {
        size_vpp = (1u << 20);
    }
    const uint32_t size_rps = 32u * 20u * 22u * 4u;
    const uint32_t size_wpp = 4u * lcu;
    const uint32_t size_hw_pic = 32u * 2048u;
    const uint32_t total = zizhan_vpu_align_u32(size_bse, 256u) +
                           zizhan_vpu_align_u32(size_vpp, 256u) +
                           zizhan_vpu_align_u32(size_rps, 256u) +
                           zizhan_vpu_align_u32(size_wpp, 256u) +
                           zizhan_vpu_align_u32(size_hw_pic, 256u) +
                           4096u;
    return zizhan_vpu_align_u32(total, 256u);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_h265d_line_size(uint32_t width, uint32_t height,
                                                      int is_opb, uint32_t num_vpp_pipes) {
    if (width == 0u || height == 0u || num_vpp_pipes == 0u || width > 8192u || height > 8192u) {
        return 0u;
    }
    const uint32_t fe_top_data = 640u * (zizhan_vpu_align_u32(width, 64u) + 8u) * 2u;
    const uint32_t fe_top_ctrl = 64u * (zizhan_vpu_align_u32(width, 64u) / 16u);
    const uint32_t fe_left_ctrl = 64u * (zizhan_vpu_align_u32(height, 64u) / 16u);
    const uint32_t se_l16 = ((height + 15u) / 8u) * 16u;
    const uint32_t se_l32 = ((height + 31u) / 8u) * 16u;
    const uint32_t se_l64 = ((height + 63u) / 8u) * 16u;
    uint32_t se_left_ctrl = (se_l32 > se_l64) ? se_l32 : se_l64;
    if (se_l16 > se_left_ctrl) {
        se_left_ctrl = se_l16;
    }
    const uint32_t se_top_ctrl = 128u * ((width + 15u) >> 4);
    const uint32_t pe_top_data = 384u * (zizhan_vpu_align_u32(width, 16u) / 16u);
    const uint32_t vsp_top = ((width + 63u) >> 6) * 128u;
    const uint32_t vsp_left = ((height + 63u) >> 6) * 128u;
    const uint32_t recon_meta = zizhan_vpu_align_u32(height, 16u) * 32u;
    const uint32_t qp = zizhan_vpu_div_round_up_u32(width, 64u) *
                        zizhan_vpu_div_round_up_u32(height, 64u) * 128u;
    const uint32_t sz = zizhan_vpu_align_u32(fe_top_data, 256u) +
                        zizhan_vpu_align_u32(fe_top_ctrl, 256u) +
                        zizhan_vpu_align_u32(fe_left_ctrl, 256u) * num_vpp_pipes +
                        zizhan_vpu_align_u32(se_left_ctrl, 256u) * num_vpp_pipes +
                        zizhan_vpu_align_u32(se_top_ctrl, 256u) +
                        zizhan_vpu_align_u32(pe_top_data, 256u) +
                        zizhan_vpu_align_u32(vsp_top, 256u) +
                        zizhan_vpu_align_u32(vsp_left, 256u) * num_vpp_pipes +
                        zizhan_vpu_align_u32(recon_meta, 256u) * 4u +
                        zizhan_vpu_align_u32(qp, 256u);
    const uint32_t vpss_lb = is_opb ? zizhan_vpu_vpss_lb_size(width, height) : 0u;
    return zizhan_vpu_align_u32(sz + vpss_lb, 256u);
}

/* =========================================================================
 * 4. Guard-Spaced Decode DMA IOVA Layout & Sub-Buffer Slice Validator
 * ========================================================================= */

typedef struct {
    uint32_t iova;
    uint32_t backing_offset;
    uint32_t alloc_bytes;
} ZizhanVpuDecodeSlice;

#define ZIZHAN_VPU_DEC_SLICE_COUNT (1u + 8u + 1u + (2u * ZIZHAN_VPU_DEC_MAX_SLOTS)) /* 50 */

typedef struct {
    uint32_t iova_base;
    uint32_t iova_end;
    uint32_t total_backing_bytes;
    uint32_t slice_count;

    ZizhanVpuDecodeSlice persist;
    ZizhanVpuDecodeSlice bin[2];
    ZizhanVpuDecodeSlice comv[2];
    ZizhanVpuDecodeSlice non_comv[2];
    ZizhanVpuDecodeSlice line[2];
    ZizhanVpuDecodeSlice bitstream;
    ZizhanVpuDecodeSlice dpb[ZIZHAN_VPU_DEC_MAX_SLOTS];
    ZizhanVpuDecodeSlice raw[ZIZHAN_VPU_DEC_MAX_SLOTS];
    ZizhanVpuDecodeSlice all_slices[ZIZHAN_VPU_DEC_SLICE_COUNT];
} ZizhanVpuDecodeLayout;

ZIZHAN_VPU_INLINE ZizhanVpuDecodeSlice zizhan_vpu_decode_push_slice(ZizhanVpuDecodeLayout *ly,
                                                                    uint32_t raw_bytes,
                                                                    uint32_t *cur_iova,
                                                                    uint32_t *cur_off,
                                                                    int *overflow) {
    ZizhanVpuDecodeSlice s;
    s.iova = 0u;
    s.backing_offset = 0u;
    s.alloc_bytes = 0u;
    if (!ly || !cur_iova || !cur_off || !overflow || *overflow != 0 || raw_bytes == 0u) {
        if (overflow) {
            *overflow = 1;
        }
        return s;
    }
    const uint32_t aligned = zizhan_vpu_align_u32(raw_bytes, 4096u);
    if (aligned < raw_bytes ||
        aligned > 0x40000000u ||
        aligned > ZIZHAN_VPU_IOVA_LIMIT - ZIZHAN_VPU_DEC_GUARD_BYTES ||
        *cur_iova > ZIZHAN_VPU_IOVA_LIMIT - aligned ||
        *cur_iova + aligned > ZIZHAN_VPU_IOVA_LIMIT - ZIZHAN_VPU_DEC_GUARD_BYTES ||
        *cur_off > 0x40000000u - aligned ||
        ly->slice_count >= ZIZHAN_VPU_DEC_SLICE_COUNT) {
        *overflow = 1;
        return s;
    }
    s.iova = *cur_iova;
    s.backing_offset = *cur_off;
    s.alloc_bytes = aligned;
    *cur_iova += aligned + ZIZHAN_VPU_DEC_GUARD_BYTES;
    *cur_off += aligned;
    ly->all_slices[ly->slice_count++] = s;
    return s;
}

/* Plans 50 page-aligned decode sub-buffers separated by 4 KiB unmapped SMMU guard pages,
 * sized for up to 256x256 coded resolution and up to 20 DPB/RAW output slots
 * (~19.1 MiB for AVC, ~21.2 MiB for HEVC; strictly < 24 MiB kDecodePagesMax). */
ZIZHAN_VPU_INLINE int zizhan_vpu_decode_layout_init_for_codec(ZizhanVpuDecodeLayout *ly,
                                                              uint32_t base_iova,
                                                              uint32_t codec) {
    if (!ly || (base_iova & 4095u) != 0u ||
        base_iova < ZIZHAN_VPU_IOVA_BASE + ZIZHAN_IRIS_UC_REGION_SIZE ||
        (codec != ZIZHAN_HFI_CODEC_DECODE_AVC && codec != ZIZHAN_HFI_CODEC_DECODE_HEVC)) {
        return -1;
    }
    zizhan_vpu_mem_zero_local(ly, sizeof(*ly));
    ly->iova_base = base_iova;
    uint32_t cur_iova = base_iova;
    uint32_t cur_off = 0u;
    int ovf = 0;

    const int is_hevc = (codec == ZIZHAN_HFI_CODEC_DECODE_HEVC) ? 1 : 0;
    const uint32_t max_w = ZIZHAN_VPU_DEC_MAX_CODED_WIDTH;
    const uint32_t max_h = ZIZHAN_VPU_DEC_MAX_CODED_HEIGHT;
    const uint32_t max_dst_w = zizhan_vpu_align_u32(max_w, 128u);
    const uint32_t max_dst_h = zizhan_vpu_align_u32(max_h, 32u);

    const uint32_t persist_sz = is_hevc ? zizhan_vpu_h265d_persist_size()
                                        : zizhan_vpu_h264d_persist_size();
    const uint32_t bin_sz = is_hevc
                                ? zizhan_vpu_h265d_bin_size(max_w, max_h, ZIZHAN_VPU_VPP_PIPES)
                                : zizhan_vpu_h264d_bin_size(max_w, max_h, ZIZHAN_VPU_VPP_PIPES);
    const uint32_t comv_sz =
        is_hevc ? zizhan_vpu_h265d_comv_size(max_w, max_h, ZIZHAN_VPU_DEC_MAX_SLOTS)
                : zizhan_vpu_h264d_comv_size(max_w, max_h, ZIZHAN_VPU_DEC_MAX_SLOTS);
    const uint32_t non_comv_sz =
        is_hevc ? zizhan_vpu_h265d_non_comv_size(max_w, max_h, ZIZHAN_VPU_VPP_PIPES)
                : zizhan_vpu_h264d_non_comv_size(max_w, max_h, ZIZHAN_VPU_VPP_PIPES);
    const uint32_t line_sz =
        is_hevc ? zizhan_vpu_h265d_line_size(max_w, max_h, 1, ZIZHAN_VPU_VPP_PIPES)
                : zizhan_vpu_h264d_line_size(max_w, max_h, 1, ZIZHAN_VPU_VPP_PIPES);

    ly->persist = zizhan_vpu_decode_push_slice(ly, persist_sz, &cur_iova, &cur_off, &ovf);

    for (uint32_t bank = 0u; bank < 2u; ++bank) {
        ly->bin[bank] = zizhan_vpu_decode_push_slice(ly, bin_sz, &cur_iova, &cur_off, &ovf);
        ly->comv[bank] = zizhan_vpu_decode_push_slice(ly, comv_sz, &cur_iova, &cur_off, &ovf);
        ly->non_comv[bank] =
            zizhan_vpu_decode_push_slice(ly, non_comv_sz, &cur_iova, &cur_off, &ovf);
        ly->line[bank] = zizhan_vpu_decode_push_slice(ly, line_sz, &cur_iova, &cur_off, &ovf);
    }

    ly->bitstream = zizhan_vpu_decode_push_slice(
        ly, ZIZHAN_VPU_DEC_BITSTREAM_ALLOC, &cur_iova, &cur_off, &ovf);

    const uint32_t dpb_each = zizhan_vpu_h264d_dpb_qc08c_size(max_dst_w, max_dst_h);
    for (uint32_t i = 0u; i < ZIZHAN_VPU_DEC_MAX_SLOTS; ++i) {
        ly->dpb[i] = zizhan_vpu_decode_push_slice(ly, dpb_each, &cur_iova, &cur_off, &ovf);
    }

    const uint32_t raw_each = zizhan_vpu_h264d_raw_nv12_size(max_dst_w, max_dst_h);
    for (uint32_t i = 0u; i < ZIZHAN_VPU_DEC_MAX_SLOTS; ++i) {
        ly->raw[i] = zizhan_vpu_decode_push_slice(ly, raw_each, &cur_iova, &cur_off, &ovf);
    }

    if (ovf != 0 || ly->slice_count != ZIZHAN_VPU_DEC_SLICE_COUNT) {
        return -1;
    }
    ly->iova_end = cur_iova;
    ly->total_backing_bytes = cur_off;
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_decode_layout_init(ZizhanVpuDecodeLayout *ly, uint32_t base_iova) {
    return zizhan_vpu_decode_layout_init_for_codec(
        ly, base_iova, ZIZHAN_HFI_CODEC_DECODE_AVC);
}

/* Verifies all 50 decode slices lie strictly inside [0x25800000, 0xe0000000), never overlap
 * UC_REGION [uc_iova, uc_iova + uc_bytes), never overlap each other in IOVA or backing offsets,
 * and maintain >= 4 KiB unmapped SMMU guard gaps between distinct buffers. */
ZIZHAN_VPU_INLINE int zizhan_vpu_decode_layout_valid(const ZizhanVpuDecodeLayout *ly,
                                                     uint32_t uc_iova, uint32_t uc_bytes) {
    if (!ly || ly->slice_count != ZIZHAN_VPU_DEC_SLICE_COUNT || ly->total_backing_bytes == 0u ||
        (ly->total_backing_bytes & 4095u) != 0u) {
        return 0;
    }
    if (!zizhan_vpu_iova_range_valid(uc_iova, uc_bytes)) {
        return 0;
    }
    const uint64_t uc_end = (uint64_t)uc_iova + (uint64_t)uc_bytes;
    for (uint32_t i = 0u; i < ly->slice_count; ++i) {
        const ZizhanVpuDecodeSlice *a = &ly->all_slices[i];
        if (!zizhan_vpu_iova_range_valid(a->iova, a->alloc_bytes)) {
            return 0;
        }
        if ((a->backing_offset & 4095u) != 0u ||
            a->backing_offset > ly->total_backing_bytes ||
            a->alloc_bytes > ly->total_backing_bytes - a->backing_offset) {
            return 0;
        }
        const uint64_t a_end = (uint64_t)a->iova + (uint64_t)a->alloc_bytes;
        if ((uint64_t)a->iova < uc_end && a_end > (uint64_t)uc_iova) {
            return 0; /* overlaps HFI queue / SFR UC_REGION */
        }
        for (uint32_t j = 0u; j < i; ++j) {
            const ZizhanVpuDecodeSlice *b = &ly->all_slices[j];
            const uint64_t b_end = (uint64_t)b->iova + (uint64_t)b->alloc_bytes;
            /* Enforce >= 4 KiB unmapped SMMU guard page between every pair of slices */
            if ((uint64_t)a->iova < b_end + ZIZHAN_VPU_DEC_GUARD_BYTES &&
                a_end + ZIZHAN_VPU_DEC_GUARD_BYTES > (uint64_t)b->iova) {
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
    return 1;
}

typedef struct {
    uint64_t iova;
    uint64_t pa;
    uint64_t bytes;
} ZizhanVpuIovaPhysSpan;

/* Splits scattered 4 KiB physical backing pages across all 50 guard-spaced decode IOVA slices,
 * verifying 4 KiB alignment, 36-bit PA bounds, [0x25800000, 0xe0000000) IOVA bounds, and exact
 * byte coverage of every slice. */
ZIZHAN_VPU_INLINE int zizhan_vpu_decode_build_iova_spans(const ZizhanVpuDecodeLayout *ly,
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
    if (!zizhan_vpu_decode_layout_valid(ly, uc_iova, uc_bytes) ||
        !zizhan_vpu_dma_pages_valid(backing_pages, backing_page_count, ly->total_backing_bytes)) {
        return -1;
    }

    uint32_t emitted = 0u;
    uint32_t seg_idx = 0u;
    uint64_t seg_base_off = 0ULL;

    for (uint32_t s = 0u; s < ly->slice_count; ++s) {
        const ZizhanVpuDecodeSlice *sl = &ly->all_slices[s];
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
 * 5. HFI Gen2 Session Packet Builders & Strict Wire Response Parser
 * ========================================================================= */

ZIZHAN_VPU_INLINE void zizhan_vpu_le64_put(uint8_t *dst, uint64_t v) {
    zizhan_vpu_le32_put(dst + 0u, (uint32_t)(v & 0xffffffffULL));
    zizhan_vpu_le32_put(dst + 4u, (uint32_t)(v >> 32));
}

ZIZHAN_VPU_INLINE uint64_t zizhan_vpu_le64_get(const uint8_t *src) {
    return (uint64_t)zizhan_vpu_le32_get(src) |
           ((uint64_t)zizhan_vpu_le32_get(src + 4u) << 32);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_hfi_build_single_pkt(uint8_t *buf, uint32_t capacity,
                                                           uint32_t hdr_session_id,
                                                           uint32_t *io_header_id,
                                                           uint32_t *io_packet_id,
                                                           uint32_t type, uint32_t flags,
                                                           uint32_t payload_info, uint32_t port,
                                                           const uint8_t *payload,
                                                           uint32_t payload_bytes) {
    if (!buf || !io_header_id || !io_packet_id || (payload_bytes & 3u) != 0u ||
        (payload_bytes > 0u && !payload) ||
        payload_bytes > ZIZHAN_IRIS_CORE_PKT_SIZE - 64u) {
        return 0u;
    }
    const uint32_t pkt_sz = 32u + payload_bytes;
    const uint32_t total = 32u + pkt_sz;
    if (total > capacity || total > ZIZHAN_IRIS_CORE_PKT_SIZE) {
        return 0u;
    }
    zizhan_vpu_hfi_write_header(buf, total, hdr_session_id, (*io_header_id)++, 1u);
    zizhan_vpu_mem_zero_local(buf + 32u, 32u);
    zizhan_vpu_le32_put(buf + 32u + 0x00u, pkt_sz);
    zizhan_vpu_le32_put(buf + 32u + 0x04u, type);
    zizhan_vpu_le32_put(buf + 32u + 0x08u, flags);
    zizhan_vpu_le32_put(buf + 32u + 0x0cu, payload_info);
    zizhan_vpu_le32_put(buf + 32u + 0x10u, port);
    zizhan_vpu_le32_put(buf + 32u + 0x14u, (*io_packet_id)++);
    if (payload_bytes > 0u) {
        zizhan_vpu_mem_copy_local(buf + 64u, payload, payload_bytes);
    }
    return total;
}

ZIZHAN_VPU_INLINE void zizhan_vpu_hfi_encode_buffer(uint8_t out_raw[64],
                                                    const struct zizhan_hfi_buffer *b) {
    zizhan_vpu_mem_zero_local(out_raw, 64u);
    zizhan_vpu_le32_put(out_raw + 0x00u, b->type);
    zizhan_vpu_le32_put(out_raw + 0x04u, b->index);
    zizhan_vpu_le64_put(out_raw + 0x08u, b->base_address);
    zizhan_vpu_le32_put(out_raw + 0x10u, b->addr_offset);
    zizhan_vpu_le32_put(out_raw + 0x14u, b->buffer_size);
    zizhan_vpu_le32_put(out_raw + 0x18u, b->data_offset);
    zizhan_vpu_le32_put(out_raw + 0x1cu, b->data_size);
    zizhan_vpu_le64_put(out_raw + 0x20u, b->timestamp);
    zizhan_vpu_le32_put(out_raw + 0x28u, b->flags);
}

ZIZHAN_VPU_INLINE void zizhan_vpu_hfi_decode_buffer(const uint8_t in_raw[64],
                                                    struct zizhan_hfi_buffer *b) {
    zizhan_vpu_mem_zero_local(b, sizeof(*b));
    b->type = zizhan_vpu_le32_get(in_raw + 0x00u);
    b->index = zizhan_vpu_le32_get(in_raw + 0x04u);
    b->base_address = zizhan_vpu_le64_get(in_raw + 0x08u);
    b->addr_offset = zizhan_vpu_le32_get(in_raw + 0x10u);
    b->buffer_size = zizhan_vpu_le32_get(in_raw + 0x14u);
    b->data_offset = zizhan_vpu_le32_get(in_raw + 0x18u);
    b->data_size = zizhan_vpu_le32_get(in_raw + 0x1cu);
    b->timestamp = zizhan_vpu_le64_get(in_raw + 0x20u);
    b->flags = zizhan_vpu_le32_get(in_raw + 0x28u);
}

/* Validates HFI Gen2 message framing and per-packet payload_info minimum sizes, including
 * 64-byte HFI_CMD_BUFFER structure payloads and 64-bit packed properties. */
ZIZHAN_VPU_INLINE int zizhan_vpu_hfi_session_msg_valid(const uint8_t *msg, uint32_t buf_len) {
    if (!zizhan_vpu_hfi_validate_message(msg, buf_len)) {
        return 0;
    }
    const uint32_t msg_sz = zizhan_vpu_le32_get(msg + 0x00u);
    const uint32_t num_pkts = zizhan_vpu_le32_get(msg + 0x1cu);
    uint32_t off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        const uint32_t payload_info = zizhan_vpu_le32_get(p + 0x0cu);
        const uint32_t pay_len = pkt_sz - 32u;
        uint32_t min_len = 0u;
        if (payload_info == ZIZHAN_HFI_PAYLOAD_U32 ||
            payload_info == ZIZHAN_HFI_PAYLOAD_S32 ||
            payload_info == ZIZHAN_HFI_PAYLOAD_Q16 ||
            payload_info == ZIZHAN_HFI_PAYLOAD_U32_ENUM ||
            payload_info == ZIZHAN_HFI_PAYLOAD_32_PACKED) {
            min_len = 4u;
        } else if (payload_info == ZIZHAN_HFI_PAYLOAD_U64 ||
                   payload_info == ZIZHAN_HFI_PAYLOAD_S64 ||
                   payload_info == ZIZHAN_HFI_PAYLOAD_64_PACKED) {
            min_len = 8u;
        } else if (payload_info == ZIZHAN_HFI_PAYLOAD_U32_ARRAY ||
                   payload_info == ZIZHAN_HFI_PAYLOAD_S32_ARRAY) {
            min_len = 4u;
            if ((pay_len & 3u) != 0u) {
                return 0;
            }
        } else if (payload_info == ZIZHAN_HFI_PAYLOAD_STRUCTURE &&
                   pkt_type == ZIZHAN_HFI_CMD_BUFFER) {
            min_len = 64u;
        }
        if (pay_len < min_len) {
            return 0;
        }
        off += pkt_sz;
    }
    return 1;
}

/* =========================================================================
 * 6. NV12 Sentinel Pre-Fill & Decoded Pixel Verification (No bzero/dc zva)
 * ========================================================================= */

ZIZHAN_VPU_INLINE void zizhan_vpu_nv12_fill_sentinel(volatile uint8_t *dst, size_t bytes,
                                                     uint8_t sentinel) {
    if (!dst || bytes == 0u) {
        return;
    }
    while (bytes > 0u && (((uintptr_t)dst & 7u) != 0u)) {
        *dst = sentinel;
        ++dst;
        --bytes;
    }
    const uint64_t pat8 = (uint64_t)sentinel * 0x0101010101010101ULL;
    volatile uint64_t *w64 = (volatile uint64_t *)(uintptr_t)dst;
    const size_t words = bytes >> 3;
    for (size_t i = 0u; i < words; ++i) {
        w64[i] = pat8;
    }
    volatile uint8_t *tail = dst + (words << 3);
    const size_t rem = bytes & 7u;
    for (size_t i = 0u; i < rem; ++i) {
        tail[i] = sentinel;
    }
    zizhan_vpu_fence_seq_cst();
}

typedef struct {
    uint32_t width;
    uint32_t height;
    uint32_t y_stride;
    uint32_t y_scanlines;
    uint32_t filled_bytes;
    uint32_t data_offset;
    uint32_t sentinel_remaining;
    uint32_t active_bytes;
    uint32_t y_avg;
    uint32_t u_avg;
    uint32_t v_avg;
    uint32_t y_med;
    uint32_t u_med;
    uint32_t v_med;
    uint8_t y_min;
    uint8_t y_max;
    uint8_t u_min;
    uint8_t u_max;
    uint8_t v_min;
    uint8_t v_max;
} ZizhanVpuNv12VerifyReport;

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_hist_median(const uint32_t hist[256], uint32_t total) {
    if (total == 0u) {
        return 0u;
    }
    const uint32_t target = total / 2u;
    uint32_t acc = 0u;
    for (uint32_t v = 0u; v < 256u; ++v) {
        acc += hist[v];
        if (acc > target) {
            return v;
        }
    }
    return 255u;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_abs_diff_u32(uint32_t a, uint32_t b) {
    return (a >= b) ? (a - b) : (b - a);
}

/* Verifies that hardware DMA overwrote the 0xA5 sentinel inside the Linear NV12 buffer and that
 * both mean and median Y/U/V samples lie within +-tolerance of expected solid color values.
 * Scratch histograms live in caller-owned heap storage to keep kernel stack usage minimal. */
ZIZHAN_VPU_INLINE int zizhan_vpu_nv12_verify_solid(const volatile uint8_t *raw_va,
                                                   uint32_t raw_alloc_bytes,
                                                   uint32_t data_offset,
                                                   uint32_t data_size,
                                                   uint32_t dst_w,
                                                   uint32_t dst_h,
                                                   uint32_t crop_left,
                                                   uint32_t crop_top,
                                                   uint32_t crop_w,
                                                   uint32_t crop_h,
                                                   uint8_t sentinel,
                                                   uint8_t exp_y,
                                                   uint8_t exp_u,
                                                   uint8_t exp_v,
                                                   uint32_t tolerance,
                                                   uint32_t hist_scratch[3][256],
                                                   ZizhanVpuNv12VerifyReport *out) {
    if (!raw_va || !hist_scratch || !out) {
        return -1;
    }
    zizhan_vpu_mem_zero_local(out, sizeof(*out));
    zizhan_vpu_mem_zero_local(hist_scratch, sizeof(uint32_t) * 3u * 256u);

    if (crop_w < 64u || crop_h < 64u || (crop_w & 1u) != 0u || (crop_h & 1u) != 0u ||
        (crop_left & 1u) != 0u || (crop_top & 1u) != 0u ||
        dst_w > ZIZHAN_VPU_DEC_MAX_CODED_WIDTH || dst_h > ZIZHAN_VPU_DEC_MAX_CODED_HEIGHT ||
        crop_left > dst_w || crop_w > dst_w - crop_left ||
        crop_top > dst_h || crop_h > dst_h - crop_top) {
        return -2;
    }

    const uint32_t y_stride = zizhan_vpu_align_u32(dst_w, 128u);
    const uint32_t uv_stride = zizhan_vpu_align_u32(dst_w, 128u);
    const uint32_t y_scanlines = zizhan_vpu_align_u32(dst_h, 32u);
    const uint32_t chroma_rows_needed = (crop_top + crop_h) / 2u;
    const uint32_t min_bytes = y_stride * y_scanlines + uv_stride * chroma_rows_needed;

    if (data_size == 0u || data_offset > raw_alloc_bytes ||
        data_size > raw_alloc_bytes - data_offset || data_size < min_bytes) {
        return -3;
    }

    zizhan_vpu_fence_seq_cst();
    const volatile uint8_t *luma = raw_va + data_offset;
    const volatile uint8_t *chroma = luma + y_stride * y_scanlines;

    uint64_t y_sum = 0ULL;
    uint64_t u_sum = 0ULL;
    uint64_t v_sum = 0ULL;
    uint32_t sentinel_hits = 0u;

    uint8_t y_min = 255u;
    uint8_t y_max = 0u;
    uint8_t u_min = 255u;
    uint8_t u_max = 0u;
    uint8_t v_min = 255u;
    uint8_t v_max = 0u;

    for (uint32_t r = 0u; r < crop_h; ++r) {
        const volatile uint8_t *row = luma + (crop_top + r) * y_stride + crop_left;
        for (uint32_t c = 0u; c < crop_w; ++c) {
            const uint8_t yv = row[c];
            if (yv == sentinel) {
                ++sentinel_hits;
            }
            if (yv < y_min) {
                y_min = yv;
            }
            if (yv > y_max) {
                y_max = yv;
            }
            y_sum += yv;
            hist_scratch[0][yv]++;
        }
    }

    const uint32_t uv_w = crop_w / 2u;
    const uint32_t uv_h = crop_h / 2u;
    for (uint32_t r = 0u; r < uv_h; ++r) {
        const volatile uint8_t *row = chroma + ((crop_top / 2u) + r) * uv_stride + crop_left;
        for (uint32_t c = 0u; c < uv_w; ++c) {
            const uint8_t uv_u = row[2u * c];
            const uint8_t uv_v = row[2u * c + 1u];
            if (uv_u == sentinel) {
                ++sentinel_hits;
            }
            if (uv_v == sentinel) {
                ++sentinel_hits;
            }
            if (uv_u < u_min) {
                u_min = uv_u;
            }
            if (uv_u > u_max) {
                u_max = uv_u;
            }
            if (uv_v < v_min) {
                v_min = uv_v;
            }
            if (uv_v > v_max) {
                v_max = uv_v;
            }
            u_sum += uv_u;
            v_sum += uv_v;
            hist_scratch[1][uv_u]++;
            hist_scratch[2][uv_v]++;
        }
    }

    const uint32_t y_cnt = crop_w * crop_h;
    const uint32_t uv_cnt = uv_w * uv_h;
    const uint32_t active_bytes = y_cnt + 2u * uv_cnt;

    out->width = crop_w;
    out->height = crop_h;
    out->y_stride = y_stride;
    out->y_scanlines = y_scanlines;
    out->filled_bytes = data_size;
    out->data_offset = data_offset;
    out->sentinel_remaining = sentinel_hits;
    out->active_bytes = active_bytes;
    out->y_avg = (uint32_t)((y_sum + (y_cnt / 2u)) / y_cnt);
    out->u_avg = (uint32_t)((u_sum + (uv_cnt / 2u)) / uv_cnt);
    out->v_avg = (uint32_t)((v_sum + (uv_cnt / 2u)) / uv_cnt);
    out->y_med = zizhan_vpu_hist_median(hist_scratch[0], y_cnt);
    out->u_med = zizhan_vpu_hist_median(hist_scratch[1], uv_cnt);
    out->v_med = zizhan_vpu_hist_median(hist_scratch[2], uv_cnt);
    out->y_min = y_min;
    out->y_max = y_max;
    out->u_min = u_min;
    out->u_max = u_max;
    out->v_min = v_min;
    out->v_max = v_max;

    /* Reject untouched sentinel buffers (>= 1/16 bytes still equal to 0xA5) */
    if (sentinel_hits * 16u >= active_bytes) {
        return -4;
    }
    if (zizhan_vpu_abs_diff_u32(out->y_avg, exp_y) > tolerance ||
        zizhan_vpu_abs_diff_u32(out->u_avg, exp_u) > tolerance ||
        zizhan_vpu_abs_diff_u32(out->v_avg, exp_v) > tolerance ||
        zizhan_vpu_abs_diff_u32(out->y_med, exp_y) > tolerance ||
        zizhan_vpu_abs_diff_u32(out->u_med, exp_u) > tolerance ||
        zizhan_vpu_abs_diff_u32(out->v_med, exp_v) > tolerance) {
        return -5;
    }
    return 0;
}

/* =========================================================================
 * 7. Bounded Single-Frame H.264 Decode Session State Machine (probe=3)
 * ========================================================================= */

enum ZizhanVpuDecodeErr {
    ZIZHAN_VPU_DEC_OK = 0,
    ZIZHAN_VPU_DEC_ERR_ARG = -1,
    ZIZHAN_VPU_DEC_ERR_BITSTREAM = -2,
    ZIZHAN_VPU_DEC_ERR_LAYOUT = -3,
    ZIZHAN_VPU_DEC_ERR_CMD_WRITE = -4,
    ZIZHAN_VPU_DEC_ERR_HFI_PROTO = -5,
    ZIZHAN_VPU_DEC_ERR_SYS_ERR = -6,
    ZIZHAN_VPU_DEC_ERR_SESSION_ERR = -7,
    ZIZHAN_VPU_DEC_ERR_UNSUPPORTED_STREAM = -8,
    ZIZHAN_VPU_DEC_ERR_TIMEOUT = -9,
    ZIZHAN_VPU_DEC_ERR_FRAME_CORRUPT = -10,
    ZIZHAN_VPU_DEC_ERR_BUF_BOUNDS = -11,
    ZIZHAN_VPU_DEC_ERR_PIXEL_VERIFY = -12,
    ZIZHAN_VPU_DEC_ERR_CLOSE = -13
};

enum ZizhanVpuDecodeStage {
    ZIZHAN_VPU_DEC_STAGE_NONE = 0,
    ZIZHAN_VPU_DEC_STAGE_OPEN_INPUT = 1,
    ZIZHAN_VPU_DEC_STAGE_WAIT_IPSC = 2,
    ZIZHAN_VPU_DEC_STAGE_START_OUTPUT = 3,
    ZIZHAN_VPU_DEC_STAGE_WAIT_FRAME = 4,
    ZIZHAN_VPU_DEC_STAGE_VERIFY_PIXELS = 5,
    ZIZHAN_VPU_DEC_STAGE_STOP_CLOSE = 6,
    ZIZHAN_VPU_DEC_STAGE_DONE = 7
};

typedef struct {
    uint32_t bitstream_resolution;
    uint32_t crop_offsets[2];
    uint32_t bit_depth;
    uint32_t coded_frames;
    uint32_t fw_min_count;
    uint32_t pic_order_cnt;
    uint32_t color_info;
    uint32_t profile;
    uint32_t level;
    uint32_t tier;
} ZizhanVpuSubcrParams;

/* Held inside heap-allocated Probe2Runtime (NEVER on a 16 KiB kernel stack). */
typedef struct {
    uint32_t codec;
    uint32_t stage;
    int result_code;
    int close_rc;

    uint32_t session_id;
    uint32_t src_width;
    uint32_t src_height;
    uint32_t dst_width;
    uint32_t dst_height;
    uint32_t crop_left;
    uint32_t crop_top;
    uint32_t crop_width;
    uint32_t crop_height;
    uint32_t output_min_count;
    uint32_t queued_dpb_count;
    uint32_t queued_raw_count;
    uint32_t raw_buf_size;

    uint32_t bank_bin_sz[2];
    uint32_t bank_comv_sz[2];
    uint32_t bank_non_comv_sz[2];
    uint32_t bank_line_sz[2];
    int bank_queued[2];

    int session_opened;
    int open_acked;
    int start_bitstream_acked;
    int resume_acked;
    int subscribe_raw_ack_count;
    int start_raw_acked;
    int input_started;
    int output_started;
    int ipsc_received;
    int input_paused;
    int drain_sent;
    int drain_acked;
    int drain_last_seen;
    int input_done_count;
    int release_cmd_ack_count;
    int release_done_count;
    int output_done;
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

    ZizhanVpuSubcrParams src_subcr;
    ZizhanVpuNv12VerifyReport verify;

    uint8_t cmd_buf[256];
    uint8_t msg_buf[ZIZHAN_IRIS_CORE_PKT_SIZE];
    uint32_t hist_scratch[3][256];
} ZizhanVpuDecodeState;

typedef struct {
    uint32_t codec; /* 0 or ZIZHAN_HFI_CODEC_DECODE_AVC -> AVC; ZIZHAN_HFI_CODEC_DECODE_HEVC -> HEVC */
    const ZizhanVpuDecodeLayout *layout;
    volatile uint8_t *decode_backing_va;
    uint32_t decode_backing_bytes;
    uint32_t uc_iova;
    uint32_t uc_bytes;

    const uint8_t *bitstream;
    uint32_t bitstream_bytes;
    uint8_t expected_y;
    uint8_t expected_u;
    uint8_t expected_v;
    uint32_t pixel_tolerance;

    uint32_t ipsc_poll_limit;
    uint32_t frame_poll_limit;
    uint32_t close_poll_limit;

    ZizhanVpuMmioOps vidc_io;
    void (*poll_pause_us)(void *context, uint32_t us);
    void *pause_context;
} ZizhanVpuDecodeRequest;

ZIZHAN_VPU_INLINE int zizhan_vpu_dec_send_pkt(volatile uint8_t *uc_va,
                                              ZizhanVpuDecodeState *st,
                                              uint32_t hdr_session_id,
                                              uint32_t *io_hdr_id,
                                              uint32_t *io_pkt_id,
                                              uint32_t type,
                                              uint32_t flags,
                                              uint32_t payload_info,
                                              uint32_t port,
                                              const void *payload,
                                              uint32_t payload_bytes) {
    const uint32_t n = zizhan_vpu_hfi_build_single_pkt(
        st->cmd_buf, sizeof(st->cmd_buf), hdr_session_id, io_hdr_id, io_pkt_id,
        type, flags, payload_info, port, (const uint8_t *)payload, payload_bytes);
    if (n == 0u || !zizhan_vpu_hfi_session_msg_valid(st->cmd_buf, n)) {
        return ZIZHAN_VPU_DEC_ERR_CMD_WRITE;
    }
    if (zizhan_vpu_queue_write(uc_va, st->cmd_buf, n) != 0) {
        return ZIZHAN_VPU_DEC_ERR_CMD_WRITE;
    }
    return ZIZHAN_VPU_DEC_OK;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_dec_send_u32(volatile uint8_t *uc_va,
                                              ZizhanVpuDecodeState *st,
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
    return zizhan_vpu_dec_send_pkt(uc_va, st, hdr_session_id, io_hdr_id, io_pkt_id,
                                   type, flags, payload_info, port, raw, 4u);
}

ZIZHAN_VPU_INLINE int zizhan_vpu_dec_send_u32x2(volatile uint8_t *uc_va,
                                                ZizhanVpuDecodeState *st,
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
    return zizhan_vpu_dec_send_pkt(uc_va, st, st->session_id, io_hdr_id, io_pkt_id,
                                   type, ZIZHAN_HFI_HOST_FLAGS_NONE, payload_info, port, raw, 8u);
}

ZIZHAN_VPU_INLINE void zizhan_vpu_dec_latch_error(ZizhanVpuDecodeState *st,
                                                  uint32_t pkt_type,
                                                  uint32_t err_code) {
    if (st && st->fail_stage == 0u) {
        st->fail_stage = (st->stage != 0u) ? st->stage : 1u;
        st->first_error_pkt_type = pkt_type;
        st->first_error_code = err_code;
    }
}

ZIZHAN_VPU_INLINE void zizhan_vpu_dec_latch_buf_error(ZizhanVpuDecodeState *st,
                                                      const uint8_t *pkt,
                                                      uint32_t pkt_sz) {
    if (st && st->first_err_buf_type == 0u && pkt && pkt_sz >= 96u) {
        struct zizhan_hfi_buffer b;
        zizhan_vpu_hfi_decode_buffer(pkt + 32u, &b);
        st->first_err_buf_type = b.type;
        st->first_err_buf_flags = b.flags;
    }
}

/* Extracts the printable SFR assertion tail beyond the 78-byte firmware image version prefix
 * ("14:video-firmware.2.4-... PROD :pwlabld78 Err_Fatal - <file>:<line>:..."), preserving full
 * diagnostic context within XNU's <220-byte single-line IOLog budget. */
ZIZHAN_VPU_INLINE void zizhan_vpu_extract_sfr_tail(const volatile uint8_t *sfr_va,
                                                   const char *fw_version,
                                                   char out_tail[160]) {
    if (!out_tail) {
        return;
    }
    out_tail[0] = '\0';
    if (!sfr_va) {
        return;
    }
    uint8_t hdr[4];
    for (uint32_t i = 0u; i < 4u; ++i) {
        hdr[i] = sfr_va[i];
    }
    uint32_t total = zizhan_vpu_le32_get(hdr);
    if (total <= 4u) {
        return;
    }
    if (total > ZIZHAN_IRIS_SFR_SIZE) {
        total = ZIZHAN_IRIS_SFR_SIZE;
    }
    const uint32_t max_scan = ((total - 4u) < 384u) ? (total - 4u) : 384u;
    uint32_t msg_len = 0u;
    while (msg_len < max_scan && sfr_va[4u + msg_len] != 0u) {
        ++msg_len;
    }
    if (msg_len == 0u) {
        return;
    }

    uint32_t start_idx = 0u;
    if (fw_version && fw_version[0] != '\0') {
        uint32_t ver_len = 0u;
        while (ver_len < 128u && fw_version[ver_len] != '\0') {
            ++ver_len;
        }
        if (ver_len > 0u && msg_len >= ver_len) {
            int match = 1;
            for (uint32_t k = 0u; k < ver_len; ++k) {
                if (sfr_va[4u + k] != (uint8_t)fw_version[k]) {
                    match = 0;
                    break;
                }
            }
            if (match) {
                start_idx = ver_len;
            }
        }
    }
    if (start_idx == 0u && msg_len > 64u) {
        const char pfx[] = "14:video-firmware.";
        int has_pfx = 1;
        for (uint32_t k = 0u; k < (uint32_t)(sizeof(pfx) - 1u); ++k) {
            if (sfr_va[4u + k] != (uint8_t)pfx[k]) {
                has_pfx = 0;
                break;
            }
        }
        if (has_pfx) {
            start_idx = 64u;
            for (uint32_t k = 48u; k + 9u <= msg_len; ++k) {
                if (sfr_va[4u + k + 0u] == (uint8_t)'E' &&
                    sfr_va[4u + k + 1u] == (uint8_t)'r' &&
                    sfr_va[4u + k + 2u] == (uint8_t)'r' &&
                    sfr_va[4u + k + 3u] == (uint8_t)'_') {
                    start_idx = k;
                    break;
                }
            }
        }
    }
    while (start_idx < msg_len && sfr_va[4u + start_idx] == (uint8_t)' ') {
        ++start_idx;
    }

    uint32_t pos = 0u;
    for (uint32_t i = start_idx; i < msg_len && pos < 159u; ++i) {
        const uint8_t c = sfr_va[4u + i];
        if (c == (uint8_t)'"') {
            out_tail[pos++] = '\'';
        } else if (c >= 0x20u && c <= 0x7eu) {
            out_tail[pos++] = (char)c;
        } else {
            out_tail[pos++] = ' ';
        }
    }
    out_tail[pos] = '\0';
}

ZIZHAN_VPU_INLINE int zizhan_vpu_dec_send_buffer(volatile uint8_t *uc_va,
                                                 ZizhanVpuDecodeState *st,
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
    /* Note: SM8475 vpu20_4v.mbn (VPU2 Gen2, vDec_SetProperty_c2 jump table 0x03000100..0x03000177)
     * does NOT support SM8550 VPU3's HFI_PROP_COMV_BUFFER_COUNT (0x03000193) and derives COMV
     * buffer count directly from HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT (cf. msm_vdec.c). */
    struct zizhan_hfi_buffer b;
    zizhan_vpu_mem_zero_local(&b, sizeof(b));
    b.type = buf_type;
    b.index = index;
    b.base_address = (uint64_t)iova;
    b.buffer_size = (buf_type == ZIZHAN_HFI_BUFFER_BITSTREAM)
                        ? zizhan_vpu_align_u32(buf_size, 256u)
                        : buf_size;
    b.data_offset = data_offset;
    b.data_size = data_size;
    b.timestamp = timestamp;
    b.flags = ZIZHAN_HFI_BUF_HOST_FLAGS_CB_NON_SECURE |
              (release ? ZIZHAN_HFI_BUF_HOST_FLAG_RELEASE : 0u);

    uint8_t raw[64];
    zizhan_vpu_hfi_encode_buffer(raw, &b);
    const uint32_t flags = release
                               ? (ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                                  ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED)
                               : ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED;
    return zizhan_vpu_dec_send_pkt(uc_va, st, st->session_id, io_hdr_id, io_pkt_id,
                                   ZIZHAN_HFI_CMD_BUFFER, flags, ZIZHAN_HFI_PAYLOAD_STRUCTURE,
                                   port, raw, 64u);
}

ZIZHAN_VPU_INLINE int zizhan_vpu_dec_is_hevc(uint32_t codec) {
    return (codec == ZIZHAN_HFI_CODEC_DECODE_HEVC) ? 1 : 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_dec_queue_input_internals(volatile uint8_t *uc_va,
                                                           ZizhanVpuDecodeState *st,
                                                           const ZizhanVpuDecodeLayout *ly,
                                                           uint32_t bank,
                                                           int release,
                                                           uint32_t *io_hdr_id,
                                                           uint32_t *io_pkt_id) {
    if (!st || !ly || bank >= 2u) {
        return ZIZHAN_VPU_DEC_ERR_ARG;
    }
    uint32_t bin_sz = 0u;
    uint32_t comv_sz = 0u;
    uint32_t non_comv_sz = 0u;
    uint32_t line_sz = 0u;

    if (release) {
        /* SM8475 vpu20_4v.mbn vDec_QBuf (0x36a8d..0x370e4) checks BOTH base_address AND
         * buffer_size against the exact signature stored when the internal buffer was originally
         * registered. Recomputing comv_sz after FirstIpsc updates output_min_count triggers
         * "Releasing error: buffer %x signature mismatch" -> 0x04000003 (HFI_ERROR_FATAL). */
        if (!st->bank_queued[bank]) {
            return ZIZHAN_VPU_DEC_ERR_ARG;
        }
        bin_sz = st->bank_bin_sz[bank];
        comv_sz = st->bank_comv_sz[bank];
        non_comv_sz = st->bank_non_comv_sz[bank];
        line_sz = st->bank_line_sz[bank];
    } else {
        if (zizhan_vpu_dec_is_hevc(st->codec)) {
            bin_sz = zizhan_vpu_h265d_bin_size(
                st->src_width, st->src_height, ZIZHAN_VPU_VPP_PIPES);
            comv_sz = zizhan_vpu_h265d_comv_size(
                st->src_width, st->src_height, st->output_min_count);
            non_comv_sz = zizhan_vpu_h265d_non_comv_size(
                st->src_width, st->src_height, ZIZHAN_VPU_VPP_PIPES);
            line_sz = zizhan_vpu_h265d_line_size(
                st->src_width, st->src_height, 1, ZIZHAN_VPU_VPP_PIPES);
        } else {
            bin_sz = zizhan_vpu_h264d_bin_size(
                st->src_width, st->src_height, ZIZHAN_VPU_VPP_PIPES);
            comv_sz = zizhan_vpu_h264d_comv_size(
                st->src_width, st->src_height, st->output_min_count);
            non_comv_sz = zizhan_vpu_h264d_non_comv_size(
                st->src_width, st->src_height, ZIZHAN_VPU_VPP_PIPES);
            line_sz = zizhan_vpu_h264d_line_size(
                st->src_width, st->src_height, 1, ZIZHAN_VPU_VPP_PIPES);
        }

        if (bin_sz == 0u || bin_sz > ly->bin[bank].alloc_bytes ||
            comv_sz == 0u || comv_sz > ly->comv[bank].alloc_bytes ||
            non_comv_sz == 0u || non_comv_sz > ly->non_comv[bank].alloc_bytes ||
            line_sz == 0u || line_sz > ly->line[bank].alloc_bytes) {
            return ZIZHAN_VPU_DEC_ERR_UNSUPPORTED_STREAM;
        }
        st->bank_bin_sz[bank] = bin_sz;
        st->bank_comv_sz[bank] = comv_sz;
        st->bank_non_comv_sz[bank] = non_comv_sz;
        st->bank_line_sz[bank] = line_sz;
        st->bank_queued[bank] = 1;
    }

    int r = zizhan_vpu_dec_send_buffer(
        uc_va, st, io_hdr_id, io_pkt_id, ZIZHAN_HFI_PORT_BITSTREAM,
        ZIZHAN_HFI_BUFFER_BIN, 0u, ly->bin[bank].iova, bin_sz, 0u, 0u, 0ULL, release);
    if (r == ZIZHAN_VPU_DEC_OK) {
        r = zizhan_vpu_dec_send_buffer(
            uc_va, st, io_hdr_id, io_pkt_id, ZIZHAN_HFI_PORT_BITSTREAM,
            ZIZHAN_HFI_BUFFER_COMV, 0u, ly->comv[bank].iova, comv_sz, 0u, 0u, 0ULL, release);
    }
    if (r == ZIZHAN_VPU_DEC_OK) {
        r = zizhan_vpu_dec_send_buffer(
            uc_va, st, io_hdr_id, io_pkt_id, ZIZHAN_HFI_PORT_BITSTREAM,
            ZIZHAN_HFI_BUFFER_NON_COMV, 0u, ly->non_comv[bank].iova,
            non_comv_sz, 0u, 0u, 0ULL, release);
    }
    if (r == ZIZHAN_VPU_DEC_OK) {
        r = zizhan_vpu_dec_send_buffer(
            uc_va, st, io_hdr_id, io_pkt_id, ZIZHAN_HFI_PORT_BITSTREAM,
            ZIZHAN_HFI_BUFFER_LINE, 0u, ly->line[bank].iova, line_sz, 0u, 0u, 0ULL, release);
    }
    if (release && r == ZIZHAN_VPU_DEC_OK) {
        st->bank_queued[bank] = 0;
    }
    return r;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_dec_stage_for_res(uint32_t w, uint32_t h) {
    const uint32_t mbs = zizhan_vpu_div_round_up_u32(w, 16u) * zizhan_vpu_div_round_up_u32(h, 16u);
    const uint32_t ref_mbs = (1280u / 16u) * (720u / 16u);
    return (mbs < ref_mbs && w < 1280u && h < 1280u) ? ZIZHAN_HFI_STAGE_1 : ZIZHAN_HFI_STAGE_2;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_dec_subscribe_u32_list(volatile uint8_t *uc_va,
                                                        ZizhanVpuDecodeState *st,
                                                        uint32_t *io_hdr_id,
                                                        uint32_t *io_pkt_id,
                                                        uint32_t port,
                                                        uint32_t mode,
                                                        const uint32_t *props,
                                                        uint32_t prop_count) {
    if (prop_count > 16u) {
        return ZIZHAN_VPU_DEC_ERR_ARG;
    }
    uint8_t raw[4u * 17u];
    zizhan_vpu_le32_put(raw, mode);
    for (uint32_t i = 0u; i < prop_count; ++i) {
        zizhan_vpu_le32_put(raw + 4u * (i + 1u), props[i]);
    }
    return zizhan_vpu_dec_send_pkt(
        uc_va, st, st->session_id, io_hdr_id, io_pkt_id,
        ZIZHAN_HFI_CMD_SUBSCRIBE_MODE,
        ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
        ZIZHAN_HFI_PAYLOAD_U32_ARRAY, port, raw, (prop_count + 1u) * 4u);
}

ZIZHAN_VPU_INLINE void zizhan_vpu_dec_init_src_subcr_defaults(ZizhanVpuDecodeState *st) {
    st->src_subcr.bitstream_resolution = (st->src_width << 16) | st->src_height;
    st->src_subcr.crop_offsets[0] = (st->crop_left << 16) | st->crop_top;
    st->src_subcr.crop_offsets[1] =
        ((st->src_width - st->crop_width) << 16) | (st->src_height - st->crop_height);
    st->src_subcr.bit_depth = ZIZHAN_HFI_BIT_DEPTH_8;
    st->src_subcr.coded_frames = ZIZHAN_HFI_BITMASK_FRAME_MBS_ONLY_FLAG;
    st->src_subcr.fw_min_count = st->output_min_count;
    st->src_subcr.pic_order_cnt = 0u;
    st->src_subcr.color_info = ZIZHAN_HFI_DEFAULT_COLOR_INFO;
    if (zizhan_vpu_dec_is_hevc(st->codec)) {
        st->src_subcr.profile = ZIZHAN_HFI_H265_PROFILE_MAIN;
        st->src_subcr.level = ZIZHAN_HFI_H265_LEVEL_5;
        st->src_subcr.tier = ZIZHAN_HFI_H265_TIER_HIGH;
    } else {
        st->src_subcr.profile = ZIZHAN_HFI_H264_PROFILE_HIGH;
        st->src_subcr.level = ZIZHAN_HFI_H264_LEVEL_5_1;
        st->src_subcr.tier = 1u;
    }
}

/* Parses a single HFI Gen2 message from MSG_Q following iris_hfi_gen2_response.c range order
 * (system error -> session error -> information -> properties -> commands) with strict bounds. */
ZIZHAN_VPU_INLINE int zizhan_vpu_hfi_parse_session_response(const uint8_t *msg,
                                                            uint32_t msg_len,
                                                            const ZizhanVpuDecodeLayout *ly,
                                                            ZizhanVpuDecodeState *st) {
    if (!ly || !st || !zizhan_vpu_hfi_session_msg_valid(msg, msg_len)) {
        if (st) {
            zizhan_vpu_dec_latch_error(
                st, st->last_rx_pkt_type, (uint32_t)(-ZIZHAN_VPU_DEC_ERR_HFI_PROTO));
        }
        return ZIZHAN_VPU_DEC_ERR_HFI_PROTO;
    }
    const uint32_t msg_sz = zizhan_vpu_le32_get(msg + 0x00u);
    const uint32_t hdr_sid = zizhan_vpu_le32_get(msg + 0x04u);
    const uint32_t num_pkts = zizhan_vpu_le32_get(msg + 0x1cu);

    /* Count all valid incoming HFI packets for diagnostic observability */
    uint32_t off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        st->rx_pkt_count++;
        st->last_rx_pkt_type = pkt_type;
        off += pkt_sz;
    }

    /* Pass 0: check for system-level errors on any session_id */
    off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        const uint32_t pkt_flags = zizhan_vpu_le32_get(p + 0x08u);
        if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SYSTEM_ERROR) != 0u ||
            (pkt_type > ZIZHAN_HFI_SYSTEM_ERROR_BEGIN && pkt_type < ZIZHAN_HFI_SYSTEM_ERROR_END)) {
            st->sys_error = 1;
            st->hfi_error_code = pkt_type;
            zizhan_vpu_dec_latch_error(st, pkt_type, pkt_type);
            return ZIZHAN_VPU_DEC_ERR_SYS_ERR;
        }
        off += pkt_sz;
    }

    if (hdr_sid != st->session_id && hdr_sid != 0u) {
        zizhan_vpu_dec_latch_error(
            st, st->last_rx_pkt_type, (uint32_t)(-ZIZHAN_VPU_DEC_ERR_HFI_PROTO));
        return ZIZHAN_VPU_DEC_ERR_HFI_PROTO;
    }

    /* Reset per-message frame_info flags unless output_done was already latched */
    int msg_data_corrupt = 0;
    int msg_overflow = 0;
    uint32_t msg_pic_type = st->picture_type;

    /* Pass 1: if SETTINGS_CHANGE on BITSTREAM is present, seed defaults before reading props */
    off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        const uint32_t pkt_port = zizhan_vpu_le32_get(p + 0x10u);
        if (pkt_type == ZIZHAN_HFI_CMD_SETTINGS_CHANGE && pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
            zizhan_vpu_dec_init_src_subcr_defaults(st);
            break;
        }
        off += pkt_sz;
    }

    /* Pass 2: explicit session error packets first (names the true error reason, while also
     * recording any companion failed command/property pkt_type in the same message). */
    off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        if (pkt_type > ZIZHAN_HFI_SESSION_ERROR_BEGIN && pkt_type < ZIZHAN_HFI_SESSION_ERROR_END) {
            uint32_t offending_pkt = pkt_type;
            uint32_t scan_off = 32u;
            for (uint32_t j = 0u; j < num_pkts && scan_off < msg_sz; ++j) {
                const uint8_t *sp = msg + scan_off;
                const uint32_t s_sz = zizhan_vpu_le32_get(sp + 0x00u);
                const uint32_t s_type = zizhan_vpu_le32_get(sp + 0x04u);
                const uint32_t s_flags = zizhan_vpu_le32_get(sp + 0x08u);
                if (s_type == ZIZHAN_HFI_CMD_BUFFER && s_sz >= 96u) {
                    zizhan_vpu_dec_latch_buf_error(st, sp, s_sz);
                }
                if ((s_flags & ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR) != 0u &&
                    !(s_type > ZIZHAN_HFI_SESSION_ERROR_BEGIN &&
                      s_type < ZIZHAN_HFI_SESSION_ERROR_END)) {
                    offending_pkt = s_type;
                    if (s_type == ZIZHAN_HFI_CMD_BUFFER) {
                        zizhan_vpu_dec_latch_buf_error(st, sp, s_sz);
                    }
                    break;
                }
                scan_off += s_sz;
            }
            st->session_error = 1;
            st->hfi_error_code = pkt_type;
            zizhan_vpu_dec_latch_error(st, offending_pkt, pkt_type);
            return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
        }
        off += pkt_sz;
    }

    /* Pass 3: flag-marked session errors + INFORMATION + PROPERTIES */
    off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        const uint32_t pkt_flags = zizhan_vpu_le32_get(p + 0x08u);
        if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR) != 0u) {
            if (pkt_type == ZIZHAN_HFI_CMD_BUFFER) {
                zizhan_vpu_dec_latch_buf_error(st, p, pkt_sz);
            }
            st->session_error = 1;
            if (st->hfi_error_code == 0u) {
                st->hfi_error_code = pkt_type;
            }
            zizhan_vpu_dec_latch_error(st, pkt_type, st->hfi_error_code);
            return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
        }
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
                   (pkt_flags & ZIZHAN_HFI_FW_FLAGS_INFORMATION) == 0u && pkt_sz >= 36u) {
            const uint32_t v0 = zizhan_vpu_le32_get(p + 32u);
            if (pkt_type == ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION) {
                st->src_subcr.bitstream_resolution = v0;
            } else if (pkt_type == ZIZHAN_HFI_PROP_CROP_OFFSETS && pkt_sz >= 40u) {
                st->src_subcr.crop_offsets[0] = v0;
                st->src_subcr.crop_offsets[1] = zizhan_vpu_le32_get(p + 36u);
            } else if (pkt_type == ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH) {
                st->src_subcr.bit_depth = v0;
            } else if (pkt_type == ZIZHAN_HFI_PROP_CODED_FRAMES) {
                st->src_subcr.coded_frames = v0;
            } else if (pkt_type == ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT) {
                st->src_subcr.fw_min_count = v0;
            } else if (pkt_type == ZIZHAN_HFI_PROP_PIC_ORDER_CNT_TYPE) {
                st->src_subcr.pic_order_cnt = v0;
            } else if (pkt_type == ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO) {
                st->src_subcr.color_info = v0;
            } else if (pkt_type == ZIZHAN_HFI_PROP_PROFILE) {
                st->src_subcr.profile = v0;
            } else if (pkt_type == ZIZHAN_HFI_PROP_LEVEL) {
                st->src_subcr.level = v0;
            } else if (pkt_type == ZIZHAN_HFI_PROP_TIER) {
                st->src_subcr.tier = v0;
            } else if (pkt_type == ZIZHAN_HFI_PROP_PICTURE_TYPE) {
                msg_pic_type = v0;
                st->picture_type = v0;
            } else if (pkt_type == ZIZHAN_HFI_PROP_NO_OUTPUT) {
                st->no_output = 1;
            }
        }
        off += pkt_sz;
    }

    /* Pass 4: COMMAND responses & notifications */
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
                zizhan_vpu_dec_latch_error(st, pkt_type, pkt_type);
                return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
            }
            st->open_acked = 1;
        } else if (pkt_type == ZIZHAN_HFI_CMD_SUBSCRIBE_MODE) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                st->session_error = 1;
                st->hfi_error_code = pkt_type;
                zizhan_vpu_dec_latch_error(st, pkt_type, pkt_type);
                return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
            }
            if (pkt_port == ZIZHAN_HFI_PORT_RAW) {
                st->subscribe_raw_ack_count++;
            }
        } else if (pkt_type == ZIZHAN_HFI_CMD_START) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                st->session_error = 1;
                st->hfi_error_code = pkt_type;
                zizhan_vpu_dec_latch_error(st, pkt_type, pkt_type);
                return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
            }
            if (pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                st->start_bitstream_acked = 1;
            } else if (pkt_port == ZIZHAN_HFI_PORT_RAW) {
                st->start_raw_acked = 1;
            }
        } else if (pkt_type == ZIZHAN_HFI_CMD_RESUME) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                st->session_error = 1;
                st->hfi_error_code = pkt_type;
                zizhan_vpu_dec_latch_error(st, pkt_type, pkt_type);
                return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
            }
            st->resume_acked = 1;
        } else if (pkt_type == ZIZHAN_HFI_CMD_DRAIN) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                st->session_error = 1;
                st->hfi_error_code = pkt_type;
                zizhan_vpu_dec_latch_error(st, pkt_type, pkt_type);
                return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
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
                zizhan_vpu_dec_latch_error(st, pkt_type, pkt_type);
                return ZIZHAN_VPU_DEC_ERR_CLOSE;
            }
            st->session_closed = 1;
        } else if (pkt_type == ZIZHAN_HFI_CMD_SETTINGS_CHANGE &&
                   pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
            const uint32_t w =
                (st->src_subcr.bitstream_resolution & ZIZHAN_HFI_BITMASK_BITSTREAM_WIDTH) >> 16;
            const uint32_t h =
                st->src_subcr.bitstream_resolution & ZIZHAN_HFI_BITMASK_BITSTREAM_HEIGHT;
            const uint32_t c_top = st->src_subcr.crop_offsets[0] & 0xffffu;
            const uint32_t c_left = (st->src_subcr.crop_offsets[0] >> 16) & 0xffffu;
            const uint32_t c_bot = st->src_subcr.crop_offsets[1] & 0xffffu;
            const uint32_t c_right = (st->src_subcr.crop_offsets[1] >> 16) & 0xffffu;

            const uint32_t align_mask = zizhan_vpu_dec_is_hevc(st->codec) ? 7u : 15u;
            if (w < 64u || h < 64u ||
                w > ZIZHAN_VPU_DEC_MAX_CODED_WIDTH || h > ZIZHAN_VPU_DEC_MAX_CODED_HEIGHT ||
                (w & align_mask) != 0u || (h & align_mask) != 0u ||
                c_left + c_right >= w || c_top + c_bot >= h ||
                st->src_subcr.bit_depth != ZIZHAN_HFI_BIT_DEPTH_8 ||
                (st->src_subcr.coded_frames & ZIZHAN_HFI_BITMASK_FRAME_MBS_ONLY_FLAG) == 0u ||
                (zizhan_vpu_dec_is_hevc(st->codec) &&
                 st->src_subcr.tier > ZIZHAN_HFI_H265_TIER_HIGH) ||
                st->src_subcr.fw_min_count > ZIZHAN_VPU_DEC_MAX_SLOTS) {
                st->hfi_error_code = ZIZHAN_HFI_ERROR_STREAM_UNSUPPORTED;
                zizhan_vpu_dec_latch_error(st, pkt_type, ZIZHAN_HFI_ERROR_STREAM_UNSUPPORTED);
                return ZIZHAN_VPU_DEC_ERR_UNSUPPORTED_STREAM;
            }
            st->src_width = w;
            st->src_height = h;
            st->dst_width = zizhan_vpu_align_u32(w, 128u);
            st->dst_height = zizhan_vpu_align_u32(h, 32u);
            st->crop_left = c_left;
            st->crop_top = c_top;
            st->crop_width = w - c_left - c_right;
            st->crop_height = h - c_top - c_bot;
            st->output_min_count = (st->src_subcr.fw_min_count != 0u)
                                       ? st->src_subcr.fw_min_count
                                       : ZIZHAN_VPU_DEC_MIN_OUTPUT_COUNT;
            st->src_subcr.fw_min_count = st->output_min_count;
            st->ipsc_received = 1;
            st->input_paused = 1;
        } else if (pkt_type == ZIZHAN_HFI_CMD_BUFFER &&
                   payload_info == ZIZHAN_HFI_PAYLOAD_NONE && pkt_sz == 32u) {
            /* SM8475 vpu20_4v.mbn replies to HFI_CMD_BUFFER(HOST_FLAG_RELEASE | RESPONSE_REQUIRED)
             * immediately with a 32-byte PAYLOAD_NONE command ACK while deferring the 96-byte
             * HFI_BUF_FW_FLAG_RELEASE_DONE notification until HFI_CMD_RESUME / HFI_CMD_STOP. */
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                st->session_error = 1;
                st->hfi_error_code = pkt_type;
                zizhan_vpu_dec_latch_error(st, pkt_type, pkt_type);
                return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
            }
            st->release_cmd_ack_count++;
        } else if (pkt_type == ZIZHAN_HFI_CMD_BUFFER &&
                   payload_info == ZIZHAN_HFI_PAYLOAD_STRUCTURE && pkt_sz >= 96u) {
            struct zizhan_hfi_buffer b;
            zizhan_vpu_hfi_decode_buffer(p + 32u, &b);
            if (b.type == ZIZHAN_HFI_BUFFER_BITSTREAM && pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                if (b.index != 0u || b.base_address != (uint64_t)ly->bitstream.iova) {
                    zizhan_vpu_dec_latch_error(
                        st, pkt_type, (uint32_t)(-ZIZHAN_VPU_DEC_ERR_BUF_BOUNDS));
                    return ZIZHAN_VPU_DEC_ERR_BUF_BOUNDS;
                }
                st->input_done_count++;
            } else if (b.type == ZIZHAN_HFI_BUFFER_RAW && pkt_port == ZIZHAN_HFI_PORT_RAW) {
                if (b.index >= st->queued_raw_count ||
                    b.index >= ZIZHAN_VPU_DEC_MAX_SLOTS ||
                    b.base_address != (uint64_t)ly->raw[b.index].iova) {
                    zizhan_vpu_dec_latch_error(
                        st, pkt_type, (uint32_t)(-ZIZHAN_VPU_DEC_ERR_BUF_BOUNDS));
                    return ZIZHAN_VPU_DEC_ERR_BUF_BOUNDS;
                }
                const uint32_t cap = ly->raw[b.index].alloc_bytes;
                if (b.data_offset > cap || b.data_size > cap - b.data_offset) {
                    zizhan_vpu_dec_latch_error(
                        st, pkt_type, (uint32_t)(-ZIZHAN_VPU_DEC_ERR_BUF_BOUNDS));
                    return ZIZHAN_VPU_DEC_ERR_BUF_BOUNDS;
                }
                if ((b.flags & ZIZHAN_HFI_BUF_FW_FLAG_LAST) != 0u) {
                    st->drain_last_seen = 1;
                }
                if (b.data_size > 0u) {
                    if (msg_data_corrupt || msg_overflow ||
                        (msg_pic_type & ZIZHAN_HFI_PICTURE_NOSHOW) != 0u) {
                        zizhan_vpu_dec_latch_error(
                            st, pkt_type, (uint32_t)(-ZIZHAN_VPU_DEC_ERR_FRAME_CORRUPT));
                        return ZIZHAN_VPU_DEC_ERR_FRAME_CORRUPT;
                    }
                    if (!st->output_done) {
                        st->output_done = 1;
                        st->out_slot = b.index;
                        st->out_data_offset = b.data_offset;
                        st->out_data_size = b.data_size;
                        st->out_flags = b.flags;
                        st->out_timestamp = b.timestamp;
                    }
                } else if ((b.flags & (ZIZHAN_HFI_BUF_FW_FLAG_LAST |
                                       ZIZHAN_HFI_BUF_FW_FLAG_PSC_LAST)) == 0u &&
                           !st->drain_last_seen && !st->output_done) {
                    zizhan_vpu_dec_latch_error(
                        st, pkt_type, (uint32_t)(-ZIZHAN_VPU_DEC_ERR_FRAME_CORRUPT));
                    return ZIZHAN_VPU_DEC_ERR_FRAME_CORRUPT;
                }
            } else if ((b.flags & ZIZHAN_HFI_BUF_FW_FLAG_RELEASE_DONE) != 0u) {
                st->release_done_count++;
            }
        }
        off += pkt_sz;
    }
    return ZIZHAN_VPU_DEC_OK;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_dec_poll_step(const ZizhanVpuDecodeRequest *req,
                                               volatile uint8_t *uc_va,
                                               ZizhanVpuDecodeState *st) {
    const uint32_t intr =
        req->vidc_io.read32(req->vidc_io.context, ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS);
    if (intr != 0u) {
        req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_CS_A2HSOFTINTCLR, 1u);
    }
    if ((intr & ZIZHAN_VPU_WRAPPER_INTR_A2HWD) != 0u) {
        st->sys_error = 1;
        st->hfi_error_code = ZIZHAN_HFI_SYS_ERROR_WD_TIMEOUT;
        zizhan_vpu_dec_latch_error(st, 0u, ZIZHAN_HFI_SYS_ERROR_WD_TIMEOUT);
        return ZIZHAN_VPU_DEC_ERR_SYS_ERR;
    }
    for (uint32_t drain = 0u; drain < 16u; ++drain) {
        const int msg_len =
            zizhan_vpu_queue_read(uc_va, ZIZHAN_IRIS_MSG_Q, st->msg_buf, sizeof(st->msg_buf));
        if (msg_len == 0) {
            break;
        }
        if (msg_len < 0) {
            zizhan_vpu_dec_latch_error(
                st, st->last_rx_pkt_type, (uint32_t)(-ZIZHAN_VPU_DEC_ERR_HFI_PROTO));
            return ZIZHAN_VPU_DEC_ERR_HFI_PROTO;
        }
        const int pr = zizhan_vpu_hfi_parse_session_response(
            st->msg_buf, (uint32_t)msg_len, req->layout, st);
        if (pr != ZIZHAN_VPU_DEC_OK) {
            return pr;
        }
    }
    return ZIZHAN_VPU_DEC_OK;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_dec_wait_ack(const ZizhanVpuDecodeRequest *req,
                                              volatile uint8_t *uc_va,
                                              ZizhanVpuDecodeState *st,
                                              const int *acked_flag,
                                              uint32_t expected_pkt_type,
                                              uint32_t poll_limit) {
    for (uint32_t poll = 0u; ; ++poll) {
        const int pr = zizhan_vpu_dec_poll_step(req, uc_va, st);
        if (pr != ZIZHAN_VPU_DEC_OK) {
            return pr;
        }
        if (*acked_flag != 0) {
            return ZIZHAN_VPU_DEC_OK;
        }
        if (poll >= poll_limit) {
            break;
        }
        req->poll_pause_us(req->pause_context, 5000u);
    }
    zizhan_vpu_dec_latch_error(
        st, expected_pkt_type, (uint32_t)(-ZIZHAN_VPU_DEC_ERR_TIMEOUT));
    return ZIZHAN_VPU_DEC_ERR_TIMEOUT;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_dec_wait_count(const ZizhanVpuDecodeRequest *req,
                                                volatile uint8_t *uc_va,
                                                ZizhanVpuDecodeState *st,
                                                const int *count_ptr,
                                                int target_count,
                                                uint32_t expected_pkt_type,
                                                uint32_t poll_limit) {
    for (uint32_t poll = 0u; ; ++poll) {
        const int pr = zizhan_vpu_dec_poll_step(req, uc_va, st);
        if (pr != ZIZHAN_VPU_DEC_OK) {
            return pr;
        }
        if (*count_ptr >= target_count) {
            return ZIZHAN_VPU_DEC_OK;
        }
        if (poll >= poll_limit) {
            break;
        }
        req->poll_pause_us(req->pause_context, 5000u);
    }
    zizhan_vpu_dec_latch_error(
        st, expected_pkt_type, (uint32_t)(-ZIZHAN_VPU_DEC_ERR_TIMEOUT));
    return ZIZHAN_VPU_DEC_ERR_TIMEOUT;
}

/* Executes the complete bounded H.264 (probe=3) or HEVC (probe=4) single-frame hardware decode
 * session against SM8475 vpu20_4v.mbn:
 *   1. Pre-fills all RAW NV12 buffers with 0xA5 sentinel and copies Annex-B IDR into BITSTREAM;
 *   2. HFI_CMD_OPEN + HFI_PROP_CODEC(AVC=1 / HEVC=3) + HFI_PROP_DEC_DEFAULT_HEADER(0);
 *   3. STREAMON_INPUT (codec-specific input config_params: 9 props for AVC vs 8 dec_in_hevc props
 *      with TIER=PAYLOAD_U32_ENUM for HEVC + VPU2 caps + PERSIST + bank0 {BIN,COMV,NON_COMV,LINE}
 *      + SUBSCRIBE_MODE(IPSC + PROPERTY) + HFI_CMD_START(BITSTREAM)) + HFI_CMD_BUFFER(BITSTREAM);
 *   4. Bounded wait for FirstIpsc (HFI_CMD_SETTINGS_CHANGE on PORT_BITSTREAM);
 *   5. STREAMON_OUTPUT (bank0 original-size release + COLOR_FORMAT=NV12, LINEAR_STRIDE_SCANLINE,
 *      BUFFER_HOST_MAX_COUNT=64, SUBSCRIBE_MODE(OPSC + dst_subcr echo + PROPERTY) + bank1 queue +
 *      STAGE/PIPE + HFI_CMD_START(RAW) + DPB & RAW queue + HFI_CMD_RESUME(BITSTREAM, PAYLOAD_NONE))
 *      followed by HFI_CMD_DRAIN(BITSTREAM) to flush the lone IDR frame immediately;
 *   6. Bounded wait for HFI_CMD_BUFFER(RAW, data_size > 0) + NV12 pixel verification;
 *   7. Unconditional HFI_CMD_STOP(RAW) + HFI_CMD_STOP(BITSTREAM) + HFI_CMD_CLOSE on BOTH success
 *      and any error before returning to Step 10 two-phase hardware power-off. */
ZIZHAN_VPU_INLINE int zizhan_vpu_decode_session_run_codec(const ZizhanVpuDecodeRequest *req,
                                                          uint32_t forced_codec,
                                                          volatile uint8_t *uc_va,
                                                          uint32_t *io_header_id,
                                                          uint32_t *io_packet_id,
                                                          ZizhanVpuDecodeState *st) {
    if (!st) {
        return ZIZHAN_VPU_DEC_ERR_ARG;
    }
    zizhan_vpu_mem_zero_local(st, sizeof(*st));
    if (!req || !uc_va || !io_header_id || !io_packet_id ||
        !req->layout || !req->decode_backing_va ||
        !zizhan_vpu_mmio_valid(&req->vidc_io) || !req->poll_pause_us ||
        req->ipsc_poll_limit == 0u || req->frame_poll_limit == 0u || req->close_poll_limit == 0u) {
        st->result_code = ZIZHAN_VPU_DEC_ERR_ARG;
        return st->result_code;
    }
    uint32_t codec = (forced_codec != 0u) ? forced_codec : req->codec;
    if (codec == 0u) {
        codec = ZIZHAN_HFI_CODEC_DECODE_AVC;
    }
    if (codec != ZIZHAN_HFI_CODEC_DECODE_AVC && codec != ZIZHAN_HFI_CODEC_DECODE_HEVC) {
        st->result_code = ZIZHAN_VPU_DEC_ERR_ARG;
        return st->result_code;
    }
    const int is_hevc = zizhan_vpu_dec_is_hevc(codec);
    const uint32_t persist_sz = is_hevc ? zizhan_vpu_h265d_persist_size()
                                        : zizhan_vpu_h264d_persist_size();
    if (!zizhan_vpu_decode_layout_valid(req->layout, req->uc_iova, req->uc_bytes) ||
        req->decode_backing_bytes < req->layout->total_backing_bytes ||
        req->layout->persist.alloc_bytes < persist_sz) {
        st->result_code = ZIZHAN_VPU_DEC_ERR_LAYOUT;
        return st->result_code;
    }
    const int bs_ok = is_hevc
                          ? zizhan_vpu_hevc_bitstream_valid(req->bitstream, req->bitstream_bytes)
                          : zizhan_vpu_h264_bitstream_valid(req->bitstream, req->bitstream_bytes);
    if (!bs_ok) {
        st->result_code = ZIZHAN_VPU_DEC_ERR_BITSTREAM;
        return st->result_code;
    }

    const ZizhanVpuDecodeLayout *ly = req->layout;
    st->codec = codec;
    st->session_id = ZIZHAN_VPU_DEC_SESSION_ID;
    st->src_width = ZIZHAN_VPU_DEC_DEFAULT_WIDTH;
    st->src_height = ZIZHAN_VPU_DEC_DEFAULT_HEIGHT;
    st->dst_width = zizhan_vpu_align_u32(st->src_width, 128u);
    st->dst_height = zizhan_vpu_align_u32(st->src_height, 32u);
    st->crop_left = 0u;
    st->crop_top = 0u;
    st->crop_width = st->src_width;
    st->crop_height = st->src_height;
    st->output_min_count = ZIZHAN_VPU_DEC_MIN_OUTPUT_COUNT;
    zizhan_vpu_dec_init_src_subcr_defaults(st);

    /* Zero internal/DPB/bitstream backing & pre-fill all RAW output slots with 0xA5 sentinel */
    zizhan_vpu_wc_zero(req->decode_backing_va, req->layout->raw[0].backing_offset);
    for (uint32_t i = 0u; i < ZIZHAN_VPU_DEC_MAX_SLOTS; ++i) {
        zizhan_vpu_nv12_fill_sentinel(
            req->decode_backing_va + ly->raw[i].backing_offset,
            ly->raw[i].alloc_bytes,
            ZIZHAN_VPU_DEC_SENTINEL_BYTE);
    }
    zizhan_vpu_wc_copy(
        req->decode_backing_va + ly->bitstream.backing_offset,
        req->bitstream,
        req->bitstream_bytes);

    int rc = ZIZHAN_VPU_DEC_OK;

    /* Stage 1: OPEN (wait ack) -> CODEC(AVC/HEVC) + DEC_DEFAULT_HEADER(0) + STREAMON_INPUT
     *          (wait ack) -> HFI_CMD_BUFFER(BITSTREAM) */
    st->stage = ZIZHAN_VPU_DEC_STAGE_OPEN_INPUT;
    /* HFI_CMD_OPEN carries header.session_id == 0 and payload == st->session_id (1u) */
    rc = zizhan_vpu_dec_send_u32(
        uc_va, st, 0u, io_header_id, io_packet_id,
        ZIZHAN_HFI_CMD_OPEN,
        ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
        ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE, st->session_id);
    if (rc != ZIZHAN_VPU_DEC_OK) {
        goto session_teardown;
    }
    req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    rc = zizhan_vpu_dec_wait_ack(
        req, uc_va, st, &st->open_acked, ZIZHAN_HFI_CMD_OPEN, req->close_poll_limit);
    if (rc != ZIZHAN_VPU_DEC_OK) {
        goto session_teardown;
    }
    st->session_opened = 1;

    rc = zizhan_vpu_dec_send_u32(
        uc_va, st, st->session_id, io_header_id, io_packet_id,
        ZIZHAN_HFI_PROP_CODEC, ZIZHAN_HFI_HOST_FLAGS_NONE,
        ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_NONE, codec);
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_DEC_DEFAULT_HEADER, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, 0u);
    }
    if (rc != ZIZHAN_VPU_DEC_OK) {
        goto session_teardown;
    }

    /* Input config_params: dec_in_default (9 props) for AVC; dec_in_hevc (8 props) for HEVC */
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM,
            st->src_subcr.bitstream_resolution);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32x2(
            uc_va, st, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_CROP_OFFSETS, ZIZHAN_HFI_PAYLOAD_64_PACKED,
            ZIZHAN_HFI_PORT_BITSTREAM,
            st->src_subcr.crop_offsets[0], st->src_subcr.crop_offsets[1]);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.bit_depth);
    }
    if (!is_hevc && rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_CODED_FRAMES, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.coded_frames);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.fw_min_count);
    }
    if (!is_hevc && rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_PIC_ORDER_CNT_TYPE, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.pic_order_cnt);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_PROFILE, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.profile);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_LEVEL, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.level);
    }
    if (is_hevc && rc == ZIZHAN_VPU_DEC_OK) {
        /* SM8475 vpu20_4v.mbn descriptor @ 0x0f28f8 requires PAYLOAD_U32_ENUM (0x9) for TIER */
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_TIER, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.tier);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_32_PACKED, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.color_info);
    }

    /* VPU2 decoder capabilities (inst_fw_cap_milos_dec / waipio: zero VPU3-only properties) */
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_PROFILE, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW, st->src_subcr.profile);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_LEVEL, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW, st->src_subcr.level);
    }
    if (is_hevc && rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_TIER, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW, st->src_subcr.tier);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_BUFFER_HOST_MAX_COUNT, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM,
            ZIZHAN_HFI_DEFAULT_HOST_MAX_BUF_COUNT);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_STAGE, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE,
            zizhan_vpu_dec_stage_for_res(st->src_width, st->src_height));
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_PIPE, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE, ZIZHAN_VPU_VPP_PIPES);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_DEC_START_FROM_RAP_FRAME, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, 1u);
    }

    /* Queue PERSIST (PORT_NONE) and Bank 0 {BIN, COMV, NON_COMV, LINE} (PORT_BITSTREAM) */
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_buffer(
            uc_va, st, io_header_id, io_packet_id, ZIZHAN_HFI_PORT_NONE,
            ZIZHAN_HFI_BUFFER_PERSIST, 0u, ly->persist.iova,
            persist_sz, 0u, 0u, 0ULL, 0);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_queue_input_internals(
            uc_va, st, ly, 0u, 0, io_header_id, io_packet_id);
    }

    /* Subscribe input PORT_SETTINGS_CHANGE + PROPERTY(NO_OUTPUT), then START(BITSTREAM) */
    {
        const uint32_t in_psc_avc[9] = {
            ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION,
            ZIZHAN_HFI_PROP_CROP_OFFSETS,
            ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH,
            ZIZHAN_HFI_PROP_CODED_FRAMES,
            ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT,
            ZIZHAN_HFI_PROP_PIC_ORDER_CNT_TYPE,
            ZIZHAN_HFI_PROP_PROFILE,
            ZIZHAN_HFI_PROP_LEVEL,
            ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO
        };
        const uint32_t in_psc_hevc[8] = {
            ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION,
            ZIZHAN_HFI_PROP_CROP_OFFSETS,
            ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH,
            ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT,
            ZIZHAN_HFI_PROP_PROFILE,
            ZIZHAN_HFI_PROP_LEVEL,
            ZIZHAN_HFI_PROP_TIER,
            ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO
        };
        const uint32_t in_sub_props[1] = {ZIZHAN_HFI_PROP_NO_OUTPUT};
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_subscribe_u32_list(
                uc_va, st, io_header_id, io_packet_id,
                ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_MODE_PORT_SETTINGS_CHANGE,
                is_hevc ? in_psc_hevc : in_psc_avc,
                is_hevc ? 8u : 9u);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_subscribe_u32_list(
                uc_va, st, io_header_id, io_packet_id,
                ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_MODE_PROPERTY,
                in_sub_props, 1u);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_pkt(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_CMD_START,
                ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
                ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u);
        }
    }
    if (rc != ZIZHAN_VPU_DEC_OK) {
        goto session_teardown;
    }
    req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    rc = zizhan_vpu_dec_wait_ack(
        req, uc_va, st, &st->start_bitstream_acked, ZIZHAN_HFI_CMD_START, req->close_poll_limit);
    if (rc != ZIZHAN_VPU_DEC_OK) {
        goto session_teardown;
    }
    st->input_started = 1;

    /* Queue the Annex-B IDR bitstream buffer on PORT_BITSTREAM after START(BITSTREAM) ack */
    rc = zizhan_vpu_dec_send_buffer(
        uc_va, st, io_header_id, io_packet_id, ZIZHAN_HFI_PORT_BITSTREAM,
        ZIZHAN_HFI_BUFFER_BITSTREAM, 0u, ly->bitstream.iova,
        ly->bitstream.alloc_bytes, 0u, req->bitstream_bytes, 1000ULL, 0);
    if (rc != ZIZHAN_VPU_DEC_OK) {
        goto session_teardown;
    }
    req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);

    /* Stage 2: Bounded poll for FirstIpsc (HFI_CMD_SETTINGS_CHANGE on PORT_BITSTREAM).
     * If firmware accepts initial 128x128 parameters without emitting IPSC, proceed cleanly
     * into STREAMON_OUTPUT without releasing Bank 0 or sending an unrequested RESUME. */
    st->stage = ZIZHAN_VPU_DEC_STAGE_WAIT_IPSC;
    for (uint32_t poll = 0u; ; ++poll) {
        rc = zizhan_vpu_dec_poll_step(req, uc_va, st);
        if (rc != ZIZHAN_VPU_DEC_OK) {
            goto session_teardown;
        }
        if (st->ipsc_received || poll >= req->ipsc_poll_limit) {
            break;
        }
        req->poll_pause_us(req->pause_context, 5000u);
    }

    /* Stage 3: Post-FirstIpsc reconfiguration & STREAMON_OUTPUT strictly aligned with SM8475
     * vpu20_4v.mbn + msm_vdec_input_port_settings_change (msm_vdec.c:1511-1559) + IrisSession.c:
     *   (1) When FirstIpsc arrived: send Bank 0 {BIN, COMV, NON_COMV, LINE} HOST_FLAG_RELEASE with
     *       exact Stage 1 registered sizes, ring doorbell, and run a non-blocking poll check.
     *       Device trial vpu02-h264-r3-1130 proved SM8475 vpu20_4v.mbn immediately returns four
     *       32-byte command ACKs while deferring 96-byte HFI_BUF_FW_FLAG_RELEASE_DONE until
     *       HFI_CMD_RESUME(PORT_BITSTREAM) unpauses input; Bank 0 and Bank 1 occupy disjoint
     *       guard-spaced IOVAs that remain mapped until Step 10 teardown, so never block on
     *       release_done_count before HFI_CMD_RESUME;
     *   (2) Configure PORT_RAW (COLOR_FORMAT=NV12 enables VPSS split DPB/OPB mode on VPU2,
     *       LINEAR_STRIDE_SCANLINE, BUFFER_HOST_MAX_COUNT=64) + SUBSCRIBE_MODE(PORT_RAW, PSC) +
     *       echo all dst_subcr properties (9 for AVC, 8 for HEVC including TIER=PAYLOAD_U32_ENUM)
     *       + SUBSCRIBE_MODE(PORT_RAW, PROPERTY), ring doorbell, and wait for both SUBSCRIBE_MODE
     *       acks with zero firmware errors;
     *   (3) When FirstIpsc arrived: queue Bank 1 {BIN, COMV, NON_COMV, LINE} sized for the new
     *       output_min_count + STAGE/PIPE; then send HFI_CMD_START(PORT_RAW) and wait for ack;
     *   (4) Queue slots HFI_BUFFER_DPB + slots HFI_BUFFER_RAW on PORT_RAW, then (when FirstIpsc
     *       paused input) send HFI_CMD_RESUME(PORT_BITSTREAM, PAYLOAD_NONE) and wait for ack. */
    st->stage = ZIZHAN_VPU_DEC_STAGE_START_OUTPUT;
    if (st->ipsc_received) {
        rc = zizhan_vpu_dec_queue_input_internals(
            uc_va, st, ly, 0u, 1 /* release */, io_header_id, io_packet_id);
        if (rc != ZIZHAN_VPU_DEC_OK) {
            goto session_teardown;
        }
        req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
        rc = zizhan_vpu_dec_poll_step(req, uc_va, st);
        if (rc != ZIZHAN_VPU_DEC_OK || st->session_error != 0 || st->sys_error != 0) {
            if (rc == ZIZHAN_VPU_DEC_OK) {
                rc = st->sys_error ? ZIZHAN_VPU_DEC_ERR_SYS_ERR : ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
            }
            goto session_teardown;
        }
    }

    rc = zizhan_vpu_dec_send_u32(
        uc_va, st, st->session_id, io_header_id, io_packet_id,
        ZIZHAN_HFI_PROP_COLOR_FORMAT, ZIZHAN_HFI_HOST_FLAGS_NONE,
        ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW, ZIZHAN_HFI_COLOR_FMT_NV12);
    if (rc == ZIZHAN_VPU_DEC_OK) {
        const uint32_t y_stride_scan = (st->dst_width << 16) | st->dst_height;
        const uint32_t uv_stride_scan = (st->dst_width << 16) | (st->dst_height / 2u);
        rc = zizhan_vpu_dec_send_u32x2(
            uc_va, st, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_LINEAR_STRIDE_SCANLINE, ZIZHAN_HFI_PAYLOAD_64_PACKED,
            ZIZHAN_HFI_PORT_RAW, y_stride_scan, uv_stride_scan);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_PROP_BUFFER_HOST_MAX_COUNT, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW,
            ZIZHAN_HFI_DEFAULT_HOST_MAX_BUF_COUNT);
    }

    /* Subscribe output PORT_SETTINGS_CHANGE + echo dst_subcr properties on PORT_RAW
     * (9 props + {PICTURE_TYPE, CABAC_SESSION} for AVC; 8 props + {PICTURE_TYPE} for HEVC),
     * then drain acks so PORT_RAW FW_MIN_OUTPUT_COUNT is active before Bank 1 COMV is queued. */
    {
        const uint32_t out_psc_avc[9] = {
            ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION,
            ZIZHAN_HFI_PROP_CROP_OFFSETS,
            ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH,
            ZIZHAN_HFI_PROP_CODED_FRAMES,
            ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT,
            ZIZHAN_HFI_PROP_PIC_ORDER_CNT_TYPE,
            ZIZHAN_HFI_PROP_PROFILE,
            ZIZHAN_HFI_PROP_LEVEL,
            ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO
        };
        const uint32_t out_psc_hevc[8] = {
            ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION,
            ZIZHAN_HFI_PROP_CROP_OFFSETS,
            ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH,
            ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT,
            ZIZHAN_HFI_PROP_PROFILE,
            ZIZHAN_HFI_PROP_LEVEL,
            ZIZHAN_HFI_PROP_TIER,
            ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO
        };
        const uint32_t out_sub_avc[2] = {
            ZIZHAN_HFI_PROP_PICTURE_TYPE,
            ZIZHAN_HFI_PROP_CABAC_SESSION
        };
        const uint32_t out_sub_hevc[1] = {
            ZIZHAN_HFI_PROP_PICTURE_TYPE
        };
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_subscribe_u32_list(
                uc_va, st, io_header_id, io_packet_id,
                ZIZHAN_HFI_PORT_RAW, ZIZHAN_HFI_MODE_PORT_SETTINGS_CHANGE,
                is_hevc ? out_psc_hevc : out_psc_avc,
                is_hevc ? 8u : 9u);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW,
                st->src_subcr.bitstream_resolution);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32x2(
                uc_va, st, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_CROP_OFFSETS, ZIZHAN_HFI_PAYLOAD_64_PACKED,
                ZIZHAN_HFI_PORT_RAW,
                st->src_subcr.crop_offsets[0], st->src_subcr.crop_offsets[1]);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW, st->src_subcr.bit_depth);
        }
        if (!is_hevc && rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_CODED_FRAMES, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW, st->src_subcr.coded_frames);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW, st->src_subcr.fw_min_count);
        }
        if (!is_hevc && rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_PIC_ORDER_CNT_TYPE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW, st->src_subcr.pic_order_cnt);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_PROFILE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW, st->src_subcr.profile);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_LEVEL, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW, st->src_subcr.level);
        }
        if (is_hevc && rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_TIER, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW, st->src_subcr.tier);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_32_PACKED, ZIZHAN_HFI_PORT_RAW, st->src_subcr.color_info);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_subscribe_u32_list(
                uc_va, st, io_header_id, io_packet_id,
                ZIZHAN_HFI_PORT_RAW, ZIZHAN_HFI_MODE_PROPERTY,
                is_hevc ? out_sub_hevc : out_sub_avc,
                is_hevc ? 1u : 2u);
        }
    }
    if (rc != ZIZHAN_VPU_DEC_OK) {
        goto session_teardown;
    }
    req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    rc = zizhan_vpu_dec_wait_count(
        req, uc_va, st, &st->subscribe_raw_ack_count, 2,
        ZIZHAN_HFI_CMD_SUBSCRIBE_MODE, req->close_poll_limit);
    if (rc != ZIZHAN_VPU_DEC_OK) {
        goto session_teardown;
    }

    /* Queue Bank 1 internal buffers sized for updated output_min_count + STAGE/PIPE, then
     * send HFI_CMD_START(PORT_RAW) and wait for firmware ack before queueing DPB/RAW buffers. */
    if (st->ipsc_received) {
        rc = zizhan_vpu_dec_queue_input_internals(
            uc_va, st, ly, 1u, 0 /* queue */, io_header_id, io_packet_id);
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_STAGE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE,
                zizhan_vpu_dec_stage_for_res(st->src_width, st->src_height));
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_PROP_PIPE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE, ZIZHAN_VPU_VPP_PIPES);
        }
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_pkt(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_CMD_START,
            ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
            ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u);
    }
    if (rc != ZIZHAN_VPU_DEC_OK) {
        goto session_teardown;
    }
    req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    rc = zizhan_vpu_dec_wait_ack(
        req, uc_va, st, &st->start_raw_acked, ZIZHAN_HFI_CMD_START, req->close_poll_limit);
    if (rc != ZIZHAN_VPU_DEC_OK) {
        goto session_teardown;
    }
    st->output_started = 1;

    /* Queue split-mode QC08C DPB reference buffers + Linear NV12 RAW output buffers on PORT_RAW,
     * then resume PORT_BITSTREAM (when FirstIpsc paused input) and wait for RESUME ack. */
    {
        const uint32_t dpb_sz = zizhan_vpu_h264d_dpb_qc08c_size(st->dst_width, st->dst_height);
        const uint32_t raw_sz = zizhan_vpu_h264d_raw_nv12_size(st->dst_width, st->dst_height);
        const uint32_t slots = st->output_min_count;
        if (slots == 0u || slots > ZIZHAN_VPU_DEC_MAX_SLOTS ||
            dpb_sz == 0u || dpb_sz > ly->dpb[0].alloc_bytes ||
            raw_sz == 0u || raw_sz > ly->raw[0].alloc_bytes) {
            rc = ZIZHAN_VPU_DEC_ERR_UNSUPPORTED_STREAM;
            goto session_teardown;
        }
        st->raw_buf_size = raw_sz;
        for (uint32_t i = 0u; i < slots; ++i) {
            rc = zizhan_vpu_dec_send_buffer(
                uc_va, st, io_header_id, io_packet_id, ZIZHAN_HFI_PORT_RAW,
                ZIZHAN_HFI_BUFFER_DPB, i, ly->dpb[i].iova, dpb_sz, 0u, 0u, 0ULL, 0);
            if (rc != ZIZHAN_VPU_DEC_OK) {
                goto session_teardown;
            }
            st->queued_dpb_count = i + 1u;
        }
        for (uint32_t i = 0u; i < slots; ++i) {
            rc = zizhan_vpu_dec_send_buffer(
                uc_va, st, io_header_id, io_packet_id, ZIZHAN_HFI_PORT_RAW,
                ZIZHAN_HFI_BUFFER_RAW, i, ly->raw[i].iova, raw_sz, 0u, 0u, 0ULL, 0);
            if (rc != ZIZHAN_VPU_DEC_OK) {
                goto session_teardown;
            }
            st->queued_raw_count = i + 1u;
        }
    }
    if (st->ipsc_received && st->input_paused) {
        rc = zizhan_vpu_dec_send_pkt(
            uc_va, st, st->session_id, io_header_id, io_packet_id,
            ZIZHAN_HFI_CMD_RESUME,
            ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
            ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u);
        if (rc != ZIZHAN_VPU_DEC_OK) {
            goto session_teardown;
        }
        req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
        rc = zizhan_vpu_dec_wait_ack(
            req, uc_va, st, &st->resume_acked, ZIZHAN_HFI_CMD_RESUME, req->close_poll_limit);
        if (rc != ZIZHAN_VPU_DEC_OK) {
            goto session_teardown;
        }
        st->input_paused = 0;
    } else {
        req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    }

    /* Stage 4: Consume asynchronous Bank 0 HFI_BUF_FW_FLAG_RELEASE_DONE notifications and flush
     * the lone IDR frame via HFI_CMD_DRAIN(PORT_BITSTREAM, PAYLOAD_NONE).
     * Verified against SM8475 vpu20_4v.mbn vDec_Drain (0x36472..0x365b6: enqueues an in-band VPP
     * SYNC CMD behind the queued bitstream buffer), msm_vdec.c:2358-2363 + venus_hfi.c:3337-3345,
     * and UniXNU-sheng VtHost.cpp:21 ("the codec holds even a lone IDR, so the decoder is
     * drained"): with fw_min=18 (16-frame H.264 DPB reorder window + 2), firmware holds a single
     * IDR frame in its reorder queue until HFI_CMD_DRAIN(PORT_BITSTREAM) flushes it to PORT_RAW. */
    st->stage = ZIZHAN_VPU_DEC_STAGE_WAIT_FRAME;
    for (uint32_t poll = 0u; ; ++poll) {
        rc = zizhan_vpu_dec_poll_step(req, uc_va, st);
        if (rc != ZIZHAN_VPU_DEC_OK) {
            goto session_teardown;
        }
        if (st->output_done || poll >= req->frame_poll_limit) {
            break;
        }
        if (!st->drain_sent && poll >= 1u) {
            rc = zizhan_vpu_dec_send_pkt(
                uc_va, st, st->session_id, io_header_id, io_packet_id,
                ZIZHAN_HFI_CMD_DRAIN,
                ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                    ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
                ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u);
            if (rc != ZIZHAN_VPU_DEC_OK) {
                goto session_teardown;
            }
            st->drain_sent = 1;
            req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
        }
        req->poll_pause_us(req->pause_context, 5000u);
    }

    if (!st->output_done) {
        rc = ZIZHAN_VPU_DEC_ERR_TIMEOUT;
        goto session_teardown;
    }

    /* Stage 5: Verify decoded Linear NV12 pixels against 0xA5 sentinel & expected Y/U/V */
    st->stage = ZIZHAN_VPU_DEC_STAGE_VERIFY_PIXELS;
    {
        const volatile uint8_t *slot_va =
            req->decode_backing_va + ly->raw[st->out_slot].backing_offset;
        const int vrc = zizhan_vpu_nv12_verify_solid(
            slot_va,
            ly->raw[st->out_slot].alloc_bytes,
            st->out_data_offset,
            st->out_data_size,
            st->dst_width,
            st->dst_height,
            st->crop_left,
            st->crop_top,
            st->crop_width,
            st->crop_height,
            ZIZHAN_VPU_DEC_SENTINEL_BYTE,
            req->expected_y,
            req->expected_u,
            req->expected_v,
            req->pixel_tolerance,
            st->hist_scratch,
            &st->verify);
        if (vrc != 0) {
            rc = ZIZHAN_VPU_DEC_ERR_PIXEL_VERIFY;
            goto session_teardown;
        }
    }

session_teardown:
    /* Latch the primary failing stage and first error BEFORE Stage 6 STOP/CLOSE mutates st->stage
     * or any subsequent teardown error (e.g. 0x05000003 HFI_SYS_ERROR_FATAL) updates hfi_error_code. */
    if (rc != ZIZHAN_VPU_DEC_OK) {
        zizhan_vpu_dec_latch_error(
            st,
            st->last_rx_pkt_type,
            (st->hfi_error_code != 0u) ? st->hfi_error_code : (uint32_t)(-rc));
    }
    /* Stage 6: Unconditional HFI_CMD_STOP(RAW) -> HFI_CMD_STOP(BITSTREAM) -> HFI_CMD_CLOSE */
    if (st->session_opened) {
        st->stage = ZIZHAN_VPU_DEC_STAGE_STOP_CLOSE;
        if (st->output_started && !st->sys_error) {
            if (zizhan_vpu_dec_send_pkt(
                    uc_va, st, st->session_id, io_header_id, io_packet_id,
                    ZIZHAN_HFI_CMD_STOP,
                    ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                        ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
                        ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
                    ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u) == ZIZHAN_VPU_DEC_OK) {
                req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
                for (uint32_t p = 0u; !st->stop_raw_acked && !st->sys_error; ++p) {
                    (void)zizhan_vpu_dec_poll_step(req, uc_va, st);
                    if (st->stop_raw_acked || st->sys_error || p >= req->close_poll_limit) {
                        break;
                    }
                    req->poll_pause_us(req->pause_context, 5000u);
                }
            }
            st->output_started = 0;
        }

        if (st->input_started && !st->sys_error) {
            if (zizhan_vpu_dec_send_pkt(
                    uc_va, st, st->session_id, io_header_id, io_packet_id,
                    ZIZHAN_HFI_CMD_STOP,
                    ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                        ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
                        ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
                    ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u) == ZIZHAN_VPU_DEC_OK) {
                req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
                for (uint32_t p = 0u; !st->stop_bitstream_acked && !st->sys_error; ++p) {
                    (void)zizhan_vpu_dec_poll_step(req, uc_va, st);
                    if (st->stop_bitstream_acked || st->sys_error || p >= req->close_poll_limit) {
                        break;
                    }
                    req->poll_pause_us(req->pause_context, 5000u);
                }
            }
            st->input_started = 0;
        }

        if (!st->sys_error) {
            if (zizhan_vpu_dec_send_pkt(
                    uc_va, st, st->session_id, io_header_id, io_packet_id,
                    ZIZHAN_HFI_CMD_CLOSE,
                    ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                        ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
                        ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
                    ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_NONE, NULL, 0u) == ZIZHAN_VPU_DEC_OK) {
                req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
                for (uint32_t p = 0u; !st->session_closed && !st->sys_error; ++p) {
                    const int cpr = zizhan_vpu_dec_poll_step(req, uc_va, st);
                    if (cpr == ZIZHAN_VPU_DEC_ERR_CLOSE) {
                        st->close_rc = ZIZHAN_VPU_DEC_ERR_CLOSE;
                        break;
                    }
                    if (st->session_closed || st->sys_error || p >= req->close_poll_limit) {
                        break;
                    }
                    req->poll_pause_us(req->pause_context, 5000u);
                }
            } else {
                st->close_rc = ZIZHAN_VPU_DEC_ERR_CMD_WRITE;
            }
            if (!st->session_closed && st->close_rc == 0) {
                st->close_rc = ZIZHAN_VPU_DEC_ERR_CLOSE;
            }
        } else {
            st->close_rc = ZIZHAN_VPU_DEC_ERR_SYS_ERR;
        }
    }

    if (rc == ZIZHAN_VPU_DEC_OK && st->close_rc != 0) {
        rc = ZIZHAN_VPU_DEC_ERR_CLOSE;
        zizhan_vpu_dec_latch_error(
            st,
            ZIZHAN_HFI_CMD_CLOSE,
            (st->hfi_error_code != 0u) ? st->hfi_error_code : (uint32_t)(-rc));
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        st->stage = ZIZHAN_VPU_DEC_STAGE_DONE;
    }
    st->result_code = rc;
    return rc;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_decode_session_run(const ZizhanVpuDecodeRequest *req,
                                                    volatile uint8_t *uc_va,
                                                    uint32_t *io_header_id,
                                                    uint32_t *io_packet_id,
                                                    ZizhanVpuDecodeState *st) {
    return zizhan_vpu_decode_session_run_codec(req, 0u, uc_va, io_header_id, io_packet_id, st);
}

ZIZHAN_VPU_INLINE int zizhan_vpu_decode_h264_probe3_run(const ZizhanVpuDecodeRequest *req,
                                                        volatile uint8_t *uc_va,
                                                        uint32_t *io_header_id,
                                                        uint32_t *io_packet_id,
                                                        ZizhanVpuDecodeState *st) {
    return zizhan_vpu_decode_session_run_codec(
        req, ZIZHAN_HFI_CODEC_DECODE_AVC, uc_va, io_header_id, io_packet_id, st);
}

ZIZHAN_VPU_INLINE int zizhan_vpu_decode_hevc_probe4_run(const ZizhanVpuDecodeRequest *req,
                                                        volatile uint8_t *uc_va,
                                                        uint32_t *io_header_id,
                                                        uint32_t *io_packet_id,
                                                        ZizhanVpuDecodeState *st) {
    return zizhan_vpu_decode_session_run_codec(
        req, ZIZHAN_HFI_CODEC_DECODE_HEVC, uc_va, io_header_id, io_packet_id, st);
}

#ifdef __cplusplus
} /* extern "C" */
#endif

#endif /* ZIZHAN_VPU_DECODE_PLAN_H */
