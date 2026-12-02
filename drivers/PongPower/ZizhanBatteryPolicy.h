/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* DAILY-02: Zizhan SM8475 non-persistent battery charge-limiting & thermal safety policy.
 *
 * Pure C11/C++17 header with zero OS/IOKit header dependencies so host ASan/UBSan tests
 * (clang + Linux gcc:14) execute the exact production guardrails:
 *  - Hard-locks write safety boundaries: ONLY permits non-persistent ADSP RAM votes
 *    BC_BATTERY_STATUS_SET (0x31) prop=10 (BATT_CHG_CTRL_LIM, index 0..15) and
 *    prop=12 (BATT_CHG_CURRENT, 500000..3000000 uA), plus BC_USB_STATUS_SET (0x33)
 *    prop=5 (USB_INPUT_CURR_LIMIT, 500000..3000000 uA).
 *  - Hard-rejects ALL HARD NO-GO and unverified CONDITIONAL writes: BC_SET_SHIP_MODE (0x36),
 *    BC_BOARD_SET (0x51, including 0x25 input_suspend, 0xaf fg_seal_set, 0x05 vbus_disable,
 *    0x53 thermal_remove, 0x52/0x5c/0x5d fake_*, and unverified 0x27 night_charging),
 *    zero-current cutoffs, and raw uA values mistakenly sent to prop=10.
 *  - Provides lock-free seqlock battery temperature snapshots with a 45 s staleness / ADSP SSR
 *    expiration gate (T-5) and hysteresis thermal coupling (>= 41.0 C stepped charge limit,
 *    >= 43.0 C CPU/GPU EPSS floor caps, <= 39.0 C release; T-2).
 *
 * Gate B merge 2-line hook points for parallel-locked files:
 *  1. drivers/PongPower/PongAdsp.cpp (SSR fatal handler alongside dspState(0)):
 *     extern "C" void pong_battery_note_adsp_down(void);
 *     pong_battery_note_adsp_down(); // (PongBattery::dspState(0) already invalidates the slot too)
 *  2. drivers/ArmDTPlatform/ZizhanThermalService.h (inside worker() 1 Hz loop):
 *     #include "ZizhanThermalExtended.h"
 *     // Call pong_battery_thermal_snapshot(&bsnap), arbitrate via zizhan_thermal_arbitrate_battery(),
 *     // and forward target chg_thermal_level via pong_battery_set_thermal_level(chg_lvl).
 */
#ifndef ZIZHAN_BATTERY_POLICY_H
#define ZIZHAN_BATTERY_POLICY_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    ZIZHAN_BM_OWNER                = 32778u, /* 0x800a PMIC_RTR_ADSP_APPS battery_charger */
    ZIZHAN_BM_TYPE_REQUEST         = 1u,
    ZIZHAN_BM_OP_BATTERY_GET       = 0x30u,
    ZIZHAN_BM_OP_BATTERY_SET       = 0x31u,
    ZIZHAN_BM_OP_USB_GET           = 0x32u,
    ZIZHAN_BM_OP_USB_SET           = 0x33u,
    ZIZHAN_BM_OP_SHIP_MODE_FORBID  = 0x36u,  /* HARD NO-GO */
    ZIZHAN_BM_OP_BOARD_GET         = 0x50u,
    ZIZHAN_BM_OP_BOARD_SET_FORBID  = 0x51u,  /* HARD NO-GO / CONDITIONAL (disabled by default) */
    ZIZHAN_BM_REQ_BYTES            = 24u
};

enum {
    ZIZHAN_BM_PROP_CHG_CTRL_LIM    = 10u,    /* 0..15 stepped thermal index ONLY (never uA!) */
    ZIZHAN_BM_PROP_CHG_CURRENT     = 12u,    /* 500000..3000000 uA FCC vote */
    ZIZHAN_BM_USB_PROP_ICL         = 5u      /* 500000..3000000 uA USB input limit */
};

enum {
    ZIZHAN_BATT_THERM_MAX_LEVEL    = 15u,
    ZIZHAN_BATT_MIN_CURRENT_MA     = 500u,
    ZIZHAN_BATT_MAX_CURRENT_MA     = 3000u,
    ZIZHAN_BATT_MIN_CURRENT_UA     = 500000u,
    ZIZHAN_BATT_MAX_CURRENT_UA     = 3000000u,
    ZIZHAN_BATT_ACTIVE_POLL_MS     = 15000u,
    ZIZHAN_BATT_DEFAULT_POLL_MS    = 60000u,
    ZIZHAN_BATT_MAX_AGE_SEC        = 45u
};

enum {
    ZIZHAN_BATT_WRITE_OK                = 0,
    ZIZHAN_BATT_WRITE_ERR_FORBID_SHIP   = -1,
    ZIZHAN_BATT_WRITE_ERR_FORBID_BOARD  = -2,
    ZIZHAN_BATT_WRITE_ERR_BAD_OPCODE    = -3,
    ZIZHAN_BATT_WRITE_ERR_BAD_PROP      = -4,
    ZIZHAN_BATT_WRITE_ERR_BAD_RANGE     = -5,
    ZIZHAN_BATT_WRITE_ERR_NULL          = -6
};

/* Validates every outgoing charger/battery GLINK write request against DAILY-01 safety rules. */
static inline int zizhan_batt_write_guard(uint32_t opcode, uint32_t prop_id, int32_t value)
{
    if (opcode == ZIZHAN_BM_OP_SHIP_MODE_FORBID) {
        return ZIZHAN_BATT_WRITE_ERR_FORBID_SHIP;
    }
    if (opcode == ZIZHAN_BM_OP_BOARD_SET_FORBID) {
        return ZIZHAN_BATT_WRITE_ERR_FORBID_BOARD;
    }
    if (opcode == ZIZHAN_BM_OP_BATTERY_SET) {
        if (prop_id == ZIZHAN_BM_PROP_CHG_CTRL_LIM) {
            if (value < 0 || value > (int32_t)ZIZHAN_BATT_THERM_MAX_LEVEL) {
                return ZIZHAN_BATT_WRITE_ERR_BAD_RANGE;
            }
            return ZIZHAN_BATT_WRITE_OK;
        }
        if (prop_id == ZIZHAN_BM_PROP_CHG_CURRENT) {
            if (value < (int32_t)ZIZHAN_BATT_MIN_CURRENT_UA || value > (int32_t)ZIZHAN_BATT_MAX_CURRENT_UA) {
                return ZIZHAN_BATT_WRITE_ERR_BAD_RANGE;
            }
            return ZIZHAN_BATT_WRITE_OK;
        }
        return ZIZHAN_BATT_WRITE_ERR_BAD_PROP;
    }
    if (opcode == ZIZHAN_BM_OP_USB_SET) {
        if (prop_id != ZIZHAN_BM_USB_PROP_ICL) {
            return ZIZHAN_BATT_WRITE_ERR_BAD_PROP;
        }
        if (value < (int32_t)ZIZHAN_BATT_MIN_CURRENT_UA || value > (int32_t)ZIZHAN_BATT_MAX_CURRENT_UA) {
            return ZIZHAN_BATT_WRITE_ERR_BAD_RANGE;
        }
        return ZIZHAN_BATT_WRITE_OK;
    }
    return ZIZHAN_BATT_WRITE_ERR_BAD_OPCODE;
}

static inline void zizhan_batt_put_le32(uint8_t *dst, uint32_t val)
{
    dst[0] = (uint8_t)val;
    dst[1] = (uint8_t)(val >> 8);
    dst[2] = (uint8_t)(val >> 16);
    dst[3] = (uint8_t)(val >> 24);
}

static inline int zizhan_batt_encode_set_request(
    uint32_t opcode,
    uint32_t prop_id,
    int32_t value,
    uint8_t out[ZIZHAN_BM_REQ_BYTES])
{
    if (!out) {
        return ZIZHAN_BATT_WRITE_ERR_NULL;
    }
    int guard = zizhan_batt_write_guard(opcode, prop_id, value);
    if (guard != ZIZHAN_BATT_WRITE_OK) {
        return guard;
    }
    zizhan_batt_put_le32(out + 0u, ZIZHAN_BM_OWNER);
    zizhan_batt_put_le32(out + 4u, ZIZHAN_BM_TYPE_REQUEST);
    zizhan_batt_put_le32(out + 8u, opcode);
    zizhan_batt_put_le32(out + 12u, 0u); /* battery_id = 0 */
    zizhan_batt_put_le32(out + 16u, prop_id);
    zizhan_batt_put_le32(out + 20u, (uint32_t)value);
    return (int)ZIZHAN_BM_REQ_BYTES;
}

static inline uint32_t zizhan_batt_clamp_current_ma_to_ua(uint32_t ma)
{
    if (ma == 0u) {
        return 0u;
    }
    if (ma < ZIZHAN_BATT_MIN_CURRENT_MA) {
        ma = ZIZHAN_BATT_MIN_CURRENT_MA;
    } else if (ma > ZIZHAN_BATT_MAX_CURRENT_MA) {
        ma = ZIZHAN_BATT_MAX_CURRENT_MA;
    }
    return ma * 1000u;
}

static inline uint32_t zizhan_batt_encode_thermal_level_req(uint8_t level, uint8_t out[ZIZHAN_BM_REQ_BYTES])
{
    int rc = zizhan_batt_encode_set_request(
        ZIZHAN_BM_OP_BATTERY_SET, ZIZHAN_BM_PROP_CHG_CTRL_LIM, (int32_t)level, out);
    return rc > 0 ? (uint32_t)rc : 0u;
}

static inline uint32_t zizhan_batt_encode_fcc_limit_req(uint32_t chg_ma, uint8_t out[ZIZHAN_BM_REQ_BYTES])
{
    uint32_t ua = zizhan_batt_clamp_current_ma_to_ua(chg_ma);
    if (ua == 0u) {
        return 0u;
    }
    int rc = zizhan_batt_encode_set_request(
        ZIZHAN_BM_OP_BATTERY_SET, ZIZHAN_BM_PROP_CHG_CURRENT, (int32_t)ua, out);
    return rc > 0 ? (uint32_t)rc : 0u;
}

static inline uint32_t zizhan_batt_poll_interval_ms(uint32_t configured_ms, int usb_online, int system_awake)
{
    uint32_t base = configured_ms;
    if (base < 5000u || base > ZIZHAN_BATT_DEFAULT_POLL_MS) {
        base = ZIZHAN_BATT_DEFAULT_POLL_MS;
    }
    if (usb_online != 0 && system_awake != 0 && base > ZIZHAN_BATT_ACTIVE_POLL_MS) {
        return ZIZHAN_BATT_ACTIVE_POLL_MS;
    }
    return base;
}

/* Lock-free atomic snapshot exported from PongBattery to ZizhanThermalService. */
typedef struct {
    int32_t temp_deci_c;
    uint64_t mono_sec;
    uint8_t usb_online;
    uint8_t charging;
    uint8_t adsp_ready;
    uint8_t valid;
} ZizhanBatteryTempSnapshot;

typedef struct {
    uint32_t seq;
    uint32_t adsp_ready;
    int32_t temp_deci_c;
    uint64_t mono_sec;
    uint8_t usb_online;
    uint8_t charging;
    uint8_t valid;
} ZizhanBatteryTempSlot;

/* Single-writer publish: MUST be called only on AppleSmartBattery's serialized IOWorkLoop. */
static inline void zizhan_batt_temp_publish(
    ZizhanBatteryTempSlot *slot,
    int32_t temp_deci_c,
    uint64_t mono_sec,
    int usb_online,
    int charging,
    int temp_valid)
{
    if (!slot) {
        return;
    }
    uint32_t s = __atomic_load_n(&slot->seq, __ATOMIC_RELAXED);
    uint32_t odd = (s & ~1u) + 1u;
    __atomic_store_n(&slot->seq, odd, __ATOMIC_RELAXED);
    __atomic_thread_fence(__ATOMIC_RELEASE);
    __atomic_store_n(&slot->temp_deci_c, temp_deci_c, __ATOMIC_RELAXED);
    __atomic_store_n(&slot->mono_sec, mono_sec, __ATOMIC_RELAXED);
    __atomic_store_n(&slot->usb_online, usb_online ? 1u : 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&slot->charging, charging ? 1u : 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&slot->valid, temp_valid ? 1u : 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&slot->seq, odd + 1u, __ATOMIC_RELEASE);
    __atomic_store_n(&slot->adsp_ready, 1u, __ATOMIC_RELEASE);
}

/* Async SSR / channel-down invalidation: safe from any interrupt or DSP callback thread
 * because it writes only the independent atomic adsp_ready flag and never touches seq. */
static inline void zizhan_batt_temp_mark_adsp_down(ZizhanBatteryTempSlot *slot)
{
    if (!slot) {
        return;
    }
    __atomic_store_n(&slot->adsp_ready, 0u, __ATOMIC_RELEASE);
}

static inline int zizhan_batt_temp_read(const ZizhanBatteryTempSlot *slot, ZizhanBatteryTempSnapshot *out)
{
    if (!slot || !out) {
        return 0;
    }
    for (unsigned attempt = 0u; attempt < 16u; ++attempt) {
        uint32_t s1 = __atomic_load_n(&slot->seq, __ATOMIC_ACQUIRE);
        if ((s1 & 1u) != 0u) {
            continue;
        }
        uint32_t ready1 = __atomic_load_n(&slot->adsp_ready, __ATOMIC_ACQUIRE);
        ZizhanBatteryTempSnapshot snap;
        snap.temp_deci_c = __atomic_load_n(&slot->temp_deci_c, __ATOMIC_RELAXED);
        snap.mono_sec = __atomic_load_n(&slot->mono_sec, __ATOMIC_RELAXED);
        snap.usb_online = __atomic_load_n(&slot->usb_online, __ATOMIC_RELAXED);
        snap.charging = __atomic_load_n(&slot->charging, __ATOMIC_RELAXED);
        uint8_t raw_valid = __atomic_load_n(&slot->valid, __ATOMIC_RELAXED);
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        uint32_t s2 = __atomic_load_n(&slot->seq, __ATOMIC_ACQUIRE);
        if (s1 == s2) {
            uint32_t ready2 = __atomic_load_n(&slot->adsp_ready, __ATOMIC_ACQUIRE);
            uint8_t ready = (ready1 != 0u && ready2 != 0u) ? 1u : 0u;
            snap.adsp_ready = ready;
            snap.valid = ready ? raw_valid : 0u;
            *out = snap;
            return 1;
        }
    }
    return 0;
}

/* Battery thermal state machine (T-2 & T-5). */
enum {
    ZIZHAN_BATT_THERM_PASS = 0,
    ZIZHAN_BATT_THERM_SKIP = 1
};

typedef struct {
    uint64_t max_age_sec;
    int32_t chg_warm_deci_c;      /* 410 = 41.0 C: start stepped prop=10 charge thermal limit */
    int32_t soc_couple_deci_c;    /* 430 = 43.0 C: also raise CPU/GPU EPSS floor caps */
    int32_t critical_deci_c;      /* 450 = 45.0 C: max prop=10 level 15 + stronger EPSS caps */
    int32_t release_deci_c;       /* 390 = 39.0 C: hysteresis release threshold */
    uint8_t release_samples;
    uint8_t chg_step;
    uint8_t couple_cpu_level;
    uint8_t couple_gpu_level;
    uint8_t critical_cpu_level;
    uint8_t critical_gpu_level;
} ZizhanBatteryThermalConfig;

typedef struct {
    uint8_t chg_thermal_level;    /* 0..15 for BC_BATTERY_STATUS_SET prop=10 */
    uint8_t cpu_floor_level;      /* 0..20 logical CPU cap floor */
    uint8_t gpu_floor_level;      /* 0..12 logical GPU cap floor */
    uint8_t cool_streak;
    uint8_t status;               /* ZIZHAN_BATT_THERM_PASS or ZIZHAN_BATT_THERM_SKIP */
} ZizhanBatteryThermalState;

static inline ZizhanBatteryThermalConfig zizhan_batt_thermal_default_config(void)
{
    ZizhanBatteryThermalConfig c;
    c.max_age_sec = ZIZHAN_BATT_MAX_AGE_SEC;
    c.chg_warm_deci_c = 410;
    c.soc_couple_deci_c = 430;
    c.critical_deci_c = 450;
    c.release_deci_c = 390;
    c.release_samples = 2u;
    c.chg_step = 3u;
    c.couple_cpu_level = 6u;
    c.couple_gpu_level = 4u;
    c.critical_cpu_level = 12u;
    c.critical_gpu_level = 8u;
    return c;
}

static inline void zizhan_batt_thermal_init(ZizhanBatteryThermalState *st)
{
    if (!st) {
        return;
    }
    st->chg_thermal_level = 0u;
    st->cpu_floor_level = 0u;
    st->gpu_floor_level = 0u;
    st->cool_streak = 0u;
    st->status = ZIZHAN_BATT_THERM_SKIP;
}

static inline int zizhan_batt_thermal_step(
    const ZizhanBatteryThermalConfig *cfg,
    ZizhanBatteryThermalState *st,
    const ZizhanBatteryTempSnapshot *snap,
    uint64_t now_mono_sec)
{
    if (!cfg || !st) {
        return ZIZHAN_BATT_THERM_SKIP;
    }
    if (!snap || !snap->valid || !snap->adsp_ready ||
        snap->temp_deci_c < -400 || snap->temp_deci_c > 900 ||
        now_mono_sec < snap->mono_sec ||
        (now_mono_sec - snap->mono_sec) > cfg->max_age_sec) {
        /* T-5: Stale snapshot (> 45 s) or ADSP SSR drops soft battery votes cleanly
         * instead of locking stale 43 C caps forever or trusting stale 30 C readings. */
        st->chg_thermal_level = 0u;
        st->cpu_floor_level = 0u;
        st->gpu_floor_level = 0u;
        st->cool_streak = 0u;
        st->status = ZIZHAN_BATT_THERM_SKIP;
        return ZIZHAN_BATT_THERM_SKIP;
    }

    st->status = ZIZHAN_BATT_THERM_PASS;
    const int32_t t = snap->temp_deci_c;
    const unsigned need = cfg->release_samples ? cfg->release_samples : 1u;

    if (!snap->usb_online) {
        st->chg_thermal_level = 0u;
    } else if (t >= cfg->critical_deci_c) {
        st->chg_thermal_level = ZIZHAN_BATT_THERM_MAX_LEVEL;
    } else if (t >= cfg->chg_warm_deci_c) {
        unsigned step = cfg->chg_step ? cfg->chg_step : 1u;
        unsigned cap = (t >= cfg->soc_couple_deci_c) ? 12u : 9u;
        unsigned next = (unsigned)st->chg_thermal_level + step;
        if (next > cap) {
            next = cap;
        }
        if (next > ZIZHAN_BATT_THERM_MAX_LEVEL) {
            next = ZIZHAN_BATT_THERM_MAX_LEVEL;
        }
        if (next > st->chg_thermal_level) {
            st->chg_thermal_level = (uint8_t)next;
        }
    }

    if (t >= cfg->critical_deci_c) {
        st->cpu_floor_level = cfg->critical_cpu_level;
        st->gpu_floor_level = cfg->critical_gpu_level;
        st->cool_streak = 0u;
    } else if (t >= cfg->soc_couple_deci_c) {
        if (st->cpu_floor_level < cfg->couple_cpu_level) {
            st->cpu_floor_level = cfg->couple_cpu_level;
        }
        if (st->gpu_floor_level < cfg->couple_gpu_level) {
            st->gpu_floor_level = cfg->couple_gpu_level;
        }
        st->cool_streak = 0u;
    } else if (t >= cfg->chg_warm_deci_c) {
        st->cool_streak = 0u;
    } else if (t <= cfg->release_deci_c) {
        if (st->chg_thermal_level > 0u || st->cpu_floor_level > 0u || st->gpu_floor_level > 0u) {
            st->cool_streak = (uint8_t)(st->cool_streak + 1u);
            if (st->cool_streak >= need) {
                st->cool_streak = 0u;
                unsigned step = cfg->chg_step ? cfg->chg_step : 1u;
                st->chg_thermal_level = (st->chg_thermal_level > step)
                                        ? (uint8_t)(st->chg_thermal_level - step)
                                        : 0u;
                st->cpu_floor_level = 0u;
                st->gpu_floor_level = 0u;
            }
        } else {
            st->cool_streak = 0u;
        }
    } else {
        st->cool_streak = 0u;
    }
    return ZIZHAN_BATT_THERM_PASS;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_BATTERY_POLICY_H */
