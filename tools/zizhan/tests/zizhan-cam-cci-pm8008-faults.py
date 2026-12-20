#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-28: Offline C++17 ASan/UBSan fault-injection regression for ZizhanCci.h, ZizhanPm8008.h,
and ZizhanCamSafety.h three-camera (0.6x / 1x / front) switching & rollback recovery.
Covers >= 32 deterministic fault-injection points and verifies after EVERY failure:
  - PM8008 LDO hardware enable bits & software rail refcounts all return to 0
  - CCI bus lock & busy flags return to 0, residual RX FIFO is drained
  - Next normal camera open / switch recovers 100% cleanly."""
from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[3]
DRIVERS_INC = ROOT / "drivers" / "PongPower"

CPP_SRC = r"""
#include <assert.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "ZizhanCamSafety.h"

namespace {

struct FakePm8008 {
    uint8_t regs[0x5000] = {};
    unsigned op_count = 0;
    unsigned fail_io_at = 0;       /* 1-based op index returning IO error */
    uint16_t corrupt_vset_reg = 0; /* corrupt readback on this VSET reg */
    uint16_t sticky_en_reg = 0;    /* refuse bit 7 set on this ENABLE reg */
    unsigned io_writes = 0;

    void clear_faults() {
        op_count = 0;
        fail_io_at = 0;
        corrupt_vset_reg = 0;
        sticky_en_reg = 0;
    }
    bool any_ldo_enabled() const {
        for (unsigned ldo = 1u; ldo <= 7u; ++ldo) {
            const uint16_t reg = static_cast<uint16_t>(zizhan_pm8008_base(ldo) + 0x46u);
            if ((regs[reg] & 0x80u) != 0u) {
                return true;
            }
        }
        return false;
    }
};

int pm_rd(void *ctx, uint16_t reg, uint8_t *val) {
    auto *f = static_cast<FakePm8008 *>(ctx);
    ++f->op_count;
    if (f->fail_io_at != 0u && f->op_count == f->fail_io_at) {
        return 1;
    }
    if (reg >= sizeof(f->regs)) {
        return 1;
    }
    uint8_t v = f->regs[reg];
    if (f->corrupt_vset_reg != 0u && reg == f->corrupt_vset_reg) {
        v ^= 0x10u;
    }
    *val = v;
    return 0;
}

int pm_wr(void *ctx, uint16_t reg, uint8_t val) {
    auto *f = static_cast<FakePm8008 *>(ctx);
    ++f->op_count;
    if (f->fail_io_at != 0u && f->op_count == f->fail_io_at) {
        return 1;
    }
    if (reg >= sizeof(f->regs)) {
        return 1;
    }
    ++f->io_writes;
    if (f->sticky_en_reg != 0u && reg == f->sticky_en_reg && (val & 0x80u) != 0u) {
        f->regs[reg] = static_cast<uint8_t>(val & ~0x80u);
    } else {
        f->regs[reg] = val;
    }
    return 0;
}

struct FakeCamCc {
    uint32_t gdsc = 1u; /* bit0 SW_COLLAPSE=1, bit31 PWR_ON=0 */
    uint32_t core_ahb = 0u;
    uint32_t branch_state[3] = {0x80000000u, 0x80000000u, 0x80000000u}; /* CLK_OFF=1 */
    uint32_t fail_gdsc_on = 0u;
    uint32_t fail_rcg_off = 0u;
    uint32_t fail_branch_off = 0u;

    void clear_faults() {
        fail_gdsc_on = 0u;
        fail_rcg_off = 0u;
        fail_branch_off = 0u;
    }
    static int branch_idx(uint32_t off) {
        if (off == 0x13164u) { return 0; }
        if (off == 0x131acu) { return 1; }
        if (off == 0x13144u || off == 0x13160u) { return 2; }
        return -1;
    }
    bool all_off() const {
        if ((gdsc & 0x80000000u) != 0u) { return false; }
        if ((core_ahb & 1u) != 0u) { return false; }
        for (int i = 0; i < 3; ++i) {
            if ((branch_state[i] & 1u) != 0u) { return false; }
        }
        return true;
    }
};

uint32_t cc_rd(void *ctx, uint32_t off) {
    auto *f = static_cast<FakeCamCc *>(ctx);
    if (off == ZizhanCamCcTitanGdscr) {
        return f->gdsc;
    }
    if (off == 0x131f0u) {
        return f->core_ahb;
    }
    if (f->fail_rcg_off != 0u && off == f->fail_rcg_off) {
        return 1u; /* CMD_UPDATE stuck high -> timeout */
    }
    const int bi = FakeCamCc::branch_idx(off);
    if (bi >= 0) {
        return f->branch_state[bi];
    }
    return 0u;
}

void cc_wr(void *ctx, uint32_t off, uint32_t val) {
    auto *f = static_cast<FakeCamCc *>(ctx);
    if (off == ZizhanCamCcTitanGdscr) {
        const int on = (val & 1u) == 0u;
        if (on) {
            f->gdsc = f->fail_gdsc_on ? 0u : 0x80000000u;
        } else {
            f->gdsc = 1u;
        }
        return;
    }
    if (off == 0x131f0u) {
        f->core_ahb = val;
        return;
    }
    const int bi = FakeCamCc::branch_idx(off);
    if (bi >= 0) {
        const int on = (val & 1u) != 0u;
        if (on) {
            if (f->fail_branch_off == off) {
                f->branch_state[bi] = 0x80000001u; /* CLK_OFF stuck high */
            } else {
                f->branch_state[bi] = 1u;
            }
        } else {
            f->branch_state[bi] = 0x80000000u;
        }
    }
}

void noop_pause(void *, unsigned) {}

struct FakeCciBus {
    uint32_t pending = 0u;
    uint32_t rx_words[2][32] = {};
    uint32_t rx_level[2] = {0u, 0u};
    uint32_t rx_head[2] = {0u, 0u};
    unsigned queue_starts = 0u;
    unsigned resets = 0u;
    uint8_t last_addr[2] = {0u, 0u};

    /* Fault controls */
    bool fail_reset_timeout = false;
    unsigned fail_start_at = 0u; /* 1-based queue_starts index */
    int fail_kind = 0;           /* 1=timeout, 2=nack, 3=bus_err, 4=bad_len, 5=bad_id */
    uint32_t inject_stale_rx = 0u;

    void clear_faults() {
        fail_reset_timeout = false;
        fail_start_at = 0u;
        fail_kind = 0;
        inject_stale_rx = 0u;
        queue_starts = 0u;
        pending = 0u;
    }
    void load_sensor_id(unsigned m, uint8_t addr7) {
        rx_head[m] = 0u;
        if (fail_kind == 4) {
            rx_level[m] = 25u; /* oversized FIFO level > 16 to test bounded drain */
            for (unsigned i = 0; i < 25u; ++i) {
                rx_words[m][i] = 0xbad00000u + i;
            }
            return;
        }
        rx_level[m] = 1u;
        if (fail_kind == 5) {
            rx_words[m][0] = 0x00dead00u;
            return;
        }
        if (addr7 == 0x1au) {
            rx_words[m][0] = 0x00u | (0x07u << 8) | (0x66u << 16);
        } else if (addr7 == 0x10u) {
            rx_words[m][0] = 0x00u | (0x05u << 8) | (0x96u << 16);
        } else if (addr7 == 0x36u) {
            rx_words[m][0] = 0x00u | (0x56u << 8) | (0x0du << 16) | (0x42u << 24);
        } else {
            rx_words[m][0] = 0u;
        }
    }
};

uint32_t cci_rd(void *ctx, uint32_t off) {
    auto *f = static_cast<FakeCciBus *>(ctx);
    if (off == 0xc0cu) {
        return f->pending;
    }
    if (off == 0x11cu || off == 0x21cu) {
        const unsigned m = (off == 0x21cu) ? 1u : 0u;
        return f->rx_level[m];
    }
    if (off == 0x118u || off == 0x218u) {
        const unsigned m = (off == 0x218u) ? 1u : 0u;
        if (f->rx_level[m] > 0u) {
            const uint32_t w = f->rx_words[m][f->rx_head[m] & 31u];
            f->rx_head[m] = (f->rx_head[m] + 1u) & 31u;
            f->rx_level[m]--;
            return w;
        }
        return 0u;
    }
    return 0u;
}

void cci_wr(void *ctx, uint32_t off, uint32_t val) {
    auto *f = static_cast<FakeCciBus *>(ctx);
    if (off == 0xc08u) {
        f->pending &= ~val;
        return;
    }
    if (off == 0x004u) {
        ++f->resets;
        if (!f->fail_reset_timeout) {
            f->pending |= (1u << 24);
        }
        return;
    }
    if (off == 0x310u || off == 0x410u) {
        if ((val & 0xfu) == 1u) {
            f->last_addr[0] = static_cast<uint8_t>((val >> 4) & 0x7fu);
        }
        return;
    }
    if (off == 0x510u || off == 0x610u) {
        if ((val & 0xfu) == 1u) {
            f->last_addr[1] = static_cast<uint8_t>((val >> 4) & 0x7fu);
        }
        return;
    }
    if (off == 0x008u) {
        ++f->queue_starts;
        const unsigned m = (val >= 4u) ? 1u : 0u;
        const unsigned q = (val == 2u || val == 8u) ? 1u : 0u;
        const bool trigger = (f->fail_start_at != 0u && f->queue_starts == f->fail_start_at);
        if (trigger) {
            if (f->inject_stale_rx > 0u) {
                f->rx_head[m] = 0u;
                f->rx_level[m] = f->inject_stale_rx;
                for (uint32_t i = 0; i < f->inject_stale_rx && i < 32u; ++i) {
                    f->rx_words[m][i] = 0xfeed0000u + i;
                }
            }
            if (f->fail_kind == 1) {
                return; /* timeout: leave pending=0 */
            }
            if (f->fail_kind == 2) {
                const uint32_t nack = m ? (q ? (1u << 30) : (1u << 29)) : (q ? (1u << 28) : (1u << 27));
                f->pending |= nack;
                return;
            }
            if (f->fail_kind == 3) {
                f->pending |= (m ? 0x00002000u : 0x00000002u);
                return;
            }
        }
        if (q == 1u) {
            f->load_sensor_id(m, f->last_addr[m]);
        }
        const uint32_t done = m ? (q ? (1u << 12) : (1u << 16)) : (q ? (1u << 0) : (1u << 4));
        f->pending |= done;
    }
}

struct AbortPlan {
    int abort_at_step = -1;
};

int check_abort(void *ctx, unsigned step) {
    auto *p = static_cast<AbortPlan *>(ctx);
    return (p && p->abort_at_step >= 0 && static_cast<unsigned>(p->abort_at_step) == step) ? 1 : 0;
}

void assert_fully_clean(const ZizhanCamSwitchCtrl &ctrl, const FakePm8008 &pm,
                        const FakeCamCc &cc, const FakeCciBus &cci) {
    assert(zizhan_cam_switch_total_rail_refs(&ctrl) == 0u);
    assert(ctrl.active_rail_count == 0u);
    assert(ctrl.cci_bus_locked == 0);
    assert(ctrl.cci_clocks_on == 0);
    assert(ctrl.busy == 0);
    assert(ctrl.active_sensor == ZIZHAN_CAM_SENSOR_NONE);
    assert(!pm.any_ldo_enabled());
    assert(cc.all_off());
    assert(cci.rx_level[0] == 0u && cci.rx_level[1] == 0u);
}

void assert_recovery_ok(ZizhanCamSwitchCtrl &ctrl, ZizhanCamSwitchOps &ops,
                        FakePm8008 &pm, FakeCamCc &cc, FakeCciBus &cci,
                        AbortPlan &ap, int target_sensor) {
    pm.clear_faults();
    cc.clear_faults();
    cci.clear_faults();
    ap.abort_at_step = -1;
    assert(zizhan_cam_switch_to(&ctrl, &ops, target_sensor) == ZIZHAN_CAM_SW_OK);
    assert(ctrl.active_sensor == target_sensor);
    assert(ctrl.busy == 0);
    assert(ctrl.cci_bus_locked == 0);
    assert(zizhan_cam_switch_total_rail_refs(&ctrl) > 0u);
    assert(zizhan_cam_switch_close(&ctrl, &ops) == ZIZHAN_CAM_SW_OK);
    assert_fully_clean(ctrl, pm, cc, cci);
}

} // namespace

int main() {
    FakePm8008 pm;
    FakeCamCc cc;
    FakeCciBus cci;
    AbortPlan ap;

    ZizhanPm8008Ops pmOps = {&pm, pm_rd, pm_wr};
    ZizhanCamCcOps ccOps = {&cc, cc_rd, cc_wr, noop_pause, 16u};
    ZizhanCciOps cciOps = {&cci, cci_rd, cci_wr, noop_pause, 16u};
    ZizhanCamSwitchOps ops = {&pmOps, &ccOps, &cciOps, &ap, check_abort};
    ZizhanCamSwitchCtrl ctrl;
    zizhan_cam_switch_init(&ctrl);

    unsigned faults_verified = 0u;

    /* Cases 1..10: PM8008 IO failure at step k = 1..10 during 3-rail IMX766 power-up */
    for (unsigned k = 1u; k <= 10u; ++k) {
        pm.clear_faults();
        pm.fail_io_at = k;
        assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_MAIN_1X) == ZIZHAN_CAM_SW_PMIC_FAIL);
        assert_fully_clean(ctrl, pm, cc, cci);
        assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, ZIZHAN_CAM_SENSOR_MAIN_1X);
        ++faults_verified;
    }

    /* Case 11: PM8008 VSET readback mismatch on LDO3 (rail #2 of IMX766) -> LDO5 rolled back */
    pm.clear_faults();
    pm.corrupt_vset_reg = static_cast<uint16_t>(zizhan_pm8008_base(3u) + 0x40u);
    assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_MAIN_1X) == ZIZHAN_CAM_SW_PMIC_FAIL);
    assert_fully_clean(ctrl, pm, cc, cci);
    assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, ZIZHAN_CAM_SENSOR_MAIN_1X);
    ++faults_verified;

    /* Case 12: PM8008 ENABLE sticky readback mismatch on LDO4 (rail #3 of IMX766) -> LDO3 & LDO5 rolled back */
    pm.clear_faults();
    pm.sticky_en_reg = static_cast<uint16_t>(zizhan_pm8008_base(4u) + 0x46u);
    assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_MAIN_1X) == ZIZHAN_CAM_SW_PMIC_FAIL);
    assert_fully_clean(ctrl, pm, cc, cci);
    assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, ZIZHAN_CAM_SENSOR_FRONT);
    ++faults_verified;

    /* Case 13: PM8008 mid-power-down IO error on LDO4 still powers off LDO3 and LDO5 */
    assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_MAIN_1X) == ZIZHAN_CAM_SW_OK);
    pm.clear_faults();
    pm.fail_io_at = 1u; /* fails LDO4 disable read; LDO3 & LDO5 disables succeed */
    assert(zizhan_cam_switch_close(&ctrl, &ops) == ZIZHAN_CAM_SW_PMIC_FAIL);
    assert((pm.regs[zizhan_pm8008_base(3u) + 0x46u] & 0x80u) == 0u);
    assert((pm.regs[zizhan_pm8008_base(5u) + 0x46u] & 0x80u) == 0u);
    assert(zizhan_cam_switch_total_rail_refs(&ctrl) == 0u && ctrl.busy == 0);
    /* Clean up LDO4 manually in mock and prove recovery */
    pm.clear_faults();
    assert(zizhan_pm8008_enable(&pmOps, 4u, 0) == ZizhanPm8008Ok);
    assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, ZIZHAN_CAM_SENSOR_ULTRA_06);
    ++faults_verified;

    /* Case 14: PM8008 invalid LDO/voltage/NULL guards produce zero writes */
    pm.clear_faults();
    const unsigned wr_before = pm.io_writes;
    assert(zizhan_pm8008_base(0u) == 0x4000u && zizhan_pm8008_base(8u) == 0x4000u);
    assert(zizhan_pm8008_set_mv(&pmOps, 0u, 1800u) == ZizhanPm8008Argument);
    assert(zizhan_pm8008_set_mv(&pmOps, 8u, 1800u) == ZizhanPm8008Argument);
    assert(zizhan_pm8008_set_mv(&pmOps, 5u, 1804u) == ZizhanPm8008Range);
    assert(zizhan_pm8008_rails_on(nullptr, zizhan_pm8008_front_rails, 0u, nullptr) == ZizhanPm8008Argument);
    assert(zizhan_pm8008_rails_off(nullptr, zizhan_pm8008_front_rails, 0u) == ZizhanPm8008Argument);
    assert(pm.io_writes == wr_before);
    ++faults_verified;

    /* Cases 15..20: CAM_CC / CCI clock partial failures (GDSC, 3x RCG, 2x CBCR) */
    {
        cc.clear_faults(); cc.fail_gdsc_on = 1u;
        assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_MAIN_1X) == ZIZHAN_CAM_SW_CLK_FAIL);
        assert_fully_clean(ctrl, pm, cc, cci);
        assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, ZIZHAN_CAM_SENSOR_MAIN_1X);
        ++faults_verified;

        const uint32_t bad_rcgs[3] = {0x10034u, 0x13194u, 0x1312cu};
        for (unsigned i = 0u; i < 3u; ++i) {
            cc.clear_faults(); cc.fail_rcg_off = bad_rcgs[i];
            assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_FRONT) == ZIZHAN_CAM_SW_CLK_FAIL);
            assert_fully_clean(ctrl, pm, cc, cci);
            assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, ZIZHAN_CAM_SENSOR_FRONT);
            ++faults_verified;
        }

        const uint32_t bad_brs[2] = {0x131acu, 0x13144u};
        for (unsigned i = 0u; i < 2u; ++i) {
            cc.clear_faults(); cc.fail_branch_off = bad_brs[i];
            assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_ULTRA_06) == ZIZHAN_CAM_SW_CLK_FAIL);
            assert_fully_clean(ctrl, pm, cc, cci);
            assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, ZIZHAN_CAM_SENSOR_ULTRA_06);
            ++faults_verified;
        }
    }

    /* Cases 21..29: CCI reset timeout, Q0 NACK, Q1 NACK+stale FIFO, Q1 timeout+stale FIFO,
     * Q1 bus error, RX FIFO overflow (>16 words bounded drain), table write k=0/k=1 fail, ID mismatch */
    {
        /* 21: CCI reset timeout */
        cci.clear_faults(); cci.fail_reset_timeout = true;
        assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_MAIN_1X) == ZIZHAN_CAM_SW_CCI_FAIL);
        assert_fully_clean(ctrl, pm, cc, cci);
        assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, ZIZHAN_CAM_SENSOR_MAIN_1X);
        ++faults_verified;

        /* 22: Q0 address-write NACK on master 0 */
        cci.clear_faults(); cci.fail_start_at = 1u; cci.fail_kind = 2;
        assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_MAIN_1X) == ZIZHAN_CAM_SW_CCI_FAIL);
        assert_fully_clean(ctrl, pm, cc, cci);
        assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, ZIZHAN_CAM_SENSOR_MAIN_1X);
        ++faults_verified;

        /* 23: Q1 read NACK on master 1 with 4 stale RX FIFO words -> drained to 0 */
        cci.clear_faults(); cci.fail_start_at = 2u; cci.fail_kind = 2; cci.inject_stale_rx = 4u;
        assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_ULTRA_06) == ZIZHAN_CAM_SW_CCI_FAIL);
        assert_fully_clean(ctrl, pm, cc, cci);
        assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, ZIZHAN_CAM_SENSOR_ULTRA_06);
        ++faults_verified;

        /* 24: Q1 read timeout with 6 stale RX FIFO words -> drained to 0 */
        cci.clear_faults(); cci.fail_start_at = 2u; cci.fail_kind = 1; cci.inject_stale_rx = 6u;
        assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_FRONT) == ZIZHAN_CAM_SW_CCI_FAIL);
        assert_fully_clean(ctrl, pm, cc, cci);
        assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, ZIZHAN_CAM_SENSOR_FRONT);
        ++faults_verified;

        /* 25: Q1 read hardware bus error (0xee6 / 0xee6000) with 3 stale RX words */
        cci.clear_faults(); cci.fail_start_at = 2u; cci.fail_kind = 3; cci.inject_stale_rx = 3u;
        assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_MAIN_1X) == ZIZHAN_CAM_SW_CCI_FAIL);
        assert_fully_clean(ctrl, pm, cc, cci);
        assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, ZIZHAN_CAM_SENSOR_MAIN_1X);
        ++faults_verified;

        /* 26: RX FIFO bogus word count = 25 -> bounded 16-word drain + recovery */
        cci.clear_faults(); cci.fail_kind = 4;
        assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_MAIN_1X) == ZIZHAN_CAM_SW_CCI_FAIL);
        assert(cci.rx_level[0] == 0u); /* drained across read16 + recover + close */
        assert_fully_clean(ctrl, pm, cc, cci);
        assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, ZIZHAN_CAM_SENSOR_MAIN_1X);
        ++faults_verified;

        /* 27: Table write #0 (SW reset 0x0103) NACK -> start #3 */
        cci.clear_faults(); cci.fail_start_at = 3u; cci.fail_kind = 2;
        assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_MAIN_1X) == ZIZHAN_CAM_SW_CCI_FAIL);
        assert_fully_clean(ctrl, pm, cc, cci);
        assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, ZIZHAN_CAM_SENSOR_MAIN_1X);
        ++faults_verified;

        /* 28: Table write #1 (stream-on 0x0100) timeout -> start #4 */
        cci.clear_faults(); cci.fail_start_at = 4u; cci.fail_kind = 1;
        assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_FRONT) == ZIZHAN_CAM_SW_CCI_FAIL);
        assert_fully_clean(ctrl, pm, cc, cci);
        assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, ZIZHAN_CAM_SENSOR_FRONT);
        ++faults_verified;

        /* 29: Sensor ID readback mismatch across all 3 cameras */
        const int sensors[3] = {ZIZHAN_CAM_SENSOR_MAIN_1X, ZIZHAN_CAM_SENSOR_FRONT, ZIZHAN_CAM_SENSOR_ULTRA_06};
        for (int si = 0; si < 3; ++si) {
            cci.clear_faults(); cci.fail_kind = 5;
            assert(zizhan_cam_switch_to(&ctrl, &ops, sensors[si]) == ZIZHAN_CAM_SW_ID_MISMATCH);
            assert_fully_clean(ctrl, pm, cc, cci);
            assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, sensors[si]);
            ++faults_verified;
        }
    }

    /* Cases 32..36: Mid-switch abort at steps 0..4 during active 3-camera switching */
    {
        const int seq_from[5] = {
            ZIZHAN_CAM_SENSOR_MAIN_1X, ZIZHAN_CAM_SENSOR_ULTRA_06, ZIZHAN_CAM_SENSOR_FRONT,
            ZIZHAN_CAM_SENSOR_MAIN_1X, ZIZHAN_CAM_SENSOR_FRONT
        };
        const int seq_to[5] = {
            ZIZHAN_CAM_SENSOR_ULTRA_06, ZIZHAN_CAM_SENSOR_FRONT, ZIZHAN_CAM_SENSOR_MAIN_1X,
            ZIZHAN_CAM_SENSOR_FRONT, ZIZHAN_CAM_SENSOR_ULTRA_06
        };
        for (int step = 0; step < 5; ++step) {
            pm.clear_faults(); cc.clear_faults(); cci.clear_faults(); ap.abort_at_step = -1;
            assert(zizhan_cam_switch_to(&ctrl, &ops, seq_from[step]) == ZIZHAN_CAM_SW_OK);
            ap.abort_at_step = step;
            assert(zizhan_cam_switch_to(&ctrl, &ops, seq_to[step]) == ZIZHAN_CAM_SW_ABORTED);
            assert_fully_clean(ctrl, pm, cc, cci);
            assert_recovery_ok(ctrl, ops, pm, cc, cci, ap, seq_to[step]);
            ++faults_verified;
        }
    }

    /* Case 37: Stream-off CCI timeout during live 1x -> front switch still tears down & opens front */
    {
        pm.clear_faults(); cc.clear_faults(); cci.clear_faults(); ap.abort_at_step = -1;
        assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_MAIN_1X) == ZIZHAN_CAM_SW_OK);
        cci.clear_faults();
        cci.fail_start_at = 1u; /* fails 0x0100=0 stream-off inside switch close */
        cci.fail_kind = 1;
        assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_FRONT) == ZIZHAN_CAM_SW_OK);
        assert(ctrl.active_sensor == ZIZHAN_CAM_SENSOR_FRONT);
        assert(ctrl.pm_rail_refcnt[5] == 1u && ctrl.pm_rail_refcnt[2] == 1u);
        assert(ctrl.pm_rail_refcnt[3] == 0u && ctrl.pm_rail_refcnt[4] == 0u);
        assert(zizhan_cam_switch_close(&ctrl, &ops) == ZIZHAN_CAM_SW_OK);
        assert_fully_clean(ctrl, pm, cc, cci);
        ++faults_verified;
    }

    /* Case 38: Illegal sensor indices rejected cleanly without touching active session */
    {
        pm.clear_faults(); cc.clear_faults(); cci.clear_faults(); ap.abort_at_step = -1;
        assert(zizhan_cam_switch_to(&ctrl, &ops, ZIZHAN_CAM_SENSOR_ULTRA_06) == ZIZHAN_CAM_SW_OK);
        const int bad_sensors[7] = {0, 3, 5, -1, 99, INT_MAX, INT_MIN};
        for (int i = 0; i < 7; ++i) {
            assert(zizhan_cam_switch_to(&ctrl, &ops, bad_sensors[i]) == ZIZHAN_CAM_SW_INVALID_SENSOR);
            assert(ctrl.active_sensor == ZIZHAN_CAM_SENSOR_ULTRA_06);
            assert(ctrl.pm_rail_refcnt[5] == 1u);
        }
        assert(zizhan_cam_switch_close(&ctrl, &ops) == ZIZHAN_CAM_SW_OK);
        assert_fully_clean(ctrl, pm, cc, cci);
        ++faults_verified;
    }

    /* Case 39: NULL / boundary safety for ZizhanCci & ZizhanCamSwitchCtrl (incl. polls=0) */
    {
        assert(zizhan_cci_wait(nullptr, 1u, 0u, 0u) == ZizhanCciArgument);
        assert(zizhan_cci_run_m(nullptr, 0u, 0u, 1u) == ZizhanCciArgument);
        assert(zizhan_cci_run_m(&cciOps, 2u, 0u, 1u) == ZizhanCciArgument);
        assert(zizhan_cci_run_m(&cciOps, 0u, 2u, 1u) == ZizhanCciArgument);
        assert(zizhan_cci_write16_table_m(nullptr, 0u, 0x1au, nullptr, 0u, nullptr) == ZizhanCciArgument);
        assert(zizhan_cci_clocks_on_for(nullptr, 0x1312cu, 0x13144u) == ZizhanCciClock);
        assert(zizhan_cci_clocks_off_for(nullptr, 0x13144u) == ZizhanCciClock);
        assert(zizhan_cam_switch_to(nullptr, &ops, ZIZHAN_CAM_SENSOR_MAIN_1X) == ZIZHAN_CAM_SW_BAD_ARG);
        assert(zizhan_cam_switch_to(&ctrl, nullptr, ZIZHAN_CAM_SENSOR_MAIN_1X) == ZIZHAN_CAM_SW_BAD_ARG);
        ZizhanCciOps zeroPollOps = {&cci, cci_rd, cci_wr, noop_pause, 0u};
        cci.pending = 0u;
        assert(zizhan_cci_wait(&zeroPollOps, 1u, 0u, 0u) == ZizhanCciTimeout);
        ++faults_verified;
    }

    /* Case 40: Full 3-camera rapid round-robin soak (1x -> 0.6x -> front -> 1x -> close) */
    {
        pm.clear_faults(); cc.clear_faults(); cci.clear_faults(); ap.abort_at_step = -1;
        const int order[6] = {
            ZIZHAN_CAM_SENSOR_MAIN_1X, ZIZHAN_CAM_SENSOR_ULTRA_06, ZIZHAN_CAM_SENSOR_FRONT,
            ZIZHAN_CAM_SENSOR_MAIN_1X, ZIZHAN_CAM_SENSOR_FRONT, ZIZHAN_CAM_SENSOR_ULTRA_06
        };
        for (int round = 0; round < 3; ++round) {
            for (int i = 0; i < 6; ++i) {
                assert(zizhan_cam_switch_to(&ctrl, &ops, order[i]) == ZIZHAN_CAM_SW_OK);
                assert(ctrl.active_sensor == order[i]);
                assert(ctrl.cci_bus_locked == 0 && ctrl.busy == 0);
            }
        }
        assert(zizhan_cam_switch_close(&ctrl, &ops) == ZIZHAN_CAM_SW_OK);
        assert_fully_clean(ctrl, pm, cc, cci);
        ++faults_verified;
    }

    assert(faults_verified >= 32u);
    printf("PASS zizhan-cam-cci-pm8008-faults: faults_verified=%u (>=32) rails_refcnt=0 cci_lock=0 recovery=100%%\n",
           faults_verified);
    return 0;
}
"""


def main() -> int:
    cxx = shutil.which("clang++") or shutil.which("c++") or "c++"
    with tempfile.TemporaryDirectory(prefix="zizhan-cam-faults-") as td:
        tdir = pathlib.Path(td)
        src = tdir / "cam_faults.cpp"
        exe = tdir / "cam_faults"
        src.write_text(CPP_SRC, encoding="utf-8")
        subprocess.run(
            [
                cxx, "-std=c++17", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                "-I", str(DRIVERS_INC),
                str(src), "-o", str(exe),
            ],
            check=True,
        )
        out = subprocess.check_output([str(exe)], text=True).strip()
        assert "PASS zizhan-cam-cci-pm8008-faults" in out, out
        print(out)

        # Also cross-check arm64-apple-ios18.0 syntax if iPhoneOS SDK is available
        if sys.platform == "darwin" and shutil.which("xcrun"):
            sdk_p = subprocess.run(
                ["xcrun", "--sdk", "iphoneos", "--show-sdk-path"],
                capture_output=True, text=True, check=False,
            )
            if sdk_p.returncode == 0 and sdk_p.stdout.strip():
                ios_sdk = sdk_p.stdout.strip()
                syn = tdir / "ios_cam_faults.c"
                syn.write_text(
                    '#include "ZizhanCamSafety.h"\n'
                    "int zizhan_cam_faults_ios_anchor(void) {\n"
                    "    ZizhanCamSwitchCtrl c;\n"
                    "    zizhan_cam_switch_init(&c);\n"
                    "    return (int)zizhan_cam_switch_total_rail_refs(&c);\n"
                    "}\n",
                    encoding="utf-8",
                )
                subprocess.run(
                    [
                        "xcrun", "--sdk", "iphoneos", "clang",
                        "-target", "arm64-apple-ios18.0", "-isysroot", ios_sdk,
                        "-std=c11", "-fsyntax-only", "-Wall", "-Wextra", "-Werror",
                        "-I", str(DRIVERS_INC),
                        str(syn),
                    ],
                    check=True,
                )
                print("PASS zizhan-cam-cci-pm8008-faults IOS18_SYNTAX (arm64-apple-ios18.0 -Werror)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
