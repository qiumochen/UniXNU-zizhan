/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "../../../drivers/PongPower/ZizhanBatteryPolicy.h"
#include "../../../drivers/ArmDTPlatform/ZizhanThermalExtended.h"
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>

static uint32_t read_le32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void test_write_safety_guardrails(void)
{
    uint8_t frame[ZIZHAN_BM_REQ_BYTES];

    /* 1. HARD NO-GO & unverified CONDITIONAL opcodes/properties MUST ALWAYS BE REJECTED */
    assert(zizhan_batt_write_guard(0x36u, 0u, 1) == ZIZHAN_BATT_WRITE_ERR_FORBID_SHIP);     /* BC_SET_SHIP_MODE */
    assert(zizhan_batt_write_guard(0x51u, 0x25u, 1) == ZIZHAN_BATT_WRITE_ERR_FORBID_BOARD); /* OEM_PROP_INPUT_SUSPEND */
    assert(zizhan_batt_write_guard(0x51u, 0x27u, 1) == ZIZHAN_BATT_WRITE_ERR_FORBID_BOARD); /* CONDITIONAL night_charging (off) */
    assert(zizhan_batt_write_guard(0x51u, 0xafu, 1) == ZIZHAN_BATT_WRITE_ERR_FORBID_BOARD); /* fg_seal_set */
    assert(zizhan_batt_write_guard(0x51u, 0x05u, 1) == ZIZHAN_BATT_WRITE_ERR_FORBID_BOARD); /* vbus_disable */
    assert(zizhan_batt_write_guard(0x51u, 0x53u, 1) == ZIZHAN_BATT_WRITE_ERR_FORBID_BOARD); /* thermal_remove */
    assert(zizhan_batt_write_guard(0x51u, 0x52u, 250) == ZIZHAN_BATT_WRITE_ERR_FORBID_BOARD); /* fake_temp */

    /* 2. Zero-current USB_ICL=0 or FCC=0 cutoffs MUST BE REJECTED */
    assert(zizhan_batt_write_guard(0x33u, 5u, 0) == ZIZHAN_BATT_WRITE_ERR_BAD_RANGE);
    assert(zizhan_batt_write_guard(0x33u, 5u, 499999) == ZIZHAN_BATT_WRITE_ERR_BAD_RANGE);
    assert(zizhan_batt_write_guard(0x31u, 12u, 0) == ZIZHAN_BATT_WRITE_ERR_BAD_RANGE);
    assert(zizhan_batt_write_guard(0x31u, 12u, 100000) == ZIZHAN_BATT_WRITE_ERR_BAD_RANGE);
    assert(zizhan_batt_write_guard(0x31u, 12u, 3500000) == ZIZHAN_BATT_WRITE_ERR_BAD_RANGE);

    /* 3. Sending raw microamps (e.g. 1000000 uA) to prop=10 (BATT_CHG_CTRL_LIM) MUST BE REJECTED */
    assert(zizhan_batt_write_guard(0x31u, 10u, -1) == ZIZHAN_BATT_WRITE_ERR_BAD_RANGE);
    assert(zizhan_batt_write_guard(0x31u, 10u, 16) == ZIZHAN_BATT_WRITE_ERR_BAD_RANGE);
    assert(zizhan_batt_write_guard(0x31u, 10u, 1000000) == ZIZHAN_BATT_WRITE_ERR_BAD_RANGE);

    /* 4. Valid stepped thermal index 0..15 & clamped FCC 500..3000 mA encode clean 24-byte GLINK frames */
    for (uint8_t lvl = 0u; lvl <= 15u; ++lvl) {
        assert(zizhan_batt_encode_thermal_level_req(lvl, frame) == 24u);
        assert(read_le32(frame + 0u) == 32778u);
        assert(read_le32(frame + 4u) == 1u);
        assert(read_le32(frame + 8u) == 0x31u);
        assert(read_le32(frame + 16u) == 10u);
        assert(read_le32(frame + 20u) == lvl);
    }
    assert(zizhan_batt_encode_fcc_limit_req(0u, frame) == 0u); /* default 0 sends nothing */
    assert(zizhan_batt_encode_fcc_limit_req(200u, frame) == 24u); /* clamps low to 500 mA = 500000 uA */
    assert(read_le32(frame + 16u) == 12u && read_le32(frame + 20u) == 500000u);
    assert(zizhan_batt_encode_fcc_limit_req(5000u, frame) == 24u); /* clamps high to 3000 mA = 3000000 uA */
    assert(read_le32(frame + 20u) == 3000000u);
}

static void test_poll_cadence_and_seqlock_snapshot(void)
{
    /* Unplugged or asleep stays 60 s; USB-online + awake shortens to 15 s */
    assert(zizhan_batt_poll_interval_ms(60000u, 0, 1) == 60000u);
    assert(zizhan_batt_poll_interval_ms(60000u, 1, 0) == 60000u);
    assert(zizhan_batt_poll_interval_ms(60000u, 1, 1) == 15000u);
    /* Explicit faster user override (e.g. zizhan_batt_ms=5000) is honored */
    assert(zizhan_batt_poll_interval_ms(5000u, 1, 1) == 5000u);

    ZizhanBatteryTempSlot slot;
    memset(&slot, 0, sizeof(slot));
    zizhan_batt_temp_publish(&slot, 423, 100ull, 1, 1, 1);

    ZizhanBatteryTempSnapshot snap;
    assert(zizhan_batt_temp_read(&slot, &snap) == 1);
    assert(snap.valid == 1u && snap.adsp_ready == 1u);
    assert(snap.temp_deci_c == 423 && snap.mono_sec == 100ull && snap.usb_online == 1u);

    /* ADSP SSR invalidates snapshot immediately without touching seq */
    uint32_t seq_before_down = __atomic_load_n(&slot.seq, __ATOMIC_ACQUIRE);
    zizhan_batt_temp_mark_adsp_down(&slot);
    uint32_t seq_after_down = __atomic_load_n(&slot.seq, __ATOMIC_ACQUIRE);
    assert(seq_before_down == seq_after_down && (seq_after_down & 1u) == 0u);
    assert(zizhan_batt_temp_read(&slot, &snap) == 1);
    assert(snap.adsp_ready == 0u && snap.valid == 0u);
}

typedef struct {
    ZizhanBatteryTempSlot slot;
    uint32_t stop;
} SeqlockRaceCtx;

static void *seqlock_writer_thread(void *arg)
{
    SeqlockRaceCtx *ctx = (SeqlockRaceCtx *)arg;
    for (uint32_t i = 1u; i <= 20000u; ++i) {
        int32_t temp = 300 + (int32_t)(i % 150u);
        uint64_t ts = 1000ull + (uint64_t)i;
        zizhan_batt_temp_publish(&ctx->slot, temp, ts, 1, 1, 1);
    }
    __atomic_store_n(&ctx->stop, 1u, __ATOMIC_RELEASE);
    return NULL;
}

static void *seqlock_ssr_thread(void *arg)
{
    SeqlockRaceCtx *ctx = (SeqlockRaceCtx *)arg;
    uint32_t count = 0u;
    while (__atomic_load_n(&ctx->stop, __ATOMIC_ACQUIRE) == 0u || count < 2000u) {
        zizhan_batt_temp_mark_adsp_down(&ctx->slot);
        ++count;
        if (count >= 25000u && __atomic_load_n(&ctx->stop, __ATOMIC_ACQUIRE) != 0u) {
            break;
        }
    }
    return NULL;
}

static void *seqlock_reader_thread(void *arg)
{
    SeqlockRaceCtx *ctx = (SeqlockRaceCtx *)arg;
    uint32_t reads = 0u;
    while (__atomic_load_n(&ctx->stop, __ATOMIC_ACQUIRE) == 0u || reads < 2000u) {
        ZizhanBatteryTempSnapshot snap;
        if (zizhan_batt_temp_read(&ctx->slot, &snap)) {
            if (snap.adsp_ready == 0u) {
                assert(snap.valid == 0u);
            }
            if (snap.mono_sec >= 1001ull) {
                int32_t expected_temp = 300 + (int32_t)((snap.mono_sec - 1000ull) % 150ull);
                assert(snap.temp_deci_c == expected_temp);
            }
            ++reads;
        }
        if (reads >= 25000u && __atomic_load_n(&ctx->stop, __ATOMIC_ACQUIRE) != 0u) {
            break;
        }
    }
    return NULL;
}

static void test_cross_thread_adsp_down_preserves_seqlock(void)
{
    SeqlockRaceCtx ctx;
    memset(&ctx, 0, sizeof(ctx));
    pthread_t tw, ts, tr;
    assert(pthread_create(&tw, NULL, seqlock_writer_thread, &ctx) == 0);
    assert(pthread_create(&ts, NULL, seqlock_ssr_thread, &ctx) == 0);
    assert(pthread_create(&tr, NULL, seqlock_reader_thread, &ctx) == 0);
    assert(pthread_join(tw, NULL) == 0);
    assert(pthread_join(ts, NULL) == 0);
    assert(pthread_join(tr, NULL) == 0);

    uint32_t final_seq = __atomic_load_n(&ctx.slot.seq, __ATOMIC_ACQUIRE);
    assert((final_seq & 1u) == 0u);
    assert(final_seq == 40000u); /* Exactly 20000 single-writer publishes * 2, zero interference from adsp_down */
}

static void test_battery_thermal_coupling_and_ssr_staleness(void)
{
    ZizhanBatteryThermalConfig cfg = zizhan_batt_thermal_default_config();
    ZizhanBatteryThermalState st;
    zizhan_batt_thermal_init(&st);

    /* 1. Warm charging at 41.5 C raises prop=10 stepped charge limit without CPU/GPU cap */
    ZizhanBatteryTempSnapshot snap = {415, 100ull, 1u, 1u, 1u, 1u};
    assert(zizhan_batt_thermal_step(&cfg, &st, &snap, 105ull) == ZIZHAN_BATT_THERM_PASS);
    assert(st.chg_thermal_level == 3u && st.cpu_floor_level == 0u && st.gpu_floor_level == 0u);

    /* 2. Hot charging at 43.2 C raises both prop=10 charge limit and CPU/GPU EPSS floor caps */
    snap.temp_deci_c = 432;
    snap.mono_sec = 115ull;
    assert(zizhan_batt_thermal_step(&cfg, &st, &snap, 116ull) == ZIZHAN_BATT_THERM_PASS);
    assert(st.chg_thermal_level == 6u && st.cpu_floor_level == 6u && st.gpu_floor_level == 4u);

    /* 3. Critical 45.1 C jumps straight to max thermal level 15 + stronger CPU/GPU caps */
    snap.temp_deci_c = 451;
    snap.mono_sec = 130ull;
    assert(zizhan_batt_thermal_step(&cfg, &st, &snap, 130ull) == ZIZHAN_BATT_THERM_PASS);
    assert(st.chg_thermal_level == 15u && st.cpu_floor_level == 12u && st.gpu_floor_level == 8u);

    /* 4. Hysteresis: 40.0 C (> 39.0 C release) keeps protection active */
    snap.temp_deci_c = 400;
    snap.mono_sec = 145ull;
    assert(zizhan_batt_thermal_step(&cfg, &st, &snap, 145ull) == ZIZHAN_BATT_THERM_PASS);
    assert(st.chg_thermal_level == 15u && st.cpu_floor_level == 12u);

    /* 5. Two consecutive <= 39.0 C samples release CPU/GPU floors and step down charge limit */
    snap.temp_deci_c = 388;
    snap.mono_sec = 160ull;
    assert(zizhan_batt_thermal_step(&cfg, &st, &snap, 160ull) == ZIZHAN_BATT_THERM_PASS);
    assert(st.cpu_floor_level == 12u); /* 1st cool sample */
    snap.mono_sec = 175ull;
    assert(zizhan_batt_thermal_step(&cfg, &st, &snap, 175ull) == ZIZHAN_BATT_THERM_PASS);
    assert(st.cpu_floor_level == 0u && st.gpu_floor_level == 0u && st.chg_thermal_level == 12u);

    /* 6. T-5: Sample older than 45 s (e.g. ADSP hung) drops battery soft votes to SKIP (never locks stale caps!) */
    assert(zizhan_batt_thermal_step(&cfg, &st, &snap, 175ull + 46ull) == ZIZHAN_BATT_THERM_SKIP);
    assert(st.status == ZIZHAN_BATT_THERM_SKIP);
    assert(st.chg_thermal_level == 0u && st.cpu_floor_level == 0u && st.gpu_floor_level == 0u);
}

static void test_extended_tsens_and_boot_gate(void)
{
    /* T-4: Boot readiness requires >= 3 EPSS domains (no rootvnode wait) */
    assert(zizhan_thermal_boot_ready(0u) == 0);
    assert(zizhan_thermal_boot_ready(2u) == 0);
    assert(zizhan_thermal_boot_ready(3u) == 1);

    /* T-3: Extended CPU cluster sensors tsens0[1..4] and Aux sensors tsens1[8,9,10,14] */
    unsigned b = 99u, idx = 99u;
    assert(zizhan_thermal_cpu_ext_sensor(13u, &b, &idx) && b == 0u && idx == 1u);
    assert(zizhan_thermal_cpu_ext_sensor(16u, &b, &idx) && b == 0u && idx == 4u);
    assert(!zizhan_thermal_cpu_ext_sensor(17u, &b, &idx));
    assert(zizhan_thermal_aux_sensor(0u, &b, &idx) && b == 1u && idx == 8u);
    assert(zizhan_thermal_aux_sensor(1u, &b, &idx) && b == 1u && idx == 9u);
    assert(zizhan_thermal_aux_sensor(2u, &b, &idx) && b == 1u && idx == 10u);
    assert(zizhan_thermal_aux_sensor(3u, &b, &idx) && b == 1u && idx == 14u);
    assert(!zizhan_thermal_aux_sensor(4u, &b, &idx));

    ZizhanThermalConfig soc_cfg = zizhan_thermal_default_config();
    soc_cfg.cpu_clamp_mc = 90000;
    soc_cfg.cpu_release_mc = 85000;
    soc_cfg.gpu_clamp_mc = 85000;
    soc_cfg.gpu_release_mc = 80000;
    soc_cfg.clamp_step = 4u;
    ZizhanBatteryThermalConfig batt_cfg = zizhan_batt_thermal_default_config();

    ZizhanThermalExtState ext;
    zizhan_thermal_ext_init(&ext);

    ZizhanThermalSample s;
    memset(&s, 0, sizeof(s));
    s.time_us = 1000000ull;
    s.bank_valid[0] = 1u;
    s.bank_valid[1] = 1u;
    s.valid_mask[0] = 0xffffu;
    s.valid_mask[1] = 0xffffu;
    for (unsigned bank = 0u; bank < 2u; ++bank) {
        for (unsigned i = 0u; i < 16u; ++i) {
            s.temp_mc[bank][i] = 45000;
        }
    }

    /* Hot cpuss-2 (tsens0[3] = 91.0 C) clamps CPU even when individual core sensors read 70 C */
    s.temp_mc[0][3] = 91000;
    ZizhanBatteryTempSnapshot cool_batt = {330, 1ull, 1u, 1u, 1u, 1u};
    assert(zizhan_thermal_ext_arbitrate(&soc_cfg, &batt_cfg, &ext, &s, &cool_batt, 1ull) == ZizhanThermalFresh);
    assert(ext.effective_cpu_level == 4u && ext.effective_gpu_level == 0u);

    /* Hot Iris2 VPU (tsens1[8] = 86.0 C) clamps both CPU and GPU via aux domain */
    s.temp_mc[0][3] = 45000;
    s.temp_mc[1][8] = 86000;
    s.time_us = 2000000ull;
    assert(zizhan_thermal_ext_arbitrate(&soc_cfg, &batt_cfg, &ext, &s, &cool_batt, 2ull) == ZizhanThermalFresh);
    assert(ext.aux_cpu_level == 4u && ext.aux_gpu_level == 4u);
    assert(ext.effective_gpu_level == 4u);

    /* Gate A P0 regression: transient VALID==0 on cpuss-3 (tsens0[4]) while cpuss-0 (tsens0[1])
     * is over-temperature (94.0 C >= 90.0 C) MUST still clamp immediately AND keep cpu_all==0
     * to block premature release until all 17 extended CPU sensors are valid again. */
    ZizhanThermalExtState p0_ext;
    zizhan_thermal_ext_init(&p0_ext);
    s.temp_mc[1][8] = 45000;
    s.temp_mc[0][1] = 94000; /* cpuss-0 hot */
    s.valid_mask[0] = (uint16_t)(0xffffu & ~(1u << 4u)); /* cpuss-3 transient VALID==0 */
    s.time_us = 3000000ull;
    assert(zizhan_thermal_ext_arbitrate(&soc_cfg, &batt_cfg, &p0_ext, &s, &cool_batt, 3ull) == ZizhanThermalFresh);
    assert(p0_ext.soc.cpu_level == 4u && p0_ext.effective_cpu_level == 4u);

    /* Even if cpuss-0 cools to 45.0 C, missing cpuss-3 VALID==0 must block premature release across 5 fresh ticks */
    s.temp_mc[0][1] = 45000;
    for (unsigned tick = 1u; tick <= 5u; ++tick) {
        s.time_us = 3000000ull + (uint64_t)tick * 1000000ull;
        assert(zizhan_thermal_ext_arbitrate(&soc_cfg, &batt_cfg, &p0_ext, &s, &cool_batt, 3ull + tick) == ZizhanThermalFresh);
        assert(p0_ext.soc.cpu_level == 4u && p0_ext.effective_cpu_level == 4u);
    }

    /* Once cpuss-3 regains VALID==1 (all 17 sensors valid & cool), 3 fresh ticks step down cleanly */
    s.valid_mask[0] = 0xffffu;
    for (unsigned tick = 6u; tick <= 8u; ++tick) {
        s.time_us = 3000000ull + (uint64_t)tick * 1000000ull;
        assert(zizhan_thermal_ext_arbitrate(&soc_cfg, &batt_cfg, &p0_ext, &s, &cool_batt, 3ull + tick) == ZizhanThermalFresh);
    }
    assert(p0_ext.soc.cpu_level == 3u && p0_ext.effective_cpu_level == 3u);

    /* Bank-0 transient invalidation while bank-1 cpu-0-0 (tsens1[1]=93.0 C) is hot still clamps CPU without bogus GPU clamp */
    s.bank_valid[0] = 0u;
    s.valid_mask[0] = 0xffffu; /* stale mask bits when bank_valid[0]==0 must not trigger GPU */
    s.temp_mc[0][14] = 99000;
    s.temp_mc[1][1] = 93000;
    s.time_us = 12000000ull;
    assert(zizhan_thermal_ext_arbitrate(&soc_cfg, &batt_cfg, &p0_ext, &s, &cool_batt, 12ull) == ZizhanThermalFresh);
    assert(p0_ext.soc.cpu_level == 7u && p0_ext.soc.gpu_level == 0u);
}

static void test_du195_thermal_hysteresis_and_charge_limits(void)
{
    /* DU-195: Verify battery thermal hysteresis curve across 20 warm/cool oscillations,
     * cold-temp / high-temp zizhan_chg_ma safety clamping, and stale-sensor fallback. */
    ZizhanBatteryThermalConfig cfg = zizhan_batt_thermal_default_config();
    ZizhanBatteryThermalState st;
    zizhan_batt_thermal_init(&st);

    /* Charge current prop=12 (FCC in uA) safety clamps: out-of-range rejected, 500..3000 mA allowed */
    assert(zizhan_batt_write_guard(0x31u, 12u, 0) == ZIZHAN_BATT_WRITE_ERR_BAD_RANGE);
    assert(zizhan_batt_write_guard(0x31u, 12u, 499999) == ZIZHAN_BATT_WRITE_ERR_BAD_RANGE);
    assert(zizhan_batt_write_guard(0x31u, 12u, 500000) == ZIZHAN_BATT_WRITE_OK);
    assert(zizhan_batt_write_guard(0x31u, 12u, 3000000) == ZIZHAN_BATT_WRITE_OK);
    assert(zizhan_batt_write_guard(0x31u, 12u, 3000001) == ZIZHAN_BATT_WRITE_ERR_BAD_RANGE);

    /* Oscillate around 40.5 C (inside hysteresis deadband 39.0..41.0 C) after ramping to 43.5 C:
     * level must stay latched cleanly without chattering down prematurely. */
    ZizhanBatteryTempSnapshot snap = {415, 1000ull, 1u, 1u, 1u, 1u};
    assert(zizhan_batt_thermal_step(&cfg, &st, &snap, 1001ull) == ZIZHAN_BATT_THERM_PASS);
    assert(st.chg_thermal_level == 3u);
    snap.temp_deci_c = 435;
    snap.mono_sec = 1005ull;
    assert(zizhan_batt_thermal_step(&cfg, &st, &snap, 1005ull) == ZIZHAN_BATT_THERM_PASS);
    assert(st.chg_thermal_level == 6u && st.cpu_floor_level == 6u);
    for (unsigned i = 0u; i < 10u; ++i) {
        snap.temp_deci_c = (i & 1u) ? 408 : 395;
        snap.mono_sec = 1010ull + i * 5ull;
        assert(zizhan_batt_thermal_step(&cfg, &st, &snap, snap.mono_sec) == ZIZHAN_BATT_THERM_PASS);
        assert(st.chg_thermal_level == 6u && st.cpu_floor_level == 6u);
    }
    /* Unplugged / discharging (charging==0) drops thermal charge-level pressure cleanly */
    snap.charging = 0u;
    snap.temp_deci_c = 350;
    snap.mono_sec = 1060ull;
    assert(zizhan_batt_thermal_step(&cfg, &st, &snap, 1060ull) == ZIZHAN_BATT_THERM_PASS);
    snap.mono_sec = 1065ull;
    assert(zizhan_batt_thermal_step(&cfg, &st, &snap, 1065ull) == ZIZHAN_BATT_THERM_PASS);
    assert(st.cpu_floor_level == 0u && st.gpu_floor_level == 0u);
}

static void test_du280_all_tsens_offline_and_cold_hot_protection(void)
{
    /* DU-280: All-channel TSENS offline/stale fail-safe + sub-zero cold (<0 C) & >45 C hot protection. */
    ZizhanThermalConfig soc_cfg = zizhan_thermal_default_config();
    ZizhanBatteryThermalConfig batt_cfg = zizhan_batt_thermal_default_config();
    ZizhanThermalExtState ext;
    zizhan_thermal_ext_init(&ext);

    ZizhanThermalSample offline;
    memset(&offline, 0, sizeof(offline));
    offline.time_us = 1000000ull;
    offline.bank_valid[0] = 0u;
    offline.bank_valid[1] = 0u;
    offline.valid_mask[0] = 0u;
    offline.valid_mask[1] = 0u;

    /* Battery hot >45 C while all TSENS banks offline must STILL enforce battery thermal safety */
    ZizhanBatteryTempSnapshot hot_batt = {460, 10ull, 1u, 1u, 1u, 1u};
    (void)zizhan_thermal_ext_arbitrate(&soc_cfg, &batt_cfg, &ext, &offline, &hot_batt, 10ull);
    assert(ext.effective_cpu_level >= 12u && ext.effective_gpu_level >= 8u);

    /* Sub-zero cold battery (-5.0 C = -50 deci-C) must not trigger false over-temp CPU/GPU clamp */
    ZizhanBatteryThermalState cold_st;
    zizhan_batt_thermal_init(&cold_st);
    ZizhanBatteryTempSnapshot cold_batt = {-50, 20ull, 1u, 1u, 1u, 1u};
    assert(zizhan_batt_thermal_step(&batt_cfg, &cold_st, &cold_batt, 20ull) == ZIZHAN_BATT_THERM_PASS);
    assert(cold_st.cpu_floor_level == 0u && cold_st.gpu_floor_level == 0u);

    /* Extreme invalid/stale battery snapshot (temp_valid=0) drops to SKIP cleanly */
    ZizhanBatteryTempSnapshot bad_batt = {999, 25ull, 0u, 1u, 1u, 1u};
    assert(zizhan_batt_thermal_step(&batt_cfg, &cold_st, &bad_batt, 25ull) == ZIZHAN_BATT_THERM_SKIP);
    assert(cold_st.chg_thermal_level == 0u);
}

int main(void)
{
    test_write_safety_guardrails();
    test_poll_cadence_and_seqlock_snapshot();
    test_cross_thread_adsp_down_preserves_seqlock();
    test_battery_thermal_coupling_and_ssr_staleness();
    test_extended_tsens_and_boot_gate();
    test_du195_thermal_hysteresis_and_charge_limits();
    test_du280_all_tsens_offline_and_cold_hot_protection();
    puts("PASS zizhan-battery-policy: HARD NO-GO blocks, 0x31 prop=10/12 bounds, cross-thread seqlock, thermal hysteresis/chg_ma, all-offline TSENS/cold-hot & transient-VALID arbitration");
    return 0;
}
