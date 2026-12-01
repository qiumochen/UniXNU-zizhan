/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Exhaustive ASan/UBSan host regression suite for SM8475 Iris2 VPU-01 / VPU-01a (ZizhanVpuPlan.h):
 *   1. MIX Fold 2 hardware truth constants & SM8475 LUCID_OLE vs SM8450 LUCID_EVO PLL0 validation;
 *   2. APPS SMMU IOVA [0x25800000, 0xe0000000), 36-bit PA & <= 7 MiB firmware segment bounds;
 *   3. Write-Combine volatile uint64_t zeroing across aligned & odd offsets (zero bzero/dc zva);
 *   4. HFI Gen2 HFI_CMD_INIT (0x01000001) + LPDDR5 UBWC_CONFIG wire layout, >512 B aggregated
 *      responses, empty-version rejection, 32-bit index wraparound defense & 4 MiB queue wrap;
 *   5. RCG2 shared ROOT_EN/ROOT_OFF hardware simulation, BI_TCXO parking, RO divider protection,
 *      PLL0 reset-bit preservation (PLL_OUT_MASK=0x7u), AXI0 ARES pulse & critical GCC clocks;
 *   6. Full 10-step zizhan_vpu_probe=2 handshake + strict LIFO reverse teardown;
 *   7. Hard invariant enforcement: unmap(0x85700000) MUST precede PAS_AUTH_AND_RESET(9);
 *   8. Step-by-step fault injection across Steps 1..9 (including Step 4 SMMU bad-output anti-leak
 *      & Step 7 NOC LPI handshake before PAS_SHUTDOWN) proving zero resource leaks;
 *   9. VPU-01a refcounted 1500 ms autosuspend, ZizhanSleep forced preemption & 1080p vs 4K gate. */

#include <assert.h>
#include <inttypes.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../../../drivers/PongPower/ZizhanVpuPlan.h"
#include "../../../drivers/PongPower/ZizhanVpuFw.h"

#define MOCK_PLL0_USER_RESERVED 0x01000800u
#define MOCK_PLL0_TEST_RESERVED 0x40000000u

enum MockTraceOp {
    OP_RPMH_ON = 1,
    OP_RPMH_OFF = 2,
    OP_CLOCKS_ON = 3,
    OP_CLOCKS_OFF = 4,
    OP_SMMU_MAP = 5,
    OP_SMMU_UNMAP = 6,
    OP_PAS_INIT = 7,
    OP_PAS_MEM_SETUP = 8,
    OP_WC_MAP = 9,
    OP_FW_WRITE = 10,
    OP_WC_UNMAP = 11,
    OP_PAS_AUTH = 12,
    OP_MP_VIDEO_VAR = 13,
    OP_VIDC_BOOT = 14,
    OP_HFI_INIT = 15,
    OP_RECORD_PASS = 16,
    OP_HFI_PC = 17,
    OP_VIDC_HW_OFF = 18,
    OP_PAS_SHUTDOWN = 19,
    OP_MVS0_OFF = 20,
    OP_VIDC_CTRL_LPI = 21
};

enum MockHfiMode {
    MOCK_HFI_NORMAL = 0,
    MOCK_HFI_AGGREGATED_LARGE = 1, /* single 1056 B (> 512 B) SYS_INIT + caps + IMAGE_VERSION msg */
    MOCK_HFI_MISSING_VERSION = 2,  /* SYS_INIT done, IMAGE_VERSION omitted */
    MOCK_HFI_BLANK_VERSION = 3     /* SYS_INIT done, IMAGE_VERSION payload all spaces/NULs */
};

typedef struct {
    /* Injected failure knobs */
    int fail_at_step;
    int fail_submode;
    int pas_shutdown_ebusy_once;
    int fail_pas_shutdown_always;
    int rcg_root_off_timeout;
    int rcg_cmd_update_timeout;
    int force_cbcr_fsm_override;
    uint32_t forced_cbcr_fsm_bits;
    int force_core_power_off;
    int fail_dbg_lpi_mode;
    int fail_smmu_unmap;
    int fail_teardown_smmu_lock;
    uint32_t override_sfr_iova;

    /* Simulated MMIO register banks */
    uint32_t gcc_regs[0x40 / 4];
    uint32_t vcc_regs[ZIZHAN_VPU_VIDEO_CC_SIZE / 4];
    uint32_t vidc_regs[ZIZHAN_VPU_VIDC_SIZE / 4];

    /* Simulated 4 MiB UC queue + SFR memory and 7 MiB carveout memory */
    uint8_t *uc_mem;
    uint8_t *carveout_mem;

    /* Live resource counters, clock invariants & Stage-2 XPU simulation */
    int rpmh_votes;              /* 0 = released, 3 = mmcx + mxc + MM0 held */
    int gcc_critical_on;         /* GCC_VIDEO_AHB_CLK + GCC_VIDEO_XO_CLK (0..2) */
    int gcc_critical_touched;    /* 1 once Step 3 enabled critical GCC clocks */
    int gcc_axi0_on;             /* GCC_VIDEO_AXI0_CLK (0..1, must return to 0 on off) */
    int pll0_locked;
    uint32_t pll0_user_ctl_at_enable;
    uint32_t pll0_test_ctl_at_enable;
    int pll0_user_ctl_zero_writes;
    int pll0_test_ctl_writes;
    int div_ro_writes;           /* Writes to RO MVS0C_DIV2 (0x806c) or MVS0_DIV (0x80b8) */
    uint32_t rcg_active_cfg;
    int rcg_switch_count;
    int rcg_switched_to_pll0;
    int rcg_parked_to_tcxo;

    /* AXI0 ARES pulse & MVS0C power-up ordering */
    uint32_t clk_seq;
    uint32_t mvs0c_on_seq;
    uint32_t axi0_ares_assert_seq;
    uint32_t axi0_ares_deassert_seq;
    uint32_t axi0_clk_en_seq;
    int axi0_ares_phase;         /* 0=idle, 1=ARES=1, 2=waited>=1ms, 3=ARES=0, 4=waited>=1ms */
    uint32_t axi0_ares_assert_delay_us;
    uint32_t axi0_ares_deassert_delay_us;
    uint32_t gcc_delay_10us_count;

    int mvs0c_gdsc_on;
    int mvs0_gdsc_on;
    int smmu_lock_depth;
    int smmu_cb_mapped;
    int smmu_unmap_calls;
    int pas_stage2_open;         /* 1 between PAS_INIT_IMAGE and PAS_AUTH_AND_RESET */
    int pas_active;
    int wc_mappings;
    int xpu_violation;
    int mp_video_configured;
    int vidc_running;
    int vcodec_idle_polls;
    int mvp_noc_resets;
    int ahb_bridge_sync_step;
    int dbg_lpi_step;
    int qns4pdxfifo_step;
    int noc_lpi_handshakes;
    int pas_auth_calls;
    int pas_shutdown_calls;

    /* Sequence tracking */
    uint32_t seq;
    uint32_t wc_map_seq;
    uint32_t fw_write_seq;
    uint32_t wc_unmap_seq;
    uint32_t pas_auth_seq;
    int trace[64];
    uint32_t trace_len;

    /* Simulated HFI firmware behavior */
    int hfi_mode;
    const char *fw_banner;
    const char *sfr_crash_reason;
} MockHw;

static void trace_push(MockHw *m, int op) {
    assert(m->trace_len < (uint32_t)(sizeof(m->trace) / sizeof(m->trace[0])));
    m->trace[m->trace_len++] = op;
}

static void mock_hw_init(MockHw *m) {
    memset(m, 0, sizeof(*m));
    m->uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
    m->carveout_mem = (uint8_t *)malloc((size_t)ZIZHAN_VPU_REGION_SIZE);
    assert(m->uc_mem != NULL && m->carveout_mem != NULL);
    memset(m->carveout_mem, 0xa5, (size_t)ZIZHAN_VPU_REGION_SIZE);

    /* Initial hardware reset state: clocks gated (CLK_OFF=1), HWCG preset on GCC_VIDEO_AHB/AXI0
     * and VIDEO_CC_MVS0_CBCR, GDSCs collapsed (SW_COLLAPSE=1), shared MVS0 RCG root off
     * (ROOT_OFF=1) on BI_TCXO (cfg=1u), RO dividers at /3 & /2, and PLL0 reset bits populated. */
    m->gcc_regs[ZIZHAN_VPU_GCC_OFF_AHB_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF | ZIZHAN_VPU_CBCR_HWCG;
    m->gcc_regs[ZIZHAN_VPU_GCC_OFF_AXI0_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF | ZIZHAN_VPU_CBCR_HWCG;
    m->gcc_regs[ZIZHAN_VPU_GCC_OFF_XO_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF;

    m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_USER_CTL / 4u] = MOCK_PLL0_USER_RESERVED;
    m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_TEST_CTL / 4u] = MOCK_PLL0_TEST_RESERVED;
    m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR / 4u] = ZIZHAN_VPU_RCGR_ROOT_OFF;
    m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CFG_RCGR / 4u] = ZIZHAN_VPU_RCGR_CFG_TCXO_DIV1;
    m->rcg_active_cfg = ZIZHAN_VPU_RCGR_CFG_TCXO_DIV1;
    m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0C_GDSCR / 4u] = ZIZHAN_VPU_GDSCR_SW_COLLAPSE;
    m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_GDSCR / 4u] = ZIZHAN_VPU_GDSCR_SW_COLLAPSE;
    m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF;
    m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF | ZIZHAN_VPU_CBCR_HWCG;
    m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0C_DIV2 / 4u] = 2u; /* RO /3 */
    m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_DIV / 4u] = 1u;  /* RO /2 */

    m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_INTR_MASK / 4u] = 0xffffffffu;
    m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CORE_CLOCK_CONFIG / 4u] = 0x11u;
    for (uint32_t p = 0u; p < ZIZHAN_VPU_VPP_PIPES; ++p) {
        m->vidc_regs[(ZIZHAN_VPU_REG_VCODEC_SS_IDLE0 + 4u * p) / 4u] = ZIZHAN_VPU_VCODEC_SS_IDLE_BIT;
    }
    m->fw_banner = "QC_IMAGE_VERSION_STRING=VIDEO.VPU20_4V.1.0-00123-SM8475-1";
}

static void mock_hw_destroy(MockHw *m) {
    free(m->uc_mem);
    free(m->carveout_mem);
    m->uc_mem = NULL;
    m->carveout_mem = NULL;
}

static uint32_t mock_gcc_read(void *ctx, uint32_t off) {
    MockHw *m = (MockHw *)ctx;
    assert((off & 3u) == 0u && off < sizeof(m->gcc_regs));
    return m->gcc_regs[off / 4u];
}

static void mock_gcc_write(void *ctx, uint32_t off, uint32_t val) {
    MockHw *m = (MockHw *)ctx;
    assert((off & 3u) == 0u && off < sizeof(m->gcc_regs));
    const uint32_t prev = m->gcc_regs[off / 4u];

    if (off == ZIZHAN_VPU_GCC_OFF_AHB_CBCR || off == ZIZHAN_VPU_GCC_OFF_XO_CBCR) {
        const int was_en = (prev & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u;
        const int now_en = (val & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u;
        if (m->force_cbcr_fsm_override) {
            val = (val & ~ZIZHAN_VPU_CBCR_FSM_STATUS_MASK) | m->forced_cbcr_fsm_bits;
        } else if (now_en && ((val & ZIZHAN_VPU_CBCR_HWCG) == 0u || m->vidc_running != 0)) {
            val &= ~ZIZHAN_VPU_CBCR_CLK_OFF;
        } else {
            val |= ZIZHAN_VPU_CBCR_CLK_OFF;
        }
        if (!was_en && now_en) {
            m->gcc_critical_on++;
            m->gcc_critical_touched = 1;
        } else if (was_en && !now_en) {
            m->gcc_critical_on--;
        }
    } else if (off == ZIZHAN_VPU_GCC_OFF_AXI0_CBCR) {
        const int was_ares = (prev & ZIZHAN_VPU_CBCR_ARES) != 0u;
        const int now_ares = (val & ZIZHAN_VPU_CBCR_ARES) != 0u;
        const int was_en = (prev & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u;
        const int now_en = (val & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u;

        if (!was_ares && now_ares) {
            assert(!now_en);
            assert(m->mvs0c_gdsc_on == 1);
            m->axi0_ares_assert_seq = ++m->clk_seq;
            m->axi0_ares_phase = 1;
            m->axi0_ares_assert_delay_us = 0u;
            m->axi0_ares_deassert_delay_us = 0u;
        } else if (was_ares && !now_ares) {
            assert(m->axi0_ares_phase == 2);
            m->axi0_ares_deassert_seq = ++m->clk_seq;
            m->axi0_ares_phase = 3;
        }

        if (now_en && ((val & ZIZHAN_VPU_CBCR_HWCG) == 0u || m->vidc_running != 0)) {
            val &= ~ZIZHAN_VPU_CBCR_CLK_OFF;
        } else {
            val |= ZIZHAN_VPU_CBCR_CLK_OFF;
        }
        if (!was_en && now_en) {
            assert(!now_ares);
            assert(m->axi0_ares_phase == 4);
            assert(m->mvs0c_gdsc_on == 1);
            m->axi0_clk_en_seq = ++m->clk_seq;
            m->gcc_axi0_on = 1;
        } else if (was_en && !now_en) {
            m->gcc_axi0_on = 0;
        }
    }
    m->gcc_regs[off / 4u] = val;
}

static void mock_gcc_delay_us(void *ctx, uint32_t us) {
    MockHw *m = (MockHw *)ctx;
    if (us == 10u) {
        m->gcc_delay_10us_count++;
    }
    if (m->axi0_ares_phase == 1 && us >= 1000u) {
        m->axi0_ares_assert_delay_us += us;
        m->axi0_ares_phase = 2;
    } else if (m->axi0_ares_phase == 3 && us >= 1000u) {
        m->axi0_ares_deassert_delay_us += us;
        m->axi0_ares_phase = 4;
    }
}

static uint32_t mock_vcc_read(void *ctx, uint32_t off) {
    MockHw *m = (MockHw *)ctx;
    assert((off & 3u) == 0u && off < ZIZHAN_VPU_VIDEO_CC_SIZE);
    assert(m->rpmh_votes == 3);
    assert(m->gcc_critical_on == 2);
    return m->vcc_regs[off / 4u];
}

static void mock_vcc_refresh_rcg_root_off(MockHw *m) {
    const uint32_t cmd = m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR / 4u];
    const int root_en = (cmd & ZIZHAN_VPU_RCGR_ROOT_EN) != 0u;
    const int downstream_on =
        ((m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR / 4u] & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u) ||
        ((m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR / 4u] & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u);
    if (root_en && !m->rcg_root_off_timeout) {
        m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR / 4u] &= ~ZIZHAN_VPU_RCGR_ROOT_OFF;
    } else if (!downstream_on) {
        m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR / 4u] |= ZIZHAN_VPU_RCGR_ROOT_OFF;
    }
}

static void mock_vcc_write(void *ctx, uint32_t off, uint32_t val) {
    MockHw *m = (MockHw *)ctx;
    assert((off & 3u) == 0u && off < ZIZHAN_VPU_VIDEO_CC_SIZE);
    assert(m->rpmh_votes == 3);
    assert(m->gcc_critical_on == 2);

    /* Hardware RO dividers (clk_regmap_div_ro_ops): record illegal writes and keep preset value */
    if (off == ZIZHAN_VPU_VIDEO_CC_MVS0C_DIV2 || off == ZIZHAN_VPU_VIDEO_CC_MVS0_DIV) {
        m->div_ro_writes++;
        return;
    }
    if (off == ZIZHAN_VPU_PLL0_OFF_USER_CTL && val == 0u) {
        m->pll0_user_ctl_zero_writes++;
    }
    if (off == ZIZHAN_VPU_PLL0_OFF_TEST_CTL) {
        m->pll0_test_ctl_writes++;
    }

    if (off == ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR) {
        const uint32_t prev = m->vcc_regs[off / 4u];
        uint32_t next = (val & ~ZIZHAN_VPU_RCGR_ROOT_OFF) | (prev & ZIZHAN_VPU_RCGR_ROOT_OFF);
        if ((val & ZIZHAN_VPU_RCGR_CMD_UPDATE) != 0u) {
            const uint32_t target_cfg =
                m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CFG_RCGR / 4u] & ZIZHAN_VPU_RCGR_CFG_MASK;
            const uint32_t src_sel = (target_cfg >> 8) & 7u;
            const int pll0_out_live =
                m->pll0_locked &&
                ((m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_MODE / 4u] & ZIZHAN_VPU_PLL_OUTCTRL) != 0u) &&
                ((m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_USER_CTL / 4u] & ZIZHAN_VPU_PLL_OUT_MASK) ==
                 ZIZHAN_VPU_PLL_OUT_MASK);
            const int parent_live = (src_sel == 0u) ? 1 : (src_sel == 1u && pll0_out_live);
            const int root_ready =
                ((prev & ZIZHAN_VPU_RCGR_ROOT_EN) != 0u) &&
                ((prev & ZIZHAN_VPU_RCGR_ROOT_OFF) == 0u) &&
                ((val & ZIZHAN_VPU_RCGR_ROOT_EN) != 0u);
            if (root_ready && parent_live && !m->rcg_cmd_update_timeout) {
                next &= ~ZIZHAN_VPU_RCGR_CMD_UPDATE;
                m->rcg_active_cfg = target_cfg;
                m->rcg_switch_count++;
                if (target_cfg == ZIZHAN_VPU_RCGR_CFG_PLL0_DIV1) {
                    m->rcg_switched_to_pll0++;
                } else if (target_cfg == ZIZHAN_VPU_RCGR_CFG_TCXO_DIV1) {
                    m->rcg_parked_to_tcxo++;
                }
            } else {
                /* Real RCG2 hardware leaves CMD_UPDATE stuck at 1 if ROOT_EN was not asserted
                 * and polled to ROOT_OFF == 0 beforehand, or if the target parent clock is dead! */
                next |= ZIZHAN_VPU_RCGR_CMD_UPDATE;
            }
        }
        m->vcc_regs[off / 4u] = next;
        mock_vcc_refresh_rcg_root_off(m);
        return;
    }

    m->vcc_regs[off / 4u] = val;

    if (off == ZIZHAN_VPU_PLL0_OFF_MODE) {
        if ((val & ZIZHAN_VPU_PLL_OUTCTRL) != 0u) {
            m->pll0_user_ctl_at_enable = m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_USER_CTL / 4u];
            m->pll0_test_ctl_at_enable = m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_TEST_CTL / 4u];
        }
    } else if (off == ZIZHAN_VPU_PLL0_OFF_OPMODE) {
        if (val == ZIZHAN_VPU_PLL_OPMODE_RUN) {
            if (!(m->fail_at_step == ZIZHAN_VPU_STEP_3_CLOCKS_GDSCS && m->fail_submode == 0)) {
                /* Verify exact SM8475 LUCID_OLE tuning before locking! */
                assert(m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_L_VAL / 4u] == ZIZHAN_VPU_PLL0_L_PROGRAMMED);
                assert(m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_CONFIG_CTL / 4u] == ZIZHAN_VPU_PLL0_CONFIG_CTL);
                assert(m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_CONFIG_CTL_U / 4u] == ZIZHAN_VPU_PLL0_CONFIG_CTL_HI);
                assert(m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_CONFIG_CTL_U1 / 4u] == ZIZHAN_VPU_PLL0_CONFIG_CTL_HI1);
                assert(m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_TEST_CTL_U / 4u] == ZIZHAN_VPU_PLL0_TEST_CTL_HI);
                assert(m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_TEST_CTL_U1 / 4u] == ZIZHAN_VPU_PLL0_TEST_CTL_HI1);
                assert(m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_TEST_CTL_U2 / 4u] == ZIZHAN_VPU_PLL0_TEST_CTL_HI2);
                assert(m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_USER_CTL_U / 4u] == ZIZHAN_VPU_PLL0_USER_CTL_HI);
                m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_MODE / 4u] |= ZIZHAN_VPU_PLL_LOCK_DET;
                m->pll0_locked = 1;
            }
        } else {
            if (m->pll0_locked) {
                /* MVS0_RCG MUST already be parked back on BI_TCXO before stopping PLL0! */
                assert(m->rcg_active_cfg == ZIZHAN_VPU_RCGR_CFG_TCXO_DIV1);
            }
            m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_MODE / 4u] &= ~ZIZHAN_VPU_PLL_LOCK_DET;
            m->pll0_locked = 0;
        }
    } else if (off == ZIZHAN_VPU_VIDEO_CC_MVS0C_GDSCR) {
        if ((val & ZIZHAN_VPU_GDSCR_SW_COLLAPSE) == 0u) {
            m->vcc_regs[off / 4u] = val | ZIZHAN_VPU_GDSCR_PWR_ON;
            if (!m->mvs0c_gdsc_on) {
                m->mvs0c_gdsc_on = 1;
                m->mvs0c_on_seq = ++m->clk_seq;
                trace_push(m, OP_CLOCKS_ON);
            }
        } else {
            assert(!m->mvs0_gdsc_on);
            assert(!m->gcc_axi0_on);
            assert(!m->pll0_locked);
            assert(m->rcg_active_cfg == ZIZHAN_VPU_RCGR_CFG_TCXO_DIV1);
            m->vcc_regs[off / 4u] = val & ~ZIZHAN_VPU_GDSCR_PWR_ON;
            if (m->mvs0c_gdsc_on) {
                m->mvs0c_gdsc_on = 0;
                trace_push(m, OP_CLOCKS_OFF);
            }
        }
    } else if (off == ZIZHAN_VPU_VIDEO_CC_MVS0_GDSCR) {
        if ((val & ZIZHAN_VPU_GDSCR_SW_COLLAPSE) == 0u) {
            if (!(m->fail_at_step == ZIZHAN_VPU_STEP_3_CLOCKS_GDSCS && m->fail_submode == 1)) {
                m->vcc_regs[off / 4u] = val | ZIZHAN_VPU_GDSCR_PWR_ON;
                m->mvs0_gdsc_on = 1;
                if (m->force_core_power_off) {
                    /* Leave bit 0 set while BIT(1) == 0 to verify exact BIT(1) mask! */
                    m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CORE_POWER_STATUS / 4u] = 0x1u;
                } else {
                    m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CORE_POWER_STATUS / 4u] |=
                        ZIZHAN_VPU_CORE_POWER_MVS0_ON;
                }
            }
        } else {
            assert((m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR / 4u] & ZIZHAN_VPU_CBCR_CLK_ENABLE) == 0u);
            m->vcc_regs[off / 4u] = val & ~ZIZHAN_VPU_GDSCR_PWR_ON;
            m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CORE_POWER_STATUS / 4u] &= ~ZIZHAN_VPU_CORE_POWER_MVS0_ON;
            if (m->mvs0_gdsc_on) {
                m->mvs0_gdsc_on = 0;
                trace_push(m, OP_MVS0_OFF);
            }
        }
    } else if (off == ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR || off == ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR) {
        const int now_en = (val & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u;
        if (m->force_cbcr_fsm_override) {
            m->vcc_regs[off / 4u] = (val & ~ZIZHAN_VPU_CBCR_FSM_STATUS_MASK) | m->forced_cbcr_fsm_bits;
        } else if (now_en && ((val & ZIZHAN_VPU_CBCR_HWCG) == 0u || m->vidc_running != 0)) {
            m->vcc_regs[off / 4u] = val & ~ZIZHAN_VPU_CBCR_CLK_OFF;
        } else {
            m->vcc_regs[off / 4u] = val | ZIZHAN_VPU_CBCR_CLK_OFF;
        }
        mock_vcc_refresh_rcg_root_off(m);
    }
}

static void mock_fw_push_msg(MockHw *m, const uint8_t *msg, uint32_t msg_sz) {
    volatile struct qcom_iris_queue_table *tbl = (volatile struct qcom_iris_queue_table *)(uintptr_t)m->uc_mem;
    volatile struct qcom_iris_queue_header *h = &tbl->q_hdr[ZIZHAN_IRIS_MSG_Q];
    uint8_t *ring = m->uc_mem + zizhan_vpu_queue_offset(ZIZHAN_IRIS_MSG_Q);
    const uint32_t wr_byte = h->write_idx * 4u;
    uint32_t next_wr = wr_byte + msg_sz;
    if (next_wr < ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE) {
        memcpy(ring + wr_byte, msg, msg_sz);
    } else {
        const uint32_t first = ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE - wr_byte;
        memcpy(ring + wr_byte, msg, first);
        memcpy(ring, msg + first, msg_sz - first);
        next_wr = msg_sz - first;
    }
    h->write_idx = next_wr / 4u;
    m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] |= ZIZHAN_VPU_WRAPPER_INTR_A2H;
}

static uint32_t build_aggregated_sys_init_and_ver(uint8_t *dst, uint32_t cap, const char *banner) {
    /* 32 B header + 32 B CMD_INIT + 20 * 36 B info props (720 B) + 272 B IMAGE_VERSION = 1056 B (> 512 B) */
    const uint32_t ver_payload = 240u;
    const uint32_t ver_pkt_sz = 32u + ver_payload;
    const uint32_t num_info = 20u;
    const uint32_t total = 32u + 32u + num_info * 36u + ver_pkt_sz;
    assert(total == 1056u && total <= cap);
    memset(dst, 0, total);
    zizhan_vpu_hfi_write_header(dst, total, 0u, 20u, 2u + num_info);

    uint32_t off = 32u;
    off += zizhan_vpu_hfi_write_packet_u32(
        dst + off, ZIZHAN_HFI_CMD_INIT, ZIZHAN_HFI_FW_FLAGS_SUCCESS,
        ZIZHAN_HFI_PAYLOAD_NONE, 0u, 20u, 0, 0u);
    for (uint32_t i = 0u; i < num_info; ++i) {
        off += zizhan_vpu_hfi_write_packet_u32(
            dst + off, 0x03000100u + i, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
            ZIZHAN_HFI_PAYLOAD_U32, 0u, 21u + i, 1, 0x1000u + i);
    }
    zizhan_vpu_le32_put(dst + off + 0x00u, ver_pkt_sz);
    zizhan_vpu_le32_put(dst + off + 0x04u, ZIZHAN_HFI_PROP_IMAGE_VERSION);
    zizhan_vpu_le32_put(dst + off + 0x08u, ZIZHAN_HFI_FW_FLAGS_INFORMATION);
    zizhan_vpu_le32_put(dst + off + 0x0cu, ZIZHAN_HFI_PAYLOAD_STRING);
    zizhan_vpu_le32_put(dst + off + 0x10u, 0u);
    zizhan_vpu_le32_put(dst + off + 0x14u, 99u);
    if (banner != NULL) {
        const size_t blen = strlen(banner);
        memcpy(dst + off + 32u, banner, blen < ver_payload ? blen : ver_payload);
    }
    off += ver_pkt_sz;
    assert(off == total);
    return total;
}

static void mock_fw_process_cmdq(MockHw *m) {
    volatile struct qcom_iris_queue_table *tbl = (volatile struct qcom_iris_queue_table *)(uintptr_t)m->uc_mem;
    volatile struct qcom_iris_queue_header *ch = &tbl->q_hdr[ZIZHAN_IRIS_CMD_Q];
    const uint8_t *ring = m->uc_mem + zizhan_vpu_queue_offset(ZIZHAN_IRIS_CMD_Q);

    while (ch->read_idx != ch->write_idx) {
        const uint32_t rd_byte = ch->read_idx * 4u;
        const uint32_t sz = zizhan_vpu_le32_get(ring + rd_byte);
        assert(sz >= 64u && (sz & 3u) == 0u);
        uint8_t pkt_buf[512];
        assert(sz <= sizeof(pkt_buf));
        if (rd_byte + sz <= ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE) {
            memcpy(pkt_buf, ring + rd_byte, sz);
            ch->read_idx = ((rd_byte + sz) == ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE) ? 0u : ((rd_byte + sz) / 4u);
        } else {
            const uint32_t first = ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE - rd_byte;
            memcpy(pkt_buf, ring + rd_byte, first);
            memcpy(pkt_buf + first, ring, sz - first);
            ch->read_idx = (sz - first) / 4u;
        }
        assert(zizhan_vpu_hfi_validate_message(pkt_buf, sz) == 1);

        const uint32_t first_type = zizhan_vpu_le32_get(pkt_buf + 32u + 4u);
        if (first_type == ZIZHAN_HFI_CMD_INIT) {
            trace_push(m, OP_HFI_INIT);
            if (m->sfr_crash_reason) {
                uint8_t *sfr = m->uc_mem + ZIZHAN_IRIS_SFR_OFFSET;
                const size_t slen = strlen(m->sfr_crash_reason);
                zizhan_vpu_le32_put(sfr, (uint32_t)(4u + slen + 1u));
                memcpy(sfr + 4u, m->sfr_crash_reason, slen + 1u);
            }
            if (m->fail_at_step == ZIZHAN_VPU_STEP_8_HFI_SYS_INIT) {
                if (m->fail_submode == 1) {
                    /* Send HFI system error packet */
                    uint8_t resp[64];
                    zizhan_vpu_hfi_write_header(resp, 64u, 0u, 10u, 1u);
                    (void)zizhan_vpu_hfi_write_packet_u32(
                        resp + 32u, ZIZHAN_HFI_SYS_ERROR_WD_TIMEOUT,
                        ZIZHAN_HFI_FW_FLAGS_SYSTEM_ERROR, ZIZHAN_HFI_PAYLOAD_NONE, 0u, 10u, 0, 0u);
                    mock_fw_push_msg(m, resp, 64u);
                }
                /* submode == 0 drops response to trigger bounded timeout */
                continue;
            }
            if (m->hfi_mode == MOCK_HFI_AGGREGATED_LARGE) {
                uint8_t big[1056];
                const uint32_t big_sz = build_aggregated_sys_init_and_ver(big, sizeof(big), m->fw_banner);
                mock_fw_push_msg(m, big, big_sz);
                continue;
            }
            uint8_t resp[64];
            zizhan_vpu_hfi_write_header(resp, 64u, 0u, 10u, 1u);
            (void)zizhan_vpu_hfi_write_packet_u32(
                resp + 32u, ZIZHAN_HFI_CMD_INIT, ZIZHAN_HFI_FW_FLAGS_SUCCESS,
                ZIZHAN_HFI_PAYLOAD_NONE, 0u, 10u, 0, 0u);
            mock_fw_push_msg(m, resp, 64u);
        } else if (first_type == ZIZHAN_HFI_PROP_IMAGE_VERSION) {
            if (m->fail_at_step == ZIZHAN_VPU_STEP_8_HFI_SYS_INIT ||
                m->hfi_mode == MOCK_HFI_AGGREGATED_LARGE ||
                m->hfi_mode == MOCK_HFI_MISSING_VERSION) {
                continue;
            }
            uint8_t resp[192];
            memset(resp, 0, sizeof(resp));
            const uint32_t payload_sz = 128u;
            const uint32_t pkt_sz = 32u + payload_sz;
            const uint32_t msg_sz = 32u + pkt_sz;
            zizhan_vpu_hfi_write_header(resp, msg_sz, 0u, 11u, 1u);
            zizhan_vpu_le32_put(resp + 32u + 0x00u, pkt_sz);
            zizhan_vpu_le32_put(resp + 32u + 0x04u, ZIZHAN_HFI_PROP_IMAGE_VERSION);
            zizhan_vpu_le32_put(resp + 32u + 0x08u, ZIZHAN_HFI_FW_FLAGS_INFORMATION);
            zizhan_vpu_le32_put(resp + 32u + 0x0cu, ZIZHAN_HFI_PAYLOAD_STRING);
            zizhan_vpu_le32_put(resp + 32u + 0x10u, 0u);
            zizhan_vpu_le32_put(resp + 32u + 0x14u, 11u);
            if (m->hfi_mode == MOCK_HFI_BLANK_VERSION) {
                memset(resp + 64u, ' ', 16u);
            } else {
                const size_t blen = strlen(m->fw_banner);
                memcpy(resp + 64u, m->fw_banner, blen < payload_sz ? blen : payload_sz);
            }
            mock_fw_push_msg(m, resp, msg_sz);
        } else if (first_type == ZIZHAN_HFI_CMD_POWER_COLLAPSE) {
            trace_push(m, OP_HFI_PC);
            m->vidc_regs[ZIZHAN_VPU_REG_CTRL_STATUS / 4u] |= ZIZHAN_VPU_CTRL_PC_READY;
            m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_TZ_CPU_STATUS / 4u] |= 1u;
        }
    }
}

static int mock_vidc_is_core_domain(uint32_t off) {
    return (off < 0x1f000u || (off >= 0x20000u && off < 0xa0000u)) ? 1 : 0;
}

static uint32_t mock_vidc_read(void *ctx, uint32_t off) {
    MockHw *m = (MockHw *)ctx;
    assert((off & 3u) == 0u && off < ZIZHAN_VPU_VIDC_SIZE);
    assert(m->mvs0c_gdsc_on == 1);
    assert((m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR / 4u] & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u);
    if (mock_vidc_is_core_domain(off)) {
        /* [P0-2] Reading MVS0 core registers (e.g. VCODEC_SS_IDLE0..3 at 0x00070..0x0007c)
         * when MVS0 GDSC or WRAPPER_CORE_POWER_STATUS BIT(1) is off triggers a fatal AHB SError! */
        assert(m->mvs0_gdsc_on == 1);
        assert((m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR / 4u] & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u);
        assert((m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CORE_POWER_STATUS / 4u] &
                ZIZHAN_VPU_CORE_POWER_MVS0_ON) != 0u);
    }
    if (off >= ZIZHAN_VPU_REG_VCODEC_SS_IDLE0 &&
        off < ZIZHAN_VPU_REG_VCODEC_SS_IDLE0 + 4u * ZIZHAN_VPU_VPP_PIPES) {
        m->vcodec_idle_polls++;
    } else if (off == ZIZHAN_VPU_REG_WRAPPER_DBG_LPI_STATUS) {
        const uint32_t st_val = m->vidc_regs[off / 4u];
        if (m->dbg_lpi_step == 1 && st_val == ZIZHAN_VPU_DBG_LPI_BITS) {
            m->dbg_lpi_step = 2;
        } else if (m->dbg_lpi_step == 3 && st_val == 0u) {
            m->dbg_lpi_step = 4;
        }
    }
    return m->vidc_regs[off / 4u];
}

static void mock_vidc_write(void *ctx, uint32_t off, uint32_t val) {
    MockHw *m = (MockHw *)ctx;
    assert((off & 3u) == 0u && off < ZIZHAN_VPU_VIDC_SIZE);
    assert(m->mvs0c_gdsc_on == 1);
    assert((m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR / 4u] & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u);
    if (mock_vidc_is_core_domain(off)) {
        assert(m->mvs0_gdsc_on == 1);
        assert((m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR / 4u] & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u);
        assert((m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CORE_POWER_STATUS / 4u] &
                ZIZHAN_VPU_CORE_POWER_MVS0_ON) != 0u);
    }
    m->vidc_regs[off / 4u] = val;

    if (off == ZIZHAN_VPU_REG_CTRL_INIT && val == 1u) {
        assert(m->pas_active == 1 && m->mp_video_configured == 1 && m->wc_mappings == 0);
        assert(m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CORE_CLOCK_CONFIG / 4u] == 0u);
        if (m->fail_at_step == ZIZHAN_VPU_STEP_7_CP_AND_PRESET && m->fail_submode == 1) {
            m->vidc_regs[ZIZHAN_VPU_REG_CTRL_STATUS / 4u] = ZIZHAN_VPU_CTRL_ERROR_INVALID_UC;
        } else if (m->fail_at_step == ZIZHAN_VPU_STEP_7_CP_AND_PRESET && m->fail_submode == 2) {
            m->vidc_regs[ZIZHAN_VPU_REG_CTRL_STATUS / 4u] = 0u; /* timeout */
        } else {
            m->vidc_regs[ZIZHAN_VPU_REG_CTRL_STATUS / 4u] = 0x1u | ZIZHAN_VPU_CTRL_IDLE_MSG;
            m->vidc_running = 1;
            trace_push(m, OP_VIDC_BOOT);
        }
    } else if (off == ZIZHAN_VPU_REG_CPU_CS_A2HSOFTINTCLR && val == 1u) {
        m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] = 0u;
    } else if (off == ZIZHAN_VPU_REG_CPU_IC_SOFTINT && val == 1u) {
        mock_fw_process_cmdq(m);
    } else if (off == ZIZHAN_VPU_REG_AON_MVP_NOC_RESET_REQ) {
        assert(m->mvs0_gdsc_on == 1);
        m->vidc_regs[ZIZHAN_VPU_REG_AON_MVP_NOC_RESET_ACK / 4u] = val;
        if (val == ZIZHAN_VPU_VIDEO_NOC_RESET_BITS) {
            m->mvp_noc_resets++;
        }
    } else if (off == ZIZHAN_VPU_REG_CPU_CS_AHB_BRIDGE_SYNC_RESET) {
        assert(m->mvs0_gdsc_on == 1);
        if (val == 0x3u && m->ahb_bridge_sync_step == 0) {
            m->ahb_bridge_sync_step = 1;
        } else if (val == 0x2u && m->ahb_bridge_sync_step == 1) {
            m->ahb_bridge_sync_step = 2;
        } else if (val == 0x0u && m->ahb_bridge_sync_step == 2) {
            m->ahb_bridge_sync_step = 3;
            m->vidc_running = 0;
            trace_push(m, OP_VIDC_HW_OFF);
        }
    } else if (off == ZIZHAN_VPU_REG_AON_MVP_NOC_LPI_CTRL) {
        /* [P0-2] Phase 2 controller NOC LPI MUST run strictly AFTER PAS_SHUTDOWN(9) and AFTER
         * MVS0_CBCR + MVS0_GDSCR are turned off! */
        assert(m->pas_shutdown_calls >= 1 || m->pas_auth_seq == 0u);
        assert(!m->mvs0_gdsc_on);
        assert((m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR / 4u] & ZIZHAN_VPU_CBCR_CLK_ENABLE) == 0u);
        m->vidc_regs[ZIZHAN_VPU_REG_AON_MVP_NOC_LPI_STATUS / 4u] = val & 1u;
    } else if (off == ZIZHAN_VPU_REG_WRAPPER_CPU_NOC_LPI_CTRL) {
        assert(m->pas_shutdown_calls >= 1 || m->pas_auth_seq == 0u);
        assert(!m->mvs0_gdsc_on);
        assert((m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR / 4u] & ZIZHAN_VPU_CBCR_CLK_ENABLE) == 0u);
        m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CPU_NOC_LPI_STATUS / 4u] = val & 1u;
    } else if (off == ZIZHAN_VPU_REG_WRAPPER_DBG_LPI_CTRL) {
        assert(m->pas_shutdown_calls >= 1 || m->pas_auth_seq == 0u);
        assert(!m->mvs0_gdsc_on);
        assert((m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR / 4u] & ZIZHAN_VPU_CBCR_CLK_ENABLE) == 0u);
        if (val == ZIZHAN_VPU_DBG_LPI_BITS) {
            assert(m->dbg_lpi_step == 0);
            m->dbg_lpi_step = 1;
            m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_DBG_LPI_STATUS / 4u] =
                (m->fail_dbg_lpi_mode == 1) ? 0u : ZIZHAN_VPU_DBG_LPI_BITS;
        } else if (val == 0u) {
            if (m->fail_dbg_lpi_mode == 0) {
                assert(m->dbg_lpi_step == 2);
                m->dbg_lpi_step = 3;
            }
            m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_DBG_LPI_STATUS / 4u] =
                (m->fail_dbg_lpi_mode == 2) ? ZIZHAN_VPU_DBG_LPI_BITS : 0u;
        }
    } else if (off == ZIZHAN_VPU_REG_WRAPPER_TZ_QNS4PDXFIFO_RST) {
        assert(!m->mvs0_gdsc_on);
        if (val == 1u && m->qns4pdxfifo_step == 0) {
            m->qns4pdxfifo_step = 1;
        } else if (val == 0u && m->qns4pdxfifo_step == 1) {
            m->qns4pdxfifo_step = 2;
            if ((m->vidc_regs[ZIZHAN_VPU_REG_AON_MVP_NOC_LPI_STATUS / 4u] & 1u) != 0u &&
                (m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CPU_NOC_LPI_STATUS / 4u] & 1u) != 0u &&
                m->dbg_lpi_step == 4) {
                m->noc_lpi_handshakes++;
                trace_push(m, OP_VIDC_CTRL_LPI);
            }
        }
    }
}

static void mock_delay_us(void *ctx, uint32_t us) {
    (void)ctx;
    (void)us;
}

static int mock_rpmh_vote(void *ctx, int enable) {
    MockHw *m = (MockHw *)ctx;
    if (enable) {
        if (m->fail_at_step == ZIZHAN_VPU_STEP_2_RPMH_VOTE) {
            return -1;
        }
        assert(m->rpmh_votes == 0);
        m->rpmh_votes = 3; /* mmcx + mxc + MM0 */
        trace_push(m, OP_RPMH_ON);
    } else {
        assert(m->rpmh_votes == 3);
        assert(!m->mvs0c_gdsc_on && !m->mvs0_gdsc_on && !m->pas_active &&
               (!m->smmu_cb_mapped || m->fail_smmu_unmap || m->fail_teardown_smmu_lock));
        m->rpmh_votes = 0;
        trace_push(m, OP_RPMH_OFF);
    }
    return 0;
}

static int mock_smmu_lock(void *ctx) {
    MockHw *m = (MockHw *)ctx;
    if (m->fail_at_step == ZIZHAN_VPU_STEP_4_SMMU_MAP && m->fail_submode == 1 && !m->smmu_cb_mapped) {
        return -1;
    }
    if (m->fail_teardown_smmu_lock && m->smmu_cb_mapped) {
        return -1;
    }
    assert(m->smmu_lock_depth == 0);
    m->smmu_lock_depth = 1;
    return 0;
}

static void mock_smmu_unlock(void *ctx) {
    MockHw *m = (MockHw *)ctx;
    assert(m->smmu_lock_depth == 1);
    m->smmu_lock_depth = 0;
}

static int mock_smmu_map_queues(void *ctx, uint16_t sid_ns, uint16_t sid_pixel,
                                uint32_t queue_iova, uint32_t uc_region_bytes,
                                const ZizhanVpuPhysRange *pages, uint32_t page_count,
                                volatile uint8_t **uc_va_out, volatile uint32_t **sfr_va_out,
                                uint32_t *sfr_iova_out) {
    MockHw *m = (MockHw *)ctx;
    assert(m->smmu_lock_depth == 1);
    assert(sid_ns == ZIZHAN_VPU_SID_VENUS_NS && sid_pixel == ZIZHAN_VPU_SID_VENUS_PIXEL);
    assert(zizhan_vpu_iova_range_valid(queue_iova, uc_region_bytes));
    assert(zizhan_vpu_dma_pages_valid(pages, page_count, uc_region_bytes));
    if (m->fail_at_step == ZIZHAN_VPU_STEP_4_SMMU_MAP && m->fail_submode == 0) {
        return -1;
    }
    m->smmu_cb_mapped = 1;
    *uc_va_out = m->uc_mem;
    *sfr_va_out = (volatile uint32_t *)(uintptr_t)(m->uc_mem + ZIZHAN_IRIS_SFR_OFFSET);
    *sfr_iova_out = m->override_sfr_iova ? m->override_sfr_iova : (queue_iova + ZIZHAN_IRIS_SFR_OFFSET);
    if (m->fail_at_step == ZIZHAN_VPU_STEP_4_SMMU_MAP) {
        if (m->fail_submode == 2) {
            *sfr_iova_out = 0x10000000u; /* illegal IOVA inside tz_cp_config_vpu2 */
        } else if (m->fail_submode == 3) {
            *uc_va_out = NULL;
        } else if (m->fail_submode == 4) {
            *sfr_va_out = NULL;
        }
    }
    trace_push(m, OP_SMMU_MAP);
    return 0;
}

static int mock_smmu_unmap_queues(void *ctx) {
    MockHw *m = (MockHw *)ctx;
    assert(m->smmu_lock_depth == 1);
    assert(m->smmu_cb_mapped == 1);
    assert(m->pas_active == 0);
    if (m->fail_smmu_unmap) {
        return -1;
    }
    m->smmu_cb_mapped = 0;
    m->smmu_unmap_calls++;
    trace_push(m, OP_SMMU_UNMAP);
    return 0;
}

static int mock_pas_init_image(void *ctx, uint32_t pas_id, uint64_t meta_pa, uint64_t meta_bytes) {
    MockHw *m = (MockHw *)ctx;
    assert(pas_id == ZIZHAN_VPU_PAS_ID);
    assert(zizhan_vpu_pa_range_valid(meta_pa, (meta_bytes + 4095ULL) & ~4095ULL));
    if (m->fail_at_step == ZIZHAN_VPU_STEP_5_PAS_INIT && m->fail_submode == 0) {
        return -1;
    }
    m->pas_stage2_open = 1;
    m->pas_active = 1;
    trace_push(m, OP_PAS_INIT);
    return 0;
}

static int mock_pas_mem_setup(void *ctx, uint32_t pas_id, uint64_t region_pa, uint64_t span_bytes) {
    MockHw *m = (MockHw *)ctx;
    assert(pas_id == ZIZHAN_VPU_PAS_ID);
    assert(region_pa == ZIZHAN_VPU_REGION_BASE && span_bytes <= ZIZHAN_VPU_REGION_SIZE);
    assert(m->pas_stage2_open == 1);
    if (m->fail_at_step == ZIZHAN_VPU_STEP_5_PAS_INIT && m->fail_submode == 1) {
        return -1;
    }
    trace_push(m, OP_PAS_MEM_SETUP);
    return 0;
}

static int mock_map_carveout_wc(void *ctx, uint64_t region_pa, uint64_t region_bytes,
                                volatile uint8_t **wc_va_out) {
    MockHw *m = (MockHw *)ctx;
    assert(region_pa == ZIZHAN_VPU_REGION_BASE && region_bytes == ZIZHAN_VPU_REGION_SIZE);
    if (!m->pas_stage2_open) {
        m->xpu_violation = 1;
        return -1;
    }
    if (m->fail_at_step == ZIZHAN_VPU_STEP_6_WC_LOAD_AUTH && m->fail_submode == 0) {
        return -1;
    }
    m->wc_mappings++;
    m->wc_map_seq = ++m->seq;
    *wc_va_out = m->carveout_mem;
    trace_push(m, OP_WC_MAP);
    return 0;
}

static int mock_read_fw_segment(void *ctx, uint32_t seg_index, uint64_t file_offset,
                                volatile uint8_t *wc_dst, uint64_t file_size) {
    MockHw *m = (MockHw *)ctx;
    (void)file_offset;
    assert(m->pas_stage2_open == 1 && m->wc_mappings == 1);
    if (m->fail_at_step == ZIZHAN_VPU_STEP_6_WC_LOAD_AUTH && m->fail_submode == 1 && seg_index == 1u) {
        return -1;
    }
    for (uint64_t i = 0ULL; i < file_size; ++i) {
        wc_dst[i] = (uint8_t)(0x30u + seg_index);
    }
    m->fw_write_seq = ++m->seq;
    trace_push(m, OP_FW_WRITE);
    return 0;
}

static int mock_unmap_carveout_wc(void *ctx, volatile uint8_t *wc_va, uint64_t region_bytes) {
    MockHw *m = (MockHw *)ctx;
    assert(wc_va == m->carveout_mem && region_bytes == ZIZHAN_VPU_REGION_SIZE);
    assert(m->wc_mappings == 1);
    if (m->fail_at_step == ZIZHAN_VPU_STEP_6_WC_LOAD_AUTH && m->fail_submode == 2) {
        /* Simulate unmap failure once during Step 6 to prove PAS_AUTH_AND_RESET is blocked;
         * allow emergency cleanup in Step 10 to succeed cleanly! */
        m->fail_submode = 99;
        return -1;
    }
    m->wc_mappings--;
    m->wc_unmap_seq = ++m->seq;
    trace_push(m, OP_WC_UNMAP);
    return 0;
}

static int mock_pas_auth_and_reset(void *ctx, uint32_t pas_id) {
    MockHw *m = (MockHw *)ctx;
    assert(pas_id == ZIZHAN_VPU_PAS_ID);
    m->pas_auth_calls++;
    /* Stage-2 XPU invariant: carveout MUST already be unmapped before PAS_AUTH_AND_RESET! */
    if (m->wc_mappings != 0 || m->wc_unmap_seq == 0u || m->wc_unmap_seq >= m->seq + 1u) {
        m->xpu_violation = 1;
        return -1;
    }
    if (m->fail_at_step == ZIZHAN_VPU_STEP_6_WC_LOAD_AUTH && m->fail_submode == 3) {
        return -1;
    }
    m->pas_stage2_open = 0; /* Locked exclusively to VPU microcontroller */
    m->pas_auth_seq = ++m->seq;
    trace_push(m, OP_PAS_AUTH);
    return 0;
}

static int mock_pas_shutdown(void *ctx, uint32_t pas_id, int64_t *scm_x0_out) {
    MockHw *m = (MockHw *)ctx;
    assert(pas_id == ZIZHAN_VPU_PAS_ID);
    assert(m->wc_mappings == 0);
    /* [P0-2] PAS_SHUTDOWN(9) MUST execute while controller clocks & NOCs are STILL ACTIVE
     * (strictly BEFORE isolating AON/CPU/DBG NOCs into LPI or collapsing MVS0C)! */
    assert(m->mvs0c_gdsc_on == 1);
    assert((m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR / 4u] & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u);
    assert(m->noc_lpi_handshakes == 0);
    assert((m->vidc_regs[ZIZHAN_VPU_REG_AON_MVP_NOC_LPI_STATUS / 4u] & 1u) == 0u);
    assert((m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CPU_NOC_LPI_STATUS / 4u] & 1u) == 0u);
    assert(m->dbg_lpi_step == 0);
    m->pas_shutdown_calls++;
    if (m->fail_pas_shutdown_always) {
        if (scm_x0_out) {
            *scm_x0_out = -5LL;
        }
        return -1;
    }
    if (m->pas_shutdown_ebusy_once) {
        m->pas_shutdown_ebusy_once = 0;
        if (scm_x0_out) {
            *scm_x0_out = ZIZHAN_VPU_PAS_SHUTDOWN_RETRY_X0;
        }
        return -1;
    }
    m->pas_stage2_open = 0;
    m->pas_active = 0;
    m->mp_video_configured = 0;
    m->vidc_running = 0;
    if (scm_x0_out) {
        *scm_x0_out = 0;
    }
    trace_push(m, OP_PAS_SHUTDOWN);
    return 0;
}

static int mock_mp_video_var(void *ctx, uint32_t cp_start, uint32_t cp_size,
                             uint32_t nonpixel_start, uint32_t nonpixel_size) {
    MockHw *m = (MockHw *)ctx;
    assert(cp_start == 0u && cp_size == 0x25800000u);
    assert(nonpixel_start == 0x01000000u && nonpixel_size == 0x24800000u);
    assert(m->pas_active == 1 && m->pas_stage2_open == 0);
    if (m->fail_at_step == ZIZHAN_VPU_STEP_7_CP_AND_PRESET && m->fail_submode == 0) {
        return -1;
    }
    m->mp_video_configured = 1;
    trace_push(m, OP_MP_VIDEO_VAR);
    return 0;
}

static int mock_record_pass(void *ctx, const ZizhanVpuProbeSummary *summary) {
    MockHw *m = (MockHw *)ctx;
    assert(summary != NULL);
    assert(summary->pas_id == 9u && summary->queue_iova == ZIZHAN_VPU_IOVA_BASE);
    if (m->fail_at_step == ZIZHAN_VPU_STEP_9_RECORD_PASS) {
        return -1;
    }
    trace_push(m, OP_RECORD_PASS);
    return 0;
}

static ZizhanVpuProbeOps make_mock_ops(MockHw *m) {
    ZizhanVpuProbeOps ops;
    memset(&ops, 0, sizeof(ops));
    ops.context = m;
    ops.gcc_io.context = m;
    ops.gcc_io.read32 = mock_gcc_read;
    ops.gcc_io.write32 = mock_gcc_write;
    ops.gcc_io.delay_us = mock_gcc_delay_us;
    ops.videocc_io.context = m;
    ops.videocc_io.read32 = mock_vcc_read;
    ops.videocc_io.write32 = mock_vcc_write;
    ops.videocc_io.delay_us = mock_delay_us;
    ops.vidc_io.context = m;
    ops.vidc_io.read32 = mock_vidc_read;
    ops.vidc_io.write32 = mock_vidc_write;
    ops.vidc_io.delay_us = mock_delay_us;
    ops.rpmh_vote = mock_rpmh_vote;
    ops.smmu_lease_lock = mock_smmu_lock;
    ops.smmu_lease_unlock = mock_smmu_unlock;
    ops.smmu_map_queues = mock_smmu_map_queues;
    ops.smmu_unmap_queues = mock_smmu_unmap_queues;
    ops.pas_init_image = mock_pas_init_image;
    ops.pas_mem_setup = mock_pas_mem_setup;
    ops.map_carveout_wc = mock_map_carveout_wc;
    ops.read_fw_segment = mock_read_fw_segment;
    ops.unmap_carveout_wc = mock_unmap_carveout_wc;
    ops.pas_auth_and_reset = mock_pas_auth_and_reset;
    ops.pas_shutdown = mock_pas_shutdown;
    ops.mp_video_var = mock_mp_video_var;
    ops.poll_pause_us = mock_delay_us;
    ops.record_pass = mock_record_pass;
    return ops;
}

static ZizhanVpuProbeRequest make_valid_request(const ZizhanVpuFwSegment *segs, uint32_t seg_count,
                                                const ZizhanVpuPhysRange *pages, uint32_t page_count) {
    ZizhanVpuProbeRequest req;
    memset(&req, 0, sizeof(req));
    req.fw_segments = segs;
    req.fw_segment_count = seg_count;
    req.fw_span_bytes = 0x00400000ULL; /* 4 MiB <= 7 MiB */
    req.meta_pa = 0x90000000ULL;       /* normal managed RAM < 64 GiB */
    req.meta_bytes = 0x3000ULL;
    req.relocatable = 1;
    req.queue_iova = ZIZHAN_VPU_IOVA_BASE; /* 0x25800000 */
    req.queue_pages = pages;
    req.queue_page_count = page_count;
    req.pll0_cfg = zizhan_vpu_sm8475_pll0_default();
    req.mmio_poll_limit = 64u;
    req.hfi_poll_limit = 32u;
    return req;
}

static void assert_all_resources_clean(const MockHw *m, const ZizhanVpuProbeState *st) {
    assert(m->xpu_violation == 0);
    assert(m->div_ro_writes == 0);
    assert(m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0C_DIV2 / 4u] == 2u);
    assert(m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_DIV / 4u] == 1u);
    assert(m->pll0_user_ctl_zero_writes == 0);
    assert(m->pll0_test_ctl_writes == 0);
    assert((m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_USER_CTL / 4u] & MOCK_PLL0_USER_RESERVED) ==
           MOCK_PLL0_USER_RESERVED);
    assert(m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_TEST_CTL / 4u] == MOCK_PLL0_TEST_RESERVED);
    assert((m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR / 4u] & ZIZHAN_VPU_RCGR_ROOT_EN) == 0u);
    assert(m->rcg_active_cfg == ZIZHAN_VPU_RCGR_CFG_TCXO_DIV1);

    assert(m->rpmh_votes == 0);
    assert(m->gcc_axi0_on == 0);
    assert((m->gcc_regs[ZIZHAN_VPU_GCC_OFF_AXI0_CBCR / 4u] & ZIZHAN_VPU_CBCR_CLK_ENABLE) == 0u);
    if (m->gcc_critical_touched) {
        /* Critical GCC_VIDEO_AHB_CLK & GCC_VIDEO_XO_CLK MUST remain enabled after power-off! */
        assert(m->gcc_critical_on == 2);
        assert((m->gcc_regs[ZIZHAN_VPU_GCC_OFF_AHB_CBCR / 4u] & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u);
        assert((m->gcc_regs[ZIZHAN_VPU_GCC_OFF_XO_CBCR / 4u] & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u);
    }
    assert(m->pll0_locked == 0);
    assert(m->mvs0c_gdsc_on == 0);
    assert(m->mvs0_gdsc_on == 0);
    assert(m->smmu_lock_depth == 0);
    assert(m->smmu_cb_mapped == 0);
    assert(m->wc_mappings == 0);
    assert(m->pas_active == 0);
    assert(m->pas_stage2_open == 0);
    assert(m->vidc_running == 0);

    assert(st->rpmh_votes_held == 0);
    assert(st->clocks_enabled == 0);
    assert(st->smmu_lock_held == 0);
    assert(st->smmu_mapped == 0);
    assert(st->pas_initialized == 0);
    assert(st->carveout_wc_mapped == 0);
    assert(st->pas_running == 0);
    assert(st->vpu_hw_booted == 0);
    assert(st->hfi_initialized == 0);
}

static void test_hw_constants_and_boundary_gates(void) {
    assert(ZIZHAN_VPU_VIDC_BASE == 0x0aa00000ULL && ZIZHAN_VPU_VIDC_SIZE == 0x000f0000ULL);
    assert(ZIZHAN_VPU_REGION_BASE == 0x85700000ULL && ZIZHAN_VPU_REGION_SIZE == 0x00700000ULL);
    assert(ZIZHAN_VPU_PAS_ID == 9u && ZIZHAN_VPU_SPI_IRQ == 174u && ZIZHAN_VPU_GIC_INTID == 206u);
    assert(ZIZHAN_VPU_GCC_VIDEO_BCR == 0x00142000u);
    assert(ZIZHAN_VPU_GCC_VIDEO_AHB_CLK == 0x00142004u);
    assert(ZIZHAN_VPU_GCC_VIDEO_AXI0_CLK == 0x00142018u);
    assert(ZIZHAN_VPU_GCC_VIDEO_XO_CLK == 0x00142028u);
    assert(ZIZHAN_VPU_VIDEO_CC_BASE == 0x0aaf0000ULL);
    assert(ZIZHAN_VPU_VIDEO_CC_MVS0C_GDSCR == 0x804cu);
    assert(ZIZHAN_VPU_VIDEO_CC_MVS0_GDSCR == 0x809cu);
    assert(ZIZHAN_VPU_PLL_OUT_MASK == 0x7u);
    assert(ZIZHAN_VPU_SID_VENUS_NS == 0x2180u && ZIZHAN_VPU_SID_VENUS_PIXEL == 0x2187u);

    /* SM8475 LUCID_OLE vs SM8450 LUCID_EVO rejection */
    ZizhanVpuPll0Config pll = zizhan_vpu_sm8475_pll0_default();
    assert(zizhan_vpu_pll0_config_valid(&pll) == 1);
    ZizhanVpuPll0Config sm8450_evo = pll;
    sm8450_evo.config_ctl_hi1 = 0x32aa299cu;
    sm8450_evo.user_ctl_hi = 0x00000805u;
    assert(zizhan_vpu_pll0_config_valid(&sm8450_evo) == 0);

    /* APPS SMMU IOVA [0x25800000, 0xe0000000) strict gate */
    assert(zizhan_vpu_iova_range_valid(0x25800000ULL, 0x00400000ULL) == 1);
    assert(zizhan_vpu_iova_range_valid(0xdff00000ULL, 0x00100000ULL) == 1);
    assert(zizhan_vpu_iova_range_valid(0x00000000ULL, 0x00001000ULL) == 0); /* tz_cp_config_vpu2 */
    assert(zizhan_vpu_iova_range_valid(0x01000000ULL, 0x00100000ULL) == 0); /* tz_cp_config_vpu2 */
    assert(zizhan_vpu_iova_range_valid(0x257ff000ULL, 0x00002000ULL) == 0); /* crosses 0x25800000 */
    assert(zizhan_vpu_iova_range_valid(0xe0000000ULL, 0x00001000ULL) == 0); /* >= IOVA_LIMIT */
    assert(zizhan_vpu_iova_range_valid(0xdffff000ULL, 0x00002000ULL) == 0); /* crosses 0xe0000000 */
    assert(zizhan_vpu_iova_range_valid(0x25800000ULL, UINT64_MAX - 0xfffULL) == 0); /* wraparound */
    assert(zizhan_vpu_iova_range_valid(0x25800100ULL, 0x00001000ULL) == 0); /* unaligned */
    assert(zizhan_vpu_iova_range_valid(0x25800000ULL, 0ULL) == 0);

    /* 36-bit physical address (< 64 GiB) & Stage-2 XPU carveout exclusion */
    assert(zizhan_vpu_pa_range_valid(0x80000000ULL, 0x00100000ULL) == 1);
    assert(zizhan_vpu_pa_range_valid(0x900000000ULL, 0x00400000ULL) == 1); /* high bank < 64 GiB */
    assert(zizhan_vpu_pa_range_valid((1ULL << 36) - 0x1000ULL, 0x1000ULL) == 1);
    assert(zizhan_vpu_pa_range_valid(1ULL << 36, 0x1000ULL) == 0);          /* >= 36-bit */
    assert(zizhan_vpu_pa_range_valid((1ULL << 36) - 0x1000ULL, 0x2000ULL) == 0);
    assert(zizhan_vpu_pa_range_valid(0x85700000ULL, 0x1000ULL) == 0);       /* inside video_region */
    assert(zizhan_vpu_pa_range_valid(0x856ff000ULL, 0x2000ULL) == 0);       /* overlaps video_region */

    /* Firmware segment & > 7 MiB rejection */
    const ZizhanVpuFwSegment ok_seg = {0x1000ULL, 0x120000ULL, 0x180000ULL, 0x0ULL, 1u};
    assert(zizhan_vpu_fw_segments_valid(&ok_seg, 1u, 0x700000ULL, 0x90000000ULL, 0x3000ULL) == 1);
    assert(zizhan_vpu_fw_segments_valid(&ok_seg, 1u, 0x700001ULL, 0x90000000ULL, 0x3000ULL) == 0);
    assert(zizhan_vpu_fw_segments_valid(&ok_seg, 1u, 0x800000ULL, 0x90000000ULL, 0x3000ULL) == 0);

    const ZizhanVpuFwSegment oob_seg = {0x1000ULL, 0x100000ULL, 0x200000ULL, 0x600000ULL, 1u};
    assert(zizhan_vpu_fw_segments_valid(&oob_seg, 1u, 0x700000ULL, 0x90000000ULL, 0x3000ULL) == 0);

    const ZizhanVpuFwSegment wrap_seg = {0x1000ULL, 0x1000ULL, UINT64_MAX, 0x1000ULL, 1u};
    assert(zizhan_vpu_fw_segments_valid(&wrap_seg, 1u, 0x700000ULL, 0x90000000ULL, 0x3000ULL) == 0);

    /* Reject metadata staged inside XPU carveout or >= 64 GiB */
    assert(zizhan_vpu_fw_segments_valid(&ok_seg, 1u, 0x200000ULL, 0x85700000ULL, 0x2000ULL) == 0);
    assert(zizhan_vpu_fw_segments_valid(&ok_seg, 1u, 0x200000ULL, 1ULL << 36, 0x2000ULL) == 0);
}

static void test_wc_zero_alignment_and_canaries(void) {
    uint8_t buf[256];
    for (size_t off = 0u; off < 16u; ++off) {
        for (size_t len = 0u; len <= 97u; ++len) {
            memset(buf, 0x5a, sizeof(buf));
            zizhan_vpu_wc_zero((volatile uint8_t *)(buf + 16u + off), len);
            for (size_t i = 0u; i < sizeof(buf); ++i) {
                if (i >= 16u + off && i < 16u + off + len) {
                    assert(buf[i] == 0x00u);
                } else {
                    assert(buf[i] == 0x5au);
                }
            }
        }
    }
}

static void test_hfi_gen2_wire_layout_and_queues(void) {
    uint8_t pkt[384];
    uint32_t hdr_id = 1u;
    uint32_t pkt_id = 1u;
    const uint32_t sz = zizhan_vpu_hfi_build_sys_init(pkt, sizeof(pkt), &hdr_id, &pkt_id);
    assert(sz == 320u && hdr_id == 2u && pkt_id == 9u);
    assert(zizhan_vpu_hfi_validate_message(pkt, sz) == 1);

    /* Exact byte-level check of 32B qcom_iris_hfi_header + 32B qcom_iris_hfi_packet + payload */
    assert(zizhan_vpu_le32_get(pkt + 0x00u) == 320u);
    assert(zizhan_vpu_le32_get(pkt + 0x04u) == 0u);  /* session_id = 0 */
    assert(zizhan_vpu_le32_get(pkt + 0x08u) == 1u);  /* header_id = 1 */
    assert(zizhan_vpu_le32_get(pkt + 0x1cu) == 8u);  /* num_packets = 8 */

    /* Packet 0: HFI_CMD_INIT (0x01000001) */
    assert(zizhan_vpu_le32_get(pkt + 0x20u) == 36u);
    assert(zizhan_vpu_le32_get(pkt + 0x24u) == 0x01000001u);
    assert(zizhan_vpu_le32_get(pkt + 0x28u) == 0x00000007u);
    assert(zizhan_vpu_le32_get(pkt + 0x2cu) == ZIZHAN_HFI_PAYLOAD_U32);
    assert(zizhan_vpu_le32_get(pkt + 0x30u) == ZIZHAN_HFI_PORT_NONE);
    assert(zizhan_vpu_le32_get(pkt + 0x34u) == 1u);
    assert(zizhan_vpu_le32_get(pkt + 0x40u) == ZIZHAN_HFI_VIDEO_ARCH_LX);

    /* Packets 1..7: LPDDR5 UBWC_CONFIG(8, 32, 16, 0, 1, 1, 1) */
    const uint32_t exp_ubwc[7][2] = {
        {0x03000003u, 8u},  {0x03000004u, 32u}, {0x03000005u, 16u}, {0x03000006u, 0u},
        {0x03000007u, 1u},  {0x03000008u, 1u},  {0x03000009u, 1u},
    };
    for (uint32_t i = 0u; i < 7u; ++i) {
        const uint32_t base = 32u + (i + 1u) * 36u;
        assert(zizhan_vpu_le32_get(pkt + base + 0x00u) == 36u);
        assert(zizhan_vpu_le32_get(pkt + base + 0x04u) == exp_ubwc[i][0]);
        assert(zizhan_vpu_le32_get(pkt + base + 0x20u) == exp_ubwc[i][1]);
    }

    /* Corrupted header / packet bounds MUST be rejected */
    uint8_t bad[320];
    memcpy(bad, pkt, sizeof(bad));
    zizhan_vpu_le32_put(bad + 0x00u, 316u); /* truncated vs packet sum */
    assert(zizhan_vpu_hfi_validate_message(bad, sizeof(bad)) == 0);

    memcpy(bad, pkt, sizeof(bad));
    zizhan_vpu_le32_put(bad + 0x20u, 31u);  /* < 32B packet header */
    assert(zizhan_vpu_hfi_validate_message(bad, sizeof(bad)) == 0);

    /* Test wrap-around read/write across end of 1 MiB HFI queue ring */
    uint8_t *uc = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
    assert(uc != NULL);
    volatile uint32_t *sfr = (volatile uint32_t *)(uintptr_t)(uc + ZIZHAN_IRIS_SFR_OFFSET);
    zizhan_vpu_queues_init(uc, ZIZHAN_VPU_IOVA_BASE, sfr);
    assert(sfr[0] == 4096u);

    volatile struct qcom_iris_queue_table *tbl = (volatile struct qcom_iris_queue_table *)(uintptr_t)uc;
    const uint32_t near_end_words = (ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE - 48u) / 4u;
    tbl->q_hdr[ZIZHAN_IRIS_CMD_Q].read_idx = near_end_words;
    tbl->q_hdr[ZIZHAN_IRIS_CMD_Q].write_idx = near_end_words;
    assert(zizhan_vpu_queue_write(uc, pkt, sz) == 0);
    assert(tbl->q_hdr[ZIZHAN_IRIS_CMD_Q].write_idx == (sz - 48u) / 4u);
    free(uc);
}

/* Gate A Round 1 Regression #1..#3:
 *   1. RCG2 clk_rcg2_shared_ops ROOT_EN / ROOT_OFF hardware semantics & BI_TCXO parking;
 *   2. Zero writes to RO MVS0C_DIV2 (0x806c) / MVS0_DIV (0x80b8) & PLL0 reset-bit preservation + PLL_OUT_MASK=0x7u;
 *   3. MVS0C_GDSCR -> AXI0 ARES pulse (1 -> 1000us -> 0 -> 1000us) -> AXI0_CBCR & critical GCC clocks kept ON. */
static void test_vpu_clk01_rcg_shared_div_ro_pll_and_ares(void) {
    MockHw m;
    mock_hw_init(&m);
    ZizhanVpuProbeOps ops = make_mock_ops(&m);
    assert(ops.rpmh_vote(ops.context, 1) == 0);
    assert(zizhan_vpu_cbcr_set(&ops.gcc_io, ZIZHAN_VPU_GCC_OFF_AHB_CBCR, 1, 1, 16u) == 0);
    assert(zizhan_vpu_cbcr_set(&ops.gcc_io, ZIZHAN_VPU_GCC_OFF_XO_CBCR, 1, 1, 16u) == 0);

    /* 1a. Verify mock simulator strictly enforces RCG2 hardware rule: writing CMD_UPDATE without
     *     ROOT_EN asserted & ROOT_OFF == 0 leaves CMD_UPDATE stuck at 1! */
    ops.videocc_io.write32(ops.videocc_io.context, ZIZHAN_VPU_VIDEO_CC_MVS0_CFG_RCGR,
                           ZIZHAN_VPU_RCGR_CFG_TCXO_DIV1);
    ops.videocc_io.write32(ops.videocc_io.context, ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR,
                           ZIZHAN_VPU_RCGR_CMD_UPDATE);
    assert((ops.videocc_io.read32(ops.videocc_io.context, ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR) &
            ZIZHAN_VPU_RCGR_CMD_UPDATE) == ZIZHAN_VPU_RCGR_CMD_UPDATE);
    /* Reset stuck CMD_UPDATE in mock bank before testing helper timeouts */
    m.vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR / 4u] = ZIZHAN_VPU_RCGR_ROOT_OFF;

    /* 1b. Timeout on ROOT_OFF == 0 or CMD_UPDATE == 0 MUST clear ROOT_EN before returning -1 */
    m.rcg_root_off_timeout = 1;
    assert(zizhan_vpu_rcg_shared_set(&ops.videocc_io, ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR,
                                     ZIZHAN_VPU_RCGR_CFG_TCXO_DIV1, 8u) == -1);
    assert((ops.videocc_io.read32(ops.videocc_io.context, ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR) &
            ZIZHAN_VPU_RCGR_ROOT_EN) == 0u);
    m.rcg_root_off_timeout = 0;

    m.rcg_cmd_update_timeout = 1;
    assert(zizhan_vpu_rcg_shared_set(&ops.videocc_io, ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR,
                                     ZIZHAN_VPU_RCGR_CFG_TCXO_DIV1, 8u) == -1);
    assert((ops.videocc_io.read32(ops.videocc_io.context, ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR) &
            ZIZHAN_VPU_RCGR_ROOT_EN) == 0u);
    m.rcg_cmd_update_timeout = 0;
    m.vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR / 4u] = ZIZHAN_VPU_RCGR_ROOT_OFF;
    mock_hw_destroy(&m);

    /* 2 & 3. Full zizhan_vpu_gcc_videocc_on -> zizhan_vpu_gcc_videocc_off verification */
    mock_hw_init(&m);
    ops = make_mock_ops(&m);
    assert(ops.rpmh_vote(ops.context, 1) == 0);
    const ZizhanVpuPll0Config pll_cfg = zizhan_vpu_sm8475_pll0_default();
    /* Keep upper bits in CFG_RCGR outside 0x10371f to verify masked update preserves them */
    m.vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CFG_RCGR / 4u] = 0x40000000u | ZIZHAN_VPU_RCGR_CFG_TCXO_DIV1;

    assert(zizhan_vpu_gcc_videocc_on(&ops.gcc_io, &ops.videocc_io, &pll_cfg, 32u) == 0);

    /* Assert RO dividers untouched */
    assert(m.div_ro_writes == 0);
    assert(m.vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0C_DIV2 / 4u] == 2u);
    assert(m.vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_DIV / 4u] == 1u);

    /* Assert PLL0_USER_CTL / TEST_CTL hardware reset bits preserved AND PLL_OUT_MASK = 0x7u active */
    assert(m.pll0_user_ctl_zero_writes == 0);
    assert(m.pll0_test_ctl_writes == 0);
    assert(m.vcc_regs[ZIZHAN_VPU_PLL0_OFF_USER_CTL / 4u] ==
           (MOCK_PLL0_USER_RESERVED | ZIZHAN_VPU_PLL_OUT_MASK));
    assert(m.vcc_regs[ZIZHAN_VPU_PLL0_OFF_TEST_CTL / 4u] == MOCK_PLL0_TEST_RESERVED);

    /* Assert RCG switched to PLL0_DIV1 under 0x10371f mask and cleared ROOT_EN upon completion */
    assert(m.rcg_switched_to_pll0 == 1);
    assert(m.rcg_active_cfg == ZIZHAN_VPU_RCGR_CFG_PLL0_DIV1);
    assert(m.vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CFG_RCGR / 4u] ==
           (0x40000000u | ZIZHAN_VPU_RCGR_CFG_PLL0_DIV1));
    assert((m.vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR / 4u] &
            (ZIZHAN_VPU_RCGR_ROOT_EN | ZIZHAN_VPU_RCGR_CMD_UPDATE)) == 0u);

    /* Assert MVS0C_GDSCR -> AXI0 ARES (1 -> 1000us -> 0 -> 1000us) -> AXI0_CBCR strict sequence
     * AND idle HWCG branches legally keep CLK_OFF == 1 while vidc_running == 0 with 0 timeouts! */
    assert(m.gcc_delay_10us_count >= 2u);
    assert(m.mvs0c_on_seq > 0u);
    assert(m.mvs0c_on_seq < m.axi0_ares_assert_seq);
    assert(m.axi0_ares_assert_seq < m.axi0_ares_deassert_seq);
    assert(m.axi0_ares_deassert_seq < m.axi0_clk_en_seq);
    assert(m.axi0_ares_assert_delay_us == 1000u);
    assert(m.axi0_ares_deassert_delay_us == 1000u);
    assert(m.gcc_axi0_on == 1);
    assert((m.gcc_regs[ZIZHAN_VPU_GCC_OFF_AHB_CBCR / 4u] &
            (ZIZHAN_VPU_CBCR_CLK_ENABLE | ZIZHAN_VPU_CBCR_HWCG | ZIZHAN_VPU_CBCR_CLK_OFF)) ==
           (ZIZHAN_VPU_CBCR_CLK_ENABLE | ZIZHAN_VPU_CBCR_HWCG | ZIZHAN_VPU_CBCR_CLK_OFF));
    assert((m.gcc_regs[ZIZHAN_VPU_GCC_OFF_AXI0_CBCR / 4u] &
            (ZIZHAN_VPU_CBCR_CLK_ENABLE | ZIZHAN_VPU_CBCR_HWCG | ZIZHAN_VPU_CBCR_CLK_OFF)) ==
           (ZIZHAN_VPU_CBCR_CLK_ENABLE | ZIZHAN_VPU_CBCR_HWCG | ZIZHAN_VPU_CBCR_CLK_OFF));
    assert((m.vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR / 4u] &
            (ZIZHAN_VPU_CBCR_CLK_ENABLE | ZIZHAN_VPU_CBCR_HWCG | ZIZHAN_VPU_CBCR_CLK_OFF)) ==
           (ZIZHAN_VPU_CBCR_CLK_ENABLE | ZIZHAN_VPU_CBCR_HWCG | ZIZHAN_VPU_CBCR_CLK_OFF));

    /* Verify zizhan_vpu_cbcr_set(check_halt=1):
     *   - HWCG=1 + CLK_OFF=1 returns 0 immediately (skips halt polling);
     *   - HWCG=0 + FSM_STATUS_ON (0x20000000u) is accepted;
     *   - HWCG=0 + stuck CLK_OFF (0x80000000u) times out with -1. */
    assert(zizhan_vpu_cbcr_set(&ops.gcc_io, ZIZHAN_VPU_GCC_OFF_AXI0_CBCR, 1, 1, 4u) == 0);
    m.force_cbcr_fsm_override = 1;
    m.forced_cbcr_fsm_bits = ZIZHAN_VPU_CBCR_FSM_STATUS_ON; /* 0x20000000u on non-HWCG MVS0C_CBCR */
    assert(zizhan_vpu_cbcr_set(&ops.videocc_io, ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR, 1, 1, 4u) == 0);
    m.forced_cbcr_fsm_bits = ZIZHAN_VPU_CBCR_CLK_OFF;       /* 0x80000000u stuck halt on non-HWCG */
    assert(zizhan_vpu_cbcr_set(&ops.videocc_io, ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR, 1, 1, 4u) == -1);
    m.force_cbcr_fsm_override = 0;

    /* Power off and verify RCG parked back to BI_TCXO (cfg=1u), ROOT_EN=0, AXI0 gated,
     * and critical GCC_VIDEO_AHB_CLK (0x42004, HWCG) + GCC_VIDEO_XO_CLK (0x42028) STILL ENABLED! */
    assert(zizhan_vpu_gcc_videocc_off(&ops.gcc_io, &ops.videocc_io, 32u) == 0);
    assert(m.rcg_parked_to_tcxo == 1);
    assert(m.rcg_active_cfg == ZIZHAN_VPU_RCGR_CFG_TCXO_DIV1);
    assert((m.vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CFG_RCGR / 4u] & ZIZHAN_VPU_RCGR_CFG_MASK) ==
           ZIZHAN_VPU_RCGR_CFG_TCXO_DIV1);
    assert((m.vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR / 4u] &
            (ZIZHAN_VPU_RCGR_ROOT_EN | ZIZHAN_VPU_RCGR_CMD_UPDATE)) == 0u);
    assert(m.div_ro_writes == 0);
    assert(m.vcc_regs[ZIZHAN_VPU_PLL0_OFF_USER_CTL / 4u] == MOCK_PLL0_USER_RESERVED);
    assert(m.vcc_regs[ZIZHAN_VPU_PLL0_OFF_TEST_CTL / 4u] == MOCK_PLL0_TEST_RESERVED);
    assert(m.gcc_axi0_on == 0);
    assert((m.gcc_regs[ZIZHAN_VPU_GCC_OFF_AXI0_CBCR / 4u] & ZIZHAN_VPU_CBCR_CLK_ENABLE) == 0u);
    assert((m.gcc_regs[ZIZHAN_VPU_GCC_OFF_AHB_CBCR / 4u] &
            (ZIZHAN_VPU_CBCR_CLK_ENABLE | ZIZHAN_VPU_CBCR_HWCG)) ==
           (ZIZHAN_VPU_CBCR_CLK_ENABLE | ZIZHAN_VPU_CBCR_HWCG));
    assert((m.gcc_regs[ZIZHAN_VPU_GCC_OFF_XO_CBCR / 4u] &
            (ZIZHAN_VPU_CBCR_CLK_ENABLE | ZIZHAN_VPU_CBCR_CLK_OFF)) == ZIZHAN_VPU_CBCR_CLK_ENABLE);
    assert(ops.rpmh_vote(ops.context, 0) == 0);
    mock_hw_destroy(&m);
}

/* Gate A Round 1 Regression #4:
 *   - Aggregated > 512 B (1056 B & 3072 B) SYS_INIT + IMAGE_VERSION HFI response parsed cleanly;
 *   - SYS_INIT without IMAGE_VERSION (or blank IMAGE_VERSION "") returns ZIZHAN_VPU_ERR_HFI_TIMEOUT
 *     while STILL executing Step 10a HFI_CMD_POWER_COLLAPSE cleanly;
 *   - Shared-memory write_idx / read_idx >= QUEUE_SIZE / 4u (including 0x40000001u * 4u wrap) rejected. */
static void test_vpu_hfi01_large_pkt_empty_ver_and_idx_wrap(void) {
    const ZizhanVpuFwSegment segs[1] = {
        {0x1000ULL, 0x2000ULL, 0x4000ULL, 0x00000ULL, 1u},
    };
    const ZizhanVpuPhysRange pages[2] = {
        {0x88000000ULL, 0x200000ULL},
        {0x89000000ULL, 0x200000ULL},
    };

    /* 4a. Full handshake with 1056 B (> 512 B) aggregated SYS_INIT + 20 props + IMAGE_VERSION packet */
    {
        MockHw m;
        mock_hw_init(&m);
        m.hfi_mode = MOCK_HFI_AGGREGATED_LARGE;
        ZizhanVpuProbeOps ops = make_mock_ops(&m);
        ZizhanVpuProbeRequest req = make_valid_request(segs, 1u, pages, 2u);
        ZizhanVpuProbeState st;
        assert(sizeof(st.msg_scratch) == ZIZHAN_IRIS_CORE_PKT_SIZE);
        const int rc = zizhan_vpu_probe2_run(&req, &ops, &st);
        assert(rc == ZIZHAN_VPU_OK);
        assert(st.probe_passed == 1);
        assert(strcmp(st.summary.fw_version, m.fw_banner) == 0);
        assert_all_resources_clean(&m, &st);
        mock_hw_destroy(&m);
    }

    /* 4b. Direct 3072 B (> 1024 B, <= 4096 B) aggregated HFI message queue read + parse */
    {
        uint8_t *uc = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
        uint8_t *big = (uint8_t *)calloc(1u, 3072u);
        uint8_t *rx = (uint8_t *)calloc(1u, ZIZHAN_IRIS_CORE_PKT_SIZE);
        assert(uc != NULL && big != NULL && rx != NULL);
        zizhan_vpu_queues_init(uc, ZIZHAN_VPU_IOVA_BASE, NULL);
        /* Header (32) + CMD_INIT (32) + 76 * U32 props (2736) + IMAGE_VERSION (272) = 3072 B */
        zizhan_vpu_hfi_write_header(big, 3072u, 0u, 1u, 78u);
        uint32_t off = 32u;
        off += zizhan_vpu_hfi_write_packet_u32(
            big + off, ZIZHAN_HFI_CMD_INIT, ZIZHAN_HFI_FW_FLAGS_SUCCESS,
            ZIZHAN_HFI_PAYLOAD_NONE, 0u, 1u, 0, 0u);
        for (uint32_t i = 0u; i < 76u; ++i) {
            off += zizhan_vpu_hfi_write_packet_u32(
                big + off, 0x03000200u + i, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
                ZIZHAN_HFI_PAYLOAD_U32, 0u, 2u + i, 1, i);
        }
        zizhan_vpu_le32_put(big + off + 0x00u, 272u);
        zizhan_vpu_le32_put(big + off + 0x04u, ZIZHAN_HFI_PROP_IMAGE_VERSION);
        zizhan_vpu_le32_put(big + off + 0x08u, ZIZHAN_HFI_FW_FLAGS_INFORMATION);
        zizhan_vpu_le32_put(big + off + 0x0cu, ZIZHAN_HFI_PAYLOAD_STRING);
        memcpy(big + off + 32u, "VPU20_4V_3072B_BANNER", 21u);
        off += 272u;
        assert(off == 3072u);

        volatile struct qcom_iris_queue_table *tbl = (volatile struct qcom_iris_queue_table *)(uintptr_t)uc;
        memcpy(uc + zizhan_vpu_queue_offset(ZIZHAN_IRIS_MSG_Q), big, 3072u);
        tbl->q_hdr[ZIZHAN_IRIS_MSG_Q].write_idx = 3072u / 4u;
        assert(zizhan_vpu_queue_read(uc, ZIZHAN_IRIS_MSG_Q, rx, ZIZHAN_IRIS_CORE_PKT_SIZE) == 3072);
        ZizhanVpuHfiSysEvent ev;
        memset(&ev, 0, sizeof(ev));
        assert(zizhan_vpu_hfi_parse_sys_response(rx, 3072u, &ev) == 0);
        assert(ev.sys_init_done == 1 && ev.got_version == 1);
        assert(strcmp(ev.fw_version, "VPU20_4V_3072B_BANNER") == 0);
        free(rx);
        free(big);
        free(uc);
    }

    /* 4c. SYS_INIT done without IMAGE_VERSION AND with blank IMAGE_VERSION:
     *     MUST fail with ZIZHAN_VPU_ERR_HFI_TIMEOUT and unload via PAS_SHUTDOWN(9) -> two-phase
     *     power-off WITHOUT sending runtime HFI_CMD_POWER_COLLAPSE! */
    const int modes[2] = {MOCK_HFI_MISSING_VERSION, MOCK_HFI_BLANK_VERSION};
    for (size_t i = 0u; i < 2u; ++i) {
        MockHw m;
        mock_hw_init(&m);
        m.hfi_mode = modes[i];
        ZizhanVpuProbeOps ops = make_mock_ops(&m);
        ZizhanVpuProbeRequest req = make_valid_request(segs, 1u, pages, 2u);
        ZizhanVpuProbeState st;
        const int rc = zizhan_vpu_probe2_run(&req, &ops, &st);
        assert(rc == ZIZHAN_VPU_ERR_HFI_TIMEOUT);
        assert(st.probe_passed == 0);
        assert(st.failed_step == ZIZHAN_VPU_STEP_8_HFI_SYS_INIT);
        assert(st.teardown_rc == 0);

        int pc_idx = -1;
        int pas_shut_idx = -1;
        int hw_off_idx = -1;
        int mvs0_off_idx = -1;
        int ctrl_lpi_idx = -1;
        for (uint32_t t = 0u; t < m.trace_len; ++t) {
            if (m.trace[t] == OP_HFI_PC) {
                pc_idx = (int)t;
            } else if (m.trace[t] == OP_PAS_SHUTDOWN) {
                pas_shut_idx = (int)t;
            } else if (m.trace[t] == OP_VIDC_HW_OFF) {
                hw_off_idx = (int)t;
            } else if (m.trace[t] == OP_MVS0_OFF) {
                mvs0_off_idx = (int)t;
            } else if (m.trace[t] == OP_VIDC_CTRL_LPI) {
                ctrl_lpi_idx = (int)t;
            }
        }
        assert(pc_idx == -1);
        assert(pas_shut_idx >= 0 && hw_off_idx > pas_shut_idx);
        assert(mvs0_off_idx > hw_off_idx && ctrl_lpi_idx > mvs0_off_idx);
        assert(m.dbg_lpi_step == 4);
        assert_all_resources_clean(&m, &st);
        mock_hw_destroy(&m);
    }

    /* 4d. Queue index >= QUEUE_SIZE / 4u (including 0x40000001u * 4u == 4u wraparound) rejection */
    {
        uint8_t *uc = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
        uint8_t pkt[64];
        uint8_t out[128];
        uint32_t hid = 1u;
        uint32_t pid = 1u;
        assert(uc != NULL);
        zizhan_vpu_queues_init(uc, ZIZHAN_VPU_IOVA_BASE, NULL);
        assert(zizhan_vpu_hfi_build_power_collapse(pkt, sizeof(pkt), &hid, &pid) == 64u);

        volatile struct qcom_iris_queue_table *tbl = (volatile struct qcom_iris_queue_table *)(uintptr_t)uc;
        const uint32_t q_words = ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE / 4u;
        const uint32_t bad_indices[3] = {q_words, 0x40000001u, 0x80000000u};
        for (size_t i = 0u; i < 3u; ++i) {
            tbl->q_hdr[ZIZHAN_IRIS_CMD_Q].write_idx = bad_indices[i];
            tbl->q_hdr[ZIZHAN_IRIS_CMD_Q].read_idx = 0u;
            assert(zizhan_vpu_queue_write(uc, pkt, 64u) == -1);

            tbl->q_hdr[ZIZHAN_IRIS_CMD_Q].write_idx = 0u;
            tbl->q_hdr[ZIZHAN_IRIS_CMD_Q].read_idx = bad_indices[i];
            assert(zizhan_vpu_queue_write(uc, pkt, 64u) == -1);

            tbl->q_hdr[ZIZHAN_IRIS_MSG_Q].write_idx = bad_indices[i];
            tbl->q_hdr[ZIZHAN_IRIS_MSG_Q].read_idx = 1u; /* 0x40000001u * 4u wraps to 4u == 1u * 4u! */
            assert(zizhan_vpu_queue_read(uc, ZIZHAN_IRIS_MSG_Q, out, sizeof(out)) == -1);

            tbl->q_hdr[ZIZHAN_IRIS_MSG_Q].write_idx = 2u;
            tbl->q_hdr[ZIZHAN_IRIS_MSG_Q].read_idx = bad_indices[i];
            assert(zizhan_vpu_queue_read(uc, ZIZHAN_IRIS_MSG_Q, out, sizeof(out)) == -1);
        }
        free(uc);
    }
}

/* Gate A Round 1 Regression #5:
 *   - Step 4 smmu_map_queues returning 0 with illegal sfr_iova or NULL pointer immediately calls
 *     smmu_unmap_queues before smmu_lease_unlock (0 SMMU CB / page leaks);
 *   - Step 7 failures after PAS_AUTH_AND_RESET(9) (mp_video_var fail, CTRL_STATUS=0x4, timeout)
 *     execute zizhan_vpu_vidc_power_off_seq (NOC LPI handshake) strictly BEFORE PAS_SHUTDOWN(9). */
static void test_vpu_rollback01_smmu_leak_and_step7_noc_lpi(void) {
    const ZizhanVpuFwSegment segs[1] = {
        {0x1000ULL, 0x2000ULL, 0x4000ULL, 0x00000ULL, 1u},
    };
    const ZizhanVpuPhysRange pages[2] = {
        {0x88000000ULL, 0x200000ULL},
        {0x89000000ULL, 0x200000ULL},
    };

    /* 5a. Step 4 SMMU map returns 0 with bad sfr_iova (submode 2), NULL uc_va (3), NULL sfr_va (4) */
    for (int sub = 2; sub <= 4; ++sub) {
        MockHw m;
        mock_hw_init(&m);
        m.fail_at_step = ZIZHAN_VPU_STEP_4_SMMU_MAP;
        m.fail_submode = sub;
        ZizhanVpuProbeOps ops = make_mock_ops(&m);
        ZizhanVpuProbeRequest req = make_valid_request(segs, 1u, pages, 2u);
        ZizhanVpuProbeState st;
        const int rc = zizhan_vpu_probe2_run(&req, &ops, &st);
        assert(rc == ZIZHAN_VPU_ERR_SMMU_MAP);
        assert(st.failed_step == ZIZHAN_VPU_STEP_4_SMMU_MAP);
        assert(m.smmu_unmap_calls == 1);
        assert(m.smmu_cb_mapped == 0);
        assert(m.smmu_lock_depth == 0);
        assert_all_resources_clean(&m, &st);
        mock_hw_destroy(&m);
    }

    /* 5b. Step 7 failures (submode 0=mp_video_var, 1=CTRL_STATUS 0x4, 2=CTRL_STATUS timeout) */
    const int exp_rc[3] = {
        ZIZHAN_VPU_ERR_MP_VIDEO_VAR,
        ZIZHAN_VPU_ERR_CTRL_BOOT,
        ZIZHAN_VPU_ERR_CTRL_BOOT,
    };
    for (int sub = 0; sub <= 2; ++sub) {
        MockHw m;
        mock_hw_init(&m);
        m.fail_at_step = ZIZHAN_VPU_STEP_7_CP_AND_PRESET;
        m.fail_submode = sub;
        ZizhanVpuProbeOps ops = make_mock_ops(&m);
        ZizhanVpuProbeRequest req = make_valid_request(segs, 1u, pages, 2u);
        ZizhanVpuProbeState st;
        const int rc = zizhan_vpu_probe2_run(&req, &ops, &st);
        assert(rc == exp_rc[sub]);
        assert(st.failed_step == ZIZHAN_VPU_STEP_7_CP_AND_PRESET);
        assert(m.vcodec_idle_polls >= (int)ZIZHAN_VPU_VPP_PIPES);
        assert(m.mvp_noc_resets == 1);
        assert(m.ahb_bridge_sync_step == 3);
        assert(m.dbg_lpi_step == 4);
        assert(m.noc_lpi_handshakes == 1);

        int pas_shut_idx = -1;
        int hw_off_idx = -1;
        int mvs0_off_idx = -1;
        int ctrl_lpi_idx = -1;
        int clk_off_idx = -1;
        for (uint32_t t = 0u; t < m.trace_len; ++t) {
            if (m.trace[t] == OP_PAS_SHUTDOWN) {
                pas_shut_idx = (int)t;
            } else if (m.trace[t] == OP_VIDC_HW_OFF) {
                hw_off_idx = (int)t;
            } else if (m.trace[t] == OP_MVS0_OFF) {
                mvs0_off_idx = (int)t;
            } else if (m.trace[t] == OP_VIDC_CTRL_LPI) {
                ctrl_lpi_idx = (int)t;
            } else if (m.trace[t] == OP_CLOCKS_OFF) {
                clk_off_idx = (int)t;
            }
        }
        assert(pas_shut_idx >= 0 && hw_off_idx > pas_shut_idx);
        assert(mvs0_off_idx > hw_off_idx && ctrl_lpi_idx > mvs0_off_idx && clk_off_idx > ctrl_lpi_idx);
        assert_all_resources_clean(&m, &st);
        mock_hw_destroy(&m);
    }
}

static void test_full_handshake_and_unmap_before_auth_invariant(void) {
    const ZizhanVpuFwSegment segs[2] = {
        {0x1000ULL, 0x1003ULL, 0x2000ULL, 0x00000ULL, 1u}, /* odd file_size exercises unaligned BSS tail zeroing! */
        {0x3000ULL, 0x4000ULL, 0x8000ULL, 0x10000ULL, 1u},
    };
    const ZizhanVpuPhysRange scattered_pages[3] = {
        {0x88000000ULL, 0x100000ULL},
        {0x92400000ULL, 0x200000ULL},
        {0x900000000ULL, 0x100000ULL}, /* scattered high bank < 36-bit */
    };

    /* 1. Direct state-machine check: PAS_AUTH_AND_RESET MUST fail if carveout_wc_mapped != 0 */
    MockHw m;
    mock_hw_init(&m);
    ZizhanVpuProbeOps ops = make_mock_ops(&m);
    ZizhanVpuProbeState direct_st;
    zizhan_vpu_state_zero(&direct_st);
    direct_st.pas_initialized = 1;
    direct_st.carveout_wc_mapped = 1;
    direct_st.carveout_unmapped_before_auth = 0;
    assert(zizhan_vpu_pas_auth_and_reset_checked(&direct_st, &ops) == ZIZHAN_VPU_ERR_UNMAP_REQUIRED);
    assert(direct_st.auth_blocked_while_mapped == 1);
    assert(m.pas_auth_calls == 0);
    mock_hw_destroy(&m);

    /* 2. Full 10-step normal handshake + PAS_SHUTDOWN EBUSY retry + strict LIFO teardown */
    mock_hw_init(&m);
    m.pas_shutdown_ebusy_once = 1;
    ops = make_mock_ops(&m);
    ZizhanVpuProbeRequest req = make_valid_request(segs, 2u, scattered_pages, 3u);
    ZizhanVpuProbeState st;
    const int rc = zizhan_vpu_probe2_run(&req, &ops, &st);
    assert(rc == ZIZHAN_VPU_OK);
    assert(st.probe_passed == 1);
    assert(st.last_step_reached == ZIZHAN_VPU_STEP_10_TEARDOWN);
    assert(st.failed_step == ZIZHAN_VPU_STEP_NONE);
    assert(strcmp(st.summary.fw_version, m.fw_banner) == 0);
    assert(m.pas_shutdown_calls == 2 && st.pas_shutdown_x0 == 0);
    assert(m.pll0_user_ctl_at_enable == (MOCK_PLL0_USER_RESERVED | ZIZHAN_VPU_PLL_OUT_MASK));
    assert(m.pll0_test_ctl_at_enable == MOCK_PLL0_TEST_RESERVED);
    assert(m.rcg_switched_to_pll0 == 1 && m.rcg_parked_to_tcxo == 1);

    /* Verify WC load + volatile uint64_t BSS zeroing actually wrote segment bytes & zeroed tails */
    assert(m.carveout_mem[0x0000] == 0x30u && m.carveout_mem[0x1002] == 0x30u);
    assert(m.carveout_mem[0x1003] == 0x00u && m.carveout_mem[0x1fff] == 0x00u);
    assert(m.carveout_mem[0x2000] == 0xa5u); /* untouched gap between segments */
    assert(m.carveout_mem[0x10000] == 0x31u && m.carveout_mem[0x13fff] == 0x31u);
    assert(m.carveout_mem[0x14000] == 0x00u && m.carveout_mem[0x17fff] == 0x00u);

    /* Verify strict ordering: map_wc < fw_write < unmap_wc < pas_auth */
    assert(m.wc_map_seq < m.fw_write_seq);
    assert(m.fw_write_seq < m.wc_unmap_seq);
    assert(m.wc_unmap_seq < m.pas_auth_seq);

    /* Verify exact forward & Step 10 PAS_SHUTDOWN -> two-phase power-off -> SMMU -> RPMh trace */
    const int expected_trace[] = {
        OP_RPMH_ON, OP_CLOCKS_ON, OP_SMMU_MAP, OP_PAS_INIT, OP_PAS_MEM_SETUP,
        OP_WC_MAP, OP_FW_WRITE, OP_FW_WRITE, OP_WC_UNMAP, OP_PAS_AUTH,
        OP_MP_VIDEO_VAR, OP_VIDC_BOOT, OP_HFI_INIT, OP_RECORD_PASS,
        /* Step 10 strict unload & two-phase power-off order: */
        OP_PAS_SHUTDOWN, OP_VIDC_HW_OFF, OP_MVS0_OFF, OP_VIDC_CTRL_LPI,
        OP_CLOCKS_OFF, OP_SMMU_UNMAP, OP_RPMH_OFF
    };
    assert(m.trace_len == (uint32_t)(sizeof(expected_trace) / sizeof(expected_trace[0])));
    for (uint32_t i = 0u; i < m.trace_len; ++i) {
        assert(m.trace[i] == expected_trace[i]);
    }
    assert(m.vcodec_idle_polls >= (int)ZIZHAN_VPU_VPP_PIPES);
    assert(m.mvp_noc_resets == 1 && m.ahb_bridge_sync_step == 3);
    assert(m.dbg_lpi_step == 4 && m.noc_lpi_handshakes == 1);
    assert_all_resources_clean(&m, &st);
    mock_hw_destroy(&m);
}

static void test_step_1_to_9_fault_injections(void) {
    const ZizhanVpuFwSegment segs[2] = {
        {0x1000ULL, 0x1000ULL, 0x2000ULL, 0x00000ULL, 1u},
        {0x3000ULL, 0x2000ULL, 0x4000ULL, 0x10000ULL, 1u},
    };
    const ZizhanVpuPhysRange pages[2] = {
        {0x88000000ULL, 0x200000ULL},
        {0x89000000ULL, 0x200000ULL},
    };

    typedef struct {
        int step;
        int submode;
        int expected_rc;
        int expect_pas_auth_calls;
    } FaultCase;

    const FaultCase cases[] = {
        {1, 0, ZIZHAN_VPU_ERR_FW_BOUNDS, 0},
        {1, 1, ZIZHAN_VPU_ERR_IOVA_BOUNDS, 0},
        {1, 2, ZIZHAN_VPU_ERR_PA_BOUNDS, 0},
        {2, 0, ZIZHAN_VPU_ERR_RPMH, 0},
        {3, 0, ZIZHAN_VPU_ERR_CLOCKS, 0},          /* PLL0 lock timeout */
        {3, 1, ZIZHAN_VPU_ERR_CLOCKS, 0},          /* MVS0 GDSC timeout -> rolls back MVS0C & AXI0 */
        {4, 0, ZIZHAN_VPU_ERR_SMMU_MAP, 0},        /* SMMU map failure -> unlocks smmu_lease_lock */
        {4, 1, ZIZHAN_VPU_ERR_SMMU_LOCK, 0},       /* SMMU lock busy */
        {4, 2, ZIZHAN_VPU_ERR_SMMU_MAP, 0},        /* SMMU map ok + bad sfr_iova -> unmaps & unlocks */
        {5, 0, ZIZHAN_VPU_ERR_PAS_INIT, 0},        /* PAS_INIT_IMAGE fail */
        {5, 1, ZIZHAN_VPU_ERR_PAS_MEM_SETUP, 0},   /* PAS_MEM_SETUP fail -> triggers PAS_SHUTDOWN */
        {6, 0, ZIZHAN_VPU_ERR_WC_MAP, 0},          /* WC map fail */
        {6, 1, ZIZHAN_VPU_ERR_FW_READ, 0},         /* FW read fail while WC mapped -> unmaps & PAS_SHUTDOWN */
        {6, 2, ZIZHAN_VPU_ERR_UNMAP_REQUIRED, 0},  /* unmap fail -> blocks PAS_AUTH_AND_RESET! */
        {6, 3, ZIZHAN_VPU_ERR_PAS_AUTH, 1},        /* PAS_AUTH_AND_RESET fail after unmap */
        {7, 0, ZIZHAN_VPU_ERR_MP_VIDEO_VAR, 1},    /* MP_VIDEO_VAR fail -> HW_OFF + PAS_SHUTDOWN */
        {7, 1, ZIZHAN_VPU_ERR_CTRL_BOOT, 1},       /* CTRL_STATUS 0x4 invalid UC -> HW_OFF + PAS_SHUTDOWN */
        {7, 2, ZIZHAN_VPU_ERR_CTRL_BOOT, 1},       /* CTRL_STATUS poll timeout -> HW_OFF + PAS_SHUTDOWN */
        {8, 0, ZIZHAN_VPU_ERR_HFI_TIMEOUT, 1},     /* HFI_SYS_INIT_DONE timeout + SFR capture */
        {8, 1, ZIZHAN_VPU_ERR_HFI_SYS_ERR, 1},     /* HFI_SYS_ERROR_WD_TIMEOUT + SFR capture */
        {9, 0, ZIZHAN_VPU_ERR_RECORD_PASS, 1},     /* Step 9 fail -> full HFI_PC + HW_OFF + PAS_SHUTDOWN */
    };

    for (size_t i = 0u; i < sizeof(cases) / sizeof(cases[0]); ++i) {
        MockHw m;
        mock_hw_init(&m);
        m.fail_at_step = cases[i].step;
        m.fail_submode = cases[i].submode;
        if (cases[i].step == 8) {
            m.sfr_crash_reason = "VFW_ASSERT:iris2_watchdog_line_412";
        }
        ZizhanVpuProbeOps ops = make_mock_ops(&m);
        ZizhanVpuProbeRequest req = make_valid_request(segs, 2u, pages, 2u);
        ZizhanVpuPhysRange bad_pages[2] = {pages[0], {1ULL << 36, 0x200000ULL}};
        if (cases[i].step == 1 && cases[i].submode == 0) {
            req.fw_span_bytes = ZIZHAN_VPU_REGION_SIZE + 4096ULL; /* > 7 MiB */
        } else if (cases[i].step == 1 && cases[i].submode == 1) {
            req.queue_iova = 0x25400000u; /* < 0x25800000 */
        } else if (cases[i].step == 1 && cases[i].submode == 2) {
            req.queue_pages = bad_pages;
        }

        ZizhanVpuProbeState st;
        const int rc = zizhan_vpu_probe2_run(&req, &ops, &st);
        assert(rc == cases[i].expected_rc);
        assert(st.probe_passed == 0);
        assert((int)st.failed_step == cases[i].step);
        assert(m.pas_auth_calls == cases[i].expect_pas_auth_calls);
        if (cases[i].step == 6 && cases[i].submode == 2) {
            assert(st.auth_blocked_while_mapped == 1);
        }
        if (cases[i].step == 8) {
            assert(strcmp(st.sfr_message, "VFW_ASSERT:iris2_watchdog_line_412") == 0);
        }

        /* Verify LIFO pairing: every OP_*_ON acquired before failure was paired in reverse! */
        if (cases[i].step >= 3) {
            assert(m.trace[0] == OP_RPMH_ON);
            assert(m.trace[m.trace_len - 1u] == OP_RPMH_OFF);
        }
        if (cases[i].step >= 5 && !(cases[i].step == 5 && cases[i].submode == 0)) {
            int saw_pas_shut = 0;
            for (uint32_t t = 0u; t < m.trace_len; ++t) {
                if (m.trace[t] == OP_PAS_SHUTDOWN) {
                    saw_pas_shut = 1;
                }
            }
            assert(saw_pas_shut == 1);
        }
        assert_all_resources_clean(&m, &st);
        mock_hw_destroy(&m);
    }
}

static void test_vpu01a_pm_and_1080p_budget_policy(void) {
    ZizhanVpuPmState pm;
    zizhan_vpu_pm_init(&pm, 0u);
    assert(pm.autosuspend_delay_ms == 1500u);
    assert(zizhan_vpu_pm_rpmh_votes_wanted(&pm) == 0);

    /* Session 1 powers on; Session 2 keeps power; release to 0 arms 1500 ms autosuspend */
    assert(zizhan_vpu_pm_acquire(&pm, 1000ULL) == ZIZHAN_VPU_PM_ACT_POWER_ON);
    assert(zizhan_vpu_pm_rpmh_votes_wanted(&pm) == 1);
    assert(zizhan_vpu_pm_acquire(&pm, 1100ULL) == ZIZHAN_VPU_PM_ACT_NONE);
    assert(pm.active_sessions == 2u);

    assert(zizhan_vpu_pm_release(&pm, 1200ULL) == ZIZHAN_VPU_PM_ACT_NONE);
    assert(pm.idle_timer_armed == 0);
    assert(zizhan_vpu_pm_release(&pm, 2000ULL) == ZIZHAN_VPU_PM_ACT_NONE);
    assert(pm.idle_timer_armed == 1 && pm.idle_deadline_ms == 3500ULL);

    /* Before 1500 ms: stays on; re-acquiring cancels autosuspend without glitch */
    assert(zizhan_vpu_pm_poll_idle(&pm, 3499ULL) == ZIZHAN_VPU_PM_ACT_NONE);
    assert(zizhan_vpu_pm_acquire(&pm, 3499ULL) == ZIZHAN_VPU_PM_ACT_NONE);
    assert(pm.idle_timer_armed == 0 && pm.power_on_count == 1u);

    /* Release again at 4000 ms -> expires at 5500 ms -> powers off & drops RPMh votes to 0 */
    assert(zizhan_vpu_pm_release(&pm, 4000ULL) == ZIZHAN_VPU_PM_ACT_NONE);
    assert(zizhan_vpu_pm_poll_idle(&pm, 5499ULL) == ZIZHAN_VPU_PM_ACT_NONE);
    assert(zizhan_vpu_pm_poll_idle(&pm, 5500ULL) == ZIZHAN_VPU_PM_ACT_POWER_OFF);
    assert(zizhan_vpu_pm_rpmh_votes_wanted(&pm) == 0);
    assert(pm.autosuspend_count == 1u);

    /* ZizhanSleep forced preemption while active session is open! */
    assert(zizhan_vpu_pm_acquire(&pm, 6000ULL) == ZIZHAN_VPU_PM_ACT_POWER_ON);
    assert(zizhan_vpu_pm_rpmh_votes_wanted(&pm) == 1);
    assert(zizhan_vpu_pm_on_system_sleep(&pm) == ZIZHAN_VPU_PM_ACT_POWER_OFF);
    assert(zizhan_vpu_pm_rpmh_votes_wanted(&pm) == 0);
    assert(pm.sleep_force_suspend_count == 1u);
    assert(zizhan_vpu_pm_acquire(&pm, 6100ULL) == ZIZHAN_VPU_PM_ACT_REJECT_SLEEPING);
    assert(zizhan_vpu_pm_ensure_awake_for_work(&pm) == ZIZHAN_VPU_PM_ACT_REJECT_SLEEPING);

    /* Wake keeps VPU at 0 mW until actual frame work arrives on demand */
    assert(zizhan_vpu_pm_on_system_wake(&pm) == ZIZHAN_VPU_PM_ACT_NONE);
    assert(zizhan_vpu_pm_rpmh_votes_wanted(&pm) == 0);
    assert(zizhan_vpu_pm_ensure_awake_for_work(&pm) == ZIZHAN_VPU_PM_ACT_POWER_ON);
    assert(zizhan_vpu_pm_rpmh_votes_wanted(&pm) == 1);
    assert(zizhan_vpu_pm_release(&pm, 7000ULL) == ZIZHAN_VPU_PM_ACT_NONE);
    assert(zizhan_vpu_pm_poll_idle(&pm, 8500ULL) == ZIZHAN_VPU_PM_ACT_POWER_OFF);
    assert(zizhan_vpu_pm_rpmh_votes_wanted(&pm) == 0);

    /* 1080p vs 4K decode budget policy */
    uint64_t est = 0ULL;
    assert(zizhan_vpu_check_decode_budget(ZIZHAN_HFI_CODEC_DECODE_AVC, 1920u, 1080u, 60u,
                                          8u, 8u, 0ULL, &est) == ZIZHAN_VPU_DECODE_ALLOW_HW);
    assert(est > 24ULL * 1024ULL * 1024ULL && est <= ZIZHAN_VPU_MAX_SESSION_BYTES);

    assert(zizhan_vpu_check_decode_budget(ZIZHAN_HFI_CODEC_DECODE_HEVC, 1920u, 1088u, 60u,
                                          8u, 16u, 0ULL, &est) == ZIZHAN_VPU_DECODE_ALLOW_HW);
    assert(est <= ZIZHAN_VPU_MAX_SESSION_BYTES);

    /* 4K / QHD / >1088 / >60fps / excessive DPB / unsupported codec -> graceful SW fallback */
    assert(zizhan_vpu_check_decode_budget(ZIZHAN_HFI_CODEC_DECODE_HEVC, 3840u, 2160u, 30u,
                                          8u, 8u, 0ULL, &est) == ZIZHAN_VPU_DECODE_FALLBACK_SW_RES);
    assert(est > 150ULL * 1024ULL * 1024ULL);
    assert(zizhan_vpu_check_decode_budget(ZIZHAN_HFI_CODEC_DECODE_AVC, 2560u, 1440u, 60u,
                                          8u, 8u, 0ULL, NULL) == ZIZHAN_VPU_DECODE_FALLBACK_SW_RES);
    assert(zizhan_vpu_check_decode_budget(ZIZHAN_HFI_CODEC_DECODE_AVC, 1920u, 1089u, 60u,
                                          8u, 8u, 0ULL, NULL) == ZIZHAN_VPU_DECODE_FALLBACK_SW_RES);
    assert(zizhan_vpu_check_decode_budget(ZIZHAN_HFI_CODEC_DECODE_AVC, 1920u, 1080u, 120u,
                                          8u, 8u, 0ULL, NULL) == ZIZHAN_VPU_DECODE_FALLBACK_SW_FPS);
    assert(zizhan_vpu_check_decode_budget(ZIZHAN_HFI_CODEC_DECODE_HEVC, 1920u, 1080u, 60u,
                                          10u, 16u, 0ULL, NULL) == ZIZHAN_VPU_DECODE_FALLBACK_SW_DPB);
    assert(zizhan_vpu_check_decode_budget(ZIZHAN_HFI_CODEC_DECODE_AVC, 1920u, 1080u, 60u,
                                          8u, 8u, 180ULL * 1024ULL * 1024ULL, NULL) == ZIZHAN_VPU_DECODE_FALLBACK_SW_DPB);
    assert(zizhan_vpu_check_decode_budget(7u /* AV1 */, 1280u, 720u, 30u,
                                          8u, 8u, 0ULL, NULL) == ZIZHAN_VPU_DECODE_FALLBACK_SW_CODEC);
}

typedef struct {
    const uint8_t *data;
    size_t len;
} MemFwBuf;

static int mem_fw_read(void *ctx, uint64_t offset, void *to, size_t length) {
    const MemFwBuf *b = (const MemFwBuf *)ctx;
    if (!b || (!b->data && b->len > 0u)) {
        return -1;
    }
    if (offset > (uint64_t)b->len || (uint64_t)length > (uint64_t)b->len - offset) {
        return -1;
    }
    if (length > 0u) {
        memcpy(to, b->data + (size_t)offset, length);
    }
    return 0;
}

static void put_u16_le(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xffu);
    p[1] = (uint8_t)((v >> 8) & 0xffu);
}

static void put_u32_le(uint8_t *p, uint32_t v) {
    zizhan_vpu_le32_put(p, v);
}

static void put_u64_le(uint8_t *p, uint64_t v) {
    put_u32_le(p, (uint32_t)(v & 0xffffffffu));
    put_u32_le(p + 4u, (uint32_t)(v >> 32));
}

static void write_elf32_phdr(uint8_t *dst, uint32_t p_type, uint32_t p_offset,
                             uint32_t p_vaddr, uint32_t p_paddr,
                             uint32_t p_filesz, uint32_t p_memsz,
                             uint32_t p_flags, uint32_t p_align) {
    put_u32_le(dst + 0x00u, p_type);
    put_u32_le(dst + 0x04u, p_offset);
    put_u32_le(dst + 0x08u, p_vaddr);
    put_u32_le(dst + 0x0cu, p_paddr);
    put_u32_le(dst + 0x10u, p_filesz);
    put_u32_le(dst + 0x14u, p_memsz);
    put_u32_le(dst + 0x18u, p_flags);
    put_u32_le(dst + 0x1cu, p_align);
}

static void write_elf64_phdr(uint8_t *dst, uint32_t p_type, uint32_t p_flags,
                             uint64_t p_offset, uint64_t p_vaddr, uint64_t p_paddr,
                             uint64_t p_filesz, uint64_t p_memsz, uint64_t p_align) {
    put_u32_le(dst + 0x00u, p_type);
    put_u32_le(dst + 0x04u, p_flags);
    put_u64_le(dst + 0x08u, p_offset);
    put_u64_le(dst + 0x10u, p_vaddr);
    put_u64_le(dst + 0x18u, p_paddr);
    put_u64_le(dst + 0x20u, p_filesz);
    put_u64_le(dst + 0x28u, p_memsz);
    put_u64_le(dst + 0x30u, p_align);
}

/* Builds a synthetic 20-PH ELF32 Xtensa .mbn matching the exact SM8475 vpu20_4v.mbn structure:
 *   PH[0]:     PT_NULL header (692 B)
 *   PH[1..18]: 18 PT_LOAD relocatable headers (14 non-zero + 4 zero-memsz placeholders),
 *              spanning [0x0f500000, 0x0fbff020) -> exact 0x00700000 (7 MiB) rounded span!
 *   PH[19]:    PT_NULL | QCOM_MDT_TYPE_HASH (4232 B) -> meta_bytes = 4924 B. */
static uint8_t *build_synthetic_iris2_elf32(size_t *out_len) {
    const size_t total_len = 0x10000u; /* 64 KiB compact file backing */
    uint8_t *img = (uint8_t *)calloc(1u, total_len);
    assert(img != NULL);

    /* ELF32 LSB ET_EXEC EM_XTENSA (94) */
    img[0] = 0x7fu;
    img[1] = (uint8_t)'E';
    img[2] = (uint8_t)'L';
    img[3] = (uint8_t)'F';
    img[4] = 1u; /* ELFCLASS32 */
    img[5] = 1u; /* ELFDATA2LSB */
    img[6] = 1u; /* EV_CURRENT */
    put_u16_le(img + 16u, 2u);  /* ET_EXEC */
    put_u16_le(img + 18u, 94u); /* EM_XTENSA */
    put_u32_le(img + 20u, 1u);
    put_u32_le(img + 24u, 0x0f500000u);
    put_u32_le(img + 28u, 52u); /* e_phoff */
    put_u32_le(img + 36u, 0x00000300u);
    put_u16_le(img + 40u, 52u);
    put_u16_le(img + 42u, 32u); /* e_phentsize */
    put_u16_le(img + 44u, 20u); /* e_phnum */

    uint8_t *ph = img + 52u;
    /* PH[0]: headers (52 + 20*32 = 692 = 0x2b4) */
    write_elf32_phdr(ph + 0u * 32u, 0u, 0u, 0u, 0u, 0x2b4u, 0u, 0x07000000u, 0u);

    const uint32_t reloc = QCOM_MDT_RELOCATABLE | 0x5u;
    /* 14 active PT_LOAD segments + 4 zero-memsz PT_LOAD placeholders (PH[10,12,14,16]) */
    uint32_t file_cur = 0x1000u;
    for (uint32_t i = 1u; i <= 9u; ++i) {
        const uint32_t paddr = 0x0f500000u + (i - 1u) * 0x10000u;
        const uint32_t fsz = 0x0800u;
        const uint32_t msz = 0x2000u;
        memset(img + file_cur, (int)(0x40u + i), fsz);
        write_elf32_phdr(ph + i * 32u, 1u, file_cur, paddr, paddr, fsz, msz, reloc, 0x1000u);
        file_cur += 0x1000u;
    }
    write_elf32_phdr(ph + 10u * 32u, 1u, 0u, 0x0f590000u, 0x0f590000u, 0u, 0u, reloc, 0x1000u);
    /* Pure BSS segments at PH[11,13,15,17] + zero placeholders at PH[12,14,16] */
    write_elf32_phdr(ph + 11u * 32u, 1u, 0u, 0x0f600000u, 0x0f600000u, 0u, 0x100000u, reloc, 0x1000u);
    write_elf32_phdr(ph + 12u * 32u, 1u, 0u, 0x0f700000u, 0x0f700000u, 0u, 0u, reloc, 0x1000u);
    write_elf32_phdr(ph + 13u * 32u, 1u, 0u, 0x0f700000u, 0x0f700000u, 0u, 0x100000u, reloc, 0x1000u);
    write_elf32_phdr(ph + 14u * 32u, 1u, 0u, 0x0f800000u, 0x0f800000u, 0u, 0u, reloc, 0x1000u);
    write_elf32_phdr(ph + 15u * 32u, 1u, 0u, 0x0f800000u, 0x0f800000u, 0u, 0x100000u, reloc, 0x1000u);
    write_elf32_phdr(ph + 16u * 32u, 1u, 0u, 0x0f900000u, 0x0f900000u, 0u, 0u, reloc, 0x1000u);
    write_elf32_phdr(ph + 17u * 32u, 1u, 0u, 0x0f900000u, 0x0f900000u, 0u, 0x2ff000u, reloc, 0x1000u);
    /* Tail segment PH[18]: paddr=0x0fbff000, memsz=0x20 -> max_paddr=0x0fbff020 -> span=0x700000! */
    memset(img + file_cur, 0x5au, 0x20u);
    write_elf32_phdr(ph + 18u * 32u, 1u, file_cur, 0x0fbff000u, 0x0fbff000u, 0x20u, 0x20u, reloc, 0x1000u);

    /* PH[19]: Hash segment (0x1088 B at offset 0xe000) */
    memset(img + 0xe000u, 0xa3u, 0x1088u);
    write_elf32_phdr(ph + 19u * 32u, 0u, 0xe000u, 0u, 0u, 0x1088u, 0x1088u, QCOM_MDT_TYPE_HASH, 0x1000u);

    *out_len = total_len;
    return img;
}

static uint8_t *build_synthetic_fixed_elf64(size_t *out_len) {
    const size_t total_len = 0x6000u;
    uint8_t *img = (uint8_t *)calloc(1u, total_len);
    assert(img != NULL);

    img[0] = 0x7fu;
    img[1] = (uint8_t)'E';
    img[2] = (uint8_t)'L';
    img[3] = (uint8_t)'F';
    img[4] = 2u; /* ELFCLASS64 */
    img[5] = 1u; /* ELFDATA2LSB */
    img[6] = 1u;
    put_u16_le(img + 16u, 2u);
    put_u16_le(img + 18u, 94u); /* EM_XTENSA */
    put_u32_le(img + 20u, 1u);
    put_u64_le(img + 24u, 0x85701000ULL);
    put_u64_le(img + 32u, 64ULL); /* e_phoff */
    put_u16_le(img + 52u, 64u);
    put_u16_le(img + 54u, 56u);   /* e_phentsize */
    put_u16_le(img + 56u, 3u);    /* e_phnum */

    uint8_t *ph = img + 64u;
    /* PH[0]: headers (64 + 3*56 = 232) */
    write_elf64_phdr(ph + 0u * 56u, 0u, 0u, 0ULL, 0ULL, 0ULL, 232ULL, 0ULL, 4ULL);
    /* PH[1]: hash segment (512 B at 0x1000) */
    memset(img + 0x1000u, 0x77, 512u);
    write_elf64_phdr(ph + 1u * 56u, 0u, QCOM_MDT_TYPE_HASH, 0x1000ULL, 0ULL, 0ULL, 512ULL, 512ULL, 4096ULL);
    /* PH[2]: fixed PT_LOAD at 0x85701000 (offset +0x1000 inside video_region@0x85700000) */
    memset(img + 0x2000u, 0x66, 0x1000u);
    write_elf64_phdr(ph + 2u * 56u, 1u, 0x5u /* fixed */, 0x2000ULL,
                     0x85701000ULL, 0x85701000ULL, 0x1000ULL, 0x11000ULL, 4096ULL);

    *out_len = total_len;
    return img;
}

typedef struct {
    MockHw *hw;
    const uint8_t *fw_data;
    size_t fw_len;
} MockElfBridgeCtx;

static int mock_elf_read_fw_segment(void *ctx, uint32_t seg_index, uint64_t file_offset,
                                    volatile uint8_t *wc_dst, uint64_t file_size) {
    MockElfBridgeCtx *b = (MockElfBridgeCtx *)ctx;
    (void)seg_index;
    assert(b != NULL && b->hw != NULL && b->hw->pas_stage2_open == 1 && b->hw->wc_mappings == 1);
    if (file_offset > (uint64_t)b->fw_len || file_size > (uint64_t)b->fw_len - file_offset) {
        return -1;
    }
    b->hw->fw_write_seq = ++b->hw->seq;
    trace_push(b->hw, OP_FW_WRITE);
    zizhan_vpu_wc_copy(wc_dst, b->fw_data + (size_t)file_offset, (size_t)file_size);
    return 0;
}

static int mock_elf_rpmh(void *ctx, int en) { return mock_rpmh_vote(((MockElfBridgeCtx *)ctx)->hw, en); }
static int mock_elf_lock(void *ctx) { return mock_smmu_lock(((MockElfBridgeCtx *)ctx)->hw); }
static void mock_elf_unlock(void *ctx) { mock_smmu_unlock(((MockElfBridgeCtx *)ctx)->hw); }
static int mock_elf_smap(void *ctx, uint16_t sn, uint16_t sp, uint32_t qi, uint32_t ub,
                         const ZizhanVpuPhysRange *pg, uint32_t pc,
                         volatile uint8_t **uv, volatile uint32_t **sv, uint32_t *si) {
    return mock_smmu_map_queues(((MockElfBridgeCtx *)ctx)->hw, sn, sp, qi, ub, pg, pc, uv, sv, si);
}
static int mock_elf_sunmap(void *ctx) { return mock_smmu_unmap_queues(((MockElfBridgeCtx *)ctx)->hw); }
static int mock_elf_pinit(void *ctx, uint32_t p, uint64_t mp, uint64_t mb) {
    return mock_pas_init_image(((MockElfBridgeCtx *)ctx)->hw, p, mp, mb);
}
static int mock_elf_pmem(void *ctx, uint32_t p, uint64_t rp, uint64_t sb) {
    return mock_pas_mem_setup(((MockElfBridgeCtx *)ctx)->hw, p, rp, sb);
}
static int mock_elf_wcmap(void *ctx, uint64_t rp, uint64_t rb, volatile uint8_t **wv) {
    return mock_map_carveout_wc(((MockElfBridgeCtx *)ctx)->hw, rp, rb, wv);
}
static int mock_elf_wcunmap(void *ctx, volatile uint8_t *wv, uint64_t rb) {
    return mock_unmap_carveout_wc(((MockElfBridgeCtx *)ctx)->hw, wv, rb);
}
static int mock_elf_pauth(void *ctx, uint32_t p) {
    return mock_pas_auth_and_reset(((MockElfBridgeCtx *)ctx)->hw, p);
}
static int mock_elf_pshut(void *ctx, uint32_t p, int64_t *x0) {
    return mock_pas_shutdown(((MockElfBridgeCtx *)ctx)->hw, p, x0);
}
static int mock_elf_mpvar(void *ctx, uint32_t cs, uint32_t cz, uint32_t ns, uint32_t nz) {
    return mock_mp_video_var(((MockElfBridgeCtx *)ctx)->hw, cs, cz, ns, nz);
}
static void mock_elf_pause(void *ctx, uint32_t us) { mock_delay_us(((MockElfBridgeCtx *)ctx)->hw, us); }
static int mock_elf_pass(void *ctx, const ZizhanVpuProbeSummary *s) {
    return mock_record_pass(((MockElfBridgeCtx *)ctx)->hw, s);
}

typedef struct {
    FILE *fp;
    uint64_t size;
} HostFileCtx;

static int host_file_read(void *ctx, uint64_t offset, void *to, size_t length) {
    HostFileCtx *hf = (HostFileCtx *)ctx;
    if (!hf || !hf->fp || offset > hf->size || (uint64_t)length > hf->size - offset) {
        return -1;
    }
    if (length == 0u) {
        return 0;
    }
    if (fseek(hf->fp, (long)offset, SEEK_SET) != 0) {
        return -1;
    }
    return fread(to, 1u, length, hf->fp) == length ? 0 : -1;
}

static void test_elf_pt_load_and_region_bounds(void) {
    ZizhanVpuFwPlan *plan = (ZizhanVpuFwPlan *)calloc(1u, sizeof(*plan));
    assert(plan != NULL);

    /* 1. Path allowlist gate */
    assert(zizhan_vpu_fw_allow_path("/pong/firmware/vpu20_4v.mbn") == 1);
    assert(zizhan_vpu_fw_allow_path("/pong/vpu20_4v.mbn") == 1);
    assert(zizhan_vpu_fw_allow_path(NULL) == 0);
    assert(zizhan_vpu_fw_allow_path("") == 0);
    assert(zizhan_vpu_fw_allow_path("/pong/firmware/../vpu20_4v.mbn") == 0);
    assert(zizhan_vpu_fw_allow_path("/pong/firmware/adsp.mbn") == 0);
    assert(zizhan_vpu_fw_allow_path("/private/var/mobile/vpu20_4v.mbn") == 0);

    /* 2. Valid relocatable 20-PH ELF32 Xtensa image + full probe=2 execution */
    {
        size_t len = 0u;
        uint8_t *raw = build_synthetic_iris2_elf32(&len);
        MemFwBuf mb = {raw, len};
        assert(zizhan_vpu_fw_parse_and_place(plan, len, mem_fw_read, &mb) == ZIZHAN_VPU_FW_OK);
        assert(plan->e_machine == ZIZHAN_VPU_FW_EM_XTENSA);
        assert(plan->segment_count == 20u);
        assert(plan->pt_load_total == 18u);
        assert(plan->loadable_count == 14u);
        assert(plan->relocatable == 1);
        assert(plan->min_paddr == 0x0f500000ULL);
        assert(plan->max_paddr == 0x0fbff020ULL);
        assert(plan->span_bytes == ZIZHAN_VPU_REGION_SIZE); /* exact 0x00700000 */
        assert(plan->meta_bytes == 0x2b4ULL + 0x1088ULL);    /* 4924 B */

        uint8_t *meta = (uint8_t *)calloc(1u, 8192u);
        assert(meta != NULL);
        assert(zizhan_vpu_fw_extract_metadata(plan, mem_fw_read, &mb, meta, 8192u) == ZIZHAN_VPU_FW_OK);
        assert(meta[0] == 0x7fu && meta[1] == 'E' && meta[0x2b4] == 0xa3u);

        /* Run full 10-step probe=2 state machine directly on parsed ELF segments */
        MockHw *m = (MockHw *)calloc(1u, sizeof(*m));
        ZizhanVpuProbeState *st = (ZizhanVpuProbeState *)calloc(1u, sizeof(*st));
        assert(m != NULL && st != NULL);
        mock_hw_init(m);
        MockElfBridgeCtx bctx = {m, raw, len};
        ZizhanVpuProbeOps ops = make_mock_ops(m);
        ops.context = &bctx;
        ops.rpmh_vote = mock_elf_rpmh;
        ops.smmu_lease_lock = mock_elf_lock;
        ops.smmu_lease_unlock = mock_elf_unlock;
        ops.smmu_map_queues = mock_elf_smap;
        ops.smmu_unmap_queues = mock_elf_sunmap;
        ops.pas_init_image = mock_elf_pinit;
        ops.pas_mem_setup = mock_elf_pmem;
        ops.map_carveout_wc = mock_elf_wcmap;
        ops.read_fw_segment = mock_elf_read_fw_segment;
        ops.unmap_carveout_wc = mock_elf_wcunmap;
        ops.pas_auth_and_reset = mock_elf_pauth;
        ops.pas_shutdown = mock_elf_pshut;
        ops.mp_video_var = mock_elf_mpvar;
        ops.poll_pause_us = mock_elf_pause;
        ops.record_pass = mock_elf_pass;

        const ZizhanVpuPhysRange qpages[2] = {
            {0x88000000ULL, 0x200000ULL},
            {0x89000000ULL, 0x200000ULL},
        };
        ZizhanVpuProbeRequest req = make_valid_request(plan->segments, plan->segment_count, qpages, 2u);
        req.fw_span_bytes = plan->span_bytes;
        req.meta_pa = 0x80400000ULL;
        req.meta_bytes = plan->meta_bytes;
        req.relocatable = plan->relocatable;

        assert(zizhan_vpu_probe2_run(&req, &ops, st) == ZIZHAN_VPU_OK);
        assert(st->probe_passed == 1);
        assert(m->carveout_mem[0] == 0x41u);
        assert(m->carveout_mem[0x0800] == 0x00u); /* BSS tail zeroed */
        assert(m->carveout_mem[0x6ff000] == 0x5au && m->carveout_mem[0x6ff01f] == 0x5au);
        assert(m->wc_unmap_seq < m->pas_auth_seq);
        assert_all_resources_clean(m, st);

        mock_hw_destroy(m);
        free(st);
        free(m);
        free(meta);
        free(raw);
    }

    /* 3. Valid fixed (non-relocatable) ELF64 Xtensa image at 0x85701000 */
    {
        size_t len = 0u;
        uint8_t *raw = build_synthetic_fixed_elf64(&len);
        MemFwBuf mb = {raw, len};
        assert(zizhan_vpu_fw_parse_and_place(plan, len, mem_fw_read, &mb) == ZIZHAN_VPU_FW_OK);
        assert(plan->relocatable == 0);
        assert(plan->loadable_count == 1u);
        assert(plan->segments[2].region_offset == 0x1000ULL);
        assert(plan->span_bytes == 0x12000ULL);
        free(raw);
    }

    /* 4. Empty, truncated and >16 MiB file rejection */
    {
        uint8_t tiny[64] = {0};
        MemFwBuf empty_b = {tiny, 0u};
        MemFwBuf short_b = {tiny, 51u};
        assert(zizhan_vpu_fw_parse_and_place(NULL, 64u, mem_fw_read, &short_b) == ZIZHAN_VPU_FW_ERR_ARG);
        assert(zizhan_vpu_fw_parse_and_place(plan, 0ULL, mem_fw_read, &empty_b) == ZIZHAN_VPU_FW_ERR_FILE_SIZE);
        assert(zizhan_vpu_fw_parse_and_place(plan, 51ULL, mem_fw_read, &short_b) == ZIZHAN_VPU_FW_ERR_FILE_SIZE);
        assert(zizhan_vpu_fw_parse_and_place(plan, ZIZHAN_VPU_FW_MAX_FILE_BYTES + 1ULL,
                                             mem_fw_read, &short_b) == ZIZHAN_VPU_FW_ERR_FILE_SIZE);

        size_t len64 = 0u;
        uint8_t *raw64 = build_synthetic_fixed_elf64(&len64);
        MemFwBuf trunc64 = {raw64, 63u};
        assert(zizhan_vpu_fw_parse_and_place(plan, 63ULL, mem_fw_read, &trunc64) == ZIZHAN_VPU_FW_ERR_FILE_SIZE);
        free(raw64);
    }

    /* 5. Bad ELF magic, big-endian, bad ELF class, and non-Xtensa e_machine */
    {
        size_t len = 0u;
        uint8_t *raw = build_synthetic_iris2_elf32(&len);
        MemFwBuf mb = {raw, len};

        raw[0] = 0x00u;
        assert(zizhan_vpu_fw_parse_and_place(plan, len, mem_fw_read, &mb) == ZIZHAN_VPU_FW_ERR_NOT_ELF);
        raw[0] = 0x7fu;

        raw[5] = 2u; /* ELFDATA2MSB big-endian */
        assert(zizhan_vpu_fw_parse_and_place(plan, len, mem_fw_read, &mb) == ZIZHAN_VPU_FW_ERR_NOT_ELF);
        raw[5] = 1u;

        raw[4] = 3u; /* invalid ei_class */
        assert(zizhan_vpu_fw_parse_and_place(plan, len, mem_fw_read, &mb) == ZIZHAN_VPU_FW_ERR_NOT_ELF);
        raw[4] = 1u;

        put_u16_le(raw + 18u, 183u); /* EM_AARCH64 instead of EM_XTENSA=94 */
        assert(zizhan_vpu_fw_parse_and_place(plan, len, mem_fw_read, &mb) == ZIZHAN_VPU_FW_ERR_MACHINE);
        free(raw);
    }

    /* 6. p_memsz overflow, p_filesz > p_memsz, > 0x700000 span, negative/wraparound offsets,
     *    missing/OOB hash segment, and overlapping PT_LOAD segments */
    {
        size_t len32 = 0u;
        uint8_t *raw32 = build_synthetic_iris2_elf32(&len32);
        MemFwBuf mb32 = {raw32, len32};

        /* 6a. Exceeding 0x700000 by 1 page (PH[18] memsz = 0x1001 -> max = 0x0fc00001 -> span = 0x701000) */
        put_u32_le(raw32 + 52u + 18u * 32u + 0x14u, 0x1001u);
        assert(zizhan_vpu_fw_parse_and_place(plan, len32, mem_fw_read, &mb32) == ZIZHAN_VPU_FW_ERR_SPAN_BOUNDS);
        put_u32_le(raw32 + 52u + 18u * 32u + 0x14u, 0x20u);

        /* 6b. Unaligned relocatable min_paddr (0x0f500100) */
        put_u32_le(raw32 + 52u + 1u * 32u + 0x0cu, 0x0f500100u);
        assert(zizhan_vpu_fw_parse_and_place(plan, len32, mem_fw_read, &mb32) == ZIZHAN_VPU_FW_ERR_SPAN_BOUNDS);
        put_u32_le(raw32 + 52u + 1u * 32u + 0x0cu, 0x0f500000u);

        /* 6c. p_filesz > p_memsz */
        put_u32_le(raw32 + 52u + 1u * 32u + 0x10u, 0x3000u);
        assert(zizhan_vpu_fw_parse_and_place(plan, len32, mem_fw_read, &mb32) == ZIZHAN_VPU_FW_ERR_BAD_PHDR);
        put_u32_le(raw32 + 52u + 1u * 32u + 0x10u, 0x0800u);

        /* 6d. Overlapping PT_LOAD segments (PH[2] paddr = 0x0f501000 overlaps PH[1] [0x0f500000, 0x0f502000)) */
        put_u32_le(raw32 + 52u + 2u * 32u + 0x0cu, 0x0f501000u);
        assert(zizhan_vpu_fw_parse_and_place(plan, len32, mem_fw_read, &mb32) == ZIZHAN_VPU_FW_ERR_REGION_PLACE);
        put_u32_le(raw32 + 52u + 2u * 32u + 0x0cu, 0x0f510000u);

        /* 6e. Missing hash segment & OOB hash offset */
        put_u32_le(raw32 + 52u + 19u * 32u + 0x18u, 0u);
        assert(zizhan_vpu_fw_parse_and_place(plan, len32, mem_fw_read, &mb32) == ZIZHAN_VPU_FW_ERR_NO_HASH);
        put_u32_le(raw32 + 52u + 19u * 32u + 0x18u, QCOM_MDT_TYPE_HASH);
        put_u32_le(raw32 + 52u + 19u * 32u + 0x04u, 0xff80u); /* 0xff80 + 0x1088 > 0x10000 */
        assert(zizhan_vpu_fw_parse_and_place(plan, len32, mem_fw_read, &mb32) == ZIZHAN_VPU_FW_ERR_BAD_PHDR);
        free(raw32);

        /* 6f. 64-bit p_memsz wraparound, negative/wraparound p_offset & e_phoff, and fixed OOB */
        size_t len64 = 0u;
        uint8_t *raw64 = build_synthetic_fixed_elf64(&len64);
        MemFwBuf mb64 = {raw64, len64};

        /* p_paddr + p_memsz wraps 64-bit */
        put_u64_le(raw64 + 64u + 2u * 56u + 0x18u, 0xfffffffffffff000ULL);
        put_u64_le(raw64 + 64u + 2u * 56u + 0x28u, 0x2000ULL);
        assert(zizhan_vpu_fw_parse_and_place(plan, len64, mem_fw_read, &mb64) == ZIZHAN_VPU_FW_ERR_BAD_PHDR);

        /* max_address within 0xfff of UINT64_MAX (guards +0xfff wraparound in span rounding) */
        put_u32_le(raw64 + 64u + 2u * 56u + 0x04u, QCOM_MDT_RELOCATABLE | 0x5u);
        put_u64_le(raw64 + 64u + 2u * 56u + 0x18u, 0xffffffffffffe000ULL);
        put_u64_le(raw64 + 64u + 2u * 56u + 0x28u, 0x1010ULL);
        assert(zizhan_vpu_fw_parse_and_place(plan, len64, mem_fw_read, &mb64) == ZIZHAN_VPU_FW_ERR_SPAN_BOUNDS);
        put_u32_le(raw64 + 64u + 2u * 56u + 0x04u, 0x5u);

        /* Fixed segment crossing 0x85e00000 (end of 7 MiB video_region) */
        put_u64_le(raw64 + 64u + 2u * 56u + 0x18u, 0x85df0000ULL);
        put_u64_le(raw64 + 64u + 2u * 56u + 0x28u, 0x20000ULL);
        assert(zizhan_vpu_fw_parse_and_place(plan, len64, mem_fw_read, &mb64) == ZIZHAN_VPU_FW_ERR_REGION_PLACE);

        /* Fixed segment below 0x85700000 */
        put_u64_le(raw64 + 64u + 2u * 56u + 0x18u, 0x856ff000ULL);
        put_u64_le(raw64 + 64u + 2u * 56u + 0x28u, 0x2000ULL);
        assert(zizhan_vpu_fw_parse_and_place(plan, len64, mem_fw_read, &mb64) == ZIZHAN_VPU_FW_ERR_REGION_PLACE);
        put_u64_le(raw64 + 64u + 2u * 56u + 0x18u, 0x85701000ULL);
        put_u64_le(raw64 + 64u + 2u * 56u + 0x28u, 0x11000ULL);

        /* Negative / 64-bit wraparound p_offset */
        put_u64_le(raw64 + 64u + 2u * 56u + 0x08u, (uint64_t)(int64_t)-4096LL);
        assert(zizhan_vpu_fw_parse_and_place(plan, len64, mem_fw_read, &mb64) == ZIZHAN_VPU_FW_ERR_BAD_PHDR);
        put_u64_le(raw64 + 64u + 2u * 56u + 0x08u, 0x2000ULL);

        /* Wraparound e_phoff */
        put_u64_le(raw64 + 32u, UINT64_MAX - 16ULL);
        assert(zizhan_vpu_fw_parse_and_place(plan, len64, mem_fw_read, &mb64) == ZIZHAN_VPU_FW_ERR_BAD_PHDR);
        free(raw64);
    }

    /* 7. Optional read-only verification against real vpu20_4v.mbn when present locally */
    {
        char default_path[512];
        const char *real_mbn = getenv("ZIZHAN_VPU_REAL_MBN");
        const char *zsrc = getenv("ZIZHAN_SRC");
        default_path[0] = '\0';
        if ((!real_mbn || real_mbn[0] == '\0') && zsrc && zsrc[0] != '\0') {
            const int n = snprintf(default_path, sizeof(default_path),
                                   "%s/work/firmware/iris2/vpu20_4v.mbn", zsrc);
            if (n > 0 && (size_t)n < sizeof(default_path)) {
                real_mbn = default_path;
            }
        }
        if (real_mbn && real_mbn[0] != '\0') {
            FILE *fp = fopen(real_mbn, "rb");
            if (fp) {
                assert(fseek(fp, 0L, SEEK_END) == 0);
                const long sz = ftell(fp);
                assert(sz > 0L);
                HostFileCtx hf = {fp, (uint64_t)sz};
                const int rc = zizhan_vpu_fw_parse_and_place(plan, hf.size, host_file_read, &hf);
                assert(rc == ZIZHAN_VPU_FW_OK);
                assert(plan->file_size == 2019464ULL);
                assert(plan->e_type == 2u);
                assert(plan->e_machine == ZIZHAN_VPU_FW_EM_XTENSA);
                assert(plan->e_entry == 0x0f500000ULL);
                assert(plan->segment_count == 20u);
                assert(plan->pt_load_total == 18u);
                assert(plan->loadable_count == 14u);
                assert(plan->relocatable == 1);
                assert(plan->min_paddr == 0x0f500000ULL);
                assert(plan->max_paddr == 0x0fbff020ULL);
                assert(plan->span_bytes == ZIZHAN_VPU_REGION_SIZE); /* 0x00700000 = 7,340,032 B */
                assert(plan->meta_bytes == 4924ULL);                /* 0x2b4 + 0x1088 = 0x133c */
                assert(plan->total_filesz == 965988ULL);            /* 0xebd64 */
                assert(plan->total_memsz == 7274820ULL);            /* 0x6f0144 */
                assert(plan->total_bss_bytes == 6308832ULL);        /* 0x6043e0 */

                uint8_t *meta = (uint8_t *)calloc(1u, (size_t)plan->meta_bytes);
                assert(meta != NULL);
                assert(zizhan_vpu_fw_extract_metadata(plan, host_file_read, &hf,
                                                      meta, plan->meta_bytes) == ZIZHAN_VPU_FW_OK);
                assert(meta[0] == 0x7fu && meta[1] == 'E' && meta[2] == 'L' && meta[3] == 'F');
                free(meta);
                fclose(fp);
                printf("INFO vpu20_4v.mbn read-only ELF verified: size=%" PRIu64
                       " phnum=%u pt_load=%u/%u reloc=%d paddr=[0x%08" PRIx64 ",0x%08" PRIx64
                       ") span=0x%07" PRIx64 " meta=%" PRIu64 " filesz=%" PRIu64 " memsz=%" PRIu64 "\n",
                       plan->file_size, plan->segment_count, plan->loadable_count, plan->pt_load_total,
                       plan->relocatable, plan->min_paddr, plan->max_paddr, plan->span_bytes,
                       plan->meta_bytes, plan->total_filesz, plan->total_memsz);
            }
        }
    }
    free(plan);
}

/* Gate A Adversarial Review Follow-Up (ctx_cfc22f12a355):
 *   - [P0-1] zizhan_vpu_rpmh_select_restore: restores SVS_L1(192) on mmcx/mxc and LOW_SVS(64) on cx
 *            when no prior XNU DRV2 receipt exists, restores prev_idx when present, and NEVER allows 0u;
 *   - [P0-2] PAS_SHUTDOWN(9) precedes NOC LPI; WRAPPER_CORE_POWER_STATUS (0xb0080) BIT(1) == 0 skips
 *            VCODEC_SS_IDLE0..3 core MMIO reads; MVS0_CBCR/GDSCR turn off before Phase 2 controller
 *            NOC LPI; WRAPPER_DBG_LPI_CTRL (0xb0054/0xb0058) runs full 0x7 -> 0x0 handshake and
 *            propagates stuck status as ZIZHAN_VPU_ERR_TEARDOWN;
 *   - [P1-1] SMMU unmap or lock failure in Step 10 sets st.smmu_quarantined = 1 & st.smmu_mapped = 1;
 *   - [P1-3] 8 KiB SFR sits at 0x3fe000 inside 4 MiB UC_REGION (0x25bfe000); out-of-UC_REGION
 *            sfr_iova = 0x25c00000 or queue-overlapping sfr_iova = 0x25800000 is rejected in Step 4. */
static void test_gate_a_probe2_review_fixes(void) {
    /* 1. [P0-1] Shared APSS DRV2 non-zero RPMh floor selector */
    {
        assert(ZIZHAN_VPU_RPMH_LVL_LOW_SVS == 64u);
        assert(ZIZHAN_VPU_RPMH_LVL_SVS_L1 == 192u);
        assert(ZIZHAN_VPU_RPMH_LVL_NOMINAL == 256u);

        uint32_t out = 0u;
        assert(zizhan_vpu_rpmh_select_restore(0, 0u, 4u /* SVS_L1 idx */, &out) == 0 && out == 4u);
        assert(zizhan_vpu_rpmh_select_restore(0, 9u, 2u /* LOW_SVS idx */, &out) == 0 && out == 2u);
        assert(zizhan_vpu_rpmh_select_restore(1, 6u /* prior active */, 4u, &out) == 0 && out == 6u);
        assert(zizhan_vpu_rpmh_select_restore(1, 0u /* zero clamped! */, 4u, &out) == 0 && out == 4u);
        assert(zizhan_vpu_rpmh_select_restore(0, 0u, 0u /* illegal 0 floor */, &out) == -1);
        assert(zizhan_vpu_rpmh_select_restore(1, 5u, 4u, NULL) == -1);
    }

    const ZizhanVpuFwSegment segs[1] = {
        {0x1000ULL, 0x2000ULL, 0x4000ULL, 0x00000ULL, 1u},
    };
    const ZizhanVpuPhysRange pages[2] = {
        {0x88000000ULL, 0x200000ULL},
        {0x89000000ULL, 0x200000ULL},
    };

    /* 2. [P0-2] WRAPPER_CORE_POWER_STATUS (0xb0080) BIT(1) == 0 skips VCODEC_SS_IDLE0..3 reads
     *           without triggering SError while still completing Phase 1 MVS0 off & Phase 2 LPI */
    {
        MockHw *m = (MockHw *)calloc(1u, sizeof(*m));
        ZizhanVpuProbeState *st = (ZizhanVpuProbeState *)calloc(1u, sizeof(*st));
        assert(m != NULL && st != NULL);
        mock_hw_init(m);
        m->force_core_power_off = 1; /* 0xb0080 = 0x1u (BIT(1) == 0) */
        ZizhanVpuProbeOps ops = make_mock_ops(m);
        ZizhanVpuProbeRequest req = make_valid_request(segs, 1u, pages, 2u);

        assert(zizhan_vpu_probe2_run(&req, &ops, st) == ZIZHAN_VPU_OK);
        assert(st->probe_passed == 1);
        assert(m->vcodec_idle_polls == 0);
        assert(m->mvp_noc_resets == 0);
        assert(m->ahb_bridge_sync_step == 0);
        assert(m->dbg_lpi_step == 4);
        assert(m->noc_lpi_handshakes == 1);
        assert_all_resources_clean(m, st);

        mock_hw_destroy(m);
        free(st);
        free(m);
    }

    /* 3. [P0-2] Stuck WRAPPER_DBG_LPI_STATUS (on 0x7 or on 0x0) surfaces ZIZHAN_VPU_ERR_TEARDOWN */
    for (int dbg_fail = 1; dbg_fail <= 2; ++dbg_fail) {
        MockHw *m = (MockHw *)calloc(1u, sizeof(*m));
        ZizhanVpuProbeState *st = (ZizhanVpuProbeState *)calloc(1u, sizeof(*st));
        assert(m != NULL && st != NULL);
        mock_hw_init(m);
        m->fail_dbg_lpi_mode = dbg_fail;
        ZizhanVpuProbeOps ops = make_mock_ops(m);
        ZizhanVpuProbeRequest req = make_valid_request(segs, 1u, pages, 2u);

        assert(zizhan_vpu_probe2_run(&req, &ops, st) == ZIZHAN_VPU_ERR_TEARDOWN);
        assert(st->probe_passed == 0);
        assert(st->failed_step == ZIZHAN_VPU_STEP_10_TEARDOWN);
        assert(st->teardown_rc == ZIZHAN_VPU_ERR_TEARDOWN);
        assert(m->noc_lpi_handshakes == 0);
        assert_all_resources_clean(m, st);

        mock_hw_destroy(m);
        free(st);
        free(m);
    }

    /* 4. [P1-1] SMMU unmap failure & SMMU lock failure latch smmu_quarantined=1 & keep smmu_mapped=1 */
    for (int mode = 0; mode < 2; ++mode) {
        MockHw *m = (MockHw *)calloc(1u, sizeof(*m));
        ZizhanVpuProbeState *st = (ZizhanVpuProbeState *)calloc(1u, sizeof(*st));
        assert(m != NULL && st != NULL);
        mock_hw_init(m);
        if (mode == 0) {
            m->fail_smmu_unmap = 1;
        } else {
            m->fail_teardown_smmu_lock = 1;
        }
        ZizhanVpuProbeOps ops = make_mock_ops(m);
        ZizhanVpuProbeRequest req = make_valid_request(segs, 1u, pages, 2u);

        assert(zizhan_vpu_probe2_run(&req, &ops, st) == ZIZHAN_VPU_ERR_TEARDOWN);
        assert(st->probe_passed == 0);
        assert(st->failed_step == ZIZHAN_VPU_STEP_10_TEARDOWN);
        assert(st->teardown_rc == ZIZHAN_VPU_ERR_TEARDOWN);
        assert(st->smmu_quarantined == 1);
        assert(st->smmu_mapped == 1);
        assert(st->smmu_lock_held == 0);
        assert(st->clocks_enabled == 0);
        assert(st->rpmh_votes_held == 0);

        mock_hw_destroy(m);
        free(st);
        free(m);
    }

    /* 5. [P1-3] SFR must sit inside UC_REGION [queue_iova + QUEUE_BYTES, queue_iova + 4 MiB - 8 KiB] */
    {
        assert(ZIZHAN_VPU_IOVA_BASE + ZIZHAN_IRIS_SFR_OFFSET == 0x25bfe000u);
        assert(0x25bfe000u + ZIZHAN_IRIS_SFR_ALLOC_BYTES ==
               ZIZHAN_VPU_IOVA_BASE + ZIZHAN_IRIS_UC_REGION_SIZE);

        const uint32_t bad_sfr_iovas[2] = {
            0x25c00000u, /* just outside 4 MiB UC_REGION */
            0x25800000u, /* overlaps HFI queues */
        };
        for (size_t i = 0u; i < 2u; ++i) {
            MockHw *m = (MockHw *)calloc(1u, sizeof(*m));
            ZizhanVpuProbeState *st = (ZizhanVpuProbeState *)calloc(1u, sizeof(*st));
            assert(m != NULL && st != NULL);
            mock_hw_init(m);
            m->override_sfr_iova = bad_sfr_iovas[i];
            ZizhanVpuProbeOps ops = make_mock_ops(m);
            ZizhanVpuProbeRequest req = make_valid_request(segs, 1u, pages, 2u);

            assert(zizhan_vpu_probe2_run(&req, &ops, st) == ZIZHAN_VPU_ERR_SMMU_MAP);
            assert(st->failed_step == ZIZHAN_VPU_STEP_4_SMMU_MAP);
            assert(m->smmu_unmap_calls == 1);
            assert_all_resources_clean(m, st);

            mock_hw_destroy(m);
            free(st);
            free(m);
        }
    }
}

int main(void) {
    test_hw_constants_and_boundary_gates();
    test_wc_zero_alignment_and_canaries();
    test_hfi_gen2_wire_layout_and_queues();
    test_vpu_clk01_rcg_shared_div_ro_pll_and_ares();
    test_vpu_hfi01_large_pkt_empty_ver_and_idx_wrap();
    test_vpu_rollback01_smmu_leak_and_step7_noc_lpi();
    test_full_handshake_and_unmap_before_auth_invariant();
    test_step_1_to_9_fault_injections();
    test_vpu01a_pm_and_1080p_budget_policy();
    test_elf_pt_load_and_region_bounds();
    test_gate_a_probe2_review_fixes();
    printf("PASS zizhan-vpu-plan (10-step SM8475 Iris2 handshake, ELF/MDT 7MiB bounds, RCG2/ARES/RO-div, 4 KiB HFI, two-phase PAS/LPI teardown, SMMU/RPMh safety & VPU-01a gates)\n");
    return 0;
}
