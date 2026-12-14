/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3 (VPU-03b-1): Pure-C bounded avcC / hvcC configuration box parser and length-prefixed
 * AVCC/HVCC -> canonical 4-byte Annex-B (00 00 00 01) bitstream converter.
 *
 * Security invariants:
 *   - All cursor and length checks use overflow-free subtraction against remaining buffer capacity;
 *   - Rejects malformed lengthSize == 3, zero-length NALs, truncated length prefixes, oversized
 *     length attacks (e.g. 0xffffffff), and forbidden_zero_bit != 0;
 *   - Prepends extracted parameter sets (SPS/PPS for H.264, VPS/SPS/PPS for HEVC) on the first
 *     frame and on IDR/IRAP keyframes that omit in-band parameter sets.
 *
 * Zero OS/IOKit dependencies; shared by XNU kernel service and host ASan/UBSan tests. */
#ifndef ZIZHAN_VPU_NAL_CONVERT_H
#define ZIZHAN_VPU_NAL_CONVERT_H

#include <stddef.h>
#include <stdint.h>
#include "ZizhanVpuAbi.h"

#ifdef __cplusplus
extern "C" {
#endif

#define ZIZHAN_VPU_MAX_PARAM_BLOB   4096u

typedef struct {
    uint32_t codec;              /* ZIZHAN_VPU_CODEC_H264 or ZIZHAN_VPU_CODEC_HEVC */
    uint32_t nal_format;         /* ZIZHAN_VPU_NAL_FMT_ANNEXB / AVCC / HVCC */
    uint32_t nal_length_bytes;   /* 0 for ANNEXB; 1, 2, or 4 for AVCC/HVCC */
    uint32_t param_bytes;        /* Canonical 00 00 00 01 prefixed VPS/SPS/PPS blob length */
    uint32_t num_temporal_layers;
    int      configured;
    int      sent_params;
    uint8_t  param_blob[ZIZHAN_VPU_MAX_PARAM_BLOB];
} ZizhanVpuNalState;

ZIZHAN_VPU_INLINE uint16_t zizhan_vpu_be16_get(const uint8_t *p) {
    return (uint16_t)(((uint16_t)p[0] << 8) | (uint16_t)p[1]);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_be_len_get(const uint8_t *p, uint32_t width) {
    if (width == 1u) {
        return (uint32_t)p[0];
    }
    if (width == 2u) {
        return ((uint32_t)p[0] << 8) | (uint32_t)p[1];
    }
    if (width == 4u) {
        return ((uint32_t)p[0] << 24) |
               ((uint32_t)p[1] << 16) |
               ((uint32_t)p[2] << 8) |
               (uint32_t)p[3];
    }
    return 0u;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_nal_append_annexb(uint8_t *dst,
                                                   size_t dst_cap,
                                                   size_t *io_written,
                                                   const uint8_t *nal,
                                                   size_t nal_len) {
    if (!dst || !io_written || !nal || nal_len == 0u || *io_written > dst_cap) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }
    const size_t rem = dst_cap - *io_written;
    if (rem < 4u || nal_len > rem - 4u) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }
    /* Enforce forbidden_zero_bit == 0 on both H.264 (1B header) and HEVC (2B header) */
    if ((nal[0] & 0x80u) != 0u) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }
    uint8_t *out = dst + *io_written;
    out[0] = 0x00u;
    out[1] = 0x00u;
    out[2] = 0x00u;
    out[3] = 0x01u;
    zizhan_vpu_mem_copy_local(out + 4u, nal, nal_len);
    *io_written += 4u + nal_len;
    return ZIZHAN_VPU_STATUS_OK;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_h264_nal_is_vcl_key(uint8_t hdr) {
    return ((hdr & 0x1fu) == 5u) ? 1 : 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_h264_nal_is_vcl(uint8_t hdr) {
    const uint8_t t = (uint8_t)(hdr & 0x1fu);
    return (t >= 1u && t <= 5u) ? 1 : 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_h264_nal_is_param(uint8_t hdr) {
    const uint8_t t = (uint8_t)(hdr & 0x1fu);
    return (t == 7u || t == 8u) ? 1 : 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_hevc_nal_is_vcl_key(uint8_t hdr0) {
    const uint8_t t = (uint8_t)((hdr0 >> 1) & 0x3fu);
    return (t >= 16u && t <= 21u) ? 1 : 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_hevc_nal_is_vcl(uint8_t hdr0) {
    const uint8_t t = (uint8_t)((hdr0 >> 1) & 0x3fu);
    return (t < 32u) ? 1 : 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_hevc_nal_is_param(uint8_t hdr0) {
    const uint8_t t = (uint8_t)((hdr0 >> 1) & 0x3fu);
    return (t == 32u || t == 33u || t == 34u) ? 1 : 0;
}

/* Parses ISO/IEC 14496-15 AVCDecoderConfigurationRecord (avcC) */
ZIZHAN_VPU_INLINE int zizhan_vpu_parse_avcc(ZizhanVpuNalState *st,
                                            const uint8_t *avcc,
                                            size_t len) {
    if (!st || !avcc || len < 7u) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }
    if (avcc[0] != 1u) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }
    const uint32_t len_bytes = (uint32_t)(avcc[4] & 0x3u) + 1u;
    if (len_bytes == 3u) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }
    const uint32_t num_sps = (uint32_t)(avcc[5] & 0x1fu);
    if (num_sps == 0u) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }

    size_t pos = 6u;
    size_t out_pos = 0u;
    for (uint32_t i = 0u; i < num_sps; ++i) {
        if (len - pos < 2u) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        const uint16_t sps_len = zizhan_vpu_be16_get(avcc + pos);
        pos += 2u;
        if (sps_len < 4u || len - pos < (size_t)sps_len) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        if ((avcc[pos] & 0x1fu) != 7u) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        if (zizhan_vpu_nal_append_annexb(
                st->param_blob, sizeof(st->param_blob), &out_pos, avcc + pos, sps_len) != 0) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        pos += sps_len;
    }

    if (len - pos < 1u) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }
    const uint32_t num_pps = (uint32_t)avcc[pos++];
    if (num_pps == 0u || num_pps > 64u) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }
    for (uint32_t i = 0u; i < num_pps; ++i) {
        if (len - pos < 2u) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        const uint16_t pps_len = zizhan_vpu_be16_get(avcc + pos);
        pos += 2u;
        if (pps_len < 1u || len - pos < (size_t)pps_len) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        if ((avcc[pos] & 0x1fu) != 8u) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        if (zizhan_vpu_nal_append_annexb(
                st->param_blob, sizeof(st->param_blob), &out_pos, avcc + pos, pps_len) != 0) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        pos += pps_len;
    }

    st->nal_length_bytes = len_bytes;
    st->param_bytes = (uint32_t)out_pos;
    st->num_temporal_layers = 1u;
    return ZIZHAN_VPU_STATUS_OK;
}

/* Parses ISO/IEC 14496-15 HEVCDecoderConfigurationRecord (hvcC) */
ZIZHAN_VPU_INLINE int zizhan_vpu_parse_hvcc(ZizhanVpuNalState *st,
                                            const uint8_t *hvcc,
                                            size_t len) {
    if (!st || !hvcc || len < 23u) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }
    if (hvcc[0] != 1u) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }
    const uint32_t len_bytes = (uint32_t)(hvcc[21] & 0x3u) + 1u;
    if (len_bytes == 3u) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }
    const uint32_t temporal = (uint32_t)((hvcc[21] >> 3) & 0x7u);
    const uint32_t num_arrays = (uint32_t)hvcc[22];
    if (num_arrays == 0u || num_arrays > 32u) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }

    size_t pos = 23u;
    size_t out_pos = 0u;
    uint32_t seen_mask = 0u;

    for (uint32_t a = 0u; a < num_arrays; ++a) {
        if (len - pos < 3u) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        const uint8_t arr_type = (uint8_t)(hvcc[pos] & 0x3fu);
        const uint16_t num_nalus = zizhan_vpu_be16_get(hvcc + pos + 1u);
        pos += 3u;
        if (num_nalus > 64u) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        for (uint16_t n = 0u; n < num_nalus; ++n) {
            if (len - pos < 2u) {
                return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
            }
            const uint16_t nalu_len = zizhan_vpu_be16_get(hvcc + pos);
            pos += 2u;
            if (nalu_len < 2u || len - pos < (size_t)nalu_len) {
                return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
            }
            const uint8_t hdr_type = (uint8_t)((hvcc[pos] >> 1) & 0x3fu);
            if ((hvcc[pos] & 0x80u) != 0u || hdr_type != arr_type) {
                return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
            }
            if (arr_type == 32u || arr_type == 33u || arr_type == 34u) {
                if (zizhan_vpu_nal_append_annexb(
                        st->param_blob, sizeof(st->param_blob), &out_pos,
                        hvcc + pos, nalu_len) != 0) {
                    return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
                }
                if (arr_type == 32u) {
                    seen_mask |= 1u;
                } else if (arr_type == 33u) {
                    seen_mask |= 2u;
                } else {
                    seen_mask |= 4u;
                }
            }
            pos += nalu_len;
        }
    }

    /* Require at least SPS(33) and PPS(34) */
    if ((seen_mask & 6u) != 6u || out_pos == 0u) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }
    st->nal_length_bytes = len_bytes;
    st->param_bytes = (uint32_t)out_pos;
    st->num_temporal_layers = (temporal > 0u) ? temporal : 1u;
    return ZIZHAN_VPU_STATUS_OK;
}

/* Normalizes an Annex-B buffer (3- or 4-byte start codes) into canonical 4-byte 00 00 00 01 NALs */
ZIZHAN_VPU_INLINE int zizhan_vpu_normalize_annexb_buf(uint32_t codec,
                                                      const uint8_t *src,
                                                      size_t src_len,
                                                      uint8_t *dst,
                                                      size_t dst_cap,
                                                      size_t *out_len,
                                                      int *out_has_param,
                                                      int *out_has_vcl,
                                                      int *out_is_key) {
    if (!src || src_len < 4u || !dst || !out_len) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }
    *out_len = 0u;
    if (out_has_param) {
        *out_has_param = 0;
    }
    if (out_has_vcl) {
        *out_has_vcl = 0;
    }
    if (out_is_key) {
        *out_is_key = 0;
    }

    size_t i = 0u;
    /* Must start with 00 00 01 or 00 00 00 01 */
    if (!(src[0] == 0x00u && src[1] == 0x00u &&
          (src[2] == 0x01u || (src[2] == 0x00u && src_len >= 5u && src[3] == 0x01u)))) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }

    uint32_t nal_count = 0u;
    while (i < src_len) {
        size_t sc_len = 0u;
        if (src_len - i >= 4u &&
            src[i] == 0x00u && src[i + 1u] == 0x00u &&
            src[i + 2u] == 0x00u && src[i + 3u] == 0x01u) {
            sc_len = 4u;
        } else if (src_len - i >= 3u &&
                   src[i] == 0x00u && src[i + 1u] == 0x00u && src[i + 2u] == 0x01u) {
            sc_len = 3u;
        } else {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }

        const size_t nal_start = i + sc_len;
        size_t j = nal_start;
        while (j < src_len) {
            if (src_len - j >= 4u &&
                src[j] == 0x00u && src[j + 1u] == 0x00u &&
                src[j + 2u] == 0x00u && src[j + 3u] == 0x01u) {
                break;
            }
            if (src_len - j >= 3u &&
                src[j] == 0x00u && src[j + 1u] == 0x00u && src[j + 2u] == 0x01u) {
                break;
            }
            ++j;
        }
        const size_t nal_len = j - nal_start;
        const size_t min_hdr = (codec == ZIZHAN_VPU_CODEC_HEVC) ? 2u : 1u;
        if (nal_len < min_hdr) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        const uint8_t hdr0 = src[nal_start];
        if (codec == ZIZHAN_VPU_CODEC_H264) {
            if (zizhan_vpu_h264_nal_is_param(hdr0) && out_has_param) {
                *out_has_param = 1;
            }
            if (zizhan_vpu_h264_nal_is_vcl(hdr0) && out_has_vcl) {
                *out_has_vcl = 1;
            }
            if (zizhan_vpu_h264_nal_is_vcl_key(hdr0) && out_is_key) {
                *out_is_key = 1;
            }
        } else if (codec == ZIZHAN_VPU_CODEC_HEVC) {
            if (zizhan_vpu_hevc_nal_is_param(hdr0) && out_has_param) {
                *out_has_param = 1;
            }
            if (zizhan_vpu_hevc_nal_is_vcl(hdr0) && out_has_vcl) {
                *out_has_vcl = 1;
            }
            if (zizhan_vpu_hevc_nal_is_vcl_key(hdr0) && out_is_key) {
                *out_is_key = 1;
            }
        }

        const int rc = zizhan_vpu_nal_append_annexb(dst, dst_cap, out_len, src + nal_start, nal_len);
        if (rc != ZIZHAN_VPU_STATUS_OK) {
            return rc;
        }
        ++nal_count;
        i = j;
    }

    return (nal_count > 0u) ? ZIZHAN_VPU_STATUS_OK : ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_nal_configure(ZizhanVpuNalState *st,
                                               uint32_t codec,
                                               uint32_t nal_format,
                                               const uint8_t *extradata,
                                               size_t extradata_bytes) {
    if (!st) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    zizhan_vpu_mem_zero_local(st, sizeof(*st));
    if (codec != ZIZHAN_VPU_CODEC_H264 && codec != ZIZHAN_VPU_CODEC_HEVC) {
        return ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED;
    }
    if (extradata_bytes > ZIZHAN_VPU_EXTRADATA_MAX_BYTES ||
        (extradata_bytes > 0u && !extradata)) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    st->codec = codec;
    st->nal_format = nal_format;

    if (nal_format == ZIZHAN_VPU_NAL_FMT_ANNEXB) {
        st->nal_length_bytes = 0u;
        st->num_temporal_layers = 1u;
        if (extradata_bytes > 0u) {
            size_t norm_len = 0u;
            int has_param = 0;
            int has_vcl = 0;
            const int rc = zizhan_vpu_normalize_annexb_buf(
                codec, extradata, extradata_bytes,
                st->param_blob, sizeof(st->param_blob),
                &norm_len, &has_param, &has_vcl, NULL);
            if (rc != ZIZHAN_VPU_STATUS_OK || !has_param || has_vcl) {
                return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
            }
            st->param_bytes = (uint32_t)norm_len;
        }
        st->configured = 1;
        return ZIZHAN_VPU_STATUS_OK;
    }

    if (nal_format == ZIZHAN_VPU_NAL_FMT_AVCC) {
        if (codec != ZIZHAN_VPU_CODEC_H264 || extradata_bytes == 0u) {
            return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
        }
        const int rc = zizhan_vpu_parse_avcc(st, extradata, extradata_bytes);
        if (rc != ZIZHAN_VPU_STATUS_OK) {
            return rc;
        }
        st->configured = 1;
        return ZIZHAN_VPU_STATUS_OK;
    }

    if (nal_format == ZIZHAN_VPU_NAL_FMT_HVCC) {
        if (codec != ZIZHAN_VPU_CODEC_HEVC || extradata_bytes == 0u) {
            return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
        }
        const int rc = zizhan_vpu_parse_hvcc(st, extradata, extradata_bytes);
        if (rc != ZIZHAN_VPU_STATUS_OK) {
            return rc;
        }
        st->configured = 1;
        return ZIZHAN_VPU_STATUS_OK;
    }

    return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
}

/* Converts one frame access unit (ANNEXB, AVCC, or HVCC) into canonical 4-byte Annex-B in dst.
 * Automatically prepends cached VPS/SPS/PPS on the first access unit and on keyframes lacking
 * in-band parameter sets. */
ZIZHAN_VPU_INLINE int zizhan_vpu_nal_to_annexb(ZizhanVpuNalState *st,
                                               const uint8_t *src,
                                               size_t src_len,
                                               uint8_t *dst,
                                               size_t dst_cap,
                                               size_t *out_bytes,
                                               int *out_is_keyframe) {
    if (!st || !st->configured || !src || src_len == 0u || !dst || !out_bytes) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    *out_bytes = 0u;
    if (out_is_keyframe) {
        *out_is_keyframe = 0;
    }

    if (st->nal_format == ZIZHAN_VPU_NAL_FMT_ANNEXB) {
        /* First scan whether parameter sets are present by normalizing directly or after prefix */
        int has_param = 0;
        int has_vcl = 0;
        int is_key = 0;
        size_t written = 0u;

        /* Scan the full Annex-B AU to detect in-band parameter sets and keyframes even when
         * AUD/SEI NAL units precede an IDR/IRAP VCL slice. */
        int scan_has_param = 0;
        int scan_is_key = 0;
        size_t scan_i = 0u;
        const size_t scan_min_hdr = (st->codec == ZIZHAN_VPU_CODEC_HEVC) ? 2u : 1u;
        while (scan_i < src_len) {
            size_t sc_len = 0u;
            if (src_len - scan_i >= 4u &&
                src[scan_i] == 0x00u && src[scan_i + 1u] == 0x00u &&
                src[scan_i + 2u] == 0x00u && src[scan_i + 3u] == 0x01u) {
                sc_len = 4u;
            } else if (src_len - scan_i >= 3u &&
                       src[scan_i] == 0x00u && src[scan_i + 1u] == 0x00u && src[scan_i + 2u] == 0x01u) {
                sc_len = 3u;
            } else {
                return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
            }
            const size_t nal_start = scan_i + sc_len;
            size_t scan_j = nal_start;
            while (scan_j < src_len) {
                if (src_len - scan_j >= 4u &&
                    src[scan_j] == 0x00u && src[scan_j + 1u] == 0x00u &&
                    src[scan_j + 2u] == 0x00u && src[scan_j + 3u] == 0x01u) {
                    break;
                }
                if (src_len - scan_j >= 3u &&
                    src[scan_j] == 0x00u && src[scan_j + 1u] == 0x00u && src[scan_j + 2u] == 0x01u) {
                    break;
                }
                ++scan_j;
            }
            if (scan_j - nal_start < scan_min_hdr) {
                return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
            }
            const uint8_t hdr0 = src[nal_start];
            if ((hdr0 & 0x80u) != 0u) {
                return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
            }
            if (st->codec == ZIZHAN_VPU_CODEC_H264) {
                if (zizhan_vpu_h264_nal_is_param(hdr0)) {
                    scan_has_param = 1;
                }
                if (zizhan_vpu_h264_nal_is_vcl_key(hdr0)) {
                    scan_is_key = 1;
                }
            } else {
                if (zizhan_vpu_hevc_nal_is_param(hdr0)) {
                    scan_has_param = 1;
                }
                if (zizhan_vpu_hevc_nal_is_vcl_key(hdr0)) {
                    scan_is_key = 1;
                }
            }
            scan_i = scan_j;
        }
        if (!scan_has_param && st->param_bytes > 0u && (!st->sent_params || scan_is_key)) {
            if (st->param_bytes > dst_cap) {
                return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
            }
            zizhan_vpu_mem_copy_local(dst, st->param_blob, st->param_bytes);
            written = st->param_bytes;
        }

        size_t body_bytes = 0u;
        const int rc = zizhan_vpu_normalize_annexb_buf(
            st->codec, src, src_len,
            dst + written, dst_cap - written,
            &body_bytes, &has_param, &has_vcl, &is_key);
        if (rc != ZIZHAN_VPU_STATUS_OK || !has_vcl) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        if (!st->sent_params && !has_param && written == 0u) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        st->sent_params = 1;
        *out_bytes = written + body_bytes;
        if (out_is_keyframe) {
            *out_is_keyframe = is_key;
        }
        return ZIZHAN_VPU_STATUS_OK;
    }

    /* Length-prefixed AVCC / HVCC path: Pass 1 validates framing & detects in-band params / keyframe */
    const uint32_t lw = st->nal_length_bytes;
    if (lw != 1u && lw != 2u && lw != 4u) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    const size_t min_hdr = (st->codec == ZIZHAN_VPU_CODEC_HEVC) ? 2u : 1u;
    size_t pos = 0u;
    int has_param = 0;
    int has_vcl = 0;
    int is_key = 0;
    uint32_t nal_count = 0u;

    while (pos < src_len) {
        if (src_len - pos < (size_t)lw) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        const uint32_t nal_len = zizhan_vpu_be_len_get(src + pos, lw);
        pos += lw;
        if (nal_len < min_hdr || src_len - pos < (size_t)nal_len) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        const uint8_t hdr0 = src[pos];
        if ((hdr0 & 0x80u) != 0u) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        if (st->codec == ZIZHAN_VPU_CODEC_H264) {
            if (zizhan_vpu_h264_nal_is_param(hdr0)) {
                has_param = 1;
            }
            if (zizhan_vpu_h264_nal_is_vcl(hdr0)) {
                has_vcl = 1;
            }
            if (zizhan_vpu_h264_nal_is_vcl_key(hdr0)) {
                is_key = 1;
            }
        } else {
            if (zizhan_vpu_hevc_nal_is_param(hdr0)) {
                has_param = 1;
            }
            if (zizhan_vpu_hevc_nal_is_vcl(hdr0)) {
                has_vcl = 1;
            }
            if (zizhan_vpu_hevc_nal_is_vcl_key(hdr0)) {
                is_key = 1;
            }
        }
        pos += nal_len;
        ++nal_count;
    }

    if (nal_count == 0u || !has_vcl) {
        return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }

    size_t written = 0u;
    if (!has_param && (!st->sent_params || is_key)) {
        if (st->param_bytes == 0u || st->param_bytes > dst_cap) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        zizhan_vpu_mem_copy_local(dst, st->param_blob, st->param_bytes);
        written = st->param_bytes;
    }

    /* Pass 2 emits canonical 4-byte 00 00 00 01 start codes.
     * Re-validate framing on every NAL because src may reside in user-writable shared memory
     * (TOCTOU double-fetch guard). */
    pos = 0u;
    while (pos < src_len) {
        if (src_len - pos < (size_t)lw) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        const uint32_t nal_len = zizhan_vpu_be_len_get(src + pos, lw);
        pos += lw;
        if (nal_len < min_hdr || src_len - pos < (size_t)nal_len) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        const int rc = zizhan_vpu_nal_append_annexb(dst, dst_cap, &written, src + pos, nal_len);
        if (rc != ZIZHAN_VPU_STATUS_OK) {
            return rc;
        }
        pos += nal_len;
    }

    st->sent_params = 1;
    *out_bytes = written;
    if (out_is_keyframe) {
        *out_is_keyframe = is_key;
    }
    return ZIZHAN_VPU_STATUS_OK;
}

/* Side-effect-free sync-sample (H.264 IDR / HEVC IRAP) detector for post-WillSleep hot recovery.
 * Returns 1 if the access unit contains a VCL sync keyframe, 0 if non-sync VCL, or < 0 if corrupt. */
ZIZHAN_VPU_INLINE int zizhan_vpu_nal_is_sync_au(const ZizhanVpuNalState *st,
                                                const uint8_t *src,
                                                size_t src_len) {
    if (!st || !st->configured || !src || src_len == 0u) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    if (st->nal_format == ZIZHAN_VPU_NAL_FMT_ANNEXB) {
        if (src_len < 4u) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        int has_vcl = 0;
        int is_key = 0;
        size_t i = 0u;
        const size_t min_hdr = (st->codec == ZIZHAN_VPU_CODEC_HEVC) ? 2u : 1u;
        while (i < src_len) {
            size_t sc_len = 0u;
            if (src_len - i >= 4u &&
                src[i] == 0x00u && src[i + 1u] == 0x00u &&
                src[i + 2u] == 0x00u && src[i + 3u] == 0x01u) {
                sc_len = 4u;
            } else if (src_len - i >= 3u &&
                       src[i] == 0x00u && src[i + 1u] == 0x00u && src[i + 2u] == 0x01u) {
                sc_len = 3u;
            } else {
                return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
            }
            const size_t nal_start = i + sc_len;
            size_t j = nal_start;
            while (j < src_len) {
                if (src_len - j >= 4u &&
                    src[j] == 0x00u && src[j + 1u] == 0x00u &&
                    src[j + 2u] == 0x00u && src[j + 3u] == 0x01u) {
                    break;
                }
                if (src_len - j >= 3u &&
                    src[j] == 0x00u && src[j + 1u] == 0x00u && src[j + 2u] == 0x01u) {
                    break;
                }
                ++j;
            }
            if (j - nal_start < min_hdr) {
                return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
            }
            const uint8_t hdr0 = src[nal_start];
            if ((hdr0 & 0x80u) != 0u) {
                return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
            }
            if (st->codec == ZIZHAN_VPU_CODEC_H264) {
                if (zizhan_vpu_h264_nal_is_vcl(hdr0)) {
                    has_vcl = 1;
                }
                if (zizhan_vpu_h264_nal_is_vcl_key(hdr0)) {
                    is_key = 1;
                }
            } else {
                if (zizhan_vpu_hevc_nal_is_vcl(hdr0)) {
                    has_vcl = 1;
                }
                if (zizhan_vpu_hevc_nal_is_vcl_key(hdr0)) {
                    is_key = 1;
                }
            }
            i = j;
        }
        return has_vcl ? is_key : ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
    }

    const uint32_t lw = st->nal_length_bytes;
    if (lw != 1u && lw != 2u && lw != 4u) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    const size_t min_hdr = (st->codec == ZIZHAN_VPU_CODEC_HEVC) ? 2u : 1u;
    size_t pos = 0u;
    int has_vcl = 0;
    int is_key = 0;
    while (pos < src_len) {
        if (src_len - pos < (size_t)lw) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        const uint32_t nal_len = zizhan_vpu_be_len_get(src + pos, lw);
        pos += lw;
        if (nal_len < min_hdr || src_len - pos < (size_t)nal_len) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        const uint8_t hdr0 = src[pos];
        if ((hdr0 & 0x80u) != 0u) {
            return ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
        }
        if (st->codec == ZIZHAN_VPU_CODEC_H264) {
            if (zizhan_vpu_h264_nal_is_vcl(hdr0)) {
                has_vcl = 1;
            }
            if (zizhan_vpu_h264_nal_is_vcl_key(hdr0)) {
                is_key = 1;
            }
        } else {
            if (zizhan_vpu_hevc_nal_is_vcl(hdr0)) {
                has_vcl = 1;
            }
            if (zizhan_vpu_hevc_nal_is_vcl_key(hdr0)) {
                is_key = 1;
            }
        }
        pos += nal_len;
    }
    return has_vcl ? is_key : ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT;
}

#ifdef __cplusplus
} /* extern "C" */
#endif

#endif /* ZIZHAN_VPU_NAL_CONVERT_H */
