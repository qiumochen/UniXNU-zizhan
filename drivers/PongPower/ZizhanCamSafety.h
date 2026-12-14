/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Pure-C camera SMMU page-table lifetime guard (CAM-01), platform sleep busy gate (CAM-02),
 * and 4-slot pinned frame pool for tear-free chunked sysctl reads (CAM-03 / CAM-05).
 * Zero OS headers; host-tested with ASan/UBSan by tools/zizhan/tests/cam-safety.c. */
#ifndef ZIZHAN_CAM_SAFETY_H
#define ZIZHAN_CAM_SAFETY_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include "../PongAdreno/ArmSmmu4K/ArmSmmu4KProgram.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint8_t cb_active;
    uint8_t smr_dirty;
    uint8_t retain_tables;
} ZizhanCamSmmuState;

static inline void zizhan_cam_smmu_init(ZizhanCamSmmuState *s)
{
    if (s) {
        memset(s, 0, sizeof(*s));
    }
}

static inline void zizhan_cam_smmu_after_program(ZizhanCamSmmuState *s,
                                                 ArmSmmu4KStatus st,
                                                 const ArmSmmu4KProgramResult *prog)
{
    if (!s) {
        return;
    }
    if (st == ArmSmmu4KSuccess) {
        s->cb_active = 1u;
        s->retain_tables = 1u;
        return;
    }
    s->cb_active = 0u;
    if (!prog || prog->writes == 0u) {
        return;
    }
    if (prog->disabled_verified && prog->tlb_synchronized && !prog->must_retain_tables) {
        return;
    }
    s->retain_tables = 1u;
}

static inline void zizhan_cam_smmu_note_smr_written(ZizhanCamSmmuState *s)
{
    if (s) {
        s->smr_dirty = 1u;
    }
}

static inline void zizhan_cam_smmu_note_smr_restored(ZizhanCamSmmuState *s)
{
    if (s) {
        s->smr_dirty = 0u;
    }
}

static inline void zizhan_cam_smmu_after_disable(ZizhanCamSmmuState *s,
                                                 ArmSmmu4KStatus st,
                                                 const ArmSmmu4KProgramResult *dis)
{
    if (!s) {
        return;
    }
    s->cb_active = 0u;
    if (st == ArmSmmu4KSuccess && dis && dis->disabled_verified &&
        dis->tlb_synchronized && !dis->must_retain_tables) {
        s->retain_tables = 0u;
    } else {
        s->retain_tables = 1u;
    }
}

static inline void zizhan_cam_smmu_force_retain(ZizhanCamSmmuState *s)
{
    if (s) {
        s->retain_tables = 1u;
    }
}

static inline int zizhan_cam_smmu_can_free_tables(const ZizhanCamSmmuState *s)
{
    if (!s) {
        return 0;
    }
    return (!s->cb_active && !s->smr_dirty && !s->retain_tables) ? 1 : 0;
}

static inline int zizhan_cam_smmu_allow_setup(const volatile uint32_t *quarantined)
{
    if (quarantined && __atomic_load_n(quarantined, __ATOMIC_ACQUIRE) != 0u) {
        return 0;
    }
    return 1;
}

static inline int zizhan_cam_smmu_free_or_quarantine(const ZizhanCamSmmuState *s,
                                                     volatile uint32_t *quarantined)
{
    if (!zizhan_cam_smmu_can_free_tables(s)) {
        if (quarantined) {
            __atomic_store_n(quarantined, 1u, __ATOMIC_RELEASE);
        }
        return 0;
    }
    return 1;
}

/* CAM-02: Report camera busy throughout hardware bring-up (openHardware 0.5-1.6s),
 * active streaming, lens switches, and active userland lease windows. */
static inline int zizhan_cam_is_sleep_busy(int hw_in_flight,
                                           int active_sensor,
                                           int desired_mode,
                                           uint64_t now_ticks,
                                           uint64_t lease_until_ticks)
{
    if (hw_in_flight != 0 || active_sensor != 0) {
        return 1;
    }
    if (desired_mode > 0 && now_ticks < lease_until_ticks) {
        return 1;
    }
    return 0;
}

/* CAM-03 & CAM-05: 4-slot frame pool with per-reader chunk pinning under gLock. */
enum {
    ZIZHAN_CAM_FRAME_SLOTS = 4,
    ZIZHAN_CAM_MAX_READERS = 4
};

typedef struct {
    uint8_t active;
    uint8_t slot;
    uintptr_t reader_id;
    size_t next_offset;
    size_t pinned_total;
    uint64_t pinned_at;
} ZizhanCamReaderPin;

typedef struct {
    int published_slot;
    int writing_slot;
    uint32_t published_seq;
    uint32_t monotonic_seq;
    uint32_t session_epoch;
    uint32_t pin_count[ZIZHAN_CAM_FRAME_SLOTS];
    uint32_t in_flight_copies[ZIZHAN_CAM_FRAME_SLOTS];
    ZizhanCamReaderPin readers[ZIZHAN_CAM_MAX_READERS];
} ZizhanCamFramePool;

static inline void zizhan_cam_pool_init(ZizhanCamFramePool *p)
{
    if (!p) {
        return;
    }
    memset(p, 0, sizeof(*p));
    p->published_slot = -1;
    p->writing_slot = -1;
}

static inline void zizhan_cam_pool_release_reader_idx(ZizhanCamFramePool *p, unsigned idx)
{
    if (!p || idx >= ZIZHAN_CAM_MAX_READERS || !p->readers[idx].active) {
        return;
    }
    const uint8_t s = p->readers[idx].slot;
    if (s < ZIZHAN_CAM_FRAME_SLOTS && p->pin_count[s] > 0u) {
        p->pin_count[s]--;
    }
    memset(&p->readers[idx], 0, sizeof(p->readers[idx]));
}

static inline void zizhan_cam_pool_reap_expired(ZizhanCamFramePool *p,
                                                uint64_t now_ticks,
                                                uint64_t max_pin_ticks)
{
    if (!p || max_pin_ticks == 0ull) {
        return;
    }
    for (unsigned i = 0; i < ZIZHAN_CAM_MAX_READERS; ++i) {
        if (p->readers[i].active && now_ticks >= p->readers[i].pinned_at &&
            (now_ticks - p->readers[i].pinned_at) >= max_pin_ticks) {
            zizhan_cam_pool_release_reader_idx(p, i);
        }
    }
}

static inline void zizhan_cam_pool_invalidate(ZizhanCamFramePool *p)
{
    if (!p) {
        return;
    }
    p->session_epoch++;
    p->published_slot = -1;
    p->published_seq = 0u;
}

static inline int zizhan_cam_pool_acquire_write(ZizhanCamFramePool *p,
                                                uint64_t now_ticks,
                                                uint64_t max_pin_ticks,
                                                uint32_t *out_epoch)
{
    if (!p || p->writing_slot >= 0) {
        return -1;
    }
    zizhan_cam_pool_reap_expired(p, now_ticks, max_pin_ticks);
    for (int s = 0; s < ZIZHAN_CAM_FRAME_SLOTS; ++s) {
        if (s != p->published_slot && p->pin_count[s] == 0u && p->in_flight_copies[s] == 0u) {
            p->writing_slot = s;
            if (out_epoch) {
                *out_epoch = p->session_epoch;
            }
            return s;
        }
    }
    return -1;
}

static inline void zizhan_cam_pool_cancel_write(ZizhanCamFramePool *p, int slot)
{
    if (p && slot >= 0 && p->writing_slot == slot) {
        p->writing_slot = -1;
    }
}

static inline int zizhan_cam_pool_publish_write(ZizhanCamFramePool *p,
                                                int slot,
                                                uint32_t write_epoch,
                                                uint32_t *out_seq)
{
    if (!p || slot < 0 || slot >= ZIZHAN_CAM_FRAME_SLOTS || p->writing_slot != slot) {
        return 0;
    }
    p->writing_slot = -1;
    if (write_epoch != p->session_epoch) {
        return 0;
    }
    uint32_t seq = ++p->monotonic_seq;
    if ((seq & 0x00ffffffu) == 0u) {
        seq = ++p->monotonic_seq;
    }
    p->published_slot = slot;
    p->published_seq = seq;
    if (out_seq) {
        *out_seq = seq;
    }
    return 1;
}

static inline size_t zizhan_cam_pool_begin_read(ZizhanCamFramePool *p,
                                                uintptr_t reader_id,
                                                size_t offset,
                                                size_t max_bytes,
                                                size_t total_bytes,
                                                size_t chunk_size,
                                                uint64_t now_ticks,
                                                uint64_t max_pin_ticks,
                                                int *out_slot)
{
    if (out_slot) {
        *out_slot = -1;
    }
    if (!p || max_bytes == 0u) {
        return 0u;
    }
    zizhan_cam_pool_reap_expired(p, now_ticks, max_pin_ticks);

    if (offset == 0u) {
        if (total_bytes == 0u) {
            return 0u;
        }
        size_t avail = total_bytes;
        if (avail > max_bytes) {
            avail = max_bytes;
        }
        for (unsigned i = 0; i < ZIZHAN_CAM_MAX_READERS; ++i) {
            if (p->readers[i].active && p->readers[i].reader_id == reader_id) {
                zizhan_cam_pool_release_reader_idx(p, i);
            }
        }
        if (p->published_slot < 0 || p->published_slot >= ZIZHAN_CAM_FRAME_SLOTS || p->published_seq == 0u) {
            return 0u;
        }
        const int slot = p->published_slot;
        const int more_chunks = (avail < total_bytes && chunk_size > 0u && max_bytes >= chunk_size) ? 1 : 0;
        if (more_chunks) {
            unsigned pick = ZIZHAN_CAM_MAX_READERS;
            for (unsigned i = 0; i < ZIZHAN_CAM_MAX_READERS; ++i) {
                if (!p->readers[i].active) {
                    pick = i;
                    break;
                }
            }
            if (pick == ZIZHAN_CAM_MAX_READERS) {
                pick = 0u;
                for (unsigned i = 1u; i < ZIZHAN_CAM_MAX_READERS; ++i) {
                    if (p->readers[i].pinned_at < p->readers[pick].pinned_at) {
                        pick = i;
                    }
                }
                zizhan_cam_pool_release_reader_idx(p, pick);
            }
            p->readers[pick].active = 1u;
            p->readers[pick].slot = (uint8_t)slot;
            p->readers[pick].reader_id = reader_id;
            p->readers[pick].next_offset = avail;
            p->readers[pick].pinned_total = total_bytes;
            p->readers[pick].pinned_at = now_ticks;
            p->pin_count[slot]++;
        }
        p->in_flight_copies[slot]++;
        if (out_slot) {
            *out_slot = slot;
        }
        return avail;
    }

    for (unsigned i = 0; i < ZIZHAN_CAM_MAX_READERS; ++i) {
        if (p->readers[i].active && p->readers[i].reader_id == reader_id &&
            p->readers[i].next_offset == offset) {
            const int slot = (int)p->readers[i].slot;
            const size_t eff_total = (p->readers[i].pinned_total > 0u) ? p->readers[i].pinned_total : total_bytes;
            if (slot < 0 || slot >= ZIZHAN_CAM_FRAME_SLOTS || eff_total == 0u || offset >= eff_total) {
                zizhan_cam_pool_release_reader_idx(p, i);
                return 0u;
            }
            size_t avail = eff_total - offset;
            if (avail > max_bytes) {
                avail = max_bytes;
            }
            p->readers[i].next_offset = offset + avail;
            p->readers[i].pinned_at = now_ticks;
            if (offset + avail >= eff_total || (chunk_size > 0u && max_bytes < chunk_size)) {
                zizhan_cam_pool_release_reader_idx(p, i);
            }
            p->in_flight_copies[slot]++;
            if (out_slot) {
                *out_slot = slot;
            }
            return avail;
        }
    }
    return 0u;
}

static inline void zizhan_cam_pool_end_read(ZizhanCamFramePool *p, int slot)
{
    if (p && slot >= 0 && slot < ZIZHAN_CAM_FRAME_SLOTS && p->in_flight_copies[slot] > 0u) {
        p->in_flight_copies[slot]--;
    }
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_CAM_SAFETY_H */
