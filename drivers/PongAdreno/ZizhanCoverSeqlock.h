/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Pure-C cover scanout seqlock (GPU-02) and zero-copy canvas slot deferred-free
 * state machine (GPU-04). Zero OS headers; host-tested with ASan/UBSan. */
#ifndef ZIZHAN_COVER_SEQLOCK_H
#define ZIZHAN_COVER_SEQLOCK_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint32_t seq;
    const uint8_t *va;
    uint64_t phys;
    uint32_t width;
    uint32_t height;
    uint32_t stride;
} ZizhanCoverSeqlock;

/* Writer is serialized under scanout_gate. Store odd sequence FIRST, issue a
 * release fence (dmb ishst on AArch64) so subsequent payload stores can never
 * be hoisted before the odd marker, then publish even sequence with release. */
static inline void zizhan_cover_seqlock_write(ZizhanCoverSeqlock *lk,
                                              const uint8_t *va,
                                              uint64_t phys,
                                              uint32_t width,
                                              uint32_t height,
                                              uint32_t stride)
{
    if (!lk || !va) {
        return;
    }
    const uint32_t s0 = (__atomic_load_n(&lk->seq, __ATOMIC_RELAXED) & ~1u) + 1u;
    __atomic_store_n(&lk->seq, s0, __ATOMIC_RELAXED);
    __atomic_thread_fence(__ATOMIC_RELEASE);
    __atomic_store_n(&lk->va, va, __ATOMIC_RELAXED);
    __atomic_store_n(&lk->phys, phys, __ATOMIC_RELAXED);
    __atomic_store_n(&lk->width, width, __ATOMIC_RELAXED);
    __atomic_store_n(&lk->height, height, __ATOMIC_RELAXED);
    __atomic_store_n(&lk->stride, stride, __ATOMIC_RELAXED);
    uint32_t s1 = s0 + 1u;
    if (s1 == 0u) {
        s1 = 2u;
    }
    __atomic_store_n(&lk->seq, s1, __ATOMIC_RELEASE);
}

static inline uint32_t zizhan_cover_seqlock_read(const ZizhanCoverSeqlock *lk,
                                                 const uint8_t **va_out,
                                                 uint64_t *phys_out,
                                                 uint32_t *w_out,
                                                 uint32_t *h_out,
                                                 uint32_t *stride_out)
{
    if (!lk) {
        return 0u;
    }
    for (unsigned tries = 0u; tries < 4u; ++tries) {
        const uint32_t s0 = __atomic_load_n(&lk->seq, __ATOMIC_ACQUIRE);
        if ((s0 & 1u) != 0u || s0 == 0u) {
            continue;
        }
        const uint8_t *va = __atomic_load_n(&lk->va, __ATOMIC_RELAXED);
        const uint64_t phys = __atomic_load_n(&lk->phys, __ATOMIC_RELAXED);
        const uint32_t w = __atomic_load_n(&lk->width, __ATOMIC_RELAXED);
        const uint32_t h = __atomic_load_n(&lk->height, __ATOMIC_RELAXED);
        const uint32_t st = __atomic_load_n(&lk->stride, __ATOMIC_RELAXED);
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        const uint32_t s1 = __atomic_load_n(&lk->seq, __ATOMIC_RELAXED);
        if (s0 == s1 && va != NULL) {
            if (va_out) {
                *va_out = va;
            }
            if (phys_out) {
                *phys_out = phys;
            }
            if (w_out) {
                *w_out = w;
            }
            if (h_out) {
                *h_out = h;
            }
            if (stride_out) {
                *stride_out = st;
            }
            return s0 >> 1;
        }
    }
    return 0u;
}

/* GPU-02: Before coverSeq > 0, only fall back to dbShown when dbShown > 0
 * (a real pool/slot buffer, never db[0] splash 0xb8000000 paired with db[1] VA). */
static inline int zizhan_cover_fallback_valid(int db_shown, unsigned db_n)
{
    return (db_shown > 0 && (unsigned)db_shown < db_n) ? 1 : 0;
}

/* GPU-04: Defer releasing a zero-copy canvas slot while DPU is still scanning
 * it (db_shown) or latching a pending flip to it (db_flipped). */
static inline int zizhan_slot_request_free(uint8_t *used,
                                           uint8_t *pending_free,
                                           int slot_db,
                                           int db_shown,
                                           int db_flipped)
{
    if (!used || !pending_free || !*used) {
        return 0;
    }
    if (slot_db >= 0 && (slot_db == db_shown || slot_db == db_flipped)) {
        *pending_free = 1u;
        return 0;
    }
    *used = 0u;
    *pending_free = 0u;
    return 1;
}

static inline unsigned zizhan_slot_reap_retired(unsigned slot_count,
                                                uint8_t *used,
                                                uint8_t *pending_free,
                                                const int *slot_db,
                                                int db_shown,
                                                int db_flipped)
{
    if (!used || !pending_free || !slot_db) {
        return 0u;
    }
    unsigned reaped = 0u;
    for (unsigned i = 0u; i < slot_count; ++i) {
        if (pending_free[i] && slot_db[i] != db_shown && slot_db[i] != db_flipped) {
            used[i] = 0u;
            pending_free[i] = 0u;
            ++reaped;
        }
    }
    return reaped;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_COVER_SEQLOCK_H */
