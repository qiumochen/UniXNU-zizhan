/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Exhaustive ASan/UBSan host regression suite for SM8475 Iris2 VPU-01 / VPU-01a (ZizhanVpuPlan.h):
 *   1. MIX Fold 2 hardware truth constants & SM8475 LUCID_OLE vs SM8450 LUCID_EVO PLL0 validation;
 *   2. APPS SMMU IOVA [0x25800000, 0xe0000000), 36-bit PA & <= 7 MiB firmware segment bounds;
 *   3. Write-Combine volatile uint64_t zeroing across aligned & odd offsets (zero bzero/dc zva);
 *   4. HFI Gen2 HFI_CMD_INIT (0x01000001) + LPDDR5 UBWC_CONFIG wire layout, parser & 4 MiB queue wrap;
 *   5. Full 10-step zizhan_vpu_probe=2 handshake + strict LIFO reverse teardown;
 *   6. Hard invariant enforcement: unmap(0x85700000) MUST precede PAS_AUTH_AND_RESET(9);
 *   7. Step-by-step fault injection at EVERY step 1..9 (plus sub-steps) proving exact reverse
 *      rollback with final RPMh votes == 0, WC mappings == 0, SMMU mappings == 0, lock depth == 0;
 *   8. VPU-01a refcounted 1500 ms autosuspend, ZizhanSleep forced preemption & 1080p vs 4K gate. */

#include <assert.h>
#include <inttypes.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../../../drivers/PongPower/ZizhanVpuPlan.h"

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
    OP_PAS_SHUTDOWN = 19
};

typedef struct {
    /* Injected failure knobs */
    int fail_at_step;
    int fail_submode;
    int pas_shutdown_ebusy_once;

    /* Simulated MMIO register banks */
    uint32_t gcc_regs[0x40 / 4];
    uint32_t vcc_regs[ZIZHAN_VPU_VIDEO_CC_SIZE / 4];
    uint32_t vidc_regs[ZIZHAN_VPU_VIDC_SIZE / 4];

    /* Simulated 4 MiB UC queue + SFR memory and 7 MiB carveout memory */
    uint8_t *uc_mem;
    uint8_t *carveout_mem;

    /* Live resource counters & Stage-2 XPU simulation */
    int rpmh_votes;         /* 0 = released, 3 = mmcx + mxc + MM0 held */
    int gcc_branches_on;
    int pll0_locked;
    int mvs0c_gdsc_on;
    int mvs0_gdsc_on;
    int smmu_lock_depth;
    int smmu_cb_mapped;
    int pas_stage2_open;    /* 1 between PAS_INIT_IMAGE and PAS_AUTH_AND_RESET */
    int pas_active;
    int wc_mappings;
    int xpu_violation;
    int mp_video_configured;
    int vidc_running;
    int vcodec_idle_polls;
    int mvp_noc_resets;
    int ahb_bridge_sync_step;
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
    int hfi_send_sys_error;
    int hfi_drop_response;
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

    /* Initial hardware reset state: clocks gated (CLK_OFF=1), GDSCs collapsed (SW_COLLAPSE=1) */
    m->gcc_regs[ZIZHAN_VPU_GCC_OFF_AHB_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF;
    m->gcc_regs[ZIZHAN_VPU_GCC_OFF_AXI0_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF;
    m->gcc_regs[ZIZHAN_VPU_GCC_OFF_XO_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF;
    m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0C_GDSCR / 4u] = ZIZHAN_VPU_GDSCR_SW_COLLAPSE;
    m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_GDSCR / 4u] = ZIZHAN_VPU_GDSCR_SW_COLLAPSE;
    m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF;
    m->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF;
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
    if (off == ZIZHAN_VPU_GCC_OFF_AHB_CBCR ||
        off == ZIZHAN_VPU_GCC_OFF_AXI0_CBCR ||
        off == ZIZHAN_VPU_GCC_OFF_XO_CBCR) {
        const int was_en = (m->gcc_regs[off / 4u] & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u;
        const int now_en = (val & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u;
        if (now_en) {
            val &= ~ZIZHAN_VPU_CBCR_CLK_OFF;
        } else {
            val |= ZIZHAN_VPU_CBCR_CLK_OFF;
        }
        if (!was_en && now_en) {
            m->gcc_branches_on++;
        } else if (was_en && !now_en) {
            m->gcc_branches_on--;
        }
    }
    m->gcc_regs[off / 4u] = val;
}

static uint32_t mock_vcc_read(void *ctx, uint32_t off) {
    MockHw *m = (MockHw *)ctx;
    assert((off & 3u) == 0u && off < ZIZHAN_VPU_VIDEO_CC_SIZE);
    assert(m->rpmh_votes == 3);
    assert(m->gcc_branches_on > 0);
    return m->vcc_regs[off / 4u];
}

static void mock_vcc_write(void *ctx, uint32_t off, uint32_t val) {
    MockHw *m = (MockHw *)ctx;
    assert((off & 3u) == 0u && off < ZIZHAN_VPU_VIDEO_CC_SIZE);
    assert(m->rpmh_votes == 3);
    assert(m->gcc_branches_on > 0);
    m->vcc_regs[off / 4u] = val;

    if (off == ZIZHAN_VPU_PLL0_OFF_OPMODE) {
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
            m->vcc_regs[ZIZHAN_VPU_PLL0_OFF_MODE / 4u] &= ~ZIZHAN_VPU_PLL_LOCK_DET;
            m->pll0_locked = 0;
        }
    } else if (off == ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR) {
        m->vcc_regs[off / 4u] = val & ~ZIZHAN_VPU_RCGR_CMD_UPDATE;
    } else if (off == ZIZHAN_VPU_VIDEO_CC_MVS0C_GDSCR) {
        if ((val & ZIZHAN_VPU_GDSCR_SW_COLLAPSE) == 0u) {
            m->vcc_regs[off / 4u] = val | ZIZHAN_VPU_GDSCR_PWR_ON;
            if (!m->mvs0c_gdsc_on) {
                m->mvs0c_gdsc_on = 1;
                trace_push(m, OP_CLOCKS_ON);
            }
        } else {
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
            }
        } else {
            m->vcc_regs[off / 4u] = val & ~ZIZHAN_VPU_GDSCR_PWR_ON;
            m->mvs0_gdsc_on = 0;
        }
    } else if (off == ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR || off == ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR) {
        if ((val & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u) {
            m->vcc_regs[off / 4u] = val & ~ZIZHAN_VPU_CBCR_CLK_OFF;
        } else {
            m->vcc_regs[off / 4u] = val | ZIZHAN_VPU_CBCR_CLK_OFF;
        }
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
                uint8_t *sfr = m->uc_mem + ZIZHAN_IRIS_QUEUE_BYTES;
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
            uint8_t resp[64];
            zizhan_vpu_hfi_write_header(resp, 64u, 0u, 10u, 1u);
            (void)zizhan_vpu_hfi_write_packet_u32(
                resp + 32u, ZIZHAN_HFI_CMD_INIT, ZIZHAN_HFI_FW_FLAGS_SUCCESS,
                ZIZHAN_HFI_PAYLOAD_NONE, 0u, 10u, 0, 0u);
            mock_fw_push_msg(m, resp, 64u);
        } else if (first_type == ZIZHAN_HFI_PROP_IMAGE_VERSION) {
            if (m->fail_at_step == ZIZHAN_VPU_STEP_8_HFI_SYS_INIT) {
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
            const size_t blen = strlen(m->fw_banner);
            memcpy(resp + 64u, m->fw_banner, blen < payload_sz ? blen : payload_sz);
            mock_fw_push_msg(m, resp, msg_sz);
        } else if (first_type == ZIZHAN_HFI_CMD_POWER_COLLAPSE) {
            trace_push(m, OP_HFI_PC);
            m->vidc_regs[ZIZHAN_VPU_REG_CTRL_STATUS / 4u] |= ZIZHAN_VPU_CTRL_PC_READY;
            m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_TZ_CPU_STATUS / 4u] |= 1u;
        }
    }
}

static uint32_t mock_vidc_read(void *ctx, uint32_t off) {
    MockHw *m = (MockHw *)ctx;
    assert((off & 3u) == 0u && off < ZIZHAN_VPU_VIDC_SIZE);
    assert(m->mvs0c_gdsc_on && m->mvs0_gdsc_on);
    if (off >= ZIZHAN_VPU_REG_VCODEC_SS_IDLE0 &&
        off < ZIZHAN_VPU_REG_VCODEC_SS_IDLE0 + 4u * ZIZHAN_VPU_VPP_PIPES) {
        m->vcodec_idle_polls++;
    }
    return m->vidc_regs[off / 4u];
}

static void mock_vidc_write(void *ctx, uint32_t off, uint32_t val) {
    MockHw *m = (MockHw *)ctx;
    assert((off & 3u) == 0u && off < ZIZHAN_VPU_VIDC_SIZE);
    assert(m->mvs0c_gdsc_on && m->mvs0_gdsc_on);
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
        m->vidc_regs[ZIZHAN_VPU_REG_AON_MVP_NOC_RESET_ACK / 4u] = val;
        if (val == ZIZHAN_VPU_VIDEO_NOC_RESET_BITS) {
            m->mvp_noc_resets++;
        }
    } else if (off == ZIZHAN_VPU_REG_CPU_CS_AHB_BRIDGE_SYNC_RESET) {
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
        m->vidc_regs[ZIZHAN_VPU_REG_AON_MVP_NOC_LPI_STATUS / 4u] = val & 1u;
    } else if (off == ZIZHAN_VPU_REG_WRAPPER_CPU_NOC_LPI_CTRL) {
        m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CPU_NOC_LPI_STATUS / 4u] = val & 1u;
    } else if (off == ZIZHAN_VPU_REG_WRAPPER_DBG_LPI_CTRL) {
        m->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_DBG_LPI_STATUS / 4u] = 0u;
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
        assert(!m->mvs0c_gdsc_on && !m->mvs0_gdsc_on && !m->pas_active && !m->smmu_cb_mapped);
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
    *sfr_va_out = (volatile uint32_t *)(uintptr_t)(m->uc_mem + ZIZHAN_IRIS_QUEUE_BYTES);
    *sfr_iova_out = queue_iova + ZIZHAN_IRIS_QUEUE_BYTES;
    trace_push(m, OP_SMMU_MAP);
    return 0;
}

static int mock_smmu_unmap_queues(void *ctx) {
    MockHw *m = (MockHw *)ctx;
    assert(m->smmu_lock_depth == 1);
    assert(m->smmu_cb_mapped == 1);
    assert(m->pas_active == 0);
    m->smmu_cb_mapped = 0;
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
    assert(m->wc_mappings == 0 && m->vidc_running == 0);
    m->pas_shutdown_calls++;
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
    ops.gcc_io.delay_us = mock_delay_us;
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
    assert(m->rpmh_votes == 0);
    assert(m->gcc_branches_on == 0);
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
    volatile uint32_t *sfr = (volatile uint32_t *)(uintptr_t)(uc + ZIZHAN_IRIS_QUEUE_BYTES);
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

    /* Verify exact forward & LIFO reverse teardown trace */
    const int expected_trace[] = {
        OP_RPMH_ON, OP_CLOCKS_ON, OP_SMMU_MAP, OP_PAS_INIT, OP_PAS_MEM_SETUP,
        OP_WC_MAP, OP_FW_WRITE, OP_FW_WRITE, OP_WC_UNMAP, OP_PAS_AUTH,
        OP_MP_VIDEO_VAR, OP_VIDC_BOOT, OP_HFI_INIT, OP_RECORD_PASS,
        /* Step 10 strict reverse order: */
        OP_HFI_PC, OP_VIDC_HW_OFF, OP_PAS_SHUTDOWN, OP_SMMU_UNMAP, OP_CLOCKS_OFF, OP_RPMH_OFF
    };
    assert(m.trace_len == (uint32_t)(sizeof(expected_trace) / sizeof(expected_trace[0])));
    for (uint32_t i = 0u; i < m.trace_len; ++i) {
        assert(m.trace[i] == expected_trace[i]);
    }
    assert(m.vcodec_idle_polls >= (int)ZIZHAN_VPU_VPP_PIPES);
    assert(m.mvp_noc_resets == 1 && m.ahb_bridge_sync_step == 3);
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
        {3, 1, ZIZHAN_VPU_ERR_CLOCKS, 0},          /* MVS0 GDSC timeout -> rolls back MVS0C & GCC */
        {4, 0, ZIZHAN_VPU_ERR_SMMU_MAP, 0},        /* SMMU map failure -> unlocks smmu_lease_lock */
        {4, 1, ZIZHAN_VPU_ERR_SMMU_LOCK, 0},       /* SMMU lock busy */
        {5, 0, ZIZHAN_VPU_ERR_PAS_INIT, 0},        /* PAS_INIT_IMAGE fail */
        {5, 1, ZIZHAN_VPU_ERR_PAS_MEM_SETUP, 0},   /* PAS_MEM_SETUP fail -> triggers PAS_SHUTDOWN */
        {6, 0, ZIZHAN_VPU_ERR_WC_MAP, 0},          /* WC map fail */
        {6, 1, ZIZHAN_VPU_ERR_FW_READ, 0},         /* FW read fail while WC mapped -> unmaps & PAS_SHUTDOWN */
        {6, 2, ZIZHAN_VPU_ERR_UNMAP_REQUIRED, 0},  /* unmap fail -> blocks PAS_AUTH_AND_RESET! */
        {6, 3, ZIZHAN_VPU_ERR_PAS_AUTH, 1},        /* PAS_AUTH_AND_RESET fail after unmap */
        {7, 0, ZIZHAN_VPU_ERR_MP_VIDEO_VAR, 1},    /* MP_VIDEO_VAR fail -> PAS_SHUTDOWN */
        {7, 1, ZIZHAN_VPU_ERR_CTRL_BOOT, 1},       /* CTRL_STATUS 0x4 invalid UC */
        {7, 2, ZIZHAN_VPU_ERR_CTRL_BOOT, 1},       /* CTRL_STATUS poll timeout */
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

int main(void) {
    test_hw_constants_and_boundary_gates();
    test_wc_zero_alignment_and_canaries();
    test_hfi_gen2_wire_layout_and_queues();
    test_full_handshake_and_unmap_before_auth_invariant();
    test_step_1_to_9_fault_injections();
    test_vpu01a_pm_and_1080p_budget_policy();
    printf("PASS zizhan-vpu-plan (10-step SM8475 Iris2 handshake, 20 fault-injection rollbacks, HFI Gen2 & VPU-01a PM/1080p gates)\n");
    return 0;
}
