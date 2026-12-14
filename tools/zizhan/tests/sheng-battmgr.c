/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include <assert.h>
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "ShengBattmgr.h"

static void put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}
static uint32_t le32(const uint8_t *p) {
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static void make_reply(uint8_t out[24], uint32_t opcode, uint32_t prop, int32_t val, uint32_t result) {
    put32(out + 0, SHENG_BATTMGR_OWNER);
    put32(out + 4, SHENG_BATTMGR_TYPE_REQUEST);
    put32(out + 8, opcode);
    put32(out + 12, prop);
    put32(out + 16, (uint32_t)val);
    put32(out + 20, result);
}

static void make_set_ack16(uint8_t out[16], uint32_t opcode, uint32_t resp_status) {
    put32(out + 0, SHENG_BATTMGR_OWNER);
    put32(out + 4, SHENG_BATTMGR_TYPE_REQUEST);
    put32(out + 8, opcode);
    put32(out + 12, resp_status);
}

static void answer_cycle(ShengBattmgr *b, int board_ok) {
    uint8_t req[SHENG_BATTMGR_REQUEST_BYTES], rep[24];
    unsigned steps = 0;
    for (;;) {
        uint32_t n = sheng_battmgr_next(b, req);
        assert(n == SHENG_BATTMGR_REQUEST_BYTES);
        uint32_t op = le32(req + 8), prop = le32(req + 16);
        int32_t val = 0;
        uint32_t res = 0;
        if (op == SHENG_BATTMGR_OP_BATTERY_GET) {
            switch (prop) {
            case 0: val = 4; break;          /* status: full */
            case 1: val = 1; break;          /* health: Good */
            case 2: val = 1; break;          /* present */
            case 3: val = 3; break;          /* charge_type */
            case 4: val = 9900; break;       /* capacity 99.00% */
            case 5: val = 78; break;         /* SOH 78% */
            case 7: val = 4428000; break;    /* 4428 mV */
            case 9: val = -250000; break;    /* charging +250 mA */
            case 10: val = 0; break;         /* thermal level */
            case 12: val = 500000; break;    /* charge current */
            case 13: val = 3540; break;      /* 35.40 C */
            case 15: val = 3400000; break;   /* 3400 mAh */
            case 16: val = 918; break;       /* cycles */
            case 17: val = 4500000; break;   /* design 4500 mAh */
            case 18: val = 3510000; break;   /* full 3510 mAh */
            case 20: val = -1; break;
            case 21: val = 7200; break;      /* 120 min */
            default: res = 1; break;
            }
        } else if (op == SHENG_BATTMGR_OP_USB_GET) {
            switch (prop) {
            case 0: val = 1; break;          /* online */
            case 1: val = 5100000; break;    /* 5100 mV */
            case 3: val = 480000; break;     /* 480 mA */
            case 4: val = 1500000; break;
            case 5: val = 900000; break;
            case 6: val = 6; break;          /* PD */
            case 7: val = 6; break;
            default: res = 1; break;
            }
        } else if (op == SHENG_BATTMGR_OP_BOARD_GET) {
            if (!board_ok) {
                res = 5;
            } else if (b->board_get == ShengBmBoardZizhan) {
                /* DAILY-02 (BAT-1): Verified SM8475 (mi8450) OEM property map; 0x18 (bq2597x_bus_current) MUST NOT be queried! */
                switch (prop) {
                case 0x77: val = 1640; break; /* fg1_rm */
                case 0x78: val = 1702; break; /* fg1_fcc */
                case 0x95: val = 1615; break; /* fg2_rm */
                case 0x96: val = 1702; break; /* fg2_fcc */
                case 0x03: val = 1; break;    /* authentic */
                case 0x88: val = 1; break;    /* slave_authentic */
                case 0x06: val = 8; break;    /* real_type */
                case 0x13: val = 1; break;    /* pd_verifed */
                case 0x25: val = 0; break;    /* input_suspend */
                case 0x2c: val = 67; break;   /* power_max 67 W */
                default: res = 22; break;     /* any wrong SM8550 ID fails immediately */
                }
            } else {
                switch (prop) {
                case 0x8a: val = 1710; break; /* cell 1 rem mAh */
                case 0x8b: val = 1755; break; /* cell 1 full mAh */
                case 0xa6: val = 1695; break; /* cell 2 rem mAh */
                case 0xa7: val = 1755; break; /* cell 2 full mAh */
                case 0x03: val = 1; break;    /* cell 1 auth */
                case 0xa5: val = 1; break;    /* cell 2 auth */
                case 0x18: val = 1; break;    /* PD verified */
                case 0x33: val = 67; break;   /* 67 W */
                default: val = 0; break;
                }
            }
        }
        make_reply(rep, op, prop, val, res);
        int r = sheng_battmgr_receive(b, rep, sizeof rep);
        ++steps;
        assert(steps <= 64);
        if (r == BmCycleDone) break;
        assert(r == BmAnswer);
    }
}

int main(void) {
    /* 1. Default mode (board_get = 0): skips BOARD_GET, reads BmHealth + BmSoh on first cycle. */
    ShengBattmgr b;
    sheng_battmgr_init(&b);
    sheng_battmgr_refresh(&b, 0);
    answer_cycle(&b, 0);
    assert(b.cycles_done == 1 && b.errors == 0 && b.timeouts == 0);
    ShengBatterySnapshot s;
    sheng_battmgr_snapshot(&b, &s);
    assert(s.present == 1 && s.external == 1 && s.fully_charged == 1);
    assert(s.percent == 99 && s.gauge_cells == 0);
    assert(s.voltage_mv == 4428 && s.current_ma == 250);
    assert(s.temperature_valid == 1 && s.temperature == 3540);
    assert(s.full_mah == 3510 && s.design_mah == 4500 && s.cycles == 918);
    assert(s.health == 1 && s.soh == 78);
    assert(s.adapter_family == 0xe000400au && s.adapter_watts == 2);

    /* Fast follow-up cycle skips slow fields while preserving valid BmFull/BmHealth/BmSoh. */
    uint32_t resp0 = b.responses;
    sheng_battmgr_refresh(&b, 0);
    answer_cycle(&b, 0);
    assert(b.cycles_done == 2);
    assert((b.responses - resp0) < resp0);
    sheng_battmgr_snapshot(&b, &s);
    assert(s.full_mah == 3510 && s.health == 1 && s.soh == 78);

    /* 2. Xiaomi dual-cell mode (board_get = 1): reads both cell gauges and sums remaining/full. */
    sheng_battmgr_init(&b);
    b.board_get = 1;
    sheng_battmgr_refresh(&b, 1);
    answer_cycle(&b, 1);
    sheng_battmgr_snapshot(&b, &s);
    assert(s.gauge_cells == 2);
    assert(s.gauge1_rem_mah == 1710 && s.gauge2_rem_mah == 1695);
    assert(s.gauge1_full_mah == 1755 && s.gauge2_full_mah == 1755);
    /* (1710 + 1695) / (1755 + 1755) = 3405 / 3510 = 97.008% -> 97% */
    assert(s.percent == 97);
    assert(s.adapter_watts == 67);

    /* 2b. SDP/CDP host current limit opt-in (DCP/PD remain firmware-owned). */
    ShengBattmgr bl;
    sheng_battmgr_init(&bl);
    bl.sdp_limit_ua = 900000u;
    bl.valid = (1ull << BmUsbOnline) | (1ull << BmUsbType) | (1ull << BmUsbAdapter) | (1ull << BmUsbLimit);
    bl.value[BmUsbOnline] = 1;
    bl.value[BmUsbType] = 6; /* PD: must NEVER touch firmware charging limit */
    bl.value[BmUsbAdapter] = 6;
    bl.value[BmUsbLimit] = 500000;
    sheng_battmgr_refresh(&bl, 0);
    answer_cycle(&bl, 0);
    assert(bl.limit_due == 0);
    /* SDP port (1) with 500 mA limit < wanted 900 mA -> schedules USB_SET 900000 uA */
    sheng_battmgr_init(&bl);
    bl.sdp_limit_ua = 900000u;
    sheng_battmgr_refresh(&bl, 0);
    {
        uint8_t q[SHENG_BATTMGR_REQUEST_BYTES], rp[24];
        for (;;) {
            assert(sheng_battmgr_next(&bl, q) == SHENG_BATTMGR_REQUEST_BYTES);
            uint32_t op = le32(q + 8), pr = le32(q + 16);
            int32_t v = (op == SHENG_BATTMGR_OP_USB_GET && (pr == 6 || pr == 7)) ? 1
                        : (op == SHENG_BATTMGR_OP_USB_GET && pr == 5) ? 500000 : 1;
            make_reply(rp, op, pr, v, 0);
            if (sheng_battmgr_receive(&bl, rp, sizeof rp) == BmCycleDone) break;
        }
        assert(bl.limit_due == 900000u);
    }

    /* 3. Timeout on an unanswered request skips cleanly and finishes cycle. */
    sheng_battmgr_refresh(&b, 0);
    uint8_t req[SHENG_BATTMGR_REQUEST_BYTES];
    assert(sheng_battmgr_next(&b, req) == SHENG_BATTMGR_REQUEST_BYTES);
    sheng_battmgr_timeout(&b);
    assert(b.timeouts == 1 && b.last_timeout == 0);
    answer_cycle(&b, 1);
    assert(b.cycles_done == 2);

    /* 4. Out-of-range BOARD_GET values (e.g. legacy SM8550-on-SM8475 100/30 + 4570/9090) fall back to BmCapacity (99%). */
    b.value[BmGauge1Remaining] = 100; b.value[BmGauge1Full] = 30;
    b.value[BmGauge2Remaining] = 4570; b.value[BmGauge2Full] = 9090;
    sheng_battmgr_snapshot(&b, &s);
    assert(s.gauge_cells == 0 && s.percent == 99);
    assert(s.raw_mah == 3400); /* 3400000 uAh -> 3400 mAh */

    /* 5. DAILY-02 (BAT-1 & BAT-2): Zizhan SM8475 (ShengBmBoardZizhan) OEM map + direct mAh BmCharge (3255 mAh) + 0x31 soft limit */
    ShengBattmgr bz;
    sheng_battmgr_init(&bz);
    bz.board_get = ShengBmBoardZizhan;
    sheng_battmgr_refresh(&bz, 1);
    answer_cycle(&bz, 1);
    assert(bz.errors == 0 && bz.timeouts == 0);
    bz.value[BmCharge] = 3255; /* zizhan reports charge_counter directly in mAh */
    sheng_battmgr_snapshot(&bz, &s);
    assert(s.gauge_cells == 2);
    assert(s.gauge1_rem_mah == 1640 && s.gauge1_full_mah == 1702);
    assert(s.gauge2_rem_mah == 1615 && s.gauge2_full_mah == 1702);
    assert(s.raw_mah == 3255); /* NOT truncated to 3 mAh! */
    assert(s.adapter_watts == 67);

    /* Non-persistent BC_BATTERY_STATUS_SET (0x31) prop=10 stepped thermal level + 16B PMIC GLINK ACK + level-0 idempotency */
    assert(sheng_battmgr_set_thermal_level(&bz, 16u) < 0); /* >= 16 rejected */
    assert(sheng_battmgr_set_thermal_level(&bz, 5u) == 0);
    {
        uint8_t set_req[SHENG_BATTMGR_REQUEST_BYTES], ack16[16];
        assert(sheng_battmgr_next(&bz, set_req) == SHENG_BATTMGR_REQUEST_BYTES);
        assert(le32(set_req + 8) == SHENG_BATTMGR_OP_BATTERY_SET);
        assert(le32(set_req + 16) == 10u && le32(set_req + 20) == 5u);
        /* Short 12-byte frame is rejected without clearing batt_set_in_flight */
        make_set_ack16(ack16, SHENG_BATTMGR_OP_BATTERY_SET, 0u);
        assert(sheng_battmgr_receive(&bz, ack16, 12u) == BmIgnored);
        assert(bz.batt_set_in_flight == 1u);
        /* Authentic 16-byte PMIC GLINK ACK succeeds */
        assert(sheng_battmgr_receive(&bz, ack16, sizeof ack16) == BmAnswer);
        assert(bz.chg_therm_applied == 5u && bz.chg_therm_synced == 1u && bz.batt_sets == 1u);

        /* Step back down to 0 via 16B ACK, then verify 60x 1 Hz level-0 calls emit ZERO 0x31 packets */
        assert(sheng_battmgr_set_thermal_level(&bz, 0u) == 0);
        assert(sheng_battmgr_next(&bz, set_req) == SHENG_BATTMGR_REQUEST_BYTES);
        assert(le32(set_req + 16) == 10u && le32(set_req + 20) == 0u);
        assert(sheng_battmgr_receive(&bz, ack16, sizeof ack16) == BmAnswer);
        assert(bz.chg_therm_applied == 0u && bz.chg_therm_synced == 1u && bz.batt_sets == 2u);
        for (unsigned tick = 0u; tick < 60u; ++tick) {
            assert(sheng_battmgr_set_thermal_level(&bz, 0u) == 0);
            assert(bz.chg_therm_due == 0u);
            assert(sheng_battmgr_next(&bz, set_req) == 0u);
        }
        assert(bz.batt_sets == 2u);
    }

    /* 6. Cold-boot level-0 idempotency + post-cycle fcc_limit_ua with fcc_tries < 3 cap (never starves b->cursor) */
    {
        ShengBattmgr bf;
        uint8_t set_req[SHENG_BATTMGR_REQUEST_BYTES], ack16[16];
        sheng_battmgr_init(&bf);
        bf.board_get = ShengBmBoardZizhan;

        /* Cold-boot level 0 syncs at most once, then stays silent at 1 Hz */
        assert(sheng_battmgr_set_thermal_level(&bf, 0u) == 0);
        assert(sheng_battmgr_next(&bf, set_req) == SHENG_BATTMGR_REQUEST_BYTES);
        make_set_ack16(ack16, SHENG_BATTMGR_OP_BATTERY_SET, 0u);
        assert(sheng_battmgr_receive(&bf, ack16, sizeof ack16) == BmAnswer);
        for (unsigned tick = 0u; tick < 10u; ++tick) {
            assert(sheng_battmgr_set_thermal_level(&bf, 0u) == 0);
            assert(sheng_battmgr_next(&bf, set_req) == 0u);
        }

        /* Configure fcc_limit_ua=1500000 uA: does NOT fire before a cycle completes */
        assert(sheng_battmgr_set_fcc_limit_ua(&bf, 1500000u) == 0);
        assert(bf.fcc_due == 0u);
        assert(sheng_battmgr_next(&bf, set_req) == 0u);

        /* Try 1 after Cycle 1: 16B NACK (status=22) does not immediately re-queue or block Cycle 2 */
        sheng_battmgr_refresh(&bf, 1);
        answer_cycle(&bf, 1);
        assert(bf.cycles_done == 1u && bf.fcc_due == 1u);
        assert(sheng_battmgr_next(&bf, set_req) == SHENG_BATTMGR_REQUEST_BYTES);
        assert(le32(set_req + 8) == SHENG_BATTMGR_OP_BATTERY_SET && le32(set_req + 16) == 12u && le32(set_req + 20) == 1500000u);
        make_set_ack16(ack16, SHENG_BATTMGR_OP_BATTERY_SET, 22u);
        assert(sheng_battmgr_receive(&bf, ack16, sizeof ack16) == BmAnswer);
        assert(bf.fcc_tries == 1u && bf.fcc_applied_ua == 0u && bf.fcc_due == 0u);
        assert(sheng_battmgr_next(&bf, set_req) == 0u);

        /* Try 2 after Cycle 2: timeout does not block Cycle 3 */
        sheng_battmgr_refresh(&bf, 0);
        answer_cycle(&bf, 1);
        assert(bf.cycles_done == 2u && bf.fcc_due == 1u);
        assert(sheng_battmgr_next(&bf, set_req) == SHENG_BATTMGR_REQUEST_BYTES);
        sheng_battmgr_timeout(&bf);
        assert(bf.fcc_tries == 2u && bf.batt_set_in_flight == 0u && bf.fcc_due == 0u);

        /* Try 3 after Cycle 3: 16B NACK hits fcc_tries == 3 cap */
        sheng_battmgr_refresh(&bf, 0);
        answer_cycle(&bf, 1);
        assert(bf.cycles_done == 3u && bf.fcc_due == 1u);
        assert(sheng_battmgr_next(&bf, set_req) == SHENG_BATTMGR_REQUEST_BYTES);
        assert(sheng_battmgr_receive(&bf, ack16, sizeof ack16) == BmAnswer);
        assert(bf.fcc_tries == 3u && bf.fcc_applied_ua == 0u);

        /* Cycles 4 & 5 run completely unblocked with zero further 0x31 prop=12 retries */
        sheng_battmgr_refresh(&bf, 0);
        answer_cycle(&bf, 1);
        assert(bf.cycles_done == 4u && bf.fcc_due == 0u);
        assert(sheng_battmgr_next(&bf, set_req) == 0u);
        sheng_battmgr_refresh(&bf, 0);
        answer_cycle(&bf, 1);
        assert(bf.cycles_done == 5u && bf.fcc_due == 0u);

        /* Changing fcc_limit_ua to a new value (2000000 uA) resets tries and applies cleanly via 16B ACK */
        assert(sheng_battmgr_set_fcc_limit_ua(&bf, 2000000u) == 0);
        assert(bf.fcc_tries == 0u);
        sheng_battmgr_refresh(&bf, 0);
        answer_cycle(&bf, 1);
        assert(bf.fcc_due == 1u);
        assert(sheng_battmgr_next(&bf, set_req) == SHENG_BATTMGR_REQUEST_BYTES);
        assert(le32(set_req + 20) == 2000000u);
        make_set_ack16(ack16, SHENG_BATTMGR_OP_BATTERY_SET, 0u);
        assert(sheng_battmgr_receive(&bf, ack16, sizeof ack16) == BmAnswer);
        assert(bf.fcc_applied_ua == 2000000u);
    }

    /* 7. Phase 58: Thermal level release (3 -> 0) survives transient GLINK timeout + NACK with bounded 3-try retry */
    {
        ShengBattmgr bt;
        uint8_t set_req[SHENG_BATTMGR_REQUEST_BYTES], ack16[16];
        sheng_battmgr_init(&bt);
        bt.board_get = ShengBmBoardZizhan;

        /* First sync level 3 cleanly */
        assert(sheng_battmgr_set_thermal_level(&bt, 3u) == 0);
        assert(sheng_battmgr_next(&bt, set_req) == SHENG_BATTMGR_REQUEST_BYTES);
        make_set_ack16(ack16, SHENG_BATTMGR_OP_BATTERY_SET, 0u);
        assert(sheng_battmgr_receive(&bt, ack16, sizeof ack16) == BmAnswer);
        assert(bt.chg_therm_synced == 1u && bt.chg_therm_applied == 3u);

        /* Cool-down release 3 -> 0: chg_therm_synced MUST clear immediately on target change */
        assert(sheng_battmgr_set_thermal_level(&bt, 0u) == 0);
        assert(bt.chg_therm_synced == 0u && bt.chg_therm_due == 1u && bt.chg_therm_tries == 0u);

        /* Try 1: GLINK timeout re-arms chg_therm_due automatically */
        assert(sheng_battmgr_next(&bt, set_req) == SHENG_BATTMGR_REQUEST_BYTES);
        assert(le32(set_req + 16) == 10u && le32(set_req + 20) == 0u);
        sheng_battmgr_timeout(&bt);
        assert(bt.batt_set_in_flight == 0u && bt.chg_therm_tries == 1u && bt.chg_therm_due == 1u);

        /* Try 2: non-zero GLINK ACK status (22) re-arms chg_therm_due automatically */
        assert(sheng_battmgr_next(&bt, set_req) == SHENG_BATTMGR_REQUEST_BYTES);
        make_set_ack16(ack16, SHENG_BATTMGR_OP_BATTERY_SET, 22u);
        assert(sheng_battmgr_receive(&bt, ack16, sizeof ack16) == BmAnswer);
        assert(bt.chg_therm_tries == 2u && bt.chg_therm_due == 1u && bt.chg_therm_synced == 0u);

        /* Try 3: GLINK ACK status=0 completes release cleanly */
        assert(sheng_battmgr_next(&bt, set_req) == SHENG_BATTMGR_REQUEST_BYTES);
        make_set_ack16(ack16, SHENG_BATTMGR_OP_BATTERY_SET, 0u);
        assert(sheng_battmgr_receive(&bt, ack16, sizeof ack16) == BmAnswer);
        assert(bt.chg_therm_synced == 1u && bt.chg_therm_applied == 0u && bt.chg_therm_due == 0u);

        /* Bounded 3-try cap prevents infinite retry storm when all 3 attempts fail */
        assert(sheng_battmgr_set_thermal_level(&bt, 2u) == 0);
        for (unsigned t = 1u; t <= 3u; ++t) {
            assert(sheng_battmgr_next(&bt, set_req) == SHENG_BATTMGR_REQUEST_BYTES);
            sheng_battmgr_timeout(&bt);
            assert(bt.chg_therm_tries == t);
            assert(bt.chg_therm_due == (t < 3u ? 1u : 0u));
        }
        assert(sheng_battmgr_next(&bt, set_req) == 0u);

        /* Phase 61: Target change while OP_BATTERY_SET is in flight MUST NOT mark the newer target applied */
        assert(sheng_battmgr_set_thermal_level(&bt, 6u) == 0);
        assert(sheng_battmgr_next(&bt, set_req) == SHENG_BATTMGR_REQUEST_BYTES);
        assert(le32(set_req + 16) == 10u && le32(set_req + 20) == 6u);
        assert(bt.batt_set_in_flight == 1u && bt.batt_set_value == 6u);
        /* Temperature jumps to level 15 before ACK for level 6 arrives */
        assert(sheng_battmgr_set_thermal_level(&bt, 15u) == 0);
        make_set_ack16(ack16, SHENG_BATTMGR_OP_BATTERY_SET, 0u);
        assert(sheng_battmgr_receive(&bt, ack16, sizeof ack16) == BmAnswer);
        assert(bt.chg_therm_applied == 6u);
        assert(bt.chg_therm_synced == 0u && bt.chg_therm_due == 1u);
        /* Next request MUST emit level 15 */
        assert(sheng_battmgr_next(&bt, set_req) == SHENG_BATTMGR_REQUEST_BYTES);
        assert(le32(set_req + 16) == 10u && le32(set_req + 20) == 15u);
        assert(sheng_battmgr_receive(&bt, ack16, sizeof ack16) == BmAnswer);
        assert(bt.chg_therm_applied == 15u && bt.chg_therm_synced == 1u && bt.chg_therm_due == 0u);

        /* Same invariant for FCC (prop 12) in-flight target change */
        assert(sheng_battmgr_set_fcc_limit_ua(&bt, 1500000u) == 0);
        bt.fcc_due = 1u;
        assert(sheng_battmgr_next(&bt, set_req) == SHENG_BATTMGR_REQUEST_BYTES);
        assert(le32(set_req + 16) == 12u && le32(set_req + 20) == 1500000u);
        assert(sheng_battmgr_set_fcc_limit_ua(&bt, 1000000u) == 0);
        assert(sheng_battmgr_receive(&bt, ack16, sizeof ack16) == BmAnswer);
        assert(bt.fcc_applied_ua == 1500000u && bt.fcc_due == 1u);
        assert(sheng_battmgr_next(&bt, set_req) == SHENG_BATTMGR_REQUEST_BYTES);
        assert(le32(set_req + 16) == 12u && le32(set_req + 20) == 1000000u);
        assert(sheng_battmgr_receive(&bt, ack16, sizeof ack16) == BmAnswer);
        assert(bt.fcc_applied_ua == 1000000u && bt.fcc_due == 0u);
    }

    printf("PASS sheng-battmgr: Xiaomi SM8475/SM8550 OEM maps, 16B ACK, level-0 idempotency, fcc_tries<3 cap, and thermal retry recovery\n");
    return 0;
}
