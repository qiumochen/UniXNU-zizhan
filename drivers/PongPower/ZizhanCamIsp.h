/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Pure-C SM8475 CAM-01 Titan 680 ISP/MIPI register programming, OV13B10 1364x768 RAW10 mode table,
 * MIPI RAW10 unpacker, and frame statistics/preview builder (zero OS headers; host-tested). */
#ifndef ZIZHAN_CAM_ISP_H
#define ZIZHAN_CAM_ISP_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include "ZizhanCamCc.h"
#include "ZizhanCci.h"

#ifdef __cplusplus
extern "C" {
#endif

enum {
    ZIZHAN_CAM_DT_RAW10       = 0x2bu,
    ZIZHAN_CAM_DEC_RAW10      = 0x02u,
    ZIZHAN_CAM_DEC_PAYLOAD    = 0x0fu,
    ZIZHAN_CAM_OV13B10_ADDR7  = 0x36u,
    ZIZHAN_CAM_OV13B10_W      = 1364u,
    ZIZHAN_CAM_OV13B10_H      = 768u,
    /* MIPI RAW10 packed row: ceil(1364 * 10 / 8) = 1705 -> 16-byte aligned stride = 1712 */
    ZIZHAN_CAM_OV13B10_STRIDE = 1712u,
    ZIZHAN_CAM_OV13B10_BYTES  = 1712u * 768u,
    /* Sony IMX766 50MP 1/1.56" Main Camera (4:1 binned 2048x1536 RAW10 on CSIPHY0 3-trio C-PHY) */
    ZIZHAN_CAM_IMX766_ADDR7   = 0x1au,
    ZIZHAN_CAM_DW9800V_ADDR7  = 0x0cu,
    ZIZHAN_CAM_RUMBAS4H_ADDR7 = 0x24u,
    ZIZHAN_CAM_IMX766_W       = 2048u,
    ZIZHAN_CAM_IMX766_H       = 1536u,
    ZIZHAN_CAM_IMX766_STRIDE  = 2560u,
    ZIZHAN_CAM_IMX766_BYTES   = 2560u * 1536u
};

/* Configure & lock SM8475 Lucid OLE CAM_CC_PLL0 at 1200 MHz (OUT_EVEN=600 MHz, OUT_ODD=400 MHz). */
static inline int zizhan_camcc_pll0_enable(const ZizhanCamCcOps *o) {
    if (!o || !o->read || !o->write || !o->pause_us || !o->polls) return ZizhanCamCcArgument;
    const uint32_t mode0 = o->read(o->context, 0x00u);
    const uint32_t op0   = o->read(o->context, 0x04u);
    if ((mode0 & 1u) && (op0 & 1u) && (mode0 & 0x80000000u)) {
        o->write(o->context, 0x18u, o->read(o->context, 0x18u) | 0x7u);
        return ZizhanCamCcOk;
    }
    /* sm8475_cam_cc_pll0_config (camcc-sm8450.c + clk-alpha-pll.c LUCID_OLE) */
    o->write(o->context, 0x10u, 0x4444003eu);   /* L=0x3e, CAL_L=0x44, RINGOSC_CAL_L=0x44 */
    o->write(o->context, 0x14u, 0x00008000u);   /* ALPHA=0x8000 -> 19.2 MHz * 62.5 = 1200 MHz */
    o->write(o->context, 0x20u, 0x20485699u);   /* CONFIG_CTL */
    o->write(o->context, 0x24u, 0x00182261u);   /* CONFIG_CTL_U */
    o->write(o->context, 0x28u, 0x82aa299cu);   /* CONFIG_CTL_U1 */
    o->write(o->context, 0x18u, 0x00008400u);   /* USER_CTL: even=/2 (600), odd=/3 (400) */
    o->write(o->context, 0x1cu, 0x00000005u);   /* USER_CTL_U */
    o->write(o->context, 0x2cu, 0x00000000u);   /* TEST_CTL */
    o->write(o->context, 0x30u, 0x00000003u);   /* TEST_CTL_U */
    o->write(o->context, 0x34u, 0x00009000u);   /* TEST_CTL_U1 */
    o->write(o->context, 0x38u, 0x00000034u);   /* TEST_CTL_U2 */

    o->write(o->context, 0x00u, o->read(o->context, 0x00u) & ~1u);
    o->write(o->context, 0x04u, 0u);            /* STANDBY */
    o->write(o->context, 0x00u, o->read(o->context, 0x00u) | 4u);   /* PLL_RESET_N */
    o->write(o->context, 0x04u, 1u);            /* PLL_RUN */

    unsigned locked = 0;
    for (unsigned i = 0; i < o->polls; ++i) {
        if (o->read(o->context, 0x00u) & 0x80000000u) { locked = 1; break; }
        o->pause_us(o->context, 10);
    }
    if (!locked && (o->read(o->context, 0x00u) & 0x80000000u)) { locked = 1; }
    if (!locked) { return ZizhanCamCcTimeout; }
    o->write(o->context, 0x18u, o->read(o->context, 0x18u) | 0x7u); /* PLL_OUT_MASK */
    o->write(o->context, 0x00u, o->read(o->context, 0x00u) | 1u);   /* PLL_OUTCTRL */
    return ZizhanCamCcOk;
}

static inline int zizhan_camcc_rcg_cfg(const ZizhanCamCcOps *o, uint32_t rcg, uint32_t parent_sel, uint32_t hid_div) {
    if (!o || !o->read || !o->write || !o->pause_us || !o->polls) { return ZizhanCamCcArgument; }
    const uint32_t cfg = o->read(o->context, rcg + 4u);
    o->write(o->context, rcg + 4u, (cfg & ~0x1037ffu) | ((parent_sel & 7u) << 8) | (hid_div & 0x1fu));
    o->write(o->context, rcg, o->read(o->context, rcg) | 1u);
    for (unsigned i = 0; i < o->polls; ++i) {
        if (!(o->read(o->context, rcg) & 1u)) { return ZizhanCamCcOk; }
        o->pause_us(o->context, 10);
    }
    if (!(o->read(o->context, rcg) & 1u)) { return ZizhanCamCcOk; }
    return ZizhanCamCcTimeout;
}

/* Bring up CAM_CC 400 MHz clocks for CSIPHY1 + TPG1 + CSID-lite0 + IFE-lite0 + CAMNOC AXI.
 * Unwinds every enabled branch, RCG, PLL0, and titan_top_gdsc in reverse order on partial failure. */
static inline int zizhan_camcc_isp_clocks_on(const ZizhanCamCcOps *o, unsigned *stage_out) {
    if (stage_out) { *stage_out = 0; }
    if (!o || !o->read || !o->write || !o->pause_us || !o->polls) { return ZizhanCamCcArgument; }
    if (zizhan_camcc_gdsc(o, ZizhanCamCcTitanGdscr, 1)) {
        (void)zizhan_camcc_gdsc(o, ZizhanCamCcTitanGdscr, 0);
        return ZizhanCamCcTimeout;
    }
    if (stage_out) { *stage_out = 1; }
    if (zizhan_camcc_pll0_enable(o)) {
        o->write(o->context, 0x00u, o->read(o->context, 0x00u) & ~1u);
        o->write(o->context, 0x18u, o->read(o->context, 0x18u) & ~0x7u);
        o->write(o->context, 0x04u, 0u);
        (void)zizhan_camcc_gdsc(o, ZizhanCamCcTitanGdscr, 0);
        return ZizhanCamCcTimeout;
    }
    if (stage_out) { *stage_out = 2; }
    /* slow_ahb=19.2M(XO), fast_ahb=300M(PLL0_MAIN/4->7), camnoc_axi=400M(PLL0_ODD/1->1),
     * cphy_rx=400M(PLL0_MAIN/3->5), csi1phytimer=400M(PLL0_ODD/1->1),
     * ife_lite=400M(PLL0_ODD/1->1), ife_lite_csid=400M(PLL0_ODD/1->1) */
    static const uint32_t rcgs_off[] = {0x13024u, 0x13000u, 0x15104u, 0x1104cu, 0x13194u, 0x10018u};
    if (zizhan_camcc_rcg_cfg(o, 0x10034u, 0u, 1u) ||
        zizhan_camcc_rcg_cfg(o, 0x10018u, 1u, 7u) ||
        zizhan_camcc_rcg_cfg(o, 0x13194u, 3u, 1u) ||
        zizhan_camcc_rcg_cfg(o, 0x1104cu, 1u, 5u) ||
        zizhan_camcc_rcg_cfg(o, 0x15104u, 3u, 1u) ||
        zizhan_camcc_rcg_cfg(o, 0x13000u, 3u, 1u) ||
        zizhan_camcc_rcg_cfg(o, 0x13024u, 3u, 1u)) {
        for (unsigned k = 0; k < sizeof(rcgs_off) / sizeof(rcgs_off[0]); ++k) {
            (void)zizhan_camcc_rcg_cfg(o, rcgs_off[k], 0u, 1u);
        }
        o->write(o->context, 0x00u, o->read(o->context, 0x00u) & ~1u);
        o->write(o->context, 0x18u, o->read(o->context, 0x18u) & ~0x7u);
        o->write(o->context, 0x04u, 0u);
        (void)zizhan_camcc_gdsc(o, ZizhanCamCcTitanGdscr, 0);
        return ZizhanCamCcTimeout;
    }
    if (stage_out) { *stage_out = 3; }
    o->write(o->context, 0x131f0u, o->read(o->context, 0x131f0u) | 1u);   /* core_ahb halt-delay */
    static const uint32_t branches[] = {
        0x13164u, /* cpas_ahb */
        0x1316cu, /* cpas_fast_ahb */
        0x131acu, /* camnoc_axi */
        0x13048u, /* ife_lite_ahb */
        0x13018u, /* ife_lite */
        0x13020u, /* cpas_ife_lite */
        0x1303cu, /* ife_lite_csid */
        0x13044u, /* ife_lite_cphy_rx */
        0x15100u, /* csid_csiphy_rx (for TPG1) */
        0x1511cu, /* csi1phytimer */
        0x15120u  /* csiphy1 */
    };
    for (unsigned i = 0; i < sizeof(branches) / sizeof(branches[0]); ++i) {
        if (zizhan_camcc_branch(o, branches[i], 1)) {
            for (unsigned j = i + 1u; j-- > 0u;) {
                (void)zizhan_camcc_branch(o, branches[j], 0);
            }
            o->write(o->context, 0x131f0u, o->read(o->context, 0x131f0u) & ~1u);
            for (unsigned k = 0; k < sizeof(rcgs_off) / sizeof(rcgs_off[0]); ++k) {
                (void)zizhan_camcc_rcg_cfg(o, rcgs_off[k], 0u, 1u);
            }
            o->write(o->context, 0x00u, o->read(o->context, 0x00u) & ~1u);
            o->write(o->context, 0x18u, o->read(o->context, 0x18u) & ~0x7u);
            o->write(o->context, 0x04u, 0u);
            (void)zizhan_camcc_gdsc(o, ZizhanCamCcTitanGdscr, 0);
            return ZizhanCamCcTimeout;
        }
    }
    if (stage_out) { *stage_out = 4; }
    return ZizhanCamCcOk;
}

static inline void zizhan_camcc_isp_clocks_off(const ZizhanCamCcOps *o) {
    if (!o || !o->read || !o->write || !o->pause_us || !o->polls) { return; }
    static const uint32_t branches_rev[] = {
        0x15120u, 0x1511cu, 0x15100u, 0x13044u, 0x1303cu, 0x13020u,
        0x13018u, 0x13048u, 0x131acu, 0x1316cu, 0x13164u
    };
    for (unsigned i = 0; i < sizeof(branches_rev) / sizeof(branches_rev[0]); ++i) {
        (void)zizhan_camcc_branch(o, branches_rev[i], 0);
    }
    o->write(o->context, 0x131f0u, o->read(o->context, 0x131f0u) & ~1u);
    /* Switch RCGs back to 19.2 MHz BI_TCXO before disabling PLL0 */
    const uint32_t rcgs[] = {0x13024u, 0x13000u, 0x15104u, 0x1104cu, 0x13194u, 0x10018u};
    for (unsigned i = 0; i < sizeof(rcgs) / sizeof(rcgs[0]); ++i) {
        (void)zizhan_camcc_rcg_cfg(o, rcgs[i], 0u, 1u);
    }
    o->write(o->context, 0x00u, o->read(o->context, 0x00u) & ~1u);
    o->write(o->context, 0x18u, o->read(o->context, 0x18u) & ~0x7u);
    o->write(o->context, 0x04u, 0u);
}

/* Configure & lock SM8475 Lucid OLE CAM_CC_PLL3 (0x3000) at 1350 MHz VCO / 675 MHz OUT_EVEN
 * (SVS_L1 corner in zizhan-live.dts cam_vfe0 & camcc-sm8450.c:1089; parent_map_2 src=6 for
 * cam_cc_ife_0_clk_src 0x11018: 19.2 MHz * (0x46 + 0x5000/65536) = 1350.0 MHz, /2 = 675.0 MHz). */
static inline int zizhan_camcc_pll3_enable(const ZizhanCamCcOps *o) {
    if (!o || !o->read || !o->write || !o->pause_us || !o->polls) { return ZizhanCamCcArgument; }
    const uint32_t base = 0x3000u;
    const uint32_t want_l = 0x44440046u;
    const uint32_t want_a = 0x00005000u;
    const uint32_t mode0 = o->read(o->context, base + 0x00u);
    const uint32_t op0   = o->read(o->context, base + 0x04u);
    if ((mode0 & 1u) && (op0 & 1u) && (mode0 & 0x80000000u) &&
        o->read(o->context, base + 0x10u) == want_l &&
        o->read(o->context, base + 0x14u) == want_a) {
        o->write(o->context, base + 0x18u, o->read(o->context, base + 0x18u) | 0x3u);
        return ZizhanCamCcOk;
    }
    o->write(o->context, base + 0x00u, o->read(o->context, base + 0x00u) & ~1u);
    o->write(o->context, base + 0x04u, 0u);          /* STANDBY before reprogramming L/ALPHA */
    o->write(o->context, base + 0x10u, want_l);      /* L=0x46 (70) */
    o->write(o->context, base + 0x14u, want_a);      /* ALPHA=0x5000 (0.3125) -> 1350.0 MHz */
    o->write(o->context, base + 0x20u, 0x20485699u); /* CONFIG_CTL */
    o->write(o->context, base + 0x24u, 0x00182261u); /* CONFIG_CTL_U */
    o->write(o->context, base + 0x28u, 0x82aa299cu); /* CONFIG_CTL_U1 */
    o->write(o->context, base + 0x18u, 0x00000400u); /* USER_CTL: post_div_even=/2 (675 MHz) */
    o->write(o->context, base + 0x1cu, 0x00000005u); /* USER_CTL_U */
    o->write(o->context, base + 0x2cu, 0x00000000u); /* TEST_CTL */
    o->write(o->context, base + 0x30u, 0x00000003u); /* TEST_CTL_U */
    o->write(o->context, base + 0x34u, 0x00009000u); /* TEST_CTL_U1 */
    o->write(o->context, base + 0x38u, 0x00000034u); /* TEST_CTL_U2 */

    o->write(o->context, base + 0x00u, o->read(o->context, base + 0x00u) | 4u); /* PLL_RESET_N */
    o->write(o->context, base + 0x04u, 1u);          /* PLL_RUN */

    unsigned locked = 0;
    for (unsigned i = 0; i < o->polls; ++i) {
        if (o->read(o->context, base + 0x00u) & 0x80000000u) { locked = 1; break; }
        o->pause_us(o->context, 10);
    }
    if (!locked && (o->read(o->context, base + 0x00u) & 0x80000000u)) { locked = 1; }
    if (!locked) { return ZizhanCamCcTimeout; }
    o->write(o->context, base + 0x18u, o->read(o->context, base + 0x18u) | 0x3u); /* MAIN + EVEN */
    o->write(o->context, base + 0x00u, o->read(o->context, base + 0x00u) | 1u);   /* PLL_OUTCTRL */
    return ZizhanCamCcOk;
}

static inline void zizhan_camcc_pll3_disable(const ZizhanCamCcOps *o) {
    if (!o || !o->read || !o->write) { return; }
    const uint32_t base = 0x3000u;
    o->write(o->context, base + 0x00u, o->read(o->context, base + 0x00u) & ~1u);
    o->write(o->context, base + 0x18u, o->read(o->context, base + 0x18u) & ~0x7u);
    o->write(o->context, base + 0x04u, 0u);
}

/* Bring up full IFE_0 + CSID_0 power domain and SVS_L1 clocks (requires titan_top_gdsc + PLL0 on):
 *  - fast_ahb_clk_src (0x10018): PLL0_MAIN/3 = 400 MHz (hid_div=5)
 *  - cphy_rx_clk_src  (0x1104c): PLL0_MAIN/2.5 = 480 MHz (hid_div=4, camcc-sm8450.c:902)
 *  - csid_clk_src     (0x13174): PLL0_MAIN/2.5 = 480 MHz (hid_div=4, camcc-sm8450.c:1019)
 *  - ife_0_clk_src    (0x11018): PLL3_EVEN/1 = 675 MHz (hid_div=1, camcc-sm8450.c:1089)
 * Note: SM8475 VFE_0 (cam_vfe_top_ver4.c:708 / camss-vfe-680.c:111 / zizhan-live.dts cam_vfe0) has no
 * BCR reset; hot-pulsing CAM_CC_IFE_0_BCR (+0x11000) while clocks/GDSC are active desynchronizes the
 * CSID_0 <-> IFE_0 RUP/CCIF bridge so RDI0 RUP_DONE (BIT 23) never latches (rdi0=0x11e00, bytes=0/0). */
static inline int zizhan_camcc_ife0_clocks_on(const ZizhanCamCcOps *o, unsigned *stage_out) {
    if (stage_out) { *stage_out = 0; }
    if (!o || !o->read || !o->write || !o->pause_us || !o->polls) { return ZizhanCamCcArgument; }
    /* Enable critical cam_cc_gdsc_clk (0x1320c, camcc-sm8450.c:2918) before switching ife_0_gdsc,
     * then perform bounded POLL_CFG_GDSCR (+0x11008 BIT 16 POWER_UP_COMPLETE, camcc-sm8450.c:2966). */
    o->write(o->context, 0x1320cu, o->read(o->context, 0x1320cu) | 1u);
    if (zizhan_camcc_gdsc(o, 0x11004u, 1)) {
        (void)zizhan_camcc_gdsc(o, 0x11004u, 0);
        return ZizhanCamCcTimeout;
    } /* ife_0_gdsc */
    for (unsigned gi = 0; gi < 64u && gi < o->polls; ++gi) {
        const uint32_t cfg_gdscr = o->read(o->context, 0x11008u);
        if (cfg_gdscr == 0u || (cfg_gdscr & (1u << 16)) != 0u) {
            break;
        }
        o->pause_us(o->context, 10);
    }
    if (stage_out) { *stage_out = 1; }
    if (zizhan_camcc_pll3_enable(o)) {
        (void)zizhan_camcc_gdsc(o, 0x11004u, 0);
        return ZizhanCamCcTimeout;
    }
    if (stage_out) { *stage_out = 2; }
    if (zizhan_camcc_rcg_cfg(o, 0x10018u, 1u, 5u) ||
        zizhan_camcc_rcg_cfg(o, 0x1104cu, 1u, 4u) ||
        zizhan_camcc_rcg_cfg(o, 0x13174u, 1u, 4u) ||
        zizhan_camcc_rcg_cfg(o, 0x11018u, 6u, 1u)) {
        (void)zizhan_camcc_rcg_cfg(o, 0x11018u, 0u, 1u);
        (void)zizhan_camcc_rcg_cfg(o, 0x13174u, 0u, 1u);
        if (o->read(o->context, 0x00u) & 1u) {
            (void)zizhan_camcc_rcg_cfg(o, 0x1104cu, 1u, 5u);
            (void)zizhan_camcc_rcg_cfg(o, 0x10018u, 1u, 7u);
        }
        zizhan_camcc_pll3_disable(o);
        (void)zizhan_camcc_gdsc(o, 0x11004u, 0);
        return ZizhanCamCcTimeout;
    }
    if (stage_out) { *stage_out = 3; }
    static const uint32_t branches[] = {
        0x131b4u, /* cam_cc_camnoc_dcd_xo_clk (camcc-sm8450.c:1559) */
        0x1318cu, /* cam_cc_csid_clk */
        0x11048u, /* cam_cc_ife_0_fast_ahb_clk */
        0x11038u, /* cam_cc_cpas_ife_0_clk */
        0x11030u  /* cam_cc_ife_0_clk */
    };
    for (unsigned i = 0; i < sizeof(branches) / sizeof(branches[0]); ++i) {
        if (zizhan_camcc_branch(o, branches[i], 1)) {
            for (unsigned j = i; j-- > 0;) {
                (void)zizhan_camcc_branch(o, branches[j], 0);
            }
            (void)zizhan_camcc_rcg_cfg(o, 0x11018u, 0u, 1u);
            (void)zizhan_camcc_rcg_cfg(o, 0x13174u, 0u, 1u);
            if (o->read(o->context, 0x00u) & 1u) {
                (void)zizhan_camcc_rcg_cfg(o, 0x1104cu, 1u, 5u);
                (void)zizhan_camcc_rcg_cfg(o, 0x10018u, 1u, 7u);
            }
            zizhan_camcc_pll3_disable(o);
            (void)zizhan_camcc_gdsc(o, 0x11004u, 0);
            return ZizhanCamCcTimeout;
        }
    }
    if (stage_out) { *stage_out = 4; }
    return ZizhanCamCcOk;
}

static inline void zizhan_camcc_ife0_clocks_off(const ZizhanCamCcOps *o) {
    if (!o || !o->read || !o->write || !o->pause_us || !o->polls) { return; }
    static const uint32_t branches_rev[] = { 0x11030u, 0x11038u, 0x11048u, 0x1318cu, 0x131b4u };
    for (unsigned i = 0; i < sizeof(branches_rev) / sizeof(branches_rev[0]); ++i) {
        (void)zizhan_camcc_branch(o, branches_rev[i], 0);
    }
    (void)zizhan_camcc_rcg_cfg(o, 0x11018u, 0u, 1u);
    (void)zizhan_camcc_rcg_cfg(o, 0x13174u, 0u, 1u);
    if (o->read(o->context, 0x00u) & 1u) {
        (void)zizhan_camcc_rcg_cfg(o, 0x1104cu, 1u, 5u);
        (void)zizhan_camcc_rcg_cfg(o, 0x10018u, 1u, 7u);
    }
    zizhan_camcc_pll3_disable(o);
    (void)zizhan_camcc_gdsc(o, 0x11004u, 0);
}

/* CPAS_TOP (0x0ac13000) Q-channel wake + CAMNOC (0x0ac19000) IFE_RDI_WR real-time NIU QoS
 * (cam_cpas_hw.c:2001-2030, cam_cpastop_hw.c:851-888, cpastop_v680_110.h:12-62, 300-337, 1291-1294).
 * After titan_top_gdsc power-on, IFE_RDI_WR (+0x5230..+0x5248) resets to priority=0 / urgency=0 /
 * danger=0, causing 120 Hz DPU fetches on MNOC (cam_hf_0) to starve WM24's 1.20 GB/s C-PHY bursts. */
static inline void zizhan_cpas_camnoc_init_ife_rdi(const ZizhanCamCcOps *cpas_top,
                                                   const ZizhanCamCcOps *camnoc) {
    if (cpas_top && cpas_top->read && cpas_top->write) {
        if ((cpas_top->read(cpas_top->context, 0x060u) & 1u) == 0u) {
            cpas_top->write(cpas_top->context, 0x05cu, 1u); /* QCHANNEL_CTRL force_on */
            if (cpas_top->pause_us) {
                for (unsigned i = 0; i < cpas_top->polls; ++i) {
                    if (cpas_top->read(cpas_top->context, 0x060u) & 1u) { break; }
                    cpas_top->pause_us(cpas_top->context, 10);
                }
            }
        }
    }
    if (!camnoc || !camnoc->write) { return; }
    camnoc->write(camnoc->context, 0x2280u, 0x00000001u); /* CAM_NOC_SBM_FLAGOUTCLR0_LOW */
    camnoc->write(camnoc->context, 0x2018u, 0x00000001u); /* CAM_NOC_ERL_ERRCLR_LOW */
    camnoc->write(camnoc->context, 0x2008u, 0x00000001u); /* CAM_NOC_ERL_MAINCTL_LOW */
    camnoc->write(camnoc->context, 0x2240u, 0x0000003eu); /* CAM_NOC_SBM_FAULTINEN0_LOW */
    camnoc->write(camnoc->context, 0x5230u, 0x66665433u); /* IFE_RDI_WR_PRIORITYLUT_LOW */
    camnoc->write(camnoc->context, 0x5234u, 0x66666666u); /* IFE_RDI_WR_PRIORITYLUT_HIGH */
    camnoc->write(camnoc->context, 0x5238u, 0x00001e30u); /* IFE_RDI_WR_URGENCY_LOW */
    camnoc->write(camnoc->context, 0x5240u, 0xffffff00u); /* IFE_RDI_WR_DANGERLUT_LOW */
    camnoc->write(camnoc->context, 0x5248u, 0x0000000fu); /* IFE_RDI_WR_SAFELUT_LOW */
}

/* Wait for CAMNOC sbm_SenseIn0_Low (+0x2300 bits[19:17] = 0x000e0000, cpastop_v680_110.h:1270-1278
 * camnoc_flush_slave_pending_trans) to drain live pending slave transactions before power-cycling
 * ife_0_gdsc or tearing down SMMU mappings. Note: +0x5220 (IFE_RDI_WR_MAXWR_LOW, cpastop_v680_110.h:367)
 * is a read-only peak watermark [Queued=bits10:0, Pending=bits22:16] since titan_top_gdsc power-on. */
static inline int zizhan_camnoc_wait_ife_rdi_idle(const ZizhanCamCcOps *camnoc) {
    if (!camnoc || !camnoc->read || !camnoc->pause_us) { return 0; }
    for (unsigned i = 0; i < camnoc->polls; ++i) {
        if ((camnoc->read(camnoc->context, 0x2300u) & 0x000e0000u) == 0u) {
            return 0;
        }
        camnoc->pause_us(camnoc->context, 10);
    }
    if ((camnoc->read(camnoc->context, 0x2300u) & 0x000e0000u) == 0u) {
        return 0;
    }
    return -1;
}

/* Encode an additive SM8475 RPMh BCM command word for MM0 (cam_hf_0 -> MNOC, bus_width=32 in
 * zizhan-live.dts:27187, camnoc-axi-min-ib-bw=3.0 GB/s in zizhan-live.dts:27196) on top of any
 * existing non-zero DRV2 display vote so DPU scanout + IMX766 1.20 GB/s bursts never contend. */
static inline uint32_t zizhan_cam_mm0_bcm_vote(const uint8_t aux[8], uint32_t ab_kbps,
                                               uint32_t ib_kbps, uint32_t bus_width,
                                               uint32_t base_vote) {
    const uint32_t commit_valid = (1u << 30) | (1u << 29);
    if (!aux || !bus_width || aux[7] != 0u) { return 0u; }
    const uint32_t unit = (uint32_t)aux[0] | ((uint32_t)aux[1] << 8) |
                          ((uint32_t)aux[2] << 16) | ((uint32_t)aux[3] << 24);
    const uint32_t conn = (uint32_t)aux[4] | ((uint32_t)aux[5] << 8);
    if (!unit || !conn) { return 0u; }
    uint64_t ab_u = ab_kbps ? (((uint64_t)ab_kbps * conn / bus_width) * 1000ull / unit) : 0ull;
    uint64_t ib_u = ib_kbps ? (((uint64_t)ib_kbps * conn / bus_width) * 1000ull / unit) : 0ull;
    if (ab_kbps && ab_u == 0ull) { ab_u = 1ull; }
    if (ib_kbps && ib_u == 0ull) { ib_u = 1ull; }
    const uint64_t cur_ab = ((uint64_t)base_vote >> 14) & 0x3fffull;
    const uint64_t cur_ib = (uint64_t)base_vote & 0x3fffull;
    ab_u += cur_ab;
    ib_u += cur_ib;
    if (ab_u > 0x3fffull) { ab_u = 0x3fffull; }
    if (ib_u > 0x3fffull) { ib_u = 0x3fffull; }
    return commit_valid | ((uint32_t)ab_u << 14) | (uint32_t)ib_u;
}

/* Build a 2-command single-VCD RPMh BCM batch pair (drivers_interconnect_qcom_bcm-voter.c:99-105,
 * 172-192 + waipio.c:1971-1990, 2019-2036):
 *  - cmd[0] (bandwidth BCM, e.g. MM0 0x50030 in VCD 4 or SH0 0x50004 in VCD 1): VALID=1, COMMIT=0;
 *  - cmd[1] (enable_mask=0x1 gate BCM in the same VCD, e.g. MM1 0x50034 for qnm_camnoc_hf/icp/sf
 *    or SH1 0x50008 for alm_sys_tcu): COMMIT=1 | VALID=1 | vote_x=0 | vote_y=0x1 (0x60000001). */
static inline int zizhan_cam_vcd_enable_pair(const uint8_t bw_aux[8], const uint8_t en_aux[8],
                                             uint32_t ab_kbps, uint32_t ib_kbps,
                                             uint32_t bus_width, uint32_t base_bw_vote,
                                             uint32_t *out_bw_cmd, uint32_t *out_en_cmd) {
    if (!bw_aux || !en_aux || !out_bw_cmd || !out_en_cmd) { return -1; }
    if (bw_aux[6] >= 16u || en_aux[6] != bw_aux[6] || en_aux[7] != 0u) { return -1; }
    const uint32_t bw = zizhan_cam_mm0_bcm_vote(bw_aux, ab_kbps, ib_kbps, bus_width, base_bw_vote);
    if (bw == 0u) { return -1; }
    *out_bw_cmd = (bw & ~(1u << 30)) | (1u << 29);
    *out_en_cmd = (1u << 30) | (1u << 29) | 1u;
    return 0;
}

typedef struct {
    uint32_t nz_words;
    uint32_t first_nz_off;
    uint32_t first_z_off;
    uint32_t last_nz_off;
} ZizhanCamCutoffDiag;

/* Scan a zero-initialized DMA frame buffer at 32-bit word (4-byte) resolution to locate the exact
 * contiguous write cutoff (first_z_off) and highest non-zero byte offset (last_nz_off). */
static inline void zizhan_cam_scan_cutoff(const volatile uint32_t *words, uint32_t byte_len,
                                          ZizhanCamCutoffDiag *out) {
    if (!out) { return; }
    out->nz_words = 0u;
    out->first_nz_off = 0xffffffffu;
    out->first_z_off = 0xffffffffu;
    out->last_nz_off = 0xffffffffu;
    if (!words || byte_len < 4u) { return; }
    const uint32_t count = byte_len / 4u;
    for (uint32_t i = 0u; i < count; ++i) {
        if (words[i] != 0u) {
            out->nz_words++;
            if (out->first_nz_off == 0xffffffffu) {
                out->first_nz_off = i * 4u;
            }
            out->last_nz_off = i * 4u;
        } else if (out->first_nz_off != 0xffffffffu && out->first_z_off == 0xffffffffu) {
            out->first_z_off = i * 4u;
        }
    }
    if (out->first_nz_off != 0xffffffffu && out->first_z_off == 0xffffffffu) {
        out->first_z_off = count * 4u;
    }
}

/* Power-cycle ife_0_gdsc (+0x11004) with branch clocks gated off first to hardware-reset VFE_0 / IFE_0
 * cleanly between retry candidates without hot-pulsing CAM_CC_IFE_0_BCR. */
static inline int zizhan_camcc_ife0_gdsc_reset(const ZizhanCamCcOps *o) {
    if (!o || !o->read || !o->write || !o->pause_us || !o->polls) {
        return ZizhanCamCcArgument;
    }
    zizhan_camcc_ife0_clocks_off(o);
    o->pause_us(o->context, 50);
    return zizhan_camcc_ife0_clocks_on(o, NULL);
}

/* CSIPHY 3PH v2.1.2/2.1.3 Gen2 2PH 4-lane D-PHY (regs->offset = 0x1000, camss-csiphy-3ph-1-0.c). */
static inline uint8_t zizhan_csiphy_settle_cnt(uint64_t link_freq_hz, uint32_t timer_clk_hz) {
    if (!link_freq_hz || !timer_clk_hz) return 0x10u;
    const uint64_t ui_ps = (1000000000000ull / link_freq_hz) / 2ull;
    const uint64_t t_settle_ps = 85000ull + 6ull * ui_ps;
    const uint64_t timer_ps = 1000000000000ull / (uint64_t)timer_clk_hz;
    const uint64_t raw = timer_ps ? (t_settle_ps / timer_ps) : 16ull;
    return (uint8_t)(raw > 6ull ? (raw - 6ull) : 1ull);
}

typedef struct { uint16_t off; uint8_t val; uint8_t delay_us; uint8_t is_settle; } ZizhanCsiphyReg;

static inline uint32_t zizhan_csiphy_dphy_enable(const ZizhanCamCcOps *phy, uint64_t link_freq_hz,
                                                 uint32_t timer_clk_hz, uint8_t num_lanes) {
    if (!phy || !phy->read || !phy->write || !phy->pause_us) return 0;
    const uint32_t cmn = 0x1000u;
    /* Read HW version via CTRL6 SHOW_REV_ID */
    phy->write(phy->context, cmn + 0x18u, 0x02u);
    const uint32_t hw_ver = (phy->read(phy->context, cmn + 0xb0u + 0x30u) & 0xffu) |
                            ((phy->read(phy->context, cmn + 0xb0u + 0x34u) & 0xffu) << 8) |
                            ((phy->read(phy->context, cmn + 0xb0u + 0x38u) & 0xffu) << 16) |
                            ((phy->read(phy->context, cmn + 0xb0u + 0x3cu) & 0xffu) << 24);
    /* Reset */
    phy->write(phy->context, cmn + 0x00u, 0x01u);
    phy->pause_us(phy->context, 5000);
    phy->write(phy->context, cmn + 0x00u, 0x00u);

    const uint8_t settle = zizhan_csiphy_settle_cnt(link_freq_hz, timer_clk_hz);
    uint32_t lane_en = 0x80u; /* CLK_ENABLE */
    const uint8_t n = (num_lanes >= 1u && num_lanes <= 4u) ? num_lanes : 4u;
    for (uint8_t i = 0; i < n; ++i) lane_en |= (1u << (i * 2u));
    phy->write(phy->context, cmn + 0x14u, lane_en); /* CTRL5 */
    phy->write(phy->context, cmn + 0x18u, 0x01u);   /* CTRL6: COMMON_PWRDN_B */
    phy->write(phy->context, cmn + 0x1cu, 0x02u);   /* CTRL7 */
    phy->write(phy->context, cmn + 0x00u, 0x00u);   /* CTRL0 */

    /* Gen2 2PH D-PHY clock lane (0x0E00) + 4 data lanes (0x0000, 0x0400, 0x0800, 0x0C00) */
    static const ZizhanCsiphyReg kClkRegs[] = {
        {0x0e90, 0x0f, 0, 0}, {0x0e98, 0x08, 0, 0}, {0x0e94, 0x07, 1, 0},
        {0x0e30, 0x00, 0, 0}, {0x0e28, 0x04, 0, 0}, {0x0e00, 0x80, 0, 0},
        {0x0e0c, 0xff, 0, 0}, {0x0e38, 0x1f, 0, 0}, {0x0e2c, 0x01, 0, 0},
        {0x0e34, 0x0f, 0, 0}, {0x0e1c, 0x0a, 0, 0}, {0x0e14, 0x60, 0, 0},
        {0x0e3c, 0xb8, 0, 0}, {0x0e04, 0x0c, 0, 0}, {0x0e20, 0x00, 0, 0},
        {0x0e08, 0x10, 0, 1}, {0x0e10, 0x52, 0, 0}
    };
    static const ZizhanCsiphyReg kDataTemplate[] = {
        {0x0094, 0x00, 0, 0}, {0x00a0, 0x00, 0, 0}, {0x0090, 0x0f, 0, 0},
        {0x0098, 0x08, 0, 0}, {0x0094, 0x07, 1, 0},
        {0x0030, 0x00, 0, 0}, {0x0000, 0x8e, 0, 0}, {0x0038, 0xfe, 0, 0},
        {0x002c, 0x01, 0, 0}, {0x0034, 0x0f, 0, 0}, {0x001c, 0x0a, 0, 0},
        {0x0014, 0x60, 0, 0}, {0x003c, 0xb8, 0, 0}, {0x0004, 0x0c, 0, 0},
        {0x0020, 0x00, 0, 0}, {0x0008, 0x10, 0, 1}, {0x0010, 0x52, 0, 0},
        {0x0094, 0xd7, 0, 0}, {0x005c, 0x04, 0, 0}, {0x0060, 0xbd, 0, 0},
        {0x0064, 0x7f, 0, 0}
    };
    for (unsigned i = 0; i < sizeof(kClkRegs) / sizeof(kClkRegs[0]); ++i) {
        phy->write(phy->context, kClkRegs[i].off, kClkRegs[i].is_settle ? settle : kClkRegs[i].val);
        if (kClkRegs[i].delay_us) phy->pause_us(phy->context, kClkRegs[i].delay_us);
    }
    for (unsigned lane = 0; lane < n; ++lane) {
        const uint32_t base = lane * 0x400u;
        for (unsigned i = 0; i < sizeof(kDataTemplate) / sizeof(kDataTemplate[0]); ++i) {
            phy->write(phy->context, base + kDataTemplate[i].off,
                       kDataTemplate[i].is_settle ? settle : kDataTemplate[i].val);
            if (kDataTemplate[i].delay_us) phy->pause_us(phy->context, kDataTemplate[i].delay_us);
        }
    }
    for (unsigned i = 11; i < 22; ++i) phy->write(phy->context, cmn + 4u * i, 0u);
    return hw_ver;
}

static inline void zizhan_csiphy_dphy_disable(const ZizhanCamCcOps *phy) {
    if (!phy || !phy->write) return;
    phy->write(phy->context, 0x1014u, 0u);
    phy->write(phy->context, 0x1018u, 0u);
}

/* CSIPHY 3PH v2.1.3 Gen2 3-trio C-PHY (extracted from Xiaomi MIX Fold 2 L18 camera.ko:
 * csiphy_3ph_v2_1_3_reg + csiphy_common_reg_2_1_3 + data_rate_delta_table_2_1_3_xiaomi_l18).
 * rate_profile: 0 = ~700 Msps/trio (bw<=4.79G), 1 = ~1400 Msps/trio (bw<=10.26G),
 *               2 = ~1000 Msps/trio (bw<=6.84G), 3 = ~333 Msps/trio (bw<=2.28G). */
static inline uint32_t zizhan_csiphy_cphy_enable(const ZizhanCamCcOps *phy, uint8_t settle, uint8_t rate_profile) {
    if (!phy || !phy->read || !phy->write || !phy->pause_us) return 0;
    const uint32_t cmn = 0x1000u;
    phy->write(phy->context, cmn + 0x18u, 0x02u);
    const uint32_t hw_ver = (phy->read(phy->context, cmn + 0xb0u + 0x30u) & 0xffu) |
                            ((phy->read(phy->context, cmn + 0xb0u + 0x34u) & 0xffu) << 8) |
                            ((phy->read(phy->context, cmn + 0xb0u + 0x38u) & 0xffu) << 16) |
                            ((phy->read(phy->context, cmn + 0xb0u + 0x3cu) & 0xffu) << 24);
    /* Common C-PHY 3-trio enable (csiphy_common_reg_2_1_3):
     * odd bits (1<<1)|(1<<3)|(1<<5) = 0x2a, CTRL6=0x01, CTRL7=0x7a, then hold SW_RESET (0x1000=0x01)
     * across delta-table and 3PH per-trio programming before csiphy_reset_exit_reg_2_1_3 (0x1000=0x0e). */
    phy->write(phy->context, cmn + 0x14u, 0x2au);
    phy->write(phy->context, cmn + 0x84u, 0x00u);
    phy->write(phy->context, cmn + 0x18u, 0x01u);
    phy->write(phy->context, cmn + 0x1cu, 0x7au);
    phy->write(phy->context, cmn + 0x14u, 0x2au);
    phy->write(phy->context, cmn + 0x00u, 0x01u);
    phy->pause_us(phy->context, 10);

    /* L18 data_rate_delta_table_2_1_3_xiaomi_l18 overrides for 0x270, 0x274, 0x278, 0x214 */
    uint8_t r270 = 0x00u, r274 = 0x03u, r278 = 0x20u, r214 = 0x00u; /* 0: ~700 Msps (<=4.79G) */
    if (rate_profile == 1u)      { r270 = 0x01u; r274 = 0x00u; r278 = 0x06u; r214 = 0x00u; } /* ~1500 Msps (<=10.26G) */
    else if (rate_profile == 2u) { r270 = 0x01u; r274 = 0x00u; r278 = 0x17u; r214 = 0x00u; } /* ~1000 Msps (<=6.84G) */
    else if (rate_profile == 3u) { r270 = 0x00u; r274 = 0x03u; r278 = 0x58u; r214 = 0x09u; } /* ~333 Msps  (<=2.28G) */
    else if (rate_profile == 4u) { r270 = 0x01u; r274 = 0x00u; r278 = 0x02u; r214 = 0x00u; } /* ~1667 Msps (<=11.40G) */
    else if (rate_profile == 5u) { r270 = 0x01u; r274 = 0x00u; r278 = 0x00u; r214 = 0x00u; } /* ~2000 Msps (<=13.68G) */

    for (unsigned trio = 0; trio < 3u; ++trio) {
        const uint32_t off = trio * 0x400u;
        phy->write(phy->context, off + 0x0270u, r270);
        phy->write(phy->context, off + 0x0274u, r274);
        phy->write(phy->context, off + 0x0278u, r278);
        phy->write(phy->context, off + 0x0288u, 0x20u);
        phy->write(phy->context, off + 0x028cu, 0x30u);
        phy->write(phy->context, off + 0x026cu, 0x3du);
        phy->write(phy->context, off + 0x0290u, 0x02u);
        phy->write(phy->context, off + 0x0214u, r214);
    }
    phy->write(phy->context, 0x108cu, 0x00u);
    phy->pause_us(phy->context, 10);

    /* Base per-trio sequence (csiphy_3ph_v2_1_3_reg: trio 0=0x0200, trio 1=0x0600, trio 2=0x0a00) */
    static const ZizhanCsiphyReg kTrioTemplate[] = {
        {0x0268, 0xf1, 100, 0}, {0x0294, 0x09,   0, 0}, {0x02f4, 0x00,   0, 0},
        {0x02f8, 0x00,   0, 0}, {0x02fc, 0x00,   0, 0}, {0x02f0, 0x00,   2, 0},
        {0x02f0, 0xef, 100, 0}, {0x0204, 0x00,   0, 0}, {0x020c, 0x10,   0, 1},
        {0x0208, 0x00,   0, 0}, {0x0210, 0x00,   0, 0}, {0x02e4, 0x00,   0, 0},
        {0x02e8, 0x7f,   0, 0}, {0x02ec, 0x7f,   0, 0}, {0x0218, 0x3e,   0, 0},
        {0x021c, 0x41,   0, 0}, {0x0220, 0x41,   0, 0}, {0x0224, 0x7f,   0, 0},
        {0x0228, 0x00,   0, 0}, {0x022c, 0x00,   0, 0}, {0x0264, 0x01,   0, 0},
        {0x0284, 0x00,   0, 0}, {0x0244, 0xb2,   0, 0}, {0x0310, 0x35,   0, 0},
        {0x02bc, 0xd0,   0, 0}, {0x0254, 0x00,   0, 0}, {0x0240, 0x00,   0, 0},
        {0x0260, 0xa8,   0, 0}
    };
    for (unsigned trio = 0; trio < 3u; ++trio) {
        const uint32_t off = trio * 0x400u;
        for (unsigned i = 0; i < sizeof(kTrioTemplate) / sizeof(kTrioTemplate[0]); ++i) {
            phy->write(phy->context, off + kTrioTemplate[i].off,
                       kTrioTemplate[i].is_settle ? settle : kTrioTemplate[i].val);
            if (kTrioTemplate[i].delay_us) phy->pause_us(phy->context, kTrioTemplate[i].delay_us);
        }
    }
    phy->pause_us(phy->context, 105);

    /* csiphy_reset_exit_reg_2_1_3 (0x8e080): release SW_RESET, enable 3PH CDR (0x0e) and power up 0x102c=0xff.
     * Note: on v2.1.3 IRQ regs start at 0x1058 (not v1.x 0x102c), so never zero 0x102c..0x1054! */
    phy->write(phy->context, cmn + 0x00u, 0x00u);
    phy->write(phy->context, cmn + 0x00u, 0x0eu);
    phy->pause_us(phy->context, 3100);
    phy->write(phy->context, cmn + 0x2cu, 0xffu);
    for (unsigned i = 0; i < 11; ++i) phy->write(phy->context, cmn + 0x58u + 4u * i, 0u);
    return hw_ver;
}

/* TPG1 (0xacf7000, phy_id=1) RAW10 color-bar / incrementing generator (camss-tpg-gen1.c). */
static inline uint32_t zizhan_tpg_start(const ZizhanCamCcOps *tpg, uint16_t width, uint16_t height, uint8_t lanes) {
    if (!tpg || !tpg->read || !tpg->write) return 0;
    const uint32_t ver = tpg->read(tpg->context, 0x00u);
    tpg->write(tpg->context, 0x64u, 0u);
    tpg->write(tpg->context, 0x1f4u, 1u);
    const uint8_t ln = (lanes >= 1u && lanes <= 4u) ? lanes : 4u;
    tpg->write(tpg->context, 0x68u, 0u);            /* VC0 CFG0: 1 DT, continuous frames */
    tpg->write(tpg->context, 0x6cu, 0x12345678u);   /* LFSR seed */
    const uint32_t hbi = ((uint32_t)width * 10u * 545u + (800u * ln - 1u)) / (800u * ln);
    const uint32_t vbi = ((uint32_t)height * 10u) / 100u;
    tpg->write(tpg->context, 0x70u, hbi);
    tpg->write(tpg->context, 0x74u, vbi);
    tpg->write(tpg->context, 0x78u, 0xau << 8);     /* COLOR_BARS_CFG */
    tpg->write(tpg->context, 0x7cu, ((uint32_t)width << 16) | (uint32_t)height);
    tpg->write(tpg->context, 0x80u, ZIZHAN_CAM_DT_RAW10);
    /* PAYLOAD_MODE = COLOR_BARS - 1 = 8, USER=0xBE, ENCODE_FORMAT=2 (RAW10) */
    const uint32_t cfg2 = (ver >= 0x20010000u)
        ? (8u | (0xbeu << 4) | (2u << 28))
        : (8u | (0xbeu << 4) | (2u << 20));
    tpg->write(tpg->context, 0x84u, cfg2);
    tpg->write(tpg->context, 0x64u, 1u | ((uint32_t)(ln - 1u) << 4));
    return ver;
}

static inline void zizhan_tpg_stop(const ZizhanCamCcOps *tpg) {
    if (!tpg || !tpg->write) return;
    tpg->write(tpg->context, 0x64u, 0u);
    tpg->write(tpg->context, 0x1f4u, 1u);
}

/* CSID-lite0 / CSID_0 (camss-csid-680.c:321-360) reset: re-program BUF_DONE_IRQ_MASK (+0x90),
 * TOP_IRQ_MASK (+0x80), and RDI0_IRQ_MASK (+0xf0) AFTER SW_RST|HW_RST completes so SW_RST never
 * leaves BUF_DONE_IRQ_MASK wiped to 0 on full CSID_0 (BIT 14 RDI0 buf_done). */
static inline int zizhan_csid_lite_reset(const ZizhanCamCcOps *csid) {
    if (!csid || !csid->read || !csid->write || !csid->pause_us || !csid->polls) { return -1; }
    csid->write(csid->context, 0x84u, 0xffffffffu); /* TOP_IRQ_CLEAR */
    csid->write(csid->context, 0x94u, 0xffffffffu); /* BUF_DONE_IRQ_CLEAR */
    csid->write(csid->context, 0x14u, 1u);          /* IRQ_CMD_CLEAR */
    csid->write(csid->context, 0x80u, 1u);          /* Unmask RESET_DONE during reset */
    csid->write(csid->context, 0x0cu, 0x11u);       /* RESET_CFG: IMMEDIATE | LOCATION_COMPLETE */
    csid->write(csid->context, 0x10u, 0x03u);       /* RESET_CMD: HW_RESET | SW_RESET */
    for (unsigned i = 0; i < csid->polls; ++i) {
        const uint32_t top = csid->read(csid->context, 0x7cu);
        if (top & 1u) {
            csid->write(csid->context, 0x84u, top);
            csid->write(csid->context, 0x94u, 0xffffffffu); /* BUF_DONE_IRQ_CLEAR post-SW_RST */
            csid->write(csid->context, 0x90u, 0xffffffffu); /* BUF_DONE_IRQ_MASK post-SW_RST */
            csid->write(csid->context, 0x80u, 0xffffffffu); /* TOP_IRQ_MASK post-SW_RST */
            csid->write(csid->context, 0xf0u, 1u << 23);    /* RDI0 RUP_DONE mask post-SW_RST */
            csid->write(csid->context, 0x14u, 1u);
            return 0;
        }
        csid->pause_us(csid->context, 10);
    }
    {
        const uint32_t top = csid->read(csid->context, 0x7cu);
        if (top & 1u) {
            csid->write(csid->context, 0x84u, top);
            csid->write(csid->context, 0x94u, 0xffffffffu);
            csid->write(csid->context, 0x90u, 0xffffffffu);
            csid->write(csid->context, 0x80u, 0xffffffffu);
            csid->write(csid->context, 0xf0u, 1u << 23);
            csid->write(csid->context, 0x14u, 1u);
            return 0;
        }
    }
    return -2;
}

static inline void zizhan_csid_lite_start_rdi0_vc(const ZizhanCamCcOps *csid, uint8_t csiphy_id,
                                                  uint8_t lanes, uint16_t lane_assign, int use_tpg, int is_cphy,
                                                  uint8_t vc) {
    if (!csid || !csid->read || !csid->write) {
        return;
    }
    const uint8_t ln = (lanes >= 1u && lanes <= 4u) ? lanes : (is_cphy ? 3u : 4u);
    csid->write(csid->context, 0x544u, 0u);         /* FRM_DROP_PERIOD(0) */
    /* RDI_CFG0: TIMESTAMP_EN | TIMESTAMP_STB_SEL | DECODE_FORMAT[15:12] | DT[21:16] | VC[26:22] */
    const uint32_t rdi_cfg0 = (1u << 6) | (1u << 8) |
                              (ZIZHAN_CAM_DEC_PAYLOAD << 12) |
                              (ZIZHAN_CAM_DT_RAW10 << 16) |
                              ((uint32_t)(vc & 0x1fu) << 22);
    csid->write(csid->context, 0x500u, rdi_cfg0);
    /* RDI_CFG1: TIMESTAMP_STB_FRAME | BYTE_CNTR | TIMESTAMP | DROP_H/V | CROP_H/V | PIX_STORE | PACKING_MIPI */
    csid->write(csid->context, 0x510u, (1u << 0) | (1u << 2) | (1u << 4) | (0xfu << 5) | (1u << 10) | (1u << 15));
    csid->write(csid->context, 0x54cu, 0u);         /* IRQ_SUBSAMPLE_PERIOD */
    csid->write(csid->context, 0x548u, 1u);         /* IRQ_SUBSAMPLE_PATTERN */
    csid->write(csid->context, 0x504u, 0u);
    csid->write(csid->context, 0x500u, rdi_cfg0 | 0x80000000u);

    uint32_t rx0 = ((uint32_t)(ln - 1u)) | ((uint32_t)lane_assign << 4);
    if (use_tpg) {
        rx0 |= ((uint32_t)(csiphy_id + 1u) << 28) | (1u << 27);
    } else {
        rx0 |= ((uint32_t)(csiphy_id + 1u) << 20);
        if (is_cphy) {
            rx0 |= (1u << 24);                      /* CSI2_RX_CFG0_PHY_TYPE_SEL = 1 (C-PHY) */
        }
    }
    csid->write(csid->context, 0x200u, rx0);        /* CSI2_RX_CFG0 */
    csid->write(csid->context, 0x204u, 1u);         /* ECC correction enable */
    /* RUP + AUP for RDI0, then resume RDI0 at frame boundary */
    csid->write(csid->context, 0x018u, (1u << 4) | (1u << 20));
    csid->write(csid->context, 0x504u, 1u);
}

static inline void zizhan_csid_lite_start_rdi0_ex(const ZizhanCamCcOps *csid, uint8_t csiphy_id,
                                                  uint8_t lanes, uint16_t lane_assign, int use_tpg, int is_cphy) {
    zizhan_csid_lite_start_rdi0_vc(csid, csiphy_id, lanes, lane_assign, use_tpg, is_cphy, 0u);
}

/* Full CSID_0 (0x0acb7000, qcom,csid680_110) RDI0 stream configuration matching Qualcomm
 * cam_ife_csid_common.c + cam_ife_csid_hw_ver2.c + camss-csid-680.c:
 *  - omit CSID-lite CFG0 bits 6/8 and CFG1 bit 10;
 *  - rdi_mode=0 (legacy camss-csid-680.c:234-311):
 *    DECODE_PAYLOAD (0xf) + PACKING_MIPI (BIT 15) + default pass-through CROP/DROP (0xf << 5),
 *    ERR_RECOVERY_CFG0 (+0x514 = 0);
 *  - rdi_mode=1 (CamX official SM8475 CSID_680 RDI RAW10, cam_ife_csid_common.c:244,290 +
 *    cam_ife_csid680.h:666 mipi_pack_supported=1 + cam_ife_csid_hw_ver2.c:3246-3298; silicon-proven viol=0):
 *    DECODE_RAW10 (0x2) + PACKING_MIPI (BIT 15), crop/drop bits 8:5 cleared, ERR_RECOVERY_CFG0 (+0x514 = 0x9)
 *    written after PATH_EN (BIT 31);
 *  - rdi_mode=2 (CamX clean payload bypass, cam_ife_csid_common.c:226-229 + cam_ife_csid680.h:663-664):
 *    DECODE_PAYLOAD (0xf) with PACKING_MIPI cleared (BIT 15 = 0) and crop/drop bits 8:5 cleared,
 *    plus ERR_RECOVERY_CFG0 (+0x514 = 0x9) enabled after PATH_EN;
 *  - keep FORMAT_MEASURE_EN (CFG1 BIT 3) and FORMAT_MEASURE_CFG0/1 (+0x580/+0x584) cleared to 0:
 *    enabling +0x580 measure_pixel_line_en_mask (0x3) with expected_frame (+0x584) = 0 trips fatal
 *    BIT(13) ERROR_PIX_COUNT (fatal_err_mask 0x186004) on Line 0 (rdi0=0x813f90, top1=0x100, bytes=0/0);
 *  - never write +0x540 (aliased in cam_ife_csid680.h:617-618), only zero FRM_DROP_PERIOD (+0x544 = 0);
 *  - assert RUP|AUP (+0x018 = 0x100010) then resume RDI0 (+0x504 = 1, RESUME_AT_FRAME_BOUNDARY). */
static inline void zizhan_csid0_start_rdi0_vc_ex(const ZizhanCamCcOps *csid, uint8_t csiphy_id,
                                                 uint8_t lanes, uint16_t lane_assign, int is_cphy,
                                                 uint8_t vc, int rdi_mode) {
    if (!csid || !csid->read || !csid->write) {
        return;
    }
    const uint8_t ln = (lanes >= 1u && lanes <= 4u) ? lanes : (is_cphy ? 3u : 4u);
    const int is_raw10_dec = (rdi_mode == 1);
    const int is_clean_payload = (rdi_mode == 2);
    const uint32_t dec_fmt = is_raw10_dec ? ZIZHAN_CAM_DEC_RAW10 : ZIZHAN_CAM_DEC_PAYLOAD;
    csid->write(csid->context, 0x544u, 0u);         /* FRM_DROP_PERIOD(0) (camss-csid-680.c:248) */
    const uint32_t rdi_cfg0 = (dec_fmt << 12) |
                              (ZIZHAN_CAM_DT_RAW10 << 16) |
                              ((uint32_t)(vc & 0x1fu) << 22);
    csid->write(csid->context, 0x500u, rdi_cfg0);
    /* RDI_CFG1: TIMESTAMP_STB_FRAME | BYTE_CNTR | TIMESTAMP (BIT 3 FORMAT_MEASURE_EN off) */
    uint32_t rdi_cfg1 = (1u << 0) | (1u << 2) | (1u << 4);
    if (!is_clean_payload) {
        rdi_cfg1 |= (1u << 15);                     /* PACKING_MIPI only for DECODE_RAW10 or legacy camss */
    }
    if (!is_raw10_dec && !is_clean_payload) {
        rdi_cfg1 |= (0xfu << 5);                    /* camss-csid-680.c default pass-through CROP/DROP */
    }
    csid->write(csid->context, 0x510u, rdi_cfg1);
    csid->write(csid->context, 0x580u, 0u);         /* FORMAT_MEASURE_CFG0 = 0 (no pixel/line comparator) */
    csid->write(csid->context, 0x584u, 0u);         /* FORMAT_MEASURE_CFG1 = 0 */
    csid->write(csid->context, 0x54cu, 0u);         /* IRQ_SUBSAMPLE_PERIOD */
    csid->write(csid->context, 0x548u, 1u);         /* IRQ_SUBSAMPLE_PATTERN */
    csid->write(csid->context, 0x504u, 0u);         /* HALT_AT_FRAME_BOUNDARY before PATH_EN */
    csid->write(csid->context, 0x500u, rdi_cfg0 | 0x80000000u);
    csid->write(csid->context, 0x514u, (is_raw10_dec || is_clean_payload) ? 0x9u : 0u); /* ERR_RECOVERY_CFG0 */

    uint32_t rx0 = ((uint32_t)(ln - 1u)) | ((uint32_t)lane_assign << 4) |
                   ((uint32_t)(csiphy_id + 1u) << 20);
    if (is_cphy) {
        rx0 |= (1u << 24);                          /* CSI2_RX_CFG0_PHY_TYPE_SEL = 1 (C-PHY) */
    }
    csid->write(csid->context, 0x200u, rx0);        /* CSI2_RX_CFG0 */
    csid->write(csid->context, 0x204u, (vc > 3u) ? 5u : 1u); /* ECC_EN | optional VC_MODE */
    csid->write(csid->context, 0x018u, (1u << 4) | (1u << 20)); /* RDI0 RUP | AUP before resume */
    csid->write(csid->context, 0x504u, 1u);         /* RESUME_AT_FRAME_BOUNDARY */
}

static inline void zizhan_csid0_start_rdi0_vc(const ZizhanCamCcOps *csid, uint8_t csiphy_id,
                                              uint8_t lanes, uint16_t lane_assign, int is_cphy, uint8_t vc) {
    zizhan_csid0_start_rdi0_vc_ex(csid, csiphy_id, lanes, lane_assign, is_cphy, vc, 0);
}

/* Route internal TPG (e.g. TPG1 tpg_phy_id=1 -> TPG_MUX_SEL=2 | TPG_MUX_EN=BIT(27), camss-csid-gen3.c:122)
 * into full CSID_0 RDI0 (DECODE_RAW10 + PACKING_MIPI + ERR_RECOVERY=0x9) to self-test CSID_0 -> CSID_TOP
 * -> VFE_0 WM24 -> CAMNOC IFE_RDI_WR -> MM1/SH1 -> APPS SMMU -> DRAM independently of IMX766 C-PHY. */
static inline void zizhan_csid0_start_rdi0_tpg(const ZizhanCamCcOps *csid, uint8_t tpg_phy_id,
                                               uint8_t lanes, uint16_t lane_assign) {
    if (!csid || !csid->read || !csid->write) {
        return;
    }
    const uint8_t ln = (lanes >= 1u && lanes <= 4u) ? lanes : 4u;
    csid->write(csid->context, 0x544u, 0u);
    const uint32_t rdi_cfg0 = (ZIZHAN_CAM_DEC_RAW10 << 12) | (ZIZHAN_CAM_DT_RAW10 << 16);
    csid->write(csid->context, 0x500u, rdi_cfg0);
    csid->write(csid->context, 0x510u, (1u << 0) | (1u << 2) | (1u << 4) | (1u << 15));
    csid->write(csid->context, 0x580u, 0u);
    csid->write(csid->context, 0x584u, 0u);
    csid->write(csid->context, 0x54cu, 0u);
    csid->write(csid->context, 0x548u, 1u);
    csid->write(csid->context, 0x504u, 0u);
    csid->write(csid->context, 0x500u, rdi_cfg0 | 0x80000000u);
    csid->write(csid->context, 0x514u, 0x9u);
    const uint32_t rx0 = ((uint32_t)(ln - 1u)) | ((uint32_t)lane_assign << 4) |
                         (((uint32_t)(tpg_phy_id + 1u) & 3u) << 28) | (1u << 27);
    csid->write(csid->context, 0x200u, rx0);
    csid->write(csid->context, 0x204u, 1u);
    csid->write(csid->context, 0x018u, (1u << 4) | (1u << 20));
    csid->write(csid->context, 0x504u, 1u);
}

/* F-05: CSID-680 CSI2 RX diagnostics (cam_ife_csid680.h csi2 reg info / ver2 rx irq table):
 * +0x9c/+0xa0/+0xa4 RX IRQ status/mask/clear, +0x210 CAP_UNMAP_LONG_PKT_HDR_0 (WC[15:0],
 * DT[21:16], VC[26:22]), +0x240 total packets, +0x248 total CRC errors. RX IRQ bits:
 * 0..3 DLn_EOT, 4..7 DLn_SOT, 8 LONG_PKT, 9 SHORT_PKT, 10 CPHY_PKT_HDR, 11 CPHY_EOT_RECEPTION,
 * 12 CPHY_SOT_RECEPTION, 13 CPHY_PH_CRC, 14 WARNING_ECC, 15..18 LANEn_FIFO_OVERFLOW, 19 CRC,
 * 20 ECC, 21 MMAPPED_VC_DT, 22 UNMAPPED_VC_DT, 23 STREAM_UNDERFLOW, 24 UNBOUNDED_FRAME. */
enum {
    ZIZHAN_CSID_RX_IRQ_STATUS      = 0x9cu,
    ZIZHAN_CSID_RX_IRQ_MASK        = 0xa0u,
    ZIZHAN_CSID_RX_IRQ_CLEAR       = 0xa4u,
    ZIZHAN_CSID_RX_UNMAP_HDR0      = 0x210u,
    ZIZHAN_CSID_RX_TOTAL_PKTS      = 0x240u,
    ZIZHAN_CSID_RX_TOTAL_CRC_ERR   = 0x248u,
    ZIZHAN_CSID_RX_IRQ_ALL         = 0x01ffffffu,
    ZIZHAN_CSID_RX_PHY_ERR_MASK    = 0x001ff800u, /* bits 11..20 */
    ZIZHAN_CSID_RX_UNMAPPED        = 1u << 22
};

typedef struct {
    uint8_t sot_lanes;      /* DL0..3 SOT seen */
    uint8_t eot_lanes;      /* DL0..3 EOT seen */
    uint8_t phy_error;      /* any C-PHY header/CRC/ECC/FIFO error */
    uint8_t unmapped;       /* a long packet matched no enabled path */
    uint8_t mmapped;        /* a long packet matched more than one path */
    uint8_t underflow;
    uint8_t unbounded;
    uint8_t unmapped_vc;
    uint8_t unmapped_dt;
    uint16_t unmapped_wc;
} ZizhanCsidRxDiag;

static inline void zizhan_csid_rx_decode(uint32_t rx_irq, uint32_t unmap_hdr0, ZizhanCsidRxDiag *d) {
    if (!d) {
        return;
    }
    memset(d, 0, sizeof(*d));
    d->eot_lanes = (uint8_t)(rx_irq & 0xfu);
    d->sot_lanes = (uint8_t)((rx_irq >> 4) & 0xfu);
    d->phy_error = (rx_irq & ZIZHAN_CSID_RX_PHY_ERR_MASK) ? 1u : 0u;
    d->mmapped = (rx_irq >> 21) & 1u;
    d->unmapped = (rx_irq >> 22) & 1u;
    d->underflow = (rx_irq >> 23) & 1u;
    d->unbounded = (rx_irq >> 24) & 1u;
    if (d->unmapped) {
        d->unmapped_wc = (uint16_t)(unmap_hdr0 & 0xffffu);
        d->unmapped_dt = (uint8_t)((unmap_hdr0 >> 16) & 0x3fu);
        d->unmapped_vc = (uint8_t)((unmap_hdr0 >> 22) & 0x1fu);
    }
}

/* Return 1 and the virtual channel to program when the link is clean on every expected lane and the
 * hardware-captured unmapped packet is exactly the expected image line (RAW10 DT, one full packed
 * line of word count) on a different VC. Embedded data (DT 0x12), PDAF (DT 0x30) or short
 * lines never trigger a remap: they are expected side streams, not the image. */
static inline int zizhan_csid_rx_image_vc(const ZizhanCsidRxDiag *d, uint8_t lanes, uint8_t cur_vc,
                                          uint16_t line_bytes, uint8_t *out_vc) {
    if (!d || !out_vc || lanes < 1u || lanes > 4u) {
        return 0;
    }
    const uint8_t want = (uint8_t)((1u << lanes) - 1u);
    if ((d->sot_lanes & want) != want || (d->eot_lanes & want) != want || d->phy_error) {
        return 0;
    }
    if (!d->unmapped || d->unmapped_dt != ZIZHAN_CAM_DT_RAW10 || d->unmapped_wc != line_bytes) {
        return 0;
    }
    if (d->unmapped_vc == cur_vc) {
        return 0;
    }
    *out_vc = d->unmapped_vc;
    return 1;
}

/* F-05 / IMX766: CSID-lite 680 debug capture and RDI0 path registers. Offsets and shifts are from
 * Qualcomm cam_ife_csid_lite680.h (csi2_reg_info / rdi_0_reg_info / path irq table):
 * CAPTURE_CTRL 0x208: LONG_EN bit0, SHORT_EN bit1, CPHY_EN bit2, LONG_DT[9:4], LONG_VC[14:10],
 * CPHY_DT[25:20], CPHY_VC[30:26]; CAPTURED_LONG_PKT_0 0x220 holds WC[15:0] DT[21:16] VC[26:22] of
 * the first long packet that matched the capture filter. RDI0 IRQ 0xec/0xf0; path IRQ bits:
 * 2 FIFO_OVERFLOW, 3 CAMIF_EOF, 4 CAMIF_SOF, 9 INFO_INPUT_EOF, 12 INFO_INPUT_SOF,
 * 19 OVERFLOW_RECOVERY, 23 RUP_DONE, 26 HEIGHT_VIOLATION, 27 WIDTH_VIOLATION, 29 CCIF_VIOLATION.
 * RDI0 DEBUG_BYTE_CNTR_PING/PONG 0x520/0x524 count bytes RDI0 accepted (RDI_CFG1 bit 2). */
enum {
    ZIZHAN_CSID_RX_CAPTURE_CTRL    = 0x208u,
    ZIZHAN_CSID_RX_UNMAP_HDR1      = 0x214u,
    ZIZHAN_CSID_RX_CAP_LONG0       = 0x220u,
    ZIZHAN_CSID_RX_CAP_CPHY_HDR    = 0x22cu,
    ZIZHAN_CSID_TOP_IRQ_STATUS     = 0x7cu,
    ZIZHAN_CSID_BUF_DONE_STATUS    = 0x8cu,
    ZIZHAN_CSID_RDI0_IRQ_STATUS    = 0xecu,
    ZIZHAN_CSID_RDI0_IRQ_MASK      = 0xf0u,
    ZIZHAN_CSID_RDI0_BYTES_PING    = 0x520u,
    ZIZHAN_CSID_RDI0_BYTES_PONG    = 0x524u,
    ZIZHAN_CSID_RDI_FIFO_OVERFLOW  = 1u << 2,
    ZIZHAN_CSID_RDI_INPUT_EOF      = 1u << 9,
    ZIZHAN_CSID_RDI_INPUT_SOF      = 1u << 12,
    ZIZHAN_CSID_RDI_OVF_RECOVERY   = 1u << 19,
    ZIZHAN_CSID_RDI_RUP_DONE       = 1u << 23,
    ZIZHAN_CSID_RDI_HEIGHT_VIOL    = 1u << 26,
    ZIZHAN_CSID_RDI_WIDTH_VIOL     = 1u << 27,
    ZIZHAN_CSID_RDI_CCIF_VIOL      = 1u << 29,
    ZIZHAN_CSID_RDI_DIAG_MASK      = (1u << 2) | (1u << 3) | (1u << 4) | (1u << 9) | (1u << 12) |
                                     (1u << 19) | (1u << 23) | (1u << 26) | (1u << 27) | (1u << 29)
};

static inline uint32_t zizhan_csid_rx_capture_ctrl(uint8_t vc, uint8_t dt, int is_cphy) {
    uint32_t v = 1u | ((uint32_t)(dt & 0x3fu) << 4) | ((uint32_t)(vc & 0x1fu) << 10);
    if (is_cphy) {
        v |= (1u << 2) | ((uint32_t)(dt & 0x3fu) << 20) | ((uint32_t)(vc & 0x1fu) << 26);
    }
    return v;
}

/* Arm the read-only diagnostics after zizhan_csid_lite_start_rdi0_vc(): capture the first expected
 * image line header, latch RDI0 path status bits (polled only, the CSID IRQ is not routed) and clear
 * stale RX status so the snapshot describes this attempt only. */
static inline void zizhan_csid_lite_arm_diag(const ZizhanCamCcOps *csid, uint8_t vc, int is_cphy) {
    if (!csid || !csid->write) {
        return;
    }
    csid->write(csid->context, ZIZHAN_CSID_RX_CAPTURE_CTRL,
                zizhan_csid_rx_capture_ctrl(vc, ZIZHAN_CAM_DT_RAW10, is_cphy));
    csid->write(csid->context, ZIZHAN_CSID_RDI0_IRQ_MASK, ZIZHAN_CSID_RDI_DIAG_MASK);
    csid->write(csid->context, ZIZHAN_CSID_RX_IRQ_CLEAR, ZIZHAN_CSID_RX_IRQ_ALL);
    csid->write(csid->context, 0xf4u, 0xffffffffu); /* RDI0 IRQ clear */
    csid->write(csid->context, 0x14u, 1u);          /* IRQ_CMD_CLEAR */
}

typedef struct {
    uint32_t rx_irq, unmap_hdr0, unmap_hdr1, cap_long0, cap_cphy, total_pkts, crc_err;
    uint32_t top_irq, buf_done, rdi_irq, bytes_ping, bytes_pong;
} ZizhanCsidSnapshot;

static inline void zizhan_csid_lite_snapshot(const ZizhanCamCcOps *csid, ZizhanCsidSnapshot *s) {
    if (!s) {
        return;
    }
    memset(s, 0, sizeof(*s));
    if (!csid || !csid->read) {
        return;
    }
    s->rx_irq = csid->read(csid->context, ZIZHAN_CSID_RX_IRQ_STATUS);
    s->unmap_hdr0 = csid->read(csid->context, ZIZHAN_CSID_RX_UNMAP_HDR0);
    s->unmap_hdr1 = csid->read(csid->context, ZIZHAN_CSID_RX_UNMAP_HDR1);
    s->cap_long0 = csid->read(csid->context, ZIZHAN_CSID_RX_CAP_LONG0);
    s->cap_cphy = csid->read(csid->context, ZIZHAN_CSID_RX_CAP_CPHY_HDR);
    s->total_pkts = csid->read(csid->context, ZIZHAN_CSID_RX_TOTAL_PKTS);
    s->crc_err = csid->read(csid->context, ZIZHAN_CSID_RX_TOTAL_CRC_ERR);
    s->top_irq = csid->read(csid->context, ZIZHAN_CSID_TOP_IRQ_STATUS);
    s->buf_done = csid->read(csid->context, ZIZHAN_CSID_BUF_DONE_STATUS);
    s->rdi_irq = csid->read(csid->context, ZIZHAN_CSID_RDI0_IRQ_STATUS);
    s->bytes_ping = csid->read(csid->context, ZIZHAN_CSID_RDI0_BYTES_PING);
    s->bytes_pong = csid->read(csid->context, ZIZHAN_CSID_RDI0_BYTES_PONG);
}

/* Failure class of one stream attempt that produced no buf_done. The order is the data path:
 * PHY link -> packet header routing (VC/DT) -> image line geometry -> RDI0 -> VFE write master. */
typedef enum {
    ZIZHAN_CSID_FAIL_NONE = 0,       /* buf_done seen */
    ZIZHAN_CSID_FAIL_NO_LINK,        /* an expected lane never saw SOT/EOT */
    ZIZHAN_CSID_FAIL_PHY_ERROR,      /* CRC/ECC/C-PHY header/FIFO errors on the link */
    ZIZHAN_CSID_FAIL_VC_REMAP,       /* no image line on the programmed VC, RAW10 image on another */
    ZIZHAN_CSID_FAIL_NO_IMAGE_DT,    /* packets arrive but none is RAW10 on the programmed VC */
    ZIZHAN_CSID_FAIL_LINE_WIDTH,     /* RAW10 lines arrive with a word count other than the WM stride */
    ZIZHAN_CSID_FAIL_RDI_OVERFLOW,   /* RDI0 FIFO overflow / back pressure / CCIF timing violation */
    ZIZHAN_CSID_FAIL_FRAME_GEOMETRY, /* RDI0 height/width violation against the programmed frame */
    ZIZHAN_CSID_FAIL_WRITE_MASTER    /* RDI0 accepted the frame, VFE-lite write master never finished */
} ZizhanCsidFail;

static inline const char *zizhan_csid_fail_name(ZizhanCsidFail f) {
    switch (f) {
    case ZIZHAN_CSID_FAIL_NONE: return "none";
    case ZIZHAN_CSID_FAIL_NO_LINK: return "no-link";
    case ZIZHAN_CSID_FAIL_PHY_ERROR: return "phy-error";
    case ZIZHAN_CSID_FAIL_VC_REMAP: return "vc-remap";
    case ZIZHAN_CSID_FAIL_NO_IMAGE_DT: return "no-image-dt";
    case ZIZHAN_CSID_FAIL_LINE_WIDTH: return "line-width";
    case ZIZHAN_CSID_FAIL_RDI_OVERFLOW: return "rdi-overflow";
    case ZIZHAN_CSID_FAIL_FRAME_GEOMETRY: return "frame-geometry";
    case ZIZHAN_CSID_FAIL_WRITE_MASTER: return "write-master";
    }
    return "unknown";
}

/* Classify a snapshot. *remap_vc is written only for ZIZHAN_CSID_FAIL_VC_REMAP, i.e. when the
 * capture filter for (cur_vc, RAW10) saw nothing, RDI0 saw no input SOF and the hardware-captured
 * unmapped header is a full RAW10 image line on another VC. Side streams (embedded 0x12, PDAF 0x30)
 * on other VCs alone never cause a remap. */
static inline ZizhanCsidFail zizhan_csid_classify(const ZizhanCsidSnapshot *s, uint8_t lanes, uint8_t cur_vc,
                                                  uint16_t line_bytes, uint8_t *remap_vc) {
    if (!s || lanes < 1u || lanes > 4u) {
        return ZIZHAN_CSID_FAIL_NO_LINK;
    }
    if (s->buf_done & (0x6u | (1u << 14))) {
        return ZIZHAN_CSID_FAIL_NONE;
    }
    ZizhanCsidRxDiag d;
    zizhan_csid_rx_decode(s->rx_irq, s->unmap_hdr0, &d);
    const uint8_t want = (uint8_t)((1u << lanes) - 1u);
    if ((d.sot_lanes & want) != want || (d.eot_lanes & want) != want) {
        return ZIZHAN_CSID_FAIL_NO_LINK;
    }
    if (d.phy_error || s->crc_err != 0u) {
        return ZIZHAN_CSID_FAIL_PHY_ERROR;
    }
    const uint16_t cap_wc = (uint16_t)(s->cap_long0 & 0xffffu);
    const uint8_t cap_dt = (uint8_t)((s->cap_long0 >> 16) & 0x3fu);
    const uint8_t cap_vc = (uint8_t)((s->cap_long0 >> 22) & 0x1fu);
    const int image_seen = (cap_wc != 0u && cap_dt == ZIZHAN_CAM_DT_RAW10 && cap_vc == (uint8_t)(cur_vc & 0x1fu));
    const int rdi_input = (s->rdi_irq & (ZIZHAN_CSID_RDI_INPUT_SOF | ZIZHAN_CSID_RDI_INPUT_EOF)) != 0u ||
                          s->bytes_ping != 0u || s->bytes_pong != 0u;
    if (!image_seen && !rdi_input) {
        uint8_t vc = 0;
        if (zizhan_csid_rx_image_vc(&d, lanes, cur_vc, line_bytes, &vc)) {
            if (remap_vc) {
                *remap_vc = vc;
            }
            return ZIZHAN_CSID_FAIL_VC_REMAP;
        }
        return ZIZHAN_CSID_FAIL_NO_IMAGE_DT;
    }
    if (image_seen && cap_wc != line_bytes) {
        return ZIZHAN_CSID_FAIL_LINE_WIDTH;
    }
    if (s->rdi_irq & (ZIZHAN_CSID_RDI_FIFO_OVERFLOW | ZIZHAN_CSID_RDI_OVF_RECOVERY | ZIZHAN_CSID_RDI_CCIF_VIOL)) {
        return ZIZHAN_CSID_FAIL_RDI_OVERFLOW;
    }
    if (s->rdi_irq & (ZIZHAN_CSID_RDI_HEIGHT_VIOL | ZIZHAN_CSID_RDI_WIDTH_VIOL)) {
        return ZIZHAN_CSID_FAIL_FRAME_GEOMETRY;
    }
    return ZIZHAN_CSID_FAIL_WRITE_MASTER;
}

static inline void zizhan_csid_lite_start_rdi0(const ZizhanCamCcOps *csid, uint8_t csiphy_id,
                                               uint8_t lanes, uint16_t lane_assign, int use_tpg) {
    zizhan_csid_lite_start_rdi0_ex(csid, csiphy_id, lanes, lane_assign, use_tpg, 0);
}

static inline void zizhan_csid_lite_stop_rdi0(const ZizhanCamCcOps *csid) {
    if (!csid || !csid->read || !csid->write) return;
    csid->write(csid->context, 0x504u, 0u);
    csid->write(csid->context, 0x500u, csid->read(csid->context, 0x500u) & ~0x80000000u);
}

/* VFE-lite0 (0xacc7000, camss-vfe-680.c / gen3) RDI0 write master (WM 0 at +0x400).
 * addr_shifted=0: 32-bit direct address (camss-vfe-680.c).
 * addr_shifted=1: 36-bit >>8 address & MODE_MIPI_RAW bit 16 (camss-vfe-gen3.c). */
static inline void zizhan_vfe_lite_wm0_start(const ZizhanCamCcOps *vfe, uint32_t dst_iova,
                                             uint16_t height, uint16_t stride, int addr_shifted) {
    if (!vfe || !vfe->write) return;
    const uint32_t frame_bytes = (uint32_t)stride * (uint32_t)height;
    vfe->write(vfe->context, 0x208u, 0x07ffffffu);  /* VFE_BUS_WM_CGC_OVERRIDE */
    vfe->write(vfe->context, 0x2dcu, 0u);           /* TEST_BUS_CTRL */
    vfe->write(vfe->context, 0x024u, 0u);           /* TOP_IRQ0_MASK */
    vfe->write(vfe->context, 0x028u, 0u);           /* TOP_IRQ1_MASK */
    vfe->write(vfe->context, 0x218u, 0xffffffffu);  /* BUS_IRQ0_MASK (polled status) */
    vfe->write(vfe->context, 0x220u, 0xffffffffu);  /* BUS_IRQ0_CLEAR */
    vfe->write(vfe->context, 0x230u, 1u);           /* BUS_IRQ_GLOBAL_CLEAR */

    if (addr_shifted) {
        vfe->write(vfe->context, 0x404u, dst_iova >> 8);
        vfe->write(vfe->context, 0x408u, frame_bytes >> 8);
        vfe->write(vfe->context, 0x40cu, 0x0000ffffu);
        vfe->write(vfe->context, 0x410u, 0u);
        vfe->write(vfe->context, 0x414u, 0x0000ffffu);
    } else {
        vfe->write(vfe->context, 0x404u, dst_iova);
        vfe->write(vfe->context, 0x408u, frame_bytes);
        vfe->write(vfe->context, 0x40cu, ((uint32_t)height << 16) | ((uint32_t)stride >> 4));
        vfe->write(vfe->context, 0x410u, 0u);
        vfe->write(vfe->context, 0x414u, stride);
    }
    vfe->write(vfe->context, 0x418u, 0u);           /* PACKER_CFG */
    vfe->write(vfe->context, 0x460u, 1u);           /* MMU_PREFETCH_CFG_EN */
    vfe->write(vfe->context, 0x464u, 0xffffffffu);  /* MMU_PREFETCH_MAX_OFFSET */
    vfe->write(vfe->context, 0x438u, 0u);           /* FRAMEDROP_PERIOD */
    vfe->write(vfe->context, 0x43cu, 1u);           /* FRAMEDROP_PATTERN */
    vfe->write(vfe->context, 0x430u, 0u);           /* IRQ_SUBSAMPLE_PERIOD */
    vfe->write(vfe->context, 0x434u, 1u);           /* IRQ_SUBSAMPLE_PATTERN */
    vfe->write(vfe->context, 0x400u, addr_shifted ? ((1u << 16) | 1u) : 1u);
}

static inline void zizhan_vfe_lite_wm0_stop(const ZizhanCamCcOps *vfe) {
    if (!vfe || !vfe->write) return;
    vfe->write(vfe->context, 0x400u, 0u);
}

/* Full VFE_0 / IFE_0 (0x0ac62000, Titan 680 v1.1 qcom,vfe680_110) RDI0 write master (WM24 at +0x2600,
 * BUS_WR common base +0x0c00, COMP_GRP_14 = BIT(14) at +0x0c28, .line_based = 1, zero UBWC).
 * wm_mode:
 *   0 = canonical 2D line-based 16-byte word mode (CFG0=(h<<16)|(stride>>4), CFG=1, 32-bit direct addr;
 *       cam_vfe680.h WM24 .line_based=1 + cam_vfe_bus_ver3.c:883 + camss-vfe-680.c:44)
 *   5 = same WM24 2D line-based 16-byte word mode paired with CSID_0 DECODE_RAW10 (0x2) + PACKING_MIPI
 *   1..4 = legacy diagnostic modes retained for unit tests (note: frame-based bit 16 trips constraint BIT(16)
 *          on line_based WM24, and byte-width in CFG0 trips IMAGE_SIZE_VIOLATION).
 * Pre-queues up to 2 initial buffers (dst_iova0, dst_iova1) into WM24's 2-deep hardware FIFO
 * (CAMSS_INIT_BUF_COUNT = 2, camss-vfe.c:548-556) so Frame 1 SOF never trips FIFO-underrun CCIF_VIOLATION,
 * and arms DEBUG_STATUS_CFG (+0x2680 = 0x0b00) to latch the 29-bit constraint_error_list at +0x2688. */
static inline void zizhan_vfe0_wm24_start_dual(const ZizhanCamCcOps *vfe, uint32_t dst_iova0,
                                               uint32_t dst_iova1, uint16_t height, uint16_t stride,
                                               int wm_mode) {
    if (!vfe || !vfe->write) { return; }
    const uint32_t frame_bytes = (uint32_t)stride * (uint32_t)height;
    /* Ungate all 28 VFE_680 BUS_WR clients (+0x0c08 = 0xffffffff -> latches 0x0fffffff for WM0..WM27,
     * CAM_VFE_BUS_VER3_680_MAX_CLIENTS = 28 in cam_vfe680.h:14).
     * Never write undocumented VFE_0 TOP +0x0018/+0x001c/+0x0020 (untouched by cam_vfe_top_ver4.c & camss). */
    vfe->write(vfe->context, 0x0c08u, 0xffffffffu); /* BUS_WM_CGC_OVERRIDE (all 28 VFE_680 WMs) */
    vfe->write(vfe->context, 0x0cdcu, 0u);          /* BUS_WR TEST_BUS_CTRL */
    vfe->write(vfe->context, 0x0034u, 0u);          /* TOP_IRQ0_MASK (polled) */
    vfe->write(vfe->context, 0x0038u, 0u);          /* TOP_IRQ1_MASK (polled) */
    vfe->write(vfe->context, 0x003cu, 0xffffffffu); /* TOP_IRQ0_CLEAR */
    vfe->write(vfe->context, 0x0040u, 0xffffffffu); /* TOP_IRQ1_CLEAR */
    vfe->write(vfe->context, 0x0030u, 1u);          /* TOP_IRQ_GLOBAL_CLEAR */
    vfe->write(vfe->context, 0x0c60u, 0xffffffffu); /* BUS_OVERFLOW_STATUS_CLEAR */
    vfe->write(vfe->context, 0x0c18u, 0xffffffffu); /* BUS_IRQ0_MASK (polled status) */
    vfe->write(vfe->context, 0x0c1cu, 0xffffffffu); /* BUS_IRQ1_MASK */
    vfe->write(vfe->context, 0x0c20u, 0xffffffffu); /* BUS_IRQ0_CLEAR */
    vfe->write(vfe->context, 0x0c24u, 0xffffffffu); /* BUS_IRQ1_CLEAR */
    vfe->write(vfe->context, 0x0c30u, 1u);          /* BUS_IRQ_GLOBAL_CLEAR */

    uint32_t cfg0 = ((uint32_t)height << 16) | ((uint32_t)stride >> 4);
    uint32_t cfg2 = (uint32_t)stride;
    uint32_t addr_val0 = dst_iova0;
    uint32_t addr_val1 = dst_iova1;
    uint32_t incr_val = frame_bytes;
    uint32_t cfg_en = 1u;
    if (wm_mode == 1) {
        cfg0 = 0x0000ffffu;                         /* WM_IMAGE_CFG_0_DEFAULT_WIDTH (1D MIPI RAW) */
        cfg_en = (1u << 16) | 1u;                   /* MODE_MIPI_RAW | EN */
    } else if (wm_mode == 2) {
        cfg0 = ((uint32_t)height << 16) | (uint32_t)stride;
        cfg_en = 1u;
    } else if (wm_mode == 3) {
        addr_val0 = dst_iova0 >> 8;
        addr_val1 = dst_iova1 >> 8;
        incr_val = frame_bytes >> 8;
        cfg0 = 0x0000ffffu;
        cfg2 = 0x0000ffffu;
        cfg_en = (1u << 16) | 1u;
    } else if (wm_mode == 4) {
        cfg0 = ((uint32_t)height << 16) | (uint32_t)stride;
        cfg2 = 0u;
        cfg_en = (1u << 16) | 1u;
    }
    const int disable_prefetch = (wm_mode == 6 || wm_mode == 7);
    const uint32_t prefetch_max = (!disable_prefetch && frame_bytes > 0u) ? (frame_bytes - 1u) : 0u;
    vfe->write(vfe->context, 0x2680u, 0x00000b00u); /* DEBUG_STATUS_CFG = 11<<8 -> +0x2688 constraint mask */
    vfe->write(vfe->context, 0x260cu, cfg0);        /* VFE_BUS_IMAGE_CFG0 */
    vfe->write(vfe->context, 0x2610u, 0u);          /* VFE_BUS_IMAGE_CFG1 */
    vfe->write(vfe->context, 0x2614u, cfg2);        /* VFE_BUS_IMAGE_CFG2 */
    vfe->write(vfe->context, 0x2618u, 0u);          /* PACKER_CFG: raw MIPI pass-through */
    vfe->write(vfe->context, 0x261cu, 0u);          /* BW_LIMITER: disabled (cam_vfe_bus_ver3.c:4122) */
    vfe->write(vfe->context, 0x2628u, 0u);          /* FRAME_HEADER_CFG: disabled */
    vfe->write(vfe->context, 0x2608u, incr_val);    /* VFE_BUS_FRAME_INCR */
    vfe->write(vfe->context, 0x2660u, disable_prefetch ? 0u : 1u); /* MMU_PREFETCH_CFG (cam_vfe_bus_ver3.c:1464) */
    vfe->write(vfe->context, 0x2664u, prefetch_max); /* MMU_PREFETCH_MAX_OFFSET bounded inside mapped buffer */
    vfe->write(vfe->context, 0x2668u, 0u);          /* SYSTEM_CACHE_CFG: no LLC slice required */
    vfe->write(vfe->context, 0x263cu, 1u);          /* FRAMEDROP_PATTERN */
    vfe->write(vfe->context, 0x2638u, 0u);          /* FRAMEDROP_PERIOD */
    vfe->write(vfe->context, 0x2634u, 1u);          /* IRQ_SUBSAMPLE_PATTERN */
    vfe->write(vfe->context, 0x2630u, 0u);          /* IRQ_SUBSAMPLE_PERIOD */
    vfe->write(vfe->context, 0x2600u, cfg_en);      /* Enable WM24 BEFORE queuing IMAGE_ADDR */
    vfe->write(vfe->context, 0x2604u, addr_val0);   /* Push buffer #0 into WM24 FIFO */
    if (dst_iova1 != 0u) {
        vfe->write(vfe->context, 0x2604u, addr_val1); /* Push buffer #1 (CAMSS_INIT_BUF_COUNT=2) */
    }
}

static inline void zizhan_vfe0_wm24_start(const ZizhanCamCcOps *vfe, uint32_t dst_iova,
                                          uint16_t height, uint16_t stride, int wm_mode) {
    zizhan_vfe0_wm24_start_dual(vfe, dst_iova, 0u, height, stride, wm_mode);
}

static inline void zizhan_vfe0_wm24_stop(const ZizhanCamCcOps *vfe) {
    if (!vfe || !vfe->write) { return; }
    vfe->write(vfe->context, 0x2600u, 0u);
}

/* Mainline drivers/media/i2c/ov13b10.c 19.2 MHz MCLK -> 1120 Mbps/lane 4-lane 1364x768 RAW10 (SGRBG10). */
static const ZizhanCciReg8 kZizhanOv13b10Init1120[] = {
    {0x0103, 0x01}, {0x0303, 0x04}, {0x0305, 0xaf}, {0x0321, 0x00}, {0x0323, 0x04},
    {0x0324, 0x01}, {0x0325, 0xa4}, {0x0326, 0x81}, {0x0327, 0x04}, {0x3012, 0x07},
    {0x3013, 0x32}, {0x3107, 0x23}, {0x3501, 0x0c}, {0x3502, 0x10}, {0x3504, 0x08},
    {0x3508, 0x07}, {0x3509, 0xc0}, {0x3600, 0x16}, {0x3601, 0x54}, {0x3612, 0x4e},
    {0x3620, 0x00}, {0x3621, 0x68}, {0x3622, 0x66}, {0x3623, 0x03}, {0x3662, 0x92},
    {0x3666, 0xbb}, {0x3667, 0x44}, {0x366e, 0xff}, {0x366f, 0xf3}, {0x3675, 0x44},
    {0x3676, 0x00}, {0x367f, 0xe9}, {0x3681, 0x32}, {0x3682, 0x1f}, {0x3683, 0x0b},
    {0x3684, 0x0b}, {0x3704, 0x0f}, {0x3706, 0x40}, {0x3708, 0x3b}, {0x3709, 0x72},
    {0x370b, 0xa2}, {0x3714, 0x24}, {0x371a, 0x3e}, {0x3725, 0x42}, {0x3739, 0x12},
    {0x3767, 0x00}, {0x377a, 0x0d}, {0x3789, 0x18}, {0x3790, 0x40}, {0x3791, 0xa2},
    {0x37c2, 0x04}, {0x37c3, 0xf1}, {0x37d9, 0x0c}, {0x37da, 0x02}, {0x37dc, 0x02},
    {0x37e1, 0x04}, {0x37e2, 0x0a}, {0x3800, 0x00}, {0x3801, 0x00}, {0x3802, 0x00},
    {0x3803, 0x08}, {0x3804, 0x10}, {0x3805, 0x8f}, {0x3806, 0x0c}, {0x3807, 0x47},
    {0x3808, 0x10}, {0x3809, 0x70}, {0x380a, 0x0c}, {0x380b, 0x30}, {0x380c, 0x04},
    {0x380d, 0x98}, {0x380e, 0x0c}, {0x380f, 0x7c}, {0x3811, 0x0f}, {0x3813, 0x09},
    {0x3814, 0x01}, {0x3815, 0x01}, {0x3816, 0x01}, {0x3817, 0x01}, {0x381f, 0x08},
    {0x3820, 0x88}, {0x3821, 0x00}, {0x3822, 0x14}, {0x382e, 0xe6}, {0x3c80, 0x00},
    {0x3c87, 0x01}, {0x3c8c, 0x19}, {0x3c8d, 0x1c}, {0x3ca0, 0x00}, {0x3ca1, 0x00},
    {0x3ca2, 0x00}, {0x3ca3, 0x00}, {0x3ca4, 0x50}, {0x3ca5, 0x11}, {0x3ca6, 0x01},
    {0x3ca7, 0x00}, {0x3ca8, 0x00}, {0x4008, 0x02}, {0x4009, 0x0f}, {0x400a, 0x01},
    {0x400b, 0x19}, {0x4011, 0x21}, {0x4017, 0x08}, {0x4019, 0x04}, {0x401a, 0x58},
    {0x4032, 0x1e}, {0x4050, 0x02}, {0x4051, 0x09}, {0x405e, 0x00}, {0x4066, 0x02},
    {0x4501, 0x00}, {0x4502, 0x10}, {0x4505, 0x00}, {0x4800, 0x64}, {0x481b, 0x3e},
    {0x481f, 0x30}, {0x4825, 0x34}, {0x4837, 0x0e}, {0x484b, 0x01}, {0x4883, 0x02},
    {0x5000, 0xff}, {0x5001, 0x0f}, {0x5045, 0x20}, {0x5046, 0x20}, {0x5047, 0xa4},
    {0x5048, 0x20}, {0x5049, 0xa4}
};

static const ZizhanCciReg8 kZizhanOv13b10Mode1364x768[] = {
    {0x0305, 0xaf}, {0x3011, 0x7c}, {0x3501, 0x03}, {0x3502, 0x00}, {0x3662, 0x88},
    {0x3714, 0x28}, {0x3739, 0x10}, {0x37c2, 0x14}, {0x37d9, 0x06}, {0x37e2, 0x0c},
    {0x37e4, 0x00}, {0x3800, 0x02}, {0x3801, 0xe4}, {0x3802, 0x03}, {0x3803, 0x48},
    {0x3804, 0x0d}, {0x3805, 0xab}, {0x3806, 0x09}, {0x3807, 0x60}, {0x3808, 0x05},
    {0x3809, 0x54}, {0x380a, 0x03}, {0x380b, 0x00}, {0x380c, 0x04}, {0x380d, 0x8e},
    {0x380e, 0x06}, {0x380f, 0x3e}, /* VTS=0x063e (~60fps -> ~15ms exposure budget for indoor light!) */
    {0x3501, 0x05}, {0x3502, 0x80}, /* coarse integration = 0x580 lines + 4x analog gain (0x3508=0x02, 0x3509=0x00) */
    {0x3508, 0x02}, {0x3509, 0x00},
    {0x3811, 0x07}, {0x3813, 0x07}, {0x3814, 0x03}, {0x3816, 0x03}, {0x3820, 0x8b},
    {0x3c8c, 0x18}, {0x4008, 0x00}, {0x4009, 0x05}, {0x4050, 0x00}, {0x4051, 0x05},
    {0x4501, 0x08}, {0x4505, 0x04}, {0x5000, 0xfd}, {0x5001, 0x0d}
};

/* Unpack 4 MIPI CSI-2 RAW10 pixels from 5 packed bytes. */
static inline void zizhan_raw10_unpack4(const uint8_t b[5], uint16_t p[4]) {
    p[0] = (uint16_t)(((uint32_t)b[0] << 2) | (((uint32_t)b[4] >> 0) & 3u));
    p[1] = (uint16_t)(((uint32_t)b[1] << 2) | (((uint32_t)b[4] >> 2) & 3u));
    p[2] = (uint16_t)(((uint32_t)b[2] << 2) | (((uint32_t)b[4] >> 4) & 3u));
    p[3] = (uint16_t)(((uint32_t)b[3] << 2) | (((uint32_t)b[4] >> 6) & 3u));
}

typedef struct {
    uint16_t min10;
    uint16_t max10;
    uint16_t mean10;
    uint16_t mean_gr;
    uint16_t mean_r;
    uint16_t mean_b;
    uint16_t mean_gb;
    uint32_t total_pixels;
    uint32_t nonzero_pixels;
    uint32_t saturated_pixels;
    uint32_t fnv1a32;
} ZizhanRaw10Stats;

static inline void zizhan_raw10_analyze(const uint8_t *buf, uint16_t width, uint16_t height,
                                        uint16_t stride, ZizhanRaw10Stats *out) {
    if (!out) return;
    memset(out, 0, sizeof(*out));
    if (!buf || !width || !height || stride < (uint32_t)(width * 10u / 8u)) return;
    uint16_t mn = 1023u, mx = 0u;
    uint64_t sum = 0, sum_c[4] = {0, 0, 0, 0};
    uint32_t cnt_c[4] = {0, 0, 0, 0}, nz = 0, sat = 0;
    uint32_t h = 2166136261u;
    const uint16_t groups = width / 4u;
    for (uint16_t y = 0; y < height; ++y) {
        const uint8_t *row = buf + (size_t)y * stride;
        const unsigned y_odd = y & 1u;
        for (uint16_t g = 0; g < groups; ++g) {
            const uint8_t *b = row + (size_t)g * 5u;
            for (unsigned k = 0; k < 5u; ++k) h = (h ^ b[k]) * 16777619u;
            uint16_t p[4];
            zizhan_raw10_unpack4(b, p);
            for (unsigned k = 0; k < 4u; ++k) {
                const uint16_t v = p[k];
                if (v < mn) mn = v;
                if (v > mx) mx = v;
                if (v > 0u) ++nz;
                if (v >= 1020u) ++sat;
                sum += v;
                /* SGRBG10: even row = GR, R; odd row = B, GB */
                const unsigned ch = (y_odd << 1) | (k & 1u);
                sum_c[ch] += v;
                ++cnt_c[ch];
            }
        }
    }
    const uint32_t total = (uint32_t)groups * 4u * (uint32_t)height;
    out->min10 = total ? mn : 0u;
    out->max10 = mx;
    out->mean10 = total ? (uint16_t)(sum / total) : 0u;
    out->mean_gr = cnt_c[0] ? (uint16_t)(sum_c[0] / cnt_c[0]) : 0u;
    out->mean_r  = cnt_c[1] ? (uint16_t)(sum_c[1] / cnt_c[1]) : 0u;
    out->mean_b  = cnt_c[2] ? (uint16_t)(sum_c[2] / cnt_c[2]) : 0u;
    out->mean_gb = cnt_c[3] ? (uint16_t)(sum_c[3] / cnt_c[3]) : 0u;
    out->total_pixels = total;
    out->nonzero_pixels = nz;
    out->saturated_pixels = sat;
    out->fnv1a32 = h;
}

/* Downsample SGRBG10 RAW10 frame into 8-bit RGB24 thumbnail (out_w x out_h, each cell averages 2x2 Bayer quad). */
static inline void zizhan_raw10_downsample_rgb(const uint8_t *buf, uint16_t width, uint16_t height,
                                               uint16_t stride, uint8_t *rgb_out,
                                               uint16_t out_w, uint16_t out_h, uint16_t black_level) {
    if (!buf || !rgb_out || width < 4u || height < 2u || !out_w || !out_h ||
        stride < (uint32_t)(width / 4u) * 5u) {
        return;
    }
    /* Find auto-stretch peak above black level so indoor scenes render clearly in 8-bit preview */
    uint16_t peak = 0u;
    for (uint16_t y = 0; y < height; y += 4u) {
        const uint8_t *row = buf + (size_t)y * stride;
        for (uint16_t g = 0; g + 1u < width / 4u; g += 2u) {
            uint16_t p[4];
            zizhan_raw10_unpack4(row + (size_t)g * 5u, p);
            for (unsigned k = 0; k < 4u; ++k) if (p[k] > peak) peak = p[k];
        }
    }
    const uint32_t span = (peak > black_level + 8u) ? (uint32_t)(peak - black_level) : 16u;
    for (uint16_t oy = 0; oy < out_h; ++oy) {
        const uint16_t sy = (uint16_t)(((uint32_t)oy * (uint32_t)(height & ~1u)) / out_h) & ~1u;
        const uint8_t *r0 = buf + (size_t)sy * stride;
        const uint8_t *r1 = buf + (size_t)(sy + 1u) * stride;
        for (uint16_t ox = 0; ox < out_w; ++ox) {
            const uint16_t sx = (uint16_t)(((uint32_t)ox * (uint32_t)(width & ~3u)) / out_w) & ~3u;
            uint16_t p0[4], p1[4];
            zizhan_raw10_unpack4(r0 + (size_t)(sx / 4u) * 5u, p0);
            zizhan_raw10_unpack4(r1 + (size_t)(sx / 4u) * 5u, p1);
            /* SGRBG10: r0=[GR, R, GR, R], r1=[B, GB, B, GB] */
            const int32_t gr = ((int32_t)p0[0] + p0[2] + p1[1] + p1[3]) / 4 - (int32_t)black_level;
            const int32_t rr = ((int32_t)p0[1] + p0[3]) / 2 - (int32_t)black_level;
            const int32_t bb = ((int32_t)p1[0] + p1[2]) / 2 - (int32_t)black_level;
            const uint32_t r8 = rr <= 0 ? 0u : ((uint32_t)rr * 255u / span);
            const uint32_t g8 = gr <= 0 ? 0u : ((uint32_t)gr * 255u / span);
            const uint32_t b8 = bb <= 0 ? 0u : ((uint32_t)bb * 255u / span);
            uint8_t *dst = rgb_out + ((size_t)oy * out_w + ox) * 3u;
            dst[0] = (uint8_t)(r8 > 255u ? 255u : r8);
            dst[1] = (uint8_t)(g8 > 255u ? 255u : g8);
            dst[2] = (uint8_t)(b8 > 255u ? 255u : b8);
        }
    }
}

/* OBS-11 / DW9800V VCM closed-loop AF sweep policy (freestanding C helper):
 * - Covers infinity (160) through macro text focus (~860) in 6 coarse points.
 * - Requires discarding 1 in-flight pipelined CMOS frame after each VCM DAC move
 *   so Tenengrad sharpness never scores the previous DAC position (eliminates 1-step lag misfocus).
 * - Two-stage fine refinement (+-70 then +-28 DAC) converges within ~15 DAC of true focus peak. */
enum {
    ZIZHAN_CAM_AF_DAC_MIN = 64u,
    ZIZHAN_CAM_AF_DAC_MAX = 960u,
    ZIZHAN_CAM_AF_COARSE_COUNT = 6u
};

static inline uint16_t zizhan_cam_af_clamp_dac(int32_t dac) {
    if (dac < (int32_t)ZIZHAN_CAM_AF_DAC_MIN) {
        return (uint16_t)ZIZHAN_CAM_AF_DAC_MIN;
    }
    if (dac > (int32_t)ZIZHAN_CAM_AF_DAC_MAX) {
        return (uint16_t)ZIZHAN_CAM_AF_DAC_MAX;
    }
    return (uint16_t)dac;
}

static inline uint32_t zizhan_cam_af_settle_discard_frames(int use_ife0) {
    /* Discard 1 pipelined exposure frame after each VCM step on both IFE0 (IMX766) and VFE_LITE. */
    (void)use_ife0;
    return 1u;
}

static inline void zizhan_cam_af_coarse_points(uint16_t out[ZIZHAN_CAM_AF_COARSE_COUNT]) {
    if (!out) {
        return;
    }
    out[0] = 160u;
    out[1] = 300u;
    out[2] = 440u;
    out[3] = 580u;
    out[4] = 720u;
    out[5] = 860u;
}

static inline void zizhan_cam_af_fine_probes(uint16_t center_dac, uint16_t step, uint16_t out[2]) {
    if (!out) {
        return;
    }
    out[0] = zizhan_cam_af_clamp_dac((int32_t)center_dac - (int32_t)step);
    out[1] = zizhan_cam_af_clamp_dac((int32_t)center_dac + (int32_t)step);
}

/* UAT-25 (SoftISP v3 pure-integer kernel/host helpers, zero FPU):
 *  - Highlight C^1 rational soft knee roll-off starting at 0.85 (55706 / 65536) with headroom
 *    0.15 (9830 / 65536): exact linear identity below 0.85, strictly monotonic smooth compression
 *    above 0.85 approaching 65535 asymptotically (zero hard clipping / zero inversion).
 *  - Gray-World AWB gain & R/B ratio safety clamp: prevents extreme single-color backgrounds
 *    (yellow wall / blue screen) from pulling R or B gain outside the physical CMOS daylight-to-
 *    tungsten window relative to the sensor neutral prior. */
enum {
    ZIZHAN_CAM_V3_KNEE_START_Q16    = 55706u, /* 0.85 * 65536 */
    ZIZHAN_CAM_V3_KNEE_HEADROOM_Q16 = 9830u,  /* 0.15 * 65536 */
    ZIZHAN_CAM_V3_AWB_MIN_Q8        = 244u,   /* 0.953x */
    ZIZHAN_CAM_V3_AWB_MAX_Q8        = 730u,   /* 2.852x */
    ZIZHAN_CAM_V3_AWB_RATIO_MIN_Q8  = 148u,   /* 0.578x prior R/B ratio */
    ZIZHAN_CAM_V3_AWB_RATIO_MAX_Q8  = 440u    /* 1.719x prior R/B ratio */
};

static inline uint32_t zizhan_cam_isp_v3_soft_knee_q16(uint32_t lin_q16) {
    if (lin_q16 <= ZIZHAN_CAM_V3_KNEE_START_Q16) {
        return lin_q16;
    }
    const uint64_t excess = (uint64_t)(lin_q16 - ZIZHAN_CAM_V3_KNEE_START_Q16);
    const uint64_t head = (uint64_t)ZIZHAN_CAM_V3_KNEE_HEADROOM_Q16;
    const uint64_t comp = (head * excess) / (head + excess);
    const uint64_t out = (uint64_t)ZIZHAN_CAM_V3_KNEE_START_Q16 + comp;
    if (out > 65535ull) {
        return 65535u;
    }
    return (uint32_t)out;
}

static inline uint32_t zizhan_cam_isp_v3_isqrt32(uint64_t v) {
    uint64_t res = 0ull;
    uint64_t bit = 1ull << 62;
    while (bit > v) {
        bit >>= 2;
    }
    while (bit != 0ull) {
        if (v >= res + bit) {
            v -= res + bit;
            res = (res >> 1) + bit;
        } else {
            res >>= 1;
        }
        bit >>= 2;
    }
    return (uint32_t)res;
}

static inline void zizhan_cam_isp_v3_awb_clamp_q8(int hw_pos, uint16_t *r_q8_io, uint16_t *b_q8_io) {
    if (!r_q8_io || !b_q8_io) {
        return;
    }
    uint32_t pr = 480u;
    uint32_t pb = 420u;
    if (hw_pos == 1 || hw_pos == 2) {
        pr = 500u;
        pb = 440u;
    }
    uint32_t rq = *r_q8_io;
    uint32_t bq = *b_q8_io;
    if (rq == 0u) {
        rq = pr;
    }
    if (bq == 0u) {
        bq = pb;
    }
    if (rq < ZIZHAN_CAM_V3_AWB_MIN_Q8) {
        rq = ZIZHAN_CAM_V3_AWB_MIN_Q8;
    }
    if (rq > ZIZHAN_CAM_V3_AWB_MAX_Q8) {
        rq = ZIZHAN_CAM_V3_AWB_MAX_Q8;
    }
    if (bq < ZIZHAN_CAM_V3_AWB_MIN_Q8) {
        bq = ZIZHAN_CAM_V3_AWB_MIN_Q8;
    }
    if (bq > ZIZHAN_CAM_V3_AWB_MAX_Q8) {
        bq = ZIZHAN_CAM_V3_AWB_MAX_Q8;
    }

    /* Enforce physical R/B ratio window relative to sensor prior while preserving geometric mean. */
    const uint64_t prior_ratio_q8 = ((uint64_t)pr << 8) / (uint64_t)pb;
    const uint64_t cur_ratio_q8 = ((uint64_t)rq << 8) / (uint64_t)bq;
    const uint64_t rel_q8 = (cur_ratio_q8 << 8) / (prior_ratio_q8 ? prior_ratio_q8 : 256ull);
    uint64_t target_ratio_q8 = cur_ratio_q8;
    if (rel_q8 < (uint64_t)ZIZHAN_CAM_V3_AWB_RATIO_MIN_Q8) {
        target_ratio_q8 = (prior_ratio_q8 * (uint64_t)ZIZHAN_CAM_V3_AWB_RATIO_MIN_Q8) >> 8;
    } else if (rel_q8 > (uint64_t)ZIZHAN_CAM_V3_AWB_RATIO_MAX_Q8) {
        target_ratio_q8 = (prior_ratio_q8 * (uint64_t)ZIZHAN_CAM_V3_AWB_RATIO_MAX_Q8) >> 8;
    }
    if (target_ratio_q8 != cur_ratio_q8 && target_ratio_q8 > 0ull) {
        const uint64_t prod = (uint64_t)rq * (uint64_t)bq;
        rq = zizhan_cam_isp_v3_isqrt32((prod * target_ratio_q8) >> 8);
        bq = zizhan_cam_isp_v3_isqrt32((prod << 8) / target_ratio_q8);
    }

    /* Planckian product band [0.65 .. 1.40] * (pr * pb) to reject dark/green/magenta drift. */
    const uint64_t prod_ref = (uint64_t)pr * (uint64_t)pb;
    const uint64_t prod_cur = (uint64_t)rq * (uint64_t)bq;
    const uint64_t prod_lo = (prod_ref * 65ull) / 100ull;
    const uint64_t prod_hi = (prod_ref * 140ull) / 100ull;
    if (prod_cur > 0ull && prod_cur < prod_lo) {
        const uint32_t scale_q8 = zizhan_cam_isp_v3_isqrt32((prod_lo << 16) / prod_cur);
        rq = (uint32_t)(((uint64_t)rq * scale_q8) >> 8);
        bq = (uint32_t)(((uint64_t)bq * scale_q8) >> 8);
    } else if (prod_cur > prod_hi) {
        const uint32_t scale_q8 = zizhan_cam_isp_v3_isqrt32((prod_hi << 16) / prod_cur);
        rq = (uint32_t)(((uint64_t)rq * scale_q8) >> 8);
        bq = (uint32_t)(((uint64_t)bq * scale_q8) >> 8);
    }

    if (rq < ZIZHAN_CAM_V3_AWB_MIN_Q8) {
        rq = ZIZHAN_CAM_V3_AWB_MIN_Q8;
    }
    if (rq > ZIZHAN_CAM_V3_AWB_MAX_Q8) {
        rq = ZIZHAN_CAM_V3_AWB_MAX_Q8;
    }
    if (bq < ZIZHAN_CAM_V3_AWB_MIN_Q8) {
        bq = ZIZHAN_CAM_V3_AWB_MIN_Q8;
    }
    if (bq > ZIZHAN_CAM_V3_AWB_MAX_Q8) {
        bq = ZIZHAN_CAM_V3_AWB_MAX_Q8;
    }
    *r_q8_io = (uint16_t)rq;
    *b_q8_io = (uint16_t)bq;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_CAM_ISP_H */
