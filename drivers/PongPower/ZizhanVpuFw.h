/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3 P1 (VPU-01): Pure-C SM8475 Iris2 firmware (.mbn ELF32/ELF64 + Qualcomm MDT hash)
 * parser and video_region@0x85700000 (7 MiB = 0x700000) placement validator.
 * Zero OS headers; shared by ZizhanVpuBringup.h in XNU and host ASan/UBSan unit tests. */
#ifndef ZIZHAN_VPU_FW_H
#define ZIZHAN_VPU_FW_H

#include <stddef.h>
#include <stdint.h>

#include "QcomMdt.h"
#include "ZizhanVpuPlan.h"

#ifdef __cplusplus
extern "C" {
#endif

#define ZIZHAN_VPU_FW_EM_XTENSA         94u
#define ZIZHAN_VPU_FW_PT_LOAD           1u
#define ZIZHAN_VPU_FW_MAX_FILE_BYTES    (16ULL * 1024ULL * 1024ULL)
#define ZIZHAN_VPU_FW_MAX_META_BYTES    (1024ULL * 1024ULL)

enum ZizhanVpuFwErr {
    ZIZHAN_VPU_FW_OK = 0,
    ZIZHAN_VPU_FW_ERR_ARG = -1,
    ZIZHAN_VPU_FW_ERR_FILE_SIZE = -2,
    ZIZHAN_VPU_FW_ERR_IO = -3,
    ZIZHAN_VPU_FW_ERR_NOT_ELF = -4,
    ZIZHAN_VPU_FW_ERR_MACHINE = -5,
    ZIZHAN_VPU_FW_ERR_BAD_PHDR = -6,
    ZIZHAN_VPU_FW_ERR_NO_HASH = -7,
    ZIZHAN_VPU_FW_ERR_SPAN_BOUNDS = -8,
    ZIZHAN_VPU_FW_ERR_REGION_PLACE = -9
};

typedef struct {
    QcomMdtImage mdt;
    ZizhanVpuFwSegment segments[ZIZHAN_VPU_MAX_FW_SEGMENTS];
    uint32_t segment_count;
    uint32_t pt_load_total;
    uint32_t loadable_count;
    uint16_t e_type;
    uint16_t e_machine;
    uint64_t e_entry;
    uint64_t file_size;
    uint64_t meta_bytes;
    uint64_t min_paddr;
    uint64_t max_paddr;
    uint64_t span_bytes;
    uint64_t total_filesz;
    uint64_t total_memsz;
    uint64_t total_bss_bytes;
    int relocatable;
} ZizhanVpuFwPlan;

ZIZHAN_VPU_INLINE uint16_t zizhan_vpu_fw_le16(const uint8_t *p) {
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

ZIZHAN_VPU_INLINE uint64_t zizhan_vpu_fw_le64(const uint8_t *p) {
    return (uint64_t)zizhan_vpu_le32_get(p) | ((uint64_t)zizhan_vpu_le32_get(p + 4u) << 32);
}

ZIZHAN_VPU_INLINE int zizhan_vpu_fw_streq(const char *a, const char *b) {
    size_t i = 0u;
    if (!a || !b) {
        return 0;
    }
    for (i = 0u; i < 256u; ++i) {
        if (a[i] != b[i]) {
            return 0;
        }
        if (a[i] == '\0') {
            return 1;
        }
    }
    return 0;
}

/* Exact read-only vnode allowlist for OS-trial staged Iris2 firmware. */
ZIZHAN_VPU_INLINE int zizhan_vpu_fw_allow_path(const char *path) {
    if (!path) {
        return 0;
    }
    if (zizhan_vpu_fw_streq(path, "/pong/firmware/vpu20_4v.mbn")) {
        return 1;
    }
    if (zizhan_vpu_fw_streq(path, "/pong/vpu20_4v.mbn")) {
        return 1;
    }
    return 0;
}

/* Parses a joined Qualcomm .mbn ELF32/ELF64 firmware image, verifies Tensilica Xtensa
 * machine architecture, checks MDT hash metadata + file bounds, and validates that all
 * PT_LOAD segments fit cleanly inside SM8475 video_region@0x85700000 (7 MiB = 0x700000)
 * without integer wraparound or inter-segment overlap. */
ZIZHAN_VPU_INLINE int zizhan_vpu_fw_parse_and_place(ZizhanVpuFwPlan *out,
                                                    uint64_t file_size,
                                                    QcomMdtRead read_fn,
                                                    void *read_ctx) {
    uint8_t ehdr[64];
    size_t ehdr_read = 0u;
    int elf64 = 0;
    uint64_t phoff = 0ULL;
    uint16_t phentsize = 0u;
    uint16_t phnum = 0u;
    int mdt_rc = 0;

    if (!out || !read_fn) {
        return ZIZHAN_VPU_FW_ERR_ARG;
    }
    zizhan_vpu_mem_zero_local(out, sizeof(*out));
    out->mdt.hash = -1;

    if (file_size < 52ULL || file_size > ZIZHAN_VPU_FW_MAX_FILE_BYTES) {
        return ZIZHAN_VPU_FW_ERR_FILE_SIZE;
    }

    ehdr_read = (file_size < 64ULL) ? 52u : 64u;
    zizhan_vpu_mem_zero_local(ehdr, sizeof(ehdr));
    if (read_fn(read_ctx, 0ULL, ehdr, ehdr_read) != 0) {
        return ZIZHAN_VPU_FW_ERR_IO;
    }

    if (ehdr[0] != 0x7fu || ehdr[1] != (uint8_t)'E' ||
        ehdr[2] != (uint8_t)'L' || ehdr[3] != (uint8_t)'F' ||
        ehdr[5] != 1u) {
        return ZIZHAN_VPU_FW_ERR_NOT_ELF;
    }
    if (ehdr[4] == 2u) {
        elf64 = 1;
        if (file_size < 64ULL) {
            return ZIZHAN_VPU_FW_ERR_FILE_SIZE;
        }
    } else if (ehdr[4] == 1u) {
        elf64 = 0;
    } else {
        return ZIZHAN_VPU_FW_ERR_NOT_ELF;
    }

    out->e_type = zizhan_vpu_fw_le16(ehdr + 16u);
    out->e_machine = zizhan_vpu_fw_le16(ehdr + 18u);
    if (out->e_machine != ZIZHAN_VPU_FW_EM_XTENSA) {
        return ZIZHAN_VPU_FW_ERR_MACHINE;
    }
    out->e_entry = elf64 ? zizhan_vpu_fw_le64(ehdr + 24u)
                         : (uint64_t)zizhan_vpu_le32_get(ehdr + 24u);
    phoff = elf64 ? zizhan_vpu_fw_le64(ehdr + 32u)
                  : (uint64_t)zizhan_vpu_le32_get(ehdr + 28u);
    phentsize = elf64 ? zizhan_vpu_fw_le16(ehdr + 54u)
                      : zizhan_vpu_fw_le16(ehdr + 42u);
    phnum = elf64 ? zizhan_vpu_fw_le16(ehdr + 56u)
                  : zizhan_vpu_fw_le16(ehdr + 44u);

    if (phentsize != (elf64 ? 56u : 32u) || phnum == 0u || phnum > ZIZHAN_VPU_MAX_FW_SEGMENTS) {
        return ZIZHAN_VPU_FW_ERR_BAD_PHDR;
    }
    if (phoff > file_size || (uint64_t)phentsize * (uint64_t)phnum > file_size - phoff) {
        return ZIZHAN_VPU_FW_ERR_BAD_PHDR;
    }

    /* Count raw PT_LOAD headers (including zero-memsz placeholders) and reject signed-negative
     * / wraparound 64-bit offsets before delegating to QcomMdt. */
    for (uint16_t i = 0u; i < phnum; ++i) {
        uint8_t ph[56];
        if (read_fn(read_ctx, phoff + (uint64_t)i * (uint64_t)phentsize, ph, phentsize) != 0) {
            return ZIZHAN_VPU_FW_ERR_IO;
        }
        const uint32_t p_type = zizhan_vpu_le32_get(ph);
        const uint32_t p_flags = elf64 ? zizhan_vpu_le32_get(ph + 4u)
                                       : zizhan_vpu_le32_get(ph + 24u);
        const uint64_t p_off = elf64 ? zizhan_vpu_fw_le64(ph + 8u)
                                     : (uint64_t)zizhan_vpu_le32_get(ph + 4u);
        const uint64_t p_filesz = elf64 ? zizhan_vpu_fw_le64(ph + 32u)
                                        : (uint64_t)zizhan_vpu_le32_get(ph + 16u);
        if (p_filesz > 0ULL) {
            if (p_off > file_size || p_filesz > file_size - p_off) {
                return ZIZHAN_VPU_FW_ERR_BAD_PHDR;
            }
        }
        if (p_type == ZIZHAN_VPU_FW_PT_LOAD &&
            (p_flags & QCOM_MDT_TYPE_MASK) != QCOM_MDT_TYPE_HASH) {
            ++out->pt_load_total;
        }
    }

    mdt_rc = qcom_mdt_parse(&out->mdt, file_size, read_fn, read_ctx);
    if (mdt_rc != QcomMdtOk) {
        if (mdt_rc == QcomMdtReadError) {
            return ZIZHAN_VPU_FW_ERR_IO;
        }
        if (mdt_rc == QcomMdtNotElf) {
            return ZIZHAN_VPU_FW_ERR_NOT_ELF;
        }
        if (mdt_rc == QcomMdtTooSmall) {
            return ZIZHAN_VPU_FW_ERR_FILE_SIZE;
        }
        if (mdt_rc == QcomMdtNoHash) {
            return ZIZHAN_VPU_FW_ERR_NO_HASH;
        }
        return ZIZHAN_VPU_FW_ERR_BAD_PHDR;
    }

    if (out->mdt.count == 0u || out->mdt.count > ZIZHAN_VPU_MAX_FW_SEGMENTS) {
        return ZIZHAN_VPU_FW_ERR_BAD_PHDR;
    }
    if (out->mdt.hash < 0 || (uint32_t)out->mdt.hash >= out->mdt.count) {
        return ZIZHAN_VPU_FW_ERR_NO_HASH;
    }
    {
        const QcomMdtSegment *hash_seg = &out->mdt.segment[out->mdt.hash];
        if (hash_seg->file_size == 0ULL) {
            return ZIZHAN_VPU_FW_ERR_NO_HASH;
        }
        if (out->mdt.header_size > file_size ||
            hash_seg->file_size > file_size - out->mdt.header_size) {
            return ZIZHAN_VPU_FW_ERR_NO_HASH;
        }
        if (out->mdt.header_size + hash_seg->file_size != file_size) {
            if (hash_seg->file_offset > file_size ||
                hash_seg->file_size > file_size - hash_seg->file_offset) {
                return ZIZHAN_VPU_FW_ERR_NO_HASH;
            }
        }
        out->meta_bytes = qcom_mdt_metadata_size(&out->mdt);
        if (out->meta_bytes <= out->mdt.header_size ||
            out->meta_bytes > ZIZHAN_VPU_FW_MAX_META_BYTES) {
            return ZIZHAN_VPU_FW_ERR_NO_HASH;
        }
    }

    /* Guard against 64-bit wraparound in ((max_address + 0xfff) & ~0xfff) and enforce 7 MiB ceiling. */
    if (out->mdt.min_address > out->mdt.max_address ||
        out->mdt.max_address > UINT64_MAX - 0xfffULL) {
        return ZIZHAN_VPU_FW_ERR_SPAN_BOUNDS;
    }
    if ((out->mdt.min_address & 0xfffULL) != 0ULL) {
        return ZIZHAN_VPU_FW_ERR_SPAN_BOUNDS;
    }

    out->relocatable = (out->mdt.relocatable != 0u) ? 1 : 0;
    out->min_paddr = out->mdt.min_address;
    out->max_paddr = out->mdt.max_address;
    out->file_size = file_size;

    if (out->relocatable) {
        const uint64_t rounded_end = (out->mdt.max_address + 0xfffULL) & ~0xfffULL;
        if (rounded_end <= out->mdt.min_address) {
            return ZIZHAN_VPU_FW_ERR_SPAN_BOUNDS;
        }
        out->span_bytes = rounded_end - out->mdt.min_address;
    } else {
        if (out->mdt.min_address < ZIZHAN_VPU_REGION_BASE ||
            out->mdt.max_address > ZIZHAN_VPU_REGION_BASE + ZIZHAN_VPU_REGION_SIZE) {
            return ZIZHAN_VPU_FW_ERR_REGION_PLACE;
        }
        out->span_bytes = ((out->mdt.max_address + 0xfffULL) & ~0xfffULL) - ZIZHAN_VPU_REGION_BASE;
    }

    if (out->span_bytes == 0ULL || (out->span_bytes & 0xfffULL) != 0ULL ||
        out->span_bytes > ZIZHAN_VPU_REGION_SIZE) {
        return ZIZHAN_VPU_FW_ERR_SPAN_BOUNDS;
    }

    out->segment_count = out->mdt.count;
    for (uint32_t i = 0u; i < out->mdt.count; ++i) {
        const QcomMdtSegment *src = &out->mdt.segment[i];
        ZizhanVpuFwSegment *dst = &out->segments[i];
        if (!src->load) {
            dst->loadable = 0u;
            continue;
        }
        if (src->file_size > src->memory_size) {
            return ZIZHAN_VPU_FW_ERR_BAD_PHDR;
        }
        if (src->file_size > 0ULL) {
            if (src->file_offset > file_size || src->file_size > file_size - src->file_offset) {
                return ZIZHAN_VPU_FW_ERR_BAD_PHDR;
            }
        }
        uint64_t region_off = 0ULL;
        if (qcom_mdt_place(&out->mdt, i, ZIZHAN_VPU_REGION_BASE,
                           ZIZHAN_VPU_REGION_SIZE, &region_off) != QcomMdtOk) {
            return ZIZHAN_VPU_FW_ERR_REGION_PLACE;
        }
        dst->file_offset = src->file_offset;
        dst->file_size = src->file_size;
        dst->mem_size = src->memory_size;
        dst->region_offset = region_off;
        dst->loadable = 1u;
        ++out->loadable_count;

        if (src->file_size > UINT64_MAX - out->total_filesz ||
            src->memory_size > ZIZHAN_VPU_REGION_SIZE - out->total_memsz) {
            return ZIZHAN_VPU_FW_ERR_REGION_PLACE;
        }
        out->total_filesz += src->file_size;
        out->total_memsz += src->memory_size;
        out->total_bss_bytes += (src->memory_size - src->file_size);
    }

    if (out->loadable_count == 0u) {
        return ZIZHAN_VPU_FW_ERR_BAD_PHDR;
    }

    /* Cross-check against ZizhanVpuPlan's overlap, span & region validator using a canonical
     * non-carveout normal-RAM probe PA (0x80000000); actual meta_pa is re-checked in Step 1. */
    if (!zizhan_vpu_fw_segments_valid(out->segments, out->segment_count,
                                      out->span_bytes, 0x80000000ULL, out->meta_bytes)) {
        return ZIZHAN_VPU_FW_ERR_REGION_PLACE;
    }
    return ZIZHAN_VPU_FW_OK;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_fw_extract_metadata(const ZizhanVpuFwPlan *plan,
                                                     QcomMdtRead read_fn,
                                                     void *read_ctx,
                                                     uint8_t *dst,
                                                     uint64_t capacity) {
    if (!plan || !read_fn || !dst || plan->meta_bytes == 0ULL || capacity < plan->meta_bytes) {
        return ZIZHAN_VPU_FW_ERR_ARG;
    }
    if (qcom_mdt_metadata(&plan->mdt, read_fn, read_ctx, dst, capacity) != QcomMdtOk) {
        return ZIZHAN_VPU_FW_ERR_IO;
    }
    return ZIZHAN_VPU_FW_OK;
}

#ifdef __cplusplus
} /* extern "C" */
#endif

#endif /* ZIZHAN_VPU_FW_H */
