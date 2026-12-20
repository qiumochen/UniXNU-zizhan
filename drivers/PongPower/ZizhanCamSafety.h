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
#include "ZizhanCci.h"
#include "ZizhanPm8008.h"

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

/* ============================================================================
 * UAT-28: Three-camera (1x IMX766 / 0.6x OV13B10 / Front IMX596) power-rail,
 * CCI bus-lock, and reverse-rollback transaction coordinator (pure C, zero OS).
 * Guarantees on every failure or mid-switch abort:
 *  - Every PM8008 LDO rail refcount returns to 0 (strict reverse power-down)
 *  - CCI bus lock is released and CCI clocks/FIFO are cleaned up
 *  - busy flag and active_sensor return to 0 so the next open succeeds 100%
 * ============================================================================ */
enum {
    ZIZHAN_CAM_SENSOR_NONE     = 0,
    ZIZHAN_CAM_SENSOR_MAIN_1X  = 1, /* IMX766: PM8008 LDO5(1800) + LDO3(3104) + LDO4(3104), CCI0 m0 0x1a */
    ZIZHAN_CAM_SENSOR_FRONT    = 2, /* IMX596: PM8008 LDO5(1800) + LDO2(1152), CCI0 m1 0x10 */
    ZIZHAN_CAM_SENSOR_ULTRA_06 = 4  /* OV13B10: PM8008 LDO5(1800), CCI0 m1 0x36 */
};

enum {
    ZIZHAN_CAM_SW_OK = 0,
    ZIZHAN_CAM_SW_INVALID_SENSOR = -1,
    ZIZHAN_CAM_SW_BAD_ARG = -2,
    ZIZHAN_CAM_SW_ABORTED = -3,
    ZIZHAN_CAM_SW_PMIC_FAIL = -4,
    ZIZHAN_CAM_SW_CLK_FAIL = -5,
    ZIZHAN_CAM_SW_CCI_FAIL = -6,
    ZIZHAN_CAM_SW_ID_MISMATCH = -7
};

typedef struct {
    const ZizhanPm8008Ops *pm;
    const ZizhanCamCcOps  *cc;
    const ZizhanCciOps    *cci;
    void *abort_ctx;
    int (*should_abort)(void *abort_ctx, unsigned step);
} ZizhanCamSwitchOps;

typedef struct {
    int active_sensor;
    int busy;
    int cci_bus_locked;
    int cci_clocks_on;
    int streaming;
    unsigned active_master;
    uint8_t active_addr7;
    uint32_t pm_rail_refcnt[8]; /* index 1..7 -> PM8008 LDO1..LDO7 refcount */
    ZizhanPm8008Rail active_rails[4];
    unsigned active_rail_count;
    int last_error;
} ZizhanCamSwitchCtrl;

static inline void zizhan_cam_switch_init(ZizhanCamSwitchCtrl *ctrl)
{
    if (!ctrl) {
        return;
    }
    memset(ctrl, 0, sizeof(*ctrl));
}

static inline int zizhan_cam_switch_sensor_valid(int sensor_pos)
{
    return (sensor_pos == ZIZHAN_CAM_SENSOR_MAIN_1X ||
            sensor_pos == ZIZHAN_CAM_SENSOR_FRONT ||
            sensor_pos == ZIZHAN_CAM_SENSOR_ULTRA_06) ? 1 : 0;
}

static inline uint32_t zizhan_cam_switch_total_rail_refs(const ZizhanCamSwitchCtrl *ctrl)
{
    if (!ctrl) {
        return 0u;
    }
    uint32_t sum = 0u;
    for (unsigned i = 1u; i <= 7u; ++i) {
        sum += ctrl->pm_rail_refcnt[i];
    }
    return sum;
}

static inline unsigned zizhan_cam_switch_rails_for_sensor(int sensor_pos, ZizhanPm8008Rail out[4])
{
    if (!out) {
        return 0u;
    }
    if (sensor_pos == ZIZHAN_CAM_SENSOR_MAIN_1X) {
        out[0].ldo = 5u; out[0].mv = 1800u;
        out[1].ldo = 3u; out[1].mv = 3104u;
        out[2].ldo = 4u; out[2].mv = 3104u;
        return 3u;
    }
    if (sensor_pos == ZIZHAN_CAM_SENSOR_FRONT) {
        out[0].ldo = 5u; out[0].mv = 1800u;
        out[1].ldo = 2u; out[1].mv = 1152u;
        return 2u;
    }
    if (sensor_pos == ZIZHAN_CAM_SENSOR_ULTRA_06) {
        out[0].ldo = 5u; out[0].mv = 1800u;
        return 1u;
    }
    return 0u;
}

/* Reverse teardown of active sensor: sensor stream off -> CCI recover & unlock -> CCI clocks off
 * -> PM8008 LDO rails off in reverse order (decrementing refcounts to 0) -> busy/active cleared. */
static inline int zizhan_cam_switch_close(ZizhanCamSwitchCtrl *ctrl, const ZizhanCamSwitchOps *ops)
{
    if (!ctrl) {
        return ZIZHAN_CAM_SW_BAD_ARG;
    }
    int first_err = ZIZHAN_CAM_SW_OK;
    if (ctrl->streaming && ops && ops->cci) {
        int rc = zizhan_cci_write16_u8_m(ops->cci, ctrl->active_master, ctrl->active_addr7, 0x0100u, 0x00u);
        if (rc != ZizhanCciOk) {
            (void)zizhan_cci_recover_m(ops->cci, ctrl->active_master);
            if (first_err == ZIZHAN_CAM_SW_OK) {
                first_err = ZIZHAN_CAM_SW_CCI_FAIL;
            }
        }
        ctrl->streaming = 0;
    }
    if (ctrl->cci_bus_locked) {
        if (ops && ops->cci) {
            (void)zizhan_cci_drain_rx_m(ops->cci, ctrl->active_master);
        }
        ctrl->cci_bus_locked = 0;
    }
    if (ctrl->cci_clocks_on) {
        if (ops && ops->cc) {
            if (zizhan_cci_clocks_off_for(ops->cc, 0x13144u) != ZizhanCciOk && first_err == ZIZHAN_CAM_SW_OK) {
                first_err = ZIZHAN_CAM_SW_CLK_FAIL;
            }
        }
        ctrl->cci_clocks_on = 0;
    }
    if (ctrl->active_rail_count > 0u) {
        if (ops && ops->pm) {
            if (zizhan_pm8008_rails_off(ops->pm, ctrl->active_rails, ctrl->active_rail_count) != ZizhanPm8008Ok &&
                first_err == ZIZHAN_CAM_SW_OK) {
                first_err = ZIZHAN_CAM_SW_PMIC_FAIL;
            }
        }
        for (unsigned i = ctrl->active_rail_count; i-- > 0u;) {
            const unsigned ldo = ctrl->active_rails[i].ldo;
            if (ldo >= 1u && ldo <= 7u && ctrl->pm_rail_refcnt[ldo] > 0u) {
                ctrl->pm_rail_refcnt[ldo]--;
            }
        }
        ctrl->active_rail_count = 0u;
    }
    ctrl->active_sensor = ZIZHAN_CAM_SENSOR_NONE;
    ctrl->active_master = 0u;
    ctrl->active_addr7 = 0u;
    ctrl->busy = 0;
    ctrl->last_error = first_err;
    return first_err;
}

/* Open or switch to target sensor (1=IMX766 1x, 2=IMX596 front, 4=OV13B10 0.6x) with deterministic
 * reverse rollback on every PMIC/clock/CCI/ID/stream failure or mid-switch abort. */
static inline int zizhan_cam_switch_to(ZizhanCamSwitchCtrl *ctrl, const ZizhanCamSwitchOps *ops, int sensor_pos)
{
    if (!ctrl || !ops || !ops->pm || !ops->cc || !ops->cci) {
        return ZIZHAN_CAM_SW_BAD_ARG;
    }
    if (!zizhan_cam_switch_sensor_valid(sensor_pos)) {
        ctrl->last_error = ZIZHAN_CAM_SW_INVALID_SENSOR;
        return ZIZHAN_CAM_SW_INVALID_SENSOR;
    }

    ctrl->busy = 1;
    if (ctrl->active_sensor != ZIZHAN_CAM_SENSOR_NONE) {
        (void)zizhan_cam_switch_close(ctrl, ops);
        ctrl->busy = 1;
    }

    if (ops->should_abort && ops->should_abort(ops->abort_ctx, 0u)) {
        (void)zizhan_cam_switch_close(ctrl, ops);
        ctrl->last_error = ZIZHAN_CAM_SW_ABORTED;
        return ZIZHAN_CAM_SW_ABORTED;
    }

    /* Step 1: Power up PM8008 LDO rails (zizhan_pm8008_rails_on rolls back internally on partial failure) */
    ZizhanPm8008Rail rails[4];
    const unsigned nrails = zizhan_cam_switch_rails_for_sensor(sensor_pos, rails);
    unsigned done_rails = 0u;
    if (zizhan_pm8008_rails_on(ops->pm, rails, nrails, &done_rails) != ZizhanPm8008Ok) {
        ctrl->busy = 0;
        ctrl->last_error = ZIZHAN_CAM_SW_PMIC_FAIL;
        return ZIZHAN_CAM_SW_PMIC_FAIL;
    }
    for (unsigned i = 0u; i < nrails; ++i) {
        ctrl->active_rails[i] = rails[i];
        if (rails[i].ldo >= 1u && rails[i].ldo <= 7u) {
            ctrl->pm_rail_refcnt[rails[i].ldo]++;
        }
    }
    ctrl->active_rail_count = nrails;

    if (ops->should_abort && ops->should_abort(ops->abort_ctx, 1u)) {
        (void)zizhan_cam_switch_close(ctrl, ops);
        ctrl->last_error = ZIZHAN_CAM_SW_ABORTED;
        return ZIZHAN_CAM_SW_ABORTED;
    }

    /* Step 2: Enable CCI0 clocks (0x1312c / 0x13144) */
    if (zizhan_cci_clocks_on_for(ops->cc, 0x1312cu, 0x13144u) != ZizhanCciOk) {
        (void)zizhan_cam_switch_close(ctrl, ops);
        ctrl->last_error = ZIZHAN_CAM_SW_CLK_FAIL;
        return ZIZHAN_CAM_SW_CLK_FAIL;
    }
    ctrl->cci_clocks_on = 1;

    if (ops->should_abort && ops->should_abort(ops->abort_ctx, 2u)) {
        (void)zizhan_cam_switch_close(ctrl, ops);
        ctrl->last_error = ZIZHAN_CAM_SW_ABORTED;
        return ZIZHAN_CAM_SW_ABORTED;
    }

    /* Step 3: Lock CCI master, reset/init timings, probe chip ID, write init + stream-on */
    const unsigned master = (sensor_pos == ZIZHAN_CAM_SENSOR_MAIN_1X) ? 0u : 1u;
    const uint8_t addr7 = (sensor_pos == ZIZHAN_CAM_SENSOR_MAIN_1X) ? 0x1au
                         : ((sensor_pos == ZIZHAN_CAM_SENSOR_FRONT) ? 0x10u : 0x36u);
    const uint16_t id_reg = (sensor_pos == ZIZHAN_CAM_SENSOR_ULTRA_06) ? 0x300au : 0x0016u;
    const unsigned id_len = (sensor_pos == ZIZHAN_CAM_SENSOR_ULTRA_06) ? 3u : 2u;

    ctrl->active_master = master;
    ctrl->active_addr7 = addr7;
    ctrl->cci_bus_locked = 1;

    if (zizhan_cci_reset_init_m(ops->cci, master) != ZizhanCciOk) {
        (void)zizhan_cci_recover_m(ops->cci, master);
        (void)zizhan_cam_switch_close(ctrl, ops);
        ctrl->last_error = ZIZHAN_CAM_SW_CCI_FAIL;
        return ZIZHAN_CAM_SW_CCI_FAIL;
    }

    if (ops->should_abort && ops->should_abort(ops->abort_ctx, 3u)) {
        (void)zizhan_cam_switch_close(ctrl, ops);
        ctrl->last_error = ZIZHAN_CAM_SW_ABORTED;
        return ZIZHAN_CAM_SW_ABORTED;
    }

    uint8_t id[4] = {0u, 0u, 0u, 0u};
    if (zizhan_cci_read16_m(ops->cci, master, addr7, id_reg, id, id_len) != ZizhanCciOk) {
        (void)zizhan_cci_recover_m(ops->cci, master);
        (void)zizhan_cam_switch_close(ctrl, ops);
        ctrl->last_error = ZIZHAN_CAM_SW_CCI_FAIL;
        return ZIZHAN_CAM_SW_CCI_FAIL;
    }
    int id_ok = 0;
    if (sensor_pos == ZIZHAN_CAM_SENSOR_MAIN_1X && id[0] == 0x07u && id[1] == 0x66u) {
        id_ok = 1;
    } else if (sensor_pos == ZIZHAN_CAM_SENSOR_FRONT && id[0] == 0x05u && id[1] == 0x96u) {
        id_ok = 1;
    } else if (sensor_pos == ZIZHAN_CAM_SENSOR_ULTRA_06 && id[1] == 0x0du && id[2] == 0x42u) {
        id_ok = 1;
    }
    if (!id_ok) {
        (void)zizhan_cci_recover_m(ops->cci, master);
        (void)zizhan_cam_switch_close(ctrl, ops);
        ctrl->last_error = ZIZHAN_CAM_SW_ID_MISMATCH;
        return ZIZHAN_CAM_SW_ID_MISMATCH;
    }

    if (ops->should_abort && ops->should_abort(ops->abort_ctx, 4u)) {
        (void)zizhan_cam_switch_close(ctrl, ops);
        ctrl->last_error = ZIZHAN_CAM_SW_ABORTED;
        return ZIZHAN_CAM_SW_ABORTED;
    }

    static const ZizhanCciReg8 kStartSeq[2] = { {0x0103u, 0x01u}, {0x0100u, 0x01u} };
    unsigned written = 0u;
    if (zizhan_cci_write16_table_m(ops->cci, master, addr7, kStartSeq, 2u, &written) != ZizhanCciOk) {
        (void)zizhan_cci_recover_m(ops->cci, master);
        (void)zizhan_cam_switch_close(ctrl, ops);
        ctrl->last_error = ZIZHAN_CAM_SW_CCI_FAIL;
        return ZIZHAN_CAM_SW_CCI_FAIL;
    }

    ctrl->streaming = 1;
    ctrl->active_sensor = sensor_pos;
    ctrl->cci_bus_locked = 0; /* init transaction complete; bus lock released */
    ctrl->busy = 0;
    ctrl->last_error = ZIZHAN_CAM_SW_OK;
    return ZIZHAN_CAM_SW_OK;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_CAM_SAFETY_H */
