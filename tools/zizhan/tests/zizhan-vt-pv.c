/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3 (VPU-03b-2): Host ASan/UBSan + adversarial fuzz regression suite for ZizhanVtPvProto.h
 * ('vtpv' FigAtom wire codec, bounded bplist00 reader/writer, '=fds' QuickTime avcC/hvcC & '=sbf'
 * CMSampleBuffer parsers, ,ver=4 capability negotiation, selectors 0..4, MiniIOSurface 128x32=4096
 * zero-copy & bounded NV12 bounce-copy validators) and end-to-end H.264/HEVC VideoToolbox session
 * lifecycles over ZizhanVpuMultiPlan.h + ArmSmmu4KLive dual-SID 0x2180+0x2187 + 1500 ms Step 10 PM. */

#include <assert.h>
#include <inttypes.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ZizhanVpuServiceProto.h"
#include "ZizhanVtPvProto.h"
#include "../../ArmDTPlatform/ZizhanSleepPlan.h"
#include "../../PongAdreno/ArmSmmu4K/ArmSmmu4KLive.h"

static void vt_le16_put(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xffu);
    p[1] = (uint8_t)(v >> 8);
}

static void vt_le64_put(uint8_t *p, uint64_t v) {
    zizhan_vpu_le32_put(p, (uint32_t)(v & 0xffffffffULL));
    zizhan_vpu_le32_put(p + 4u, (uint32_t)(v >> 32));
}

static size_t build_bplist_single_ascii(uint8_t *dst, size_t cap, const char *str) {
    ZizhanVtPlistWriter pw;
    zizhan_vtpv_bplist_writer_init(&pw, dst, cap);
    const uint8_t s = zizhan_vtpv_bplist_add_ascii(&pw, str);
    return zizhan_vtpv_bplist_finish(&pw, s);
}

static size_t build_bplist_single_data(uint8_t *dst, size_t cap, const uint8_t *raw, size_t raw_len) {
    /* Minimal valid bplist00 with 1 CFData top-level object (0x40|len or 0x4f + 0x11 u16be len) */
    assert(raw_len <= 4096u && cap >= raw_len + 64u);
    size_t pos = 0u;
    memcpy(dst + pos, "bplist00", 8u);
    pos += 8u;
    if (raw_len < 15u) {
        dst[pos++] = (uint8_t)(0x40u | raw_len);
    } else {
        dst[pos++] = 0x4fu;
        dst[pos++] = 0x11u;
        zizhan_vtpv_be16_put(dst + pos, (uint16_t)raw_len);
        pos += 2u;
    }
    memcpy(dst + pos, raw, raw_len);
    pos += raw_len;
    const size_t off_tbl = pos;
    zizhan_vtpv_be16_put(dst + pos, 8u); /* object 0 at offset 8 */
    pos += 2u;
    memset(dst + pos, 0, 32u);
    dst[pos + 6u] = 2u; /* offset_size = 2 */
    dst[pos + 7u] = 1u; /* ref_size = 1 */
    zizhan_vtpv_be64_put(dst + pos + 8u, 1ULL);
    zizhan_vtpv_be64_put(dst + pos + 16u, 0ULL);
    zizhan_vtpv_be64_put(dst + pos + 24u, (uint64_t)off_tbl);
    pos += 32u;
    return pos;
}

static size_t build_bplist_single_int(uint8_t *dst, size_t cap, int64_t val) {
    ZizhanVtPlistWriter pw;
    zizhan_vtpv_bplist_writer_init(&pw, dst, cap);
    const uint8_t iv = zizhan_vtpv_bplist_add_int(&pw, val);
    return zizhan_vtpv_bplist_finish(&pw, iv);
}

static size_t build_bplist_single_utf16be(uint8_t *dst, size_t cap, const uint16_t *u16, size_t count) {
    assert(count > 0u && count < 15u && cap >= 8u + 1u + count * 2u + 34u);
    size_t pos = 0u;
    memcpy(dst + pos, "bplist00", 8u);
    pos += 8u;
    dst[pos++] = (uint8_t)(0x60u | count);
    for (size_t i = 0u; i < count; ++i) {
        zizhan_vtpv_be16_put(dst + pos, u16[i]);
        pos += 2u;
    }
    const size_t off_tbl = pos;
    zizhan_vtpv_be16_put(dst + pos, 8u);
    pos += 2u;
    memset(dst + pos, 0, 32u);
    dst[pos + 6u] = 2u;
    dst[pos + 7u] = 1u;
    zizhan_vtpv_be64_put(dst + pos + 8u, 1ULL);
    zizhan_vtpv_be64_put(dst + pos + 16u, 0ULL);
    zizhan_vtpv_be64_put(dst + pos + 24u, (uint64_t)off_tbl);
    pos += 32u;
    return pos;
}

static size_t build_bplist_single_f64_bits(uint8_t *dst, size_t cap, uint64_t ieee_bits) {
    assert(cap >= 56u);
    size_t pos = 0u;
    memcpy(dst + pos, "bplist00", 8u);
    pos += 8u;
    dst[pos++] = 0x23u; /* 8-byte IEEE-754 real */
    zizhan_vtpv_be64_put(dst + pos, ieee_bits);
    pos += 8u;
    const size_t off_tbl = pos;
    zizhan_vtpv_be16_put(dst + pos, 8u);
    pos += 2u;
    memset(dst + pos, 0, 32u);
    dst[pos + 6u] = 2u;
    dst[pos + 7u] = 1u;
    zizhan_vtpv_be64_put(dst + pos + 8u, 1ULL);
    zizhan_vtpv_be64_put(dst + pos + 16u, 0ULL);
    zizhan_vtpv_be64_put(dst + pos + 24u, (uint64_t)off_tbl);
    pos += 32u;
    return pos;
}

/* Builds a 22H374-authentic 'fdsc' atom (_vtParavirtualizationAtomWriterAppendCMFormatDescription
 * @ 0x192ad9268): BE FigAtom headers + LE 'mdia'/'vdim'/'codc'/'idxk' + bplist 'strk'/'datv'/'nmbv' */
static size_t build_mock_fdsc_atom(uint8_t *dst,
                                   uint32_t codec_cc,
                                   uint32_t width,
                                   uint32_t height,
                                   const char *cfg_key,
                                   const uint8_t *cfg_bytes,
                                   size_t cfg_len,
                                   int use_idxk49,
                                   uint32_t field_count) {
    size_t pos = 8u; /* 'fdsc' header */
    /* 'mdia' (12B): u32le('vide') */
    zizhan_vtpv_be32_put(dst + pos, 12u);
    zizhan_vtpv_be32_put(dst + pos + 4u, ZIZHAN_VTPV_ATOM_MDIA);
    zizhan_vpu_le32_put(dst + pos + 8u, ZIZHAN_VTPV_ATOM_VIDE);
    pos += 12u;

    /* 'vdim' (16B): u32le(width), u32le(height) */
    zizhan_vtpv_be32_put(dst + pos, 16u);
    zizhan_vtpv_be32_put(dst + pos + 4u, ZIZHAN_VTPV_ATOM_VDIM);
    zizhan_vpu_le32_put(dst + pos + 8u, width);
    zizhan_vpu_le32_put(dst + pos + 12u, height);
    pos += 16u;

    /* 'codc' (12B): u32le(codec_cc) */
    zizhan_vtpv_be32_put(dst + pos, 12u);
    zizhan_vtpv_be32_put(dst + pos + 4u, ZIZHAN_VTPV_ATOM_CODC);
    zizhan_vpu_le32_put(dst + pos + 8u, codec_cc);
    pos += 12u;

    /* 'extn' -> 'dict' */
    const size_t extn_hdr = pos;
    pos += 8u;
    const size_t outer_dict_hdr = pos;
    pos += 8u;

    /* Optional benign 'bulv' key-value pair to exercise typed value skipping */
    {
        const size_t kv_hdr = pos;
        pos += 8u;
        zizhan_vtpv_be32_put(dst + pos, 10u);
        zizhan_vtpv_be32_put(dst + pos + 4u, ZIZHAN_VTPV_ATOM_IDXK);
        vt_le16_put(dst + pos + 8u, 11u);
        pos += 10u;
        uint8_t bp_bool[128];
        ZizhanVtPlistWriter bpw;
        zizhan_vtpv_bplist_writer_init(&bpw, bp_bool, sizeof(bp_bool));
        const size_t blen = zizhan_vtpv_bplist_finish(&bpw, zizhan_vtpv_bplist_add_bool(&bpw, 1));
        zizhan_vtpv_be32_put(dst + pos, (uint32_t)(8u + blen));
        zizhan_vtpv_be32_put(dst + pos + 4u, ZIZHAN_VTPV_ATOM_BULV);
        memcpy(dst + pos + 8u, bp_bool, blen);
        pos += 8u + blen;
        zizhan_vtpv_be32_put(dst + kv_hdr, (uint32_t)(pos - kv_hdr));
        zizhan_vtpv_be32_put(dst + kv_hdr + 4u, ZIZHAN_VTPV_ATOM_KEYV);
    }

    /* Optional FieldCount ('idxk' = 62 -> 'nmbv') */
    if (field_count != 0u) {
        const size_t kv_hdr = pos;
        pos += 8u;
        zizhan_vtpv_be32_put(dst + pos, 10u);
        zizhan_vtpv_be32_put(dst + pos + 4u, ZIZHAN_VTPV_ATOM_IDXK);
        vt_le16_put(dst + pos + 8u, 62u /* FieldCount */);
        pos += 10u;
        uint8_t bp_int[128];
        const size_t ilen = build_bplist_single_int(bp_int, sizeof(bp_int), (int64_t)field_count);
        zizhan_vtpv_be32_put(dst + pos, (uint32_t)(8u + ilen));
        zizhan_vtpv_be32_put(dst + pos + 4u, ZIZHAN_VTPV_ATOM_NMBV);
        memcpy(dst + pos + 8u, bp_int, ilen);
        pos += 8u + ilen;
        zizhan_vtpv_be32_put(dst + kv_hdr, (uint32_t)(pos - kv_hdr));
        zizhan_vtpv_be32_put(dst + kv_hdr + 4u, ZIZHAN_VTPV_ATOM_KEYV);
    }

    /* SampleDescriptionExtensionAtoms ('idxk'=49 or 'strk') -> inner 'dict' -> 'avcC'/'hvcC' 'datv' */
    if (cfg_key && cfg_bytes && cfg_len > 0u) {
        const size_t kv_outer = pos;
        pos += 8u;
        if (use_idxk49) {
            zizhan_vtpv_be32_put(dst + pos, 10u);
            zizhan_vtpv_be32_put(dst + pos + 4u, ZIZHAN_VTPV_ATOM_IDXK);
            vt_le16_put(dst + pos + 8u, 49u /* SampleDescriptionExtensionAtoms */);
            pos += 10u;
        } else {
            uint8_t bp_k[256];
            const size_t klen = build_bplist_single_ascii(
                bp_k, sizeof(bp_k), "SampleDescriptionExtensionAtoms");
            zizhan_vtpv_be32_put(dst + pos, (uint32_t)(8u + klen));
            zizhan_vtpv_be32_put(dst + pos + 4u, ZIZHAN_VTPV_ATOM_STRK);
            memcpy(dst + pos + 8u, bp_k, klen);
            pos += 8u + klen;
        }

        const size_t inner_dict = pos;
        pos += 8u;
        const size_t kv_inner = pos;
        pos += 8u;

        uint8_t bp_ck[128];
        const size_t ck_len = build_bplist_single_ascii(bp_ck, sizeof(bp_ck), cfg_key);
        zizhan_vtpv_be32_put(dst + pos, (uint32_t)(8u + ck_len));
        zizhan_vtpv_be32_put(dst + pos + 4u, ZIZHAN_VTPV_ATOM_STRK);
        memcpy(dst + pos + 8u, bp_ck, ck_len);
        pos += 8u + ck_len;

        uint8_t bp_dat[1536];
        const size_t dl = build_bplist_single_data(bp_dat, sizeof(bp_dat), cfg_bytes, cfg_len);
        zizhan_vtpv_be32_put(dst + pos, (uint32_t)(8u + dl));
        zizhan_vtpv_be32_put(dst + pos + 4u, ZIZHAN_VTPV_ATOM_DATV);
        memcpy(dst + pos + 8u, bp_dat, dl);
        pos += 8u + dl;

        zizhan_vtpv_be32_put(dst + kv_inner, (uint32_t)(pos - kv_inner));
        zizhan_vtpv_be32_put(dst + kv_inner + 4u, ZIZHAN_VTPV_ATOM_KEYV);
        zizhan_vtpv_be32_put(dst + inner_dict, (uint32_t)(pos - inner_dict));
        zizhan_vtpv_be32_put(dst + inner_dict + 4u, ZIZHAN_VTPV_ATOM_DICT);
        zizhan_vtpv_be32_put(dst + kv_outer, (uint32_t)(pos - kv_outer));
        zizhan_vtpv_be32_put(dst + kv_outer + 4u, ZIZHAN_VTPV_ATOM_KEYV);
    }

    zizhan_vtpv_be32_put(dst + outer_dict_hdr, (uint32_t)(pos - outer_dict_hdr));
    zizhan_vtpv_be32_put(dst + outer_dict_hdr + 4u, ZIZHAN_VTPV_ATOM_DICT);
    zizhan_vtpv_be32_put(dst + extn_hdr, (uint32_t)(pos - extn_hdr));
    zizhan_vtpv_be32_put(dst + extn_hdr + 4u, ZIZHAN_VTPV_ATOM_EXTN);
    zizhan_vtpv_be32_put(dst + 0u, (uint32_t)pos);
    zizhan_vtpv_be32_put(dst + 4u, ZIZHAN_VTPV_ATOM_FDSC);
    return pos;
}

/* =========================================================================
 * 1. 'vtpv' FigAtom Wire Codec, Adversarial Malformed Inputs & 2500x Fuzzer
 * ========================================================================= */

static uint64_t xorshift64(uint64_t *state) {
    uint64_t x = *state;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    *state = x;
    return x;
}

static void test_figatom_codec_and_fuzz(void) {
    uint8_t *buf = (uint8_t *)calloc(1u, 65536u);
    assert(buf != NULL);

    const uint8_t uuid_a[16] = {
        0x11u, 0x22u, 0x33u, 0x44u, 0x55u, 0x66u, 0x77u, 0x88u,
        0x99u, 0xaau, 0xbbu, 0xccu, 0xddu, 0xeeu, 0xffu, 0x01u
    };
    const uint8_t uuid_b[16] = {
        0xa1u, 0xb2u, 0xc3u, 0xd4u, 0xe5u, 0xf6u, 0x07u, 0x18u,
        0x29u, 0x3au, 0x4bu, 0x5cu, 0x6du, 0x7eu, 0x8fu, 0x90u
    };

    ZizhanVtPvWriter w;
    zizhan_vtpv_writer_begin(
        &w, buf, 4096u, ZIZHAN_VTPV_MSG_DFRM, ZIZHAN_VTPV_FLAG_HOST_REQUEST, uuid_a, 0x123456789abcdef0ULL);
    zizhan_vtpv_writer_s32(&w, ZIZHAN_VTPV_KEY_ERR, -12910);
    zizhan_vtpv_writer_u32(&w, ZIZHAN_VTPV_KEY_VER, 4u);
    zizhan_vtpv_writer_s64(&w, ZIZHAN_VTPV_KEY_FRM, -9876543210LL);
    zizhan_vtpv_writer_uuid(&w, ZIZHAN_VTPV_KEY_UUI, uuid_b);
    const uint8_t blob[5] = {0xdeu, 0xadu, 0xbeu, 0xefu, 0x42u};
    zizhan_vtpv_writer_put_param(&w, ZIZHAN_VTPV_KEY_SBF, ZIZHAN_VTPV_CC_T_SBF, blob, sizeof(blob));
    const size_t msg_len = zizhan_vtpv_writer_finish(&w);
    assert(msg_len > ZIZHAN_VTPV_HEADER_BYTES);

    ZizhanVtPvMessage parsed;
    assert(zizhan_vtpv_parse_message(buf, msg_len, &parsed) == 0);
    assert(parsed.size == msg_len);
    assert(parsed.flags == ZIZHAN_VTPV_FLAG_HOST_REQUEST);
    assert(parsed.kind == ZIZHAN_VTPV_MSG_DFRM);
    assert(zizhan_vtpv_uuid_eq(parsed.uuid, uuid_a) == 1);
    assert(zizhan_vtpv_uuid_is_zero(parsed.uuid) == 0);
    assert(parsed.request_id == 0x123456789abcdef0ULL);
    assert(parsed.param_count == 5u);

    int32_t s32 = 0;
    uint32_t u32 = 0u;
    int64_t s64 = 0LL;
    uint8_t got_uuid[16];
    const uint8_t *got_bytes = NULL;
    size_t got_len = 0u;
    assert(zizhan_vtpv_get_s32(&parsed, ZIZHAN_VTPV_KEY_ERR, &s32) == 0 && s32 == -12910);
    assert(zizhan_vtpv_get_u32(&parsed, ZIZHAN_VTPV_KEY_VER, &u32) == 0 && u32 == 4u);
    assert(zizhan_vtpv_get_s64(&parsed, ZIZHAN_VTPV_KEY_FRM, &s64) == 0 && s64 == -9876543210LL);
    assert(zizhan_vtpv_get_uuid(&parsed, ZIZHAN_VTPV_KEY_UUI, got_uuid) == 0);
    assert(zizhan_vtpv_uuid_eq(got_uuid, uuid_b) == 1);
    assert(zizhan_vtpv_get_bytes(&parsed, ZIZHAN_VTPV_KEY_SBF, ZIZHAN_VTPV_CC_T_SBF, &got_bytes, &got_len) == 0);
    assert(got_len == sizeof(blob) && memcmp(got_bytes, blob, sizeof(blob)) == 0);

    /* Writer overflow guard when buffer is 1 byte too small */
    {
        ZizhanVtPvWriter w_small;
        zizhan_vtpv_writer_begin(
            &w_small, buf + 8192u, msg_len - 1u, ZIZHAN_VTPV_MSG_DFRM, 0u, uuid_a, 1ULL);
        zizhan_vtpv_writer_s32(&w_small, ZIZHAN_VTPV_KEY_ERR, 0);
        zizhan_vtpv_writer_u32(&w_small, ZIZHAN_VTPV_KEY_VER, 4u);
        zizhan_vtpv_writer_s64(&w_small, ZIZHAN_VTPV_KEY_FRM, 1LL);
        zizhan_vtpv_writer_uuid(&w_small, ZIZHAN_VTPV_KEY_UUI, uuid_b);
        zizhan_vtpv_writer_put_param(&w_small, ZIZHAN_VTPV_KEY_SBF, ZIZHAN_VTPV_CC_T_SBF, blob, sizeof(blob));
        assert(zizhan_vtpv_writer_finish(&w_small) == 0u);
    }

    /* Adversarial header & 'para' structural corruption checks */
    {
        uint8_t bad[256];
        memcpy(bad, buf, msg_len);
        assert(zizhan_vtpv_parse_message(bad, 47u, &parsed) != 0);
        assert(zizhan_vtpv_parse_message(bad, msg_len - 1u, &parsed) != 0);

        /* Bad magic */
        bad[7] = 'x';
        assert(zizhan_vtpv_parse_message(bad, msg_len, &parsed) != 0);
        memcpy(bad, buf, msg_len);

        /* 0xffffffffu outer size wraparound */
        zizhan_vtpv_be32_put(bad + 0u, 0xffffffffu);
        assert(zizhan_vtpv_parse_message(bad, msg_len, &parsed) != 0);
        memcpy(bad, buf, msg_len);

        /* 0xffffffffu 'para' atom size wraparound */
        zizhan_vtpv_be32_put(bad + 48u, 0xffffffffu);
        assert(zizhan_vtpv_parse_message(bad, msg_len, &parsed) != 0);
        memcpy(bad, buf, msg_len);

        /* Legacy broken header where [0..3] was overwritten with total msg_len != 48 MUST fail! */
        zizhan_vtpv_be32_put(bad + 0u, (uint32_t)msg_len);
        assert(zizhan_vtpv_parse_message(bad, msg_len, &parsed) != 0);
        memcpy(bad, buf, msg_len);

        /* Undersized flat 'para' (< 16 B) MUST fail */
        zizhan_vtpv_be32_put(bad + 0u, 48u);
        zizhan_vtpv_be32_put(bad + 48u, 15u);
        zizhan_vtpv_be32_put(bad + 52u, ZIZHAN_VTPV_CC_PARA);
        assert(zizhan_vtpv_parse_message(bad, 63u, &parsed) != 0);

        /* Exact 16 B empty-payload flat 'para' is valid */
        memset(bad, 0, 64u);
        zizhan_vtpv_be32_put(bad + 0u, 48u);
        zizhan_vtpv_be32_put(bad + 4u, ZIZHAN_VTPV_CC_VTPV);
        zizhan_vtpv_be32_put(bad + 8u, ZIZHAN_VTPV_MSG_DFIN);
        zizhan_vtpv_be32_put(bad + 12u, ZIZHAN_VTPV_FLAG_REQUEST);
        zizhan_vtpv_be32_put(bad + 48u, 16u);
        zizhan_vtpv_be32_put(bad + 52u, ZIZHAN_VTPV_CC_PARA);
        zizhan_vtpv_be32_put(bad + 56u, ZIZHAN_VTPV_KEY_VAL);
        zizhan_vtpv_be32_put(bad + 60u, ZIZHAN_VTPV_CC_T_DAT);
        assert(zizhan_vtpv_parse_message(bad, 64u, &parsed) == 0 && parsed.param_count == 1u &&
               parsed.params[0].len == 0u);

        /* > 32 params (ZIZHAN_VTPV_MAX_ATOM_PARAMS + 1) rejected cleanly */
        ZizhanVtPvWriter w_many;
        zizhan_vtpv_writer_begin(&w_many, buf + 16384u, 4096u, ZIZHAN_VTPV_MSG_DECS, 0u, uuid_a, 1ULL);
        for (uint32_t i = 0u; i < ZIZHAN_VTPV_MAX_ATOM_PARAMS + 1u; ++i) {
            zizhan_vtpv_writer_u32(&w_many, ZIZHAN_VTPV_KEY_VER + i, i);
        }
        const size_t many_len = zizhan_vtpv_writer_finish(&w_many);
        assert(many_len > 0u);
        assert(zizhan_vtpv_parse_message(buf + 16384u, many_len, &parsed) != 0);
    }

    /* Deterministic 2500-iteration adversarial mutation fuzzer -> 0 crash / 0 UB */
    uint8_t *corpus[5];
    size_t corpus_len[5];
    uint8_t pls_scratch[2048];
    for (int i = 0; i < 5; ++i) {
        corpus[i] = buf + 24576u + (size_t)i * 4096u;
    }
    corpus_len[0] = msg_len;
    memcpy(corpus[0], buf, msg_len);
    corpus_len[1] = zizhan_vtpv_build_decs_reply(
        corpus[1], 4096u, pls_scratch, sizeof(pls_scratch), uuid_a, 7ULL, 4u);
    corpus_len[2] = zizhan_vtpv_build_dpba(
        corpus[2], 4096u, pls_scratch, sizeof(pls_scratch), uuid_a, 1920u, 1080u, ZIZHAN_VPU_PIXFMT_NV12_VIDEO);
    corpus_len[3] = zizhan_vtpv_build_dfub(corpus[3], 4096u, uuid_a, uuid_b, 1u);
    {
        /* Corpus 4: 'sbuf' containing 22H374 'fdsc' + 'opts' + 'sdat' */
        uint8_t *sb4 = corpus[4];
        size_t p4 = 8u;
        p4 += build_mock_fdsc_atom(
            sb4 + p4, ZIZHAN_VTPV_CODEC_AVC1, 1280u, 720u, "avcC",
            kZizhanVpu720pBframeAvcC, sizeof(kZizhanVpu720pBframeAvcC), 1, 1u);
        zizhan_vtpv_be32_put(sb4 + p4, 32u);
        zizhan_vtpv_be32_put(sb4 + p4 + 4u, ZIZHAN_VTPV_ATOM_OPTS);
        vt_le64_put(sb4 + p4 + 8u, 3000ULL);
        zizhan_vpu_le32_put(sb4 + p4 + 16u, 30000u);
        zizhan_vpu_le32_put(sb4 + p4 + 20u, 1u);
        vt_le64_put(sb4 + p4 + 24u, 0ULL);
        p4 += 32u;
        zizhan_vtpv_be32_put(sb4 + p4, 24u);
        zizhan_vtpv_be32_put(sb4 + p4 + 4u, ZIZHAN_VTPV_ATOM_SDAT);
        zizhan_vtpv_be32_put(sb4 + p4 + 8u, 12u);
        sb4[p4 + 12u] = 0x65u;
        p4 += 24u;
        zizhan_vtpv_be32_put(sb4 + 0u, (uint32_t)p4);
        zizhan_vtpv_be32_put(sb4 + 4u, ZIZHAN_VTPV_ATOM_SBUF);
        corpus_len[4] = p4;
    }
    for (int i = 0; i < 4; ++i) {
        assert(corpus_len[i] >= ZIZHAN_VTPV_HEADER_BYTES);
    }
    assert(corpus_len[4] >= 64u);

    ZizhanVpuNalState *fuzz_nal = (ZizhanVpuNalState *)calloc(1u, sizeof(*fuzz_nal));
    assert(fuzz_nal != NULL);
    uint64_t rng = 0x22061218cafebabeULL;
    uint8_t mut[4096];
    for (uint32_t iter = 0u; iter < 2500u; ++iter) {
        const size_t idx = (size_t)(xorshift64(&rng) % 5ULL);
        size_t mlen = corpus_len[idx];
        memcpy(mut, corpus[idx], mlen);
        const uint32_t edits = 1u + (uint32_t)(xorshift64(&rng) % 6ULL);
        for (uint32_t e = 0u; e < edits; ++e) {
            const size_t pos = (size_t)(xorshift64(&rng) % mlen);
            const uint32_t mode = (uint32_t)(xorshift64(&rng) & 3ULL);
            if (mode == 0u) {
                mut[pos] ^= (uint8_t)(1u << (xorshift64(&rng) & 7ULL));
            } else if (mode == 1u && pos + 4u <= mlen) {
                zizhan_vtpv_be32_put(mut + pos, 0xffffffffu - (uint32_t)(xorshift64(&rng) & 0xffULL));
            } else if (mode == 2u) {
                mut[pos] = (uint8_t)(xorshift64(&rng) & 0xffULL);
            } else {
                mlen = (size_t)(xorshift64(&rng) % (corpus_len[idx] + 1u));
                if (mlen == 0u) {
                    mlen = 1u;
                }
            }
        }
        if (idx == 4u) {
            ZizhanVtPvSampleBuf fuzz_sb;
            (void)zizhan_vtpv_parse_sbuf_ex(mut, mlen, &fuzz_sb, fuzz_nal);
        } else if (zizhan_vtpv_parse_message(mut, mlen, &parsed) == 0) {
            const uint8_t *pbytes = NULL;
            size_t plen = 0u;
            if (zizhan_vtpv_get_bytes(&parsed, ZIZHAN_VTPV_KEY_DEC, ZIZHAN_VTPV_CC_T_PLS, &pbytes, &plen) == 0 ||
                zizhan_vtpv_get_bytes(&parsed, ZIZHAN_VTPV_KEY_PBA, ZIZHAN_VTPV_CC_T_PLS, &pbytes, &plen) == 0) {
                ZizhanVtPlistReader pr;
                if (zizhan_vtpv_bplist_init(&pr, pbytes, plen) == 0) {
                    (void)zizhan_vtpv_bplist_validate_node(&pr, pr.top_object, 0u);
                }
            }
        }
    }

    free(fuzz_nal);
    free(buf);
}

/* =========================================================================
 * 2. Bounded bplist00 Reader/Writer, Shift-UB Guard & Cycle Depth Cap
 * ========================================================================= */

static void test_bplist00_reader_writer_and_adversarial(void) {
    uint8_t pbuf[2048];
    ZizhanVtPlistWriter pw;
    zizhan_vtpv_bplist_writer_init(&pw, pbuf, sizeof(pbuf));

    const uint8_t k_short = zizhan_vtpv_bplist_add_ascii(&pw, "Flag");
    const uint8_t v_bool  = zizhan_vtpv_bplist_add_bool(&pw, 1);
    const uint8_t k_long  = zizhan_vtpv_bplist_add_ascii(&pw, "UsingHardwareAcceleratedVideoDecoder");
    const uint8_t v_neg   = zizhan_vtpv_bplist_add_int(&pw, -12910);
    const uint8_t k_arr   = zizhan_vtpv_bplist_add_ascii(&pw, "Sizes");
    const uint8_t i0      = zizhan_vtpv_bplist_add_int(&pw, 128);
    const uint8_t i1      = zizhan_vtpv_bplist_add_int(&pw, 4096);
    const uint8_t i2      = zizhan_vtpv_bplist_add_int(&pw, 0x12345678LL);
    const uint8_t arr_ids[3] = {i0, i1, i2};
    const uint8_t v_arr   = zizhan_vtpv_bplist_add_array(&pw, arr_ids, 3u);

    const uint8_t dk[3] = {k_short, k_long, k_arr};
    const uint8_t dv[3] = {v_bool, v_neg, v_arr};
    const uint8_t root  = zizhan_vtpv_bplist_add_dict(&pw, dk, dv, 3u);
    const size_t plen   = zizhan_vtpv_bplist_finish(&pw, root);
    assert(plen >= 40u);

    ZizhanVtPlistReader pr;
    assert(zizhan_vtpv_bplist_init(&pr, pbuf, plen) == 0);
    assert(zizhan_vtpv_bplist_validate_node(&pr, pr.top_object, 0u) == 0);

    uint32_t r_bool = 0u;
    int bval = 0;
    assert(zizhan_vtpv_bplist_dict_lookup(&pr, pr.top_object, "Flag", &r_bool) == 0);
    assert(zizhan_vtpv_bplist_get_bool(&pr, r_bool, &bval) == 0 && bval == 1);

    uint32_t r_neg = 0u;
    int64_t ival = 0LL;
    assert(zizhan_vtpv_bplist_dict_lookup(&pr, pr.top_object, "UsingHardwareAcceleratedVideoDecoder", &r_neg) == 0);
    assert(zizhan_vtpv_bplist_get_int(&pr, r_neg, &ival) == 0 && ival == -12910LL);

    /* Adversarial 1: shift > 3 (0x1f -> 1 << 15 UB if unguarded) */
    {
        uint8_t shift_attack[44];
        memset(shift_attack, 0, sizeof(shift_attack));
        memcpy(shift_attack, "bplist00", 8u);
        shift_attack[8] = 0x1fu; /* Integer with low nibble 15 -> MUST reject before (1u << lo)! */
        shift_attack[9] = 0x00u;
        shift_attack[10] = 0x00u;
        shift_attack[11] = 8u;   /* offset table: obj 0 at offset 8 */
        uint8_t *tr = shift_attack + 12u;
        tr[6] = 1u; /* offset_size = 1 */
        tr[7] = 1u; /* ref_size = 1 */
        zizhan_vtpv_be64_put(tr + 8u, 1ULL);
        zizhan_vtpv_be64_put(tr + 16u, 0ULL);
        zizhan_vtpv_be64_put(tr + 24u, 11ULL);
        assert(zizhan_vtpv_bplist_init(&pr, shift_attack, sizeof(shift_attack)) == 0);
        assert(zizhan_vtpv_bplist_get_int(&pr, 0u, &ival) != 0);
        assert(zizhan_vtpv_bplist_validate_node(&pr, 0u, 0u) != 0);
    }

    /* Adversarial 2: cyclic self-referencing array (obj 0 = 0xa1 0x00) -> caught at depth 8! */
    {
        uint8_t cycle_arr[43];
        memset(cycle_arr, 0, sizeof(cycle_arr));
        memcpy(cycle_arr, "bplist00", 8u);
        cycle_arr[8] = 0xa1u; /* 1-element array */
        cycle_arr[9] = 0x00u; /* element 0 points back to obj 0! */
        cycle_arr[10] = 8u;   /* offset table: obj 0 at offset 8 */
        uint8_t *tr = cycle_arr + 11u;
        tr[6] = 1u;
        tr[7] = 1u;
        zizhan_vtpv_be64_put(tr + 8u, 1ULL);
        zizhan_vtpv_be64_put(tr + 16u, 0ULL);
        zizhan_vtpv_be64_put(tr + 24u, 10ULL);
        assert(zizhan_vtpv_bplist_init(&pr, cycle_arr, sizeof(cycle_arr)) == 0);
        assert(zizhan_vtpv_bplist_validate_node(&pr, 0u, 0u) != 0);
    }

    /* Adversarial 3: trailer integer overflow (num_objects = 0xffffffffffffffffULL, off_sz = 0 / 9) */
    {
        uint8_t bad_tr[64];
        memcpy(bad_tr, pbuf, 64u);
        uint8_t *tr = bad_tr + 32u;
        tr[6] = 9u;
        tr[7] = 1u;
        assert(zizhan_vtpv_bplist_init(&pr, bad_tr, sizeof(bad_tr)) != 0);
        tr[6] = 2u;
        zizhan_vtpv_be64_put(tr + 8u, 0xffffffffffffffffULL);
        assert(zizhan_vtpv_bplist_init(&pr, bad_tr, sizeof(bad_tr)) != 0);
    }
}

/* =========================================================================
 * 3. '=fds' ImageDescription (avcC/hvcC) & '=sbf' CMSampleBuffer Parsers
 * ========================================================================= */

static size_t build_mock_fds(uint8_t *dst,
                             uint32_t codec_cc,
                             uint16_t width,
                             uint16_t height,
                             uint32_t cfg_cc,
                             const uint8_t *cfg_bytes,
                             size_t cfg_len,
                             int full_range,
                             uint8_t fiel_count) {
    memset(dst, 0, 512u);
    zizhan_vtpv_be32_put(dst + 4u, codec_cc);
    zizhan_vtpv_be16_put(dst + 32u, width);
    zizhan_vtpv_be16_put(dst + 34u, height);
    size_t pos = 86u;

    if (full_range) {
        const size_t csz = 8u + 11u;
        zizhan_vtpv_be32_put(dst + pos, (uint32_t)csz);
        zizhan_vtpv_be32_put(dst + pos + 4u, ZIZHAN_VTPV_ATOM_COLR);
        zizhan_vtpv_be32_put(dst + pos + 8u, ZIZHAN_VTPV_ATOM_NCLX);
        dst[pos + 8u + 10u] = 0x80u; /* full_range_flag = 1 */
        pos += csz;
    }
    if (fiel_count != 0u) {
        zizhan_vtpv_be32_put(dst + pos, 10u);
        zizhan_vtpv_be32_put(dst + pos + 4u, ZIZHAN_VTPV_ATOM_FIEL);
        dst[pos + 8u] = fiel_count;
        dst[pos + 9u] = 0u;
        pos += 10u;
    }
    if (cfg_bytes && cfg_len > 0u) {
        const size_t xsz = 8u + cfg_len;
        zizhan_vtpv_be32_put(dst + pos, (uint32_t)xsz);
        zizhan_vtpv_be32_put(dst + pos + 4u, cfg_cc);
        memcpy(dst + pos + 8u, cfg_bytes, cfg_len);
        pos += xsz;
    }
    /* Optional 4-byte QuickTime terminator */
    zizhan_vtpv_be32_put(dst + pos, 0u);
    pos += 4u;
    zizhan_vtpv_be32_put(dst + 0u, (uint32_t)pos);
    return pos;
}

static size_t build_mock_sbuf(uint8_t *dst,
                              const uint8_t *sample,
                              size_t sample_len,
                              int include_stia,
                              int64_t pts_val,
                              int32_t pts_scale,
                              uint32_t pts_flags) {
    size_t pos = 8u;
    if (include_stia) {
        zizhan_vtpv_be32_put(dst + pos, 8u + 72u);
        zizhan_vtpv_be32_put(dst + pos + 4u, ZIZHAN_VTPV_ATOM_STIA);
        memset(dst + pos + 8u, 0, 72u);
        uint8_t *pts = dst + pos + 8u + 24u;
        zizhan_vpu_le64_put(pts + 0u, (uint64_t)pts_val);
        zizhan_vpu_le32_put(pts + 8u, (uint32_t)pts_scale);
        zizhan_vpu_le32_put(pts + 12u, pts_flags);
        pos += 80u;
    }
    if (sample && sample_len > 0u) {
        zizhan_vtpv_be32_put(dst + pos, (uint32_t)(8u + sample_len));
        zizhan_vtpv_be32_put(dst + pos + 4u, ZIZHAN_VTPV_ATOM_SDAT);
        memcpy(dst + pos + 8u, sample, sample_len);
        pos += 8u + sample_len;
    }
    zizhan_vtpv_be32_put(dst + 0u, (uint32_t)pos);
    zizhan_vtpv_be32_put(dst + 4u, ZIZHAN_VTPV_ATOM_SBUF);
    return pos;
}

static void test_fds_and_sbuf_parsers(void) {
    uint8_t fds[512];
    ZizhanVtPvFormatDesc desc;
    ZizhanVpuNalState *nal = (ZizhanVpuNalState *)calloc(1u, sizeof(*nal));
    assert(nal != NULL);

    /* 1. Valid H.264 avc1 128x128 video-range & 1920x1080 full-range */
    size_t flen = build_mock_fds(
        fds, ZIZHAN_VTPV_CODEC_AVC1, 128u, 128u,
        ZIZHAN_VTPV_ATOM_AVCC, kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC), 0, 1u);
    assert(zizhan_vtpv_parse_fds(fds, flen, &desc, nal) == ZIZHAN_VTPV_ERR_OK);
    assert(desc.abi_codec == ZIZHAN_VPU_CODEC_H264 && desc.nal_format == ZIZHAN_VPU_NAL_FMT_AVCC);
    assert(desc.width == 128u && desc.height == 128u && desc.pixel_format == ZIZHAN_VPU_PIXFMT_NV12_VIDEO);

    flen = build_mock_fds(
        fds, ZIZHAN_VTPV_CODEC_AVC1, 1920u, 1080u,
        ZIZHAN_VTPV_ATOM_AVCC, kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC), 1, 1u);
    assert(zizhan_vtpv_parse_fds(fds, flen, &desc, nal) == ZIZHAN_VTPV_ERR_OK);
    assert(desc.pixel_format == ZIZHAN_VPU_PIXFMT_NV12_FULL);

    /* 2. Valid HEVC hvc1 & hev1 */
    flen = build_mock_fds(
        fds, ZIZHAN_VTPV_CODEC_HVC1, 128u, 128u,
        ZIZHAN_VTPV_ATOM_HVCC, kZizhanVpuSampleHvcC, sizeof(kZizhanVpuSampleHvcC), 0, 1u);
    assert(zizhan_vtpv_parse_fds(fds, flen, &desc, nal) == ZIZHAN_VTPV_ERR_OK);
    assert(desc.abi_codec == ZIZHAN_VPU_CODEC_HEVC && desc.nal_format == ZIZHAN_VPU_NAL_FMT_HVCC);

    flen = build_mock_fds(
        fds, ZIZHAN_VTPV_CODEC_HEV1, 1920u, 1088u,
        ZIZHAN_VTPV_ATOM_HVCC, kZizhanVpuSampleHvcC, sizeof(kZizhanVpuSampleHvcC), 1, 1u);
    assert(zizhan_vtpv_parse_fds(fds, flen, &desc, nal) == ZIZHAN_VTPV_ERR_OK);
    assert(desc.codec_fourcc == ZIZHAN_VTPV_CODEC_HEV1 && desc.pixel_format == ZIZHAN_VPU_PIXFMT_NV12_FULL);

    /* 3. Clean -12910 (SW fallback) on 4K, odd dims, interlaced, unknown codec, 10-bit */
    flen = build_mock_fds(
        fds, ZIZHAN_VTPV_CODEC_AVC1, 3840u, 2160u,
        ZIZHAN_VTPV_ATOM_AVCC, kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC), 0, 1u);
    assert(zizhan_vtpv_parse_fds(fds, flen, &desc, nal) == ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT);

    flen = build_mock_fds(
        fds, ZIZHAN_VTPV_CODEC_AVC1, 129u, 128u,
        ZIZHAN_VTPV_ATOM_AVCC, kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC), 0, 1u);
    assert(zizhan_vtpv_parse_fds(fds, flen, &desc, nal) == ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT);

    flen = build_mock_fds(
        fds, ZIZHAN_VTPV_CODEC_AVC1, 128u, 128u,
        ZIZHAN_VTPV_ATOM_AVCC, kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC), 0, 2u /* interlaced */);
    assert(zizhan_vtpv_parse_fds(fds, flen, &desc, nal) == ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT);

    flen = build_mock_fds(
        fds, ZIZHAN_VTPV_FOURCC('v', 'p', '0', '9'), 128u, 128u,
        ZIZHAN_VTPV_ATOM_AVCC, kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC), 0, 1u);
    assert(zizhan_vtpv_parse_fds(fds, flen, &desc, nal) == ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT);

    /* Main10 HEVC -> -12910 SW fallback */
    {
        uint8_t hvcc_10b[sizeof(kZizhanVpuSampleHvcC)];
        memcpy(hvcc_10b, kZizhanVpuSampleHvcC, sizeof(hvcc_10b));
        hvcc_10b[1] = 2u;   /* Main 10 general_profile_idc */
        hvcc_10b[2] = 0x20u;
        hvcc_10b[17] = 0xfau; /* bitDepthLumaMinus8 = 2 */
        flen = build_mock_fds(
            fds, ZIZHAN_VTPV_CODEC_HVC1, 128u, 128u,
            ZIZHAN_VTPV_ATOM_HVCC, hvcc_10b, sizeof(hvcc_10b), 0, 1u);
        assert(zizhan_vtpv_parse_fds(fds, flen, &desc, nal) == ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT);
    }

    /* Corrupt/missing avcC -> -12909 BAD_DATA */
    flen = build_mock_fds(fds, ZIZHAN_VTPV_CODEC_AVC1, 128u, 128u, 0u, NULL, 0u, 0, 0u);
    assert(zizhan_vtpv_parse_fds(fds, flen, &desc, nal) == ZIZHAN_VTPV_ERR_BAD_DATA);

    /* 4. CMSampleBuffer ('=sbf' -> 'sbuf' + 'sdat' + 'stia') & CMTime overflow checks */
    uint8_t sbuf[512];
    ZizhanVtPvSampleBuf sb;
    size_t slen = build_mock_sbuf(
        sbuf, kZizhanVpuH264Au0Avcc, sizeof(kZizhanVpuH264Au0Avcc), 1, 1001LL, 60000, 1u);
    assert(zizhan_vtpv_parse_sbuf(sbuf, slen, &sb) == ZIZHAN_VTPV_ERR_OK);
    assert(sb.sample_bytes == sizeof(kZizhanVpuH264Au0Avcc));
    assert(memcmp(sb.sample_ptr, kZizhanVpuH264Au0Avcc, sb.sample_bytes) == 0);
    assert(sb.has_pts == 1 && sb.pts_us == 16683LL);

    /* Negative & extreme INT64_MAX CMTime saturation without signed overflow UB */
    assert(zizhan_vtpv_cmtime_to_us(-1LL, 30) == -33333LL);
    assert(zizhan_vtpv_cmtime_to_us(INT64_MAX, 1) == INT64_MAX);
    assert(zizhan_vtpv_cmtime_to_us(INT64_MIN + 1LL, 1) == -INT64_MAX);
    assert(zizhan_vtpv_cmtime_to_us(100LL, 0) == 0LL);

    /* Missing 'sdat' rejected */
    slen = build_mock_sbuf(sbuf, NULL, 0u, 1, 0LL, 600, 1u);
    assert(zizhan_vtpv_parse_sbuf(sbuf, slen, &sb) == ZIZHAN_VTPV_ERR_BAD_DATA);

    free(nal);
}

/* =========================================================================
 * 4. ,ver=4 Negotiation, Selectors 0..4 & 22H374 Host/Guest Builders
 * ========================================================================= */

static void test_ver4_protocol_and_selectors(void) {
    /* Version negotiation: 4..6 accepted directly; out-of-range clamps to 4 */
    assert(zizhan_vtpv_negotiate_version(4u) == 4u);
    assert(zizhan_vtpv_negotiate_version(5u) == 5u);
    assert(zizhan_vtpv_negotiate_version(6u) == 6u);
    assert(zizhan_vtpv_negotiate_version(3u) == 4u);
    assert(zizhan_vtpv_negotiate_version(7u) == 4u);

    /* [P0-1] Selectors 0..4 exact 22H374 VideoToolboxParavirtualizationSupport shape checks */
    assert(zizhan_vtpv_validate_selector_io(ZizhanVtPvSelUpdateBuffers, 1u, 0u, 3u, 0u) == ZIZHAN_VPU_STATUS_OK);
    assert(zizhan_vtpv_validate_selector_io(ZizhanVtPvSelUpdateBuffers, 0u, 0u, 3u, 0u) == ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vtpv_validate_selector_io(ZizhanVtPvSelRegisterUUID, 0u, 16u, 0u, 0u) == ZIZHAN_VPU_STATUS_OK);
    assert(zizhan_vtpv_validate_selector_io(ZizhanVtPvSelRegisterUUID, 0u, 0u, 0u, 0u) == ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vtpv_validate_selector_io(ZizhanVtPvSelRegisterUUID, 0u, 15u, 0u, 0u) == ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vtpv_validate_selector_io(ZizhanVtPvSelDeregisterUUID, 0u, 16u, 0u, 0u) == ZIZHAN_VPU_STATUS_OK);
    assert(zizhan_vtpv_validate_selector_io(ZizhanVtPvSelDeregisterUUID, 1u, 16u, 0u, 0u) == ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vtpv_validate_selector_io(ZizhanVtPvSelSendMessage, 6u, 0u, 1u, 0u) == ZIZHAN_VPU_STATUS_OK);
    assert(zizhan_vtpv_validate_selector_io(ZizhanVtPvSelSendMessage, 2u, 0u, 1u, 0u) == ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vtpv_validate_selector_io(ZizhanVtPvSelSendMessage, 5u, 0u, 1u, 0u) == ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vtpv_validate_selector_io(ZizhanVtPvSelSendMessage, 7u, 0u, 1u, 0u) == ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vtpv_validate_selector_io(ZizhanVtPvSelQueueDrained, 0u, 0u, 0u, 0u) == ZIZHAN_VPU_STATUS_OK);
    assert(zizhan_vtpv_validate_selector_io(ZizhanVtPvSelQueueDrained, 1u, 0u, 0u, 0u) == ZIZHAN_VPU_STATUS_ERR_BAD_ARG);
    assert(zizhan_vtpv_validate_selector_io(5u, 0u, 0u, 0u, 0u) == ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED);
    assert(zizhan_vtpv_validate_selector_io(99u, 0u, 0u, 0u, 0u) == ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED);

    /* [P0-1] Selector 0 page-aligned send buffer capacity rounding [0x4000 .. 16 MiB] */
    assert(zizhan_vtpv_round_send_capacity(0ULL, 0u) == 0x4000u);
    assert(zizhan_vtpv_round_send_capacity(0x4000ULL, 0u) == 0x4000u);
    assert(zizhan_vtpv_round_send_capacity(0x4001ULL, 0x4000u) == 0x5000u);
    assert(zizhan_vtpv_round_send_capacity(0x5200ULL, 0x4000u) == 0x6000u);
    assert(zizhan_vtpv_round_send_capacity(0x4000ULL, 0x8000u) == 0x8000u);
    assert(zizhan_vtpv_round_send_capacity(ZIZHAN_VTPV_MAX_SEND_BYTES, 0x4000u) == ZIZHAN_VTPV_MAX_SEND_BYTES);
    assert(zizhan_vtpv_round_send_capacity((uint64_t)ZIZHAN_VTPV_MAX_SEND_BYTES + 1ULL, 0x4000u) == 0u);

    /* Verify builders: decs, +dec, dsup, dcop, dsav, dcan, Dpba, Dbuf, Demt, Dfub (',ui+' / '=ui+') */
    uint8_t msg[4096];
    uint8_t pls[2048];
    const uint8_t sess_uuid[16] = {1u, 2u, 3u, 4u, 5u, 6u, 7u, 8u, 9u, 10u, 11u, 12u, 13u, 14u, 15u, 16u};
    ZizhanVtPvMessage pm;

    const size_t decs_len = zizhan_vtpv_build_decs_reply(msg, sizeof(msg), pls, sizeof(pls), sess_uuid, 42ULL, 4u);
    assert(decs_len > 0u && zizhan_vtpv_parse_message(msg, decs_len, &pm) == 0);
    assert(pm.kind == ZIZHAN_VTPV_MSG_DECS && pm.flags == ZIZHAN_VTPV_FLAG_REPLY && pm.request_id == 42ULL);
    uint32_t ver_out = 0u;
    assert(zizhan_vtpv_get_u32(&pm, ZIZHAN_VTPV_KEY_VER, &ver_out) == 0 && ver_out == 4u);
    const uint8_t *dec_pls = NULL;
    size_t dec_pls_len = 0u;
    assert(zizhan_vtpv_get_bytes(&pm, ZIZHAN_VTPV_KEY_DEC, ZIZHAN_VTPV_CC_T_PLS, &dec_pls, &dec_pls_len) == 0);
    ZizhanVtPlistReader pr;
    assert(zizhan_vtpv_bplist_init(&pr, dec_pls, dec_pls_len) == 0);
    assert(zizhan_vtpv_bplist_validate_node(&pr, pr.top_object, 0u) == 0);

    /* 'dcop' UsingHardwareAcceleratedVideoDecoder == kCFBooleanTrue */
    {
        uint8_t req_buf[512];
        uint8_t req_pls[256];
        ZizhanVtPlistWriter kpw;
        zizhan_vtpv_bplist_writer_init(&kpw, req_pls, sizeof(req_pls));
        const uint8_t kid = zizhan_vtpv_bplist_add_ascii(&kpw, "UsingHardwareAcceleratedVideoDecoder");
        const size_t klen = zizhan_vtpv_bplist_finish(&kpw, kid);
        ZizhanVtPvWriter rw;
        zizhan_vtpv_writer_begin(&rw, req_buf, sizeof(req_buf), ZIZHAN_VTPV_MSG_DCOP, 0u, sess_uuid, 99ULL);
        zizhan_vtpv_writer_put_param(&rw, ZIZHAN_VTPV_KEY_KEY, ZIZHAN_VTPV_CC_T_PLS, req_pls, klen);
        const size_t rlen = zizhan_vtpv_writer_finish(&rw);
        ZizhanVtPvMessage req_msg;
        assert(zizhan_vtpv_parse_message(req_buf, rlen, &req_msg) == 0);

        const size_t rep_len = zizhan_vtpv_build_dcop_reply(&req_msg, msg, sizeof(msg), pls, sizeof(pls));
        assert(rep_len > 0u && zizhan_vtpv_parse_message(msg, rep_len, &pm) == 0);
        int32_t err = -1;
        assert(zizhan_vtpv_get_s32(&pm, ZIZHAN_VTPV_KEY_ERR, &err) == 0 && err == 0);
        const uint8_t *vpls = NULL;
        size_t vplen = 0u;
        assert(zizhan_vtpv_get_bytes(&pm, ZIZHAN_VTPV_KEY_VAL, ZIZHAN_VTPV_CC_T_PLS, &vpls, &vplen) == 0);
        assert(zizhan_vtpv_bplist_init(&pr, vpls, vplen) == 0);
        int hw_true = 0;
        assert(zizhan_vtpv_bplist_get_bool(&pr, pr.top_object, &hw_true) == 0 && hw_true == 1);
    }

    /* 'Dpba' verifies IOSurfaceProperties={}, 128B stride, 4096B plane align & ExtendedPixelsBottom=8 on 1920x1080 */
    {
        const size_t dpba_len = zizhan_vtpv_build_dpba(
            msg, sizeof(msg), pls, sizeof(pls), sess_uuid, 1920u, 1080u, ZIZHAN_VPU_PIXFMT_NV12_VIDEO);
        assert(dpba_len > 0u && zizhan_vtpv_parse_message(msg, dpba_len, &pm) == 0);
        const uint8_t *pba_pls = NULL;
        size_t pba_len = 0u;
        assert(zizhan_vtpv_get_bytes(&pm, ZIZHAN_VTPV_KEY_PBA, ZIZHAN_VTPV_CC_T_PLS, &pba_pls, &pba_len) == 0);
        assert(zizhan_vtpv_bplist_init(&pr, pba_pls, pba_len) == 0);
        assert(zizhan_vtpv_bplist_validate_node(&pr, pr.top_object, 0u) == 0);
        size_t root_pairs = 0u;
        assert(zizhan_vtpv_bplist_dict_count(&pr, pr.top_object, &root_pairs) == 0 && root_pairs == 7u);
        uint32_t ref_bpr = 0u;
        uint32_t ref_pa = 0u;
        uint32_t ref_ext = 0u;
        uint32_t ref_iosp = 0u;
        size_t iosp_pairs = 99u;
        int64_t bpr = 0LL;
        int64_t pa = 0LL;
        int64_t ext = 0LL;
        assert(zizhan_vtpv_bplist_dict_lookup(&pr, pr.top_object, "BytesPerRowAlignment", &ref_bpr) == 0);
        assert(zizhan_vtpv_bplist_get_int(&pr, ref_bpr, &bpr) == 0 && bpr == 128LL);
        assert(zizhan_vtpv_bplist_dict_lookup(&pr, pr.top_object, "PlaneAlignment", &ref_pa) == 0);
        assert(zizhan_vtpv_bplist_get_int(&pr, ref_pa, &pa) == 0 && pa == 4096LL);
        assert(zizhan_vtpv_bplist_dict_lookup(&pr, pr.top_object, "IOSurfaceProperties", &ref_iosp) == 0);
        assert(zizhan_vtpv_bplist_dict_count(&pr, ref_iosp, &iosp_pairs) == 0 && iosp_pairs == 0u);
        assert(zizhan_vtpv_bplist_dict_lookup(&pr, pr.top_object, "ExtendedPixelsBottom", &ref_ext) == 0);
        assert(zizhan_vtpv_bplist_get_int(&pr, ref_ext, &ext) == 0 && ext == 8LL);

        /* Also verify 32-line-aligned 128x128 'Dpba' (6 keys: no ExtendedPixelsBottom, still has IOSurfaceProperties={}) */
        const size_t dpba128_len = zizhan_vtpv_build_dpba(
            msg, sizeof(msg), pls, sizeof(pls), sess_uuid, 128u, 128u, ZIZHAN_VPU_PIXFMT_NV12_FULL);
        assert(dpba128_len > 0u && zizhan_vtpv_parse_message(msg, dpba128_len, &pm) == 0);
        assert(zizhan_vtpv_get_bytes(&pm, ZIZHAN_VTPV_KEY_PBA, ZIZHAN_VTPV_CC_T_PLS, &pba_pls, &pba_len) == 0);
        assert(zizhan_vtpv_bplist_init(&pr, pba_pls, pba_len) == 0);
        assert(zizhan_vtpv_bplist_validate_node(&pr, pr.top_object, 0u) == 0);
        assert(zizhan_vtpv_bplist_dict_count(&pr, pr.top_object, &root_pairs) == 0 && root_pairs == 6u);
        assert(zizhan_vtpv_bplist_dict_lookup(&pr, pr.top_object, "IOSurfaceProperties", &ref_iosp) == 0);
        iosp_pairs = 99u;
        assert(zizhan_vtpv_bplist_dict_count(&pr, ref_iosp, &iosp_pairs) == 0 && iosp_pairs == 0u);
        assert(zizhan_vtpv_bplist_dict_lookup(&pr, pr.top_object, "ExtendedPixelsBottom", &ref_ext) != 0);
    }

        /* 'Dfub' strictly emits 22H374 ',ui+' (0x2c75692b) / '=ui+' (0x3d75692b) */
    {
        uint8_t two_uuids[32];
        memset(two_uuids, 0x5au, 16u);
        memset(two_uuids + 16u, 0xa5u, 16u);
        const size_t dfub_len = zizhan_vtpv_build_dfub(msg, sizeof(msg), sess_uuid, two_uuids, 2u);
        assert(dfub_len > 0u && zizhan_vtpv_parse_message(msg, dfub_len, &pm) == 0);
        assert(pm.kind == ZIZHAN_VTPV_MSG_DFUB && pm.param_count == 1u);
        assert(pm.params[0].key == ZIZHAN_VTPV_FOURCC(',', 'u', 'i', '+'));
        assert(pm.params[0].type == ZIZHAN_VTPV_FOURCC('=', 'u', 'i', '+'));
        assert(pm.params[0].len == 32u && memcmp(pm.params[0].val, two_uuids, 32u) == 0);
    }

    /* [P0-2] Hand-crafted raw hex byte vectors matching 22H374 dyld_shared_cache_arm64 wire ABI:
     *   - 'vtpv' 48B header: [00 00 00 30]['vtpv'][kind][flags][uuid 16B][req_id 8B][zero 8B]
     *   - flat 16B 'para' sibling atoms: [16 + len]['para'][key][type][val...] */
    {
        uint8_t out_raw[256];
        /* 1. Raw 22H374 'decs' guest request (68B: 48B 'vtpv' + 20B 'para' ',ver'='=u32' 4) */
        static const uint8_t kRaw22H374DecsReq[68] = {
            /* +0..3: be32(48), +4..7: 'vtpv', +8..11: 'decs', +12..15: flags=1 (REQUEST) */
            0x00u, 0x00u, 0x00u, 0x30u,  0x76u, 0x74u, 0x70u, 0x76u,
            0x64u, 0x65u, 0x63u, 0x73u,  0x00u, 0x00u, 0x00u, 0x01u,
            /* +16..31: uuid[16] = zero */
            0x00u, 0x00u, 0x00u, 0x00u,  0x00u, 0x00u, 0x00u, 0x00u,
            0x00u, 0x00u, 0x00u, 0x00u,  0x00u, 0x00u, 0x00u, 0x00u,
            /* +32..39: be64(request_id = 1), +40..47: zero[8] */
            0x00u, 0x00u, 0x00u, 0x00u,  0x00u, 0x00u, 0x00u, 0x01u,
            0x00u, 0x00u, 0x00u, 0x00u,  0x00u, 0x00u, 0x00u, 0x00u,
            /* +48..67: flat 'para' [be32(20)]['para'][',ver']['=u32'][be32(4)] */
            0x00u, 0x00u, 0x00u, 0x14u,  0x70u, 0x61u, 0x72u, 0x61u,
            0x2cu, 0x76u, 0x65u, 0x72u,  0x3du, 0x75u, 0x33u, 0x32u,
            0x00u, 0x00u, 0x00u, 0x04u
        };
        assert(zizhan_vtpv_parse_message(kRaw22H374DecsReq, sizeof(kRaw22H374DecsReq), &pm) == 0);
        assert(pm.kind == ZIZHAN_VTPV_MSG_DECS && pm.flags == ZIZHAN_VTPV_FLAG_REQUEST);
        assert(zizhan_vtpv_uuid_is_zero(pm.uuid) == 1 && pm.request_id == 1ULL);
        assert(zizhan_vtpv_get_u32(&pm, ZIZHAN_VTPV_KEY_VER, &ver_out) == 0 && ver_out == 4u);
        {
            ZizhanVtPvWriter w_decs;
            const uint8_t zero_uuid[16] = {0};
            zizhan_vtpv_writer_begin(&w_decs, out_raw, sizeof(out_raw),
                                     ZIZHAN_VTPV_MSG_DECS, ZIZHAN_VTPV_FLAG_REQUEST, zero_uuid, 1ULL);
            zizhan_vtpv_writer_u32(&w_decs, ZIZHAN_VTPV_KEY_VER, 4u);
            const size_t wlen = zizhan_vtpv_writer_finish(&w_decs);
            assert(wlen == sizeof(kRaw22H374DecsReq));
            assert(memcmp(out_raw, kRaw22H374DecsReq, sizeof(kRaw22H374DecsReq)) == 0);
        }
        /* Verify 'decs' reply raw wire offsets match 22H374 FindParamAtom(',dec') */
        const size_t decs_rep_len =
            zizhan_vtpv_build_decs_reply(msg, sizeof(msg), pls, sizeof(pls), sess_uuid, 42ULL, 4u);
        assert(decs_rep_len > 64u);
        assert(zizhan_vtpv_be32_get(msg + 0u) == 48u);
        assert(memcmp(msg + 4u, "vtpvdecs", 8u) == 0);
        assert(zizhan_vtpv_be32_get(msg + 12u) == ZIZHAN_VTPV_FLAG_HOST_REPLY);
        assert(memcmp(msg + 16u, sess_uuid, 16u) == 0);
        assert(zizhan_vtpv_be64_get(msg + 32u) == 42ULL);
        assert(zizhan_vtpv_be64_get(msg + 40u) == 0ULL);
        assert(memcmp(msg + 52u, "para,dec=pls", 12u) == 0);

        /* 2. Raw 22H374 'dsta' guest request (72B) & host reply (68B) */
        static const uint8_t kRaw22H374DstaReq[72] = {
            0x00u, 0x00u, 0x00u, 0x30u,  0x76u, 0x74u, 0x70u, 0x76u,
            0x64u, 0x73u, 0x74u, 0x61u,  0x00u, 0x00u, 0x00u, 0x01u,
            0x01u, 0x02u, 0x03u, 0x04u,  0x05u, 0x06u, 0x07u, 0x08u,
            0x09u, 0x0au, 0x0bu, 0x0cu,  0x0du, 0x0eu, 0x0fu, 0x10u,
            0x00u, 0x00u, 0x00u, 0x02u,  0x00u, 0x00u, 0x00u, 0x09u,
            0x00u, 0x00u, 0x00u, 0x00u,  0x00u, 0x00u, 0x00u, 0x00u,
            /* flat 'para' [be32(24)]['para'][',fds']['=fds'][8B sample payload] */
            0x00u, 0x00u, 0x00u, 0x18u,  0x70u, 0x61u, 0x72u, 0x61u,
            0x2cu, 0x66u, 0x64u, 0x73u,  0x3du, 0x66u, 0x64u, 0x73u,
            0x00u, 0x00u, 0x00u, 0x56u,  0x61u, 0x76u, 0x63u, 0x31u
        };
        static const uint8_t kRaw22H374DstaReply[68] = {
            0x00u, 0x00u, 0x00u, 0x30u,  0x76u, 0x74u, 0x70u, 0x76u,
            0x64u, 0x73u, 0x74u, 0x61u,  0x00u, 0x00u, 0x00u, 0x04u,
            0x01u, 0x02u, 0x03u, 0x04u,  0x05u, 0x06u, 0x07u, 0x08u,
            0x09u, 0x0au, 0x0bu, 0x0cu,  0x0du, 0x0eu, 0x0fu, 0x10u,
            0x00u, 0x00u, 0x00u, 0x02u,  0x00u, 0x00u, 0x00u, 0x09u,
            0x00u, 0x00u, 0x00u, 0x00u,  0x00u, 0x00u, 0x00u, 0x00u,
            /* flat 'para' [be32(20)]['para'][',err']['=s32'][be32(-12910 = 0xffffcd92)] */
            0x00u, 0x00u, 0x00u, 0x14u,  0x70u, 0x61u, 0x72u, 0x61u,
            0x2cu, 0x65u, 0x72u, 0x72u,  0x3du, 0x73u, 0x33u, 0x32u,
            0xffu, 0xffu, 0xcdu, 0x92u
        };
        assert(zizhan_vtpv_parse_message(kRaw22H374DstaReq, sizeof(kRaw22H374DstaReq), &pm) == 0);
        assert(pm.kind == ZIZHAN_VTPV_MSG_DSTA && pm.flags == ZIZHAN_VTPV_FLAG_REQUEST);
        assert(memcmp(pm.uuid, sess_uuid, 16u) == 0 && pm.request_id == 0x0000000200000009ULL);
        const uint8_t *fds_p = NULL;
        size_t fds_l = 0u;
        assert(zizhan_vtpv_get_bytes(&pm, ZIZHAN_VTPV_KEY_FDS, ZIZHAN_VTPV_CC_T_FDS, &fds_p, &fds_l) == 0);
        assert(fds_l == 8u && memcmp(fds_p + 4u, "avc1", 4u) == 0);

        const size_t dsta_rep_len = zizhan_vtpv_build_status_reply(
            out_raw, sizeof(out_raw), ZIZHAN_VTPV_MSG_DSTA, sess_uuid,
            0x0000000200000009ULL, ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT);
        assert(dsta_rep_len == sizeof(kRaw22H374DstaReply));
        assert(memcmp(out_raw, kRaw22H374DstaReply, sizeof(kRaw22H374DstaReply)) == 0);
        assert(zizhan_vtpv_parse_message(kRaw22H374DstaReply, sizeof(kRaw22H374DstaReply), &pm) == 0);

        /* 3. Raw 22H374 'dfrm' guest request (112B) & host reply (88B) */
        static const uint8_t kRaw22H374DfrmReq[112] = {
            0x00u, 0x00u, 0x00u, 0x30u,  0x76u, 0x74u, 0x70u, 0x76u,
            0x64u, 0x66u, 0x72u, 0x6du,  0x00u, 0x00u, 0x00u, 0x01u,
            0x01u, 0x02u, 0x03u, 0x04u,  0x05u, 0x06u, 0x07u, 0x08u,
            0x09u, 0x0au, 0x0bu, 0x0cu,  0x0du, 0x0eu, 0x0fu, 0x10u,
            0x00u, 0x00u, 0x00u, 0x00u,  0x00u, 0x00u, 0x00u, 0x77u,
            0x00u, 0x00u, 0x00u, 0x00u,  0x00u, 0x00u, 0x00u, 0x00u,
            /* 'para' 1: ',frm' '=s64' = 7 (24B) */
            0x00u, 0x00u, 0x00u, 0x18u,  0x70u, 0x61u, 0x72u, 0x61u,
            0x2cu, 0x66u, 0x72u, 0x6du,  0x3du, 0x73u, 0x36u, 0x34u,
            0x00u, 0x00u, 0x00u, 0x00u,  0x00u, 0x00u, 0x00u, 0x07u,
            /* 'para' 2: ',dfl' '=u32' = 1 (20B) */
            0x00u, 0x00u, 0x00u, 0x14u,  0x70u, 0x61u, 0x72u, 0x61u,
            0x2cu, 0x64u, 0x66u, 0x6cu,  0x3du, 0x75u, 0x33u, 0x32u,
            0x00u, 0x00u, 0x00u, 0x01u,
            /* 'para' 3: ',sbf' '=sbf' = 4B payload (20B) */
            0x00u, 0x00u, 0x00u, 0x14u,  0x70u, 0x61u, 0x72u, 0x61u,
            0x2cu, 0x73u, 0x62u, 0x66u,  0x3du, 0x73u, 0x62u, 0x66u,
            0x73u, 0x62u, 0x75u, 0x66u
        };
        static const uint8_t kRaw22H374DfrmReply[88] = {
            0x00u, 0x00u, 0x00u, 0x30u,  0x76u, 0x74u, 0x70u, 0x76u,
            0x64u, 0x66u, 0x72u, 0x6du,  0x00u, 0x00u, 0x00u, 0x04u,
            0x01u, 0x02u, 0x03u, 0x04u,  0x05u, 0x06u, 0x07u, 0x08u,
            0x09u, 0x0au, 0x0bu, 0x0cu,  0x0du, 0x0eu, 0x0fu, 0x10u,
            0x00u, 0x00u, 0x00u, 0x00u,  0x00u, 0x00u, 0x00u, 0x77u,
            0x00u, 0x00u, 0x00u, 0x00u,  0x00u, 0x00u, 0x00u, 0x00u,
            /* 'para' 1: ',err' '=s32' = 0 (20B) */
            0x00u, 0x00u, 0x00u, 0x14u,  0x70u, 0x61u, 0x72u, 0x61u,
            0x2cu, 0x65u, 0x72u, 0x72u,  0x3du, 0x73u, 0x33u, 0x32u,
            0x00u, 0x00u, 0x00u, 0x00u,
            /* 'para' 2: ',inf' '=u32' = 1 (20B) */
            0x00u, 0x00u, 0x00u, 0x14u,  0x70u, 0x61u, 0x72u, 0x61u,
            0x2cu, 0x69u, 0x6eu, 0x66u,  0x3du, 0x75u, 0x33u, 0x32u,
            0x00u, 0x00u, 0x00u, 0x01u
        };
        assert(zizhan_vtpv_parse_message(kRaw22H374DfrmReq, sizeof(kRaw22H374DfrmReq), &pm) == 0);
        int64_t dfrm_idx = 0LL;
        uint32_t dfrm_dfl = 0u;
        assert(zizhan_vtpv_get_s64(&pm, ZIZHAN_VTPV_KEY_FRM, &dfrm_idx) == 0 && dfrm_idx == 7LL);
        assert(zizhan_vtpv_get_u32(&pm, ZIZHAN_VTPV_KEY_DFL, &dfrm_dfl) == 0 && dfrm_dfl == 1u);
        const size_t dfrm_rep_len = zizhan_vtpv_build_dfrm_reply(
            out_raw, sizeof(out_raw), sess_uuid, 0x77ULL, 0, ZIZHAN_VTPV_INFO_ASYNCHRONOUS);
        assert(dfrm_rep_len == sizeof(kRaw22H374DfrmReply));
        assert(memcmp(out_raw, kRaw22H374DfrmReply, sizeof(kRaw22H374DfrmReply)) == 0);

        /* 4. Raw 22H374 'Dfub' host message (96B: 48B 'vtpv' + 48B 'para' ',ui+'='=ui+' 2x16B UUIDs) */
        static const uint8_t kRaw22H374Dfub[96] = {
            0x00u, 0x00u, 0x00u, 0x30u,  0x76u, 0x74u, 0x70u, 0x76u,
            0x44u, 0x66u, 0x75u, 0x62u,  0x00u, 0x00u, 0x00u, 0x00u,
            0x01u, 0x02u, 0x03u, 0x04u,  0x05u, 0x06u, 0x07u, 0x08u,
            0x09u, 0x0au, 0x0bu, 0x0cu,  0x0du, 0x0eu, 0x0fu, 0x10u,
            0x00u, 0x00u, 0x00u, 0x00u,  0x00u, 0x00u, 0x00u, 0x00u,
            0x00u, 0x00u, 0x00u, 0x00u,  0x00u, 0x00u, 0x00u, 0x00u,
            /* flat 'para' [be32(48)]['para'][',ui+']['=ui+'][32B contiguous UUIDs] */
            0x00u, 0x00u, 0x00u, 0x30u,  0x70u, 0x61u, 0x72u, 0x61u,
            0x2cu, 0x75u, 0x69u, 0x2bu,  0x3du, 0x75u, 0x69u, 0x2bu,
            0x5au, 0x5au, 0x5au, 0x5au,  0x5au, 0x5au, 0x5au, 0x5au,
            0x5au, 0x5au, 0x5au, 0x5au,  0x5au, 0x5au, 0x5au, 0x5au,
            0xa5u, 0xa5u, 0xa5u, 0xa5u,  0xa5u, 0xa5u, 0xa5u, 0xa5u,
            0xa5u, 0xa5u, 0xa5u, 0xa5u,  0xa5u, 0xa5u, 0xa5u, 0xa5u
        };
        uint8_t two_u[32];
        memset(two_u, 0x5au, 16u);
        memset(two_u + 16u, 0xa5u, 16u);
        const size_t dfub_built = zizhan_vtpv_build_dfub(out_raw, sizeof(out_raw), sess_uuid, two_u, 2u);
        assert(dfub_built == sizeof(kRaw22H374Dfub));
        assert(memcmp(out_raw, kRaw22H374Dfub, sizeof(kRaw22H374Dfub)) == 0);
        assert(zizhan_vtpv_parse_message(kRaw22H374Dfub, sizeof(kRaw22H374Dfub), &pm) == 0);
    }
}

/* =========================================================================
 * 5. MiniIOSurface 128x32=4096 Zero-Copy & Bounded Bounce-Copy Validators
 * ========================================================================= */

static void test_miniosurface_zero_copy_and_bounce_copy(void) {
    ZizhanVtPvSurfaceDesc sd;
    memset(&sd, 0, sizeof(sd));
    sd.has_memory = 1;
    sd.has_wrapped_client = 0;
    sd.slot_phys = 0ULL;
    sd.kpixels_off_from_kbase = 4096u;
    sd.info_offset = 0u;
    sd.pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
    sd.plane_count = 2u;

    /* 128x128 zero-copy eligible (legacy y_offset == 0) */
    sd.alloc_size = 24576u;
    sd.backing_pixel_bytes = 24576u;
    sd.y_width = 128u;
    sd.y_height = 128u;
    sd.y_offset = 0u;
    sd.y_bpr = 128u;
    sd.uv_width = 64u;
    sd.uv_height = 64u;
    sd.uv_offset = 16384u;
    sd.uv_bpr = 128u;
    assert(zizhan_vtpv_surface_zero_copy_ok(&sd, 128u, 128u) == 1);

    /* Real 22H374 CoreVideo CVPlanarPixelBufferInfo_YCbCrBiPlanar layout (vpu03b2-vt-r3-1130):
     *   24B header at kpixels+0, PlaneAlignment=4096 -> y_offset=4096, uv_offset=20480,
     *   bpr=128, alloc=32768 (and unrounded IOSurfaceAllocSize=28800) MUST pass zero-copy! */
    sd.alloc_size = 32768u;
    sd.backing_pixel_bytes = 32768u;
    sd.y_offset = 4096u;
    sd.uv_offset = 20480u;
    assert(zizhan_vtpv_surface_zero_copy_ok(&sd, 128u, 128u) == 1);
    sd.alloc_size = 28800u;
    assert(zizhan_vtpv_surface_zero_copy_ok(&sd, 128u, 128u) == 1);

    /* Negative controls for page-aligned y_offset zero-copy bounds & fallback to bounce-copy:
     *   (a) Non-4K-aligned y_offset = 64 -> rejected for ZC, accepted for bounce-copy;
     *   (b) Out-of-bounds alloc_size = 24576 with y_offset = 4096 -> rejected for ZC, bounce-copy OK;
     *   (c) 1-byte-short backing_pixel_bytes = 28671 (< 4096 + 24576) -> rejected for ZC;
     *   (d) Extreme y_offset = 0xfffff000u overflow guard & mismatched uv_offset - y_offset! */
    sd.alloc_size = 32768u;
    sd.backing_pixel_bytes = 32768u;
    sd.y_offset = 64u;
    sd.uv_offset = 64u + 16384u;
    assert(zizhan_vtpv_surface_zero_copy_ok(&sd, 128u, 128u) == 0);
    assert(zizhan_vtpv_surface_bounce_copy_ok(&sd, 128u, 128u) == 1);

    sd.y_offset = 4096u;
    sd.uv_offset = 20480u;
    sd.alloc_size = 24576u;
    sd.backing_pixel_bytes = 32768u;
    assert(zizhan_vtpv_surface_zero_copy_ok(&sd, 128u, 128u) == 0);
    assert(zizhan_vtpv_surface_bounce_copy_ok(&sd, 128u, 128u) == 1);

    /* Phase 59 P0-4 regression: wrapped-client (kIOMapReadOnly) and no-memory surfaces MUST be
     * rejected by bounce-copy validation so EL1 never writes through a read-only mapping. */
    {
        ZizhanVtPvSurfaceDesc ro_sd = sd;
        ro_sd.has_wrapped_client = 1;
        assert(zizhan_vtpv_surface_bounce_copy_ok(&ro_sd, 128u, 128u) == 0);
        uint8_t dummy_src[128u * 128u * 3u / 2u];
        uint8_t dummy_dst[32768u];
        memset(dummy_src, 0x5au, sizeof(dummy_src));
        memset(dummy_dst, 0xa5u, sizeof(dummy_dst));
        assert(zizhan_vtpv_nv12_bounce_copy(
                   dummy_src, sizeof(dummy_src), 128u, 128u, 0u, 0u, 128u, 128u, dummy_dst, &ro_sd) < 0);
        assert(dummy_dst[4096u] == 0xa5u);
        ro_sd.has_wrapped_client = 0;
        ro_sd.has_memory = 0;
        assert(zizhan_vtpv_surface_bounce_copy_ok(&ro_sd, 128u, 128u) == 0);
    }

    sd.alloc_size = 32768u;
    sd.backing_pixel_bytes = 4096u + 24576u - 1u;
    assert(zizhan_vtpv_surface_zero_copy_ok(&sd, 128u, 128u) == 0);

    sd.backing_pixel_bytes = 32768u;
    sd.y_offset = 8192u;
    sd.uv_offset = 4096u; /* uv_offset < y_offset underflow guard */
    assert(zizhan_vtpv_surface_zero_copy_ok(&sd, 128u, 128u) == 0);
    sd.y_offset = 4096u;
    sd.uv_offset = 16384u; /* uv_offset - y_offset == 12288 != 16384 */
    assert(zizhan_vtpv_surface_zero_copy_ok(&sd, 128u, 128u) == 0);
    sd.y_offset = 0xfffff000u;
    sd.uv_offset = 0xffffffffu;
    assert(zizhan_vtpv_surface_zero_copy_ok(&sd, 128u, 128u) == 0);

    /* 1920x1080 requires 32-line vertical padding (uv_offset - y_offset == 1920 * 1088 = 2088960, raw = 3133440) */
    sd.y_offset = 0u;
    sd.alloc_size = 3133440u;
    sd.backing_pixel_bytes = 3133440u;
    sd.y_width = 1920u;
    sd.y_height = 1080u;
    sd.y_bpr = 1920u;
    sd.uv_bpr = 1920u;
    sd.uv_offset = 1920u * 1088u;
    assert(zizhan_vtpv_surface_zero_copy_ok(&sd, 1920u, 1080u) == 1);
    sd.y_offset = 4096u;
    sd.uv_offset = 4096u + 1920u * 1088u;
    sd.alloc_size = 4096u + 3133440u;
    sd.backing_pixel_bytes = 4096u + 3133440u;
    assert(zizhan_vtpv_surface_zero_copy_ok(&sd, 1920u, 1080u) == 1);
    sd.y_offset = 0u;
    sd.alloc_size = 3133440u;
    sd.backing_pixel_bytes = 3133440u;
    sd.uv_offset = 1920u * 1088u;

    /* Unpadded 1920x1080 (uv_offset == 1920 * 1080) MUST NOT use zero-copy (would clobber UV!) */
    sd.uv_offset = 1920u * 1080u;
    assert(zizhan_vtpv_surface_zero_copy_ok(&sd, 1920u, 1080u) == 0);
    assert(zizhan_vtpv_surface_bounce_copy_ok(&sd, 1920u, 1080u) == 1);

    /* Wrapped client memory, panel slotPhys != 0, or non-128 stride -> reject zero-copy */
    sd.uv_offset = 1920u * 1088u;
    sd.has_wrapped_client = 1;
    assert(zizhan_vtpv_surface_zero_copy_ok(&sd, 1920u, 1080u) == 0);
    sd.has_wrapped_client = 0;
    sd.slot_phys = 0xb8000000ULL;
    assert(zizhan_vtpv_surface_zero_copy_ok(&sd, 1920u, 1080u) == 0);
    sd.slot_phys = 0ULL;

    /* Non-128-stride (bpr = 192) bounce-copy canary test: zero OOB / zero padding overwrite */
    const uint32_t src_sz = zizhan_vpu_h264d_raw_nv12_size(128u, 128u);
    uint8_t *src_raw = (uint8_t *)calloc(1u, src_sz);
    const size_t dst_backing = 192u * 128u + 192u * 64u;
    uint8_t *dst_guarded = (uint8_t *)calloc(1u, dst_backing + 256u);
    assert(src_raw && dst_guarded);

    memset(src_raw, 82, 128u * 128u);
    for (uint32_t i = 0u; i < (128u * 64u) / 2u; ++i) {
        src_raw[16384u + 2u * i] = 104u;
        src_raw[16384u + 2u * i + 1u] = 152u;
    }
    memset(dst_guarded, 0xcc, dst_backing + 256u);

    ZizhanVtPvSurfaceDesc bsd;
    memset(&bsd, 0, sizeof(bsd));
    bsd.has_memory = 1;
    bsd.kpixels_off_from_kbase = 4096u;
    bsd.pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
    bsd.plane_count = 2u;
    bsd.alloc_size = (uint32_t)dst_backing;
    bsd.backing_pixel_bytes = dst_backing;
    bsd.y_width = 128u;
    bsd.y_height = 128u;
    bsd.y_offset = 0u;
    bsd.y_bpr = 192u;
    bsd.uv_width = 64u;
    bsd.uv_height = 64u;
    bsd.uv_offset = 192u * 128u;
    bsd.uv_bpr = 192u;

    assert(zizhan_vtpv_surface_zero_copy_ok(&bsd, 128u, 128u) == 0);
    assert(zizhan_vtpv_surface_bounce_copy_ok(&bsd, 128u, 128u) == 1);
    assert(zizhan_vtpv_nv12_bounce_copy(
               src_raw, src_sz, 128u, 128u, 0u, 0u, 128u, 128u, dst_guarded + 128u, &bsd) == 0);

    /* Verify guard bands and 128..191 row padding stayed untouched 0xCC, active pixels match 82/104/152 */
    for (size_t i = 0u; i < 128u; ++i) {
        assert(dst_guarded[i] == 0xccu);
        assert(dst_guarded[128u + dst_backing + i] == 0xccu);
    }
    for (uint32_t r = 0u; r < 128u; ++r) {
        const uint8_t *yr = dst_guarded + 128u + (size_t)r * 192u;
        for (uint32_t c = 0u; c < 128u; ++c) {
            assert(yr[c] == 82u);
        }
        for (uint32_t c = 128u; c < 192u; ++c) {
            assert(yr[c] == 0xccu);
        }
    }
    for (uint32_t r = 0u; r < 64u; ++r) {
        const uint8_t *uvr = dst_guarded + 128u + 192u * 128u + (size_t)r * 192u;
        for (uint32_t c = 0u; c < 64u; ++c) {
            assert(uvr[2u * c] == 104u && uvr[2u * c + 1u] == 152u);
        }
        for (uint32_t c = 128u; c < 192u; ++c) {
            assert(uvr[c] == 0xccu);
        }
    }

    /* Reject overlapping Y/UV planes or 1-byte-short active pixel backing */
    const size_t exact_active_end = 192u * 128u + 63u * 192u + 128u;
    bsd.backing_pixel_bytes = exact_active_end;
    assert(zizhan_vtpv_surface_bounce_copy_ok(&bsd, 128u, 128u) == 1);
    bsd.backing_pixel_bytes = exact_active_end - 1u;
    assert(zizhan_vtpv_surface_bounce_copy_ok(&bsd, 128u, 128u) == 0);
    bsd.backing_pixel_bytes = dst_backing;
    bsd.uv_offset = 192u * 127u;
    assert(zizhan_vtpv_surface_bounce_copy_ok(&bsd, 128u, 128u) == 0);

    /* Real 22H374 CoreVideo merged bpr = lcm(128, 192) = 384 layout (vt_bench18 BOUNCE_DONE stage):
     *   y_offset=12288, uv_offset=61440, bpr=384, alloc=88064 -> rejected for ZC, passes bounce-copy
     *   without clobbering the 24-byte CVPlanarPixelBufferInfo_YCbCrBiPlanar header at kpixels+0! */
    {
        const size_t backing_384 = 88064u;
        uint8_t *dst_384 = (uint8_t *)calloc(1u, backing_384);
        assert(dst_384 != NULL);
        memset(dst_384, 0xcc, backing_384);
        static const uint8_t cv_hdr_384[24] = {
            0x00u, 0x00u, 0x30u, 0x00u,  0x00u, 0x00u, 0x01u, 0x80u,
            0x00u, 0x00u, 0xf0u, 0x00u,  0x00u, 0x00u, 0x01u, 0x80u,
            0x00u, 0x00u, 0x00u, 0x00u,  0x00u, 0x00u, 0x00u, 0x00u
        };
        memcpy(dst_384, cv_hdr_384, sizeof(cv_hdr_384));

        ZizhanVtPvSurfaceDesc sd384;
        memset(&sd384, 0, sizeof(sd384));
        sd384.has_memory = 1;
        sd384.kpixels_off_from_kbase = 4096u;
        sd384.pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
        sd384.plane_count = 2u;
        sd384.alloc_size = (uint32_t)backing_384;
        sd384.backing_pixel_bytes = backing_384;
        sd384.y_width = 128u;
        sd384.y_height = 128u;
        sd384.y_offset = 12288u;
        sd384.y_bpr = 384u;
        sd384.uv_width = 64u;
        sd384.uv_height = 64u;
        sd384.uv_offset = 61440u;
        sd384.uv_bpr = 384u;

        assert(zizhan_vtpv_surface_zero_copy_ok(&sd384, 128u, 128u) == 0);
        assert(zizhan_vtpv_surface_bounce_copy_ok(&sd384, 128u, 128u) == 1);
        assert(zizhan_vtpv_nv12_bounce_copy(
                   src_raw, src_sz, 128u, 128u, 0u, 0u, 128u, 128u, dst_384, &sd384) == 0);
        assert(memcmp(dst_384, cv_hdr_384, sizeof(cv_hdr_384)) == 0);
        for (size_t i = sizeof(cv_hdr_384); i < 12288u; ++i) {
            assert(dst_384[i] == 0xccu);
        }
        for (uint32_t r = 0u; r < 128u; ++r) {
            const uint8_t *yr = dst_384 + 12288u + (size_t)r * 384u;
            for (uint32_t c = 0u; c < 128u; ++c) {
                assert(yr[c] == 82u);
            }
            for (uint32_t c = 128u; c < 384u; ++c) {
                assert(yr[c] == 0xccu);
            }
        }
        for (uint32_t r = 0u; r < 64u; ++r) {
            const uint8_t *uvr = dst_384 + 61440u + (size_t)r * 384u;
            for (uint32_t c = 0u; c < 64u; ++c) {
                assert(uvr[2u * c] == 104u && uvr[2u * c + 1u] == 152u);
            }
            for (uint32_t c = 128u; c < 384u; ++c) {
                assert(uvr[c] == 0xccu);
            }
        }
        free(dst_384);
    }

    free(src_raw);
    free(dst_guarded);
}

/* =========================================================================
 * 6. End-to-End H.264 & HEVC Zero-Copy Sessions, Drain, Crash, PM & Quarantine
 * ========================================================================= */

typedef struct {
    uint32_t sid;
    uint32_t iova;
    uint64_t pa;
    uint32_t bytes;
    uint8_t *pixels;
    int      holders;
    int      smmu_mapped;
    uint8_t  uuid[16];
} MockZcSurface;

typedef struct {
    uint32_t regs[0x40000];
    uint8_t *uc_mem;
    uint8_t *in_ring;
    uint8_t *dec_mem;
    const ZizhanVpuMultiLayout *ly;
    MockZcSurface *surfaces;
    uint32_t surface_count;

    uint32_t fw_hdr_id;
    uint32_t fw_pkt_id;
    uint32_t open_sid;
    uint32_t hfi_codec;
    uint32_t tier_seen_bs;
    uint32_t tier_seen_raw;
    int      sent_first_ipsc;
    int      inject_dynamic_ipsc_at;
    uint32_t dynamic_ipsc_w;
    uint32_t dynamic_ipsc_h;
    uint32_t dynamic_ipsc_min;
    int      ipsc_paused;
    int      decode_order;
    uint32_t cur_w;
    uint32_t cur_h;
    uint32_t reg_bank_sz[2][4];
    uint32_t delayed_rel_count;
    uint64_t dyn_dpb_iova[64];

    struct {
        uint32_t slot;
        uint64_t base_iova;
        uint32_t buf_sz;
    } free_raw[64];
    uint32_t free_raw_count;

    struct {
        uint64_t tag;
        uint8_t y, u, v;
        int is_idr;
    } reorder_q[8];
    uint32_t reorder_count;
    uint32_t frames_decoded_hw;
    uint32_t clean_poc_calls;
    uint32_t drain_cmd_count;
    uint32_t resume_cmd_count;
    uint32_t delay_calls;
} VtMockIris2;

static uint8_t *vt_mock_resolve_raw_va(VtMockIris2 *fw, uint32_t slot, uint64_t iova) {
    for (uint32_t i = 0u; i < fw->surface_count; ++i) {
        if (fw->surfaces[i].smmu_mapped && (uint64_t)fw->surfaces[i].iova == iova) {
            return fw->surfaces[i].pixels;
        }
    }
    if (slot < fw->ly->raw_slot_cap && iova == (uint64_t)fw->ly->raw[slot].iova) {
        return fw->dec_mem + fw->ly->raw[slot].backing_offset;
    }
    return NULL;
}

static void vt_mock_push_msg(VtMockIris2 *fw, uint32_t sid, uint32_t type,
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

static void vt_mock_emit_frame(VtMockIris2 *fw, uint64_t tag, uint8_t y, uint8_t u, uint8_t v, int is_idr) {
    assert(fw->free_raw_count > 0u);
    const uint32_t slot = fw->free_raw[0].slot;
    const uint64_t iova = fw->free_raw[0].base_iova;
    const uint32_t bsz  = fw->free_raw[0].buf_sz;
    for (uint32_t i = 1u; i < fw->free_raw_count; ++i) {
        fw->free_raw[i - 1u] = fw->free_raw[i];
    }
    fw->free_raw_count--;

    const uint32_t dst_w = zizhan_vpu_align_u32(fw->cur_w, 128u);
    const uint32_t dst_h = zizhan_vpu_align_u32(fw->cur_h, 32u);
    const uint32_t raw_sz = zizhan_vpu_h264d_raw_nv12_size(dst_w, dst_h);
    assert(raw_sz <= bsz);

    uint8_t *dst = vt_mock_resolve_raw_va(fw, slot, iova);
    assert(dst != NULL);
    memset(dst, y, dst_w * dst_h);
    uint8_t *uv = dst + dst_w * dst_h;
    for (uint32_t i = 0u; i < (dst_w * (dst_h / 2u)) / 2u; ++i) {
        uv[2u * i] = u;
        uv[2u * i + 1u] = v;
    }

    uint8_t pic_pay[4];
    zizhan_vpu_le32_put(pic_pay, is_idr ? ZIZHAN_HFI_PICTURE_IDR : 0x2u);
    vt_mock_push_msg(fw, fw->open_sid, ZIZHAN_HFI_PROP_PICTURE_TYPE,
                     ZIZHAN_HFI_FW_FLAGS_INFORMATION, ZIZHAN_HFI_PAYLOAD_U32,
                     ZIZHAN_HFI_PORT_RAW, pic_pay, 4u);

    struct zizhan_hfi_buffer rb;
    memset(&rb, 0, sizeof(rb));
    rb.type = ZIZHAN_HFI_BUFFER_RAW;
    rb.index = slot;
    rb.base_address = iova;
    rb.buffer_size = bsz;
    rb.data_size = raw_sz;
    rb.timestamp = tag;
    uint8_t raw64[64];
    zizhan_vpu_hfi_encode_buffer(raw64, &rb);
    vt_mock_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_BUFFER,
                     ZIZHAN_HFI_FW_FLAGS_INFORMATION, ZIZHAN_HFI_PAYLOAD_STRUCTURE,
                     ZIZHAN_HFI_PORT_RAW, raw64, 64u);
}

static void vt_mock_emit_ipsc(VtMockIris2 *fw, uint32_t w, uint32_t h, uint32_t fw_min) {
    /* [VPU-04 P0-1] Match SM8475 vpu20_4v.mbn h264DecSendIPSC@0x49d58 / h265DecSendIPSC@0x55450
     * exact wire packet order: pkt[0]=SETTINGS_CHANGE followed by pkt[1..N]=HFI_PROP_*! */
    uint8_t msg[256];
    uint32_t off = 32u;
    off += zizhan_vpu_hfi_write_packet_u32(
        msg + off, ZIZHAN_HFI_CMD_SETTINGS_CHANGE, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
        ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, fw->fw_pkt_id++, 0, 0u);
    off += zizhan_vpu_hfi_write_packet_u32(
        msg + off, ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
        ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, fw->fw_pkt_id++, 1, (w << 16) | h);
    off += zizhan_vpu_hfi_write_packet_u32(
        msg + off, ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
        ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, fw->fw_pkt_id++, 1, fw_min);
    zizhan_vpu_hfi_write_header(msg, off, fw->open_sid, fw->fw_hdr_id++, 3u);

    volatile struct qcom_iris_queue_table *tbl =
        (volatile struct qcom_iris_queue_table *)(uintptr_t)fw->uc_mem;
    volatile struct qcom_iris_queue_header *qh = &tbl->q_hdr[ZIZHAN_IRIS_MSG_Q];
    uint8_t *ring = fw->uc_mem + zizhan_vpu_queue_offset(ZIZHAN_IRIS_MSG_Q);
    const uint32_t wr_byte = qh->write_idx * 4u;
    memcpy(ring + wr_byte, msg, off);
    qh->write_idx = (wr_byte + off) / 4u;
    fw->cur_w = w;
    fw->cur_h = h;
}

static void vt_mock_process_cmds(VtMockIris2 *fw) {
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
            const uint32_t pay_info = zizhan_vpu_le32_get(p + 0x0cu);
            const uint32_t pkt_port = zizhan_vpu_le32_get(p + 0x10u);

            /* Verify every property lies within SM8475 vpu20_4v.mbn [0x03000100..0x03000177] jump table */
            if (pkt_type > ZIZHAN_HFI_PROP_BEGIN && pkt_type < ZIZHAN_HFI_PROP_END) {
                assert(pkt_type >= 0x03000100u && pkt_type <= 0x03000177u);
            }

            if (pkt_type == ZIZHAN_HFI_CMD_OPEN) {
                fw->open_sid = zizhan_vpu_le32_get(p + 32u);
                vt_mock_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_OPEN,
                                 ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, 0u, NULL, 0u);
            } else if (pkt_type == ZIZHAN_HFI_PROP_CODEC) {
                assert(pay_info == ZIZHAN_HFI_PAYLOAD_U32_ENUM);
                fw->hfi_codec = zizhan_vpu_le32_get(p + 32u);
            } else if (pkt_type == ZIZHAN_HFI_PROP_DECODE_ORDER_OUTPUT) {
                assert(pay_info == ZIZHAN_HFI_PAYLOAD_U32);
                fw->decode_order = (int)zizhan_vpu_le32_get(p + 32u);
            } else if (pkt_type == ZIZHAN_HFI_PROP_TIER) {
                assert(pay_info == ZIZHAN_HFI_PAYLOAD_U32_ENUM);
                if (pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                    fw->tier_seen_bs = 1u;
                } else if (pkt_port == ZIZHAN_HFI_PORT_RAW) {
                    fw->tier_seen_raw = 1u;
                }
            } else if (pkt_type == ZIZHAN_HFI_CMD_SUBSCRIBE_MODE) {
                vt_mock_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_SUBSCRIBE_MODE,
                                 ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, pkt_port, NULL, 0u);
            } else if (pkt_type == ZIZHAN_HFI_CMD_START) {
                vt_mock_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_START,
                                 ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, pkt_port, NULL, 0u);
            } else if (pkt_type == ZIZHAN_HFI_CMD_RESUME) {
                /* [P0-R2-1] Enforce exact SM8475 vpu20_4v.mbn vCmd_ParseC2Command@0x76d33 &
                 * vDec_Resume_c2@0x36628 contract (aligned with zizhan-vpu-decode.c:639-646):
                 * PAYLOAD_NONE (32B) on PORT_BITSTREAM ONLY while paused in IPSC! */
                const uint32_t hdr_sid = zizhan_vpu_le32_get(ring + rd_byte + 0x04u);
                assert(hdr_sid == fw->open_sid);
                assert(pkt_port == ZIZHAN_HFI_PORT_BITSTREAM);
                assert(pay_info == ZIZHAN_HFI_PAYLOAD_NONE && pkt_sz == 32u);
                assert(fw->ipsc_paused == 1);
                fw->ipsc_paused = 0;
                fw->resume_cmd_count++;
                /* [VPU-05 R2] SM8475 vpu20_4v.mbn vDec_Resume_c2@0x035c07 flushes delayed internal
                 * buffer releases ('Releasing delay internal buffer %x addr %x') on RESUME! */
                while (fw->delayed_rel_count > 0u) {
                    vt_mock_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_BUFFER,
                                     ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE,
                                     ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u);
                    fw->delayed_rel_count--;
                }
                vt_mock_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_RESUME,
                                 ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, pkt_port, NULL, 0u);
                const uint32_t min_q = fw->decode_order ? 1u : 2u;
                while (!fw->ipsc_paused && fw->reorder_count >= min_q && fw->free_raw_count > 0u) {
                    vt_mock_emit_frame(fw, fw->reorder_q[0].tag,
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
                vt_mock_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_STOP,
                                 ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, pkt_port, NULL, 0u);
            } else if (pkt_type == ZIZHAN_HFI_CMD_CLOSE) {
                memset(fw->dyn_dpb_iova, 0, sizeof(fw->dyn_dpb_iova));
                fw->delayed_rel_count = 0u;
                vt_mock_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_CLOSE,
                                 ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, 0u, NULL, 0u);
            } else if (pkt_type == ZIZHAN_HFI_CMD_DRAIN) {
                /* [P0-R2-1] & [P1-R2-1] SM8475 vpu20_4v.mbn has NO 0x06000006 (DRAIN_LAST) and
                 * never pauses ports; EmptyBufDone emits HFI_CMD_DRAIN(SUCCESS) + buffered frames! */
                assert(pkt_port == ZIZHAN_HFI_PORT_BITSTREAM);
                assert(pay_info == ZIZHAN_HFI_PAYLOAD_NONE && pkt_sz == 32u);
                fw->drain_cmd_count++;
                vt_mock_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_DRAIN,
                                 ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE, pkt_port, NULL, 0u);
                while (fw->reorder_count > 0u && fw->free_raw_count > 0u) {
                    vt_mock_emit_frame(fw, fw->reorder_q[0].tag,
                                       fw->reorder_q[0].y, fw->reorder_q[0].u, fw->reorder_q[0].v,
                                       fw->reorder_q[0].is_idr);
                    for (uint32_t k = 1u; k < fw->reorder_count; ++k) {
                        fw->reorder_q[k - 1u] = fw->reorder_q[k];
                    }
                    fw->reorder_count--;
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
                        assert(fw->reg_bank_sz[bank][kind] == b.buffer_size);
                        /* [VPU-05 R2] SM8475 vpu20_4v.mbn vDec_QBuf@0x036a01 delays internal buffer
                         * release while PORT_BITSTREAM is paused in FirstIpsc/DynamicIpsc! */
                        if (fw->ipsc_paused != 0) {
                            fw->delayed_rel_count++;
                        } else {
                            vt_mock_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_BUFFER,
                                             ZIZHAN_HFI_FW_FLAGS_SUCCESS, ZIZHAN_HFI_PAYLOAD_NONE,
                                             pkt_port, NULL, 0u);
                        }
                    } else {
                        fw->reg_bank_sz[bank][kind] = b.buffer_size;
                    }
                } else if (b.type == ZIZHAN_HFI_BUFFER_RAW && !rel) {
                    assert(b.index < 64u);
                    /* [VPU-05 R2] Enforce SM8475 vpu20_4v.mbn dx_h264Dec_SetBuffers@0x044a04 +
                     * VBUF_AttachBuf@0x0d6d44 DYN_DPB[index] / VBUF_TRACK invariant: attaching an
                     * IOVA already registered at another index j != b.index fails with SESSION_ERROR! */
                    int dup_iova = 0;
                    for (uint32_t j = 0u; j < 64u; ++j) {
                        if (j != b.index && fw->dyn_dpb_iova[j] != 0ULL &&
                            fw->dyn_dpb_iova[j] == b.base_address) {
                            dup_iova = 1;
                            break;
                        }
                    }
                    if (dup_iova) {
                        vt_mock_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_BUFFER,
                                         ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR, ZIZHAN_HFI_PAYLOAD_NONE,
                                         pkt_port, NULL, 0u);
                    } else {
                        fw->dyn_dpb_iova[b.index] = b.base_address;
                        assert(fw->free_raw_count < 64u);
                        fw->free_raw[fw->free_raw_count].slot = b.index;
                        fw->free_raw[fw->free_raw_count].base_iova = b.base_address;
                        fw->free_raw[fw->free_raw_count].buf_sz = b.buffer_size;
                        fw->free_raw_count++;
                    }
                } else if (b.type == ZIZHAN_HFI_BUFFER_BITSTREAM && !rel) {
                    assert(fw->ipsc_paused == 0);
                    assert(fw->clean_poc_calls == fw->frames_decoded_hw + 1u);
                    uint8_t in64[64];
                    zizhan_vpu_hfi_encode_buffer(in64, &b);
                    vt_mock_push_msg(fw, fw->open_sid, ZIZHAN_HFI_CMD_BUFFER,
                                     ZIZHAN_HFI_FW_FLAGS_INFORMATION, ZIZHAN_HFI_PAYLOAD_STRUCTURE,
                                     ZIZHAN_HFI_PORT_BITSTREAM, in64, 64u);

                    uint8_t exp_y = 82u;
                    uint8_t exp_u = 104u;
                    uint8_t exp_v = 152u;
                    int is_idr = 1;
                    if (fw->hfi_codec == ZIZHAN_HFI_CODEC_DECODE_HEVC) {
                        if ((fw->frames_decoded_hw & 1u) != 0u) {
                            exp_y = 145u;
                            exp_u = 90u;
                            exp_v = 160u;
                            is_idr = 0;
                        }
                    } else {
                        const ZizhanVpuTestFrameVec *tv =
                            &kZizhanVpuH264MultiVecs[fw->frames_decoded_hw % 8u];
                        exp_y = tv->exp_y;
                        exp_u = tv->exp_u;
                        exp_v = tv->exp_v;
                        is_idr = tv->is_idr;
                    }
                    fw->frames_decoded_hw++;

                    fw->reorder_q[fw->reorder_count].tag = b.timestamp;
                    fw->reorder_q[fw->reorder_count].y = exp_y;
                    fw->reorder_q[fw->reorder_count].u = exp_u;
                    fw->reorder_q[fw->reorder_count].v = exp_v;
                    fw->reorder_q[fw->reorder_count].is_idr = is_idr;
                    fw->reorder_count++;

                    if (!fw->sent_first_ipsc) {
                        fw->sent_first_ipsc = 1;
                        fw->ipsc_paused = 1;
                        vt_mock_emit_ipsc(fw, fw->cur_w, fw->cur_h, 8u);
                    } else if (fw->inject_dynamic_ipsc_at > 0 &&
                               (int)fw->frames_decoded_hw == fw->inject_dynamic_ipsc_at) {
                        fw->inject_dynamic_ipsc_at = 0;
                        /* Emit any buffered old-resolution frames before SETTINGS_CHANGE! */
                        while (fw->reorder_count > 1u && fw->free_raw_count > 0u) {
                            vt_mock_emit_frame(fw, fw->reorder_q[0].tag,
                                               fw->reorder_q[0].y, fw->reorder_q[0].u, fw->reorder_q[0].v,
                                               fw->reorder_q[0].is_idr);
                            for (uint32_t k = 1u; k < fw->reorder_count; ++k) {
                                fw->reorder_q[k - 1u] = fw->reorder_q[k];
                            }
                            fw->reorder_count--;
                        }
                        fw->ipsc_paused = 1;
                        vt_mock_emit_ipsc(
                            fw,
                            (fw->dynamic_ipsc_w != 0u) ? fw->dynamic_ipsc_w : 256u,
                            (fw->dynamic_ipsc_h != 0u) ? fw->dynamic_ipsc_h : 256u,
                            (fw->dynamic_ipsc_min != 0u) ? fw->dynamic_ipsc_min : 8u);
                    } else if (!fw->ipsc_paused &&
                               fw->reorder_count >= (fw->decode_order ? 1u : 2u) &&
                               fw->free_raw_count > 0u) {
                        vt_mock_emit_frame(fw, fw->reorder_q[0].tag,
                                           fw->reorder_q[0].y, fw->reorder_q[0].u, fw->reorder_q[0].v,
                                           fw->reorder_q[0].is_idr);
                        for (uint32_t k = 1u; k < fw->reorder_count; ++k) {
                            fw->reorder_q[k - 1u] = fw->reorder_q[k];
                        }
                        fw->reorder_count--;
                    }
                }
            }
            off += pkt_sz;
        }
        h->read_idx = (rd_byte + msg_sz) / 4u;
    }
}

static uint32_t vt_vidc_r32(void *c, uint32_t off) {
    VtMockIris2 *fw = (VtMockIris2 *)c;
    return fw->regs[off / 4u];
}

static void vt_vidc_w32(void *c, uint32_t off, uint32_t val) {
    VtMockIris2 *fw = (VtMockIris2 *)c;
    fw->regs[off / 4u] = val;
    if (off == ZIZHAN_VPU_REG_CPU_CS_A2HSOFTINTCLR && val != 0u) {
        fw->regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] = 0u;
    }
    if (off == ZIZHAN_VPU_REG_CPU_IC_SOFTINT && val != 0u) {
        vt_mock_process_cmds(fw);
    }
}

static void vt_vidc_delay(void *c, uint32_t us) {
    VtMockIris2 *fw = (VtMockIris2 *)c;
    (void)us;
    if (fw) {
        fw->delay_calls++;
    }
}

static void vt_clean_poc(void *c, const volatile void *va, size_t len) {
    VtMockIris2 *fw = (VtMockIris2 *)c;
    assert(va != NULL && len > 0u);
    fw->clean_poc_calls++;
}

typedef struct {
    uint8_t regs[0x200000];
    uint64_t *table_mem;
    size_t table_pages;
    int fail_tlb_sync;
} VtMockSmmu;

static int vt_smmu_rd32(void *c, size_t off, uint32_t *out) {
    VtMockSmmu *m = (VtMockSmmu *)c;
    if (off + 4u > sizeof(m->regs)) {
        return 1;
    }
    if (off >= 0x100000u && (off & 0xfffu) == 0x7f4u) {
        *out = m->fail_tlb_sync ? 1u : 0u;
        return 0;
    }
    memcpy(out, m->regs + off, 4u);
    return 0;
}

static int vt_smmu_rd64(void *c, size_t off, uint64_t *out) {
    VtMockSmmu *m = (VtMockSmmu *)c;
    if (off + 8u > sizeof(m->regs)) {
        return 1;
    }
    memcpy(out, m->regs + off, 8u);
    return 0;
}

static int vt_smmu_wr32(void *c, size_t off, uint32_t v) {
    VtMockSmmu *m = (VtMockSmmu *)c;
    if (off + 4u > sizeof(m->regs)) {
        return 1;
    }
    if (off >= 0x100000u && (off & 0xfffu) == 0x058u) {
        uint32_t cur = 0u;
        memcpy(&cur, m->regs + off, 4u);
        cur &= ~v;
        memcpy(m->regs + off, &cur, 4u);
        return 0;
    }
    memcpy(m->regs + off, &v, 4u);
    return 0;
}

static int vt_smmu_wr64(void *c, size_t off, uint64_t v) {
    VtMockSmmu *m = (VtMockSmmu *)c;
    if (off + 8u > sizeof(m->regs)) {
        return 1;
    }
    memcpy(m->regs + off, &v, 8u);
    return 0;
}

static int vt_smmu_barrier(void *c) {
    (void)c;
    return 0;
}

static int vt_smmu_publish(void *c, volatile uint64_t *page, size_t bytes) {
    VtMockSmmu *m = (VtMockSmmu *)c;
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

static void test_e2e_vt_sessions_h264_hevc_zc_pm_and_quarantine(void) {
    VtMockSmmu *smmu = (VtMockSmmu *)calloc(1u, sizeof(*smmu));
    assert(smmu != NULL);
    smmu->table_pages = ZIZHAN_VPU_SMMU_TABLE_PAGES;
    smmu->table_mem = (uint64_t *)aligned_alloc(4096u, smmu->table_pages * 4096u);
    assert(smmu->table_mem != NULL);
    memset(smmu->table_mem, 0, smmu->table_pages * 4096u);

    const uint32_t id0 = (1u << 30) | (1u << 8) | 120u;
    const uint32_t id1 = (7u << 28) | 72u;
    const uint32_t id2 = (1u << 4) | (5u << 8) | (1u << 12);
    vt_smmu_wr32(smmu, 0x20u, id0);
    vt_smmu_wr32(smmu, 0x24u, id1);
    vt_smmu_wr32(smmu, 0x28u, id2);

    ArmSmmu4KLiveArena arena = {
        {32u, 36u, 0x90000000ULL, (size_t)(ZIZHAN_VPU_SMMU_APERTURE_BYTES / 4096ULL)},
        ZIZHAN_VPU_SMMU_APERTURE_BASE,
        ZIZHAN_VPU_SMMU_APERTURE_BYTES,
        0u,
        smmu->table_mem,
        smmu->table_pages,
        NULL,
        0u
    };
    ArmSmmu4KLiveState lstate;
    memset(&lstate, 0, sizeof(lstate));
    assert(ArmSmmu4KLivePrepare(&arena, &lstate) == ArmSmmu4KSuccess);

    ArmSmmu4KContextConfig cc;
    memset(&cc, 0, sizeof(cc));
    cc.lower = &arena.config;
    cc.lower_tables = &lstate.tables;
    cc.id0 = id0;
    cc.id2 = id2;
    cc.asid = ZIZHAN_VPU_ASID;
    cc.coherent_walk = 1u;
    cc.polled_faults = 1u;
    cc.ignore_top_byte = 1u;
    cc.shared_asid = 1u;

    ArmSmmu4KIo sio = {smmu, sizeof(smmu->regs), vt_smmu_rd32, vt_smmu_rd64, vt_smmu_wr32, vt_smmu_wr64, vt_smmu_barrier, 1u};
    ArmSmmu4KProgramResult prog;
    assert(ArmSmmu4KProgramDisabledContext(&sio, 71u, &cc, 256u, &prog) == ArmSmmu4KSuccess);
    ArmSmmu4KLiveVisibility vis = {smmu, vt_smmu_publish};

    /* > 64 GiB PA must be rejected before any SMMU mapping */
    assert(zizhan_vpu_pa_range_valid(0x1000000000ULL, 4096ULL) == 0);
    assert(zizhan_vpu_pa_range_valid(0x0ffffff000ULL, 8192ULL) == 0);
    assert(zizhan_vpu_pa_range_valid(0x880010000ULL, 24576ULL) == 1);

    /* Run both Codec 0 = H.264 ('avc1', 8 frames) and Codec 1 = HEVC ('hvc1', 2 frames) zero-copy! */
    for (int is_hevc = 0; is_hevc <= 1; ++is_hevc) {
        ZizhanVpuMultiLayout *ly = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly));
        ZizhanVpuMultiSession *ms = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms));
        VtMockIris2 *fw = (VtMockIris2 *)calloc(1u, sizeof(*fw));
        uint8_t *scratch = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u);
        assert(ly && ms && fw && scratch);

        const uint32_t abi_codec = is_hevc ? ZIZHAN_VPU_CODEC_HEVC : ZIZHAN_VPU_CODEC_H264;
        assert(zizhan_vpu_multi_layout_init_codec(ly, 0u, abi_codec, 128u, 128u, 8u) == 0);
        assert(zizhan_vpu_multi_layout_valid(ly) == 1);

        fw->uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
        fw->in_ring = (uint8_t *)calloc(1u, ly->input_backing_bytes);
        fw->dec_mem = (uint8_t *)calloc(1u, ly->decode_backing_bytes);
        assert(fw->uc_mem && fw->in_ring && fw->dec_mem);

        /* Allocate 6 MiniIOSurface zero-copy buffers in [ly->iova_end + 4096, arena_end) with 4K guard pages,
         * modelling real 22H374 MiniIOSurface memory: [0..4096) minisurf_shared + [4096..8192) CoreVideo
         * 24-byte CVPlanarPixelBufferInfo_YCbCrBiPlanar header (kpixels+0) + [8192..32768) NV12 pixels
         * (y_offset=4096, uv_offset=20480), mapping strictly 4096 + y_offset into Iris2 SID 0x2187! */
        static const uint8_t kCvBiPlanarHdr128[24] = {
            0x00u, 0x00u, 0x10u, 0x00u,  0x00u, 0x00u, 0x00u, 0x80u,
            0x00u, 0x00u, 0x50u, 0x00u,  0x00u, 0x00u, 0x00u, 0x80u,
            0x00u, 0x00u, 0x00u, 0x00u,  0x00u, 0x00u, 0x00u, 0x00u
        };
        uint8_t *surf_mem_raw[6];
        MockZcSurface surfs[6];
        memset(surfs, 0, sizeof(surfs));
        ArmSmmu4KRange surf_ranges[6];
        uint32_t zc_cur_iova = ly->iova_end + ZIZHAN_VPU_DEC_GUARD_BYTES;
        for (uint32_t s = 0u; s < 6u; ++s) {
            const uint32_t y_off = 4096u;
            surf_mem_raw[s] = (uint8_t *)calloc(1u, 4096u + 32768u);
            assert(surf_mem_raw[s] != NULL);
            memset(surf_mem_raw[s], 0x5au, 4096u);               /* minisurf_shared page */
            memset(surf_mem_raw[s] + 4096u, 0xccu, y_off);       /* kpixels + [0..y_off) header page */
            memcpy(surf_mem_raw[s] + 4096u, kCvBiPlanarHdr128, sizeof(kCvBiPlanarHdr128));
            memset(surf_mem_raw[s] + 4096u + y_off, 0xa5, 24576u);

            surfs[s].sid = 500u + s;
            surfs[s].bytes = 24576u;
            surfs[s].iova = zc_cur_iova;
            surfs[s].pa = (0xa8000000ULL + (uint64_t)s * 0x10000ULL) + 4096ULL + (uint64_t)y_off;
            surfs[s].pixels = surf_mem_raw[s] + 4096u + y_off;   /* kpixels + pixelOffset */
            surfs[s].holders = 1; /* MiniIOSurfaceCopy hold! */
            surfs[s].smmu_mapped = 1;
            memset(surfs[s].uuid, (int)(0x30u + s), 16u);
            zc_cur_iova += surfs[s].bytes + ZIZHAN_VPU_DEC_GUARD_BYTES;

            surf_ranges[s].iova = surfs[s].iova;
            surf_ranges[s].physical = surfs[s].pa;
            surf_ranges[s].bytes = surfs[s].bytes;
            surf_ranges[s].permissions = ArmSmmu4KRead | ArmSmmu4KWrite;
            surf_ranges[s].writeback = 1u;
            surf_ranges[s].shareability = 2u;
        }

        ArmSmmu4KLiveRegion lower = {&arena, &lstate, NULL, 0u};
        ArmSmmu4KLiveResult lres;
        assert(ArmSmmu4KLiveMapContextBatchExclusive(
                   &sio, 71u, &cc, &lower, NULL, 0u, &vis, surf_ranges, 6u, 256u, &lres) == ArmSmmu4KSuccess);

        fw->ly = ly;
        fw->surfaces = surfs;
        fw->surface_count = 6u;
        fw->fw_hdr_id = 1u;
        fw->fw_pkt_id = 1u;
        fw->cur_w = 128u;
        fw->cur_h = 128u;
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
        io.vidc_io.read32 = vt_vidc_r32;
        io.vidc_io.write32 = vt_vidc_w32;
        io.vidc_io.delay_us = vt_vidc_delay;
        io.poll_pause_us = vt_vidc_delay;
        io.clean_poc = vt_clean_poc;
        io.clean_ctx = fw;
        io.cmd_poll_limit = 16u;
        io.ipsc_poll_limit = 16u;
        io.frame_poll_limit = 16u;

        /* Parse '=fds' exactly as AppleVideoToolboxParavirtualizationDriver 'dsta' does */
        uint8_t fds_raw[512];
        ZizhanVtPvFormatDesc fdesc;
        ZizhanVpuNalState nal_tmp;
        const size_t fds_len = build_mock_fds(
            fds_raw,
            is_hevc ? ZIZHAN_VTPV_CODEC_HVC1 : ZIZHAN_VTPV_CODEC_AVC1,
            128u, 128u,
            is_hevc ? ZIZHAN_VTPV_ATOM_HVCC : ZIZHAN_VTPV_ATOM_AVCC,
            is_hevc ? kZizhanVpuSampleHvcC : kZizhanVpuSampleAvcC,
            is_hevc ? sizeof(kZizhanVpuSampleHvcC) : sizeof(kZizhanVpuSampleAvcC),
            0, 1u);
        assert(zizhan_vtpv_parse_fds(fds_raw, fds_len, &fdesc, &nal_tmp) == ZIZHAN_VTPV_ERR_OK);

        assert(zizhan_vpu_multi_open(
                   ms, is_hevc ? 22u : 11u, fdesc.abi_codec, fdesc.width, fdesc.height,
                   ZIZHAN_VPU_OPEN_FLAG_ZERO_COPY_SURFACE, &io, ly) == ZIZHAN_VPU_STATUS_OK);

        ZizhanVpuConfigArgs *cfg = (ZizhanVpuConfigArgs *)calloc(1u, sizeof(*cfg));
        assert(cfg != NULL);
        cfg->abi_version = ZIZHAN_VPU_ABI_VERSION;
        cfg->session_id = is_hevc ? 22u : 11u;
        cfg->nal_format = fdesc.nal_format;
        cfg->output_order = ZIZHAN_VPU_ORDER_DISPLAY;
        cfg->pixel_format = fdesc.pixel_format;
        cfg->width = fdesc.width;
        cfg->height = fdesc.height;
        cfg->extradata_bytes = fdesc.extradata_bytes;
        memcpy(cfg->extradata, fdesc.extradata_ptr, fdesc.extradata_bytes);
        assert(zizhan_vpu_multi_configure(ms, cfg, &io, ly, fw->dec_mem, NULL) == ZIZHAN_VPU_STATUS_OK);
        free(cfg);

        /* Pre-bind 4 zero-copy MiniIOSurface slots (matching replenishZeroCopySurfaces) */
        uint32_t next_surf = 0u;
        for (uint32_t p = 0u; p < 4u; ++p) {
            uint32_t bslot = 0u;
            assert(zizhan_vpu_multi_bind_zc_slot(
                       ms, &io, ly, fw->dec_mem,
                       surfs[next_surf].iova, surfs[next_surf].bytes, surfs[next_surf].sid, &bslot) ==
                   ZIZHAN_VPU_STATUS_OK);
            next_surf++;
        }

        const uint32_t total_frames = is_hevc ? 2u : 8u;
        uint32_t emitted = 0u;
        for (uint32_t f = 0u; f < total_frames; ++f) {
            const uint8_t *avcc_ptr = is_hevc
                ? ((f == 0u) ? kZizhanVpuHevcAu0Hvcc : kZizhanVpuHevcAu1Hvcc)
                : kZizhanVpuH264MultiVecs[f].avcc;
            const size_t avcc_len = is_hevc
                ? ((f == 0u) ? sizeof(kZizhanVpuHevcAu0Hvcc) : sizeof(kZizhanVpuHevcAu1Hvcc))
                : kZizhanVpuH264MultiVecs[f].avcc_bytes;

            uint8_t sbuf_raw[512];
            ZizhanVtPvSampleBuf sb;
            const size_t sb_len = build_mock_sbuf(
                sbuf_raw, avcc_ptr, avcc_len, 1, (int64_t)(f * 1000u), 60000, 1u);
            assert(zizhan_vtpv_parse_sbuf(sbuf_raw, sb_len, &sb) == ZIZHAN_VTPV_ERR_OK);

            ZizhanVpuDecodeArgs dargs;
            memset(&dargs, 0, sizeof(dargs));
            dargs.session_id = is_hevc ? 22u : 11u;
            dargs.flags = ZIZHAN_VPU_DEC_FLAG_ASYNC;
            dargs.bitstream_bytes = (uint32_t)sb.sample_bytes;
            dargs.frame_id = 100ULL + f;
            dargs.pts_us = sb.pts_us;

            ZizhanVpuDecodeOut dout;
            const int drc = zizhan_vpu_multi_decode_frame(
                ms, &dargs, sb.sample_ptr, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
                &io, ly, fw->in_ring, fw->dec_mem, NULL, 0u, &dout);
            assert(drc == ZIZHAN_VPU_STATUS_OK || drc == ZIZHAN_VPU_STATUS_NEED_MORE);

            if ((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u) {
                assert((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u);
                const uint32_t sid = (uint32_t)dout.reserved[0];
                const MockZcSurface *msurf = NULL;
                for (uint32_t k = 0u; k < 6u; ++k) {
                    if (surfs[k].sid == sid) {
                        msurf = &surfs[k];
                        break;
                    }
                }
                assert(msurf != NULL);
                const uint32_t idx = (uint32_t)(dout.out_frame_id - 100ULL);
                const uint8_t wy = is_hevc ? ((idx == 0u) ? 82u : 145u) : kZizhanVpuH264MultiVecs[idx].exp_y;
                const uint8_t wu = is_hevc ? ((idx == 0u) ? 104u : 90u) : kZizhanVpuH264MultiVecs[idx].exp_u;
                const uint8_t wv = is_hevc ? ((idx == 0u) ? 152u : 160u) : kZizhanVpuH264MultiVecs[idx].exp_v;
                assert(msurf->pixels[0] == wy);
                assert(msurf->pixels[16384] == wu && msurf->pixels[16385] == wv);
                emitted++;

                /* Replenish zero-copy pool with recycled/next free surface (never double-binding in-flight DMA!) */
                uint32_t bslot = 0u;
                if (next_surf >= 6u) {
                    const uint32_t busy_idx = emitted % 6u;
                    assert(zizhan_vpu_multi_bind_zc_slot(
                               ms, &io, ly, fw->dec_mem,
                               surfs[busy_idx].iova, surfs[busy_idx].bytes, surfs[busy_idx].sid, &bslot) ==
                           ZIZHAN_VPU_STATUS_ERR_BUSY);
                }
                const uint32_t pick = (next_surf < 6u) ? next_surf++ : ((emitted - 3u) % 6u);
                assert(zizhan_vpu_multi_bind_zc_slot(
                           ms, &io, ly, fw->dec_mem,
                           surfs[pick].iova, surfs[pick].bytes, surfs[pick].sid, &bslot) ==
                       ZIZHAN_VPU_STATUS_OK);
            }
        }

        /* Drain remaining frames via 'dfin' incremental zizhan_vpu_multi_drain_step */
        for (uint32_t step = 0u; step < 8u; ++step) {
            ZizhanVpuDecodeOut dout;
            int done = 0;
            assert(zizhan_vpu_multi_drain_step(
                       ms, &io, ly, fw->dec_mem, NULL, 0u, 250u, &dout, &done) == ZIZHAN_VPU_STATUS_OK);
            if ((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u) {
                assert((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u);
                const uint32_t sid = (uint32_t)dout.reserved[0];
                const MockZcSurface *msurf = NULL;
                for (uint32_t k = 0u; k < 6u; ++k) {
                    if (surfs[k].sid == sid) {
                        msurf = &surfs[k];
                        break;
                    }
                }
                assert(msurf != NULL);
                const uint32_t idx = (uint32_t)(dout.out_frame_id - 100ULL);
                const uint8_t wy = is_hevc ? ((idx == 0u) ? 82u : 145u) : kZizhanVpuH264MultiVecs[idx].exp_y;
                const uint8_t wu = is_hevc ? ((idx == 0u) ? 104u : 90u) : kZizhanVpuH264MultiVecs[idx].exp_u;
                const uint8_t wv = is_hevc ? ((idx == 0u) ? 152u : 160u) : kZizhanVpuH264MultiVecs[idx].exp_v;
                assert(msurf->pixels[0] == wy);
                assert(msurf->pixels[16384] == wu && msurf->pixels[16385] == wv);
                emitted++;
            }
            if (done) {
                break;
            }
        }
        assert(emitted == total_frames);
        assert(fw->drain_cmd_count == 1u);
        assert(fw->resume_cmd_count == 1u); /* Strictly FirstIpsc; 0 illegal DRAIN RESUME! */
        if (is_hevc) {
            assert(fw->hfi_codec == ZIZHAN_HFI_CODEC_DECODE_HEVC);
            assert(fw->tier_seen_bs == 1u && fw->tier_seen_raw == 1u);
        }

        /* Verify MiniIOSurface references stay held UNTIL session STOP/CLOSE + SMMU unmap! */
        for (uint32_t s = 0u; s < 6u; ++s) {
            assert(surfs[s].holders == 1);
        }
        assert(zizhan_vpu_multi_close(ms, &io, ly) == ZIZHAN_VPU_STATUS_OK);

        lower.ranges = surf_ranges;
        lower.count = 6u;
        assert(ArmSmmu4KLiveUpdateContextBatch(
                   &sio, 71u, &cc, &lower, NULL, 0u, &vis, surf_ranges, 6u, 0u, 256u, &lres) == ArmSmmu4KSuccess);
        assert(lres.translation_removed == 1u && lres.must_retain_resources == 0u);
        for (uint32_t s = 0u; s < 6u; ++s) {
            /* Verify minisurf_shared [0..4096) and CVPlanarPixelBufferInfo header at kpixels+0 stayed intact! */
            for (size_t b = 0u; b < 4096u; ++b) {
                assert(surf_mem_raw[s][b] == 0x5au);
            }
            assert(memcmp(surf_mem_raw[s] + 4096u, kCvBiPlanarHdr128, sizeof(kCvBiPlanarHdr128)) == 0);
            for (size_t b = sizeof(kCvBiPlanarHdr128); b < 4096u; ++b) {
                assert(surf_mem_raw[s][4096u + b] == 0xccu);
            }
            surfs[s].smmu_mapped = 0;
            surfs[s].holders--;
            assert(surfs[s].holders == 0);
            free(surf_mem_raw[s]);
        }

        free(fw->uc_mem);
        free(fw->in_ring);
        free(fw->dec_mem);
        free(scratch);
        free(fw);
        free(ms);
        free(ly);
    }

    /* 7. Abnormal clientClose + 1500 ms Step 10 autosuspend + SMMU unmap failure quarantine */
    {
        ZizhanVpuPmState pm;
        zizhan_vpu_pm_init(&pm, ZIZHAN_VPU_IDLE_OFF_TIMEOUT_MS);
        assert(pm.powered == 0 && pm.active_sessions == 0u);
        assert(zizhan_vpu_pm_acquire(&pm, 10000ULL) == ZIZHAN_VPU_PM_ACT_POWER_ON);
        assert(pm.powered == 1 && pm.active_sessions == 1u);
        assert(zizhan_autosleep_due_vpu(1, 0, 0, 0, 0, 1 /* vpu busy */, 0, 5u, 4u) == 0);

        /* Client crashes (clientClose) at t=12000 ms -> 1500 ms idle timer armed */
        assert(zizhan_vpu_pm_release(&pm, 12000ULL) == ZIZHAN_VPU_PM_ACT_NONE);
        assert(pm.active_sessions == 0u && pm.idle_timer_armed == 1 && pm.idle_deadline_ms == 13500ULL);
        assert(zizhan_vpu_pm_poll_idle(&pm, 13499ULL) == ZIZHAN_VPU_PM_ACT_NONE);
        assert(zizhan_vpu_pm_poll_idle(&pm, 13500ULL) == ZIZHAN_VPU_PM_ACT_POWER_OFF);
        assert(pm.powered == 0 && pm.autosuspend_count == 1u);
        assert(zizhan_autosleep_due_vpu(1, 0, 0, 0, 0, 0 /* vpu off */, 0, 5u, 4u) == 1);

        /* Inject SMMU TLB sync failure during zero-copy surface unmap -> MUST quarantine surface hold! */
        ArmSmmu4KRange zc_r = {0x30000000ULL, 0xa9000000ULL, 24576u, ArmSmmu4KRead | ArmSmmu4KWrite, 1u, 2u};
        ArmSmmu4KLiveRegion lower = {&arena, &lstate, NULL, 0u};
        ArmSmmu4KLiveResult lres;
        assert(ArmSmmu4KLiveMapContextBatchExclusive(
                   &sio, 71u, &cc, &lower, NULL, 0u, &vis, &zc_r, 1u, 256u, &lres) == ArmSmmu4KSuccess);
        int surf_holders = 1;
        smmu->fail_tlb_sync = 1;
        lower.ranges = &zc_r;
        lower.count = 1u;
        const ArmSmmu4KStatus ust = ArmSmmu4KLiveUpdateContextBatch(
            &sio, 71u, &cc, &lower, NULL, 0u, &vis, &zc_r, 1u, 0u, 8u, &lres);
        assert(ust != ArmSmmu4KSuccess && lstate.poisoned == 1u && lres.must_retain_resources == 1u);
        if (ust == ArmSmmu4KSuccess && lres.must_retain_resources == 0u && lstate.poisoned == 0u) {
            surf_holders--;
        }
        /* Surface MUST remain held forever under quarantine to prevent UAF DMA overwrite! */
        assert(surf_holders == 1);
    }

    free(smmu->table_mem);
    free(smmu);
}

/* =========================================================================
 * 8. [P0-4] Zero-Copy Mid-Stream Bounce Fallback & [P1-3] WillSleep Recovery
 * ========================================================================= */

static void test_zc_midstream_fallback_and_sleep_recovery(void) {
    /* Part A ([P0-4]): ZC runs N frames -> >16 surfaces / DynamicIpsc resolution growth ->
     * switches safely to bounce-copy without touching in-flight DMA surfaces or starving PORT_RAW! */
    {
        ZizhanVpuMultiLayout *ly = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly));
        ZizhanVpuMultiSession *ms = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms));
        VtMockIris2 *fw = (VtMockIris2 *)calloc(1u, sizeof(*fw));
        uint8_t *scratch = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u);
        uint8_t *shared_raw = (uint8_t *)calloc(1u, ZIZHAN_VPU_SHARED_RAW_BYTES);
        assert(ly && ms && fw && scratch && shared_raw);

        /* Reserve up to 256x256 so 128x128 -> 256x256 DynamicIpsc growth fits internal buffers */
        assert(zizhan_vpu_multi_layout_init_codec(ly, 0u, ZIZHAN_VPU_CODEC_H264, 256u, 256u, 8u) == 0);
        fw->uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
        fw->in_ring = (uint8_t *)calloc(1u, ly->input_backing_bytes);
        fw->dec_mem = (uint8_t *)calloc(1u, ly->decode_backing_bytes);
        assert(fw->uc_mem && fw->in_ring && fw->dec_mem);

        MockZcSurface surfs[4];
        memset(surfs, 0, sizeof(surfs));
        uint32_t zc_iova = ly->iova_end + ZIZHAN_VPU_DEC_GUARD_BYTES;
        for (uint32_t s = 0u; s < 4u; ++s) {
            surfs[s].sid = 800u + s;
            surfs[s].bytes = 24576u; /* 128x128 NV12 (intentionally < 256x256 98304B!) */
            surfs[s].iova = zc_iova;
            surfs[s].pixels = (uint8_t *)calloc(1u, surfs[s].bytes);
            assert(surfs[s].pixels != NULL);
            surfs[s].holders = 1;
            surfs[s].smmu_mapped = 1;
            memset(surfs[s].uuid, (int)(0x60u + s), 16u);
            zc_iova += surfs[s].bytes + ZIZHAN_VPU_DEC_GUARD_BYTES;
        }

        fw->ly = ly;
        fw->surfaces = surfs;
        fw->surface_count = 4u;
        fw->fw_hdr_id = 1u;
        fw->fw_pkt_id = 1u;
        fw->cur_w = 128u;
        fw->cur_h = 128u;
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
        io.vidc_io.read32 = vt_vidc_r32;
        io.vidc_io.write32 = vt_vidc_w32;
        io.vidc_io.delay_us = vt_vidc_delay;
        io.poll_pause_us = vt_vidc_delay;
        io.clean_poc = vt_clean_poc;
        io.clean_ctx = fw;
        io.cmd_poll_limit = 16u;
        io.ipsc_poll_limit = 16u;
        io.frame_poll_limit = 16u;

        assert(zizhan_vpu_multi_open(
                   ms, 33u, ZIZHAN_VPU_CODEC_H264, 128u, 128u,
                   ZIZHAN_VPU_OPEN_FLAG_ZERO_COPY_SURFACE, &io, ly) == ZIZHAN_VPU_STATUS_OK);
        ZizhanVpuConfigArgs *cfg = (ZizhanVpuConfigArgs *)calloc(1u, sizeof(*cfg));
        assert(cfg != NULL);
        cfg->abi_version = ZIZHAN_VPU_ABI_VERSION;
        cfg->session_id = 33u;
        cfg->nal_format = ZIZHAN_VPU_NAL_FMT_AVCC;
        cfg->output_order = ZIZHAN_VPU_ORDER_DISPLAY;
        cfg->pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
        cfg->width = 128u;
        cfg->height = 128u;
        cfg->extradata_bytes = sizeof(kZizhanVpuSampleAvcC);
        memcpy(cfg->extradata, kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC));
        assert(zizhan_vpu_multi_configure(ms, cfg, &io, ly, fw->dec_mem, NULL) == ZIZHAN_VPU_STATUS_OK);
        free(cfg);

        ZizhanVtHeldPool held;
        memset(&held, 0, sizeof(held));
        for (uint32_t s = 0u; s < 4u; ++s) {
            uint32_t bslot = 0u;
            assert(zizhan_vpu_multi_bind_zc_slot(
                       ms, &io, ly, fw->dec_mem,
                       surfs[s].iova, surfs[s].bytes, surfs[s].sid, &bslot) == ZIZHAN_VPU_STATUS_OK);
            assert(zizhan_vtpv_held_record(&held, surfs[s].sid, surfs[s].uuid, 1) == 0);
        }

        /* Run 3 frames in ZC mode: 2 ZC frames emit, leaving 2 ZC surfaces STILL IN-FLIGHT in DMA! */
        uint32_t zc_emitted = 0u;
        for (uint32_t f = 0u; f < 3u; ++f) {
            const ZizhanVpuTestFrameVec *tv = &kZizhanVpuH264MultiVecs[f];
            ZizhanVpuDecodeArgs dargs;
            ZizhanVpuDecodeOut dout;
            memset(&dargs, 0, sizeof(dargs));
            dargs.session_id = 33u;
            dargs.flags = ZIZHAN_VPU_DEC_FLAG_ASYNC;
            dargs.bitstream_bytes = tv->avcc_bytes;
            dargs.frame_id = 300ULL + f;
            dargs.pts_us = (int64_t)f * 1000LL;
            const int rc = zizhan_vpu_multi_decode_frame(
                ms, &dargs, tv->avcc, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
                &io, ly, fw->in_ring, fw->dec_mem, shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES, &dout);
            assert(rc == ZIZHAN_VPU_STATUS_OK || rc == ZIZHAN_VPU_STATUS_NEED_MORE);
            if ((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u) {
                uint8_t popped_u[16];
                assert((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u);
                assert(zizhan_vtpv_held_pop_hw_sid(&held, (uint32_t)dout.reserved[0], popped_u) == 1);
                zc_emitted++;
            }
        }
        assert(zc_emitted == 2u);
        assert(zizhan_vtpv_held_count_hw(&held) == 2u); /* 2 ZC surfaces still active in Iris2 DMA! */

        /* Simulate >16 cached surfaces mid-stream: surface #17 (sid=999) staged with bound_to_hw=0!
         * Verify pop_unbound NEVER touches the 2 in-flight bound_to_hw=1 surfaces, and
         * zizhan_vpu_multi_disable_zero_copy immediately replenishes all 6 free internal RAW slots! */
        uint32_t try_sid = 0u;
        uint8_t try_uuid[16];
        assert(zizhan_vtpv_held_pop_unbound(&held, &try_sid, try_uuid) == 0);
        uint8_t surf17_uuid[16];
        memset(surf17_uuid, 0xeeu, 16u);
        assert(zizhan_vtpv_held_record(&held, 999u, surf17_uuid, 0) == 0);
        assert(zizhan_vpu_multi_disable_zero_copy(ms, &io, ly, fw->dec_mem) == ZIZHAN_VPU_STATUS_OK);
        assert(ms->zero_copy_mode == 0);
        assert(fw->free_raw_count == ly->raw_slot_cap); /* 2 in-flight ZC + 6 newly queued internal = 8! */

        assert(zizhan_vtpv_held_pop_unbound(&held, &try_sid, try_uuid) == 1);
        assert(try_sid == 999u && memcmp(try_uuid, surf17_uuid, 16u) == 0);
        assert(zizhan_vtpv_held_count_hw(&held) == 2u); /* In-flight ZC surfaces untouched! */

        /* Feed 16 more frames across fallback (retiring the 2 in-flight ZC frames + 15 bounce frames
         * + mid-stream DynamicIpsc 128x128 -> 256x256 on frame 11) with ZERO PORT_RAW starvation! */
        fw->inject_dynamic_ipsc_at = 11;
        uint32_t bounce_emitted = 0u;
        for (uint32_t f = 3u; f < 19u; ++f) {
            const ZizhanVpuTestFrameVec *tv = &kZizhanVpuH264MultiVecs[f % 8u];
            ZizhanVpuDecodeArgs dargs;
            ZizhanVpuDecodeOut dout;
            memset(&dargs, 0, sizeof(dargs));
            dargs.session_id = 33u;
            dargs.flags = ZIZHAN_VPU_DEC_FLAG_ASYNC;
            dargs.bitstream_bytes = tv->avcc_bytes;
            dargs.frame_id = 300ULL + f;
            dargs.pts_us = (int64_t)f * 1000LL;
            const int rc = zizhan_vpu_multi_decode_frame(
                ms, &dargs, tv->avcc, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
                &io, ly, fw->in_ring, fw->dec_mem, shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES, &dout);
            assert(rc == ZIZHAN_VPU_STATUS_OK || rc == ZIZHAN_VPU_STATUS_NEED_MORE);
            if ((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u) {
                if ((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u) {
                    uint8_t popped_u[16];
                    assert(zizhan_vtpv_held_pop_hw_sid(&held, (uint32_t)dout.reserved[0], popped_u) == 1);
                    zc_emitted++;
                } else {
                    assert((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_SHARED_RAW) != 0u);
                    bounce_emitted++;
                }
            }
        }
        for (uint32_t step = 0u; step < 8u; ++step) {
            ZizhanVpuDecodeOut dout;
            int done = 0;
            assert(zizhan_vpu_multi_drain_step(
                       ms, &io, ly, fw->dec_mem, shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES,
                       250u, &dout, &done) == ZIZHAN_VPU_STATUS_OK);
            if ((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u) {
                bounce_emitted++;
            }
            if (done) {
                break;
            }
        }
        assert(zc_emitted == 4u && bounce_emitted == 15u);
        assert(zizhan_vtpv_held_count(&held) == 0u);
        assert(zizhan_vpu_multi_close(ms, &io, ly) == ZIZHAN_VPU_STATUS_OK);

        for (uint32_t s = 0u; s < 4u; ++s) {
            free(surfs[s].pixels);
        }
        free(shared_raw);
        free(scratch);
        free(fw->uc_mem);
        free(fw->in_ring);
        free(fw->dec_mem);
        free(fw);
        free(ms);
        free(ly);
    }

    /* Part B ([P1-3]): WillSleep preemption -> Dfub surface return -> P-frame drop -> IDR reopen */
    {
        ZizhanVpuNalState h264_probe;
        ZizhanVpuNalState hevc_probe;
        assert(zizhan_vpu_nal_configure(
                   &h264_probe, ZIZHAN_VPU_CODEC_H264, ZIZHAN_VPU_NAL_FMT_AVCC,
                   kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC)) == ZIZHAN_VPU_STATUS_OK);
        assert(zizhan_vpu_nal_configure(
                   &hevc_probe, ZIZHAN_VPU_CODEC_HEVC, ZIZHAN_VPU_NAL_FMT_HVCC,
                   kZizhanVpuSampleHvcC, sizeof(kZizhanVpuSampleHvcC)) == ZIZHAN_VPU_STATUS_OK);

        /* Verify sync detection without mutating sent_params (i=0 and i=4 are IDR; others P) */
        for (uint32_t i = 0u; i < 8u; ++i) {
            assert(zizhan_vpu_nal_is_sync_au(
                       &h264_probe, kZizhanVpuH264MultiVecs[i].avcc, kZizhanVpuH264MultiVecs[i].avcc_bytes) ==
                   kZizhanVpuH264MultiVecs[i].is_idr);
        }
        assert(h264_probe.sent_params == 0);
        assert(zizhan_vpu_nal_is_sync_au(&hevc_probe, kZizhanVpuHevcAu0Hvcc, sizeof(kZizhanVpuHevcAu0Hvcc)) == 1);
        assert(zizhan_vpu_nal_is_sync_au(&hevc_probe, kZizhanVpuHevcAu1Hvcc, sizeof(kZizhanVpuHevcAu1Hvcc)) == 0);

        /* Simulate held pool at WillSleep: all 4 surfaces returned via Dfub; post-wake P-frames
         * emit Demt(INFO_FRAME_DROPPED, err=0); next IDR triggers transparent session reopen! */
        ZizhanVtHeldPool held;
        memset(&held, 0, sizeof(held));
        const uint8_t sess_u[16] = {9u};
        for (uint32_t i = 0u; i < 4u; ++i) {
            uint8_t su[16];
            memset(su, (int)(0x70u + i), 16u);
            assert(zizhan_vtpv_held_record(&held, 600u + i, su, 1) == 0);
        }
        uint8_t packed[ZIZHAN_VTPV_MAX_HELD_SURFACES * 16u];
        uint8_t wire[512];
        const uint32_t ret_cnt = zizhan_vtpv_held_drain_all(&held, packed);
        assert(ret_cnt == 4u && zizhan_vtpv_held_count(&held) == 0u);
        const size_t dfub_sz = zizhan_vtpv_build_dfub(wire, sizeof(wire), sess_u, packed, ret_cnt);
        ZizhanVtPvMessage parsed;
        assert(dfub_sz > 0u && zizhan_vtpv_parse_message(wire, dfub_sz, &parsed) == 0);
        assert(parsed.kind == ZIZHAN_VTPV_MSG_DFUB && parsed.params[0].len == 64u);

        /* Post-wake non-IDR frame -> clean Demt(INFO_FRAME_DROPPED, err=0) with no surface UUID */
        const size_t demt_sz = zizhan_vtpv_build_demt(
            wire, sizeof(wire), sess_u, 11ULL, 42LL, 0,
            ZIZHAN_VTPV_INFO_ASYNCHRONOUS | ZIZHAN_VTPV_INFO_FRAME_DROPPED, NULL);
        assert(demt_sz > 0u && zizhan_vtpv_parse_message(wire, demt_sz, &parsed) == 0);
        int32_t derr = -1;
        uint32_t dinf = 0u;
        assert(zizhan_vtpv_get_s32(&parsed, ZIZHAN_VTPV_KEY_ERR, &derr) == 0 && derr == 0);
        assert(zizhan_vtpv_get_u32(&parsed, ZIZHAN_VTPV_KEY_INF, &dinf) == 0);
        assert((dinf & ZIZHAN_VTPV_INFO_FRAME_DROPPED) != 0u);
        assert(zizhan_vtpv_find_param(&parsed, ZIZHAN_VTPV_KEY_UUI) == NULL);
    }

    /* Part C ([P0-R2-1] & [P1-R2-1]):
     *   (1) Zero-copy DECODE_ORDER with 0 in-flight frames & raw_slot_in_fw all 0: two consecutive
     *       'dfin' calls complete with 0-timeout and 0 HFI_CMD_DRAIN sent, followed by dfrm -> dfin;
     *   (2) In-flight 'dfin' converges via drain_acked (no DRAIN_LAST), supports dfin -> dfrm -> dfin
     *       with 0 illegal HFI_CMD_RESUME, and replenishes PORT_RAW via unbound held / disable_zc! */
    {
        ZizhanVpuMultiLayout *ly = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly));
        ZizhanVpuMultiSession *ms = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms));
        VtMockIris2 *fw = (VtMockIris2 *)calloc(1u, sizeof(*fw));
        uint8_t *scratch = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u);
        uint8_t *shared_raw = (uint8_t *)calloc(1u, ZIZHAN_VPU_SHARED_RAW_BYTES);
        assert(ly && ms && fw && scratch && shared_raw);

        assert(zizhan_vpu_multi_layout_init_codec(ly, 0u, ZIZHAN_VPU_CODEC_H264, 128u, 128u, 8u) == 0);
        fw->uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
        fw->in_ring = (uint8_t *)calloc(1u, ly->input_backing_bytes);
        fw->dec_mem = (uint8_t *)calloc(1u, ly->decode_backing_bytes);
        assert(fw->uc_mem && fw->in_ring && fw->dec_mem);

        MockZcSurface surfs[4];
        memset(surfs, 0, sizeof(surfs));
        uint32_t zc_iova = ly->iova_end + ZIZHAN_VPU_DEC_GUARD_BYTES;
        for (uint32_t s = 0u; s < 4u; ++s) {
            surfs[s].sid = 920u + s;
            surfs[s].bytes = 24576u;
            surfs[s].iova = zc_iova;
            surfs[s].pixels = (uint8_t *)calloc(1u, surfs[s].bytes);
            assert(surfs[s].pixels != NULL);
            surfs[s].holders = 1;
            surfs[s].smmu_mapped = 1;
            memset(surfs[s].uuid, (int)(0x90u + s), 16u);
            zc_iova += surfs[s].bytes + ZIZHAN_VPU_DEC_GUARD_BYTES;
        }

        fw->ly = ly;
        fw->surfaces = surfs;
        fw->surface_count = 4u;
        fw->fw_hdr_id = 1u;
        fw->fw_pkt_id = 1u;
        fw->cur_w = 128u;
        fw->cur_h = 128u;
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
        io.vidc_io.read32 = vt_vidc_r32;
        io.vidc_io.write32 = vt_vidc_w32;
        io.vidc_io.delay_us = vt_vidc_delay;
        io.poll_pause_us = vt_vidc_delay;
        io.clean_poc = vt_clean_poc;
        io.clean_ctx = fw;
        io.cmd_poll_limit = 16u;
        io.ipsc_poll_limit = 16u;
        io.frame_poll_limit = 16u;

        assert(zizhan_vpu_multi_open(
                   ms, 55u, ZIZHAN_VPU_CODEC_H264, 128u, 128u,
                   ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER | ZIZHAN_VPU_OPEN_FLAG_ZERO_COPY_SURFACE,
                   &io, ly) == ZIZHAN_VPU_STATUS_OK);
        ZizhanVpuConfigArgs *cfg = (ZizhanVpuConfigArgs *)calloc(1u, sizeof(*cfg));
        assert(cfg != NULL);
        cfg->abi_version = ZIZHAN_VPU_ABI_VERSION;
        cfg->session_id = 55u;
        cfg->nal_format = ZIZHAN_VPU_NAL_FMT_AVCC;
        cfg->output_order = ZIZHAN_VPU_ORDER_DECODE;
        cfg->pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
        cfg->width = 128u;
        cfg->height = 128u;
        cfg->extradata_bytes = sizeof(kZizhanVpuSampleAvcC);
        memcpy(cfg->extradata, kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC));
        assert(zizhan_vpu_multi_configure(ms, cfg, &io, ly, fw->dec_mem, NULL) == ZIZHAN_VPU_STATUS_OK);
        free(cfg);
        assert(fw->decode_order == 1);

        /* (1) Bind exactly 1 ZC surface per dfrm -> raw_slot_in_fw[0..7] is ALL ZERO when dfin runs! */
        for (uint32_t f = 0u; f < 4u; ++f) {
            uint32_t bslot = 0u;
            assert(zizhan_vpu_multi_bind_zc_slot(
                       ms, &io, ly, fw->dec_mem,
                       surfs[f].iova, surfs[f].bytes, surfs[f].sid, &bslot) == ZIZHAN_VPU_STATUS_OK);
            const ZizhanVpuTestFrameVec *tv = &kZizhanVpuH264MultiVecs[f];
            ZizhanVpuDecodeArgs dargs;
            ZizhanVpuDecodeOut dout;
            memset(&dargs, 0, sizeof(dargs));
            dargs.session_id = 55u;
            dargs.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
            dargs.bitstream_bytes = tv->avcc_bytes;
            dargs.frame_id = 700ULL + f;
            dargs.pts_us = (int64_t)f * 16666LL;
            assert(zizhan_vpu_multi_decode_frame(
                       ms, &dargs, tv->avcc, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
                       &io, ly, fw->in_ring, fw->dec_mem, NULL, 0u, &dout) == ZIZHAN_VPU_STATUS_OK);
            assert((dout.out_flags & (ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT | ZIZHAN_VPU_OUT_FLAG_ZERO_COPY)) ==
                   (ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT | ZIZHAN_VPU_OUT_FLAG_ZERO_COPY));
        }
        for (uint32_t i = 0u; i < ly->raw_slot_cap; ++i) {
            assert(ms->raw_slot_in_fw[i] == 0u);
        }
        assert(zizhan_vpu_multi_drain_already_idle(ms) == 1);

        /* Two consecutive 'dfin' calls with 0 in-flight frames: 0-timeout, 0 HFI_CMD_DRAIN! */
        const uint32_t delays_before = fw->delay_calls;
        for (uint32_t k = 0u; k < 2u; ++k) {
            ZizhanVpuDecodeOut dout;
            int done = 0;
            assert(zizhan_vpu_multi_drain_step(
                       ms, &io, ly, fw->dec_mem, NULL, 0u, 250u, &dout, &done) == ZIZHAN_VPU_STATUS_OK);
            assert(done == 1);
            assert((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) == 0u);
            assert(ms->drain_inflight == 0 && ms->drain_completed == 1);
        }
        assert(fw->drain_cmd_count == 0u);
        assert(fw->delay_calls == delays_before);
        assert(fw->resume_cmd_count == 1u);

        /* (2) In-flight 'dfin' -> 'dfrm' -> 'dfin' via drain_acked + PORT_RAW replenishment! */
        fw->decode_order = 0;
        ms->output_order = ZIZHAN_VPU_ORDER_DISPLAY;
        ZizhanVtHeldPool held;
        memset(&held, 0, sizeof(held));
        assert(zizhan_vtpv_held_record(&held, surfs[0].sid, surfs[0].uuid, 0 /* unbound */) == 0);

        /* Feed 1 frame with 0 PORT_RAW buffers initially -> held in firmware reorder queue */
        {
            const ZizhanVpuTestFrameVec *tv = &kZizhanVpuH264MultiVecs[4];
            ZizhanVpuDecodeArgs dargs;
            ZizhanVpuDecodeOut dout;
            memset(&dargs, 0, sizeof(dargs));
            dargs.session_id = 55u;
            dargs.flags = ZIZHAN_VPU_DEC_FLAG_ASYNC;
            dargs.bitstream_bytes = tv->avcc_bytes;
            dargs.frame_id = 710ULL;
            dargs.pts_us = 99000LL;
            assert(zizhan_vpu_multi_decode_frame(
                       ms, &dargs, tv->avcc, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
                       &io, ly, fw->in_ring, fw->dec_mem, NULL, 0u, &dout) == ZIZHAN_VPU_STATUS_NEED_MORE);
        }
        assert(zizhan_vpu_multi_drain_already_idle(ms) == 0);

        /* Bind unbound held surface before drain_step (matching bindOneHeldSurfaceToVpu) */
        {
            uint32_t ub_sid = 0u;
            uint8_t ub_uuid[16];
            uint32_t bslot = 0u;
            assert(zizhan_vtpv_held_pop_unbound(&held, &ub_sid, ub_uuid) == 1);
            assert(zizhan_vpu_multi_bind_zc_slot(
                       ms, &io, ly, fw->dec_mem,
                       surfs[0].iova, surfs[0].bytes, ub_sid, &bslot) == ZIZHAN_VPU_STATUS_OK);
            assert(zizhan_vtpv_held_record(&held, ub_sid, ub_uuid, 1) == 0);

            ZizhanVpuDecodeOut dout;
            int done = 0;
            assert(zizhan_vpu_multi_drain_step(
                       ms, &io, ly, fw->dec_mem, NULL, 0u, 250u, &dout, &done) == ZIZHAN_VPU_STATUS_OK);
            assert(done == 1);
            assert((dout.out_flags & (ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT | ZIZHAN_VPU_OUT_FLAG_ZERO_COPY)) ==
                   (ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT | ZIZHAN_VPU_OUT_FLAG_ZERO_COPY));
            assert(dout.out_frame_id == 710ULL);
            assert(zizhan_vtpv_held_pop_hw_sid(&held, (uint32_t)dout.reserved[0], ub_uuid) == 1);
            assert(ms->drain_completed == 1 && ms->drain_inflight == 0);
            assert(ms->hfi.drain_acked == 1 && ms->hfi.drain_last_seen == 0);
            assert(fw->drain_cmd_count == 1u && fw->resume_cmd_count == 1u);
        }

        /* Now feed another dfrm after dfin with NO unbound held surface -> fallback to internal RAW! */
        {
            const ZizhanVpuTestFrameVec *tv = &kZizhanVpuH264MultiVecs[5];
            ZizhanVpuDecodeArgs dargs;
            ZizhanVpuDecodeOut dout;
            memset(&dargs, 0, sizeof(dargs));
            dargs.session_id = 55u;
            dargs.flags = ZIZHAN_VPU_DEC_FLAG_ASYNC;
            dargs.bitstream_bytes = tv->avcc_bytes;
            dargs.frame_id = 711ULL;
            dargs.pts_us = 115000LL;
            assert(zizhan_vpu_multi_decode_frame(
                       ms, &dargs, tv->avcc, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
                       &io, ly, fw->in_ring, fw->dec_mem, shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES,
                       &dout) == ZIZHAN_VPU_STATUS_NEED_MORE);
            assert(ms->drain_completed == 0);

            /* No unbound held surface -> disable_zero_copy replenishes internal PORT_RAW slots! */
            assert(zizhan_vpu_multi_disable_zero_copy(ms, &io, ly, fw->dec_mem) == ZIZHAN_VPU_STATUS_OK);
            int done = 0;
            assert(zizhan_vpu_multi_drain_step(
                       ms, &io, ly, fw->dec_mem, shared_raw, ZIZHAN_VPU_SHARED_RAW_BYTES,
                       250u, &dout, &done) == ZIZHAN_VPU_STATUS_OK);
            assert(done == 1);
            assert((dout.out_flags & (ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT | ZIZHAN_VPU_OUT_FLAG_SHARED_RAW)) ==
                   (ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT | ZIZHAN_VPU_OUT_FLAG_SHARED_RAW));
            assert(dout.out_frame_id == 711ULL);
            assert(ms->drain_completed == 1 && ms->drain_inflight == 0);
            assert(fw->drain_cmd_count == 2u && fw->resume_cmd_count == 1u);
        }

        assert(zizhan_vpu_multi_close(ms, &io, ly) == ZIZHAN_VPU_STATUS_OK);
        for (uint32_t s = 0u; s < 4u; ++s) {
            free(surfs[s].pixels);
        }
        free(shared_raw);
        free(scratch);
        free(fw->uc_mem);
        free(fw->in_ring);
        free(fw->dec_mem);
        free(fw);
        free(ms);
        free(ly);
    }
}

/* =========================================================================
 * 9. [VPU-03b-2 r2 Fix] Non-IOSurface 'Dbuf' Dfub Return & Fail-Safe Demt/dfrm
 * ========================================================================= */

typedef struct {
    uint64_t next_req_id;
    int      stopping;
    int      dbuf_wait_rc;
    int32_t  dbuf_reply_err;
    uint32_t dbuf_reply_sid;
    uint8_t  dbuf_reply_uuid[ZIZHAN_VTPV_UUID_BYTES];
    int      bounce_rc;

    uint32_t out_count;
    uint8_t  out_pkts[16][512];
    size_t   out_lens[16];
} MockVtHostCtx;

static uint64_t mock_vt_alloc_req_id(void *ctx, int *out_stopping) {
    MockVtHostCtx *m = (MockVtHostCtx *)ctx;
    if (out_stopping) {
        *out_stopping = m->stopping;
    }
    return m->next_req_id++;
}

static int mock_vt_is_stopping(void *ctx) {
    MockVtHostCtx *m = (MockVtHostCtx *)ctx;
    return m->stopping;
}

static void mock_vt_record_pkt(MockVtHostCtx *m, const uint8_t *pkt, size_t pkt_len) {
    assert(m->out_count < 16u);
    assert(pkt_len <= sizeof(m->out_pkts[0]));
    memcpy(m->out_pkts[m->out_count], pkt, pkt_len);
    m->out_lens[m->out_count] = pkt_len;
    m->out_count++;
}

static void mock_vt_enqueue(void *ctx, const uint8_t *pkt, size_t pkt_len) {
    mock_vt_record_pkt((MockVtHostCtx *)ctx, pkt, pkt_len);
}

static int mock_vt_send_req_and_wait(void *ctx,
                                     uint64_t req_id,
                                     const uint8_t *pkt,
                                     size_t pkt_len,
                                     int32_t *out_err,
                                     uint32_t *out_sid,
                                     uint8_t out_uuid[ZIZHAN_VTPV_UUID_BYTES]) {
    MockVtHostCtx *m = (MockVtHostCtx *)ctx;
    (void)req_id;
    mock_vt_record_pkt(m, pkt, pkt_len);
    ZizhanVtPvMessage pm;
    assert(zizhan_vtpv_parse_message(pkt, pkt_len, &pm) == 0);
    if (pm.kind == ZIZHAN_VTPV_MSG_DBUF) {
        if (m->dbuf_wait_rc != 0) {
            return m->dbuf_wait_rc;
        }
        if (out_err) {
            *out_err = m->dbuf_reply_err;
        }
        if (out_sid) {
            *out_sid = m->dbuf_reply_sid;
        }
        if (out_uuid) {
            memcpy(out_uuid, m->dbuf_reply_uuid, ZIZHAN_VTPV_UUID_BYTES);
        }
    }
    return 0;
}

static int mock_vt_bounce(void *ctx, uint32_t dst_sid, const ZizhanVpuDecodeOut *dec) {
    MockVtHostCtx *m = (MockVtHostCtx *)ctx;
    assert(dst_sid != 0u && dec != NULL);
    return m->bounce_rc;
}

static void test_dbuf_non_iosurface_dfub_and_emit_error_replies(void) {
    const uint8_t sess_uuid[16] = {
        0x10u, 0x20u, 0x30u, 0x40u, 0x50u, 0x60u, 0x70u, 0x80u,
        0x90u, 0xa0u, 0xb0u, 0xc0u, 0xd0u, 0xe0u, 0xf0u, 0x01u
    };
    const uint8_t leaked_pb_uuid[16] = {
        0xdeu, 0xadu, 0xbeu, 0xefu, 0x11u, 0x22u, 0x33u, 0x44u,
        0x55u, 0x66u, 0x77u, 0x88u, 0x99u, 0xaau, 0xbbu, 0xccu
    };
    uint8_t scratch[2048];
    MockVtHostCtx m;
    ZizhanVtPvHostIo io;
    memset(&io, 0, sizeof(io));
    io.ctx = &m;
    io.alloc_host_req_id = mock_vt_alloc_req_id;
    io.is_stopping = mock_vt_is_stopping;
    io.enqueue_to_guest = mock_vt_enqueue;
    io.send_host_req_and_wait = mock_vt_send_req_and_wait;
    io.bounce_to_surface = mock_vt_bounce;

    /* 1. requestGuestSurface with gErr=0, sid=0 and non-zero UUID -> MUST emit 1 'Dfub' & fail */
    {
        memset(&m, 0, sizeof(m));
        m.next_req_id = 1ULL;
        m.dbuf_reply_err = 0;
        m.dbuf_reply_sid = 0u;
        memcpy(m.dbuf_reply_uuid, leaked_pb_uuid, 16u);
        uint32_t got_sid = 99u;
        uint8_t got_uuid[16];
        memset(got_uuid, 0xff, sizeof(got_uuid));
        assert(zizhan_vtpv_request_guest_surface(
                   &io, scratch, sizeof(scratch), sess_uuid, 7LL, &got_sid, got_uuid) == 0);
        assert(got_sid == 0u && zizhan_vtpv_uuid_is_zero(got_uuid) == 1);
        assert(m.out_count == 2u);

        ZizhanVtPvMessage p0;
        ZizhanVtPvMessage p1;
        assert(zizhan_vtpv_parse_message(m.out_pkts[0], m.out_lens[0], &p0) == 0);
        assert(p0.kind == ZIZHAN_VTPV_MSG_DBUF && p0.flags == ZIZHAN_VTPV_FLAG_HOST_REQUEST);
        assert(zizhan_vtpv_parse_message(m.out_pkts[1], m.out_lens[1], &p1) == 0);
        assert(p1.kind == ZIZHAN_VTPV_MSG_DFUB && p1.flags == ZIZHAN_VTPV_FLAG_NONE);
        assert(p1.param_count == 1u && p1.params[0].key == ZIZHAN_VTPV_KEY_UI_ARR);
        assert(p1.params[0].len == 16u && memcmp(p1.params[0].val, leaked_pb_uuid, 16u) == 0);

        /* Zero UUID or gErr != 0 must NOT emit bogus 'Dfub' */
        memset(&m, 0, sizeof(m));
        m.next_req_id = 10ULL;
        m.dbuf_reply_err = 0;
        m.dbuf_reply_sid = 0u;
        assert(zizhan_vtpv_request_guest_surface(
                   &io, scratch, sizeof(scratch), sess_uuid, 8LL, &got_sid, got_uuid) == 0);
        assert(m.out_count == 1u); /* Only 'Dbuf', 0 'Dfub' */
    }

    /* 2. Synchronous 'dfrm' where emitDecodedOutput hits Dbuf allocation failure (r2 even-frame repro):
     *    MUST emit 1 'Dbuf', 1 'Dfub', 1 'Demt(FRAME_DROPPED, err=-12904)' and 1 sync 'dfrm' HOST_REPLY! */
    {
        memset(&m, 0, sizeof(m));
        m.next_req_id = 50ULL;
        m.dbuf_reply_err = 0;
        m.dbuf_reply_sid = 0u;
        memcpy(m.dbuf_reply_uuid, leaked_pb_uuid, 16u);

        ZizhanVtHeldPool held;
        ZizhanVtPvFrameMeta fmeta[ZIZHAN_VTPV_FRAME_META_SLOTS];
        memset(&held, 0, sizeof(held));
        memset(fmeta, 0, sizeof(fmeta));
        zizhan_vtpv_frame_meta_record(fmeta, 1ULL, 0LL /* guest idx=0 */, 0u /* sync */, 0x201ULL, 1);

        ZizhanVpuDecodeOut dec;
        memset(&dec, 0, sizeof(dec));
        dec.out_flags = ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT | ZIZHAN_VPU_OUT_FLAG_SHARED_RAW;
        dec.out_frame_id = 1ULL;

        const int erc = zizhan_vtpv_emit_decoded_output(
            &io, &held, fmeta, scratch, sizeof(scratch), sess_uuid, &dec);
        assert(erc == ZIZHAN_VTPV_ERR_ALLOCATION_FAILED);
        assert(m.out_count == 4u);

        uint32_t cnt_dbuf = 0u;
        uint32_t cnt_dfub = 0u;
        uint32_t cnt_demt = 0u;
        uint32_t cnt_dfrm_rep = 0u;
        for (uint32_t i = 0u; i < m.out_count; ++i) {
            ZizhanVtPvMessage pm;
            assert(zizhan_vtpv_parse_message(m.out_pkts[i], m.out_lens[i], &pm) == 0);
            if (pm.kind == ZIZHAN_VTPV_MSG_DBUF) {
                cnt_dbuf++;
            } else if (pm.kind == ZIZHAN_VTPV_MSG_DFUB) {
                cnt_dfub++;
                assert(pm.params[0].len == 16u && memcmp(pm.params[0].val, leaked_pb_uuid, 16u) == 0);
            } else if (pm.kind == ZIZHAN_VTPV_MSG_DEMT) {
                cnt_demt++;
                int32_t derr = 0;
                uint32_t dinf = 0u;
                int64_t dfrm = -1LL;
                assert(pm.flags == ZIZHAN_VTPV_FLAG_HOST_REQUEST);
                assert(zizhan_vtpv_get_s64(&pm, ZIZHAN_VTPV_KEY_FRM, &dfrm) == 0 && dfrm == 0LL);
                assert(zizhan_vtpv_get_s32(&pm, ZIZHAN_VTPV_KEY_ERR, &derr) == 0 &&
                       derr == ZIZHAN_VTPV_ERR_ALLOCATION_FAILED);
                assert(zizhan_vtpv_get_u32(&pm, ZIZHAN_VTPV_KEY_INF, &dinf) == 0 &&
                       dinf == ZIZHAN_VTPV_INFO_FRAME_DROPPED);
                assert(zizhan_vtpv_find_param(&pm, ZIZHAN_VTPV_KEY_UUI) == NULL);
            } else if (pm.kind == ZIZHAN_VTPV_MSG_DFRM && pm.flags == ZIZHAN_VTPV_FLAG_REPLY) {
                cnt_dfrm_rep++;
                int32_t rerr = 0;
                uint32_t rinf = 0u;
                assert(pm.request_id == 0x201ULL);
                assert(zizhan_vtpv_get_s32(&pm, ZIZHAN_VTPV_KEY_ERR, &rerr) == 0 &&
                       rerr == ZIZHAN_VTPV_ERR_ALLOCATION_FAILED);
                assert(zizhan_vtpv_get_u32(&pm, ZIZHAN_VTPV_KEY_INF, &rinf) == 0 &&
                       rinf == ZIZHAN_VTPV_INFO_FRAME_DROPPED);
            }
        }
        assert(cnt_dbuf == 1u && cnt_dfub == 1u && cnt_demt == 1u && cnt_dfrm_rep == 1u);
    }

    /* 3. Asynchronous 'dfrm' where emitDecodedOutput fails (r2 odd-frame repro):
     *    Selector 3 already sent 'dfrm' HOST_REPLY (need_sync_reply=0), so worker MUST send
     *    1 'Demt(ASYNCHRONOUS | FRAME_DROPPED, err=-12904)' and 0 extra 'dfrm' HOST_REPLY! */
    {
        memset(&m, 0, sizeof(m));
        m.next_req_id = 60ULL;
        m.dbuf_wait_rc = -1; /* Dbuf timeout/failure */

        ZizhanVtHeldPool held;
        ZizhanVtPvFrameMeta fmeta[ZIZHAN_VTPV_FRAME_META_SLOTS];
        memset(&held, 0, sizeof(held));
        memset(fmeta, 0, sizeof(fmeta));
        zizhan_vtpv_frame_meta_record(
            fmeta, 2ULL, 1LL /* guest idx=1 */, ZIZHAN_VTPV_DEC_FLAG_ASYNC, 0x202ULL, 0);

        ZizhanVpuDecodeOut dec;
        memset(&dec, 0, sizeof(dec));
        dec.out_flags = ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT | ZIZHAN_VPU_OUT_FLAG_SHARED_RAW;
        dec.out_frame_id = 2ULL;

        const int erc = zizhan_vtpv_emit_decoded_output(
            &io, &held, fmeta, scratch, sizeof(scratch), sess_uuid, &dec);
        assert(erc == ZIZHAN_VTPV_ERR_ALLOCATION_FAILED);
        assert(m.out_count == 2u); /* 1 'Dbuf' + 1 'Demt', 0 duplicate 'dfrm' reply! */

        ZizhanVtPvMessage p_demt;
        assert(zizhan_vtpv_parse_message(m.out_pkts[1], m.out_lens[1], &p_demt) == 0);
        int32_t derr = 0;
        uint32_t dinf = 0u;
        assert(p_demt.kind == ZIZHAN_VTPV_MSG_DEMT);
        assert(zizhan_vtpv_get_s32(&p_demt, ZIZHAN_VTPV_KEY_ERR, &derr) == 0 &&
               derr == ZIZHAN_VTPV_ERR_ALLOCATION_FAILED);
        assert(zizhan_vtpv_get_u32(&p_demt, ZIZHAN_VTPV_KEY_INF, &dinf) == 0 &&
               dinf == (ZIZHAN_VTPV_INFO_ASYNCHRONOUS | ZIZHAN_VTPV_INFO_FRAME_DROPPED));
        assert(zizhan_vtpv_find_param(&p_demt, ZIZHAN_VTPV_KEY_UUI) == NULL);
    }

    /* 4. Zero-copy MALFUNCTION, bounce brc != OK, and reorder clear_sync anti-duplicate checks */
    {
        ZizhanVtHeldPool held;
        ZizhanVtPvFrameMeta fmeta[ZIZHAN_VTPV_FRAME_META_SLOTS];
        memset(&held, 0, sizeof(held));
        memset(fmeta, 0, sizeof(fmeta));

        /* (a) Missing ZC boundSid -> MALFUNCTION (-12911) + 1 Demt(DROPPED) + 1 sync dfrm reply */
        memset(&m, 0, sizeof(m));
        m.next_req_id = 70ULL;
        zizhan_vtpv_frame_meta_record(fmeta, 3ULL, 2LL, 0u, 0x203ULL, 1);
        ZizhanVpuDecodeOut dec;
        memset(&dec, 0, sizeof(dec));
        dec.out_flags = ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT | ZIZHAN_VPU_OUT_FLAG_ZERO_COPY;
        dec.out_frame_id = 3ULL;
        dec.reserved[0] = 777u; /* Not in held pool! */
        assert(zizhan_vtpv_emit_decoded_output(
                   &io, &held, fmeta, scratch, sizeof(scratch), sess_uuid, &dec) ==
               ZIZHAN_VTPV_ERR_MALFUNCTION);
        assert(m.out_count == 2u); /* 1 Demt + 1 sync dfrm reply */
        ZizhanVtPvMessage pm0;
        ZizhanVtPvMessage pm1;
        assert(zizhan_vtpv_parse_message(m.out_pkts[0], m.out_lens[0], &pm0) == 0);
        assert(zizhan_vtpv_parse_message(m.out_pkts[1], m.out_lens[1], &pm1) == 0);
        assert(pm0.kind == ZIZHAN_VTPV_MSG_DEMT && pm1.kind == ZIZHAN_VTPV_MSG_DFRM);

        /* (b) Bounce copy brc != OK -> returns surface via 1 Dfub + 1 Demt(DROPPED) + 1 sync dfrm */
        memset(&m, 0, sizeof(m));
        m.next_req_id = 80ULL;
        m.dbuf_reply_err = 0;
        m.dbuf_reply_sid = 42u;
        memcpy(m.dbuf_reply_uuid, leaked_pb_uuid, 16u);
        m.bounce_rc = ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
        zizhan_vtpv_frame_meta_record(fmeta, 4ULL, 3LL, 0u, 0x204ULL, 1);
        memset(&dec, 0, sizeof(dec));
        dec.out_flags = ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT | ZIZHAN_VPU_OUT_FLAG_SHARED_RAW;
        dec.out_frame_id = 4ULL;
        assert(zizhan_vtpv_emit_decoded_output(
                   &io, &held, fmeta, scratch, sizeof(scratch), sess_uuid, &dec) ==
               ZIZHAN_VTPV_ERR_PARAMETER);
        assert(m.out_count == 4u); /* 1 Dbuf + 1 Dfub + 1 Demt + 1 sync dfrm reply */

        /* (c) Reorder-buffered sync frame: clear_sync prevents a second sync dfrm reply later */
        memset(&m, 0, sizeof(m));
        m.next_req_id = 90ULL;
        m.bounce_rc = ZIZHAN_VPU_STATUS_OK;
        const uint8_t good_uuid[16] = {0x42u};
        assert(zizhan_vtpv_held_record(&held, 55u, good_uuid, 1) == 0);
        zizhan_vtpv_frame_meta_record(fmeta, 5ULL, 4LL, 0u, 0x205ULL, 1);
        zizhan_vtpv_frame_meta_clear_sync(fmeta, 5ULL);
        dec.out_flags = ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT | ZIZHAN_VPU_OUT_FLAG_ZERO_COPY;
        dec.out_frame_id = 5ULL;
        dec.reserved[0] = 55u;
        assert(zizhan_vtpv_emit_decoded_output(
                   &io, &held, fmeta, scratch, sizeof(scratch), sess_uuid, &dec) ==
               ZIZHAN_VTPV_ERR_OK);
        assert(m.out_count == 1u); /* Strictly 1 Demt, 0 second sync dfrm reply! */
    }
}

/* =========================================================================
 * 10. [VPU-04] 1920x1080 H.264/HEVC (1920x1088 + y_offset=4096) ZC, >=1 MiB sbuf,
 *     and Dual-Session Interleaved MSG_Q + Staggered 1500 ms PM_OFF
 * ========================================================================= */

typedef struct {
    volatile uint8_t *uc_va;
    uint8_t scratch[ZIZHAN_IRIS_CORE_PKT_SIZE];
    ZizhanVpuMultiSession *sessions[2];
    const ZizhanVpuMultiLayout *layouts[2];
} VtDualDispatchCtx;

static int vt_dual_dispatch_cb(void *ctx) {
    VtDualDispatchCtx *d = (VtDualDispatchCtx *)ctx;
    return zizhan_vpu_multi_dispatch_msg_queue(
        d->uc_va, d->scratch, (uint32_t)sizeof(d->scratch), d->sessions, d->layouts, 2u);
}

static uint32_t vt_noop_r32(void *c, uint32_t off) {
    (void)c;
    (void)off;
    return 0u;
}

static void vt_noop_w32(void *c, uint32_t off, uint32_t val) {
    (void)c;
    (void)off;
    (void)val;
}

static void test_vpu04_1080p_zc_yoffset4096_large_sbuf_and_dual_vt_sessions(void) {
    /* 1. 1080p H.264 & HEVC '=fds' parsing (including >16 KiB padded fds up to 64 KiB) + Dpba */
    {
        uint8_t *fds_buf = (uint8_t *)calloc(1u, 24576u);
        ZizhanVtPvFormatDesc fd_h264;
        ZizhanVtPvFormatDesc fd_hevc;
        ZizhanVpuNalState *nal = (ZizhanVpuNalState *)calloc(1u, sizeof(*nal));
        assert(fds_buf && nal);

        size_t flen = build_mock_fds(
            fds_buf, ZIZHAN_VTPV_CODEC_AVC1, 1920u, 1080u,
            ZIZHAN_VTPV_ATOM_AVCC, kZizhanVpu1080pAvcC, sizeof(kZizhanVpu1080pAvcC), 0, 1u);
        /* Append benign 18 KiB trailing extension atom to prove >16 KiB fds_len succeeds */
        const uint32_t ext_sz = 18432u;
        zizhan_vtpv_be32_put(fds_buf + flen, ext_sz);
        zizhan_vtpv_be32_put(fds_buf + flen + 4u, ZIZHAN_VTPV_FOURCC('p', 'a', 's', 'p'));
        flen += ext_sz;
        zizhan_vtpv_be32_put(fds_buf + 0u, (uint32_t)flen);
        assert(zizhan_vtpv_parse_fds(fds_buf, flen, &fd_h264, nal) == ZIZHAN_VTPV_ERR_OK);
        assert(fd_h264.width == 1920u && fd_h264.height == 1080u);
        assert(fd_h264.abi_codec == ZIZHAN_VPU_CODEC_H264);

        memset(fds_buf, 0, 24576u);
        flen = build_mock_fds(
            fds_buf, ZIZHAN_VTPV_CODEC_HVC1, 1920u, 1080u,
            ZIZHAN_VTPV_ATOM_HVCC, kZizhanVpu1080pHvcC, sizeof(kZizhanVpu1080pHvcC), 0, 1u);
        assert(zizhan_vtpv_parse_fds(fds_buf, flen, &fd_hevc, nal) == ZIZHAN_VTPV_ERR_OK);
        assert(fd_hevc.width == 1920u && fd_hevc.height == 1080u);
        assert(fd_hevc.abi_codec == ZIZHAN_VPU_CODEC_HEVC);

        free(nal);
        free(fds_buf);
    }

    /* 2. 1080p MiniIOSurface y_offset=4096 + 1920x1088 UV offset zero-copy eligibility */
    {
        ZizhanVtPvSurfaceDesc sd;
        memset(&sd, 0, sizeof(sd));
        const uint32_t raw_1080p = zizhan_vpu_h264d_raw_nv12_size(1920u, 1088u);
        assert(raw_1080p == 3133440u);
        sd.has_memory = 1;
        sd.has_wrapped_client = 0;
        sd.slot_phys = 0ULL;
        sd.kpixels_off_from_kbase = 4096u;
        sd.info_offset = 0u;
        sd.pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
        sd.plane_count = 2u;
        sd.y_width = 1920u;
        sd.y_height = 1080u;
        sd.y_offset = 4096u;
        sd.y_bpr = 1920u;
        sd.uv_width = 960u;
        sd.uv_height = 540u;
        sd.uv_offset = 4096u + 1920u * 1088u; /* 2,093,056 B with ExtendedPixelsBottom=8 */
        sd.uv_bpr = 1920u;
        sd.alloc_size = 4096u + raw_1080p;
        sd.backing_pixel_bytes = 4096u + raw_1080p;
        assert(zizhan_vtpv_surface_zero_copy_ok(&sd, 1920u, 1088u) == 1);

        /* Negative control: missing ExtendedPixelsBottom=8 (uv_offset = 4096 + 1920*1080) MUST reject ZC */
        ZizhanVtPvSurfaceDesc sd_bad = sd;
        sd_bad.uv_offset = 4096u + 1920u * 1080u;
        assert(zizhan_vtpv_surface_zero_copy_ok(&sd_bad, 1920u, 1088u) == 0);
    }

    /* 3. >= 1 MiB (1.25 MiB) 1080p IDR 'sbuf' + dynamic fSendCap growth via Selector 0 */
    {
        const size_t big_idr_len = 1250000u;
        const size_t sbuf_len = 16u + big_idr_len;
        const size_t send_cap = zizhan_vtpv_round_send_capacity(sbuf_len + 256u, ZIZHAN_VTPV_INIT_SEND_BYTES);
        assert(send_cap >= sbuf_len + 256u && send_cap <= ZIZHAN_VTPV_MAX_SEND_BYTES);

        uint8_t *sbf = (uint8_t *)calloc(1u, sbuf_len);
        assert(sbf != NULL);
        zizhan_vtpv_be32_put(sbf + 0u, (uint32_t)sbuf_len);
        zizhan_vtpv_be32_put(sbf + 4u, ZIZHAN_VTPV_ATOM_SBUF);
        zizhan_vtpv_be32_put(sbf + 8u, (uint32_t)(8u + big_idr_len));
        zizhan_vtpv_be32_put(sbf + 12u, ZIZHAN_VTPV_ATOM_SDAT);
        sbf[16] = 0x00u;
        sbf[19] = 0x10u;
        sbf[20] = 0x65u;

        ZizhanVtPvSampleBuf parsed_sb;
        assert(zizhan_vtpv_parse_sbuf(sbf, sbuf_len, &parsed_sb) == ZIZHAN_VTPV_ERR_OK);
        assert(parsed_sb.sample_bytes == big_idr_len);
        free(sbf);
    }

    /* 4. Dual concurrent 1080p VT sessions (Session A = 1920x1080 H.264, Session B = 1920x1080 HEVC)
     *    interleaving across shared MSG_Q + single SMMU CB + y_offset=4096 zero-copy + staggered PM_OFF */
    {
        ZizhanVpuMultiLayout *ly_a = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly_a));
        ZizhanVpuMultiLayout *ly_b = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly_b));
        ZizhanVpuMultiSession *ms_a = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms_a));
        ZizhanVpuMultiSession *ms_b = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms_b));
        uint8_t *uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
        VtDualDispatchCtx *dctx = (VtDualDispatchCtx *)calloc(1u, sizeof(*dctx));
        assert(ly_a && ly_b && ms_a && ms_b && uc_mem && dctx);

        assert(zizhan_vpu_multi_layout_init_codec(ly_a, 0u, ZIZHAN_VPU_CODEC_H264, 1920u, 1080u, 8u) == 0);
        assert(zizhan_vpu_multi_layout_init_codec(ly_b, 1u, ZIZHAN_VPU_CODEC_HEVC, 1920u, 1080u, 8u) == 0);
        assert(ly_a->iova_end < ly_b->iova_base && ly_b->iova_end < ZIZHAN_VPU_SMMU_APERTURE_END);
        zizhan_vpu_queues_init(uc_mem, ZIZHAN_VPU_IOVA_BASE,
                               (volatile uint32_t *)(uintptr_t)(uc_mem + ZIZHAN_IRIS_SFR_OFFSET));

        const uint32_t raw_1080p = zizhan_vpu_h264d_raw_nv12_size(1920u, 1088u);
        const uint32_t surf_a_iova = zizhan_vpu_align_u32(ly_a->iova_end + ZIZHAN_VPU_DEC_GUARD_BYTES, 4096u);
        const uint32_t surf_b_iova = zizhan_vpu_align_u32(ly_b->iova_end + ZIZHAN_VPU_DEC_GUARD_BYTES, 4096u);
        assert(surf_a_iova + raw_1080p < ly_b->iova_base);
        assert(surf_b_iova + raw_1080p < ZIZHAN_VPU_SMMU_APERTURE_END);

        ms_a->abi_codec = ZIZHAN_VPU_CODEC_H264;
        ms_a->configured = 1;
        ms_a->zero_copy_mode = 1;
        ms_a->hfi.session_id = 301u;
        ms_a->hfi.session_opened = 1;
        ms_a->hfi.input_started = 1;
        ms_a->hfi.output_started = 1;
        ms_a->hfi.dst_width = 1920u;
        ms_a->hfi.dst_height = 1088u;
        ms_a->hfi.crop_width = 1920u;
        ms_a->hfi.crop_height = 1080u;

        ms_b->abi_codec = ZIZHAN_VPU_CODEC_HEVC;
        ms_b->configured = 1;
        ms_b->zero_copy_mode = 1;
        ms_b->hfi.session_id = 302u;
        ms_b->hfi.session_opened = 1;
        ms_b->hfi.input_started = 1;
        ms_b->hfi.output_started = 1;
        ms_b->hfi.dst_width = 1920u;
        ms_b->hfi.dst_height = 1088u;
        ms_b->hfi.crop_width = 1920u;
        ms_b->hfi.crop_height = 1080u;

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
        io.vidc_io.read32 = vt_noop_r32;
        io.vidc_io.write32 = vt_noop_w32;
        io.vidc_io.delay_us = vt_vidc_delay;
        io.poll_pause_us = vt_vidc_delay;
        io.poll_dispatch = vt_dual_dispatch_cb;
        io.dispatch_ctx = dctx;
        io.cmd_poll_limit = 8u;

        uint32_t slot_a = 0u;
        uint32_t slot_b = 0u;
        assert(zizhan_vpu_multi_bind_zc_slot(ms_a, &io, ly_a, NULL, surf_a_iova, raw_1080p, 801u, &slot_a) ==
               ZIZHAN_VPU_STATUS_OK);
        assert(zizhan_vpu_multi_bind_zc_slot(ms_b, &io, ly_b, NULL, surf_b_iova, raw_1080p, 901u, &slot_b) ==
               ZIZHAN_VPU_STATUS_OK);
        zizhan_vpu_pts_record(ms_a, 10ULL, 1001ULL, 33333LL);
        zizhan_vpu_pts_record(ms_b, 20ULL, 2001ULL, 66666LL);

        /* Firmware pushes HEVC (302) output FIRST, then H.264 (301) output into shared MSG_Q */
        VtMockIris2 push_fw;
        memset(&push_fw, 0, sizeof(push_fw));
        push_fw.uc_mem = uc_mem;
        push_fw.fw_hdr_id = 1u;
        push_fw.fw_pkt_id = 1u;

        struct zizhan_hfi_buffer rb;
        uint8_t raw64[64];
        memset(&rb, 0, sizeof(rb));
        rb.type = ZIZHAN_HFI_BUFFER_RAW;
        rb.index = slot_b;
        rb.base_address = surf_b_iova;
        rb.buffer_size = raw_1080p;
        rb.data_size = raw_1080p;
        rb.timestamp = 20ULL;
        zizhan_vpu_hfi_encode_buffer(raw64, &rb);
        vt_mock_push_msg(&push_fw, 302u, ZIZHAN_HFI_CMD_BUFFER,
                         ZIZHAN_HFI_FW_FLAGS_INFORMATION, ZIZHAN_HFI_PAYLOAD_STRUCTURE,
                         ZIZHAN_HFI_PORT_RAW, raw64, 64u);

        rb.index = slot_a;
        rb.base_address = surf_a_iova;
        rb.timestamp = 10ULL;
        zizhan_vpu_hfi_encode_buffer(raw64, &rb);
        vt_mock_push_msg(&push_fw, 301u, ZIZHAN_HFI_CMD_BUFFER,
                         ZIZHAN_HFI_FW_FLAGS_INFORMATION, ZIZHAN_HFI_PAYLOAD_STRUCTURE,
                         ZIZHAN_HFI_PORT_RAW, raw64, 64u);

        assert(zizhan_vpu_multi_poll(&io, ly_a, ms_a) == ZIZHAN_VPU_DEC_OK);
        ZizhanVpuDecodeOut out_a;
        ZizhanVpuDecodeOut out_b;
        assert(zizhan_vpu_multi_pop_ready(ms_a, &io, ly_a, NULL, NULL, 0u, &out_a) == 1);
        assert(zizhan_vpu_multi_pop_ready(ms_b, &io, ly_b, NULL, NULL, 0u, &out_b) == 1);
        assert(out_a.out_frame_id == 1001ULL && out_a.reserved[0] == 801ULL);
        assert(out_b.out_frame_id == 2001ULL && out_b.reserved[0] == 901ULL);
        assert(out_a.crop_width == 1920u && out_a.crop_height == 1080u && out_a.uv_offset == 1920u * 1088u);
        assert(out_b.crop_width == 1920u && out_b.crop_height == 1080u && out_b.uv_offset == 1920u * 1088u);

        free(dctx);
        free(uc_mem);
        free(ms_b);
        free(ms_a);
        free(ly_b);
        free(ly_a);
    }
}

/* =========================================================================
 * 11. [VPU-05] B-Frame DECODE_ORDER + DoNotOutputFrame, 'sbuf'->'fdsc'/'opts',
 *     Zero-Copy DynamicIpsc (Bank0->Bank1->Bank0 + SMMU Eviction), SIGKILL
 *     Fast-Abort, and Missing-Firmware Graceful SW Fallback
 * ========================================================================= */

static int vt_mock_owner_aborted_cb(void *ctx) {
    const int *flag = (const int *)ctx;
    return (flag && *flag != 0) ? 1 : 0;
}

static void test_vpu05_bframe_fdsc_zc_dynres_sigkill_and_fw_fallback(void) {
    /* 1. Missing-firmware / quarantined / busy -> -12910 (SW fallback), aborted -> -12903 */
    assert(zizhan_vtpv_status_to_vt_err(ZIZHAN_VPU_STATUS_ERR_FW_MISSING) ==
           ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT);
    assert(zizhan_vtpv_status_to_vt_err(ZIZHAN_VPU_STATUS_ERR_QUARANTINED) ==
           ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT);
    assert(zizhan_vtpv_status_to_vt_err(ZIZHAN_VPU_STATUS_ERR_BUSY) ==
           ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT);
    assert(zizhan_vtpv_status_to_vt_err(ZIZHAN_VPU_STATUS_ERR_ABORTED) ==
           ZIZHAN_VTPV_ERR_INVALID_SESSION);

    /* 2. 'sbuf' embedded 'fdsc' (both 'idxk'=49 and 'strk'), 'opts' fallback PTS, and 'stia' DTS */
    {
        uint8_t *sbf = (uint8_t *)calloc(1u, 4096u);
        ZizhanVpuNalState *nal = (ZizhanVpuNalState *)calloc(1u, sizeof(*nal));
        assert(sbf && nal);

        /* (a) H.264 1920x1080 'fdsc' via 'idxk'=49 + 'stia' with PTS != DTS */
        size_t pos = 8u;
        pos += build_mock_fdsc_atom(
            sbf + pos, ZIZHAN_VTPV_CODEC_AVC1, 1920u, 1080u, "avcC",
            kZizhanVpu1080pAvcC, sizeof(kZizhanVpu1080pAvcC), 1, 1u);
        zizhan_vtpv_be32_put(sbf + pos, 80u);
        zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_STIA);
        memset(sbf + pos + 8u, 0, 72u);
        vt_le64_put(sbf + pos + 8u + 24u, 4000ULL);  /* PTS = 4000 / 30000 s */
        zizhan_vpu_le32_put(sbf + pos + 8u + 32u, 30000u);
        zizhan_vpu_le32_put(sbf + pos + 8u + 36u, 1u);
        vt_le64_put(sbf + pos + 8u + 48u, 1000ULL);  /* DTS = 1000 / 30000 s */
        zizhan_vpu_le32_put(sbf + pos + 8u + 56u, 30000u);
        zizhan_vpu_le32_put(sbf + pos + 8u + 60u, 1u);
        pos += 80u;
        const size_t sdat_sz = 8u + kZizhanVpuH264_1080pVecs[0].sample_bytes;
        zizhan_vtpv_be32_put(sbf + pos, (uint32_t)sdat_sz);
        zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_SDAT);
        memcpy(sbf + pos + 8u, kZizhanVpuH264_1080pVecs[0].sample,
               kZizhanVpuH264_1080pVecs[0].sample_bytes);
        pos += sdat_sz;
        zizhan_vtpv_be32_put(sbf + 0u, (uint32_t)pos);
        zizhan_vtpv_be32_put(sbf + 4u, ZIZHAN_VTPV_ATOM_SBUF);

        ZizhanVtPvSampleBuf psb;
        assert(zizhan_vtpv_parse_sbuf_ex(sbf, pos, &psb, nal) == ZIZHAN_VTPV_ERR_OK);
        assert(psb.has_fdsc == 1 && psb.fdsc.abi_codec == ZIZHAN_VPU_CODEC_H264);
        assert(psb.fdsc.width == 1920u && psb.fdsc.height == 1080u);
        assert(psb.fdsc.extradata_bytes == sizeof(kZizhanVpu1080pAvcC));
        assert(psb.has_pts == 1 && psb.has_dts == 1 && psb.pts_us > psb.dts_us);

        /* (b) HEVC 1280x720 B-frame 'fdsc' via 'strk'="SampleDescriptionExtensionAtoms" + 'opts' only */
        memset(sbf, 0, 4096u);
        pos = 8u;
        pos += build_mock_fdsc_atom(
            sbf + pos, ZIZHAN_VTPV_CODEC_HVC1, 1280u, 720u, "hvcC",
            kZizhanVpu720pBframeHvcC, sizeof(kZizhanVpu720pBframeHvcC), 0 /* strk */, 1u);
        zizhan_vtpv_be32_put(sbf + pos, 32u);
        zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_OPTS);
        vt_le64_put(sbf + pos + 8u, 6000ULL);
        zizhan_vpu_le32_put(sbf + pos + 16u, 30000u);
        zizhan_vpu_le32_put(sbf + pos + 20u, 1u);
        vt_le64_put(sbf + pos + 24u, 0ULL);
        pos += 32u;
        const size_t hsdat = 8u + kZizhanVpuHevc_720pBframeVecs[0].sample_bytes;
        zizhan_vtpv_be32_put(sbf + pos, (uint32_t)hsdat);
        zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_SDAT);
        memcpy(sbf + pos + 8u, kZizhanVpuHevc_720pBframeVecs[0].sample,
               kZizhanVpuHevc_720pBframeVecs[0].sample_bytes);
        pos += hsdat;
        zizhan_vtpv_be32_put(sbf + 0u, (uint32_t)pos);
        zizhan_vtpv_be32_put(sbf + 4u, ZIZHAN_VTPV_ATOM_SBUF);

        assert(zizhan_vtpv_parse_sbuf_ex(sbf, pos, &psb, nal) == ZIZHAN_VTPV_ERR_OK);
        assert(psb.has_fdsc == 1 && psb.fdsc.abi_codec == ZIZHAN_VPU_CODEC_HEVC);
        assert(psb.fdsc.width == 1280u && psb.fdsc.height == 720u);
        assert(psb.has_pts == 1 && psb.pts_us == 200000LL);

        /* (c) Negative controls: 4K (3840x2160) & interlaced FieldCount=2 in 'fdsc' -> -12910 */
        memset(sbf, 0, 4096u);
        pos = 8u;
        pos += build_mock_fdsc_atom(
            sbf + pos, ZIZHAN_VTPV_CODEC_AVC1, 3840u, 2160u, "avcC",
            kZizhanVpu1080pAvcC, sizeof(kZizhanVpu1080pAvcC), 1, 1u);
        zizhan_vtpv_be32_put(sbf + pos, 16u);
        zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_SDAT);
        sbf[pos + 11u] = 4u;
        sbf[pos + 12u] = 0x65u;
        pos += 16u;
        zizhan_vtpv_be32_put(sbf + 0u, (uint32_t)pos);
        zizhan_vtpv_be32_put(sbf + 4u, ZIZHAN_VTPV_ATOM_SBUF);
        assert(zizhan_vtpv_parse_sbuf_ex(sbf, pos, &psb, nal) == ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT);

        memset(sbf, 0, 4096u);
        pos = 8u;
        pos += build_mock_fdsc_atom(
            sbf + pos, ZIZHAN_VTPV_CODEC_AVC1, 1920u, 1080u, "avcC",
            kZizhanVpu1080pAvcC, sizeof(kZizhanVpu1080pAvcC), 1, 2u /* interlaced! */);
        zizhan_vtpv_be32_put(sbf + pos, 16u);
        zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_SDAT);
        sbf[pos + 11u] = 4u;
        sbf[pos + 12u] = 0x65u;
        pos += 16u;
        zizhan_vtpv_be32_put(sbf + 0u, (uint32_t)pos);
        zizhan_vtpv_be32_put(sbf + 4u, ZIZHAN_VTPV_ATOM_SBUF);
        assert(zizhan_vtpv_parse_sbuf_ex(sbf, pos, &psb, nal) == ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT);

        free(nal);
        free(sbf);
    }

    /* 3. Zero-copy kVTDecodeFrame_DoNotOutputFrame (ZIZHAN_VTPV_DEC_FLAG_DONT_EMIT):
     *    Must return surface UUID via 'Dfub' AND emit 'Demt'(,uui=NULL, ,ifd=FRAME_DROPPED, ,err=0)! */
    {
        const uint8_t sess_uuid[16] = {1u, 2u, 3u, 4u};
        const uint8_t zc_uuid[16] = {0x99u, 0x88u, 0x77u, 0x66u};
        uint8_t scratch[2048];
        MockVtHostCtx m;
        memset(&m, 0, sizeof(m));
        m.next_req_id = 500ULL;
        ZizhanVtPvHostIo io = {
            &m, mock_vt_alloc_req_id, mock_vt_is_stopping,
            mock_vt_enqueue, mock_vt_send_req_and_wait, mock_vt_bounce
        };
        ZizhanVtHeldPool held;
        ZizhanVtPvFrameMeta fmeta[ZIZHAN_VTPV_FRAME_META_SLOTS];
        memset(&held, 0, sizeof(held));
        memset(fmeta, 0, sizeof(fmeta));
        assert(zizhan_vtpv_held_record(&held, 777u, zc_uuid, 1) == 0);
        zizhan_vtpv_frame_meta_record(
            fmeta, 42ULL, 9001LL, ZIZHAN_VTPV_DEC_FLAG_DONT_EMIT, 0x777ULL, 1);

        ZizhanVpuDecodeOut dec;
        memset(&dec, 0, sizeof(dec));
        dec.out_flags = ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT | ZIZHAN_VPU_OUT_FLAG_ZERO_COPY;
        dec.out_frame_id = 42ULL;
        dec.reserved[0] = 777u;

        assert(zizhan_vtpv_emit_decoded_output(
                   &io, &held, fmeta, scratch, sizeof(scratch), sess_uuid, &dec) ==
               ZIZHAN_VTPV_ERR_OK);
        assert(zizhan_vtpv_held_count(&held) == 0u);
        assert(m.out_count == 3u); /* 0: Dfub(zc_uuid), 1: Demt(FRAME_DROPPED), 2: sync dfrm */

        ZizhanVtPvMessage p_dfub;
        ZizhanVtPvMessage p_demt;
        ZizhanVtPvMessage p_dfrm;
        assert(zizhan_vtpv_parse_message(m.out_pkts[0], m.out_lens[0], &p_dfub) == 0);
        assert(zizhan_vtpv_parse_message(m.out_pkts[1], m.out_lens[1], &p_demt) == 0);
        assert(zizhan_vtpv_parse_message(m.out_pkts[2], m.out_lens[2], &p_dfrm) == 0);
        assert(p_dfub.kind == ZIZHAN_VTPV_MSG_DFUB);
        assert(p_demt.kind == ZIZHAN_VTPV_MSG_DEMT);
        uint32_t ifd = 0u;
        assert(zizhan_vtpv_get_u32(&p_demt, ZIZHAN_VTPV_KEY_INF, &ifd) == 0);
        assert((ifd & ZIZHAN_VTPV_INFO_FRAME_DROPPED) != 0u);
        uint8_t tmp_uui[16];
        assert(zizhan_vtpv_get_uuid(&p_demt, ZIZHAN_VTPV_KEY_UUI, tmp_uui) != 0); /* NULL surface! */
        assert(p_dfrm.kind == ZIZHAN_VTPV_MSG_DFRM);
    }

    /* 4. Zero-copy DynamicIpsc 3-way round-trip (128x128 -> 256x256 -> 128x128, Bank0 -> Bank1 -> Bank0)
     *    + B-frame non-monotonic PTS + fw_min_count=16 DPB + SMMU surface cache eviction + SIGKILL abort */
    {
        VtMockSmmu *smmu = (VtMockSmmu *)calloc(1u, sizeof(*smmu));
        ZizhanVpuMultiLayout *ly = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly));
        ZizhanVpuMultiSession *ms = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms));
        VtMockIris2 *fw = (VtMockIris2 *)calloc(1u, sizeof(*fw));
        uint8_t *scratch = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u);
        assert(smmu && ly && ms && fw && scratch);

        smmu->table_pages = ZIZHAN_VPU_SMMU_TABLE_PAGES;
        smmu->table_mem = (uint64_t *)aligned_alloc(4096u, smmu->table_pages * 4096u);
        assert(smmu->table_mem != NULL);
        memset(smmu->table_mem, 0, smmu->table_pages * 4096u);
        const uint32_t id0 = (1u << 30) | (1u << 8) | 120u;
        const uint32_t id1 = (7u << 28) | 72u;
        const uint32_t id2 = (1u << 4) | (5u << 8) | (1u << 12);
        vt_smmu_wr32(smmu, 0x20u, id0);
        vt_smmu_wr32(smmu, 0x24u, id1);
        vt_smmu_wr32(smmu, 0x28u, id2);

        ArmSmmu4KLiveArena arena = {
            {32u, 36u, 0x90000000ULL, (size_t)(ZIZHAN_VPU_SMMU_APERTURE_BYTES / 4096ULL)},
            ZIZHAN_VPU_SMMU_APERTURE_BASE,
            ZIZHAN_VPU_SMMU_APERTURE_BYTES,
            0u,
            smmu->table_mem,
            smmu->table_pages,
            NULL,
            0u
        };
        ArmSmmu4KLiveState lstate;
        memset(&lstate, 0, sizeof(lstate));
        assert(ArmSmmu4KLivePrepare(&arena, &lstate) == ArmSmmu4KSuccess);
        ArmSmmu4KContextConfig cc;
        memset(&cc, 0, sizeof(cc));
        cc.lower = &arena.config;
        cc.lower_tables = &lstate.tables;
        cc.id0 = id0;
        cc.id2 = id2;
        cc.asid = ZIZHAN_VPU_ASID;
        cc.coherent_walk = 1u;
        cc.polled_faults = 1u;
        cc.ignore_top_byte = 1u;
        cc.shared_asid = 1u;
        ArmSmmu4KIo sio = {
            smmu, sizeof(smmu->regs), vt_smmu_rd32, vt_smmu_rd64,
            vt_smmu_wr32, vt_smmu_wr64, vt_smmu_barrier, 1u
        };
        ArmSmmu4KProgramResult prog;
        assert(ArmSmmu4KProgramDisabledContext(&sio, 71u, &cc, 256u, &prog) == ArmSmmu4KSuccess);
        ArmSmmu4KLiveVisibility vis = {smmu, vt_smmu_publish};

        /* Size session arena to 256x256 while starting configured at 128x128 (mirrors 1920x1088 arena) */
        assert(zizhan_vpu_multi_layout_init_codec(ly, 0u, ZIZHAN_VPU_CODEC_H264, 256u, 256u, 8u) == 0);
        fw->uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
        fw->in_ring = (uint8_t *)calloc(1u, ly->input_backing_bytes);
        fw->dec_mem = (uint8_t *)calloc(1u, ly->decode_backing_bytes);
        assert(fw->uc_mem && fw->in_ring && fw->dec_mem);

        const uint32_t base_surf_iova = zizhan_vpu_align_u32(
            ly->iova_end + ZIZHAN_VPU_DEC_GUARD_BYTES, 4096u);
        uint8_t *surf_mem[4];
        MockZcSurface surfs[4];
        ArmSmmu4KRange surf_ranges[4];
        for (uint32_t s = 0u; s < 4u; ++s) {
            surf_mem[s] = (uint8_t *)calloc(1u, 131072u); /* >= 256x256 NV12 (98,304 B) */
            assert(surf_mem[s] != NULL);
        }

        /* Map initial 128x128 zero-copy surfaces starting at base_surf_iova */
        memset(surfs, 0, sizeof(surfs));
        uint32_t next_surf_iova = base_surf_iova;
        for (uint32_t s = 0u; s < 4u; ++s) {
            surfs[s].sid = 600u + s;
            surfs[s].bytes = 24576u;
            surfs[s].iova = next_surf_iova;
            surfs[s].pa = 0xb0000000ULL + (uint64_t)s * 0x20000ULL;
            surfs[s].pixels = surf_mem[s];
            surfs[s].holders = 1;
            surfs[s].smmu_mapped = 1;
            surf_ranges[s] = (ArmSmmu4KRange){
                surfs[s].iova, surfs[s].pa, surfs[s].bytes,
                ArmSmmu4KRead | ArmSmmu4KWrite, 1u, 2u
            };
            next_surf_iova += surfs[s].bytes + ZIZHAN_VPU_DEC_GUARD_BYTES;
        }
        ArmSmmu4KLiveRegion lower = {&arena, &lstate, NULL, 0u};
        ArmSmmu4KLiveResult lres;
        assert(ArmSmmu4KLiveMapContextBatchExclusive(
                   &sio, 71u, &cc, &lower, NULL, 0u, &vis, surf_ranges, 4u, 256u, &lres) ==
               ArmSmmu4KSuccess);

        fw->ly = ly;
        fw->surfaces = surfs;
        fw->surface_count = 4u;
        fw->fw_hdr_id = 1u;
        fw->fw_pkt_id = 1u;
        fw->cur_w = 128u;
        fw->cur_h = 128u;
        zizhan_vpu_queues_init(fw->uc_mem, ZIZHAN_VPU_IOVA_BASE,
                               (volatile uint32_t *)(uintptr_t)(fw->uc_mem + ZIZHAN_IRIS_SFR_OFFSET));

        int abort_flag = 0;
        uint32_t host_hdr = 1u;
        uint32_t host_pkt = 1u;
        ZizhanVpuMultiIo io;
        memset(&io, 0, sizeof(io));
        io.uc_va = fw->uc_mem;
        io.io_header_id = &host_hdr;
        io.io_packet_id = &host_pkt;
        io.vidc_io.context = fw;
        io.vidc_io.read32 = vt_vidc_r32;
        io.vidc_io.write32 = vt_vidc_w32;
        io.vidc_io.delay_us = vt_vidc_delay;
        io.poll_pause_us = vt_vidc_delay;
        io.clean_poc = vt_clean_poc;
        io.clean_ctx = fw;
        io.owner_aborted = vt_mock_owner_aborted_cb;
        io.owner_abort_ctx = &abort_flag;
        io.cmd_poll_limit = 16u;
        io.ipsc_poll_limit = 16u;
        io.frame_poll_limit = 16u;

        assert(zizhan_vpu_multi_open(
                   ms, 55u, ZIZHAN_VPU_CODEC_H264, 256u, 256u,
                   ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER | ZIZHAN_VPU_OPEN_FLAG_ZERO_COPY_SURFACE,
                   &io, ly) == ZIZHAN_VPU_STATUS_OK);
        ZizhanVpuConfigArgs *cfg = (ZizhanVpuConfigArgs *)calloc(1u, sizeof(*cfg));
        assert(cfg != NULL);
        cfg->abi_version = ZIZHAN_VPU_ABI_VERSION;
        cfg->session_id = 55u;
        cfg->nal_format = ZIZHAN_VPU_NAL_FMT_AVCC;
        cfg->output_order = ZIZHAN_VPU_ORDER_DECODE;
        cfg->pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
        cfg->width = 128u;
        cfg->height = 128u;
        cfg->extradata_bytes = sizeof(kZizhanVpuSampleAvcC);
        memcpy(cfg->extradata, kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC));
        assert(zizhan_vpu_multi_configure(ms, cfg, &io, ly, fw->dec_mem, NULL) == ZIZHAN_VPU_STATUS_OK);
        free(cfg);

        for (uint32_t s = 0u; s < 4u; ++s) {
            assert(zizhan_vpu_multi_bind_zc_slot(
                       ms, &io, ly, fw->dec_mem, surfs[s].iova, surfs[s].bytes, surfs[s].sid, NULL) ==
                   ZIZHAN_VPU_STATUS_OK);
        }

        /* Phase A: Decode 2 frames at 128x128 with non-monotonic B-frame PTS (I0=1000, P3=4000) */
        const int64_t bframe_pts[2] = {1000LL, 4000LL};
        for (uint32_t f = 0u; f < 2u; ++f) {
            ZizhanVpuDecodeArgs da;
            ZizhanVpuDecodeOut dout;
            memset(&da, 0, sizeof(da));
            da.session_id = 55u;
            da.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
            da.frame_id = 10ULL + f;
            da.pts_us = bframe_pts[f];
            da.bitstream_bytes = kZizhanVpuH264MultiVecs[f].avcc_bytes;
            assert(zizhan_vpu_multi_decode_frame(
                       ms, &da, kZizhanVpuH264MultiVecs[f].avcc, scratch,
                       ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u, &io, ly,
                       fw->in_ring, fw->dec_mem, NULL, 0u, &dout) == ZIZHAN_VPU_STATUS_OK);
            assert((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u);
            assert(dout.out_pts_us == bframe_pts[f]);
            assert(dout.crop_width == 128u && dout.crop_height == 128u);
            /* Recycle returned ZC surface */
            const uint32_t rsid = (uint32_t)dout.reserved[0];
            for (uint32_t s = 0u; s < 4u; ++s) {
                if (surfs[s].sid == rsid) {
                    assert(zizhan_vpu_multi_bind_zc_slot(
                               ms, &io, ly, fw->dec_mem,
                               surfs[s].iova, surfs[s].bytes, surfs[s].sid, NULL) ==
                           ZIZHAN_VPU_STATUS_OK);
                }
            }
        }
        assert(ms->active_bank == 1u);

        /* Phase B: Trigger DynamicIpsc 128x128 -> 256x256 with fw_min_count = 16 (deep B-frame DPB!) */
        fw->inject_dynamic_ipsc_at = 3;
        fw->dynamic_ipsc_w = 256u;
        fw->dynamic_ipsc_h = 256u;
        fw->dynamic_ipsc_min = 16u;
        {
            ZizhanVpuDecodeArgs da;
            ZizhanVpuDecodeOut dout;
            memset(&da, 0, sizeof(da));
            da.session_id = 55u;
            da.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
            da.frame_id = 12ULL;
            da.pts_us = 2000LL; /* B1: PTS < previous P3(4000)! */
            da.bitstream_bytes = kZizhanVpuH264MultiVecs[2].avcc_bytes;
            assert(zizhan_vpu_multi_decode_frame(
                       ms, &da, kZizhanVpuH264MultiVecs[2].avcc, scratch,
                       ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u, &io, ly,
                       fw->in_ring, fw->dec_mem, NULL, 0u, &dout) ==
                   ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE);
            assert(dout.crop_width == 256u && dout.crop_height == 256u);
            assert(ms->hfi.output_started == 0 && ms->zero_copy_mode == 1);
            assert(ms->aborted_zc_count == 4u);
            ms->aborted_zc_count = 0u;

            /* Batch-unmap old 128x128 surfaces in SMMU & reset next_surf_iova (0 IOVA leak!) */
            lower = (ArmSmmu4KLiveRegion){&arena, &lstate, surf_ranges, 4u};
            assert(ArmSmmu4KLiveUpdateContextBatch(
                       &sio, 71u, &cc, &lower, NULL, 0u, &vis, surf_ranges, 4u, 0u, 256u, &lres) ==
                   ArmSmmu4KSuccess);
            assert(lres.complete && lres.translation_removed && lres.must_retain_resources == 0u);
            next_surf_iova = base_surf_iova; /* Exact reset mirroring evictSessionSurfaceCacheLocked! */

            for (uint32_t s = 0u; s < 4u; ++s) {
                surfs[s].sid = 700u + s;
                surfs[s].bytes = 98304u; /* 256x256 NV12 */
                surfs[s].iova = next_surf_iova;
                surfs[s].pa = 0xb1000000ULL + (uint64_t)s * 0x20000ULL;
                surfs[s].smmu_mapped = 1;
                surf_ranges[s] = (ArmSmmu4KRange){
                    surfs[s].iova, surfs[s].pa, surfs[s].bytes,
                    ArmSmmu4KRead | ArmSmmu4KWrite, 1u, 2u
                };
                next_surf_iova += surfs[s].bytes + ZIZHAN_VPU_DEC_GUARD_BYTES;
            }
            lower = (ArmSmmu4KLiveRegion){&arena, &lstate, NULL, 0u};
            assert(ArmSmmu4KLiveMapContextBatchExclusive(
                       &sio, 71u, &cc, &lower, NULL, 0u, &vis, surf_ranges, 4u, 256u, &lres) ==
                   ArmSmmu4KSuccess);
            for (uint32_t s = 0u; s < 4u; ++s) {
                assert(zizhan_vpu_multi_bind_zc_slot(
                           ms, &io, ly, fw->dec_mem,
                           surfs[s].iova, surfs[s].bytes, surfs[s].sid, NULL) ==
                       ZIZHAN_VPU_STATUS_OK);
            }

            /* Resume with bitstream_bytes=0: switches Bank1 -> Bank0, registers 16 DPB slots, emits 256x256 ZC! */
            da.bitstream_bytes = 0u;
            assert(zizhan_vpu_multi_decode_frame(
                       ms, &da, NULL, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u, &io, ly,
                       fw->in_ring, fw->dec_mem, NULL, 0u, &dout) == ZIZHAN_VPU_STATUS_OK);
            assert((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u);
            assert(dout.out_pts_us == 2000LL);
            assert(dout.crop_width == 256u && dout.crop_height == 256u);
            assert(ms->active_bank == 0u && ms->hfi.queued_dpb_count == 16u);
        }

        /* Phase C: Switch BACK 256x256 -> 128x128 (Bank0 -> Bank1, verifying release_cmd_ack_count drain!) */
        fw->inject_dynamic_ipsc_at = 4;
        fw->dynamic_ipsc_w = 128u;
        fw->dynamic_ipsc_h = 128u;
        fw->dynamic_ipsc_min = 8u;
        {
            ZizhanVpuDecodeArgs da;
            ZizhanVpuDecodeOut dout;
            memset(&da, 0, sizeof(da));
            da.session_id = 55u;
            da.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
            da.frame_id = 13ULL;
            da.pts_us = 3000LL;
            da.bitstream_bytes = kZizhanVpuH264MultiVecs[3].avcc_bytes;
            assert(zizhan_vpu_multi_decode_frame(
                       ms, &da, kZizhanVpuH264MultiVecs[3].avcc, scratch,
                       ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u, &io, ly,
                       fw->in_ring, fw->dec_mem, NULL, 0u, &dout) ==
                   ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE);
            assert(dout.crop_width == 128u && dout.crop_height == 128u);
            ms->aborted_zc_count = 0u;

            lower = (ArmSmmu4KLiveRegion){&arena, &lstate, surf_ranges, 4u};
            assert(ArmSmmu4KLiveUpdateContextBatch(
                       &sio, 71u, &cc, &lower, NULL, 0u, &vis, surf_ranges, 4u, 0u, 256u, &lres) ==
                   ArmSmmu4KSuccess);
            next_surf_iova = base_surf_iova;
            assert(next_surf_iova == base_surf_iova);

            for (uint32_t s = 0u; s < 4u; ++s) {
                surfs[s].sid = 800u + s;
                surfs[s].bytes = 24576u;
                surfs[s].iova = next_surf_iova;
                surfs[s].pa = 0xb2000000ULL + (uint64_t)s * 0x20000ULL;
                surf_ranges[s] = (ArmSmmu4KRange){
                    surfs[s].iova, surfs[s].pa, surfs[s].bytes,
                    ArmSmmu4KRead | ArmSmmu4KWrite, 1u, 2u
                };
                next_surf_iova += surfs[s].bytes + ZIZHAN_VPU_DEC_GUARD_BYTES;
            }
            lower = (ArmSmmu4KLiveRegion){&arena, &lstate, NULL, 0u};
            assert(ArmSmmu4KLiveMapContextBatchExclusive(
                       &sio, 71u, &cc, &lower, NULL, 0u, &vis, surf_ranges, 4u, 256u, &lres) ==
                   ArmSmmu4KSuccess);
            for (uint32_t s = 0u; s < 4u; ++s) {
                assert(zizhan_vpu_multi_bind_zc_slot(
                           ms, &io, ly, fw->dec_mem,
                           surfs[s].iova, surfs[s].bytes, surfs[s].sid, NULL) ==
                       ZIZHAN_VPU_STATUS_OK);
            }

            da.bitstream_bytes = 0u;
            assert(zizhan_vpu_multi_decode_frame(
                       ms, &da, NULL, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u, &io, ly,
                       fw->in_ring, fw->dec_mem, NULL, 0u, &dout) == ZIZHAN_VPU_STATUS_OK);
            assert((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u);
            assert(dout.crop_width == 128u && dout.crop_height == 128u);
            assert(ms->active_bank == 1u);
        }

        /* Phase D: Mid-decode SIGKILL owner_aborted -> immediate ZIZHAN_VPU_STATUS_ERR_ABORTED (0 delays!)
         *          followed by clean closeIo (owner_aborted == NULL) running STOP(RAW)->STOP(BS)->CLOSE! */
        {
            abort_flag = 1;
            const uint32_t delays_before = fw->delay_calls;
            ZizhanVpuDecodeArgs da;
            ZizhanVpuDecodeOut dout;
            memset(&da, 0, sizeof(da));
            da.session_id = 55u;
            da.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
            da.bitstream_bytes = 0u;
            assert(zizhan_vpu_multi_decode_frame(
                       ms, &da, NULL, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u, &io, ly,
                       fw->in_ring, fw->dec_mem, NULL, 0u, &dout) ==
                   ZIZHAN_VPU_STATUS_ERR_ABORTED);
            assert(fw->delay_calls == delays_before); /* 0 sleep stalls! */

            ZizhanVpuMultiIo close_io = io;
            close_io.owner_aborted = NULL;
            close_io.owner_abort_ctx = NULL;
            assert(zizhan_vpu_multi_close(ms, &close_io, ly) == ZIZHAN_VPU_STATUS_OK);
            assert(ms->hfi.session_closed == 1);

            lower = (ArmSmmu4KLiveRegion){&arena, &lstate, surf_ranges, 4u};
            assert(ArmSmmu4KLiveUpdateContextBatch(
                       &sio, 71u, &cc, &lower, NULL, 0u, &vis, surf_ranges, 4u, 0u, 256u, &lres) ==
                   ArmSmmu4KSuccess);
        }

        for (uint32_t s = 0u; s < 4u; ++s) {
            free(surf_mem[s]);
        }
        free(fw->dec_mem);
        free(fw->in_ring);
        free(fw->uc_mem);
        free(smmu->table_mem);
        free(scratch);
        free(fw);
        free(ms);
        free(ly);
        free(smmu);
    }

    /* 5. [Gate A P1-2] CMTimeFlags: accept Valid (0x1) & Valid|HasBeenRounded (0x3);
     *    reject PositiveInfinity (0x5), NegativeInfinity (0x9), Indefinite (0x11, 0x13) */
    {
        uint8_t raw24[24];
        int64_t us = -1LL;
        memset(raw24, 0, sizeof(raw24));
        vt_le64_put(raw24 + 0u, 3003ULL);
        zizhan_vpu_le32_put(raw24 + 8u, 30000u);

        zizhan_vpu_le32_put(raw24 + 12u, 0x1u); /* kCMTimeFlags_Valid */
        assert(zizhan_vtpv_parse_cmtime_le(raw24, &us) == 1 && us == 100100LL);

        us = -1LL;
        zizhan_vpu_le32_put(raw24 + 12u, 0x3u); /* kCMTimeFlags_Valid | kCMTimeFlags_HasBeenRounded */
        assert(zizhan_vtpv_parse_cmtime_le(raw24, &us) == 1 && us == 100100LL);

        zizhan_vpu_le32_put(raw24 + 12u, 0x5u);  /* PositiveInfinity */
        assert(zizhan_vtpv_parse_cmtime_le(raw24, &us) == 0);
        zizhan_vpu_le32_put(raw24 + 12u, 0x9u);  /* NegativeInfinity */
        assert(zizhan_vtpv_parse_cmtime_le(raw24, &us) == 0);
        zizhan_vpu_le32_put(raw24 + 12u, 0x11u); /* Indefinite */
        assert(zizhan_vtpv_parse_cmtime_le(raw24, &us) == 0);
        zizhan_vpu_le32_put(raw24 + 12u, 0x13u); /* HasBeenRounded | Indefinite */
        assert(zizhan_vtpv_parse_cmtime_le(raw24, &us) == 0);
        zizhan_vpu_le32_put(raw24 + 12u, 0x2u);  /* Missing Valid bit */
        assert(zizhan_vtpv_parse_cmtime_le(raw24, &us) == 0);
    }

    /* 6. [Gate A P1-1] Full 64-slot frameMeta table eviction: never silently overwrites in-flight
     *    frame token; evicts oldest tag and emits Demt(FRAME_DROPPED, 0) + pending sync dfrm reply! */
    {
        const uint8_t sess_uuid[16] = {0xaa, 0xbb, 0xcc, 0xdd};
        uint8_t scratch[2048];
        MockVtHostCtx m;
        ZizhanVtPvHostIo io;
        ZizhanVtPvFrameMeta fmeta[ZIZHAN_VTPV_FRAME_META_SLOTS];
        memset(&m, 0, sizeof(m));
        memset(&io, 0, sizeof(io));
        memset(fmeta, 0, sizeof(fmeta));
        m.next_req_id = 500ULL;
        io.ctx = &m;
        io.alloc_host_req_id = mock_vt_alloc_req_id;
        io.is_stopping = mock_vt_is_stopping;
        io.enqueue_to_guest = mock_vt_enqueue;
        io.send_host_req_and_wait = mock_vt_send_req_and_wait;
        io.bounce_to_surface = mock_vt_bounce;

        for (uint32_t i = 0u; i < ZIZHAN_VTPV_FRAME_META_SLOTS; ++i) {
            const uint64_t tag = 100ULL + (uint64_t)i;
            zizhan_vtpv_frame_meta_record_with_io(
                &io, fmeta, scratch, sizeof(scratch), sess_uuid,
                tag, (int64_t)(7000 + i),
                (i == 0u) ? 0u : ZIZHAN_VTPV_DEC_FLAG_ASYNC,
                9000ULL + i, (i == 0u) ? 1 : 0);
        }
        assert(m.out_count == 0u); /* No eviction while filling slots 0..63 */

        /* 65th frame (tag=164): MUST evict oldest tag=100 (guest_frm=7000, sync_req_id=9000) */
        zizhan_vtpv_frame_meta_record_with_io(
            &io, fmeta, scratch, sizeof(scratch), sess_uuid,
            164ULL, 7064LL, ZIZHAN_VTPV_DEC_FLAG_ASYNC, 9064ULL, 0);
        assert(m.out_count == 2u); /* 1 Demt(FRAME_DROPPED, err=0) + 1 sync dfrm reply(9000) */

        ZizhanVtPvMessage pm0;
        ZizhanVtPvMessage pm1;
        assert(zizhan_vtpv_parse_message(m.out_pkts[0], m.out_lens[0], &pm0) == 0);
        assert(zizhan_vtpv_parse_message(m.out_pkts[1], m.out_lens[1], &pm1) == 0);
        int64_t dfrm_ref = 0LL;
        int32_t derr = -1;
        uint32_t dinf = 0u;
        assert(pm0.kind == ZIZHAN_VTPV_MSG_DEMT);
        assert(zizhan_vtpv_get_s64(&pm0, ZIZHAN_VTPV_KEY_FRM, &dfrm_ref) == 0 && dfrm_ref == 7000LL);
        assert(zizhan_vtpv_get_s32(&pm0, ZIZHAN_VTPV_KEY_ERR, &derr) == 0 && derr == ZIZHAN_VTPV_ERR_OK);
        assert(zizhan_vtpv_get_u32(&pm0, ZIZHAN_VTPV_KEY_INF, &dinf) == 0 &&
               dinf == ZIZHAN_VTPV_INFO_FRAME_DROPPED);
        assert(pm1.kind == ZIZHAN_VTPV_MSG_DFRM && pm1.flags == ZIZHAN_VTPV_FLAG_REPLY &&
               pm1.request_id == 9000ULL);

        ZizhanVtPvFrameMeta popped;
        assert(zizhan_vtpv_frame_meta_pop(fmeta, 100ULL, &popped) == 0);
        assert(zizhan_vtpv_frame_meta_pop(fmeta, 164ULL, &popped) == 1 &&
               popped.guest_frame_ref == 7064LL);
    }

    /* 7. [Gate A P2-3] 'fdsc' sub-dict isolation: unrelated outer extension dicts containing
     *    poisonous 'fiel'={2} or bogus 'avcC' MUST be ignored while idxk==49 SDEA dict succeeds! */
    {
        uint8_t *fdsc = (uint8_t *)calloc(1u, 4096u);
        ZizhanVpuNalState *nal = (ZizhanVpuNalState *)calloc(1u, sizeof(*nal));
        assert(fdsc && nal);

        size_t pos = 8u;
        zizhan_vtpv_be32_put(fdsc + pos, 12u);
        zizhan_vtpv_be32_put(fdsc + pos + 4u, ZIZHAN_VTPV_ATOM_MDIA);
        zizhan_vpu_le32_put(fdsc + pos + 8u, ZIZHAN_VTPV_ATOM_VIDE);
        pos += 12u;
        zizhan_vtpv_be32_put(fdsc + pos, 16u);
        zizhan_vtpv_be32_put(fdsc + pos + 4u, ZIZHAN_VTPV_ATOM_VDIM);
        zizhan_vpu_le32_put(fdsc + pos + 8u, 1920u);
        zizhan_vpu_le32_put(fdsc + pos + 12u, 1080u);
        pos += 16u;
        zizhan_vtpv_be32_put(fdsc + pos, 12u);
        zizhan_vtpv_be32_put(fdsc + pos + 4u, ZIZHAN_VTPV_ATOM_CODC);
        zizhan_vpu_le32_put(fdsc + pos + 8u, ZIZHAN_VTPV_CODEC_AVC1);
        pos += 12u;

        const size_t extn_hdr = pos;
        pos += 8u;
        const size_t outer_dict = pos;
        pos += 8u;

        /* Unrelated sub-dict (strk = "VendorPrivateMetadata") with poisonous fiel={2} */
        {
            const size_t kv_bad = pos;
            pos += 8u;
            uint8_t bp_k[128];
            const size_t klen = build_bplist_single_ascii(bp_k, sizeof(bp_k), "VendorPrivateMetadata");
            zizhan_vtpv_be32_put(fdsc + pos, (uint32_t)(8u + klen));
            zizhan_vtpv_be32_put(fdsc + pos + 4u, ZIZHAN_VTPV_ATOM_STRK);
            memcpy(fdsc + pos + 8u, bp_k, klen);
            pos += 8u + klen;

            const size_t sub_bad = pos;
            pos += 8u;
            const size_t kv_fiel = pos;
            pos += 8u;
            const size_t flen = build_bplist_single_ascii(bp_k, sizeof(bp_k), "fiel");
            zizhan_vtpv_be32_put(fdsc + pos, (uint32_t)(8u + flen));
            zizhan_vtpv_be32_put(fdsc + pos + 4u, ZIZHAN_VTPV_ATOM_STRK);
            memcpy(fdsc + pos + 8u, bp_k, flen);
            pos += 8u + flen;
            const uint8_t bad_fiel[2] = {2u, 0u};
            uint8_t bp_d[128];
            const size_t dlen = build_bplist_single_data(bp_d, sizeof(bp_d), bad_fiel, sizeof(bad_fiel));
            zizhan_vtpv_be32_put(fdsc + pos, (uint32_t)(8u + dlen));
            zizhan_vtpv_be32_put(fdsc + pos + 4u, ZIZHAN_VTPV_ATOM_DATV);
            memcpy(fdsc + pos + 8u, bp_d, dlen);
            pos += 8u + dlen;
            zizhan_vtpv_be32_put(fdsc + kv_fiel, (uint32_t)(pos - kv_fiel));
            zizhan_vtpv_be32_put(fdsc + kv_fiel + 4u, ZIZHAN_VTPV_ATOM_KEYV);
            zizhan_vtpv_be32_put(fdsc + sub_bad, (uint32_t)(pos - sub_bad));
            zizhan_vtpv_be32_put(fdsc + sub_bad + 4u, ZIZHAN_VTPV_ATOM_DICT);
            zizhan_vtpv_be32_put(fdsc + kv_bad, (uint32_t)(pos - kv_bad));
            zizhan_vtpv_be32_put(fdsc + kv_bad + 4u, ZIZHAN_VTPV_ATOM_KEYV);
        }

        /* Legitimate idxk==49 SampleDescriptionExtensionAtoms sub-dict */
        {
            const size_t kv_ok = pos;
            pos += 8u;
            zizhan_vtpv_be32_put(fdsc + pos, 10u);
            zizhan_vtpv_be32_put(fdsc + pos + 4u, ZIZHAN_VTPV_ATOM_IDXK);
            vt_le16_put(fdsc + pos + 8u, 49u);
            pos += 10u;

            const size_t sub_ok = pos;
            pos += 8u;
            const size_t kv_avcc = pos;
            pos += 8u;
            uint8_t bp_k[64];
            const size_t klen = build_bplist_single_ascii(bp_k, sizeof(bp_k), "avcC");
            zizhan_vtpv_be32_put(fdsc + pos, (uint32_t)(8u + klen));
            zizhan_vtpv_be32_put(fdsc + pos + 4u, ZIZHAN_VTPV_ATOM_STRK);
            memcpy(fdsc + pos + 8u, bp_k, klen);
            pos += 8u + klen;
            uint8_t bp_d[256];
            const size_t dlen = build_bplist_single_data(
                bp_d, sizeof(bp_d), kZizhanVpu1080pAvcC, sizeof(kZizhanVpu1080pAvcC));
            zizhan_vtpv_be32_put(fdsc + pos, (uint32_t)(8u + dlen));
            zizhan_vtpv_be32_put(fdsc + pos + 4u, ZIZHAN_VTPV_ATOM_DATV);
            memcpy(fdsc + pos + 8u, bp_d, dlen);
            pos += 8u + dlen;
            zizhan_vtpv_be32_put(fdsc + kv_avcc, (uint32_t)(pos - kv_avcc));
            zizhan_vtpv_be32_put(fdsc + kv_avcc + 4u, ZIZHAN_VTPV_ATOM_KEYV);
            zizhan_vtpv_be32_put(fdsc + sub_ok, (uint32_t)(pos - sub_ok));
            zizhan_vtpv_be32_put(fdsc + sub_ok + 4u, ZIZHAN_VTPV_ATOM_DICT);
            zizhan_vtpv_be32_put(fdsc + kv_ok, (uint32_t)(pos - kv_ok));
            zizhan_vtpv_be32_put(fdsc + kv_ok + 4u, ZIZHAN_VTPV_ATOM_KEYV);
        }

        zizhan_vtpv_be32_put(fdsc + outer_dict, (uint32_t)(pos - outer_dict));
        zizhan_vtpv_be32_put(fdsc + outer_dict + 4u, ZIZHAN_VTPV_ATOM_DICT);
        zizhan_vtpv_be32_put(fdsc + extn_hdr, (uint32_t)(pos - extn_hdr));
        zizhan_vtpv_be32_put(fdsc + extn_hdr + 4u, ZIZHAN_VTPV_ATOM_EXTN);
        zizhan_vtpv_be32_put(fdsc + 0u, (uint32_t)pos);
        zizhan_vtpv_be32_put(fdsc + 4u, ZIZHAN_VTPV_ATOM_FDSC);

        ZizhanVtPvFormatDesc parsed_fd;
        assert(zizhan_vtpv_parse_fdsc_atom(fdsc + 8u, pos - 8u, &parsed_fd, nal) == ZIZHAN_VTPV_ERR_OK);
        assert(parsed_fd.width == 1920u && parsed_fd.height == 1080u);

        free(nal);
        free(fdsc);
    }

    /* 8. [Gate A P0-2] Post-WillSleep reopen (or pre-FirstIpsc ABR 'fdsc') across resolution
     *    (128x128 -> 256x256 while output_started==0): returns stale held surfaces via Dfub,
     *    emits new 'Dpba(256x256)', pre-binds 256x256 zero-copy surfaces ahead of FirstIpsc,
     *    and decodes the very first post-wake IDR in ZERO_COPY! */
    {
        ZizhanVpuMultiLayout *ly = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly));
        ZizhanVpuMultiSession *ms = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms));
        VtMockIris2 *fw = (VtMockIris2 *)calloc(1u, sizeof(*fw));
        ZizhanVpuConfigArgs *cfg = (ZizhanVpuConfigArgs *)calloc(1u, sizeof(*cfg));
        uint8_t *scratch = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u);
        assert(ly && ms && fw && cfg && scratch);
        assert(zizhan_vpu_multi_layout_init_codec(
                   ly, 0u, ZIZHAN_VPU_CODEC_H264, 1920u, 1088u, 8u) == 0);
        fw->uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
        fw->in_ring = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_RING_BYTES);
        fw->dec_mem = (uint8_t *)calloc(1u, ly->decode_backing_bytes);
        assert(fw->uc_mem && fw->in_ring && fw->dec_mem);
        fw->ly = ly;
        fw->fw_hdr_id = 1u;
        fw->fw_pkt_id = 1u;
        fw->cur_w = 256u;
        fw->cur_h = 256u;
        zizhan_vpu_queues_init(fw->uc_mem, ZIZHAN_VPU_IOVA_BASE,
                               (volatile uint32_t *)(uintptr_t)(fw->uc_mem + ZIZHAN_IRIS_SFR_OFFSET));

        uint32_t hdr = 1u;
        uint32_t pkt = 1u;
        ZizhanVpuMultiIo io;
        memset(&io, 0, sizeof(io));
        io.uc_va = fw->uc_mem;
        io.io_header_id = &hdr;
        io.io_packet_id = &pkt;
        io.vidc_io.context = fw;
        io.vidc_io.read32 = vt_vidc_r32;
        io.vidc_io.write32 = vt_vidc_w32;
        io.vidc_io.delay_us = vt_vidc_delay;
        io.poll_pause_us = vt_vidc_delay;
        io.clean_poc = vt_clean_poc;
        io.clean_ctx = fw;
        io.cmd_poll_limit = 16u;
        io.ipsc_poll_limit = 16u;
        io.frame_poll_limit = 16u;

        /* Session was at dpbaWidth=128x128 before sleep; after sleep reopen, savedFormat is 256x256 */
        uint32_t dpba_w = 128u;
        uint32_t dpba_h = 128u;
        ZizhanVtHeldPool held;
        memset(&held, 0, sizeof(held));
        const uint8_t stale_uuid[16] = {0x77u, 0x88u};
        assert(zizhan_vtpv_held_record(&held, 501u, stale_uuid, 0) == 0);

        assert(zizhan_vpu_multi_open(
                   ms, 71u, ZIZHAN_VPU_CODEC_H264, 1920u, 1088u,
                   ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER | ZIZHAN_VPU_OPEN_FLAG_ZERO_COPY_SURFACE,
                   &io, ly) == ZIZHAN_VPU_STATUS_OK);
        cfg->abi_version = ZIZHAN_VPU_ABI_VERSION;
        cfg->session_id = 71u;
        cfg->nal_format = ZIZHAN_VPU_NAL_FMT_AVCC;
        cfg->pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
        cfg->output_order = ZIZHAN_VPU_ORDER_DECODE;
        cfg->width = 256u;
        cfg->height = 256u;
        cfg->extradata_bytes = sizeof(kZizhanVpuSampleAvcC);
        memcpy(cfg->extradata, kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC));
        assert(zizhan_vpu_multi_configure(ms, cfg, &io, ly, fw->dec_mem, NULL) == ZIZHAN_VPU_STATUS_OK);
        assert(ms->hfi.output_started == 0);

        /* P0-2 pre-FirstIpsc check triggers because savedFormat(256x256) != dpba(128x128) and output_started==0 */
        assert(cfg->width != dpba_w || cfg->height != dpba_h);
        uint8_t returned_uuids[ZIZHAN_VTPV_MAX_HELD_SURFACES * ZIZHAN_VTPV_UUID_BYTES];
        const size_t ret_cnt = zizhan_vtpv_held_drain_all(&held, returned_uuids);
        assert(ret_cnt == 1u && memcmp(returned_uuids, stale_uuid, 16u) == 0);

        const uint8_t sess_uuid[16] = {0x31u, 0x32u};
        uint8_t msg_buf[2048];
        uint8_t pls_buf[1024];
        const size_t dfub_len = zizhan_vtpv_build_dfub(
            msg_buf, sizeof(msg_buf), sess_uuid, returned_uuids, (uint32_t)ret_cnt);
        assert(dfub_len > 0u);
        dpba_w = cfg->width;
        dpba_h = cfg->height;
        const size_t dpba_len = zizhan_vtpv_build_dpba(
            msg_buf, sizeof(msg_buf), pls_buf, sizeof(pls_buf),
            sess_uuid, dpba_w, dpba_h, ZIZHAN_VPU_PIXFMT_NV12_VIDEO);
        assert(dpba_len > 0u);

        /* Bind 4x 256x256 zero-copy surfaces BEFORE FirstIpsc and decode post-wake IDR */
        const uint32_t surf_256_bytes = zizhan_vpu_h264d_raw_nv12_size(256u, 256u);
        uint32_t next_surf_iova = zizhan_vpu_align_u32(ly->iova_end + ZIZHAN_VPU_DEC_GUARD_BYTES, 4096u);
        uint8_t *surf_mem[4];
        MockZcSurface surfs[4];
        memset(surfs, 0, sizeof(surfs));
        fw->surfaces = surfs;
        fw->surface_count = 4u;
        for (uint32_t s = 0u; s < 4u; ++s) {
            surf_mem[s] = (uint8_t *)calloc(1u, surf_256_bytes);
            assert(surf_mem[s] != NULL);
            surfs[s].sid = 950u + s;
            surfs[s].bytes = surf_256_bytes;
            surfs[s].iova = next_surf_iova;
            surfs[s].pixels = surf_mem[s];
            surfs[s].holders = 1;
            surfs[s].smmu_mapped = 1;
            assert(zizhan_vpu_multi_bind_zc_slot(
                       ms, &io, ly, fw->dec_mem, surfs[s].iova, surfs[s].bytes, surfs[s].sid, NULL) ==
                   ZIZHAN_VPU_STATUS_OK);
            next_surf_iova += surf_256_bytes + ZIZHAN_VPU_DEC_GUARD_BYTES;
        }

        ZizhanVpuDecodeArgs da;
        ZizhanVpuDecodeOut dout;
        memset(&da, 0, sizeof(da));
        da.session_id = 71u;
        da.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
        da.frame_id = 1ULL;
        da.pts_us = 1000LL;
        da.bitstream_bytes = kZizhanVpuH264MultiVecs[0].avcc_bytes;
        assert(zizhan_vpu_multi_decode_frame(
                   ms, &da, kZizhanVpuH264MultiVecs[0].avcc, scratch,
                   ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u, &io, ly,
                   fw->in_ring, fw->dec_mem, NULL, 0u, &dout) == ZIZHAN_VPU_STATUS_OK);
        assert((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u);
        assert(dout.crop_width == 256u && dout.crop_height == 256u);
        assert(dout.reserved[0] >= 950ULL && dout.reserved[0] < 954ULL);
        assert(zizhan_vpu_multi_close(ms, &io, ly) == ZIZHAN_VPU_STATUS_OK);

        for (uint32_t s = 0u; s < 4u; ++s) {
            free(surf_mem[s]);
        }
        free(fw->dec_mem);
        free(fw->in_ring);
        free(fw->uc_mem);
        free(scratch);
        free(cfg);
        free(fw);
        free(ms);
        free(ly);
    }

    /* 9. [vpu05-bframe-dynres-1202 device wire fix] Real 22H374 'fdsc' wire layout:
     *    - SDEA ('idxk'=49) inner 'dict' uses 'idxk'=105 ("avcC") & 'idxk'=112 ("hvcC")
     *    - Outer 'extn' 'dict' uses 'idxk'=84 ("FullRangeVideo")
     *    - Both outer & inner 'keyv' loops carry CFString values reusing 'strk' FourCC
     *      (ASCII "AVC Coding" / "ITU_R_709_2", UTF-16BE bplist00 strings, and adversarial
     *      value strings matching known key names) plus float64 'nmbv' extensions. */
    {
        uint8_t *sbf = (uint8_t *)calloc(1u, 8192u);
        ZizhanVpuNalState *nal = (ZizhanVpuNalState *)calloc(1u, sizeof(*nal));
        assert(sbf && nal);

        /* (a) H.264 1920x1080 real 22H374 'fdsc': idxk=49->idxk=105(avcC), idxk=84(FullRange=true),
         *     FormatName="AVC Coding" ('strk'->'strk'), YCbCrMatrix UTF-16BE 'strk' value,
         *     UTF-16BE 'strk' key, and float64 GammaLevel=2.2 'nmbv'. */
        size_t pos = 8u; /* 'sbuf' header */
        const size_t fdsc_hdr = pos;
        pos += 8u;
        zizhan_vtpv_be32_put(sbf + pos, 12u);
        zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_MDIA);
        zizhan_vpu_le32_put(sbf + pos + 8u, ZIZHAN_VTPV_ATOM_VIDE);
        pos += 12u;
        zizhan_vtpv_be32_put(sbf + pos, 16u);
        zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_VDIM);
        zizhan_vpu_le32_put(sbf + pos + 8u, 1920u);
        zizhan_vpu_le32_put(sbf + pos + 12u, 1080u);
        pos += 16u;
        zizhan_vtpv_be32_put(sbf + pos, 12u);
        zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_CODC);
        zizhan_vpu_le32_put(sbf + pos + 8u, ZIZHAN_VTPV_CODEC_AVC1);
        pos += 12u;

        const size_t extn_hdr = pos;
        pos += 8u;
        const size_t odict_hdr = pos;
        pos += 8u;

        /* Extension 1: 'strk'("FormatName") -> 'strk'("AVC Coding") */
        {
            const size_t kv = pos;
            pos += 8u;
            uint8_t bpk[128];
            uint8_t bpv[128];
            const size_t kl = build_bplist_single_ascii(bpk, sizeof(bpk), "FormatName");
            const size_t vl = build_bplist_single_ascii(bpv, sizeof(bpv), "AVC Coding");
            zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + kl));
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_STRK);
            memcpy(sbf + pos + 8u, bpk, kl);
            pos += 8u + kl;
            zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + vl));
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_STRK);
            memcpy(sbf + pos + 8u, bpv, vl);
            pos += 8u + vl;
            zizhan_vtpv_be32_put(sbf + kv, (uint32_t)(pos - kv));
            zizhan_vtpv_be32_put(sbf + kv + 4u, ZIZHAN_VTPV_ATOM_KEYV);
        }

        /* Extension 2: 'idxk'=21 (YCbCrMatrix) -> UTF-16BE 'strk' value */
        {
            const size_t kv = pos;
            pos += 8u;
            zizhan_vtpv_be32_put(sbf + pos, 10u);
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_IDXK);
            vt_le16_put(sbf + pos + 8u, 21u);
            pos += 10u;
            const uint16_t u16_val[4] = {0x89c6u, 0x9891u, 0x0037u, 0x0030u};
            uint8_t bp_u16[128];
            const size_t ulen = build_bplist_single_utf16be(bp_u16, sizeof(bp_u16), u16_val, 4u);
            zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + ulen));
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_STRK);
            memcpy(sbf + pos + 8u, bp_u16, ulen);
            pos += 8u + ulen;
            zizhan_vtpv_be32_put(sbf + kv, (uint32_t)(pos - kv));
            zizhan_vtpv_be32_put(sbf + kv + 4u, ZIZHAN_VTPV_ATOM_KEYV);
        }

        /* Extension 3: UTF-16BE 'strk' unknown key -> ASCII 'strk' value ("ITU_R_709_2") */
        {
            const size_t kv = pos;
            pos += 8u;
            const uint16_t u16_key[2] = {0x6d4bu, 0x8bd5u};
            uint8_t bpk[128];
            uint8_t bpv[128];
            const size_t kl = build_bplist_single_utf16be(bpk, sizeof(bpk), u16_key, 2u);
            const size_t vl = build_bplist_single_ascii(bpv, sizeof(bpv), "ITU_R_709_2");
            zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + kl));
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_STRK);
            memcpy(sbf + pos + 8u, bpk, kl);
            pos += 8u + kl;
            zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + vl));
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_STRK);
            memcpy(sbf + pos + 8u, bpv, vl);
            pos += 8u + vl;
            zizhan_vtpv_be32_put(sbf + kv, (uint32_t)(pos - kv));
            zizhan_vtpv_be32_put(sbf + kv + 4u, ZIZHAN_VTPV_ATOM_KEYV);
        }

        /* Extension 4: 'strk'("CVImageBufferGammaLevel") -> float64 'nmbv'(2.2) */
        {
            const size_t kv = pos;
            pos += 8u;
            uint8_t bpk[128];
            uint8_t bpf[128];
            const size_t kl = build_bplist_single_ascii(bpk, sizeof(bpk), "CVImageBufferGammaLevel");
            const size_t fl = build_bplist_single_f64_bits(bpf, sizeof(bpf), 0x400199999999999aULL);
            zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + kl));
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_STRK);
            memcpy(sbf + pos + 8u, bpk, kl);
            pos += 8u + kl;
            zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + fl));
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_NMBV);
            memcpy(sbf + pos + 8u, bpf, fl);
            pos += 8u + fl;
            zizhan_vtpv_be32_put(sbf + kv, (uint32_t)(pos - kv));
            zizhan_vtpv_be32_put(sbf + kv + 4u, ZIZHAN_VTPV_ATOM_KEYV);
        }

        /* Extension 5: 'idxk'=84 ("FullRangeVideo") -> 'bulv'(true) */
        {
            const size_t kv = pos;
            pos += 8u;
            zizhan_vtpv_be32_put(sbf + pos, 10u);
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_IDXK);
            vt_le16_put(sbf + pos + 8u, 84u /* FullRangeVideo */);
            pos += 10u;
            uint8_t bpb[128];
            ZizhanVtPlistWriter bpw;
            zizhan_vtpv_bplist_writer_init(&bpw, bpb, sizeof(bpb));
            const size_t bl = zizhan_vtpv_bplist_finish(&bpw, zizhan_vtpv_bplist_add_bool(&bpw, 1));
            zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + bl));
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_BULV);
            memcpy(sbf + pos + 8u, bpb, bl);
            pos += 8u + bl;
            zizhan_vtpv_be32_put(sbf + kv, (uint32_t)(pos - kv));
            zizhan_vtpv_be32_put(sbf + kv + 4u, ZIZHAN_VTPV_ATOM_KEYV);
        }

        /* Extension 6: 'idxk'=49 (SDEA) -> inner 'dict' with UTF-16 'strk' value + 'idxk'=105 (avcC) */
        {
            const size_t kv_sdea = pos;
            pos += 8u;
            zizhan_vtpv_be32_put(sbf + pos, 10u);
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_IDXK);
            vt_le16_put(sbf + pos + 8u, 49u /* SampleDescriptionExtensionAtoms */);
            pos += 10u;

            const size_t idict = pos;
            pos += 8u;

            /* Inner benign entry with 'strk' key + UTF-16BE 'strk' value */
            {
                const size_t ikv = pos;
                pos += 8u;
                uint8_t bpk[128];
                uint8_t bpv[128];
                const uint16_t u16_inner[2] = {0x5185u, 0x5d4cu};
                const size_t kl = build_bplist_single_ascii(bpk, sizeof(bpk), "VendorNote");
                const size_t vl = build_bplist_single_utf16be(bpv, sizeof(bpv), u16_inner, 2u);
                zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + kl));
                zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_STRK);
                memcpy(sbf + pos + 8u, bpk, kl);
                pos += 8u + kl;
                zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + vl));
                zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_STRK);
                memcpy(sbf + pos + 8u, bpv, vl);
                pos += 8u + vl;
                zizhan_vtpv_be32_put(sbf + ikv, (uint32_t)(pos - ikv));
                zizhan_vtpv_be32_put(sbf + ikv + 4u, ZIZHAN_VTPV_ATOM_KEYV);
            }

            /* Inner 'idxk'=105 ("avcC") -> 'datv'(kZizhanVpu1080pAvcC) */
            {
                const size_t ikv = pos;
                pos += 8u;
                zizhan_vtpv_be32_put(sbf + pos, 10u);
                zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_IDXK);
                vt_le16_put(sbf + pos + 8u, 105u /* "avcC" in 22H374 sIndexedKeys */);
                pos += 10u;
                uint8_t bpd[512];
                const size_t dl = build_bplist_single_data(
                    bpd, sizeof(bpd), kZizhanVpu1080pAvcC, sizeof(kZizhanVpu1080pAvcC));
                zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + dl));
                zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_DATV);
                memcpy(sbf + pos + 8u, bpd, dl);
                pos += 8u + dl;
                zizhan_vtpv_be32_put(sbf + ikv, (uint32_t)(pos - ikv));
                zizhan_vtpv_be32_put(sbf + ikv + 4u, ZIZHAN_VTPV_ATOM_KEYV);
            }

            zizhan_vtpv_be32_put(sbf + idict, (uint32_t)(pos - idict));
            zizhan_vtpv_be32_put(sbf + idict + 4u, ZIZHAN_VTPV_ATOM_DICT);
            zizhan_vtpv_be32_put(sbf + kv_sdea, (uint32_t)(pos - kv_sdea));
            zizhan_vtpv_be32_put(sbf + kv_sdea + 4u, ZIZHAN_VTPV_ATOM_KEYV);
        }

        zizhan_vtpv_be32_put(sbf + odict_hdr, (uint32_t)(pos - odict_hdr));
        zizhan_vtpv_be32_put(sbf + odict_hdr + 4u, ZIZHAN_VTPV_ATOM_DICT);
        zizhan_vtpv_be32_put(sbf + extn_hdr, (uint32_t)(pos - extn_hdr));
        zizhan_vtpv_be32_put(sbf + extn_hdr + 4u, ZIZHAN_VTPV_ATOM_EXTN);
        zizhan_vtpv_be32_put(sbf + fdsc_hdr, (uint32_t)(pos - fdsc_hdr));
        zizhan_vtpv_be32_put(sbf + fdsc_hdr + 4u, ZIZHAN_VTPV_ATOM_FDSC);

        const size_t sdat_sz = 8u + kZizhanVpuH264_1080pVecs[0].sample_bytes;
        zizhan_vtpv_be32_put(sbf + pos, (uint32_t)sdat_sz);
        zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_SDAT);
        memcpy(sbf + pos + 8u, kZizhanVpuH264_1080pVecs[0].sample,
               kZizhanVpuH264_1080pVecs[0].sample_bytes);
        pos += sdat_sz;
        zizhan_vtpv_be32_put(sbf + 0u, (uint32_t)pos);
        zizhan_vtpv_be32_put(sbf + 4u, ZIZHAN_VTPV_ATOM_SBUF);

        ZizhanVtPvSampleBuf psb;
        assert(zizhan_vtpv_parse_sbuf_ex(sbf, pos, &psb, nal) == ZIZHAN_VTPV_ERR_OK);
        assert(psb.has_fdsc == 1);
        assert(psb.fdsc.abi_codec == ZIZHAN_VPU_CODEC_H264);
        assert(psb.fdsc.width == 1920u && psb.fdsc.height == 1080u);
        assert(psb.fdsc.pixel_format == ZIZHAN_VPU_PIXFMT_NV12_FULL);
        assert(psb.fdsc.extradata_bytes == sizeof(kZizhanVpu1080pAvcC));

        /* (b) HEVC 1280x720 real 22H374 'fdsc': idxk=49->idxk=112(hvcC), idxk=84(FullRange=false),
         *     plus adversarial 'strk' values ("FullRangeVideo" / "hvcC") on unrelated keys that
         *     MUST NOT overwrite kstr when gated by has_key! */
        memset(sbf, 0, 8192u);
        pos = 8u;
        const size_t h_fdsc = pos;
        pos += 8u;
        zizhan_vtpv_be32_put(sbf + pos, 12u);
        zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_MDIA);
        zizhan_vpu_le32_put(sbf + pos + 8u, ZIZHAN_VTPV_ATOM_VIDE);
        pos += 12u;
        zizhan_vtpv_be32_put(sbf + pos, 16u);
        zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_VDIM);
        zizhan_vpu_le32_put(sbf + pos + 8u, 1280u);
        zizhan_vpu_le32_put(sbf + pos + 12u, 720u);
        pos += 16u;
        zizhan_vtpv_be32_put(sbf + pos, 12u);
        zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_CODC);
        zizhan_vpu_le32_put(sbf + pos + 8u, ZIZHAN_VTPV_CODEC_HVC1);
        pos += 12u;

        const size_t h_extn = pos;
        pos += 8u;
        const size_t h_odict = pos;
        pos += 8u;

        /* Unrelated key 'idxk'=99 with 'strk'("FullRangeVideo") + 'bulv'(true): MUST NOT spoof! */
        {
            const size_t kv = pos;
            pos += 8u;
            zizhan_vtpv_be32_put(sbf + pos, 10u);
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_IDXK);
            vt_le16_put(sbf + pos + 8u, 99u);
            pos += 10u;
            uint8_t bpv[128];
            uint8_t bpb[128];
            const size_t vl = build_bplist_single_ascii(bpv, sizeof(bpv), "FullRangeVideo");
            ZizhanVtPlistWriter bpw;
            zizhan_vtpv_bplist_writer_init(&bpw, bpb, sizeof(bpb));
            const size_t bl = zizhan_vtpv_bplist_finish(&bpw, zizhan_vtpv_bplist_add_bool(&bpw, 1));
            zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + vl));
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_STRK);
            memcpy(sbf + pos + 8u, bpv, vl);
            pos += 8u + vl;
            zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + bl));
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_BULV);
            memcpy(sbf + pos + 8u, bpb, bl);
            pos += 8u + bl;
            zizhan_vtpv_be32_put(sbf + kv, (uint32_t)(pos - kv));
            zizhan_vtpv_be32_put(sbf + kv + 4u, ZIZHAN_VTPV_ATOM_KEYV);
        }

        /* Real 'idxk'=84 ("FullRangeVideo") -> 'bulv'(false) */
        {
            const size_t kv = pos;
            pos += 8u;
            zizhan_vtpv_be32_put(sbf + pos, 10u);
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_IDXK);
            vt_le16_put(sbf + pos + 8u, 84u);
            pos += 10u;
            uint8_t bpb[128];
            ZizhanVtPlistWriter bpw;
            zizhan_vtpv_bplist_writer_init(&bpw, bpb, sizeof(bpb));
            const size_t bl = zizhan_vtpv_bplist_finish(&bpw, zizhan_vtpv_bplist_add_bool(&bpw, 0));
            zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + bl));
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_BULV);
            memcpy(sbf + pos + 8u, bpb, bl);
            pos += 8u + bl;
            zizhan_vtpv_be32_put(sbf + kv, (uint32_t)(pos - kv));
            zizhan_vtpv_be32_put(sbf + kv + 4u, ZIZHAN_VTPV_ATOM_KEYV);
        }

        /* 'idxk'=49 (SDEA) -> inner 'idxk'=112 ("hvcC") + unrelated 'idxk'=200 with 'strk'("hvcC") */
        {
            const size_t kv_sdea = pos;
            pos += 8u;
            zizhan_vtpv_be32_put(sbf + pos, 10u);
            zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_IDXK);
            vt_le16_put(sbf + pos + 8u, 49u);
            pos += 10u;

            const size_t idict = pos;
            pos += 8u;
            {
                const size_t ikv = pos;
                pos += 8u;
                zizhan_vtpv_be32_put(sbf + pos, 10u);
                zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_IDXK);
                vt_le16_put(sbf + pos + 8u, 112u /* "hvcC" in 22H374 sIndexedKeys */);
                pos += 10u;
                uint8_t bpd[512];
                const size_t dl = build_bplist_single_data(
                    bpd, sizeof(bpd), kZizhanVpu720pBframeHvcC, sizeof(kZizhanVpu720pBframeHvcC));
                zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + dl));
                zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_DATV);
                memcpy(sbf + pos + 8u, bpd, dl);
                pos += 8u + dl;
                zizhan_vtpv_be32_put(sbf + ikv, (uint32_t)(pos - ikv));
                zizhan_vtpv_be32_put(sbf + ikv + 4u, ZIZHAN_VTPV_ATOM_KEYV);
            }
            {
                /* Unrelated inner key 'idxk'=200 with 'strk'("hvcC") + bogus 4B 'datv': MUST NOT clobber! */
                const size_t ikv = pos;
                pos += 8u;
                zizhan_vtpv_be32_put(sbf + pos, 10u);
                zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_IDXK);
                vt_le16_put(sbf + pos + 8u, 200u);
                pos += 10u;
                uint8_t bpv[128];
                uint8_t bpd[128];
                const uint8_t bogus[4] = {0xffu, 0xffu, 0xffu, 0xffu};
                const size_t vl = build_bplist_single_ascii(bpv, sizeof(bpv), "hvcC");
                const size_t dl = build_bplist_single_data(bpd, sizeof(bpd), bogus, sizeof(bogus));
                zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + vl));
                zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_STRK);
                memcpy(sbf + pos + 8u, bpv, vl);
                pos += 8u + vl;
                zizhan_vtpv_be32_put(sbf + pos, (uint32_t)(8u + dl));
                zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_DATV);
                memcpy(sbf + pos + 8u, bpd, dl);
                pos += 8u + dl;
                zizhan_vtpv_be32_put(sbf + ikv, (uint32_t)(pos - ikv));
                zizhan_vtpv_be32_put(sbf + ikv + 4u, ZIZHAN_VTPV_ATOM_KEYV);
            }
            zizhan_vtpv_be32_put(sbf + idict, (uint32_t)(pos - idict));
            zizhan_vtpv_be32_put(sbf + idict + 4u, ZIZHAN_VTPV_ATOM_DICT);
            zizhan_vtpv_be32_put(sbf + kv_sdea, (uint32_t)(pos - kv_sdea));
            zizhan_vtpv_be32_put(sbf + kv_sdea + 4u, ZIZHAN_VTPV_ATOM_KEYV);
        }

        zizhan_vtpv_be32_put(sbf + h_odict, (uint32_t)(pos - h_odict));
        zizhan_vtpv_be32_put(sbf + h_odict + 4u, ZIZHAN_VTPV_ATOM_DICT);
        zizhan_vtpv_be32_put(sbf + h_extn, (uint32_t)(pos - h_extn));
        zizhan_vtpv_be32_put(sbf + h_extn + 4u, ZIZHAN_VTPV_ATOM_EXTN);
        zizhan_vtpv_be32_put(sbf + h_fdsc, (uint32_t)(pos - h_fdsc));
        zizhan_vtpv_be32_put(sbf + h_fdsc + 4u, ZIZHAN_VTPV_ATOM_FDSC);

        const size_t hsdat = 8u + kZizhanVpuHevc_720pBframeVecs[0].sample_bytes;
        zizhan_vtpv_be32_put(sbf + pos, (uint32_t)hsdat);
        zizhan_vtpv_be32_put(sbf + pos + 4u, ZIZHAN_VTPV_ATOM_SDAT);
        memcpy(sbf + pos + 8u, kZizhanVpuHevc_720pBframeVecs[0].sample,
               kZizhanVpuHevc_720pBframeVecs[0].sample_bytes);
        pos += hsdat;
        zizhan_vtpv_be32_put(sbf + 0u, (uint32_t)pos);
        zizhan_vtpv_be32_put(sbf + 4u, ZIZHAN_VTPV_ATOM_SBUF);

        assert(zizhan_vtpv_parse_sbuf_ex(sbf, pos, &psb, nal) == ZIZHAN_VTPV_ERR_OK);
        assert(psb.has_fdsc == 1);
        assert(psb.fdsc.abi_codec == ZIZHAN_VPU_CODEC_HEVC);
        assert(psb.fdsc.width == 1280u && psb.fdsc.height == 720u);
        assert(psb.fdsc.pixel_format == ZIZHAN_VPU_PIXFMT_NV12_VIDEO);
        assert(psb.fdsc.extradata_bytes == sizeof(kZizhanVpu720pBframeHvcC));

        /* (c) Negative control: corrupt first 'strk' key bplist magic still returns -12909 */
        {
            uint8_t bad_fdsc[256];
            memset(bad_fdsc, 0, sizeof(bad_fdsc));
            size_t bpos = 8u;
            zizhan_vtpv_be32_put(bad_fdsc + bpos, 12u);
            zizhan_vtpv_be32_put(bad_fdsc + bpos + 4u, ZIZHAN_VTPV_ATOM_MDIA);
            zizhan_vpu_le32_put(bad_fdsc + bpos + 8u, ZIZHAN_VTPV_ATOM_VIDE);
            bpos += 12u;
            zizhan_vtpv_be32_put(bad_fdsc + bpos, 16u);
            zizhan_vtpv_be32_put(bad_fdsc + bpos + 4u, ZIZHAN_VTPV_ATOM_VDIM);
            zizhan_vpu_le32_put(bad_fdsc + bpos + 8u, 128u);
            zizhan_vpu_le32_put(bad_fdsc + bpos + 12u, 128u);
            bpos += 16u;
            zizhan_vtpv_be32_put(bad_fdsc + bpos, 12u);
            zizhan_vtpv_be32_put(bad_fdsc + bpos + 4u, ZIZHAN_VTPV_ATOM_CODC);
            zizhan_vpu_le32_put(bad_fdsc + bpos + 8u, ZIZHAN_VTPV_CODEC_AVC1);
            bpos += 12u;
            const size_t bext = bpos;
            bpos += 8u;
            const size_t bdict = bpos;
            bpos += 8u;
            const size_t bkv = bpos;
            bpos += 8u;
            zizhan_vtpv_be32_put(bad_fdsc + bpos, 16u);
            zizhan_vtpv_be32_put(bad_fdsc + bpos + 4u, ZIZHAN_VTPV_ATOM_STRK);
            memcpy(bad_fdsc + bpos + 8u, "NOTPLIST", 8u);
            bpos += 16u;
            zizhan_vtpv_be32_put(bad_fdsc + bkv, (uint32_t)(bpos - bkv));
            zizhan_vtpv_be32_put(bad_fdsc + bkv + 4u, ZIZHAN_VTPV_ATOM_KEYV);
            zizhan_vtpv_be32_put(bad_fdsc + bdict, (uint32_t)(bpos - bdict));
            zizhan_vtpv_be32_put(bad_fdsc + bdict + 4u, ZIZHAN_VTPV_ATOM_DICT);
            zizhan_vtpv_be32_put(bad_fdsc + bext, (uint32_t)(bpos - bext));
            zizhan_vtpv_be32_put(bad_fdsc + bext + 4u, ZIZHAN_VTPV_ATOM_EXTN);
            zizhan_vtpv_be32_put(bad_fdsc + 0u, (uint32_t)bpos);
            zizhan_vtpv_be32_put(bad_fdsc + 4u, ZIZHAN_VTPV_ATOM_FDSC);

            ZizhanVtPvFormatDesc bad_out;
            assert(zizhan_vtpv_parse_fdsc_atom(bad_fdsc + 8u, bpos - 8u, &bad_out, nal) ==
                   ZIZHAN_VTPV_ERR_BAD_DATA);
        }

        free(nal);
        free(sbf);
    }
}

/* =========================================================================
 * 12. [VPU-05 R2] Stage 1 16-Frame Delayed Internal Release (idx=0 -12911)
 *     + DYN_DPB[index] Out-of-Order Zero-Copy Slot Pinning (idx=6 -12911)
 *     + Orphan Frame 'Dfub' Return
 * ========================================================================= */

static void test_vpu05_r2_stage1_delayed_rel_and_dyn_dpb_slot_pinning(void) {
    ZizhanVpuMultiLayout *ly = (ZizhanVpuMultiLayout *)calloc(1u, sizeof(*ly));
    ZizhanVpuMultiSession *ms = (ZizhanVpuMultiSession *)calloc(1u, sizeof(*ms));
    VtMockIris2 *fw = (VtMockIris2 *)calloc(1u, sizeof(*fw));
    uint8_t *scratch = (uint8_t *)calloc(1u, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u);
    assert(ly && ms && fw && scratch);

    /* Match ZizhanVtParavirt openAndConfigureVpuSession: 1920x1088 arena, 128x128 initial cfg */
    assert(zizhan_vpu_multi_layout_init_codec(
               ly, 0u, ZIZHAN_VPU_CODEC_H264, ZIZHAN_VPU_MAX_WIDTH, ZIZHAN_VPU_MAX_HEIGHT, 8u) == 0);
    fw->uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
    fw->in_ring = (uint8_t *)calloc(1u, ly->input_backing_bytes);
    fw->dec_mem = (uint8_t *)calloc(1u, ly->decode_backing_bytes);
    assert(fw->uc_mem && fw->in_ring && fw->dec_mem);

    /* 6-surface CVPixelBufferPool matching 22H374 Stage 1 */
    MockZcSurface surfs[6];
    memset(surfs, 0, sizeof(surfs));
    uint32_t zc_iova = ly->iova_end + ZIZHAN_VPU_DEC_GUARD_BYTES;
    for (uint32_t s = 0u; s < 6u; ++s) {
        surfs[s].sid = 600u + s;
        surfs[s].bytes = 24576u;
        surfs[s].iova = zc_iova;
        surfs[s].pixels = (uint8_t *)calloc(1u, surfs[s].bytes);
        assert(surfs[s].pixels != NULL);
        surfs[s].holders = 1;
        surfs[s].smmu_mapped = 1;
        memset(surfs[s].uuid, (int)(0x90u + s), 16u);
        zc_iova += surfs[s].bytes + ZIZHAN_VPU_DEC_GUARD_BYTES;
    }

    fw->ly = ly;
    fw->surfaces = surfs;
    fw->surface_count = 6u;
    fw->fw_hdr_id = 1u;
    fw->fw_pkt_id = 1u;
    fw->cur_w = 128u;
    fw->cur_h = 128u;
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
    io.vidc_io.read32 = vt_vidc_r32;
    io.vidc_io.write32 = vt_vidc_w32;
    io.vidc_io.delay_us = vt_vidc_delay;
    io.poll_pause_us = vt_vidc_delay;
    io.clean_poc = vt_clean_poc;
    io.clean_ctx = fw;
    io.cmd_poll_limit = 16u;
    io.ipsc_poll_limit = 16u;
    io.frame_poll_limit = 16u;

    assert(zizhan_vpu_multi_open(
               ms, 77u, ZIZHAN_VPU_CODEC_H264, ZIZHAN_VPU_MAX_WIDTH, ZIZHAN_VPU_MAX_HEIGHT,
               ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER | ZIZHAN_VPU_OPEN_FLAG_ZERO_COPY_SURFACE,
               &io, ly) == ZIZHAN_VPU_STATUS_OK);
    ZizhanVpuConfigArgs *cfg = (ZizhanVpuConfigArgs *)calloc(1u, sizeof(*cfg));
    assert(cfg != NULL);
    cfg->abi_version = ZIZHAN_VPU_ABI_VERSION;
    cfg->session_id = 77u;
    cfg->nal_format = ZIZHAN_VPU_NAL_FMT_AVCC;
    cfg->output_order = ZIZHAN_VPU_ORDER_DECODE;
    cfg->pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
    cfg->width = 128u;
    cfg->height = 128u;
    cfg->extradata_bytes = sizeof(kZizhanVpuSampleAvcC);
    memcpy(cfg->extradata, kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC));
    assert(zizhan_vpu_multi_configure(ms, cfg, &io, ly, fw->dec_mem, NULL) == ZIZHAN_VPU_STATUS_OK);
    free(cfg);

    /* Prefetch initial 4 ZC surfaces S0..S3 before idx=0 (FirstIpsc) & record pinned slots */
    uint32_t pinned_slot[6] = {
        0xffffffffu, 0xffffffffu, 0xffffffffu, 0xffffffffu, 0xffffffffu, 0xffffffffu
    };
    uint32_t free_pool[6] = {4u, 5u, 0u, 0u, 0u, 0u};
    uint32_t free_cnt = 2u;
    uint32_t guest_held_idx = 0xffffffffu; /* Simulates B-frame / async display holding 1 surface out of order */
    for (uint32_t s = 0u; s < 4u; ++s) {
        assert(zizhan_vpu_multi_bind_zc_slot(
                   ms, &io, ly, fw->dec_mem,
                   surfs[s].iova, surfs[s].bytes, surfs[s].sid, &pinned_slot[s]) ==
               ZIZHAN_VPU_STATUS_OK);
    }

    /* Prime 1 ready_fifo frame (ASYNC submit without popping) so >= 2 PORT_RAW slots are free
     * simultaneously — exact Round 2 idx=1..6 & B-frame reorder condition that triggered
     * DYN_DPB[index] / VBUF_TRACK duplicate-IOVA HFI_ERR_SESSION (-12911)! */
    {
        ZizhanVpuDecodeArgs da0;
        ZizhanVpuDecodeOut dout0;
        memset(&da0, 0, sizeof(da0));
        da0.session_id = 77u;
        da0.flags = ZIZHAN_VPU_DEC_FLAG_ASYNC;
        da0.frame_id = 1ULL;
        da0.pts_us = 0LL;
        da0.bitstream_bytes = kZizhanVpuH264MultiVecs[0].avcc_bytes;
        /* Temporarily hold output inside ready_fifo by queuing f=0 & f=1 before popping f=0:
         * f=0 brings up FirstIpsc (verifying delayed internal release does NOT time out!) and pops f=0;
         * then push 2 frames directly into firmware before popping so ready_count == 1 persists! */
        const int vrc0 = zizhan_vpu_multi_decode_frame(
            ms, &da0, kZizhanVpuH264MultiVecs[0].avcc, scratch,
            ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u, &io, ly,
            fw->in_ring, fw->dec_mem, NULL, 0u, &dout0);
        assert(vrc0 == ZIZHAN_VPU_STATUS_OK);
        assert(dout0.out_frame_id == 1ULL);
        uint32_t p0 = 0xffffffffu;
        for (uint32_t s = 0u; s < 6u; ++s) {
            if (surfs[s].sid == (uint32_t)dout0.reserved[0]) {
                p0 = s;
                break;
            }
        }
        assert(p0 == 0u);
        guest_held_idx = p0;
        const uint32_t ns0 = free_pool[--free_cnt]; /* S5 -> new slot 4! Now slot 0 stays idle with DYN_DPB[0]=S0! */
        assert(zizhan_vpu_multi_bind_zc_slot(
                   ms, &io, ly, fw->dec_mem,
                   surfs[ns0].iova, surfs[ns0].bytes, surfs[ns0].sid, &pinned_slot[ns0]) ==
               ZIZHAN_VPU_STATUS_OK);
    }

    /* Run remaining 15 frames (f=1..15) of Stage 1 with out-of-order Guest surface recycling:
     *   - Slot 0..5 are pinned 1:1 to S0..S5 across all 16 frames even when multiple slots are free!
     *   - Previously, recycling S0/S3 while another slot was free bound S_k onto a mismatched b.index,
     *     triggering VBUF_TRACK duplicate IOVA -> HFI_ERR_SESSION -> -12911 at idx=6 & close FAULT! */
    for (uint32_t f = 1u; f < 16u; ++f) {
        const ZizhanVpuTestFrameVec *tv = &kZizhanVpuH264MultiVecs[f % 8u];
        ZizhanVpuDecodeArgs da;
        ZizhanVpuDecodeOut dout;
        memset(&da, 0, sizeof(da));
        da.session_id = 77u;
        da.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
        da.frame_id = 1ULL + f;
        da.pts_us = (int64_t)f * 1000LL;
        da.bitstream_bytes = tv->avcc_bytes;
        const int vrc = zizhan_vpu_multi_decode_frame(
            ms, &da, tv->avcc, scratch, ZIZHAN_VPU_INPUT_SLOT_BYTES + 4096u,
            &io, ly, fw->in_ring, fw->dec_mem, NULL, 0u, &dout);
        assert(zizhan_vtpv_status_to_vt_err(vrc) == ZIZHAN_VTPV_ERR_OK);
        assert(vrc == ZIZHAN_VPU_STATUS_OK);
        assert((dout.out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u);
        assert(dout.out_frame_id == 1ULL + f);

        uint32_t popped_idx = 0xffffffffu;
        for (uint32_t s = 0u; s < 6u; ++s) {
            if (surfs[s].sid == (uint32_t)dout.reserved[0]) {
                popped_idx = s;
                break;
            }
        }
        assert(popped_idx < 6u);
        assert(surfs[popped_idx].pixels[0] == tv->exp_y);

        /* Hold odd/reference surface for 1 extra frame so Guest recycles surfaces out of slot order! */
        if (guest_held_idx != 0xffffffffu) {
            free_pool[free_cnt++] = guest_held_idx;
        }
        guest_held_idx = popped_idx;

        /* Replenish from LIFO top of free_pool & verify stable 1:1 b.index pinning! */
        assert(free_cnt > 0u);
        const uint32_t next_s = free_pool[--free_cnt];
        uint32_t chosen_slot = 0xffffffffu;
        assert(zizhan_vpu_multi_bind_zc_slot(
                   ms, &io, ly, fw->dec_mem,
                   surfs[next_s].iova, surfs[next_s].bytes, surfs[next_s].sid, &chosen_slot) ==
               ZIZHAN_VPU_STATUS_OK);
        if (pinned_slot[next_s] == 0xffffffffu) {
            pinned_slot[next_s] = chosen_slot;
        } else {
            assert(chosen_slot == pinned_slot[next_s]);
        }
    }

    /* Clean session close MUST return ZIZHAN_VPU_STATUS_OK (0 close FAULT -> PM_OFF auto=1!) */
    assert(zizhan_vpu_multi_close(ms, &io, ly) == ZIZHAN_VPU_STATUS_OK);
    assert(ms->hfi.session_closed == 1 && ms->hfi.session_error == 0);

    /* Verify orphan decoded frame (frame_meta already retired) returns ZC surface via 'Dfub'
     * with 0 bogus 'Demt(guest_frame_ref = out_frame_id)'! */
    {
        MockVtHostCtx m;
        memset(&m, 0, sizeof(m));
        m.next_req_id = 300ULL;
        const ZizhanVtPvHostIo hio = {
            &m, mock_vt_alloc_req_id, mock_vt_is_stopping,
            mock_vt_enqueue, mock_vt_send_req_and_wait, mock_vt_bounce
        };
        ZizhanVtHeldPool held;
        ZizhanVtPvFrameMeta fmeta[ZIZHAN_VTPV_FRAME_META_SLOTS];
        uint8_t msg_scratch[1024];
        const uint8_t sess_uuid[16] = {0x11u, 0x22u, 0x33u, 0x44u};
        const uint8_t orphan_uuid[16] = {0xdeu, 0xadu, 0xbeu, 0xefu};
        memset(&held, 0, sizeof(held));
        memset(fmeta, 0, sizeof(fmeta));
        assert(zizhan_vtpv_held_record(&held, 600u, orphan_uuid, 1) == 0);

        ZizhanVpuDecodeOut orphan_dec;
        memset(&orphan_dec, 0, sizeof(orphan_dec));
        orphan_dec.out_flags = ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT | ZIZHAN_VPU_OUT_FLAG_ZERO_COPY;
        orphan_dec.out_frame_id = 1ULL; /* Not in fmeta! */
        orphan_dec.reserved[0] = 600u;

        assert(zizhan_vtpv_emit_decoded_output(
                   &hio, &held, fmeta, msg_scratch, sizeof(msg_scratch), sess_uuid, &orphan_dec) ==
               ZIZHAN_VTPV_ERR_OK);
        assert(zizhan_vtpv_held_count(&held) == 0u);
        assert(m.out_count == 1u); /* Strictly 1 'Dfub', 0 bogus 'Demt'! */
        ZizhanVtPvMessage pm;
        assert(zizhan_vtpv_parse_message(m.out_pkts[0], m.out_lens[0], &pm) == 0);
        assert(pm.kind == ZIZHAN_VTPV_MSG_DFUB);
    }

    for (uint32_t s = 0u; s < 6u; ++s) {
        free(surfs[s].pixels);
    }
    free(fw->dec_mem);
    free(fw->in_ring);
    free(fw->uc_mem);
    free(scratch);
    free(fw);
    free(ms);
    free(ly);
}

static void test_vtpv_default_on_optout_and_probe_yield_gate(void) {
    /* 1. Default omitted boot-args -> ON (= 1), including explicit zizhan_vpu_probe=0 */
    assert(zizhan_vtpv_driver_gate(0, 0u, 0, 0u, 0, 0u) == 1);
    assert(zizhan_vtpv_driver_gate(0, 0u, 0, 0u, 1, 0u) == 1);
    assert(zizhan_vtpv_driver_gate(1, 1u, 0, 0u, 0, 0u) == 1);
    assert(zizhan_vtpv_driver_gate(0, 0u, 1, 1u, 0, 0u) == 1);
    assert(zizhan_vtpv_driver_gate(1, 1u, 1, 1u, 0, 0u) == 1);

    /* 2. Explicit zizhan_vpu_vt=0 (or invalid != 1) -> OFF (= 0) even if zizhan_vpu_service=1 */
    assert(zizhan_vtpv_driver_gate(1, 0u, 0, 0u, 0, 0u) == 0);
    assert(zizhan_vtpv_driver_gate(1, 0u, 1, 1u, 0, 0u) == 0);
    assert(zizhan_vtpv_driver_gate(1, 2u, 0, 0u, 0, 0u) == 0);
    assert(zizhan_vtpv_driver_gate(1, 0xffffffffu, 1, 1u, 0, 0u) == 0);

    /* 3. Explicit zizhan_vpu_service=0 -> cleanly disables VT paravirt (even if zizhan_vpu_vt=1) */
    assert(zizhan_vtpv_driver_gate(0, 0u, 1, 0u, 0, 0u) == 0);
    assert(zizhan_vtpv_driver_gate(1, 1u, 1, 0u, 0, 0u) == 0);
    assert(zizhan_vtpv_driver_gate(0, 0u, 1, 2u, 0, 0u) == 0);

    /* 4. zizhan_vpu_probe != 0 (e.g. probe=1..5) without explicit zizhan_vpu_service=1 -> OFF (= 0) */
    for (uint32_t p = 1u; p <= 6u; ++p) {
        assert(zizhan_vtpv_driver_gate(0, 0u, 0, 0u, 1, p) == 0);
        assert(zizhan_vtpv_driver_gate(1, 1u, 0, 0u, 1, p) == 0);
    }

    /* 5. Explicit zizhan_vpu_service=1 with zizhan_vpu_probe != 0 respects zizhan_vpu_vt */
    assert(zizhan_vtpv_driver_gate(0, 0u, 1, 1u, 1, 5u) == 1);
    assert(zizhan_vtpv_driver_gate(1, 1u, 1, 1u, 1, 5u) == 1);
    assert(zizhan_vtpv_driver_gate(1, 0u, 1, 1u, 1, 5u) == 0);
}

int main(void) {
    test_figatom_codec_and_fuzz();
    test_bplist00_reader_writer_and_adversarial();
    test_fds_and_sbuf_parsers();
    test_ver4_protocol_and_selectors();
    test_miniosurface_zero_copy_and_bounce_copy();
    test_e2e_vt_sessions_h264_hevc_zc_pm_and_quarantine();
    test_zc_midstream_fallback_and_sleep_recovery();
    test_dbuf_non_iosurface_dfub_and_emit_error_replies();
    test_vpu04_1080p_zc_yoffset4096_large_sbuf_and_dual_vt_sessions();
    test_vpu05_bframe_fdsc_zc_dynres_sigkill_and_fw_fallback();
    test_vpu05_r2_stage1_delayed_rel_and_dyn_dpb_slot_pinning();
    test_vtpv_default_on_optout_and_probe_yield_gate();
    printf("PASS zizhan-vt-pv (22H374 raw-hex vtpv+2500x fuzz, selectors 0..4, Dpba IOSurfaceProperties+bplist00, fds/fdsc avcC/hvcC, MiniIOSurface ZC+DynamicIpsc+midstream-bounce, B-frame PTS+DoNotOutput, Dbuf Dfub+fail-safe Demt/dfrm, WillSleep+SIGKILL recovery, 1080p H264+HEVC dual-session E2E, 1500ms PM, SMMU quarantine, Default-ON+probe-yield gate)\n");
    return 0;
}
