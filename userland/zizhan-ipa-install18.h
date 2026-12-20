/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Track 2 (APP-02): Pure-C Mach-O 64 / Universal binary inspector & Ad-hoc 4K code-signature
 * synthesizer for decrypted third-party IPA installation (zero OS headers; host-tested).
 *
 * Responsibilities:
 *  1. Parse thin arm64 (MH_MAGIC_64) and universal fat (FAT_CIGAM) Mach-O executables safely.
 *  2. Detect FairPlay App Store encryption (LC_ENCRYPTION_INFO_64 with cryptid != 0) and reject
 *     encrypted binaries cleanly before installation or launch.
 *  3. Parse embedded CSMAGIC_EMBEDDED_SIGNATURE (0xfade0cc0) -> CSMAGIC_CODEDIRECTORY (0xfade0c02)
 *     for both 4 KiB (shift 12) and 16 KiB (shift 14) page signatures, extracting SigningID,
 *     TeamID, embedded XML entitlements (0xfade7171), and the 20-byte SHA-256 CDHash.
 *  4. Synthesize a valid minimal Ad-hoc 4 KiB LC_CODE_SIGNATURE in-place for completely unsigned
 *     decrypted Mach-O binaries when header padding permits.
 */
#ifndef ZIZHAN_IPA_INSTALL18_H
#define ZIZHAN_IPA_INSTALL18_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    ZIZHAN_IPA_OK                     = 0,
    ZIZHAN_IPA_ERR_ARGS               = -1,
    ZIZHAN_IPA_ERR_NOT_MACHO          = -2,
    ZIZHAN_IPA_ERR_NO_ARM64_SLICE     = -3,
    ZIZHAN_IPA_ERR_TRUNCATED          = -4,
    ZIZHAN_IPA_ERR_FAIRPLAY_ENCRYPTED = -5,
    ZIZHAN_IPA_ERR_NO_HEADER_SPACE    = -6,
    ZIZHAN_IPA_ERR_NO_LINKEDIT        = -7
};

typedef struct {
    uint32_t slice_offset;
    uint32_t slice_size;
    uint32_t cputype;
    uint32_t cpusubtype;
    uint32_t filetype;
    uint8_t  has_encryption_info;
    uint32_t cryptid;
    uint32_t cryptoff;
    uint32_t cryptsize;
    uint8_t  has_code_sig;
    uint32_t cs_offset;       /* relative to arm64 slice start */
    uint32_t cs_size;
    uint32_t cd_version;
    uint32_t cd_flags;
    uint8_t  cd_hash_type;    /* 1=SHA1, 2=SHA256 */
    uint8_t  cd_page_shift;   /* 12=4096, 14=16384 */
    uint32_t cd_page_bytes;
    uint8_t  cdhash[20];
    char     signing_id[128];
    char     team_id[32];
    uint32_t entitlements_off; /* relative to file start (0 if none) */
    uint32_t entitlements_len;
    uint32_t der_entitlements_off; /* relative to file start (0 if none) */
    uint32_t der_entitlements_len;
} ZizhanMachoReport;

/* --- Compact RFC 6234 SHA-256 (for real CDHash & ad-hoc page hashing) --- */
typedef struct {
    uint32_t state[8];
    uint64_t bitlen;
    uint8_t  buf[64];
    uint32_t buflen;
} ZizhanIpaSha256;

static inline uint32_t zizhan_ipa_rotr32(uint32_t x, unsigned n) {
    return (x >> n) | (x << (32u - n));
}

static inline uint32_t zizhan_ipa_be32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

static inline uint64_t zizhan_ipa_be64(const uint8_t *p) {
    return ((uint64_t)zizhan_ipa_be32(p) << 32) | (uint64_t)zizhan_ipa_be32(p + 4);
}

static inline void zizhan_ipa_put_be32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);
    p[3] = (uint8_t)v;
}

static inline uint32_t zizhan_ipa_le32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static inline uint64_t zizhan_ipa_le64(const uint8_t *p) {
    return (uint64_t)zizhan_ipa_le32(p) | ((uint64_t)zizhan_ipa_le32(p + 4) << 32);
}

static inline void zizhan_ipa_put_le32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

static inline void zizhan_ipa_put_le64(uint8_t *p, uint64_t v) {
    zizhan_ipa_put_le32(p, (uint32_t)v);
    zizhan_ipa_put_le32(p + 4, (uint32_t)(v >> 32));
}

static inline void zizhan_ipa_sha256_block(ZizhanIpaSha256 *ctx, const uint8_t blk[64]) {
    static const uint32_t k[64] = {
        0x428a2f98u,0x71374491u,0xb5c0fbcfu,0xe9b5dba5u,0x3956c25bu,0x59f111f1u,0x923f82a4u,0xab1c5ed5u,
        0xd807aa98u,0x12835b01u,0x243185beu,0x550c7dc3u,0x72be5d74u,0x80deb1feu,0x9bdc06a7u,0xc19bf174u,
        0xe49b69c1u,0xefbe4786u,0x0fc19dc6u,0x240ca1ccu,0x2de92c6fu,0x4a7484aau,0x5cb0a9dcu,0x76f988dau,
        0x983e5152u,0xa831c66du,0xb00327c8u,0xbf597fc7u,0xc6e00bf3u,0xd5a79147u,0x06ca6351u,0x14292967u,
        0x27b70a85u,0x2e1b2138u,0x4d2c6dfcu,0x53380d13u,0x650a7354u,0x766a0abbu,0x81c2c92eu,0x92722c85u,
        0xa2bfe8a1u,0xa81a664bu,0xc24b8b70u,0xc76c51a3u,0xd192e819u,0xd6990624u,0xf40e3585u,0x106aa070u,
        0x19a4c116u,0x1e376c08u,0x2748774cu,0x34b0bcb5u,0x391c0cb3u,0x4ed8aa4au,0x5b9cca4fu,0x682e6ff3u,
        0x748f82eeu,0x78a5636fu,0x84c87814u,0x8cc70208u,0x90befffau,0xa4506cebu,0xbef9a3f7u,0xc67178f2u
    };
    uint32_t w[64];
    for (unsigned i = 0; i < 16; ++i) w[i] = zizhan_ipa_be32(blk + i * 4u);
    for (unsigned i = 16; i < 64; ++i) {
        const uint32_t s0 = zizhan_ipa_rotr32(w[i - 15], 7) ^ zizhan_ipa_rotr32(w[i - 15], 18) ^ (w[i - 15] >> 3);
        const uint32_t s1 = zizhan_ipa_rotr32(w[i - 2], 17) ^ zizhan_ipa_rotr32(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    uint32_t a = ctx->state[0], b = ctx->state[1], c = ctx->state[2], d = ctx->state[3];
    uint32_t e = ctx->state[4], f = ctx->state[5], g = ctx->state[6], h = ctx->state[7];
    for (unsigned i = 0; i < 64; ++i) {
        const uint32_t S1 = zizhan_ipa_rotr32(e, 6) ^ zizhan_ipa_rotr32(e, 11) ^ zizhan_ipa_rotr32(e, 25);
        const uint32_t ch = (e & f) ^ ((~e) & g);
        const uint32_t t1 = h + S1 + ch + k[i] + w[i];
        const uint32_t S0 = zizhan_ipa_rotr32(a, 2) ^ zizhan_ipa_rotr32(a, 13) ^ zizhan_ipa_rotr32(a, 22);
        const uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
        const uint32_t t2 = S0 + maj;
        h = g; g = f; f = e; e = d + t1;
        d = c; c = b; b = a; a = t1 + t2;
    }
    ctx->state[0] += a; ctx->state[1] += b; ctx->state[2] += c; ctx->state[3] += d;
    ctx->state[4] += e; ctx->state[5] += f; ctx->state[6] += g; ctx->state[7] += h;
}

static inline void zizhan_ipa_sha256(const uint8_t *data, size_t len, uint8_t out[32]) {
    ZizhanIpaSha256 ctx;
    ctx.state[0] = 0x6a09e667u; ctx.state[1] = 0xbb67ae85u;
    ctx.state[2] = 0x3c6ef372u; ctx.state[3] = 0xa54ff53au;
    ctx.state[4] = 0x510e527fu; ctx.state[5] = 0x9b05688cu;
    ctx.state[6] = 0x1f83d9abu; ctx.state[7] = 0x5be0cd19u;
    ctx.bitlen = (uint64_t)len * 8ull;
    ctx.buflen = 0;
    size_t i = 0;
    while (i + 64u <= len) {
        zizhan_ipa_sha256_block(&ctx, data + i);
        i += 64u;
    }
    const size_t rem = len - i;
    if (rem) memcpy(ctx.buf, data + i, rem);
    ctx.buf[rem] = 0x80u;
    if (rem >= 56u) {
        memset(ctx.buf + rem + 1u, 0, 63u - rem);
        zizhan_ipa_sha256_block(&ctx, ctx.buf);
        memset(ctx.buf, 0, 56u);
    } else {
        memset(ctx.buf + rem + 1u, 0, 55u - rem);
    }
    zizhan_ipa_put_be32(ctx.buf + 56u, (uint32_t)(ctx.bitlen >> 32));
    zizhan_ipa_put_be32(ctx.buf + 60u, (uint32_t)ctx.bitlen);
    zizhan_ipa_sha256_block(&ctx, ctx.buf);
    for (unsigned j = 0; j < 8; ++j) zizhan_ipa_put_be32(out + j * 4u, ctx.state[j]);
}

static inline void zizhan_ipa_copy_cstr(const uint8_t *base, size_t max_len, char *dst, size_t dst_cap) {
    if (!dst || !dst_cap) return;
    size_t n = 0;
    while (n + 1u < dst_cap && n < max_len && base[n] != 0) {
        dst[n] = (char)base[n];
        ++n;
    }
    dst[n] = '\0';
}

/* Inspect a Mach-O 64 or Universal binary buffer. Returns ZIZHAN_IPA_OK (0) on decrypted valid
 * arm64 Mach-O, ZIZHAN_IPA_ERR_FAIRPLAY_ENCRYPTED (-5) when LC_ENCRYPTION_INFO_64 has cryptid != 0. */
static inline int zizhan_macho_inspect(const uint8_t *buf, size_t len, ZizhanMachoReport *out) {
    if (!buf || !out || len < 32u) return ZIZHAN_IPA_ERR_ARGS;
    memset(out, 0, sizeof(*out));

    uint32_t slice_off = 0;
    uint32_t slice_len = (len > 0xffffffffu) ? 0xffffffffu : (uint32_t)len;
    const uint32_t magic_be = zizhan_ipa_be32(buf);
    const uint32_t magic_le = zizhan_ipa_le32(buf);

    if (magic_be == 0xcafebabeu || magic_be == 0xcafebabfu) {
        const int is_fat64 = (magic_be == 0xcafebabfu);
        const size_t entry_sz = is_fat64 ? 32u : 20u;
        const uint32_t nfat = zizhan_ipa_be32(buf + 4u);
        if (nfat == 0u || nfat > 16u || 8u + (size_t)nfat * entry_sz > len) {
            return ZIZHAN_IPA_ERR_TRUNCATED;
        }
        int found = 0;
        for (uint32_t i = 0; i < nfat; ++i) {
            const uint8_t *fa = buf + 8u + (size_t)i * entry_sz;
            const uint32_t cputype = zizhan_ipa_be32(fa);
            const uint64_t foff  = is_fat64 ? zizhan_ipa_be64(fa + 8u)  : (uint64_t)zizhan_ipa_be32(fa + 8u);
            const uint64_t fsize = is_fat64 ? zizhan_ipa_be64(fa + 16u) : (uint64_t)zizhan_ipa_be32(fa + 12u);
            if (cputype == 0x0100000cu) { /* CPU_TYPE_ARM64 */
                if (fsize < 32ull || foff > (uint64_t)len || fsize > (uint64_t)len - foff ||
                    foff > 0xffffffffull || fsize > 0xffffffffull || foff > 0xffffffffull - fsize) {
                    return ZIZHAN_IPA_ERR_TRUNCATED;
                }
                slice_off = (uint32_t)foff;
                slice_len = (uint32_t)fsize;
                found = 1;
                break;
            }
        }
        if (!found) {
            return ZIZHAN_IPA_ERR_NO_ARM64_SLICE;
        }
    } else if (magic_le == 0xfeedfaceu || magic_be == 0xfeedfaceu) {
        return ZIZHAN_IPA_ERR_NO_ARM64_SLICE;
    } else if (magic_le != 0xfeedfacfu) {
        return ZIZHAN_IPA_ERR_NOT_MACHO;
    }

    const uint8_t *mh = buf + slice_off;
    if (zizhan_ipa_le32(mh) != 0xfeedfacfu) return ZIZHAN_IPA_ERR_NOT_MACHO;
    const uint32_t cputype    = zizhan_ipa_le32(mh + 4u);
    const uint32_t cpusubtype = zizhan_ipa_le32(mh + 8u);
    const uint32_t filetype   = zizhan_ipa_le32(mh + 12u);
    const uint32_t ncmds      = zizhan_ipa_le32(mh + 16u);
    const uint32_t sizeofcmds = zizhan_ipa_le32(mh + 20u);
    if (cputype != 0x0100000cu) return ZIZHAN_IPA_ERR_NO_ARM64_SLICE;
    if (ncmds > 4096u || 32ull + (uint64_t)sizeofcmds > slice_len) return ZIZHAN_IPA_ERR_TRUNCATED;

    out->slice_offset = slice_off;
    out->slice_size   = slice_len;
    out->cputype      = cputype;
    out->cpusubtype   = cpusubtype;
    out->filetype     = filetype;

    uint32_t off = 32u;
    const uint32_t end = 32u + sizeofcmds;
    for (uint32_t i = 0; i < ncmds; ++i) {
        if (off > end || end - off < 8u) {
            return ZIZHAN_IPA_ERR_TRUNCATED;
        }
        const uint32_t cmd     = zizhan_ipa_le32(mh + off);
        const uint32_t cmdsize = zizhan_ipa_le32(mh + off + 4u);
        if (cmdsize < 8u || cmdsize > end - off) {
            return ZIZHAN_IPA_ERR_TRUNCATED;
        }

        if (cmd == 0x2cu || cmd == 0x21u) { /* LC_ENCRYPTION_INFO_64 (0x2c) or LC_ENCRYPTION_INFO (0x21) */
            if (cmdsize < 20u) return ZIZHAN_IPA_ERR_TRUNCATED;
            out->has_encryption_info = 1u;
            out->cryptoff  = zizhan_ipa_le32(mh + off + 8u);
            out->cryptsize = zizhan_ipa_le32(mh + off + 12u);
            out->cryptid   = zizhan_ipa_le32(mh + off + 16u);
        } else if (cmd == 0x1du) { /* LC_CODE_SIGNATURE */
            if (cmdsize != 16u) return ZIZHAN_IPA_ERR_TRUNCATED;
            const uint32_t dataoff  = zizhan_ipa_le32(mh + off + 8u);
            const uint32_t datasize = zizhan_ipa_le32(mh + off + 12u);
            if ((uint64_t)dataoff + (uint64_t)datasize > slice_len) return ZIZHAN_IPA_ERR_TRUNCATED;
            out->cs_offset = dataoff;
            out->cs_size   = datasize;
            if (datasize >= 12u && zizhan_ipa_be32(mh + dataoff) == 0xfade0cc0u) {
                const uint8_t *sb = mh + dataoff;
                const uint32_t sb_len = zizhan_ipa_be32(sb + 4u);
                const uint32_t sb_cnt = zizhan_ipa_be32(sb + 8u);
                if (sb_len <= datasize && sb_cnt <= 64u && 12ull + (uint64_t)sb_cnt * 8ull <= sb_len) {
                    uint32_t best_cd_off = 0, best_cd_len = 0;
                    uint8_t best_hash_type = 0;
                    for (uint32_t b = 0; b < sb_cnt; ++b) {
                        const uint32_t btype = zizhan_ipa_be32(sb + 12u + b * 8u);
                        const uint32_t boff  = zizhan_ipa_be32(sb + 16u + b * 8u);
                        if ((uint64_t)boff + 8ull > sb_len) {
                            continue;
                        }
                        const uint32_t bmagic = zizhan_ipa_be32(sb + boff);
                        const uint32_t blen   = zizhan_ipa_be32(sb + boff + 4u);
                        if (blen < 8u || (uint64_t)boff + (uint64_t)blen > sb_len) {
                            continue;
                        }
                        if (bmagic == 0xfade0c02u && blen >= 44u) { /* CSMAGIC_CODEDIRECTORY */
                            const uint8_t htype = sb[boff + 37u];
                            /* Prefer SHA-256 (hashType==2) CodeDirectory when multiple exist */
                            if (!best_cd_len || (htype == 2u && best_hash_type != 2u) || btype == 0x1000u) {
                                best_cd_off = boff;
                                best_cd_len = blen;
                                best_hash_type = htype;
                            }
                        } else if (bmagic == 0xfade7171u && blen > 8u) { /* CSMAGIC_EMBEDDED_ENTITLEMENTS */
                            out->entitlements_off = slice_off + dataoff + boff + 8u;
                            out->entitlements_len = blen - 8u;
                        } else if (bmagic == 0xfade7172u && blen > 8u) { /* CSMAGIC_EMBEDDED_DER_ENTITLEMENTS */
                            out->der_entitlements_off = slice_off + dataoff + boff + 8u;
                            out->der_entitlements_len = blen - 8u;
                        }
                    }
                    if (best_cd_len >= 44u) {
                        const uint8_t *cd = sb + best_cd_off;
                        out->has_code_sig  = 1u;
                        out->cd_version    = zizhan_ipa_be32(cd + 8u);
                        out->cd_flags      = zizhan_ipa_be32(cd + 12u);
                        out->cd_hash_type  = cd[37u];
                        out->cd_page_shift = cd[39u];
                        out->cd_page_bytes = (out->cd_page_shift >= 10u && out->cd_page_shift <= 16u)
                                             ? (1u << out->cd_page_shift) : 0u;
                        const uint32_t ident_off = zizhan_ipa_be32(cd + 20u);
                        if (ident_off >= 44u && ident_off < best_cd_len) {
                            zizhan_ipa_copy_cstr(cd + ident_off, best_cd_len - ident_off,
                                                 out->signing_id, sizeof(out->signing_id));
                        }
                        if (out->cd_version >= 0x20200u && best_cd_len >= 52u) {
                            const uint32_t team_off = zizhan_ipa_be32(cd + 48u);
                            if (team_off >= 48u && team_off < best_cd_len) {
                                zizhan_ipa_copy_cstr(cd + team_off, best_cd_len - team_off,
                                                     out->team_id, sizeof(out->team_id));
                            }
                        }
                        uint8_t digest[32];
                        zizhan_ipa_sha256(cd, best_cd_len, digest);
                        memcpy(out->cdhash, digest, 20u);
                    }
                }
            }
        }
        off += cmdsize;
    }

    if (out->has_encryption_info && out->cryptid != 0u) {
        return ZIZHAN_IPA_ERR_FAIRPLAY_ENCRYPTED;
    }
    return ZIZHAN_IPA_OK;
}

/* Sample-verify existing SHA-256 CodeDirectory code-slot hashes against the Mach-O slice.
 * Decrypted App Store IPAs mutate page 0 (cryptid -> 0) and decrypted __TEXT pages while leaving
 * the stale LC_CODE_SIGNATURE behind. Returns 1 only when a SHA-256 CodeDirectory exists and all
 * sampled code pages match; returns 0 when unsigned, SHA-1-only, malformed, or hash-mismatched. */
static inline int zizhan_macho_code_sig_valid_sample(const uint8_t *buf, size_t len,
                                                     const ZizhanMachoReport *rep) {
    if (!buf || !rep || !rep->has_code_sig) {
        return 0;
    }
    if ((uint64_t)rep->slice_offset + (uint64_t)rep->slice_size > len) {
        return 0;
    }
    if ((uint64_t)rep->cs_offset + (uint64_t)rep->cs_size > rep->slice_size || rep->cs_size < 12u) {
        return 0;
    }
    const uint8_t *mh = buf + rep->slice_offset;
    const uint8_t *sb = mh + rep->cs_offset;
    if (zizhan_ipa_be32(sb) != 0xfade0cc0u) {
        return 0;
    }
    const uint32_t sb_len = zizhan_ipa_be32(sb + 4u);
    const uint32_t sb_cnt = zizhan_ipa_be32(sb + 8u);
    if (sb_len > rep->cs_size || sb_cnt > 64u || 12ull + (uint64_t)sb_cnt * 8ull > sb_len) {
        return 0;
    }

    uint32_t best_cd_off = 0u, best_cd_len = 0u;
    uint8_t best_htype = 0u;
    for (uint32_t b = 0u; b < sb_cnt; ++b) {
        const uint32_t btype = zizhan_ipa_be32(sb + 12u + b * 8u);
        const uint32_t boff  = zizhan_ipa_be32(sb + 16u + b * 8u);
        if ((uint64_t)boff + 8ull > sb_len) {
            continue;
        }
        const uint32_t bmagic = zizhan_ipa_be32(sb + boff);
        const uint32_t blen   = zizhan_ipa_be32(sb + boff + 4u);
        if (blen < 44u || (uint64_t)boff + (uint64_t)blen > sb_len) {
            continue;
        }
        if (bmagic == 0xfade0c02u) {
            const uint8_t htype = sb[boff + 37u];
            if (!best_cd_len || (htype == 2u && best_htype != 2u) || btype == 0x1000u) {
                best_cd_off = boff;
                best_cd_len = blen;
                best_htype = htype;
            }
        }
    }
    if (!best_cd_len || best_htype != 2u) {
        return 0;
    }

    const uint8_t *cd = sb + best_cd_off;
    const uint32_t hash_off  = zizhan_ipa_be32(cd + 16u);
    const uint32_t n_slots   = zizhan_ipa_be32(cd + 28u);
    const uint32_t code_lim  = zizhan_ipa_be32(cd + 32u);
    const uint8_t  hash_sz   = cd[36u];
    const uint8_t  page_sh   = cd[39u];
    if (hash_sz != 32u || page_sh < 12u || page_sh > 14u || n_slots == 0u) {
        return 0;
    }
    if (code_lim == 0u || code_lim > rep->slice_size) {
        return 0;
    }
    if ((uint64_t)hash_off + (uint64_t)n_slots * 32ull > best_cd_len) {
        return 0;
    }
    const size_t page_sz = (size_t)1u << page_sh;

    uint32_t sample_pages[6];
    unsigned n_samples = 0u;
    sample_pages[n_samples++] = 0u;
    if (n_slots > 1u) {
        sample_pages[n_samples++] = 1u;
    }
    if (n_slots > 2u) {
        sample_pages[n_samples++] = n_slots / 2u;
    }
    if (n_slots > 3u) {
        sample_pages[n_samples++] = n_slots - 1u;
    }
    if (rep->has_encryption_info && rep->cryptoff < code_lim) {
        const uint32_t cp = (uint32_t)((size_t)rep->cryptoff / page_sz);
        if (cp < n_slots) {
            sample_pages[n_samples++] = cp;
        }
    }

    for (unsigned s = 0u; s < n_samples; ++s) {
        const uint32_t p = sample_pages[s];
        const size_t poff = (size_t)p * page_sz;
        if (poff >= code_lim) {
            return 0;
        }
        const size_t plen = (poff + page_sz <= code_lim) ? page_sz : (code_lim - poff);
        uint8_t digest[32];
        zizhan_ipa_sha256(mh + poff, plen, digest);
        if (memcmp(digest, cd + hash_off + (size_t)p * 32u, 32u) != 0) {
            return 0;
        }
    }
    return 1;
}

static inline int zizhan_ipa_ident_mismatch(const ZizhanMachoReport *rep,
                                            const char *expected_bundle_id) {
    if (!rep || !expected_bundle_id || !expected_bundle_id[0]) {
        return 0;
    }
    if (!rep->has_code_sig || !rep->signing_id[0]) {
        return 0;
    }
    return strcmp(rep->signing_id, expected_bundle_id) != 0 ? 1 : 0;
}

/* Compute exact SuperBlob byte bound needed to append an Ad-hoc 4 KiB SHA-256 signature
 * with embedded XML (slot 5) and optional DER (slot 7) entitlements. */
static inline size_t zizhan_macho_adhoc_blob_bound_ex(size_t code_limit, const char *ident,
                                                      size_t ent_xml_len, size_t der_ent_len) {
    const size_t id_len = (ident && ident[0]) ? (strlen(ident) + 1u) : 18u;
    const size_t n_slots = (code_limit + 4095u) / 4096u;
    const size_t n_spec = (der_ent_len > 0u) ? 7u : 5u;
    const size_t cd_len = 88u + ((id_len + 3u) & ~3u) + n_spec * 32u + n_slots * 32u;
    const size_t ent_cap = (ent_xml_len > 0u) ? ent_xml_len : 640u;
    const size_t der_cap = (der_ent_len > 0u) ? (8u + der_ent_len) : 0u;
    return 36u + cd_len + 8u + ent_cap + der_cap + 64u;
}

static inline size_t zizhan_macho_adhoc_blob_bound(size_t code_limit, const char *ident) {
    return zizhan_macho_adhoc_blob_bound_ex(code_limit, ident, 0u, 0u);
}

static inline size_t zizhan_ipa_build_default_entitlements_xml(const char *sig_id, char *out, size_t cap) {
    static const char kPfx[] =
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
        "<plist version=\"1.0\"><dict>\n"
        "<key>application-identifier</key><string>ZIZHAN0000.";
    static const char kMid[] =
        "</string>\n"
        "<key>get-task-allow</key><true/>\n"
        "<key>keychain-access-groups</key><array><string>ZIZHAN0000.*</string><string>*</string></array>\n"
        "<key>com.apple.security.application-groups</key><array><string>group.com.zizhan.shared</string></array>\n"
        "</dict></plist>\n";
    const size_t pfx_len = sizeof(kPfx) - 1u;
    const size_t mid_len = sizeof(kMid) - 1u;
    size_t id_len = 0u;
    while (sig_id && sig_id[id_len] && id_len < 96u) {
        const char c = sig_id[id_len];
        if (c == '<' || c == '>' || c == '&' || c == '"') {
            break;
        }
        ++id_len;
    }
    if (!out || cap < pfx_len + id_len + mid_len + 1u) {
        return 0u;
    }
    memcpy(out, kPfx, pfx_len);
    if (id_len) {
        memcpy(out + pfx_len, sig_id, id_len);
    }
    memcpy(out + pfx_len + id_len, kMid, mid_len);
    out[pfx_len + id_len + mid_len] = '\0';
    return pfx_len + id_len + mid_len;
}

/* Sign an unsigned or stale-signature thin arm64 Mach-O buffer with an Ad-hoc 4 KiB SHA-256
 * CodeDirectory + embedded XML Entitlements (CSSLOT_ENTITLEMENTS=5, special slot -5) and
 * optional embedded DER Entitlements (CSSLOT_DER_ENTITLEMENTS=7, special slot -7, required by
 * Darwin 24 csops/SecTaskCopyValueForEntitlement such as CloudKit container identifiers).
 * Neither `custom_ent_xml` nor `custom_der_ent` may alias `buf`.
 * Returns 0 and writes `*new_len_out` on success. */
static inline int zizhan_macho_sign_adhoc_4k_with_entitlements_der(
    uint8_t *buf, size_t cur_len, size_t buf_cap, const char *ident,
    const uint8_t *custom_ent_xml, size_t custom_ent_len,
    const uint8_t *custom_der_ent, size_t custom_der_len,
    size_t *new_len_out) {
    if (!buf || !new_len_out || cur_len < 64u) {
        return ZIZHAN_IPA_ERR_ARGS;
    }
    if (zizhan_ipa_le32(buf) != 0xfeedfacfu || zizhan_ipa_le32(buf + 4u) != 0x0100000cu) {
        return ZIZHAN_IPA_ERR_NOT_MACHO;
    }
    if (custom_ent_len > 65536u || (custom_ent_len > 0u && !custom_ent_xml)) {
        return ZIZHAN_IPA_ERR_ARGS;
    }
    if (custom_der_len > 65536u || (custom_der_len > 0u && !custom_der_ent)) {
        return ZIZHAN_IPA_ERR_ARGS;
    }
    const char *sig_id = (ident && ident[0]) ? ident : "com.zizhan.adhoc";
    const uint32_t ncmds      = zizhan_ipa_le32(buf + 16u);
    const uint32_t sizeofcmds = zizhan_ipa_le32(buf + 20u);
    if (ncmds > 4096u || 32ull + (uint64_t)sizeofcmds > cur_len) {
        return ZIZHAN_IPA_ERR_TRUNCATED;
    }

    uint32_t linkedit_cmd_off = 0;
    uint32_t cs_cmd_off = 0;
    uint64_t first_sect_fileoff = (uint64_t)cur_len;
    uint64_t text_fileoff = 0, text_filesize = 0;

    uint32_t off = 32u;
    const uint32_t end = 32u + sizeofcmds;
    for (uint32_t i = 0; i < ncmds; ++i) {
        if (off > end || end - off < 8u) {
            return ZIZHAN_IPA_ERR_TRUNCATED;
        }
        const uint32_t cmd     = zizhan_ipa_le32(buf + off);
        const uint32_t cmdsize = zizhan_ipa_le32(buf + off + 4u);
        if (cmdsize < 8u || cmdsize > end - off) {
            return ZIZHAN_IPA_ERR_TRUNCATED;
        }
        if (cmd == 0x19u && cmdsize >= 72u) { /* LC_SEGMENT_64 */
            if (memcmp(buf + off + 8u, "__LINKEDIT\0", 11u) == 0) {
                linkedit_cmd_off = off;
            } else if (memcmp(buf + off + 8u, "__TEXT\0", 7u) == 0) {
                text_fileoff  = zizhan_ipa_le64(buf + off + 40u);
                text_filesize = zizhan_ipa_le64(buf + off + 48u);
                const uint32_t nsects = zizhan_ipa_le32(buf + off + 64u);
                if (72ull + (uint64_t)nsects * 80ull <= cmdsize) {
                    for (uint32_t s = 0; s < nsects; ++s) {
                        const uint32_t soff = zizhan_ipa_le32(buf + off + 72u + s * 80u + 48u);
                        if (soff > 0u && (uint64_t)soff < first_sect_fileoff) {
                            first_sect_fileoff = (uint64_t)soff;
                        }
                    }
                }
            }
        } else if (cmd == 0x1du && cmdsize == 16u) {
            cs_cmd_off = off;
        }
        off += cmdsize;
    }
    if (!linkedit_cmd_off) {
        return ZIZHAN_IPA_ERR_NO_LINKEDIT;
    }

    const uint64_t le_fileoff = zizhan_ipa_le64(buf + linkedit_cmd_off + 40u);
    size_t code_limit = cur_len;
    if (cs_cmd_off) {
        const uint32_t old_off = zizhan_ipa_le32(buf + cs_cmd_off + 8u);
        if (old_off >= end && (uint64_t)old_off >= le_fileoff && old_off <= cur_len) {
            code_limit = old_off;
        }
    } else {
        if (32ull + (uint64_t)sizeofcmds + 16ull > first_sect_fileoff) {
            return ZIZHAN_IPA_ERR_NO_HEADER_SPACE;
        }
    }
    const int has_der = (custom_der_ent != NULL && custom_der_len > 0u) ? 1 : 0;
    if (code_limit > 0xfffffff0u) {
        return ZIZHAN_IPA_ERR_ARGS;
    }
    /* Align code_limit up to 16 bytes inside __LINKEDIT */
    const size_t aligned_limit = (code_limit + 15u) & ~15u;
    const size_t id_len = strlen(sig_id) + 1u;
    if (id_len > 1024u) {
        return ZIZHAN_IPA_ERR_ARGS;
    }
    const size_t id_padded = (id_len + 3u) & ~3u;
    const uint32_t n_special = has_der ? 7u : 5u; /* slot 5 = XML, slot 7 = DER */
    const uint64_t n_slots64 = ((uint64_t)aligned_limit + 4095ull) / 4096ull;
    if (n_slots64 > 0x00100000ull) {
        return ZIZHAN_IPA_ERR_ARGS;
    }
    const uint32_t n_slots = (uint32_t)n_slots64;
    const uint32_t cd_hdr_len = 88u; /* CS_CodeDirectory v0x20400 */
    const uint32_t hash_off = cd_hdr_len + (uint32_t)id_padded + n_special * 32u;
    const uint64_t cd_len64 = (uint64_t)hash_off + (uint64_t)n_slots * 32ull;
    if (cd_len64 > 0x7fffffffull) {
        return ZIZHAN_IPA_ERR_ARGS;
    }
    const uint32_t cd_len = (uint32_t)cd_len64;

    char default_ent_xml[640];
    const uint8_t *ent_src = custom_ent_xml;
    uint32_t ent_xml_len = (uint32_t)custom_ent_len;
    if (!ent_src || ent_xml_len == 0u) {
        ent_xml_len = (uint32_t)zizhan_ipa_build_default_entitlements_xml(
            sig_id, default_ent_xml, sizeof(default_ent_xml));
        ent_src = (const uint8_t *)default_ent_xml;
    }
    const uint32_t ent_blob_len = 8u + ent_xml_len;
    const uint32_t der_blob_len = has_der ? (8u + (uint32_t)custom_der_len) : 0u;
    const uint32_t sb_cnt = has_der ? 3u : 2u;
    const uint32_t sb_hdr_len = 12u + sb_cnt * 8u;
    const uint64_t sb_len64 = (uint64_t)sb_hdr_len + (uint64_t)cd_len + (uint64_t)ent_blob_len + (uint64_t)der_blob_len;
    if (!ent_xml_len || sb_len64 > 0x7fffffffull || sb_len64 > (uint64_t)buf_cap ||
        (uint64_t)aligned_limit > (uint64_t)buf_cap - sb_len64 ||
        (uint64_t)aligned_limit + sb_len64 > 0xffffffffull) {
        return ZIZHAN_IPA_ERR_ARGS;
    }
    const uint32_t sb_len = (uint32_t)sb_len64;
    const uint64_t new_total = (uint64_t)aligned_limit + (uint64_t)sb_len;
    if (new_total < le_fileoff) {
        return ZIZHAN_IPA_ERR_NO_LINKEDIT;
    }

    if (aligned_limit > code_limit) {
        memset(buf + code_limit, 0, aligned_limit - code_limit);
    }

    if (!cs_cmd_off) {
        cs_cmd_off = 32u + sizeofcmds;
        zizhan_ipa_put_le32(buf + cs_cmd_off, 0x1du);
        zizhan_ipa_put_le32(buf + cs_cmd_off + 4u, 16u);
        zizhan_ipa_put_le32(buf + 16u, ncmds + 1u);
        zizhan_ipa_put_le32(buf + 20u, sizeofcmds + 16u);
    }
    zizhan_ipa_put_le32(buf + cs_cmd_off + 8u, (uint32_t)aligned_limit);
    zizhan_ipa_put_le32(buf + cs_cmd_off + 12u, sb_len);

    /* Update __LINKEDIT filesize and vmsize BEFORE hashing page 0! */
    const uint64_t le_filesz  = new_total - le_fileoff;
    const uint64_t le_vmsz    = (le_filesz + 16383ull) & ~16383ull;
    zizhan_ipa_put_le64(buf + linkedit_cmd_off + 32u, le_vmsz);
    zizhan_ipa_put_le64(buf + linkedit_cmd_off + 48u, le_filesz);

    /* Write SuperBlob + CodeDirectory v0x20400 + XML Entitlements (+ optional DER Entitlements) */
    uint8_t *sb = buf + aligned_limit;
    memset(sb, 0, sb_len);
    zizhan_ipa_put_be32(sb + 0u,  0xfade0cc0u); /* CSMAGIC_EMBEDDED_SIGNATURE */
    zizhan_ipa_put_be32(sb + 4u,  sb_len);
    zizhan_ipa_put_be32(sb + 8u,  sb_cnt);
    zizhan_ipa_put_be32(sb + 12u, 0u);          /* CSSLOT_CODEDIRECTORY */
    zizhan_ipa_put_be32(sb + 16u, sb_hdr_len);
    zizhan_ipa_put_be32(sb + 20u, 5u);          /* CSSLOT_ENTITLEMENTS */
    zizhan_ipa_put_be32(sb + 24u, sb_hdr_len + cd_len);
    if (has_der) {
        zizhan_ipa_put_be32(sb + 28u, 7u);      /* CSSLOT_DER_ENTITLEMENTS */
        zizhan_ipa_put_be32(sb + 32u, sb_hdr_len + cd_len + ent_blob_len);
    }

    uint8_t *eb = sb + sb_hdr_len + cd_len;
    zizhan_ipa_put_be32(eb + 0u, 0xfade7171u);  /* CSMAGIC_EMBEDDED_ENTITLEMENTS */
    zizhan_ipa_put_be32(eb + 4u, ent_blob_len);
    memcpy(eb + 8u, ent_src, ent_xml_len);

    uint8_t *deb = NULL;
    if (has_der) {
        deb = sb + sb_hdr_len + cd_len + ent_blob_len;
        zizhan_ipa_put_be32(deb + 0u, 0xfade7172u); /* CSMAGIC_EMBEDDED_DER_ENTITLEMENTS */
        zizhan_ipa_put_be32(deb + 4u, der_blob_len);
        memcpy(deb + 8u, custom_der_ent, custom_der_len);
    }

    uint8_t *cd = sb + sb_hdr_len;
    zizhan_ipa_put_be32(cd + 0u,  0xfade0c02u); /* CSMAGIC_CODEDIRECTORY */
    zizhan_ipa_put_be32(cd + 4u,  cd_len);
    zizhan_ipa_put_be32(cd + 8u,  0x00020400u); /* version 2.4 (execSeg support) */
    zizhan_ipa_put_be32(cd + 12u, 0x00000002u); /* CS_ADHOC */
    zizhan_ipa_put_be32(cd + 16u, hash_off);    /* hashOffset */
    zizhan_ipa_put_be32(cd + 20u, cd_hdr_len);  /* identOffset */
    zizhan_ipa_put_be32(cd + 24u, n_special);   /* nSpecialSlots = 5 or 7 */
    zizhan_ipa_put_be32(cd + 28u, n_slots);     /* nCodeSlots */
    zizhan_ipa_put_be32(cd + 32u, (uint32_t)aligned_limit); /* codeLimit */
    cd[36u] = 32u;                              /* hashSize = 32 (SHA-256) */
    cd[37u] = 2u;                               /* hashType = CS_HASHTYPE_SHA256 */
    cd[38u] = 0u;                               /* platform */
    cd[39u] = 12u;                              /* pageSize = 2^12 (4096) */
    zizhan_ipa_put_be32(cd + 40u, 0u);          /* spare2 */
    zizhan_ipa_put_be32(cd + 44u, 0u);          /* scatterOffset */
    zizhan_ipa_put_be32(cd + 48u, 0u);          /* teamOffset */
    zizhan_ipa_put_be32(cd + 52u, 0u);          /* spare3 */
    zizhan_ipa_put_be32(cd + 56u, 0u);          /* codeLimit64 hi */
    zizhan_ipa_put_be32(cd + 60u, 0u);          /* codeLimit64 lo */
    zizhan_ipa_put_be32(cd + 64u, (uint32_t)(text_fileoff >> 32));
    zizhan_ipa_put_be32(cd + 68u, (uint32_t)text_fileoff);
    zizhan_ipa_put_be32(cd + 72u, (uint32_t)(text_filesize >> 32));
    zizhan_ipa_put_be32(cd + 76u, (uint32_t)text_filesize);
    zizhan_ipa_put_be32(cd + 80u, 0u);          /* execSegFlags hi */
    zizhan_ipa_put_be32(cd + 84u, zizhan_ipa_le32(buf + 12u) == 2u ? 1u : 0u); /* CS_EXECSEG_MAIN_BINARY */

    memcpy(cd + cd_hdr_len, sig_id, id_len);
    /* Special slot -5 (CSSLOT_ENTITLEMENTS) sits at hash_off - 5 * 32 */
    zizhan_ipa_sha256(eb, ent_blob_len, cd + hash_off - 5u * 32u);
    if (has_der && deb) {
        /* Special slot -7 (CSSLOT_DER_ENTITLEMENTS) sits at hash_off - 7 * 32 */
        zizhan_ipa_sha256(deb, der_blob_len, cd + hash_off - 7u * 32u);
    }
    for (uint32_t p = 0; p < n_slots; ++p) {
        const size_t poff = (size_t)p * 4096u;
        const size_t plen = (poff + 4096u <= aligned_limit) ? 4096u : (aligned_limit - poff);
        zizhan_ipa_sha256(buf + poff, plen, cd + hash_off + p * 32u);
    }

    *new_len_out = new_total;
    return ZIZHAN_IPA_OK;
}

static inline int zizhan_macho_sign_adhoc_4k_with_entitlements(
    uint8_t *buf, size_t cur_len, size_t buf_cap, const char *ident,
    const uint8_t *custom_ent_xml, size_t custom_ent_len, size_t *new_len_out) {
    return zizhan_macho_sign_adhoc_4k_with_entitlements_der(
        buf, cur_len, buf_cap, ident, custom_ent_xml, custom_ent_len, NULL, 0u, new_len_out);
}

static inline int zizhan_macho_sign_adhoc_4k(uint8_t *buf, size_t cur_len, size_t buf_cap,
                                             const char *ident, size_t *new_len_out) {
    return zizhan_macho_sign_adhoc_4k_with_entitlements_der(buf, cur_len, buf_cap, ident,
                                                            NULL, 0u, NULL, 0u, new_len_out);
}

/* Validate and normalize a ZIP entry relative path into `out` (stripping harmless '.'
 * segments and redundant '/', while strictly rejecting NULL/empty, leading '/' or '\\',
 * any '\\' separator, control chars, paths >= 512 bytes, and any '..' traversal segment).
 * Returns:
 *   1 = valid non-empty normalized path written to `out`
 *   0 = harmless archive-root directory entry (e.g. "." or "./") with zero real segments
 *  -1 = unsafe / malformed path (rejected) */
static inline int zizhan_ipa_clean_zip_relpath(const char *rel, char *out, size_t out_cap) {
    if (!rel || rel[0] == '\0' || rel[0] == '/' || rel[0] == '\\') {
        return -1;
    }
    size_t out_len = 0u;
    size_t i = 0u;
    size_t seg_start = 0u;
    for (;; ++i) {
        const char ch = rel[i];
        if (ch != '\0') {
            if (i >= 512u) {
                return -1;
            }
            const unsigned char uc = (unsigned char)ch;
            if (uc < 0x20u || uc == 0x7fu || uc == '\\') {
                return -1;
            }
        }
        if (ch == '/' || ch == '\0') {
            const size_t seg_len = i - seg_start;
            if (seg_len == 2u && rel[seg_start] == '.' && rel[seg_start + 1u] == '.') {
                return -1;
            }
            if (seg_len > 0u && !(seg_len == 1u && rel[seg_start] == '.')) {
                if (out) {
                    const size_t sep = (out_len > 0u) ? 1u : 0u;
                    if (out_len + sep + seg_len >= out_cap) {
                        return -1;
                    }
                    if (sep) {
                        out[out_len++] = '/';
                    }
                    memcpy(out + out_len, rel + seg_start, seg_len);
                }
                out_len += ((out_len > 0u && !out) ? 1u : 0u) + seg_len;
            }
            if (ch == '\0') {
                break;
            }
            seg_start = i + 1u;
        }
    }
    if (out && out_cap > 0u) {
        out[out_len < out_cap ? out_len : (out_cap - 1u)] = '\0';
    }
    return (out_len > 0u) ? 1 : 0;
}

/* UAT-58: Parse & validate ZIP64 End-of-Central-Directory Locator (0x07064b50) and
 * ZIP64 EOCD Record (0x06064b50) when standard EOCD uses 0xffffffff sentinels (>4 GiB or
 * forced ZIP64 archives). Uses overflow-safe 64-bit arithmetic throughout.
 * Returns 1 if valid (writing 64-bit cd_off/cd_size when available), 0 if corrupt. */
static inline int zizhan_ipa_validate_zip64_eocd(const uint8_t *tail,
                                                 size_t tail_len,
                                                 size_t eocd_off,
                                                 uint64_t file_size,
                                                 uint64_t *cd_off_out,
                                                 uint64_t *cd_size_out) {
    if (cd_off_out != NULL) {
        *cd_off_out = 0ull;
    }
    if (cd_size_out != NULL) {
        *cd_size_out = 0ull;
    }
    if (!tail || eocd_off > tail_len || file_size < 98ull || (uint64_t)tail_len > file_size) {
        return 0;
    }
    /* ZIP64 EOCD Locator is 20 bytes immediately before standard EOCD. */
    if (eocd_off < 20u) {
        return 0;
    }
    const size_t loc_off = eocd_off - 20u;
    if (zizhan_ipa_le32(tail + loc_off) != 0x07064b50u) {
        return 0;
    }
    const uint64_t z64_eocd_file_off = zizhan_ipa_le64(tail + loc_off + 8u);
    const uint64_t tail_file_base = file_size - (uint64_t)tail_len;
    const uint64_t loc_file_off = tail_file_base + (uint64_t)loc_off;
    if (z64_eocd_file_off >= loc_file_off || loc_file_off - z64_eocd_file_off < 56ull) {
        return 0;
    }
    /* If ZIP64 EOCD Record falls inside the tail buffer, validate its signature & 64-bit bounds. */
    if (z64_eocd_file_off >= tail_file_base) {
        const size_t rec_off = (size_t)(z64_eocd_file_off - tail_file_base);
        if (rec_off + 56u > loc_off) {
            return 0;
        }
        if (zizhan_ipa_le32(tail + rec_off) != 0x06064b50u) {
            return 0;
        }
        const uint64_t rec_size = zizhan_ipa_le64(tail + rec_off + 4u);
        if (rec_size < 44ull || rec_size > (uint64_t)(loc_off - rec_off - 12u)) {
            return 0;
        }
        const uint64_t cd_size = zizhan_ipa_le64(tail + rec_off + 40u);
        const uint64_t cd_off = zizhan_ipa_le64(tail + rec_off + 48u);
        if (cd_off > z64_eocd_file_off || cd_size > z64_eocd_file_off - cd_off) {
            return 0;
        }
        if (cd_off_out != NULL) {
            *cd_off_out = cd_off;
        }
        if (cd_size_out != NULL) {
            *cd_size_out = cd_size;
        }
    }
    return 1;
}

/* DU-512 / UAT-58: Validate ZIP End-of-Central-Directory (EOCD) tail bytes before extraction.
 * Rejects truncated archives (<22 bytes), missing EOCD signature (0x06054b50),
 * comment length exceeding remaining tail, central-directory offset/size out of bounds,
 * malformed ZIP64 locators/records, or entry-count overflow. Returns 1 if valid, 0 if corrupt. */
static inline int zizhan_ipa_validate_zip_eocd(const uint8_t *tail, size_t tail_len, uint64_t file_size) {
    if (!tail || tail_len < 22u || file_size < 22ull || (uint64_t)tail_len > file_size) {
        return 0;
    }
    const size_t max_scan = (tail_len > 65557u) ? 65557u : tail_len;
    for (size_t back = 22u; back <= max_scan; ++back) {
        const size_t off = tail_len - back;
        if (tail[off] == 0x50u && tail[off + 1u] == 0x4bu &&
            tail[off + 2u] == 0x05u && tail[off + 3u] == 0x06u) {
            const uint16_t comment_len = (uint16_t)((uint16_t)tail[off + 20u] | ((uint16_t)tail[off + 21u] << 8));
            if (off + 22u + (size_t)comment_len != tail_len) {
                continue;
            }
            const uint32_t cd_size =
                (uint32_t)tail[off + 12u] |
                ((uint32_t)tail[off + 13u] << 8) |
                ((uint32_t)tail[off + 14u] << 16) |
                ((uint32_t)tail[off + 15u] << 24);
            const uint32_t cd_off =
                (uint32_t)tail[off + 16u] |
                ((uint32_t)tail[off + 17u] << 8) |
                ((uint32_t)tail[off + 18u] << 16) |
                ((uint32_t)tail[off + 19u] << 24);
            /* ZIP64 sentinel (0xffffffff): validate ZIP64 EOCD Locator & Record bounds. */
            if (cd_size == 0xffffffffu || cd_off == 0xffffffffu) {
                if (off >= 20u && zizhan_ipa_le32(tail + off - 20u) == 0x07064b50u) {
                    return zizhan_ipa_validate_zip64_eocd(tail, tail_len, off, file_size, NULL, NULL);
                }
                /* If caller passed only the 22-byte EOCD without the preceding 20-byte locator,
                 * require archive size >= 98 bytes (minimal valid ZIP64 container). */
                if (off < 20u && file_size >= 98ull && tail_len < 98u) {
                    return 1;
                }
                return 0;
            }
            if ((uint64_t)cd_off + (uint64_t)cd_size > file_size - (uint64_t)back) {
                return 0;
            }
            return 1;
        }
    }
    return 0;
}

/* Validate a ZIP entry relative path before extracting into staging:
 * tolerates harmless './' or single-dot segments when followed by a real path component,
 * while rejecting '.', './' with no real component, any '..' traversal, leading '/', '\\',
 * control characters, or paths >= 512 bytes. */
static inline int zizhan_ipa_safe_zip_relpath(const char *rel) {
    return zizhan_ipa_clean_zip_relpath(rel, NULL, 0u) == 1 ? 1 : 0;
}

static inline int zizhan_ipa_hex_nibble(char c) {
    if (c >= '0' && c <= '9') {
        return c - '0';
    }
    if (c >= 'a' && c <= 'f') {
        return 10 + (c - 'a');
    }
    if (c >= 'A' && c <= 'F') {
        return 10 + (c - 'A');
    }
    return -1;
}

/* Percent-decode and sanitize an HTTP `?name=` IPA upload filename:
 * strips directory prefixes ('/' and '\\'), rejects embedded NUL/control chars,
 * rejects '.' / '..' / leading '.', truncates on a UTF-8 codepoint boundary,
 * and always enforces a lowercase `.ipa` suffix (falling back to `uploaded.ipa`). */
static inline void zizhan_ipa_sanitize_upload_name(const char *raw, size_t raw_len,
                                                   char *out, size_t out_cap) {
    if (!out || out_cap < 16u) {
        return;
    }
    char dec[256];
    size_t dn = 0u;
    if (raw && raw_len > 0u) {
        for (size_t i = 0u; i < raw_len && dn + 1u < sizeof(dec); ++i) {
            unsigned char ch = (unsigned char)raw[i];
            if (ch == '%' && i + 2u < raw_len) {
                int hi = zizhan_ipa_hex_nibble(raw[i + 1u]);
                int lo = zizhan_ipa_hex_nibble(raw[i + 2u]);
                if (hi >= 0 && lo >= 0) {
                    ch = (unsigned char)((hi << 4) | lo);
                    i += 2u;
                }
            } else if (ch == '+') {
                ch = ' ';
            }
            if (ch == '\0') {
                dn = 0u;
                break;
            }
            if (ch == '/' || ch == '\\') {
                /* Keep only basename after any slash/backslash */
                dn = 0u;
                continue;
            }
            if (ch < 0x20u || ch == 0x7fu) {
                ch = '_';
            }
            dec[dn++] = (char)ch;
        }
    }
    dec[dn] = '\0';

    /* Strip leading dots/spaces so '.' / '..' / hidden names cannot survive */
    size_t start = 0u;
    while (start < dn && (dec[start] == '.' || dec[start] == ' ')) {
        ++start;
    }
    size_t stem_len = dn - start;
    const char *stem = dec + start;
    if (stem_len >= 4u) {
        const char *suf = stem + stem_len - 4u;
        if (suf[0] == '.' &&
            (suf[1] == 'i' || suf[1] == 'I') &&
            (suf[2] == 'p' || suf[2] == 'P') &&
            (suf[3] == 'a' || suf[3] == 'A')) {
            stem_len -= 4u;
        }
    }
    while (stem_len > 0u && (stem[stem_len - 1u] == '.' || stem[stem_len - 1u] == ' ')) {
        --stem_len;
    }
    if (stem_len == 0u) {
        memcpy(out, "uploaded.ipa", 13u);
        return;
    }
    const size_t max_stem = out_cap - 5u; /* room for ".ipa\0" */
    if (stem_len > max_stem) {
        stem_len = max_stem;
        /* Avoid splitting a multi-byte UTF-8 sequence at truncation boundary */
        while (stem_len > 0u && (((unsigned char)stem[stem_len] & 0xc0u) == 0x80u)) {
            --stem_len;
        }
        if (stem_len == 0u) {
            memcpy(out, "uploaded.ipa", 13u);
            return;
        }
    }
    memcpy(out, stem, stem_len);
    memcpy(out + stem_len, ".ipa", 5u);
}

/* Sanitize a Security Application Group identifier (`group.*`) into a single safe
 * directory leaf name; returns 1 on valid identifier, 0 on empty/traversal (`.`/`..`). */
static inline int zizhan_ipa_sanitize_app_group_id(const char *gid, char *safe, size_t cap) {
    if (!gid || gid[0] == '\0' || !safe || cap < 4u) {
        return 0;
    }
    size_t j = 0u;
    int has_non_dot = 0;
    for (size_t i = 0u; gid[i] != '\0' && j + 1u < cap; ++i) {
        const char c = gid[i];
        const int alnum = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9');
        if (alnum || c == '-' || c == '_') {
            safe[j++] = c;
            has_non_dot = 1;
        } else if (c == '.') {
            safe[j++] = '.';
        } else {
            safe[j++] = '_';
            has_non_dot = 1;
        }
    }
    safe[j] = '\0';
    if (j == 0u || !has_non_dot || safe[0] == '.') {
        safe[0] = '\0';
        return 0;
    }
    return 1;
}

/* DAILY-02 (D2-07): Pure-C LaunchServices rebuild gate and SpringBoard graceful restart schedule.
 * MIInstallerClient uninstall already synchronizes lsd & SpringBoard; only legacy fallback needs
 * _LSPrivateRebuildApplicationDatabasesForSystemApps:internal:user:. */
static inline int zizhan_ipa_uninstall_needs_ls_rebuild(int mi_done, int has_workspace) {
    if (mi_done != 0 || has_workspace == 0) {
        return 0;
    }
    return 1;
}

enum {
    ZIZHAN_IPA_SB_RESTART_POLL    = 0,
    ZIZHAN_IPA_SB_RESTART_SIGTERM = 15,
    ZIZHAN_IPA_SB_RESTART_SIGKILL = 9
};

static inline int zizhan_ipa_sb_restart_signal_for_step(unsigned step_100ms, unsigned max_term_steps) {
    if (step_100ms == 0u) {
        return ZIZHAN_IPA_SB_RESTART_SIGTERM;
    }
    if (step_100ms < max_term_steps) {
        return ZIZHAN_IPA_SB_RESTART_POLL;
    }
    return ZIZHAN_IPA_SB_RESTART_SIGKILL;
}

/* DU-60: Overwrite upgrade LSInstallType selector (2=Update when already installed, 1=Initial),
 * data-container UUID-change detector for atomic Documents/Preferences preservation, and
 * HTTP /uninstall bundle-ID safety gate (blocks com.apple.* and com.zizhan.installer). */
static inline uint32_t zizhan_ipa_ls_install_type(int already_installed) {
    if (already_installed != 0) {
        return 2u;
    }
    return 1u;
}

static inline int zizhan_ipa_needs_data_restore(const char *old_data_path, const char *new_data_path) {
    if (!old_data_path || old_data_path[0] != '/' || !new_data_path || new_data_path[0] != '/') {
        return 0;
    }
    if (strcmp(old_data_path, new_data_path) == 0) {
        return 0;
    }
    return 1;
}

static inline int zizhan_ipa_uninstall_bundle_allowed(const char *bid) {
    if (!bid || bid[0] == '\0') {
        return 0;
    }
    if (strncmp(bid, "com.apple.", 10u) == 0 || strcmp(bid, "com.zizhan.installer") == 0) {
        return 0;
    }
    size_t len = 0u;
    int has_dot = 0;
    for (size_t i = 0u; bid[i] != '\0'; ++i) {
        const char c = bid[i];
        const int ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                       (c >= '0' && c <= '9') || c == '.' || c == '-' || c == '_';
        if (!ok) {
            return 0;
        }
        if (c == '.') {
            has_dot = 1;
            if (i == 0u || bid[i - 1u] == '.') {
                return 0;
            }
        }
        ++len;
        if (len >= 128u) {
            return 0;
        }
    }
    if (len < 3u || !has_dot || bid[len - 1u] == '.') {
        return 0;
    }
    return 1;
}

/* DU-162: Strict HTTP Content-Length parser for :8088 streaming uploads.
 * Rejects empty, negative, zero, leading '+'/'-', non-digit junk, overflow,
 * and payloads exceeding max_bytes (12 GiB). Returns 1 on valid length, 0 on invalid, -1 on > max_bytes. */
static inline int zizhan_ipa_parse_content_length(const char *val, int64_t max_bytes, int64_t *out_len) {
    if (!val || !out_len || max_bytes <= 0) {
        return 0;
    }
    while (*val == ' ' || *val == '\t') {
        ++val;
    }
    if (*val < '0' || *val > '9') {
        return 0;
    }
    int64_t acc = 0;
    int overflow = 0;
    while (*val >= '0' && *val <= '9') {
        const int d = (int)(*val - '0');
        if (acc > (INT64_MAX - d) / 10) {
            overflow = 1;
        } else {
            acc = acc * 10 + d;
        }
        ++val;
    }
    while (*val == ' ' || *val == '\t') {
        ++val;
    }
    if (*val != '\0' && *val != '\r' && *val != '\n') {
        return 0;
    }
    if (overflow || acc > max_bytes) {
        return -1;
    }
    if (acc <= 0) {
        return 0;
    }
    *out_len = acc;
    return 1;
}

/* DU-162: Rejects names containing ".part." so uploads cannot collide with atomic temp files. */
static inline int zizhan_ipa_upload_name_safe(const char *safe_name) {
    if (!safe_name || safe_name[0] == '\0' || safe_name[0] == '.') {
        return 0;
    }
    if (strstr(safe_name, "..") != NULL || strstr(safe_name, ".part.") != NULL) {
        return 0;
    }
    for (size_t i = 0u; safe_name[i] != '\0'; ++i) {
        const unsigned char c = (unsigned char)safe_name[i];
        if (c < 0x20u || c == 0x7fu || c == '/' || c == '\\') {
            return 0;
        }
    }
    return 1;
}

/* DU-189: Disk headroom precheck for :8088 upload & install (requires payload + 256 MiB reserve). */
#define ZIZHAN_IPA_MIN_FREE_MARGIN_BYTES (256ull << 20)

static inline int zizhan_ipa_disk_headroom_ok(uint64_t free_bytes, uint64_t payload_bytes) {
    if (payload_bytes > UINT64_MAX - ZIZHAN_IPA_MIN_FREE_MARGIN_BYTES) {
        return 0;
    }
    return (free_bytes >= payload_bytes + ZIZHAN_IPA_MIN_FREE_MARGIN_BYTES) ? 1 : 0;
}

/* DU-189: Canonical :8088 JSON error codes mapped from HTTP status. */
static inline const char *zizhan_ipa_http_err_code(int http_status) {
    switch (http_status) {
        case 400: return "ERR_BAD_REQUEST";
        case 404: return "ERR_NOT_FOUND";
        case 405: return "ERR_METHOD_NOT_ALLOWED";
        case 409: return "ERR_BUSY_INSTALL_IN_PROGRESS";
        case 411: return "ERR_LENGTH_REQUIRED";
        case 413: return "ERR_PAYLOAD_TOO_LARGE";
        case 431: return "ERR_REQUEST_HEADER_FIELDS_TOO_LARGE";
        case 507: return "ERR_INSUFFICIENT_STORAGE";
        default:  return "ERR_INSTALL_FAILED";
    }
}

/* DU-218: Detect binary (bplist00) vs XML Info.plist safely without out-of-bounds reads.
 * Returns: 0 = invalid/truncated, 1 = XML plist, 2 = binary bplist00. */
static inline int zizhan_ipa_plist_detect_format(const uint8_t *buf, size_t len) {
    if (!buf || len < 8u) {
        return 0;
    }
    if (len >= 40u && memcmp(buf, "bplist00", 8u) == 0) {
        /* Binary plist trailer is 32 bytes; offset_int_size (trailer[6]) & object_ref_size (trailer[7]) must be 1..8. */
        const uint8_t *tr = buf + (len - 32u);
        const uint8_t off_sz = tr[6];
        const uint8_t ref_sz = tr[7];
        if ((off_sz == 1u || off_sz == 2u || off_sz == 4u || off_sz == 8u) &&
            (ref_sz == 1u || ref_sz == 2u || ref_sz == 4u || ref_sz == 8u)) {
            return 2;
        }
        return 0;
    }
    size_t i = 0u;
    if (len >= 3u && buf[0] == 0xefu && buf[1] == 0xbbu && buf[2] == 0xbfu) {
        i = 3u; /* UTF-8 BOM */
    }
    while (i < len && (buf[i] == ' ' || buf[i] == '\t' || buf[i] == '\r' || buf[i] == '\n')) {
        ++i;
    }
    if (i + 5u <= len && memcmp(buf + i, "<?xml", 5u) == 0) {
        return 1;
    }
    if (i + 6u <= len && memcmp(buf + i, "<plist", 6u) == 0) {
        return 1;
    }
    return 0;
}

/* DU-218: Sanitize UTF-8 CFBundleDisplayName (preserving valid multi-byte CJK/Emoji while
 * stripping control chars & path separators, and never splitting a UTF-8 sequence on truncation). */
static inline size_t zizhan_ipa_display_name_sanitize(const char *raw, char *out, size_t cap) {
    if (!out || cap == 0u) {
        return 0u;
    }
    out[0] = '\0';
    if (!raw) {
        return 0u;
    }
    size_t w = 0u;
    const unsigned char *s = (const unsigned char *)raw;
    while (*s != '\0' && w + 1u < cap) {
        const unsigned char c = *s;
        if (c < 0x80u) {
            if (c >= 0x20u && c != 0x7fu && c != '/' && c != '\\') {
                out[w++] = (char)c;
            }
            ++s;
            continue;
        }
        size_t seq = 0u;
        if ((c & 0xe0u) == 0xc0u) {
            seq = 2u;
        } else if ((c & 0xf0u) == 0xe0u) {
            seq = 3u;
        } else if ((c & 0xf8u) == 0xf0u) {
            seq = 4u;
        } else {
            ++s;
            continue;
        }
        int valid = 1;
        for (size_t k = 1u; k < seq; ++k) {
            if ((s[k] & 0xc0u) != 0x80u) {
                valid = 0;
                break;
            }
        }
        if (!valid) {
            ++s;
            continue;
        }
        if (w + seq >= cap) {
            break; /* Do not bisect a multi-byte UTF-8 rune */
        }
        for (size_t k = 0u; k < seq; ++k) {
            out[w++] = (char)s[k];
        }
        s += seq;
    }
    out[w] = '\0';
    return w;
}

/* DU-218: Verify nested .appex/.framework symlink target never escapes the extracted .app root.
 * bundle_rel_path is relative to .app root (e.g. "Frameworks/Foo.framework/Foo");
 * link_target is the symlink value (e.g. "Versions/A/Foo" or "../Other.framework/Other"). */
static inline int zizhan_ipa_nested_symlink_safe(const char *bundle_rel_path, const char *link_target) {
    if (!bundle_rel_path || !link_target || bundle_rel_path[0] == '\0' || link_target[0] == '\0') {
        return 0;
    }
    if (link_target[0] == '/') {
        return 0;
    }
    const size_t rlen = strlen(bundle_rel_path);
    if (rlen == 0u || bundle_rel_path[rlen - 1u] == '/') {
        return 0;
    }
    char norm_rel[520];
    if (zizhan_ipa_clean_zip_relpath(bundle_rel_path, norm_rel, sizeof(norm_rel)) != 1) {
        return 0;
    }
    /* Compute true directory depth of normalized bundle_rel_path (number of parent dirs inside .app). */
    int depth = 0;
    const char *p = norm_rel;
    while (*p != '\0') {
        if (*p == '/') {
            ++depth;
        }
        ++p;
    }
    /* Walk link_target segments and ensure depth never drops below 0 (bundle root). */
    const char *t = link_target;
    while (*t != '\0') {
        while (*t == '/') {
            ++t;
        }
        if (*t == '\0') {
            break;
        }
        const char *seg = t;
        while (*t != '\0' && *t != '/') {
            if ((unsigned char)*t < 0x20u || *t == '\\') {
                return 0;
            }
            ++t;
        }
        const size_t slen = (size_t)(t - seg);
        if (slen == 1u && seg[0] == '.') {
            continue;
        }
        if (slen == 2u && seg[0] == '.' && seg[1] == '.') {
            --depth;
            if (depth < 0) {
                return 0;
            }
        } else {
            ++depth;
        }
    }
    return 1;
}

/* DU-273: Pure-C :8088 install concurrency mutex & interrupted .part upload staleness helpers. */
typedef struct {
    uint32_t busy;
    uint32_t conflict_count;
    uint64_t active_job_id;
} ZizhanInstallLock;

static inline int zizhan_ipa_install_lock_try_acquire(ZizhanInstallLock *lk, uint64_t job_id) {
    if (!lk || job_id == 0u) {
        return 0;
    }
    uint32_t expected = 0u;
    if (!__atomic_compare_exchange_n(&lk->busy, &expected, 1u, 0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
        __atomic_fetch_add(&lk->conflict_count, 1u, __ATOMIC_RELAXED);
        return 0; /* Caller returns HTTP 409 Conflict */
    }
    __atomic_store_n(&lk->active_job_id, job_id, __ATOMIC_RELEASE);
    return 1;
}

static inline int zizhan_ipa_install_lock_release(ZizhanInstallLock *lk, uint64_t job_id) {
    if (!lk || job_id == 0u) {
        return 0;
    }
    uint64_t expected_job = job_id;
    if (!__atomic_compare_exchange_n(&lk->active_job_id, &expected_job, 0u, 0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
        return 0;
    }
    __atomic_store_n(&lk->busy, 0u, __ATOMIC_RELEASE);
    return 1;
}

static inline int zizhan_ipa_part_is_stale(
    uint64_t expected_bytes,
    uint64_t received_bytes,
    int stream_eof_clean,
    uint64_t idle_sec,
    uint64_t max_idle_sec) {
    if (!stream_eof_clean) {
        return 1; /* Interrupted upload MUST unlink .part before accepting retries */
    }
    if (expected_bytes > 0u && received_bytes != expected_bytes) {
        return 1; /* Truncated or oversized .part file */
    }
    if (max_idle_sec > 0u && idle_sec >= max_idle_sec) {
        return 1; /* Abandoned .part older than retention window */
    }
    return 0;
}

/* DU-798: Pre-extract free-space preflight for large IPAs (>400 MB): requires 2.5x archive size
 * plus 128 MiB APFS metadata/staging headroom, with overflow-safe uint64 arithmetic.
 * Returns 1 if sufficient space is available, 0 if installation must be refused cleanly. */
static inline int zizhan_ipa_check_free_space(uint64_t avail_bytes,
                                              uint64_t ipa_bytes,
                                              uint64_t *required_out) {
    const uint64_t kHeadroom = 128ull * 1024ull * 1024ull;
    if (ipa_bytes == 0u) {
        if (required_out) {
            *required_out = kHeadroom;
        }
        return (avail_bytes >= kHeadroom) ? 1 : 0;
    }
    if (ipa_bytes > (UINT64_MAX - kHeadroom) / 3u) {
        if (required_out) {
            *required_out = UINT64_MAX;
        }
        return 0;
    }
    const uint64_t required = (ipa_bytes * 2u) + (ipa_bytes / 2u) + kHeadroom;
    if (required_out) {
        *required_out = required;
    }
    return (avail_bytes >= required) ? 1 : 0;
}

/* UAT-54: Locate the 64-bit arm64 Mach-O slice inside a thin or universal (FAT/FAT64) buffer.
 * Returns ZIZHAN_IPA_OK and writes slice offset & size on success. */
static inline int zizhan_macho_find_arm64_slice(const uint8_t *buf,
                                                size_t len,
                                                size_t *slice_off_out,
                                                size_t *slice_len_out) {
    if (!buf || !slice_off_out || !slice_len_out || len < 32u) {
        return ZIZHAN_IPA_ERR_ARGS;
    }
    const uint32_t magic_be = zizhan_ipa_be32(buf);
    const uint32_t magic_le = zizhan_ipa_le32(buf);
    if (magic_le == 0xfeedfacfu) {
        if (zizhan_ipa_le32(buf + 4u) != 0x0100000cu) {
            return ZIZHAN_IPA_ERR_NO_ARM64_SLICE;
        }
        *slice_off_out = 0u;
        *slice_len_out = len;
        return ZIZHAN_IPA_OK;
    }
    if (magic_be == 0xcafebabeu || magic_be == 0xcafebabfu) {
        const int is_fat64 = (magic_be == 0xcafebabfu) ? 1 : 0;
        const size_t entry_sz = is_fat64 ? 32u : 20u;
        const uint32_t nfat = zizhan_ipa_be32(buf + 4u);
        if (nfat == 0u || nfat > 16u || 8u + (size_t)nfat * entry_sz > len) {
            return ZIZHAN_IPA_ERR_TRUNCATED;
        }
        const uint64_t hdr_end = 8ull + (uint64_t)nfat * (uint64_t)entry_sz;
        for (uint32_t i = 0u; i < nfat; ++i) {
            const uint8_t *fa = buf + 8u + (size_t)i * entry_sz;
            const uint32_t cputype = zizhan_ipa_be32(fa);
            const uint64_t foff = is_fat64 ? zizhan_ipa_be64(fa + 8u) : (uint64_t)zizhan_ipa_be32(fa + 8u);
            const uint64_t fsize = is_fat64 ? zizhan_ipa_be64(fa + 16u) : (uint64_t)zizhan_ipa_be32(fa + 12u);
            if (cputype == 0x0100000cu) {
                if (foff < hdr_end || fsize < 32ull || foff > (uint64_t)len || fsize > (uint64_t)len - foff) {
                    return ZIZHAN_IPA_ERR_TRUNCATED;
                }
                if (zizhan_ipa_le32(buf + (size_t)foff) != 0xfeedfacfu) {
                    return ZIZHAN_IPA_ERR_NOT_MACHO;
                }
                *slice_off_out = (size_t)foff;
                *slice_len_out = (size_t)fsize;
                return ZIZHAN_IPA_OK;
            }
        }
        return ZIZHAN_IPA_ERR_NO_ARM64_SLICE;
    }
    return ZIZHAN_IPA_ERR_NOT_MACHO;
}

/* UAT-54: Check whether an arm64 Mach-O already carries an exact LC_RPATH entry. */
static inline int zizhan_macho_has_rpath(const uint8_t *buf, size_t len, const char *rpath) {
    if (!buf || !rpath || rpath[0] == '\0') {
        return 0;
    }
    size_t slice_off = 0u;
    size_t slice_len = 0u;
    if (zizhan_macho_find_arm64_slice(buf, len, &slice_off, &slice_len) != ZIZHAN_IPA_OK) {
        return 0;
    }
    const uint8_t *mh = buf + slice_off;
    const uint32_t ncmds = zizhan_ipa_le32(mh + 16u);
    const uint32_t sizeofcmds = zizhan_ipa_le32(mh + 20u);
    if (ncmds > 4096u || 32ull + (uint64_t)sizeofcmds > (uint64_t)slice_len) {
        return 0;
    }
    const size_t rlen = strlen(rpath);
    uint32_t off = 32u;
    const uint32_t end = 32u + sizeofcmds;
    for (uint32_t i = 0u; i < ncmds; ++i) {
        if (off > end || end - off < 8u) {
            return 0;
        }
        const uint32_t cmd = zizhan_ipa_le32(mh + off);
        const uint32_t cmdsize = zizhan_ipa_le32(mh + off + 4u);
        if (cmdsize < 8u || cmdsize > end - off) {
            return 0;
        }
        if (cmd == 0x8000001cu && cmdsize >= 12u) { /* LC_RPATH */
            const uint32_t stroff = zizhan_ipa_le32(mh + off + 8u);
            if (stroff >= 12u && stroff < cmdsize) {
                const uint8_t *s = mh + off + stroff;
                const size_t max_s = (size_t)(cmdsize - stroff);
                size_t slen = 0u;
                while (slen < max_s && s[slen] != 0u) {
                    ++slen;
                }
                if (slen == rlen && memcmp(s, rpath, rlen) == 0) {
                    return 1;
                }
            }
        }
        off += cmdsize;
    }
    return 0;
}

/* UAT-54: Check whether an arm64 Mach-O links any @rpath/libswift*.dylib (e.g. SameBoy
 * sdk 27.1 linking @rpath/libswiftCoreMedia.dylib without bundled Frameworks/). */
static inline int zizhan_macho_links_rpath_swift(const uint8_t *buf, size_t len) {
    if (!buf) {
        return 0;
    }
    size_t slice_off = 0u;
    size_t slice_len = 0u;
    if (zizhan_macho_find_arm64_slice(buf, len, &slice_off, &slice_len) != ZIZHAN_IPA_OK) {
        return 0;
    }
    const uint8_t *mh = buf + slice_off;
    const uint32_t ncmds = zizhan_ipa_le32(mh + 16u);
    const uint32_t sizeofcmds = zizhan_ipa_le32(mh + 20u);
    if (ncmds > 4096u || 32ull + (uint64_t)sizeofcmds > (uint64_t)slice_len) {
        return 0;
    }
    static const char kSwiftPrefix[] = "@rpath/libswift";
    const size_t pfx_len = sizeof(kSwiftPrefix) - 1u;
    uint32_t off = 32u;
    const uint32_t end = 32u + sizeofcmds;
    for (uint32_t i = 0u; i < ncmds; ++i) {
        if (off > end || end - off < 8u) {
            return 0;
        }
        const uint32_t cmd = zizhan_ipa_le32(mh + off);
        const uint32_t cmdsize = zizhan_ipa_le32(mh + off + 4u);
        if (cmdsize < 8u || cmdsize > end - off) {
            return 0;
        }
        if ((cmd == 0x0cu || cmd == 0x80000018u || cmd == 0x8000001fu || cmd == 0x20u) && cmdsize >= 24u) {
            const uint32_t stroff = zizhan_ipa_le32(mh + off + 8u);
            if (stroff >= 24u && stroff < cmdsize) {
                const uint8_t *s = mh + off + stroff;
                const size_t max_s = (size_t)(cmdsize - stroff);
                if (max_s >= pfx_len && memcmp(s, kSwiftPrefix, pfx_len) == 0) {
                    return 1;
                }
            }
        }
        off += cmdsize;
    }
    return 0;
}

/* UAT-54: Safely inject an 8-byte-aligned LC_RPATH command (e.g. "/usr/lib/swift") into the
 * Mach-O 64-bit header padding in-place without shifting any section or segment offsets.
 *  - Idempotent: if `rpath` is already present, leaves `buf` unchanged, sets *injected_out=0, returns OK.
 *  - Bounds-safe: verifies 32 + sizeofcmds + cmdsize <= first section/segment fileoff and <= slice_len;
 *    returns ZIZHAN_IPA_ERR_NO_HEADER_SPACE without modifying a single byte if padding is insufficient.
 *  - Caller must re-sign the Mach-O (4K Ad-hoc) when *injected_out == 1. */
static inline int zizhan_macho_inject_rpath_inplace(uint8_t *buf,
                                                    size_t len,
                                                    const char *rpath,
                                                    int *injected_out) {
    if (injected_out != NULL) {
        *injected_out = 0;
    }
    if (!buf || !rpath || rpath[0] == '\0') {
        return ZIZHAN_IPA_ERR_ARGS;
    }
    const size_t rlen = strlen(rpath);
    if (rlen > 256u) {
        return ZIZHAN_IPA_ERR_ARGS;
    }
    size_t slice_off = 0u;
    size_t slice_len = 0u;
    const int frc = zizhan_macho_find_arm64_slice(buf, len, &slice_off, &slice_len);
    if (frc != ZIZHAN_IPA_OK) {
        return frc;
    }

    uint8_t *mh = buf + slice_off;
    const uint32_t ncmds = zizhan_ipa_le32(mh + 16u);
    const uint32_t sizeofcmds = zizhan_ipa_le32(mh + 20u);
    if (ncmds > 4096u || 32ull + (uint64_t)sizeofcmds > (uint64_t)slice_len) {
        return ZIZHAN_IPA_ERR_TRUNCATED;
    }

    uint64_t min_data_off = (uint64_t)slice_len;
    uint32_t off = 32u;
    const uint32_t end = 32u + sizeofcmds;
    for (uint32_t i = 0u; i < ncmds; ++i) {
        if (off > end || end - off < 8u) {
            return ZIZHAN_IPA_ERR_TRUNCATED;
        }
        const uint32_t cmd = zizhan_ipa_le32(mh + off);
        const uint32_t cmdsize = zizhan_ipa_le32(mh + off + 4u);
        if (cmdsize < 8u || cmdsize > end - off) {
            return ZIZHAN_IPA_ERR_TRUNCATED;
        }
        if (cmd == 0x8000001cu && cmdsize >= 12u) { /* LC_RPATH */
            const uint32_t stroff = zizhan_ipa_le32(mh + off + 8u);
            if (stroff >= 12u && stroff < cmdsize) {
                const uint8_t *s = mh + off + stroff;
                const size_t max_s = (size_t)(cmdsize - stroff);
                size_t slen = 0u;
                while (slen < max_s && s[slen] != 0u) {
                    ++slen;
                }
                if (slen == rlen && memcmp(s, rpath, rlen) == 0) {
                    return ZIZHAN_IPA_OK; /* Already present (idempotent) */
                }
            }
        } else if (cmd == 0x19u && cmdsize >= 72u) { /* LC_SEGMENT_64 */
            const uint64_t seg_fileoff = zizhan_ipa_le64(mh + off + 40u);
            const uint64_t seg_filesize = zizhan_ipa_le64(mh + off + 48u);
            if (seg_fileoff > 0ull && seg_filesize > 0ull && seg_fileoff < min_data_off) {
                min_data_off = seg_fileoff;
            }
            const uint32_t nsects = zizhan_ipa_le32(mh + off + 64u);
            if ((uint64_t)nsects > ((uint64_t)cmdsize - 72ull) / 80ull) {
                return ZIZHAN_IPA_ERR_TRUNCATED;
            }
            for (uint32_t s = 0u; s < nsects; ++s) {
                const uint8_t *sec = mh + off + 72u + (size_t)s * 80u;
                const uint64_t sec_size = zizhan_ipa_le64(sec + 40u);
                const uint32_t sec_off = zizhan_ipa_le32(sec + 48u);
                if (sec_off > 0u && sec_size > 0ull && (uint64_t)sec_off < min_data_off) {
                    min_data_off = (uint64_t)sec_off;
                }
            }
        }
        off += cmdsize;
    }

    const uint32_t new_cmdsize = (uint32_t)(((12u + rlen + 1u) + 7u) & ~7u);
    if ((uint64_t)end + (uint64_t)new_cmdsize > min_data_off ||
        (uint64_t)end + (uint64_t)new_cmdsize > (uint64_t)slice_len ||
        (uint64_t)sizeofcmds + (uint64_t)new_cmdsize > 0xffffffffull) {
        return ZIZHAN_IPA_ERR_NO_HEADER_SPACE;
    }

    uint8_t *dst = mh + end;
    memset(dst, 0, new_cmdsize);
    zizhan_ipa_put_le32(dst + 0u, 0x8000001cu); /* LC_RPATH */
    zizhan_ipa_put_le32(dst + 4u, new_cmdsize);
    zizhan_ipa_put_le32(dst + 8u, 12u);         /* path.offset */
    memcpy(dst + 12u, rpath, rlen);
    zizhan_ipa_put_le32(mh + 16u, ncmds + 1u);
    zizhan_ipa_put_le32(mh + 20u, sizeofcmds + new_cmdsize);
    if (injected_out != NULL) {
        *injected_out = 1;
    }
    return ZIZHAN_IPA_OK;
}

/* UAT-58: Detect WatchKit companion stub paths inside an IPA/app bundle
 * (e.g. "Watch/..." or "Payload/Foo.app/Watch/...") so iPadOS installer can prune
 * incompatible WatchOS companion stubs cleanly before MIInstallerClient validation. */
static inline int zizhan_ipa_is_watch_stub_relpath(const char *rel) {
    if (!rel || rel[0] == '\0') {
        return 0;
    }
    char norm[520];
    if (zizhan_ipa_clean_zip_relpath(rel, norm, sizeof(norm)) != 1) {
        return 0;
    }
    if (strcmp(norm, "Watch") == 0 || strncmp(norm, "Watch/", 6u) == 0) {
        return 1;
    }
    if (strncmp(norm, "Payload/", 8u) == 0) {
        const char *slash = strchr(norm + 8u, '/');
        if (slash != NULL && slash > norm + 12u && memcmp(slash - 4u, ".app", 4u) == 0) {
            if (strcmp(slash + 1u, "Watch") == 0 || strncmp(slash + 1u, "Watch/", 6u) == 0) {
                return 1;
            }
        }
    }
    return 0;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_IPA_INSTALL18_H */
