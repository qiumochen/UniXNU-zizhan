/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 5A (VPU-ENC): SM8475 Iris2 encoder ARP in the secure non-pixel context, pure C.
 *
 * Ground truth (docs/progress/2026-12-03-vpu-enc-phase5a.md):
 *   - Xiaomi waipio msm_vidc (LowTension/android_kernel_xiaomi_sm8475 @ 39382bf760cc)
 *     msm_vidc_get_buffer_region(): a NON-secure encode session places MSM_VIDC_BUF_ARP in
 *     MSM_VIDC_SECURE_NONPIXEL; msm_vidc_memory_alloc() takes it from the "qcom,secure-non-pixel"
 *     heap (pages hyp-assigned to VMID_CP_NON_PIXEL = 0xb) and maps it through the
 *     "venus_sec_non_pixel" context bank. ARP is queued once per session on HFI_PORT_NONE and is
 *     only destroyed by msm_vidc_destroy_buffers() after session close (never HFI-released).
 *   - zizhan live DT secure_non_pixel_cb: iommus = <&apps_smmu 0x2184 0x400>,
 *     qcom,secure-context-bank, qcom,iommu-vmid = <0xb>, virtual-addr-pool = <0x1000000 0x24800000>,
 *     no dma-coherent.
 *   - Same kernel arm-smmu.c arm_smmu_assign_table(): HLOS programs the secure-VMID context bank
 *     itself, but every page-table page is hyp-assigned HLOS -> {HLOS RW, secure VMID R};
 *     arm_smmu_unassign_table() returns them {HLOS, secure VMID} -> HLOS RWX before freeing.
 *   - Linux qcom_scm.c: MP_VIDEO_VAR = SVC_MP 0x0c / cmd 0x08, 4 VAL args; MP_ASSIGN = cmd 0x16,
 *     QCOM_SCM_ARGS(7, RO, VAL, RO, VAL, RO, VAL, VAL) with the list layout of
 *     qcom_scm_assign_mem() (src vmids | mem_map_info | dest perm info, each 64 B aligned).
 *
 * Every byte-level packer and the ownership state machine below are host-tested
 * (tools/zizhan/tests/zizhan-vpu-encode.c). Zero IOKit dependencies. */
#ifndef ZIZHAN_VPU_SECURE_ARP_H
#define ZIZHAN_VPU_SECURE_ARP_H

#include <stddef.h>
#include <stdint.h>
#include "ZizhanVpuPlan.h"

#ifdef __cplusplus
extern "C" {
#endif

/* ---- SMCCC function ids (standard call, SMC64, SiP owner) ---- */
#define ZIZHAN_VPU_SCM_MP_ASSIGN                0x16u
#define ZIZHAN_VPU_SCM_FN_MP_VIDEO_VAR          0x42000c08u
#define ZIZHAN_VPU_SCM_FN_MP_ASSIGN             0x42000c16u
#define ZIZHAN_VPU_SCM_ARGINFO_MP_VIDEO_VAR     0x00000004u /* 4 x VAL */
#define ZIZHAN_VPU_SCM_ARGINFO_MP_ASSIGN        0x00001117u /* 7: RO,VAL,RO,VAL,RO,VAL,VAL */
#define ZIZHAN_VPU_SCM_EXT_ARGS                 7u          /* args[3..9] behind x5 */

/* ---- VMIDs and permissions (include/soc/qcom/secure_buffer.h, qcom_scm.h) ---- */
#define ZIZHAN_VPU_VMID_HLOS                    0x3u
#define ZIZHAN_VPU_VMID_CP_NON_PIXEL            0xbu
#define ZIZHAN_VPU_PERM_EXEC                    0x1u
#define ZIZHAN_VPU_PERM_WRITE                   0x2u
#define ZIZHAN_VPU_PERM_READ                    0x4u
#define ZIZHAN_VPU_PERM_RW                      0x6u
#define ZIZHAN_VPU_PERM_RWX                     0x7u

/* ---- Secure non-pixel context (live DT secure_non_pixel_cb) ---- */
#define ZIZHAN_VPU_SID_VENUS_SEC_NON_PIXEL      0x2184u
#define ZIZHAN_VPU_SEC_SID_MASK                 0x0400u
#define ZIZHAN_VPU_SEC_ASID                     0x2184u
#define ZIZHAN_VPU_SEC_ARP_IOVA                 ZIZHAN_VPU_CP_NONPIXEL_START /* 0x01000000 */
#define ZIZHAN_VPU_SEC_ARP_BYTES                204800u     /* HFI_BUFFER_ARP_ENC, 50 x 4 KiB */
/* Whole 16 KiB XNU pages: nothing else can share a page that leaves HLOS ownership. */
#define ZIZHAN_VPU_SEC_XNU_PAGE                 16384u
#define ZIZHAN_VPU_SEC_ARP_BACKING_BYTES        212992u     /* 13 x 16 KiB >= 204,800 */
#define ZIZHAN_VPU_SEC_TABLE_BYTES              16384u      /* 4 x 4 KiB: L1 + L2 + L3 (+1 spare) */
#define ZIZHAN_VPU_SEC_TABLE_PAGES              4u
#define ZIZHAN_VPU_SEC_SCM_ARGS_BYTES           16384u      /* HLOS-owned SCM argument page */
#define ZIZHAN_VPU_SEC_SCM_EXT_OFFSET           0x400u

ZIZHAN_VPU_STATIC_ASSERT(ZIZHAN_VPU_SEC_ARP_BYTES % 4096u == 0u, "ARP must be 4 KiB granular");
ZIZHAN_VPU_STATIC_ASSERT(ZIZHAN_VPU_SEC_ARP_BACKING_BYTES % ZIZHAN_VPU_SEC_XNU_PAGE == 0u,
                         "ARP backing must be whole XNU pages");
ZIZHAN_VPU_STATIC_ASSERT(ZIZHAN_VPU_SEC_ARP_BACKING_BYTES >= ZIZHAN_VPU_SEC_ARP_BYTES,
                         "ARP backing too small");
ZIZHAN_VPU_STATIC_ASSERT(ZIZHAN_VPU_CP_NONPIXEL_START + ZIZHAN_VPU_CP_NONPIXEL_SIZE ==
                             ZIZHAN_VPU_CP_START + ZIZHAN_VPU_CP_SIZE,
                         "non-pixel window must end at the CP limit");
ZIZHAN_VPU_STATIC_ASSERT(ZIZHAN_VPU_CP_START + ZIZHAN_VPU_CP_SIZE == ZIZHAN_VPU_IOVA_BASE,
                         "venus_ns pool must start right after the CP range");

typedef struct {
    uint32_t fn;
    uint32_t arginfo;
    uint64_t x2;
    uint64_t x3;
    uint64_t x4;
    uint64_t x5;
} ZizhanVpuScmCall;

typedef struct {
    uint32_t vmid;
    uint32_t perm;
} ZizhanVpuVmPerm;

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_scm_fn_smc64_sip(uint32_t svc, uint32_t cmd) {
    return (1u << 30) | (2u << 24) | ((svc & 0xffu) << 8) | (cmd & 0xffu);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_scm_arginfo(uint32_t count, const uint32_t *types) {
    uint32_t v = count & 0xfu;
    for (uint32_t i = 0u; types && i < count && i < 10u; ++i) {
        v |= (types[i] & 3u) << (4u + 2u * i);
    }
    return v;
}

/* MP_VIDEO_VAR(cp_start, cp_size, cp_nonpixel_start, cp_nonpixel_size): the non-pixel window must lie
 * inside the CP range, everything 1 MiB aligned, nothing wraps (Linux venus firmware.c porting notes:
 * cp_size = venus_ns pool start, non-pixel = venus_sec_non_pixel pool). */
ZIZHAN_VPU_INLINE int zizhan_vpu_scm_mp_video_var_pack(uint32_t cp_start, uint32_t cp_size,
                                                       uint32_t np_start, uint32_t np_size,
                                                       ZizhanVpuScmCall *out) {
    if (!out) {
        return -1;
    }
    zizhan_vpu_mem_zero_local(out, sizeof(*out));
    const uint64_t cp_end = (uint64_t)cp_start + (uint64_t)cp_size;
    const uint64_t np_end = (uint64_t)np_start + (uint64_t)np_size;
    if (cp_size == 0u || np_size == 0u || cp_end > 0x100000000ULL ||
        ((cp_start | cp_size | np_start | np_size) & 0xfffffu) != 0u ||
        np_start < cp_start || np_end > cp_end) {
        return -1;
    }
    out->fn = zizhan_vpu_scm_fn_smc64_sip(ZIZHAN_VPU_SCM_SVC_MP, ZIZHAN_VPU_SCM_MP_VIDEO_VAR);
    out->arginfo = ZIZHAN_VPU_SCM_ARGINFO_MP_VIDEO_VAR;
    out->x2 = cp_start;
    out->x3 = cp_size;
    out->x4 = np_start;
    out->x5 = np_size;
    return 0;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_align64_u32(uint32_t v) {
    return (v + 63u) & ~63u;
}

ZIZHAN_VPU_INLINE void zizhan_vpu_put_le32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

ZIZHAN_VPU_INLINE void zizhan_vpu_put_le64(uint8_t *p, uint64_t v) {
    zizhan_vpu_put_le32(p, (uint32_t)v);
    zizhan_vpu_put_le32(p + 4, (uint32_t)(v >> 32));
}

ZIZHAN_VPU_INLINE int zizhan_vpu_vmid_known(uint32_t vmid) {
    return (vmid == ZIZHAN_VPU_VMID_HLOS || vmid == ZIZHAN_VPU_VMID_CP_NON_PIXEL) ? 1 : 0;
}

/* Lays out one MP_ASSIGN request exactly like Linux qcom_scm_assign_mem() inside a caller-owned,
 * physically contiguous, HLOS-only argument page `buf` (CPU VA) / `buf_pa`:
 *   +0                         : le32 source vmids                (src_sz = 4 * nsrc)
 *   +align64(src_sz)           : {le64 mem_addr, le64 mem_size}   (16 B)
 *   +align64(src_sz) + 64      : {le32 vmid, le32 perm, le64 ctx=0, le32 ctx_size=0, le32 0} x ndst
 *   +ZIZHAN_VPU_SEC_SCM_EXT_OFFSET: le64 ext args {src_sz, dest_pa, dest_sz, 0, 0, 0, 0} -> x5
 * Register image: x2 = mem list PA, x3 = 16, x4 = src list PA, x5 = ext args PA.
 * The caller must clean [buf, buf + used) to PoC before the SMC. */
ZIZHAN_VPU_INLINE int zizhan_vpu_scm_assign_pack(uint8_t *buf, size_t buf_len, uint64_t buf_pa,
                                                 uint64_t mem_pa, uint64_t mem_bytes,
                                                 const uint32_t *src, uint32_t nsrc,
                                                 const ZizhanVpuVmPerm *dst, uint32_t ndst,
                                                 ZizhanVpuScmCall *out, size_t *used_out) {
    if (!out) {
        return -1;
    }
    zizhan_vpu_mem_zero_local(out, sizeof(*out));
    if (used_out) {
        *used_out = 0u;
    }
    const size_t used = ZIZHAN_VPU_SEC_SCM_EXT_OFFSET + 8u * ZIZHAN_VPU_SCM_EXT_ARGS;
    if (!buf || !src || !dst || buf_len < used || (buf_pa & 4095ULL) != 0ULL ||
        !zizhan_vpu_pa_range_valid(buf_pa, ((uint64_t)used + 4095ULL) & ~4095ULL) ||
        (mem_pa & 4095ULL) != 0ULL || (mem_bytes & 4095ULL) != 0ULL ||
        !zizhan_vpu_pa_range_valid(mem_pa, mem_bytes) ||
        (mem_pa < buf_pa + buf_len && buf_pa < mem_pa + mem_bytes) ||
        nsrc == 0u || nsrc > 2u || ndst == 0u || ndst > 2u) {
        return -1;
    }
    for (uint32_t i = 0u; i < nsrc; ++i) {
        if (!zizhan_vpu_vmid_known(src[i]) || (i == 1u && src[1] == src[0])) {
            return -1;
        }
    }
    for (uint32_t i = 0u; i < ndst; ++i) {
        if (!zizhan_vpu_vmid_known(dst[i].vmid) || dst[i].perm == 0u ||
            (dst[i].perm & ~ZIZHAN_VPU_PERM_RWX) != 0u ||
            (i == 1u && dst[1].vmid == dst[0].vmid)) {
            return -1;
        }
    }
    const uint32_t src_sz = 4u * nsrc;
    const uint32_t mem_sz = 16u;
    const uint32_t dst_sz = 24u * ndst;
    const uint32_t mem_off = zizhan_vpu_align64_u32(src_sz);
    const uint32_t dst_off = mem_off + zizhan_vpu_align64_u32(mem_sz);
    if (dst_off + dst_sz > ZIZHAN_VPU_SEC_SCM_EXT_OFFSET) {
        return -1;
    }
    for (size_t i = 0u; i < used; ++i) {
        buf[i] = 0u;
    }
    for (uint32_t i = 0u; i < nsrc; ++i) {
        zizhan_vpu_put_le32(buf + 4u * i, src[i]);
    }
    zizhan_vpu_put_le64(buf + mem_off, mem_pa);
    zizhan_vpu_put_le64(buf + mem_off + 8u, mem_bytes);
    for (uint32_t i = 0u; i < ndst; ++i) {
        uint8_t *d = buf + dst_off + 24u * i;
        zizhan_vpu_put_le32(d, dst[i].vmid);
        zizhan_vpu_put_le32(d + 4u, dst[i].perm);
    }
    uint8_t *ext = buf + ZIZHAN_VPU_SEC_SCM_EXT_OFFSET;
    zizhan_vpu_put_le64(ext, src_sz);
    zizhan_vpu_put_le64(ext + 8u, buf_pa + dst_off);
    zizhan_vpu_put_le64(ext + 16u, dst_sz);

    out->fn = zizhan_vpu_scm_fn_smc64_sip(ZIZHAN_VPU_SCM_SVC_MP, ZIZHAN_VPU_SCM_MP_ASSIGN);
    out->arginfo = ZIZHAN_VPU_SCM_ARGINFO_MP_ASSIGN;
    out->x2 = buf_pa + mem_off;
    out->x3 = mem_sz;
    out->x4 = buf_pa;
    out->x5 = buf_pa + ZIZHAN_VPU_SEC_SCM_EXT_OFFSET;
    if (used_out) {
        *used_out = used;
    }
    return 0;
}

/* ARP IOVA must sit in [cp_nonpixel_start, cp_nonpixel_start + size), 4 KiB aligned, exactly
 * HFI_BUFFER_ARP_ENC long, and therefore below the venus_ns pool (UC_REGION, decode, encode). */
ZIZHAN_VPU_INLINE int zizhan_vpu_sec_arp_iova_valid(uint32_t iova, uint32_t bytes) {
    const uint64_t end = (uint64_t)iova + (uint64_t)bytes;
    if ((iova & 4095u) != 0u || bytes != ZIZHAN_VPU_SEC_ARP_BYTES ||
        iova < ZIZHAN_VPU_CP_NONPIXEL_START ||
        end > (uint64_t)ZIZHAN_VPU_CP_NONPIXEL_START + ZIZHAN_VPU_CP_NONPIXEL_SIZE ||
        end > (uint64_t)ZIZHAN_VPU_IOVA_BASE) {
        return 0;
    }
    return 1;
}

/* =========================================================================
 * Ownership state machine.
 * Each region (tables, data) is HLOS, ASSIGNED (TZ confirmed) or UNKNOWN (a forward assign
 * returned an error: TZ state is not trusted). A region may be handed back to the XNU allocator
 * ONLY when it is HLOS; anything else is quarantined (pinned for the rest of the boot).
 * ========================================================================= */

enum {
    ZIZHAN_VPU_SEC_OWNER_HLOS = 0,
    ZIZHAN_VPU_SEC_OWNER_ASSIGNED = 1,
    ZIZHAN_VPU_SEC_OWNER_UNKNOWN = 2
};

enum {
    ZIZHAN_VPU_SEC_REGION_TABLES = 0,
    ZIZHAN_VPU_SEC_REGION_DATA = 1
};

enum {
    ZIZHAN_VPU_SEC_STEP_TABLES_ASSIGN = 1,
    ZIZHAN_VPU_SEC_STEP_DATA_ASSIGN = 2,
    ZIZHAN_VPU_SEC_STEP_SMMU_INSTALL = 3,
    ZIZHAN_VPU_SEC_STEP_SMMU_REMOVE = 4,
    ZIZHAN_VPU_SEC_STEP_DATA_RECLAIM = 5,
    ZIZHAN_VPU_SEC_STEP_TABLES_RECLAIM = 6,
    ZIZHAN_VPU_SEC_STEP_QUARANTINE = 7,
    ZIZHAN_VPU_SEC_STEP_DONE = 8
};

enum {
    ZIZHAN_VPU_SEC_OK = 0,
    ZIZHAN_VPU_SEC_QUARANTINED = 1,
    ZIZHAN_VPU_SEC_ERR_ARG = -1,
    ZIZHAN_VPU_SEC_ERR_TABLES_ASSIGN = -2,
    ZIZHAN_VPU_SEC_ERR_DATA_ASSIGN = -3,
    ZIZHAN_VPU_SEC_ERR_SMMU_INSTALL = -4
};

#define ZIZHAN_VPU_SEC_TRACE_MAX 16u

typedef struct {
    void *ctx;
    /* One MP_ASSIGN over the whole region; returns 0 only when x0 == 0 (x0 reported back). */
    int (*assign)(void *ctx, uint32_t region, const uint32_t *src, uint32_t nsrc,
                  const ZizhanVpuVmPerm *dst, uint32_t ndst, int64_t *x0_out);
    /* Program a free context bank + SMR for SID 0x2184 with the (already shared) tables. */
    int (*smmu_install)(void *ctx);
    /* S2CR -> fault, disable the bank + TLBI, restore SMR/S2CR. Must cope with a partial install. */
    int (*smmu_remove)(void *ctx);
    void (*trace)(void *ctx, uint32_t step, int rc, int64_t x0); /* optional */
} ZizhanVpuSecArpOps;

typedef struct {
    uint32_t tables_owner;
    uint32_t data_owner;
    int smmu_installed;     /* install reported success */
    int smmu_touched;       /* install was attempted (maybe partial) and not yet removed */
    int smmu_stuck;         /* remove failed: tables may still be walked */
    int fw_booted;          /* PAS auth_and_reset succeeded at least once */
    int fw_shutdown_ok;     /* PAS shutdown(9) returned 0 after boot */
    int hfi_queued;         /* HFI_CMD_BUFFER(ARP) reached the command queue */
    int close_acked;        /* HFI_CMD_CLOSE acked by firmware */
    int tables_free_ok;     /* outputs: region may be released to XNU */
    int data_free_ok;
    int tables_quarantined;
    int data_quarantined;
    int torn_down;
    uint32_t fail_step;
    int64_t last_x0;
    uint32_t trace_count;
    uint32_t trace_steps[ZIZHAN_VPU_SEC_TRACE_MAX];
} ZizhanVpuSecArp;

ZIZHAN_VPU_INLINE void zizhan_vpu_sec_arp_init(ZizhanVpuSecArp *a) {
    if (a) {
        zizhan_vpu_mem_zero_local(a, sizeof(*a));
    }
}

ZIZHAN_VPU_INLINE void zizhan_vpu_sec_arp_note(ZizhanVpuSecArp *a, const ZizhanVpuSecArpOps *ops,
                                               uint32_t step, int rc, int64_t x0) {
    if (a->trace_count < ZIZHAN_VPU_SEC_TRACE_MAX) {
        a->trace_steps[a->trace_count] = step;
    }
    a->trace_count++;
    if (rc != 0 && a->fail_step == 0u) {
        a->fail_step = step;
    }
    a->last_x0 = x0;
    if (ops && ops->trace) {
        ops->trace(ops->ctx, step, rc, x0);
    }
}

/* Firmware may still dereference the ARP unless it never saw it, closed the session, or was shut down. */
ZIZHAN_VPU_INLINE int zizhan_vpu_sec_arp_fw_quiesced(const ZizhanVpuSecArp *a) {
    return (!a->hfi_queued || a->close_acked || a->fw_shutdown_ok || !a->fw_booted) ? 1 : 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_sec_arp_ops_valid(const ZizhanVpuSecArpOps *ops) {
    return (ops && ops->assign && ops->smmu_install && ops->smmu_remove) ? 1 : 0;
}

/* Reverse of setup; idempotent. Order: SMMU remove -> data back to HLOS -> tables back to HLOS.
 * Returns ZIZHAN_VPU_SEC_OK when both regions are HLOS-owned again (free_ok set), otherwise
 * ZIZHAN_VPU_SEC_QUARANTINED with the affected region(s) pinned. */
ZIZHAN_VPU_INLINE int zizhan_vpu_sec_arp_teardown(ZizhanVpuSecArp *a, const ZizhanVpuSecArpOps *ops) {
    if (!a || !zizhan_vpu_sec_arp_ops_valid(ops)) {
        return ZIZHAN_VPU_SEC_ERR_ARG;
    }
    if (a->torn_down) {
        return (a->tables_quarantined || a->data_quarantined) ? ZIZHAN_VPU_SEC_QUARANTINED
                                                              : ZIZHAN_VPU_SEC_OK;
    }
    if (a->smmu_installed || a->smmu_touched) {
        const int rc = ops->smmu_remove(ops->ctx);
        zizhan_vpu_sec_arp_note(a, ops, ZIZHAN_VPU_SEC_STEP_SMMU_REMOVE, rc, 0);
        if (rc != 0) {
            a->smmu_stuck = 1;
        } else {
            a->smmu_installed = 0;
            a->smmu_touched = 0;
        }
    }
    const int quiesced = zizhan_vpu_sec_arp_fw_quiesced(a);

    /* Data: VMID 0xb -> HLOS RWX, only once no SMMU path and no live firmware can reach it. */
    if (a->data_owner != ZIZHAN_VPU_SEC_OWNER_HLOS && quiesced && !a->smmu_stuck) {
        const uint32_t src[1] = {ZIZHAN_VPU_VMID_CP_NON_PIXEL};
        const ZizhanVpuVmPerm dst[1] = {{ZIZHAN_VPU_VMID_HLOS, ZIZHAN_VPU_PERM_RWX}};
        int64_t x0 = -1;
        const int rc = ops->assign(ops->ctx, ZIZHAN_VPU_SEC_REGION_DATA, src, 1u, dst, 1u, &x0);
        zizhan_vpu_sec_arp_note(a, ops, ZIZHAN_VPU_SEC_STEP_DATA_RECLAIM, rc, x0);
        if (rc == 0) {
            a->data_owner = ZIZHAN_VPU_SEC_OWNER_HLOS;
        }
    }
    /* Tables: {HLOS, 0xb} -> HLOS RWX, only once the context bank can no longer walk them. */
    if (a->tables_owner != ZIZHAN_VPU_SEC_OWNER_HLOS && !a->smmu_stuck) {
        const uint32_t src[2] = {ZIZHAN_VPU_VMID_HLOS, ZIZHAN_VPU_VMID_CP_NON_PIXEL};
        const ZizhanVpuVmPerm dst[1] = {{ZIZHAN_VPU_VMID_HLOS, ZIZHAN_VPU_PERM_RWX}};
        int64_t x0 = -1;
        const int rc = ops->assign(ops->ctx, ZIZHAN_VPU_SEC_REGION_TABLES, src, 2u, dst, 1u, &x0);
        zizhan_vpu_sec_arp_note(a, ops, ZIZHAN_VPU_SEC_STEP_TABLES_RECLAIM, rc, x0);
        if (rc == 0) {
            a->tables_owner = ZIZHAN_VPU_SEC_OWNER_HLOS;
        }
    }
    a->data_free_ok = (a->data_owner == ZIZHAN_VPU_SEC_OWNER_HLOS) ? 1 : 0;
    a->tables_free_ok = (a->tables_owner == ZIZHAN_VPU_SEC_OWNER_HLOS && !a->smmu_stuck) ? 1 : 0;
    a->data_quarantined = a->data_free_ok ? 0 : 1;
    a->tables_quarantined = a->tables_free_ok ? 0 : 1;
    a->torn_down = 1;
    if (a->data_quarantined || a->tables_quarantined) {
        zizhan_vpu_sec_arp_note(a, ops, ZIZHAN_VPU_SEC_STEP_QUARANTINE, 1, a->last_x0);
        return ZIZHAN_VPU_SEC_QUARANTINED;
    }
    zizhan_vpu_sec_arp_note(a, ops, ZIZHAN_VPU_SEC_STEP_DONE, 0, 0);
    return ZIZHAN_VPU_SEC_OK;
}

/* Setup: tables HLOS -> {HLOS RW, 0xb R}; ARP HLOS -> {0xb RW}; then the SID 0x2184 context bank.
 * The caller has already built + cleaned the tables and zeroed + cleaned/invalidated the ARP.
 * Any failure unwinds through teardown (whose result is reflected in the free_ok/quarantine flags). */
ZIZHAN_VPU_INLINE int zizhan_vpu_sec_arp_setup(ZizhanVpuSecArp *a, const ZizhanVpuSecArpOps *ops) {
    if (!a || !zizhan_vpu_sec_arp_ops_valid(ops) || a->torn_down ||
        a->tables_owner != ZIZHAN_VPU_SEC_OWNER_HLOS || a->data_owner != ZIZHAN_VPU_SEC_OWNER_HLOS ||
        a->smmu_installed || a->smmu_touched || a->hfi_queued) {
        return ZIZHAN_VPU_SEC_ERR_ARG;
    }
    {
        const uint32_t src[1] = {ZIZHAN_VPU_VMID_HLOS};
        const ZizhanVpuVmPerm dst[2] = {{ZIZHAN_VPU_VMID_HLOS, ZIZHAN_VPU_PERM_RW},
                                        {ZIZHAN_VPU_VMID_CP_NON_PIXEL, ZIZHAN_VPU_PERM_READ}};
        int64_t x0 = -1;
        const int rc = ops->assign(ops->ctx, ZIZHAN_VPU_SEC_REGION_TABLES, src, 1u, dst, 2u, &x0);
        zizhan_vpu_sec_arp_note(a, ops, ZIZHAN_VPU_SEC_STEP_TABLES_ASSIGN, rc, x0);
        if (rc != 0) {
            a->tables_owner = ZIZHAN_VPU_SEC_OWNER_UNKNOWN;
            (void)zizhan_vpu_sec_arp_teardown(a, ops);
            return ZIZHAN_VPU_SEC_ERR_TABLES_ASSIGN;
        }
        a->tables_owner = ZIZHAN_VPU_SEC_OWNER_ASSIGNED;
    }
    {
        const uint32_t src[1] = {ZIZHAN_VPU_VMID_HLOS};
        const ZizhanVpuVmPerm dst[1] = {{ZIZHAN_VPU_VMID_CP_NON_PIXEL, ZIZHAN_VPU_PERM_RW}};
        int64_t x0 = -1;
        const int rc = ops->assign(ops->ctx, ZIZHAN_VPU_SEC_REGION_DATA, src, 1u, dst, 1u, &x0);
        zizhan_vpu_sec_arp_note(a, ops, ZIZHAN_VPU_SEC_STEP_DATA_ASSIGN, rc, x0);
        if (rc != 0) {
            a->data_owner = ZIZHAN_VPU_SEC_OWNER_UNKNOWN;
            (void)zizhan_vpu_sec_arp_teardown(a, ops);
            return ZIZHAN_VPU_SEC_ERR_DATA_ASSIGN;
        }
        a->data_owner = ZIZHAN_VPU_SEC_OWNER_ASSIGNED;
    }
    a->smmu_touched = 1;
    {
        const int rc = ops->smmu_install(ops->ctx);
        zizhan_vpu_sec_arp_note(a, ops, ZIZHAN_VPU_SEC_STEP_SMMU_INSTALL, rc, 0);
        if (rc != 0) {
            (void)zizhan_vpu_sec_arp_teardown(a, ops);
            return ZIZHAN_VPU_SEC_ERR_SMMU_INSTALL;
        }
    }
    a->smmu_installed = 1;
    return ZIZHAN_VPU_SEC_OK;
}

/* Gate for queueing HFI_BUFFER_ARP: all three secure prerequisites live, nothing torn down. */
ZIZHAN_VPU_INLINE int zizhan_vpu_sec_arp_ready(const ZizhanVpuSecArp *a) {
    return (a && !a->torn_down && a->smmu_installed &&
            a->tables_owner == ZIZHAN_VPU_SEC_OWNER_ASSIGNED &&
            a->data_owner == ZIZHAN_VPU_SEC_OWNER_ASSIGNED) ? 1 : 0;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_VPU_SECURE_ARP_H */
