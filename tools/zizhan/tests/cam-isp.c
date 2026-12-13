/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "ZizhanCamIsp.h"
#include "../PongAdreno/ArmSmmu4K/ArmSmmu4K.h"

typedef struct {
    uint32_t regs[0x16000 / 4];
    uint32_t trace_offs[128];
    uint32_t trace_vals[128];
    unsigned trace_len;
} FakeMmio;

static uint32_t fake_rd(void *ctx, uint32_t off) {
    FakeMmio *m = (FakeMmio *)ctx;
    if (off / 4 >= sizeof(m->regs) / sizeof(m->regs[0])) {
        return 0;
    }
    return m->regs[off / 4];
}

static void fake_wr(void *ctx, uint32_t off, uint32_t v) {
    FakeMmio *m = (FakeMmio *)ctx;
    if (off / 4 >= sizeof(m->regs) / sizeof(m->regs[0])) {
        return;
    }
    if (m->trace_len < 128u) {
        m->trace_offs[m->trace_len] = off;
        m->trace_vals[m->trace_len] = v;
        m->trace_len++;
    }
    m->regs[off / 4] = v;
    /* Simulate hardware lock/ready bits */
    if (off == 0x131dcu || off == 0x11004u) { /* GDSCR + CFG_GDSCR (+4) POWER_UP_COMPLETE */
        if (!(v & 1u)) {
            m->regs[off / 4] |= 0x80000000u;
            m->regs[(off + 4u) / 4] |= (1u << 16);
        } else {
            m->regs[off / 4] &= ~0x80000000u;
            m->regs[(off + 4u) / 4] &= ~(1u << 16);
        }
    } else if (off == 0x0004u && v == 1u) { /* PLL0 RUN -> LOCK_DET */
        m->regs[0] |= 0x80000000u;
    } else if (off == 0x3004u && v == 1u) { /* PLL3 RUN -> LOCK_DET */
        m->regs[0x3000u / 4] |= 0x80000000u;
    } else if (off == 0x005cu && v == 1u) { /* CPAS_TOP QCHANNEL_CTRL -> QACCEPTN */
        m->regs[0x0060u / 4] |= 1u;
    } else if (off == 0x10034u || off == 0x10018u || off == 0x13194u ||
               off == 0x1104cu || off == 0x15104u || off == 0x13000u || off == 0x13024u ||
               off == 0x13174u || off == 0x11018u) {
        m->regs[off / 4] &= ~1u; /* CMD_RCGR update complete */
    } else if (off == 0x13164u || off == 0x1316cu || off == 0x131acu || off == 0x131b4u ||
               off == 0x13048u || off == 0x13018u || off == 0x13020u || off == 0x1303cu ||
               off == 0x13044u || off == 0x15100u || off == 0x1511cu || off == 0x15120u ||
               off == 0x1318cu || off == 0x11048u || off == 0x11038u || off == 0x11030u) {
        if (v & 1u) {
            m->regs[off / 4] &= ~0x80000000u;
        } else {
            m->regs[off / 4] |= 0x80000000u;
        }
    } else if (off == 0x0010u && (v & 1u)) { /* CSID reset -> SW_RST wipes IRQ masks, latches RESET_DONE */
        if (v & 2u) {
            m->regs[0x80u / 4] = 0u;
            m->regs[0x90u / 4] = 0u;
            m->regs[0xf0u / 4] = 0u;
        }
        m->regs[0x7cu / 4] |= 1u;
    }
}

static void fake_pause(void *ctx, unsigned us) { (void)ctx; (void)us; }

int main(void) {
    /* 1. CAM_CC PLL0 + ISP 400 MHz clock tree on/off */
    static FakeMmio camcc, csiphy, tpg, csid, vfe;
    memset(&camcc, 0, sizeof(camcc));
    ZizhanCamCcOps cc = {&camcc, fake_rd, fake_wr, fake_pause, 100};
    unsigned stage = 0;
    assert(zizhan_camcc_isp_clocks_on(&cc, &stage) == ZizhanCamCcOk && stage == 4u);
    assert(camcc.regs[0x10u / 4] == 0x4444003eu);
    assert((camcc.regs[0x00u / 4] & 1u) == 1u);
    assert((camcc.regs[0x15120u / 4] & 0x80000001u) == 1u);
    zizhan_camcc_isp_clocks_off(&cc);
    assert((camcc.regs[0x15120u / 4] & 0x80000000u) != 0u);
    assert((camcc.regs[0x00u / 4] & 1u) == 0u);

    /* 2. CSIPHY1 D-PHY settle count + 4-lane Gen2 programming */
    assert(zizhan_csiphy_settle_cnt(560000000ull, 400000000u) == 30u);
    csiphy.regs[(0x10b0u + 0x30u) / 4] = 0x03u;
    csiphy.regs[(0x10b0u + 0x34u) / 4] = 0x01u;
    csiphy.regs[(0x10b0u + 0x38u) / 4] = 0x02u;
    ZizhanCamCcOps phy_ops = {&csiphy, fake_rd, fake_wr, fake_pause, 100};
    assert(zizhan_csiphy_dphy_enable(&phy_ops, 560000000ull, 400000000u, 4u) == 0x00020103u);
    assert(csiphy.regs[0x1014u / 4] == 0xd5u);
    assert(csiphy.regs[0x0e08u / 4] == 30u);
    assert(csiphy.regs[0x0c08u / 4] == 30u);
    zizhan_csiphy_dphy_disable(&phy_ops);
    assert(csiphy.regs[0x1014u / 4] == 0u && csiphy.regs[0x1018u / 4] == 0u);

    /* 2b. CSIPHY0 3-trio C-PHY v2.1.3 L18 delta table programming (IMX766 1400 Msps profile 1) */
    assert(zizhan_csiphy_cphy_enable(&phy_ops, 0x18u, 1u) == 0x00020103u);
    assert(csiphy.regs[0x1000u / 4] == 0x0eu); /* csiphy_reset_exit_reg_2_1_3 3PH CDR enable */
    assert(csiphy.regs[0x1014u / 4] == 0x2au); /* 3 odd C-PHY trios: (1<<1)|(1<<3)|(1<<5) */
    assert(csiphy.regs[0x101cu / 4] == 0x7au);
    assert(csiphy.regs[0x102cu / 4] == 0xffu);
    assert(csiphy.regs[0x020cu / 4] == 0x18u && csiphy.regs[0x0a0cu / 4] == 0x18u);
    assert(csiphy.regs[0x0270u / 4] == 0x01u && csiphy.regs[0x0278u / 4] == 0x06u);

    /* 3. TPG1 + CSID-lite0 + VFE-lite0 (both direct 680 and shifted gen3 bus modes + C-PHY bit 24) */
    tpg.regs[0] = 0x20000000u;
    ZizhanCamCcOps tpg_ops = {&tpg, fake_rd, fake_wr, fake_pause, 100};
    assert(zizhan_tpg_start(&tpg_ops, 1364u, 768u, 4u) == 0x20000000u);
    assert((tpg.regs[0x64u / 4] & 1u) == 1u);
    zizhan_tpg_stop(&tpg_ops);
    assert(tpg.regs[0x64u / 4] == 0u);

    ZizhanCamCcOps csid_ops = {&csid, fake_rd, fake_wr, fake_pause, 100};
    assert(zizhan_csid_lite_reset(&csid_ops) == 0);
    assert(csid.regs[0x90u / 4] == 0xffffffffu); /* BUF_DONE_IRQ_MASK restored AFTER SW_RST */
    assert(csid.regs[0x80u / 4] == 0xffffffffu); /* TOP_IRQ_MASK restored AFTER SW_RST */
    assert(csid.regs[0xf0u / 4] == (1u << 23));  /* RDI0 RUP_DONE mask restored AFTER SW_RST */
    zizhan_csid_lite_start_rdi0(&csid_ops, 1u, 4u, 0x3210u, 0);
    assert((csid.regs[0x500u / 4] & 0x80000000u) != 0u);
    assert(((csid.regs[0x200u / 4] >> 20) & 7u) == 2u); /* PHY_NUM_SEL = csiphy1 + 1 = 2 */
    assert((csid.regs[0x200u / 4] & (1u << 24)) == 0u);
    zizhan_csid_lite_start_rdi0_ex(&csid_ops, 0u, 3u, 0x0210u, 0, 1);
    assert(((csid.regs[0x200u / 4] >> 20) & 7u) == 1u); /* PHY_NUM_SEL = csiphy0 + 1 = 1 */
    assert((csid.regs[0x200u / 4] & (1u << 24)) != 0u); /* CSI2_RX_CFG0_PHY_TYPE_SEL = C-PHY */
    zizhan_csid_lite_stop_rdi0(&csid_ops);
    assert((csid.regs[0x500u / 4] & 0x80000000u) == 0u);

    /* 3b. F-05 IMX766 CSID diagnostics (cam_ife_csid_lite680.h layout). */
    zizhan_csid_lite_start_rdi0_vc(&csid_ops, 0u, 3u, 0x0210u, 0, 1, 2u);
    assert(((csid.regs[0x500u / 4] >> 22) & 0x1fu) == 2u);              /* RDI_CFG0 VC */
    assert(((csid.regs[0x500u / 4] >> 16) & 0x3fu) == ZIZHAN_CAM_DT_RAW10);
    zizhan_csid_lite_arm_diag(&csid_ops, 0u, 1);
    /* LONG_EN | DT 0x2b << 4 | VC 0 << 10 | CPHY_EN | DT 0x2b << 20 | VC 0 << 26 */
    assert(csid.regs[0x208u / 4] == (1u | (0x2bu << 4) | (1u << 2) | (0x2bu << 20)));
    assert(zizhan_csid_rx_capture_ctrl(3u, 0x2bu, 0) == (1u | (0x2bu << 4) | (3u << 10)));
    assert((csid.regs[0xf0u / 4] & ZIZHAN_CSID_RDI_INPUT_SOF) && (csid.regs[0xf0u / 4] & ZIZHAN_CSID_RDI_RUP_DONE));
    {
        /* The attended-run value: trios 0..2 SOT+EOT, no PHY error, UNMAPPED_VC_DT. */
        ZizhanCsidRxDiag d;
        zizhan_csid_rx_decode(0x400077u, (0x12u << 16) | 2560u, &d);
        assert(d.sot_lanes == 7u && d.eot_lanes == 7u && !d.phy_error && d.unmapped && !d.mmapped);
        assert(d.unmapped_dt == 0x12u && d.unmapped_vc == 0u && d.unmapped_wc == 2560u);

        ZizhanCsidSnapshot s;
        uint8_t vc = 0xffu;
        memset(&s, 0, sizeof(s));
        /* (a) only embedded data seen unmapped, nothing on VC0/RAW10: no remap, name the stage */
        s.rx_irq = 0x400077u;
        s.unmap_hdr0 = (0x12u << 16) | 2560u;
        assert(zizhan_csid_classify(&s, 3u, 0u, 2560u, &vc) == ZIZHAN_CSID_FAIL_NO_IMAGE_DT && vc == 0xffu);
        /* (b) RAW10 full lines on VC1, none on VC0: remap to VC1 */
        s.unmap_hdr0 = (1u << 22) | (0x2bu << 16) | 2560u;
        assert(zizhan_csid_classify(&s, 3u, 0u, 2560u, &vc) == ZIZHAN_CSID_FAIL_VC_REMAP && vc == 1u);
        /* (b') PDAF (DT 0x30) on VC1 never remaps */
        vc = 0xffu;
        s.unmap_hdr0 = (1u << 22) | (0x30u << 16) | 2560u;
        assert(zizhan_csid_classify(&s, 3u, 0u, 2560u, &vc) == ZIZHAN_CSID_FAIL_NO_IMAGE_DT && vc == 0xffu);
        /* (c) VC0 RAW10 lines arrive but wider than the write-master stride (e.g. DOL line info) */
        s.cap_long0 = (0x2bu << 16) | 2600u;
        assert(zizhan_csid_classify(&s, 3u, 0u, 2560u, &vc) == ZIZHAN_CSID_FAIL_LINE_WIDTH);
        /* (d) right lines, RDI0 overflow / CCIF violation */
        s.cap_long0 = (0x2bu << 16) | 2560u;
        s.rdi_irq = ZIZHAN_CSID_RDI_INPUT_SOF | ZIZHAN_CSID_RDI_CCIF_VIOL;
        assert(zizhan_csid_classify(&s, 3u, 0u, 2560u, &vc) == ZIZHAN_CSID_FAIL_RDI_OVERFLOW);
        /* (e) height violation */
        s.rdi_irq = ZIZHAN_CSID_RDI_INPUT_SOF | ZIZHAN_CSID_RDI_HEIGHT_VIOL;
        assert(zizhan_csid_classify(&s, 3u, 0u, 2560u, &vc) == ZIZHAN_CSID_FAIL_FRAME_GEOMETRY);
        /* (f) RDI0 accepted bytes, no buf_done: VFE-lite write master */
        s.rdi_irq = ZIZHAN_CSID_RDI_INPUT_SOF | ZIZHAN_CSID_RDI_INPUT_EOF;
        s.bytes_ping = 2560u * 1536u;
        assert(zizhan_csid_classify(&s, 3u, 0u, 2560u, &vc) == ZIZHAN_CSID_FAIL_WRITE_MASTER);
        /* (g) buf_done wins; missing trio and CRC errors are link classes */
        s.buf_done = 0x2u;
        assert(zizhan_csid_classify(&s, 3u, 0u, 2560u, &vc) == ZIZHAN_CSID_FAIL_NONE);
        s.buf_done = 0u;
        s.rx_irq = 0x400033u;
        assert(zizhan_csid_classify(&s, 3u, 0u, 2560u, &vc) == ZIZHAN_CSID_FAIL_NO_LINK);
        s.rx_irq = 0x480077u;
        assert(zizhan_csid_classify(&s, 3u, 0u, 2560u, &vc) == ZIZHAN_CSID_FAIL_PHY_ERROR);
        assert(strcmp(zizhan_csid_fail_name(ZIZHAN_CSID_FAIL_VC_REMAP), "vc-remap") == 0);
    }
    zizhan_csid_lite_stop_rdi0(&csid_ops);

    ZizhanCamCcOps vfe_ops = {&vfe, fake_rd, fake_wr, fake_pause, 100};
    zizhan_vfe_lite_wm0_start(&vfe_ops, 0x9f500000u, 768u, 1712u, 0);
    assert(vfe.regs[0x404u / 4] == 0x9f500000u && vfe.regs[0x400u / 4] == 1u);
    zizhan_vfe_lite_wm0_start(&vfe_ops, 0x9f500000u, 768u, 1712u, 1);
    assert(vfe.regs[0x404u / 4] == 0x009f5000u && vfe.regs[0x400u / 4] == 0x10001u);
    zizhan_vfe_lite_wm0_stop(&vfe_ops);
    assert(vfe.regs[0x400u / 4] == 0u);

    /* 3b. Full IFE_0 / VFE_0 WM24 + CSID_0 BIT(14) buf_done + CAM_CC PLL3/IFE0 clocks */
    {
        ZizhanCsidSnapshot s;
        memset(&s, 0, sizeof(s));
        s.buf_done = (1u << 14);
        assert(zizhan_csid_classify(&s, 3u, 0u, 2560u, NULL) == ZIZHAN_CSID_FAIL_NONE);
        FakeMmio vfe0;
        memset(&vfe0, 0, sizeof(vfe0));
        ZizhanCamCcOps vfe0_ops = {&vfe0, fake_rd, fake_wr, fake_pause, 100};
        zizhan_vfe0_wm24_start(&vfe0_ops, 0x9f540000u, 1536u, 2560u, 0);
        assert(vfe0.regs[0x2604u / 4] == 0x9f540000u && vfe0.regs[0x2608u / 4] == 3932160u);
        assert(vfe0.regs[0x260cu / 4] == ((1536u << 16) | (2560u >> 4)) && vfe0.regs[0x2614u / 4] == 2560u);
        assert(vfe0.regs[0x2600u / 4] == 1u);
        zizhan_vfe0_wm24_start(&vfe0_ops, 0x9f540000u, 1536u, 2560u, 1);
        assert(vfe0.regs[0x2604u / 4] == 0x9f540000u && vfe0.regs[0x2608u / 4] == 3932160u);
        assert(vfe0.regs[0x260cu / 4] == 0x0000ffffu && vfe0.regs[0x2614u / 4] == 2560u);
        assert(vfe0.regs[0x2600u / 4] == ((1u << 16) | 1u));
        zizhan_vfe0_wm24_start(&vfe0_ops, 0x9f540000u, 1536u, 2560u, 2);
        assert(vfe0.regs[0x2604u / 4] == 0x9f540000u && vfe0.regs[0x260cu / 4] == ((1536u << 16) | 2560u));
        assert(vfe0.regs[0x2600u / 4] == 1u);
        zizhan_vfe0_wm24_stop(&vfe0_ops);
        assert(vfe0.regs[0x2600u / 4] == 0u);
        /* Verify VFE_0 BUS_WM_CGC_OVERRIDE (28 VFE_680 clients, no undocumented TOP 0x18..0x20 writes),
         * disabled BW_LIMITER / FRAME_HEADER / SYSTEM_CACHE, constraint debug selector, and 2-buffer FIFO pre-queue */
        assert(vfe0.regs[0x0018u / 4] == 0u && vfe0.regs[0x001cu / 4] == 0u && vfe0.regs[0x0020u / 4] == 0u);
        assert(vfe0.regs[0x0c08u / 4] == 0xffffffffu);
        assert(vfe0.regs[0x261cu / 4] == 0u && vfe0.regs[0x2628u / 4] == 0u && vfe0.regs[0x2668u / 4] == 0u);
        assert(vfe0.regs[0x2680u / 4] == 0x00000b00u);
        memset(&vfe0, 0, sizeof(vfe0));
        vfe0.regs[0x261cu / 4] = 0x1ffu;
        vfe0.regs[0x2628u / 4] = 0xfu;
        vfe0.regs[0x2668u / 4] = 0x1u;
        zizhan_vfe0_wm24_start_dual(&vfe0_ops, 0x9f540000u, 0x9f900000u, 1536u, 2560u, 5);
        assert(vfe0.regs[0x0018u / 4] == 0u && vfe0.regs[0x001cu / 4] == 0u && vfe0.regs[0x0020u / 4] == 0u);
        assert(vfe0.regs[0x0c08u / 4] == 0xffffffffu);
        assert(vfe0.regs[0x261cu / 4] == 0u && vfe0.regs[0x2628u / 4] == 0u && vfe0.regs[0x2668u / 4] == 0u);
        assert(vfe0.regs[0x260cu / 4] == ((1536u << 16) | (2560u >> 4)) && vfe0.regs[0x2600u / 4] == 1u);
        assert(vfe0.regs[0x2660u / 4] == 1u && vfe0.regs[0x2664u / 4] == (3932160u - 1u));
        assert(vfe0.trace_len >= 3u);
        assert(vfe0.trace_offs[vfe0.trace_len - 3u] == 0x2600u && vfe0.trace_vals[vfe0.trace_len - 3u] == 1u);
        assert(vfe0.trace_offs[vfe0.trace_len - 2u] == 0x2604u && vfe0.trace_vals[vfe0.trace_len - 2u] == 0x9f540000u);
        assert(vfe0.trace_offs[vfe0.trace_len - 1u] == 0x2604u && vfe0.trace_vals[vfe0.trace_len - 1u] == 0x9f900000u);
        /* Mode 6 & 7: WM24 MMU prefetch disabled (cam_vfe_bus_ver3.c:1464 disable_mmu_prefetch) */
        zizhan_vfe0_wm24_start_dual(&vfe0_ops, 0x9f540000u, 0x9f900000u, 1536u, 2560u, 7);
        assert(vfe0.regs[0x2660u / 4] == 0u && vfe0.regs[0x2664u / 4] == 0u && vfe0.regs[0x2600u / 4] == 1u);
        zizhan_vfe0_wm24_start_dual(&vfe0_ops, 0x9f540000u, 0x9f900000u, 1536u, 2560u, 6);
        assert(vfe0.regs[0x2660u / 4] == 0u && vfe0.regs[0x2664u / 4] == 0u && vfe0.regs[0x2600u / 4] == 1u);

        /* Verify IFE_0 SVS_L1 clocks (PLL3 1350 MHz / 2 = 675 MHz, csid/cphy_rx = 480 MHz, fast_ahb = 400 MHz),
         * cam_cc_gdsc_clk (0x1320c) & cam_cc_camnoc_dcd_xo_clk (0x131b4), reprogramming when PLL3 was previously
         * locked at lowsvs 432 MHz, never hot-pulsing CAM_CC_IFE_0_BCR (+0x11000), and clean restoration */
        memset(&camcc, 0, sizeof(camcc));
        assert(zizhan_camcc_pll0_enable(&cc) == ZizhanCamCcOk);
        camcc.regs[0x3000u / 4] = 0x80000001u;
        camcc.regs[0x3004u / 4] = 0x00000001u;
        camcc.regs[0x3010u / 4] = 0x4444002du; /* stale 432 MHz L-val must be reprogrammed to 675 MHz */
        camcc.trace_len = 0u;
        unsigned ife_stage = 0;
        assert(zizhan_camcc_ife0_clocks_on(&cc, &ife_stage) == ZizhanCamCcOk && ife_stage == 4u);
        assert((camcc.regs[0x1320cu / 4] & 1u) == 1u);
        assert((camcc.regs[0x131b4u / 4] & 0x80000001u) == 1u);
        assert(camcc.regs[0x3010u / 4] == 0x44440046u && camcc.regs[0x3014u / 4] == 0x00005000u);
        assert((camcc.regs[0x10018u / 4 + 1u] & 0x71fu) == ((1u << 8) | 5u)); /* fast_ahb = 400 MHz */
        assert((camcc.regs[0x1104cu / 4 + 1u] & 0x71fu) == ((1u << 8) | 4u)); /* cphy_rx = 480 MHz */
        assert((camcc.regs[0x13174u / 4 + 1u] & 0x71fu) == ((1u << 8) | 4u)); /* csid = 480 MHz */
        assert((camcc.regs[0x11018u / 4 + 1u] & 0x71fu) == ((6u << 8) | 1u)); /* ife_0 = 675 MHz */
        for (unsigned ti = 0; ti < camcc.trace_len; ++ti) {
            assert(camcc.trace_offs[ti] != 0x11000u);
        }
        assert(camcc.regs[0x11000u / 4] == 0u);
        camcc.trace_len = 0u;
        assert(zizhan_camcc_ife0_gdsc_reset(&cc) == ZizhanCamCcOk);
        unsigned saw_gdsc_off = 0u, saw_gdsc_on = 0u;
        for (unsigned ti = 0; ti < camcc.trace_len; ++ti) {
            assert(camcc.trace_offs[ti] != 0x11000u);
            if (camcc.trace_offs[ti] == 0x11004u && (camcc.trace_vals[ti] & 1u) != 0u) {
                saw_gdsc_off = 1u;
            }
            if (saw_gdsc_off && camcc.trace_offs[ti] == 0x11004u && (camcc.trace_vals[ti] & 1u) == 0u) {
                saw_gdsc_on = 1u;
            }
        }
        assert(saw_gdsc_off == 1u && saw_gdsc_on == 1u);
        assert((camcc.regs[0x11030u / 4] & 0x80000001u) == 1u);
        assert((camcc.regs[0x131b4u / 4] & 0x80000001u) == 1u);
        zizhan_camcc_ife0_clocks_off(&cc);
        assert((camcc.regs[0x131b4u / 4] & 0x80000000u) != 0u);
        assert((camcc.regs[0x1104cu / 4 + 1u] & 0x71fu) == ((1u << 8) | 5u)); /* restored 400 MHz */
        assert((camcc.regs[0x10018u / 4 + 1u] & 0x71fu) == ((1u << 8) | 7u)); /* restored 300 MHz */

        /* Verify CPAS_TOP Q-channel + CAMNOC IFE_RDI_WR QoS + sbm_SenseIn0_Low (+0x2300) slave drain
         * (while read-only peak watermark MAXWR_LOW +0x5220=0x50002 does NOT falsely block) + VCD pairs */
        FakeMmio cpas_top, camnoc_mmio;
        memset(&cpas_top, 0, sizeof(cpas_top));
        memset(&camnoc_mmio, 0, sizeof(camnoc_mmio));
        ZizhanCamCcOps cpas_ops = {&cpas_top, fake_rd, fake_wr, fake_pause, 16};
        ZizhanCamCcOps camnoc_ops = {&camnoc_mmio, fake_rd, fake_wr, fake_pause, 16};
        zizhan_cpas_camnoc_init_ife_rdi(&cpas_ops, &camnoc_ops);
        assert((cpas_top.regs[0x060u / 4] & 1u) == 1u && cpas_top.regs[0x05cu / 4] == 1u);
        assert(camnoc_mmio.regs[0x5230u / 4] == 0x66665433u);
        assert(camnoc_mmio.regs[0x5234u / 4] == 0x66666666u);
        assert(camnoc_mmio.regs[0x5238u / 4] == 0x00001e30u);
        assert(camnoc_mmio.regs[0x5240u / 4] == 0xffffff00u);
        assert(camnoc_mmio.regs[0x5248u / 4] == 0x0000000fu);
        assert(camnoc_mmio.regs[0x2008u / 4] == 1u && camnoc_mmio.regs[0x2240u / 4] == 0x3eu);
        camnoc_mmio.regs[0x5220u / 4] = 0x00050002u; /* peak watermark [Queued=2, Pending=5] stays latched */
        assert(zizhan_camnoc_wait_ife_rdi_idle(&camnoc_ops) == 0);
        camnoc_mmio.regs[0x2300u / 4] = 0x00040000u; /* live slave pending bit in sbm_SenseIn0_Low[19:17] */
        assert(zizhan_camnoc_wait_ife_rdi_idle(&camnoc_ops) == -1);
        camnoc_mmio.regs[0x2300u / 4] = 0x00000007u; /* non-slave low sense bits ignored */
        assert(zizhan_camnoc_wait_ife_rdi_idle(&camnoc_ops) == 0);

        const uint8_t mm0_aux[8] = {0x40u, 0x42u, 0x0fu, 0x00u, 0x20u, 0x00u, 0x01u, 0x00u}; /* unit=1,000,000, width=32 */
        const uint32_t base_mm0 = 0x60000000u | (100u << 14) | 200u;
        const uint32_t cam_mm0 = zizhan_cam_mm0_bcm_vote(mm0_aux, 1200000u, 3000000u, 32u, base_mm0);
        assert((cam_mm0 >> 29) == 3u);
        assert(((cam_mm0 >> 14) & 0x3fffu) == (100u + 1200u));
        assert((cam_mm0 & 0x3fffu) == (200u + 3000u));
        const uint8_t bad_aux[8] = {0, 0, 0, 0, 0x20u, 0, 0, 0};
        assert(zizhan_cam_mm0_bcm_vote(bad_aux, 1200000u, 3000000u, 32u, base_mm0) == 0u);

        /* Real MIX Fold 2 cmd-db VCD 4 (MM0/MM1 raw=b0db230040000400) & VCD 1 (SH0/SH1 raw=4016400040000100) */
        const uint8_t real_mm_aux[8] = {0xb0u, 0xdbu, 0x23u, 0x00u, 0x40u, 0x00u, 0x04u, 0x00u};
        const uint8_t real_sh_aux[8] = {0x40u, 0x16u, 0x40u, 0x00u, 0x40u, 0x00u, 0x01u, 0x00u};
        uint32_t bw_cmd = 0u, en_cmd = 0u;
        assert(zizhan_cam_vcd_enable_pair(real_mm_aux, real_mm_aux, 1200000u, 3000000u, 32u, 0x6247d09fu,
                                          &bw_cmd, &en_cmd) == 0);
        assert((bw_cmd & (1u << 30)) == 0u && (bw_cmd & (1u << 29)) != 0u); /* COMMIT=0, VALID=1 on MM0 */
        assert((bw_cmd & 0x3fffu) > (0x6247d09fu & 0x3fffu));
        assert(en_cmd == 0x60000001u); /* COMMIT=1, VALID=1, enable_mask=0x1 on MM1 */
        assert(zizhan_cam_vcd_enable_pair(real_sh_aux, real_sh_aux, 1200000u, 3000000u, 16u, 0x6000800bu,
                                          &bw_cmd, &en_cmd) == 0);
        assert((bw_cmd & (1u << 30)) == 0u && (bw_cmd & (1u << 29)) != 0u && en_cmd == 0x60000001u);
        assert(zizhan_cam_vcd_enable_pair(real_mm_aux, real_sh_aux, 1200000u, 3000000u, 32u, 0x6247d09fu,
                                          &bw_cmd, &en_cmd) == -1); /* Reject cross-VCD mismatch */

        /* Verify zizhan_cam_scan_cutoff exact byte-offset cutoff detection */
        uint32_t sample_buf[1024];
        ZizhanCamCutoffDiag cut;
        memset(sample_buf, 0, sizeof(sample_buf));
        zizhan_cam_scan_cutoff(sample_buf, sizeof(sample_buf), &cut);
        assert(cut.nz_words == 0u && cut.first_nz_off == 0xffffffffu &&
               cut.first_z_off == 0xffffffffu && cut.last_nz_off == 0xffffffffu);
        for (unsigned wi = 0u; wi < 160u; ++wi) { /* 640 contiguous bytes (0x0..0x27c), stopping at +0x280 */
            sample_buf[wi] = 0x10100f0fu;
        }
        zizhan_cam_scan_cutoff(sample_buf, sizeof(sample_buf), &cut);
        assert(cut.nz_words == 160u && cut.first_nz_off == 0u &&
               cut.first_z_off == 640u && cut.last_nz_off == 636u);
        sample_buf[319] = 0xc40f1010u; /* Sparse burst at +1276B */
        zizhan_cam_scan_cutoff(sample_buf, sizeof(sample_buf), &cut);
        assert(cut.nz_words == 161u && cut.first_z_off == 640u && cut.last_nz_off == 1276u);

        /* Verify CSID_0 RDI0: rdi_mode=0 (camss DECODE_PAYLOAD + PACKING_MIPI + CROP/DROP, ERR_RECOVERY_CFG0=0),
         * rdi_mode=1 (mode=5 CamX DECODE_RAW10 + PACKING_MIPI + crop/drop off + ERR_RECOVERY_CFG0=0x9 after PATH_EN),
         * & rdi_mode=2 (mode=6 CamX clean DECODE_PAYLOAD + PACKING_MIPI=0 + crop/drop off + ERR_RECOVERY_CFG0=0x9),
         * FORMAT_MEASURE_EN (CFG1 BIT 3) & +0x580/+0x584 strictly 0 (prevents fatal BIT(13) ERROR_PIX_COUNT),
         * and zero writes to aliased +0x540 */
        FakeMmio csid0;
        memset(&csid0, 0, sizeof(csid0));
        csid0.regs[0x514u / 4] = 0x9u;
        csid0.regs[0x580u / 4] = 0x1fu;
        csid0.regs[0x584u / 4] = 0x12345678u;
        ZizhanCamCcOps csid0_ops = {&csid0, fake_rd, fake_wr, fake_pause, 100};
        zizhan_csid0_start_rdi0_vc(&csid0_ops, 0u, 3u, 0x0210u, 1, 0u);
        assert((csid0.regs[0x500u / 4] & ((1u << 6) | (1u << 8))) == 0u);
        assert(((csid0.regs[0x500u / 4] >> 12) & 0xfu) == ZIZHAN_CAM_DEC_PAYLOAD);
        assert((csid0.regs[0x500u / 4] & 0x80000000u) != 0u);
        assert(csid0.regs[0x510u / 4] == 0x000081f5u);
        assert((csid0.regs[0x510u / 4] & ((1u << 3) | (1u << 10))) == 0u);
        assert(csid0.regs[0x514u / 4] == 0u);
        assert(csid0.regs[0x540u / 4] == 0u && csid0.regs[0x544u / 4] == 0u);
        assert(csid0.regs[0x580u / 4] == 0u && csid0.regs[0x584u / 4] == 0u);
        assert(csid0.regs[0x504u / 4] == 1u && csid0.regs[0x018u / 4] == ((1u << 4) | (1u << 20)));
        assert(csid0.trace_len >= 2u);
        assert(csid0.trace_offs[csid0.trace_len - 2u] == 0x018u &&
               csid0.trace_vals[csid0.trace_len - 2u] == ((1u << 4) | (1u << 20)));
        assert(csid0.trace_offs[csid0.trace_len - 1u] == 0x504u &&
               csid0.trace_vals[csid0.trace_len - 1u] == 1u);

        memset(&csid0, 0, sizeof(csid0));
        csid0.regs[0x580u / 4] = 0x1fu;
        zizhan_csid0_start_rdi0_vc_ex(&csid0_ops, 0u, 3u, 0x0210u, 1, 0u, 1);
        assert(((csid0.regs[0x500u / 4] >> 12) & 0xfu) == ZIZHAN_CAM_DEC_RAW10);
        assert(csid0.regs[0x510u / 4] == 0x00008015u);
        assert((csid0.regs[0x510u / 4] & ((1u << 3) | (0xfu << 5) | (1u << 10))) == 0u);
        assert(csid0.regs[0x540u / 4] == 0u && csid0.regs[0x514u / 4] == 0x9u &&
               csid0.regs[0x580u / 4] == 0u && csid0.regs[0x584u / 4] == 0u);
        unsigned path_en_idx = 0xffu, err_rec_idx = 0xffu;
        for (unsigned ti = 0; ti < csid0.trace_len; ++ti) {
            assert(csid0.trace_offs[ti] != 0x540u);
            if (csid0.trace_offs[ti] == 0x500u && (csid0.trace_vals[ti] & 0x80000000u) != 0u) {
                path_en_idx = ti;
            }
            if (csid0.trace_offs[ti] == 0x514u) {
                err_rec_idx = ti;
            }
        }
        assert(path_en_idx < err_rec_idx && err_rec_idx != 0xffu);

        memset(&csid0, 0, sizeof(csid0));
        zizhan_csid0_start_rdi0_vc_ex(&csid0_ops, 0u, 3u, 0x0210u, 1, 0u, 2);
        assert(((csid0.regs[0x500u / 4] >> 12) & 0xfu) == ZIZHAN_CAM_DEC_PAYLOAD);
        assert((csid0.regs[0x500u / 4] & 0x80000000u) != 0u);
        assert(csid0.regs[0x510u / 4] == 0x00000015u); /* PACKING_MIPI BIT(15)=0, CROP/DROP=0, FORMAT_MEASURE=0 */
        assert(csid0.regs[0x514u / 4] == 0x9u && csid0.regs[0x540u / 4] == 0u);

        memset(&csid0, 0, sizeof(csid0));
        zizhan_csid0_start_rdi0_tpg(&csid0_ops, 1u, 4u, 0x3210u);
        assert(((csid0.regs[0x500u / 4] >> 12) & 0xfu) == ZIZHAN_CAM_DEC_RAW10);
        assert((csid0.regs[0x500u / 4] & 0x80000000u) != 0u);
        assert(csid0.regs[0x510u / 4] == 0x00008015u && csid0.regs[0x514u / 4] == 0x9u);
        assert((csid0.regs[0x200u / 4] & (1u << 27)) != 0u && ((csid0.regs[0x200u / 4] >> 28) & 3u) == 2u);
        assert((csid0.regs[0x200u / 4] & (1u << 24)) == 0u); /* 4-lane D-PHY from TPG1 */
    }

    /* 4. MIPI RAW10 unpack + Bayer statistics + RGB24 downsampler */
    static uint8_t frame[160 * 32];
    memset(frame, 0, sizeof(frame));
    for (unsigned y = 0; y < 32u; ++y) {
        uint8_t *row = frame + y * 160u;
        for (unsigned g = 0; g < 32u; ++g) {
            uint16_t p0 = (y & 1u) ? 200u : 400u;
            uint16_t p1 = (y & 1u) ? 420u : 800u;
            row[g * 5u + 0] = (uint8_t)(p0 >> 2);
            row[g * 5u + 1] = (uint8_t)(p1 >> 2);
            row[g * 5u + 2] = (uint8_t)(p0 >> 2);
            row[g * 5u + 3] = (uint8_t)(p1 >> 2);
            row[g * 5u + 4] = (uint8_t)(((p0 & 3u) << 0) | ((p1 & 3u) << 2) | ((p0 & 3u) << 4) | ((p1 & 3u) << 6));
        }
    }
    ZizhanRaw10Stats st;
    zizhan_raw10_analyze(frame, 128u, 32u, 160u, &st);
    assert(st.total_pixels == 4096u && st.nonzero_pixels == 4096u);
    assert(st.min10 == 200u && st.max10 == 800u);
    assert(st.mean_gr == 400u && st.mean_r == 800u && st.mean_b == 200u && st.mean_gb == 420u);

    uint8_t rgb[16 * 8 * 3];
    zizhan_raw10_downsample_rgb(frame, 128u, 32u, 160u, rgb, 16u, 8u, 64u);
    assert(rgb[0] == 255u && rgb[1] > 100u && rgb[2] < 80u); /* Red > Green > Blue */

    /* Low-light desk-resting auto-stretch (53..94 above black pedestal) */
    for (unsigned y = 0; y < 32u; ++y) {
        uint8_t *row = frame + y * 160u;
        for (unsigned g = 0; g < 32u; ++g) {
            uint16_t p0 = (y & 1u) ? 60u : 74u;
            uint16_t p1 = (y & 1u) ? 74u : 94u;
            row[g * 5u + 0] = (uint8_t)(p0 >> 2);
            row[g * 5u + 1] = (uint8_t)(p1 >> 2);
            row[g * 5u + 2] = (uint8_t)(p0 >> 2);
            row[g * 5u + 3] = (uint8_t)(p1 >> 2);
            row[g * 5u + 4] = (uint8_t)(((p0 & 3u) << 0) | ((p1 & 3u) << 2) | ((p0 & 3u) << 4) | ((p1 & 3u) << 6));
        }
    }
    zizhan_raw10_downsample_rgb(frame, 128u, 32u, 160u, rgb, 16u, 8u, 53u);
    assert(rgb[0] == 255u && rgb[1] > 100u && rgb[2] < 80u);

    /* 5. APPS SMMU 4K Stage-1 table build for 8 MiB camera_region (0x9f500000..0x9fd00000, 2048 leaves, 7 table pages) */
    static uint64_t smmu_tables[16 * 512];
    memset(smmu_tables, 0, sizeof(smmu_tables));
    ArmSmmu4KConfig lower = {32u, 36u, 0x88cc83000ull, (0x800000u / 4096u) + 16u};
    ArmSmmu4KRange range = {0x9f500000ull, 0x9f500000ull, 0x800000ull, ArmSmmu4KRead | ArmSmmu4KWrite, 0u, 2u};
    ArmSmmu4KResult built;
    assert(ArmSmmu4KBuild(&lower, &range, 1u, smmu_tables, 16u, &built) == ArmSmmu4KSuccess);
    assert(built.leaf_pages == 2048u && built.table_pages == 7u);

    /* 6. OBS-11 DW9800V VCM closed-loop AF sweep with 1-frame CMOS pipeline latency simulation */
    {
        assert(zizhan_cam_af_clamp_dac(0) == ZIZHAN_CAM_AF_DAC_MIN);
        assert(zizhan_cam_af_clamp_dac(1200) == ZIZHAN_CAM_AF_DAC_MAX);
        assert(zizhan_cam_af_settle_discard_frames(1) == 1u);
        assert(zizhan_cam_af_settle_discard_frames(0) == 1u);

        uint16_t coarse[ZIZHAN_CAM_AF_COARSE_COUNT];
        zizhan_cam_af_coarse_points(coarse);
        assert(coarse[0] == 160u && coarse[ZIZHAN_CAM_AF_COARSE_COUNT - 1u] == 860u);

        /* Verify both mid-range (410) and near-text macro (835) peaks converge within <= 15 DAC
         * when discarding 1 pipelined frame, whereas 0-discard lags by a full coarse step (>120 DAC). */
        const uint16_t true_peaks[2] = {410u, 835u};
        for (unsigned p = 0; p < 2u; ++p) {
            const int32_t peak = (int32_t)true_peaks[p];
            /* Helper sharpness response: sharp Lorentzian peak at true_peaks[p] */
            uint16_t prev_dac = 420u;
            uint16_t best_with_discard = 440u;
            uint32_t best_sh = 0u;
            for (unsigned i = 0; i < ZIZHAN_CAM_AF_COARSE_COUNT; ++i) {
                /* 1-frame discard settles pipeline to coarse[i] */
                prev_dac = coarse[i];
                const int32_t diff = (int32_t)prev_dac - peak;
                const uint32_t sh = 1000000u / (100u + (uint32_t)(diff * diff));
                if (sh >= best_sh) {
                    best_sh = sh;
                    best_with_discard = coarse[i];
                }
            }
            const uint16_t steps[2] = {70u, 28u};
            for (unsigned s = 0; s < 2u; ++s) {
                uint16_t fine[2];
                zizhan_cam_af_fine_probes(best_with_discard, steps[s], fine);
                for (unsigned i = 0; i < 2u; ++i) {
                    prev_dac = fine[i];
                    const int32_t diff = (int32_t)prev_dac - peak;
                    const uint32_t sh = 1000000u / (100u + (uint32_t)(diff * diff));
                    if (sh > best_sh) {
                        best_sh = sh;
                        best_with_discard = fine[i];
                    }
                }
            }
            const int32_t err = (int32_t)best_with_discard - peak;
            assert(err >= -15 && err <= 15);

            /* Contrast: without 1-frame discard on near-text peak (835), scoring prev_dac shifts peak */
            if (p == 0u) {
                uint16_t pipe_dac = 420u;
                uint16_t best_no_discard = 440u;
                uint32_t best_sh_nd = 0u;
                for (unsigned i = 0; i < ZIZHAN_CAM_AF_COARSE_COUNT; ++i) {
                    /* Frame read reflects previous DAC before move completed */
                    const int32_t diff = (int32_t)pipe_dac - peak;
                    const uint32_t sh = 1000000u / (100u + (uint32_t)(diff * diff));
                    if (sh >= best_sh_nd) {
                        best_sh_nd = sh;
                        best_no_discard = coarse[i];
                    }
                    pipe_dac = coarse[i];
                }
                /* Old un-discarded coarse pick mis-assigns init_dac=420's peak to coarse[0]=160 */
                assert(best_no_discard == 160u);
            }
        }
    }

    puts("PASS cam-isp");
    return 0;
}
