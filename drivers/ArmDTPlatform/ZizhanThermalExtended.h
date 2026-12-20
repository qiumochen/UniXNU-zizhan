/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* DAILY-02 (T-2, T-3, T-4, T-5): Extended zizhan SM8475 TSENS sensor coverage,
 * zero-blind-window boot readiness gate, and battery-coupled cap arbitration.
 *
 * Verified against configs/zizhan-thermal-sm8475.json (live zizhan Android FDT):
 *  - CPU cluster / L3 sensors added (T-3): tsens0[1..4] = cpuss-0..3 (alongside
 *    existing tsens0[5..13] = cpu-1-0..8 and tsens1[1..4] = cpu-0-0..3 -> 17 total).
 *  - SoC auxiliary hotspot domain added (T-3): tsens1[8] = video (Iris2 VPU),
 *    tsens1[9] = ddr, tsens1[10] = mdmss-0 (modem/WLAN adjacency), tsens1[14] = camera-0;
 *    clamps at >= 85.0 C (85000 mC) and releases below 80.0 C (80000 mC).
 *  - Early-boot readiness gate (T-4): requires only >= 3 EPSS domains ready
 *    (Silver/Gold/Prime), eliminating the 30 s rootvnode wait + 5000 ms sleep blind window.
 *
 * Kept in a standalone pure-C header so parallel branches editing ZizhanThermalService.h
 * merge cleanly without conflicts.
 *
 * Gate B merge 2-line hook point in drivers/ArmDTPlatform/ZizhanThermalService.h:
 *  1. Replace `observe(...)` in `build_sample()` with `observe_bounded(..., [](uint32_t us){ IODelay(us); })`
 *     and replace the `rootvnode` + `IOSleep(5000)` prelude in `worker()` with `zizhan_thermal_boot_ready(pong_thermal_domain_count())`.
 *  2. Include `ZizhanThermalExtended.h` and call `zizhan_thermal_ext_arbitrate(...)` before `publish()`.
 */
#ifndef ZIZHAN_THERMAL_EXTENDED_H
#define ZIZHAN_THERMAL_EXTENDED_H

#include <limits.h>
#include <stdint.h>
#include "ZizhanThermalPolicy.h"
#include "../PongPower/ZizhanBatteryPolicy.h"

#ifdef __cplusplus
extern "C" {
#endif

enum {
    ZizhanThermalCpuClusterSensors = 4u,   /* tsens0[1..4]: cpuss-0..3 */
    ZizhanThermalCpuExtSensors     = 17u,  /* 13 core sensors + 4 cpuss cluster sensors */
    ZizhanThermalAuxSensors        = 4u,   /* tsens1[8,9,10,14]: video, ddr, mdmss-0, camera-0 */
    ZizhanThermalAuxClampMc        = 85000,
    ZizhanThermalAuxReleaseMc      = 80000,
    ZizhanThermalMinEpssDomains    = 3u
};

/* T-4: Pure boot readiness gate — TSENS only maps /chosen MMIO and writes EPSS
 * PERF_STATE_DESIRED; it never reads the root filesystem and needs no rootvnode wait. */
static inline int zizhan_thermal_boot_ready(unsigned epss_domain_count)
{
    return epss_domain_count >= ZizhanThermalMinEpssDomains ? 1 : 0;
}

/* Extended CPU sensor index 0..16 -> (bank, index). */
static inline int zizhan_thermal_cpu_ext_sensor(unsigned n, unsigned *bank, unsigned *index)
{
    if (!bank || !index) {
        return 0;
    }
    if (n < ZizhanThermalCpuSensors) {
        return zizhan_thermal_cpu_sensor(n, bank, index);
    }
    unsigned c = n - ZizhanThermalCpuSensors;
    if (c < ZizhanThermalCpuClusterSensors) {
        *bank = 0u;
        *index = 1u + c; /* tsens0[1..4] = cpuss-0..3 */
        return 1;
    }
    return 0;
}

/* Auxiliary SoC hotspot sensor index 0..3 -> tsens1[8, 9, 10, 14]. */
static inline int zizhan_thermal_aux_sensor(unsigned n, unsigned *bank, unsigned *index)
{
    static const unsigned kAuxIndices[ZizhanThermalAuxSensors] = {8u, 9u, 10u, 14u};
    if (!bank || !index || n >= ZizhanThermalAuxSensors) {
        return 0;
    }
    *bank = 1u;
    *index = kAuxIndices[n];
    return 1;
}

static inline void zizhan_thermal_scan_cpu_ext(
    const ZizhanThermalSample *x,
    int32_t *max_mc,
    int *all_valid,
    int *any_valid)
{
    if (!max_mc || !all_valid || !any_valid) {
        return;
    }
    *max_mc = INT32_MIN;
    *all_valid = 1;
    *any_valid = 0;
    if (!x) {
        *all_valid = 0;
        return;
    }
    for (unsigned i = 0u; i < ZizhanThermalCpuExtSensors; ++i) {
        unsigned bank = 0u, index = 0u;
        if (!zizhan_thermal_cpu_ext_sensor(i, &bank, &index)) {
            *all_valid = 0;
            continue;
        }
        if (!x->bank_valid[bank] || !(x->valid_mask[bank] & (uint16_t)(1u << index))) {
            *all_valid = 0;
            continue;
        }
        if (x->temp_mc[bank][index] > *max_mc) {
            *max_mc = x->temp_mc[bank][index];
        }
        *any_valid = 1;
    }
}

static inline void zizhan_thermal_scan_aux(
    const ZizhanThermalSample *x,
    int32_t *max_mc,
    int *all_valid,
    int *any_valid)
{
    if (!max_mc || !all_valid || !any_valid) {
        return;
    }
    *max_mc = INT32_MIN;
    *all_valid = 1;
    *any_valid = 0;
    if (!x) {
        *all_valid = 0;
        return;
    }
    for (unsigned i = 0u; i < ZizhanThermalAuxSensors; ++i) {
        unsigned bank = 0u, index = 0u;
        if (!zizhan_thermal_aux_sensor(i, &bank, &index)) {
            *all_valid = 0;
            continue;
        }
        if (!x->bank_valid[bank] || !(x->valid_mask[bank] & (uint16_t)(1u << index))) {
            *all_valid = 0;
            continue;
        }
        if (x->temp_mc[bank][index] > *max_mc) {
            *max_mc = x->temp_mc[bank][index];
        }
        *any_valid = 1;
    }
}

typedef struct {
    ZizhanThermalState soc;
    uint8_t aux_cpu_level;
    uint8_t aux_gpu_level;
    uint8_t aux_fresh;
    ZizhanBatteryThermalState batt;
    uint8_t effective_cpu_level;
    uint8_t effective_gpu_level;
    uint8_t effective_chg_level;
} ZizhanThermalExtState;

static inline void zizhan_thermal_ext_init(ZizhanThermalExtState *st)
{
    if (!st) {
        return;
    }
    zizhan_thermal_init(&st->soc);
    st->aux_cpu_level = 0u;
    st->aux_gpu_level = 0u;
    st->aux_fresh = 0u;
    zizhan_batt_thermal_init(&st->batt);
    st->effective_cpu_level = 0u;
    st->effective_gpu_level = 0u;
    st->effective_chg_level = 0u;
}

/* Evaluates extended CPU (incl. cpuss-0..3), GPU, SoC Aux (VPU/DDR/WLAN/Cam),
 * and fresh-guarded battery snapshot in one deterministic pass. */
static inline int zizhan_thermal_ext_arbitrate(
    const ZizhanThermalConfig *soc_cfg,
    const ZizhanBatteryThermalConfig *batt_cfg,
    ZizhanThermalExtState *st,
    const ZizhanThermalSample *sample,
    const ZizhanBatteryTempSnapshot *batt_snap,
    uint64_t now_mono_sec)
{
    if (!soc_cfg || !batt_cfg || !st || !sample) {
        return ZizhanThermalInvalid;
    }
    /* Fold extended CPU sensors (13 cores + cpuss-0..3) into a synthetic copy's cpu-1-0 slot
     * via zizhan_thermal_scan_cpu_ext so a transient VALID==0 on any sensor never masks an
     * over-temperature peak on another sensor while keeping cpu_all==0 to block premature release. */
    ZizhanThermalSample merged = *sample;
    int32_t ext_max = INT32_MIN;
    int ext_all = 0, ext_any = 0;
    zizhan_thermal_scan_cpu_ext(sample, &ext_max, &ext_all, &ext_any);
    if (ext_all) {
        merged.valid_mask[0] |= (uint16_t)(1u << 5u);
        merged.temp_mc[0][5u] = ext_max;
    } else if (ext_any && ext_max >= soc_cfg->cpu_clamp_mc) {
        if (!merged.bank_valid[0]) {
            merged.valid_mask[0] = 0u;
        }
        merged.bank_valid[0] = 1u;
        merged.valid_mask[0] |= (uint16_t)(1u << 5u);
        merged.temp_mc[0][5u] = ext_max;
        merged.valid_mask[0] &= (uint16_t)~(1u << 6u);
    } else {
        merged.valid_mask[0] &= (uint16_t)~(1u << 5u);
    }

    int rc = zizhan_thermal_step(soc_cfg, &st->soc, &merged);
    if (rc == ZizhanThermalInvalid) {
        return ZizhanThermalInvalid;
    }

    int32_t aux_max = INT32_MIN;
    int aux_all = 0, aux_any = 0;
    zizhan_thermal_scan_aux(sample, &aux_max, &aux_all, &aux_any);
    const unsigned need = soc_cfg->release_samples ? soc_cfg->release_samples : 1u;
    if (aux_any && aux_max >= ZizhanThermalAuxClampMc) {
        int crit = ((int64_t)aux_max >= (int64_t)ZizhanThermalAuxClampMc + (int64_t)soc_cfg->critical_margin_mc);
        uint8_t step = soc_cfg->clamp_step ? soc_cfg->clamp_step : 4u;
        st->aux_cpu_level = zizhan_thermal_raise(st->aux_cpu_level, soc_cfg->cpu_max_level, step, crit);
        st->aux_gpu_level = zizhan_thermal_raise(st->aux_gpu_level, soc_cfg->gpu_max_level, step, crit);
        st->aux_fresh = 0u;
    } else if (rc == ZizhanThermalFresh && sample->bank_valid[1] && aux_all && aux_max < ZizhanThermalAuxReleaseMc &&
               (st->aux_cpu_level > 0u || st->aux_gpu_level > 0u)) {
        st->aux_fresh = (uint8_t)(st->aux_fresh + 1u);
        if (st->aux_fresh >= need) {
            if (st->aux_cpu_level > 0u) {
                --st->aux_cpu_level;
            }
            if (st->aux_gpu_level > 0u) {
                --st->aux_gpu_level;
            }
            st->aux_fresh = 0u;
        }
    } else {
        st->aux_fresh = 0u;
    }

    (void)zizhan_batt_thermal_step(batt_cfg, &st->batt, batt_snap, now_mono_sec);

    uint8_t cpu_lvl = st->soc.cpu_level;
    if (st->aux_cpu_level > cpu_lvl) {
        cpu_lvl = st->aux_cpu_level;
    }
    if (st->batt.cpu_floor_level > cpu_lvl) {
        cpu_lvl = st->batt.cpu_floor_level;
    }
    if (cpu_lvl > soc_cfg->cpu_max_level) {
        cpu_lvl = soc_cfg->cpu_max_level;
    }

    uint8_t gpu_lvl = st->soc.gpu_level;
    if (st->aux_gpu_level > gpu_lvl) {
        gpu_lvl = st->aux_gpu_level;
    }
    if (st->batt.gpu_floor_level > gpu_lvl) {
        gpu_lvl = st->batt.gpu_floor_level;
    }
    if (gpu_lvl > soc_cfg->gpu_max_level) {
        gpu_lvl = soc_cfg->gpu_max_level;
    }

    st->effective_cpu_level = cpu_lvl;
    st->effective_gpu_level = gpu_lvl;
    st->effective_chg_level = st->batt.chg_thermal_level;
    return rc;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_THERMAL_EXTENDED_H */
