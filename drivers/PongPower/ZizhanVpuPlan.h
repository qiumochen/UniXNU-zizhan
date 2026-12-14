/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3 P1 (VPU-01 / VPU-01a): Pure-C SM8475 Iris2 (vidc@0x0aa00000, PAS 9, video_region@0x85700000)
 * hardware truth constants, security boundary validators, HFI Gen2 wire protocol, 10-step bounded
 * zizhan_vpu_probe=2 handshake/reverse-rollback state machine, dynamic RPMh power gating, and 1080p
 * decode budget policy. Zero IOKit dependencies; shared by kernel glue and host ASan/UBSan tests. */
#ifndef ZIZHAN_VPU_PLAN_H
#define ZIZHAN_VPU_PLAN_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#if defined(__GNUC__) || defined(__clang__)
#define ZIZHAN_VPU_INLINE static inline __attribute__((unused))
#else
#define ZIZHAN_VPU_INLINE static inline
#endif

#ifdef __cplusplus
#define ZIZHAN_VPU_STATIC_ASSERT(cond, msg) static_assert(cond, msg)
#else
#define ZIZHAN_VPU_STATIC_ASSERT(cond, msg) _Static_assert(cond, msg)
#endif

/* =========================================================================
 * 1. Xiaomi MIX Fold 2 (zizhan, SM8475) Iris2 Hardware Truth Constants
 *    Verified against live FDT (zizhan-live.dts), dts/zizhan.dts,
 *    Linux gcc-sm8450.c / videocc-sm8450.c (@ 4f069ab1ec24) and
 *    msm_vidc_waipio.c / msm_vidc_iris2.c (@ 39382bf760cc).
 * ========================================================================= */

/* Controller MMIO, Stage-2 XPU firmware carveout, TZ PAS & GIC SPI */
#define ZIZHAN_VPU_VIDC_BASE            0x0aa00000ULL
#define ZIZHAN_VPU_VIDC_SIZE            0x000f0000ULL
#define ZIZHAN_VPU_REGION_BASE          0x85700000ULL
#define ZIZHAN_VPU_REGION_SIZE          0x00700000ULL /* 7 MiB no-map video_region */
#define ZIZHAN_VPU_PAS_ID               9u
#define ZIZHAN_VPU_SPI_IRQ              174u          /* 0xae */
#define ZIZHAN_VPU_GIC_INTID            206u          /* 32 + 174 */
#define ZIZHAN_VPU_VPP_PIPES            4u            /* vpu20_4v */
#define ZIZHAN_VPU_MAX_FW_SEGMENTS      64u

/* SM8475 GCC video clocks & BCR (GCC base 0x00100000 + 0x42000 = 0x00142000) */
#define ZIZHAN_VPU_GCC_BASE             0x00100000ULL
#define ZIZHAN_VPU_GCC_SIZE             0x001f0000ULL
#define ZIZHAN_VPU_GCC_VIDEO_BCR        0x00142000u
#define ZIZHAN_VPU_GCC_VIDEO_AHB_CLK    0x00142004u   /* BCR + 0x04 */
#define ZIZHAN_VPU_GCC_VIDEO_AXI0_CLK   0x00142018u   /* BCR + 0x18 (ARES bit 2, 1000 us) */
#define ZIZHAN_VPU_GCC_VIDEO_XO_CLK     0x00142028u   /* BCR + 0x28 */

/* Offsets relative to GCC_VIDEO_BCR (0x00142000) */
#define ZIZHAN_VPU_GCC_OFF_BCR          0x00u
#define ZIZHAN_VPU_GCC_OFF_AHB_CBCR     0x04u
#define ZIZHAN_VPU_GCC_OFF_AXI0_CBCR    0x18u
#define ZIZHAN_VPU_GCC_OFF_XO_CBCR      0x28u

/* SM8475 VIDEO_CC (qcom,cape-videocc @ 0x0aaf0000, size 0x10000) */
#define ZIZHAN_VPU_VIDEO_CC_BASE        0x0aaf0000ULL
#define ZIZHAN_VPU_VIDEO_CC_SIZE        0x00010000ULL

/* SM8475 LUCID_OLE video_cc_pll0 (+0x0000) register offsets */
#define ZIZHAN_VPU_PLL0_OFF_MODE            0x0000u
#define ZIZHAN_VPU_PLL0_OFF_OPMODE          0x0004u
#define ZIZHAN_VPU_PLL0_OFF_STATE           0x0008u
#define ZIZHAN_VPU_PLL0_OFF_STATUS          0x000cu
#define ZIZHAN_VPU_PLL0_OFF_L_VAL           0x0010u
#define ZIZHAN_VPU_PLL0_OFF_ALPHA_VAL       0x0014u
#define ZIZHAN_VPU_PLL0_OFF_USER_CTL        0x0018u
#define ZIZHAN_VPU_PLL0_OFF_USER_CTL_U      0x001cu
#define ZIZHAN_VPU_PLL0_OFF_CONFIG_CTL      0x0020u
#define ZIZHAN_VPU_PLL0_OFF_CONFIG_CTL_U    0x0024u
#define ZIZHAN_VPU_PLL0_OFF_CONFIG_CTL_U1   0x0028u
#define ZIZHAN_VPU_PLL0_OFF_TEST_CTL        0x002cu
#define ZIZHAN_VPU_PLL0_OFF_TEST_CTL_U      0x0030u
#define ZIZHAN_VPU_PLL0_OFF_TEST_CTL_U1     0x0034u
#define ZIZHAN_VPU_PLL0_OFF_TEST_CTL_U2     0x0038u

#define ZIZHAN_VPU_PLL_OUTCTRL              (1u << 0)
#define ZIZHAN_VPU_PLL_BYPASSNL             (1u << 1)
#define ZIZHAN_VPU_PLL_RESET_N              (1u << 2)
#define ZIZHAN_VPU_PLL_LOCK_DET             (1u << 31)
#define ZIZHAN_VPU_PLL_OPMODE_STANDBY       0x0u
#define ZIZHAN_VPU_PLL_OPMODE_RUN           0x1u
#define ZIZHAN_VPU_PLL_USER_OUT_MAIN        (1u << 0)
/* LUCID_OLE PLL0_USER_CTL output mask (OUT_MAIN | OUT_EVEN | OUT_ODD = 0x7u,
 * cf. Linux clk-alpha-pll.c trion_pll & drivers/PongPower/ZizhanCamIsp.h:69). */
#define ZIZHAN_VPU_PLL_OUT_MASK             0x7u
#define ZIZHAN_VPU_PLL_TRION_CAL_VAL        0x44u

/* SM8475-exclusive LUCID_OLE video_cc_pll0 tuning (DO NOT confuse with SM8450 LUCID_EVO) */
#define ZIZHAN_VPU_PLL0_L                   0x0000001eu
#define ZIZHAN_VPU_PLL0_L_PROGRAMMED        0x4444001eu /* L=0x1e | CAL_L=0x44<<16 | RINGOSC_CAL_L=0x44<<24 */
#define ZIZHAN_VPU_PLL0_ALPHA               0x00000000u
#define ZIZHAN_VPU_PLL0_CONFIG_CTL          0x20485699u
#define ZIZHAN_VPU_PLL0_CONFIG_CTL_HI       0x00182261u
#define ZIZHAN_VPU_PLL0_CONFIG_CTL_HI1      0x82aa299cu
#define ZIZHAN_VPU_PLL0_TEST_CTL            0x00000000u
#define ZIZHAN_VPU_PLL0_TEST_CTL_HI         0x00000003u
#define ZIZHAN_VPU_PLL0_TEST_CTL_HI1        0x00009000u
#define ZIZHAN_VPU_PLL0_TEST_CTL_HI2        0x00000034u
#define ZIZHAN_VPU_PLL0_USER_CTL            0x00000000u
#define ZIZHAN_VPU_PLL0_USER_CTL_HI         0x00000005u

/* VIDEO_CC RCG, GDSCs, RO hardware-preset dividers & branches */
#define ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR   0x8000u
#define ZIZHAN_VPU_VIDEO_CC_MVS0_CFG_RCGR   0x8004u
#define ZIZHAN_VPU_VIDEO_CC_MVS0C_BCR       0x8048u
#define ZIZHAN_VPU_VIDEO_CC_MVS0C_GDSCR     0x804cu     /* 0x0aaf804c */
#define ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR      0x8064u
#define ZIZHAN_VPU_VIDEO_CC_MVS0C_DIV2      0x806cu     /* RO hardware-preset divider /3 (clk_regmap_div_ro_ops; DO NOT WRITE) */
#define ZIZHAN_VPU_VIDEO_CC_MVS0_BCR        0x8098u
#define ZIZHAN_VPU_VIDEO_CC_MVS0_GDSCR      0x809cu     /* 0x0aaf809c (HW_CTRL_TRIGGER bit 1) */
#define ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR       0x80b0u
#define ZIZHAN_VPU_VIDEO_CC_MVS0_DIV        0x80b8u     /* RO hardware-preset divider /2 (clk_regmap_div_ro_ops; DO NOT WRITE) */
#define ZIZHAN_VPU_VIDEO_CC_AHB_CBCR        0x80e4u
#define ZIZHAN_VPU_VIDEO_CC_XO_CBCR         0x8114u
#define ZIZHAN_VPU_VIDEO_CC_SLEEP_CBCR      0x8130u

#define ZIZHAN_VPU_GDSCR_SW_COLLAPSE        (1u << 0)
#define ZIZHAN_VPU_GDSCR_HW_CONTROL         (1u << 1)
#define ZIZHAN_VPU_GDSCR_PWR_ON             (1u << 31)
#define ZIZHAN_VPU_CBCR_CLK_ENABLE          (1u << 0)
#define ZIZHAN_VPU_CBCR_HWCG                (1u << 1)
#define ZIZHAN_VPU_CBCR_ARES                (1u << 2)
#define ZIZHAN_VPU_CBCR_FSM_STATUS_MASK     0xf0000000u
#define ZIZHAN_VPU_CBCR_FSM_STATUS_ON       0x20000000u
#define ZIZHAN_VPU_CBCR_CLK_OFF             (1u << 31)
#define ZIZHAN_VPU_RCGR_CMD_UPDATE          (1u << 0)
#define ZIZHAN_VPU_RCGR_ROOT_EN             (1u << 1)
#define ZIZHAN_VPU_RCGR_ROOT_OFF            (1u << 31)
#define ZIZHAN_VPU_RCGR_CFG_MASK            0x0010371fu /* HW_CLK_CTRL | MODE | SRC_SEL | HID_DIV */
#define ZIZHAN_VPU_RCGR_CFG_TCXO_DIV1       1u          /* parent=BI_TCXO (0), hid_div=1 (1x) */
#define ZIZHAN_VPU_RCGR_CFG_PLL0_DIV1       ((1u << 8) | 1u) /* parent=PLL0_OUT_MAIN (1), hid_div=1 (1x) */
#define ZIZHAN_VPU_MVS0_PROBE_HZ            720000000u

/* APPS SMMU (0x15000000) stream IDs & non-secure IOVA / PA windows */
#define ZIZHAN_VPU_APPS_SMMU_BASE           0x15000000ULL
#define ZIZHAN_VPU_APPS_SMMU_SIZE           0x00100000ULL
#define ZIZHAN_VPU_SID_VENUS_NS             0x2180u
#define ZIZHAN_VPU_SID_VENUS_PIXEL          0x2187u
#define ZIZHAN_VPU_SID_MASK                 0x0400u
#define ZIZHAN_VPU_ASID                     0x2180u
#define ZIZHAN_VPU_IOVA_BASE                0x25800000u /* strictly above tz_cp_config_vpu2 [0, 0x25800000) */
#define ZIZHAN_VPU_IOVA_LIMIT               0xe0000000u /* non-secure IOVA upper bound */
#define ZIZHAN_VPU_PA_BITS                  36u
#define ZIZHAN_VPU_PA_LIMIT                 (1ULL << 36) /* 64 GiB 36-bit physical reach */
#define ZIZHAN_VPU_PAGE_SIZE                4096ULL

/* TZ SMCCC MP_VIDEO_VAR (tz_cp_config_vpu2) */
#define ZIZHAN_VPU_SCM_SVC_MP               0x0cu
#define ZIZHAN_VPU_SCM_MP_VIDEO_VAR         0x08u
#define ZIZHAN_VPU_CP_START                 0x00000000u
#define ZIZHAN_VPU_CP_SIZE                  0x25800000u
#define ZIZHAN_VPU_CP_NONPIXEL_START        0x01000000u
#define ZIZHAN_VPU_CP_NONPIXEL_SIZE         0x24800000u
#define ZIZHAN_VPU_PAS_SHUTDOWN_BUSY_X0     (-12LL)
#define ZIZHAN_VPU_PAS_SHUTDOWN_RETRY_X0    ((int64_t)(int32_t)0xffcfffb8u)

/* RPMh dynamic active votes & shared APSS DRV2 non-zero restore floors:
 * NEVER vote 0 (OFF) on shared DRV2 rails (mmcx drives 120 Hz DPU from UEFI DisplayDxe;
 * restore SVS_L1=192 on mmcx/mxc and LOW_SVS=64 on cx when no prior XNU vote was recorded). */
#define ZIZHAN_VPU_RPMH_LVL_LOW_SVS         64u
#define ZIZHAN_VPU_RPMH_LVL_SVS_L1          192u
#define ZIZHAN_VPU_RPMH_LVL_NOMINAL         256u
#define ZIZHAN_VPU_RPMH_BCM_COMMIT_VALID    ((1u << 30) | (1u << 29))
#define ZIZHAN_VPU_RPMH_MM0_MIN_ACTIVE      (ZIZHAN_VPU_RPMH_BCM_COMMIT_VALID | (1u << 14) | 1u)

ZIZHAN_VPU_INLINE int zizhan_vpu_rpmh_select_restore(int have_prev, uint32_t prev_idx,
                                                     uint32_t init_floor_idx,
                                                     uint32_t *restore_idx_out) {
    if (!restore_idx_out || init_floor_idx == 0u) {
        return -1;
    }
    if (have_prev != 0 && prev_idx != 0u) {
        *restore_idx_out = prev_idx;
    } else {
        *restore_idx_out = init_floor_idx;
    }
    return 0;
}

/* Iris2 VPU Wrapper / CPU_CS / AON register offsets inside vidc@0x0aa00000 */
#define ZIZHAN_VPU_REG_VCODEC_SS_IDLE0              0x00070u /* + 4 * pipe (0..3) */
#define ZIZHAN_VPU_VCODEC_SS_IDLE_BIT               0x00400000u
#define ZIZHAN_VPU_REG_AON_MVP_NOC_RESET_REQ        0x1f000u
#define ZIZHAN_VPU_REG_AON_MVP_NOC_RESET_ACK        0x1f004u
#define ZIZHAN_VPU_VIDEO_NOC_RESET_BITS             0x3u
#define ZIZHAN_VPU_REG_CPU_CS_A2HSOFTINTCLR         0xa001cu
#define ZIZHAN_VPU_REG_CTRL_INIT                    0xa0048u
#define ZIZHAN_VPU_REG_CTRL_STATUS                  0xa004cu
#define ZIZHAN_VPU_CTRL_ERROR_MASK                  0x000000feu
#define ZIZHAN_VPU_CTRL_ERROR_INVALID_UC            0x00000004u
#define ZIZHAN_VPU_CTRL_PC_READY                    0x00000100u
#define ZIZHAN_VPU_CTRL_IDLE_MSG                    0x40000000u
#define ZIZHAN_VPU_REG_QTBL_INFO                    0xa0050u
#define ZIZHAN_VPU_REG_QTBL_ADDR                    0xa0054u
#define ZIZHAN_VPU_REG_SCIACMDARG3                  0xa0058u
#define ZIZHAN_VPU_REG_SFR_ADDR                     0xa005cu
#define ZIZHAN_VPU_REG_UC_REGION_ADDR               0xa0064u
#define ZIZHAN_VPU_REG_UC_REGION_SIZE               0xa0068u
#define ZIZHAN_VPU_REG_CPU_CS_H2XSOFTINTEN          0xa0148u
#define ZIZHAN_VPU_REG_CPU_IC_SOFTINT               0xa0150u
#define ZIZHAN_VPU_REG_CPU_CS_AHB_BRIDGE_SYNC_RESET 0xa0160u
#define ZIZHAN_VPU_REG_CPU_CS_X2RPMH                0xa0168u
#define ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS          0xb000cu
#define ZIZHAN_VPU_WRAPPER_INTR_A2H                 (1u << 2)
#define ZIZHAN_VPU_WRAPPER_INTR_A2HWD               (1u << 3)
#define ZIZHAN_VPU_WRAPPER_INTR_HOST_UNMASK         (ZIZHAN_VPU_WRAPPER_INTR_A2H | ZIZHAN_VPU_WRAPPER_INTR_A2HWD)
#define ZIZHAN_VPU_WRAPPER_INTR_HOST_MASK           (~ZIZHAN_VPU_WRAPPER_INTR_HOST_UNMASK)
#define ZIZHAN_VPU_REG_WRAPPER_INTR_MASK            0xb0010u
#define ZIZHAN_VPU_REG_WRAPPER_DBG_LPI_CTRL         0xb0054u
#define ZIZHAN_VPU_REG_WRAPPER_DBG_LPI_STATUS       0xb0058u
#define ZIZHAN_VPU_DBG_LPI_BITS                     0x7u
#define ZIZHAN_VPU_REG_WRAPPER_CPU_NOC_LPI_CTRL     0xb005cu
#define ZIZHAN_VPU_REG_WRAPPER_CPU_NOC_LPI_STATUS   0xb0060u
#define ZIZHAN_VPU_REG_WRAPPER_CORE_POWER_STATUS    0xb0080u
#define ZIZHAN_VPU_CORE_POWER_MVS0_ON               (1u << 1) /* BIT(1): MVS0 core domain powered */
#define ZIZHAN_VPU_REG_WRAPPER_CORE_CLOCK_CONFIG    0xb0088u /* preset = 0 */
#define ZIZHAN_VPU_REG_WRAPPER_TZ_CPU_STATUS        0xc0010u
#define ZIZHAN_VPU_REG_WRAPPER_TZ_CTL_AXI_CLK_CFG   0xc0014u
#define ZIZHAN_VPU_REG_WRAPPER_TZ_QNS4PDXFIFO_RST   0xc0018u
#define ZIZHAN_VPU_REG_AON_MVP_NOC_LPI_CTRL         0xe0000u
#define ZIZHAN_VPU_REG_AON_MVP_NOC_LPI_STATUS       0xe0004u

/* LPDDR5 UBWC_CONFIG(8, 32, 16, 0, 1, 1, 1) */
#define ZIZHAN_VPU_UBWC_MAX_CHANNELS        8u
#define ZIZHAN_VPU_UBWC_MAL_LENGTH          32u
#define ZIZHAN_VPU_UBWC_HBB                 16u
#define ZIZHAN_VPU_UBWC_SWZL_LEVEL1         0u
#define ZIZHAN_VPU_UBWC_SWZL_LEVEL2         1u
#define ZIZHAN_VPU_UBWC_SWZL_LEVEL3         1u
#define ZIZHAN_VPU_UBWC_BANK_SPREADING      1u

/* =========================================================================
 * 2. HFI Gen2 Wire Protocol & Shared UC Queue Structures
 * ========================================================================= */

#define ZIZHAN_HFI_VIDEO_ARCH_LX                    0x1u
#define ZIZHAN_HFI_CMD_BEGIN                        0x01000000u
#define ZIZHAN_HFI_CMD_INIT                         0x01000001u
#define ZIZHAN_HFI_CMD_POWER_COLLAPSE               0x01000002u
#define ZIZHAN_HFI_CMD_END                          0x01ffffffu

#define ZIZHAN_HFI_PROP_BEGIN                       0x03000000u
#define ZIZHAN_HFI_PROP_IMAGE_VERSION               0x03000001u
#define ZIZHAN_HFI_PROP_INTRA_FRAME_POWER_COLLAPSE  0x03000002u
#define ZIZHAN_HFI_PROP_UBWC_MAX_CHANNELS           0x03000003u
#define ZIZHAN_HFI_PROP_UBWC_MAL_LENGTH             0x03000004u
#define ZIZHAN_HFI_PROP_UBWC_HBB                    0x03000005u
#define ZIZHAN_HFI_PROP_UBWC_BANK_SWZL_LEVEL1       0x03000006u
#define ZIZHAN_HFI_PROP_UBWC_BANK_SWZL_LEVEL2       0x03000007u
#define ZIZHAN_HFI_PROP_UBWC_BANK_SWZL_LEVEL3       0x03000008u
#define ZIZHAN_HFI_PROP_UBWC_BANK_SPREADING         0x03000009u
#define ZIZHAN_HFI_PROP_END                         0x03ffffffu

#define ZIZHAN_HFI_SYSTEM_ERROR_BEGIN               0x05000000u
#define ZIZHAN_HFI_SYS_ERROR_WD_TIMEOUT             0x05000001u
#define ZIZHAN_HFI_SYSTEM_ERROR_END                 0x05ffffffu

#define ZIZHAN_HFI_PORT_NONE                        0x0u
#define ZIZHAN_HFI_PAYLOAD_NONE                     0x0u
#define ZIZHAN_HFI_PAYLOAD_U32                      0x1u
#define ZIZHAN_HFI_PAYLOAD_STRING                   0x7u
#define ZIZHAN_HFI_PAYLOAD_U32_ENUM                 0x9u

#define ZIZHAN_HFI_HOST_FLAGS_NONE                  0x0u
#define ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED         0x1u
#define ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED     0x2u
#define ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE       0x4u
#define ZIZHAN_HFI_HOST_FLAGS_GET_PROPERTY          0x8u

#define ZIZHAN_HFI_FW_FLAGS_SUCCESS                 0x1u
#define ZIZHAN_HFI_FW_FLAGS_INFORMATION             0x2u
#define ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR           0x4u
#define ZIZHAN_HFI_FW_FLAGS_SYSTEM_ERROR            0x8u

#define ZIZHAN_HFI_CODEC_DECODE_AVC                 1u
#define ZIZHAN_HFI_CODEC_DECODE_HEVC                3u

#define ZIZHAN_IRIS_CORE_PKT_SIZE                   4096u
#define ZIZHAN_IRIS_IFACEQ_MAX_PKT_SIZE             1024u
#define ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE               (ZIZHAN_IRIS_IFACEQ_MAX_PKT_SIZE * 64u * 16u) /* 1 MiB */
#define ZIZHAN_IRIS_SFR_SIZE                        4096u
#define ZIZHAN_IRIS_NUM_QUEUES                      3u
#define ZIZHAN_IRIS_CMD_Q                           0u
#define ZIZHAN_IRIS_MSG_Q                           1u
#define ZIZHAN_IRIS_DBG_Q                           2u

struct qcom_iris_queue_header {
    uint32_t status;
    uint32_t start_addr;
    uint16_t queue_type;
    uint16_t header_type;
    uint32_t q_size;
    uint32_t pkt_size;
    uint32_t pkt_drop_cnt;
    uint32_t rx_wm;
    uint32_t tx_wm;
    uint32_t rx_req;
    uint32_t tx_req;
    uint32_t rx_irq_status;
    uint32_t tx_irq_status;
    uint32_t read_idx;
    uint32_t write_idx;
};

struct qcom_iris_queue_table {
    uint32_t version;
    uint32_t size;
    uint32_t qhdr0_offset;
    uint32_t qhdr_size;
    uint32_t num_q;
    uint32_t num_active_q;
    uint64_t device_addr;
    char name[256];
    struct qcom_iris_queue_header q_hdr[ZIZHAN_IRIS_NUM_QUEUES];
};

struct qcom_iris_hfi_header {
    uint32_t size;
    uint32_t session_id;
    uint32_t header_id;
    uint32_t reserved[4];
    uint32_t num_packets;
};

struct qcom_iris_hfi_packet {
    uint32_t size;
    uint32_t type;
    uint32_t flags;
    uint32_t payload_info;
    uint32_t port;
    uint32_t packet_id;
    uint32_t reserved[2];
};

ZIZHAN_VPU_STATIC_ASSERT(sizeof(struct qcom_iris_queue_header) == 56u, "qcom_iris_queue_header must be 56 bytes");
ZIZHAN_VPU_STATIC_ASSERT(sizeof(struct qcom_iris_queue_table) == 456u, "qcom_iris_queue_table must be 456 bytes");
ZIZHAN_VPU_STATIC_ASSERT(sizeof(struct qcom_iris_hfi_header) == 32u, "qcom_iris_hfi_header must be 32 bytes");
ZIZHAN_VPU_STATIC_ASSERT(sizeof(struct qcom_iris_hfi_packet) == 32u, "qcom_iris_hfi_packet must be 32 bytes");

#define ZIZHAN_IRIS_QUEUE_BYTES \
    ((uint32_t)((sizeof(struct qcom_iris_queue_table) + (size_t)ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE * ZIZHAN_IRIS_NUM_QUEUES + 4095u) & ~(size_t)4095u))

#define ZIZHAN_IRIS_UC_REGION_SIZE \
    ((uint32_t)(((size_t)ZIZHAN_IRIS_QUEUE_BYTES + (size_t)ZIZHAN_IRIS_SFR_SIZE + 0xfffffu) & ~(size_t)0xfffffu))

#define ZIZHAN_IRIS_SFR_ALLOC_BYTES                 0x00002000u /* 8 KiB SFR inside 4 MiB UC_REGION */
#define ZIZHAN_IRIS_SFR_OFFSET                      (ZIZHAN_IRIS_UC_REGION_SIZE - ZIZHAN_IRIS_SFR_ALLOC_BYTES)

ZIZHAN_VPU_STATIC_ASSERT(ZIZHAN_IRIS_UC_REGION_SIZE == 0x00400000u, "UC region must be 4 MiB");
ZIZHAN_VPU_STATIC_ASSERT(ZIZHAN_IRIS_SFR_OFFSET == 0x003fe000u, "SFR must sit at 0x3fe000 inside UC_REGION");
ZIZHAN_VPU_STATIC_ASSERT(ZIZHAN_IRIS_SFR_OFFSET >= ZIZHAN_IRIS_QUEUE_BYTES, "SFR must not overlap HFI queues");

/* =========================================================================
 * 3. Freestanding Byte, Endian & Write-Combine Safe Helpers (No bzero/dc zva)
 * ========================================================================= */

ZIZHAN_VPU_INLINE void zizhan_vpu_mem_zero_local(void *dst, size_t bytes) {
    uint8_t *p = (uint8_t *)dst;
    for (size_t i = 0; i < bytes; ++i) {
        p[i] = 0u;
    }
}

ZIZHAN_VPU_INLINE void zizhan_vpu_mem_copy_local(void *dst, const void *src, size_t bytes) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    for (size_t i = 0; i < bytes; ++i) {
        d[i] = s[i];
    }
}

ZIZHAN_VPU_INLINE void zizhan_vpu_le32_put(uint8_t *dst, uint32_t v) {
    dst[0] = (uint8_t)(v & 0xffu);
    dst[1] = (uint8_t)((v >> 8) & 0xffu);
    dst[2] = (uint8_t)((v >> 16) & 0xffu);
    dst[3] = (uint8_t)((v >> 24) & 0xffu);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_le32_get(const uint8_t *src) {
    return (uint32_t)src[0] |
           ((uint32_t)src[1] << 8) |
           ((uint32_t)src[2] << 16) |
           ((uint32_t)src[3] << 24);
}

ZIZHAN_VPU_INLINE void zizhan_vpu_fence_seq_cst(void) {
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
#if defined(__aarch64__)
    __asm__ volatile("dsb sy" ::: "memory");
#endif
}

/* Safe Write-Combine carveout zeroing: NEVER calls bzero() ormemset() (preventing arm64 DC ZVA traps
 * on Write-Combine / Stage-2 XPU carveout mappings) and aligns to 8 bytes before volatile uint64_t stores. */
ZIZHAN_VPU_INLINE void zizhan_vpu_wc_zero(volatile uint8_t *dst, size_t bytes) {
    if (!dst || bytes == 0u) {
        return;
    }
    while (bytes > 0u && (((uintptr_t)dst & 7u) != 0u)) {
        *dst = 0u;
        ++dst;
        --bytes;
    }
    volatile uint64_t *w64 = (volatile uint64_t *)(uintptr_t)dst;
    const size_t words = bytes >> 3;
    for (size_t i = 0; i < words; ++i) {
        w64[i] = 0ULL;
#if defined(__GNUC__) || defined(__clang__)
        __asm__ volatile("" ::: "memory");
#endif
    }
    volatile uint8_t *tail = dst + (words << 3);
    const size_t rem = bytes & 7u;
    for (size_t i = 0; i < rem; ++i) {
        tail[i] = 0u;
    }
    zizhan_vpu_fence_seq_cst();
}

ZIZHAN_VPU_INLINE void zizhan_vpu_wc_copy(volatile uint8_t *dst, const uint8_t *src, size_t bytes) {
    if (!dst || !src || bytes == 0u) {
        return;
    }
    size_t i = 0u;
    if ((((uintptr_t)dst & 7u) == 0u) && (((uintptr_t)src & 7u) == 0u)) {
        volatile uint64_t *d64 = (volatile uint64_t *)(uintptr_t)dst;
        const uint64_t *s64 = (const uint64_t *)(uintptr_t)src;
        const size_t words = bytes >> 3;
        for (size_t w = 0; w < words; ++w) {
            d64[w] = s64[w];
        }
        i = words << 3;
    }
    for (; i < bytes; ++i) {
        dst[i] = src[i];
    }
    zizhan_vpu_fence_seq_cst();
}

ZIZHAN_VPU_INLINE void zizhan_vpu_wc_read(uint8_t *dst, const volatile uint8_t *src, size_t bytes) {
    if (!dst || !src || bytes == 0u) {
        return;
    }
    zizhan_vpu_fence_seq_cst();
    size_t i = 0u;
    if ((((uintptr_t)dst & 7u) == 0u) && (((uintptr_t)src & 7u) == 0u)) {
        uint64_t *d64 = (uint64_t *)(uintptr_t)dst;
        const volatile uint64_t *s64 = (const volatile uint64_t *)(uintptr_t)src;
        const size_t words = bytes >> 3;
        for (size_t w = 0u; w < words; ++w) {
            d64[w] = s64[w];
        }
        i = words << 3;
    }
    for (; i < bytes; ++i) {
        dst[i] = src[i];
    }
}

/* =========================================================================
 * 4. Hardware Truth & Security Boundary Validators
 * ========================================================================= */

typedef struct {
    uint32_t l;
    uint32_t alpha;
    uint32_t config_ctl;
    uint32_t config_ctl_hi;
    uint32_t config_ctl_hi1;
    uint32_t test_ctl;
    uint32_t test_ctl_hi;
    uint32_t test_ctl_hi1;
    uint32_t test_ctl_hi2;
    uint32_t user_ctl;
    uint32_t user_ctl_hi;
} ZizhanVpuPll0Config;

ZIZHAN_VPU_INLINE ZizhanVpuPll0Config zizhan_vpu_sm8475_pll0_default(void) {
    ZizhanVpuPll0Config cfg;
    cfg.l = ZIZHAN_VPU_PLL0_L;
    cfg.alpha = ZIZHAN_VPU_PLL0_ALPHA;
    cfg.config_ctl = ZIZHAN_VPU_PLL0_CONFIG_CTL;
    cfg.config_ctl_hi = ZIZHAN_VPU_PLL0_CONFIG_CTL_HI;
    cfg.config_ctl_hi1 = ZIZHAN_VPU_PLL0_CONFIG_CTL_HI1;
    cfg.test_ctl = ZIZHAN_VPU_PLL0_TEST_CTL;
    cfg.test_ctl_hi = ZIZHAN_VPU_PLL0_TEST_CTL_HI;
    cfg.test_ctl_hi1 = ZIZHAN_VPU_PLL0_TEST_CTL_HI1;
    cfg.test_ctl_hi2 = ZIZHAN_VPU_PLL0_TEST_CTL_HI2;
    cfg.user_ctl = ZIZHAN_VPU_PLL0_USER_CTL;
    cfg.user_ctl_hi = ZIZHAN_VPU_PLL0_USER_CTL_HI;
    return cfg;
}

/* Rejects SM8450 LUCID_EVO parameters (e.g. config_ctl_hi1=0x32aa299c / user_ctl_hi=0x805) */
ZIZHAN_VPU_INLINE int zizhan_vpu_pll0_config_valid(const ZizhanVpuPll0Config *cfg) {
    if (!cfg) {
        return 0;
    }
    if (cfg->l != ZIZHAN_VPU_PLL0_L || cfg->alpha != ZIZHAN_VPU_PLL0_ALPHA) {
        return 0;
    }
    if (cfg->config_ctl != ZIZHAN_VPU_PLL0_CONFIG_CTL ||
        cfg->config_ctl_hi != ZIZHAN_VPU_PLL0_CONFIG_CTL_HI ||
        cfg->config_ctl_hi1 != ZIZHAN_VPU_PLL0_CONFIG_CTL_HI1) {
        return 0;
    }
    if (cfg->test_ctl != ZIZHAN_VPU_PLL0_TEST_CTL ||
        cfg->test_ctl_hi != ZIZHAN_VPU_PLL0_TEST_CTL_HI ||
        cfg->test_ctl_hi1 != ZIZHAN_VPU_PLL0_TEST_CTL_HI1 ||
        cfg->test_ctl_hi2 != ZIZHAN_VPU_PLL0_TEST_CTL_HI2) {
        return 0;
    }
    if (cfg->user_ctl != ZIZHAN_VPU_PLL0_USER_CTL ||
        cfg->user_ctl_hi != ZIZHAN_VPU_PLL0_USER_CTL_HI) {
        return 0;
    }
    return 1;
}

/* Enforces [0x25800000, 0xe0000000), 4 KiB page alignment, non-zero size, and no wraparound. */
ZIZHAN_VPU_INLINE int zizhan_vpu_iova_range_valid(uint64_t iova, uint64_t bytes) {
    if (bytes == 0ULL) {
        return 0;
    }
    if (((iova | bytes) & (ZIZHAN_VPU_PAGE_SIZE - 1ULL)) != 0ULL) {
        return 0;
    }
    if (iova < (uint64_t)ZIZHAN_VPU_IOVA_BASE || iova >= (uint64_t)ZIZHAN_VPU_IOVA_LIMIT) {
        return 0;
    }
    if (bytes > (uint64_t)ZIZHAN_VPU_IOVA_LIMIT - iova) {
        return 0;
    }
    return 1;
}

/* Enforces 36-bit PA (< 64 GiB), 4 KiB alignment, non-zero, no wraparound, and no overlap with Stage-2 XPU video_region. */
ZIZHAN_VPU_INLINE int zizhan_vpu_pa_range_valid(uint64_t pa, uint64_t bytes) {
    if (pa == 0ULL || bytes == 0ULL) {
        return 0;
    }
    if (((pa | bytes) & (ZIZHAN_VPU_PAGE_SIZE - 1ULL)) != 0ULL) {
        return 0;
    }
    if (pa >= ZIZHAN_VPU_PA_LIMIT || bytes > ZIZHAN_VPU_PA_LIMIT - pa) {
        return 0;
    }
    const uint64_t end = pa + bytes;
    const uint64_t reg_end = ZIZHAN_VPU_REGION_BASE + ZIZHAN_VPU_REGION_SIZE;
    if (pa < reg_end && end > ZIZHAN_VPU_REGION_BASE) {
        return 0;
    }
    return 1;
}

typedef struct {
    uint64_t pa;
    uint64_t bytes;
} ZizhanVpuPhysRange;

ZIZHAN_VPU_INLINE int zizhan_vpu_dma_pages_valid(const ZizhanVpuPhysRange *segs, uint32_t count,
                                                 uint64_t expected_bytes) {
    if (!segs || count == 0u || expected_bytes == 0ULL) {
        return 0;
    }
    uint64_t total = 0ULL;
    for (uint32_t i = 0u; i < count; ++i) {
        if (!zizhan_vpu_pa_range_valid(segs[i].pa, segs[i].bytes)) {
            return 0;
        }
        if (segs[i].bytes > expected_bytes - total) {
            return 0;
        }
        total += segs[i].bytes;
    }
    return total == expected_bytes ? 1 : 0;
}

typedef struct {
    uint64_t file_offset;
    uint64_t file_size;
    uint64_t mem_size;
    uint64_t region_offset; /* offset inside video_region@0x85700000 */
    uint8_t loadable;
} ZizhanVpuFwSegment;

/* Validates firmware segments, span <= 7 MiB, zero 64-bit wraparound, no segment overlap,
 * and normal-RAM metadata physical address outside Stage-2 XPU video_region. */
ZIZHAN_VPU_INLINE int zizhan_vpu_fw_segments_valid(const ZizhanVpuFwSegment *segs, uint32_t seg_count,
                                                   uint64_t span_bytes, uint64_t meta_pa, uint64_t meta_bytes) {
    if (!segs || seg_count == 0u || seg_count > ZIZHAN_VPU_MAX_FW_SEGMENTS) {
        return 0;
    }
    if (span_bytes == 0ULL || span_bytes > ZIZHAN_VPU_REGION_SIZE) {
        return 0;
    }
    if (meta_pa == 0ULL || meta_bytes == 0ULL || meta_bytes > ZIZHAN_VPU_REGION_SIZE) {
        return 0;
    }
    if ((meta_pa & (ZIZHAN_VPU_PAGE_SIZE - 1ULL)) != 0ULL) {
        return 0;
    }
    if (meta_pa >= ZIZHAN_VPU_PA_LIMIT || meta_bytes > ZIZHAN_VPU_PA_LIMIT - meta_pa) {
        return 0;
    }
    const uint64_t meta_end = meta_pa + meta_bytes;
    const uint64_t reg_end = ZIZHAN_VPU_REGION_BASE + ZIZHAN_VPU_REGION_SIZE;
    if (meta_pa < reg_end && meta_end > ZIZHAN_VPU_REGION_BASE) {
        return 0;
    }

    uint32_t load_count = 0u;
    uint64_t total_mem = 0ULL;
    for (uint32_t i = 0u; i < seg_count; ++i) {
        if (!segs[i].loadable) {
            continue;
        }
        ++load_count;
        if (segs[i].mem_size == 0ULL || segs[i].file_size > segs[i].mem_size) {
            return 0;
        }
        if (segs[i].file_offset > UINT64_MAX - segs[i].file_size) {
            return 0;
        }
        if (segs[i].region_offset > ZIZHAN_VPU_REGION_SIZE) {
            return 0;
        }
        if (segs[i].mem_size > ZIZHAN_VPU_REGION_SIZE - segs[i].region_offset) {
            return 0;
        }
        const uint64_t seg_end = segs[i].region_offset + segs[i].mem_size;
        if (seg_end > span_bytes) {
            return 0;
        }
        if (segs[i].mem_size > ZIZHAN_VPU_REGION_SIZE - total_mem) {
            return 0;
        }
        total_mem += segs[i].mem_size;

        for (uint32_t j = 0u; j < i; ++j) {
            if (!segs[j].loadable) {
                continue;
            }
            const uint64_t other_end = segs[j].region_offset + segs[j].mem_size;
            if (segs[i].region_offset < other_end && seg_end > segs[j].region_offset) {
                return 0;
            }
        }
    }
    return load_count > 0u ? 1 : 0;
}

/* =========================================================================
 * 5. HFI Gen2 Packet Builders, Validator & Shared Queue Operations
 * ========================================================================= */

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_uc_region_size(void) {
    return ZIZHAN_IRIS_UC_REGION_SIZE;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_queue_offset(uint32_t q_id) {
    return (uint32_t)sizeof(struct qcom_iris_queue_table) + q_id * ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE;
}

ZIZHAN_VPU_INLINE void zizhan_vpu_queues_init(volatile uint8_t *uc_base, uint32_t queue_iova,
                                              volatile uint32_t *sfr_va) {
    if (!uc_base) {
        return;
    }
    zizhan_vpu_wc_zero(uc_base, sizeof(struct qcom_iris_queue_table));
    volatile struct qcom_iris_queue_table *tbl = (volatile struct qcom_iris_queue_table *)(uintptr_t)uc_base;
    for (uint32_t id = 0u; id < ZIZHAN_IRIS_NUM_QUEUES; ++id) {
        volatile struct qcom_iris_queue_header *h = &tbl->q_hdr[id];
        h->status = 1u;
        h->start_addr = queue_iova + zizhan_vpu_queue_offset(id);
        h->queue_type = (uint16_t)id;
        h->header_type = 0x0101u;
        h->q_size = ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE / 4u;
        h->pkt_size = 0u;
        h->pkt_drop_cnt = 0u;
        h->rx_wm = 1u;
        h->tx_wm = 1u;
        h->rx_req = (id == ZIZHAN_IRIS_DBG_Q) ? 0u : 1u;
        h->tx_req = 0u;
        h->rx_irq_status = 0u;
        h->tx_irq_status = 0u;
        h->read_idx = 0u;
        h->write_idx = 0u;
    }
    const char qname[] = "iris-hfi-queues";
    for (size_t i = 0; i < sizeof(qname); ++i) {
        tbl->name[i] = qname[i];
    }
    tbl->version = 0u;
    tbl->device_addr = 0ULL;
    tbl->size = (uint32_t)sizeof(*tbl);
    tbl->qhdr0_offset = (uint32_t)(sizeof(*tbl) - ZIZHAN_IRIS_NUM_QUEUES * sizeof(struct qcom_iris_queue_header));
    tbl->qhdr_size = (uint32_t)sizeof(struct qcom_iris_queue_header);
    tbl->num_q = ZIZHAN_IRIS_NUM_QUEUES;
    tbl->num_active_q = ZIZHAN_IRIS_NUM_QUEUES;
    if (sfr_va) {
        zizhan_vpu_wc_zero((volatile uint8_t *)(uintptr_t)sfr_va, ZIZHAN_IRIS_SFR_SIZE);
        sfr_va[0] = ZIZHAN_IRIS_SFR_SIZE;
    }
    zizhan_vpu_fence_seq_cst();
}

ZIZHAN_VPU_INLINE int zizhan_vpu_queue_write(volatile uint8_t *uc_base, const uint8_t *pkt, uint32_t size) {
    if (!uc_base || !pkt || size == 0u || (size & 3u) != 0u || size > ZIZHAN_IRIS_CORE_PKT_SIZE) {
        return -1;
    }
    volatile struct qcom_iris_queue_table *tbl = (volatile struct qcom_iris_queue_table *)(uintptr_t)uc_base;
    volatile struct qcom_iris_queue_header *h = &tbl->q_hdr[ZIZHAN_IRIS_CMD_Q];
    volatile uint8_t *ring = uc_base + zizhan_vpu_queue_offset(ZIZHAN_IRIS_CMD_Q);
    const uint32_t q_words = ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE / 4u;
    const uint32_t wr_idx = h->write_idx;
    const uint32_t rd_idx = h->read_idx;
    if (wr_idx >= q_words || rd_idx >= q_words) {
        return -1;
    }
    const uint32_t wr_byte = wr_idx * 4u;
    const uint32_t rd_byte = rd_idx * 4u;
    const uint32_t free_bytes = (wr_byte < rd_byte)
                                    ? (rd_byte - wr_byte - 4u)
                                    : (ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE - (wr_byte - rd_byte) - 4u);
    if (free_bytes < size) {
        return -1;
    }
    h->tx_req = 0u;
    uint32_t next_wr = wr_byte + size;
    if (next_wr < ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE) {
        for (uint32_t i = 0u; i < size; ++i) {
            ring[wr_byte + i] = pkt[i];
        }
    } else {
        const uint32_t first = ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE - wr_byte;
        const uint32_t rem = size - first;
        for (uint32_t i = 0u; i < first; ++i) {
            ring[wr_byte + i] = pkt[i];
        }
        for (uint32_t i = 0u; i < rem; ++i) {
            ring[i] = pkt[first + i];
        }
        next_wr = rem;
    }
    zizhan_vpu_fence_seq_cst();
    h->write_idx = next_wr / 4u;
    zizhan_vpu_fence_seq_cst();
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_queue_has_pending(const volatile uint8_t *uc_base, uint32_t q_id) {
    if (!uc_base || (q_id != ZIZHAN_IRIS_MSG_Q && q_id != ZIZHAN_IRIS_DBG_Q)) {
        return 0;
    }
    const volatile struct qcom_iris_queue_table *tbl =
        (const volatile struct qcom_iris_queue_table *)(uintptr_t)uc_base;
    const volatile struct qcom_iris_queue_header *h = &tbl->q_hdr[q_id];
    const uint32_t q_words = ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE / 4u;
    const uint32_t wr_idx = h->write_idx;
    const uint32_t rd_idx = h->read_idx;
    if (wr_idx >= q_words || rd_idx >= q_words) {
        return 1;
    }
    return (wr_idx != rd_idx) ? 1 : 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_queue_read(volatile uint8_t *uc_base, uint32_t q_id,
                                            uint8_t *out_pkt, uint32_t capacity) {
    if (!uc_base || !out_pkt || (q_id != ZIZHAN_IRIS_MSG_Q && q_id != ZIZHAN_IRIS_DBG_Q)) {
        return -1;
    }
    volatile struct qcom_iris_queue_table *tbl = (volatile struct qcom_iris_queue_table *)(uintptr_t)uc_base;
    volatile struct qcom_iris_queue_header *h = &tbl->q_hdr[q_id];
    volatile uint8_t *ring = uc_base + zizhan_vpu_queue_offset(q_id);
    const uint32_t rx_req = (q_id == ZIZHAN_IRIS_MSG_Q) ? 1u : 0u;
    const uint32_t q_words = ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE / 4u;
    const uint32_t wr_idx = h->write_idx;
    const uint32_t rd_idx = h->read_idx;
    if (wr_idx >= q_words || rd_idx >= q_words) {
        return -1;
    }
    const uint32_t wr_byte = wr_idx * 4u;
    const uint32_t rd_byte = rd_idx * 4u;
    if (rd_byte == wr_byte) {
        h->rx_req = rx_req;
        zizhan_vpu_fence_seq_cst();
        return 0;
    }
    zizhan_vpu_fence_seq_cst();
    const uint32_t avail_bytes = (wr_byte > rd_byte)
                                     ? (wr_byte - rd_byte)
                                     : (ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE - rd_byte + wr_byte);
    uint8_t sz_bytes[4];
    for (uint32_t i = 0u; i < 4u; ++i) {
        sz_bytes[i] = ring[rd_byte + i];
    }
    const uint32_t pkt_sz = zizhan_vpu_le32_get(sz_bytes);
    if (pkt_sz == 0u || (pkt_sz & 3u) != 0u) {
        return -1;
    }
    if (pkt_sz > avail_bytes || pkt_sz > ZIZHAN_IRIS_CORE_PKT_SIZE || pkt_sz > capacity) {
        h->rx_req = rx_req;
        h->read_idx = wr_idx;
        zizhan_vpu_fence_seq_cst();
        return -1;
    }
    uint32_t next_rd = rd_byte + pkt_sz;
    if (next_rd < ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE) {
        for (uint32_t i = 0u; i < pkt_sz; ++i) {
            out_pkt[i] = ring[rd_byte + i];
        }
    } else {
        const uint32_t first = ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE - rd_byte;
        const uint32_t rem = pkt_sz - first;
        for (uint32_t i = 0u; i < first; ++i) {
            out_pkt[i] = ring[rd_byte + i];
        }
        for (uint32_t i = 0u; i < rem; ++i) {
            out_pkt[first + i] = ring[i];
        }
        next_rd = rem;
    }
    h->rx_req = rx_req;
    h->read_idx = next_rd / 4u;
    zizhan_vpu_fence_seq_cst();
    return (int)pkt_sz;
}

ZIZHAN_VPU_INLINE void zizhan_vpu_hfi_write_header(uint8_t *buf, uint32_t total_size,
                                                   uint32_t session_id, uint32_t header_id,
                                                   uint32_t num_packets) {
    zizhan_vpu_mem_zero_local(buf, 32u);
    zizhan_vpu_le32_put(buf + 0x00u, total_size);
    zizhan_vpu_le32_put(buf + 0x04u, session_id);
    zizhan_vpu_le32_put(buf + 0x08u, header_id);
    zizhan_vpu_le32_put(buf + 0x1cu, num_packets);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_hfi_write_packet_u32(uint8_t *dst, uint32_t type, uint32_t flags,
                                                           uint32_t payload_info, uint32_t port,
                                                           uint32_t packet_id, int has_u32, uint32_t val) {
    const uint32_t sz = has_u32 ? 36u : 32u;
    zizhan_vpu_mem_zero_local(dst, sz);
    zizhan_vpu_le32_put(dst + 0x00u, sz);
    zizhan_vpu_le32_put(dst + 0x04u, type);
    zizhan_vpu_le32_put(dst + 0x08u, flags);
    zizhan_vpu_le32_put(dst + 0x0cu, payload_info);
    zizhan_vpu_le32_put(dst + 0x10u, port);
    zizhan_vpu_le32_put(dst + 0x14u, packet_id);
    if (has_u32) {
        zizhan_vpu_le32_put(dst + 0x20u, val);
    }
    return sz;
}

/* Builds HFI Gen2 SYS_INIT message (32 B qcom_iris_hfi_header + 8x 36 B packets = 320 B):
 * Packet 0 = HFI_CMD_INIT (0x01000001, VIDEO_ARCH_LX=1) + Packets 1..7 = LPDDR5 UBWC_CONFIG(8,32,16,0,1,1,1). */
ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_hfi_build_sys_init(uint8_t *buf, uint32_t capacity,
                                                         uint32_t *io_header_id, uint32_t *io_packet_id) {
    const uint32_t total = 32u + 8u * 36u; /* 320 bytes */
    if (!buf || !io_header_id || !io_packet_id || capacity < total) {
        return 0u;
    }
    const uint32_t hdr_id = (*io_header_id)++;
    zizhan_vpu_hfi_write_header(buf, total, 0u, hdr_id, 8u);

    uint32_t off = 32u;
    off += zizhan_vpu_hfi_write_packet_u32(
        buf + off,
        ZIZHAN_HFI_CMD_INIT,
        ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
            ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
        ZIZHAN_HFI_PAYLOAD_U32,
        ZIZHAN_HFI_PORT_NONE,
        (*io_packet_id)++,
        1,
        ZIZHAN_HFI_VIDEO_ARCH_LX);

    const uint32_t ubwc_props[7][2] = {
        {ZIZHAN_HFI_PROP_UBWC_MAX_CHANNELS, ZIZHAN_VPU_UBWC_MAX_CHANNELS},
        {ZIZHAN_HFI_PROP_UBWC_MAL_LENGTH, ZIZHAN_VPU_UBWC_MAL_LENGTH},
        {ZIZHAN_HFI_PROP_UBWC_HBB, ZIZHAN_VPU_UBWC_HBB},
        {ZIZHAN_HFI_PROP_UBWC_BANK_SWZL_LEVEL1, ZIZHAN_VPU_UBWC_SWZL_LEVEL1},
        {ZIZHAN_HFI_PROP_UBWC_BANK_SWZL_LEVEL2, ZIZHAN_VPU_UBWC_SWZL_LEVEL2},
        {ZIZHAN_HFI_PROP_UBWC_BANK_SWZL_LEVEL3, ZIZHAN_VPU_UBWC_SWZL_LEVEL3},
        {ZIZHAN_HFI_PROP_UBWC_BANK_SPREADING, ZIZHAN_VPU_UBWC_BANK_SPREADING},
    };
    for (uint32_t i = 0u; i < 7u; ++i) {
        off += zizhan_vpu_hfi_write_packet_u32(
            buf + off,
            ubwc_props[i][0],
            ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32,
            ZIZHAN_HFI_PORT_NONE,
            (*io_packet_id)++,
            1,
            ubwc_props[i][1]);
    }
    return off;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_hfi_build_image_version(uint8_t *buf, uint32_t capacity,
                                                              uint32_t *io_header_id, uint32_t *io_packet_id) {
    const uint32_t total = 64u;
    if (!buf || !io_header_id || !io_packet_id || capacity < total) {
        return 0u;
    }
    zizhan_vpu_hfi_write_header(buf, total, 0u, (*io_header_id)++, 1u);
    (void)zizhan_vpu_hfi_write_packet_u32(
        buf + 32u,
        ZIZHAN_HFI_PROP_IMAGE_VERSION,
        ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
            ZIZHAN_HFI_HOST_FLAGS_GET_PROPERTY,
        ZIZHAN_HFI_PAYLOAD_NONE,
        ZIZHAN_HFI_PORT_NONE,
        (*io_packet_id)++,
        0,
        0u);
    return total;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_hfi_build_power_collapse(uint8_t *buf, uint32_t capacity,
                                                               uint32_t *io_header_id, uint32_t *io_packet_id) {
    const uint32_t total = 64u;
    if (!buf || !io_header_id || !io_packet_id || capacity < total) {
        return 0u;
    }
    zizhan_vpu_hfi_write_header(buf, total, 0u, (*io_header_id)++, 1u);
    (void)zizhan_vpu_hfi_write_packet_u32(
        buf + 32u,
        ZIZHAN_HFI_CMD_POWER_COLLAPSE,
        ZIZHAN_HFI_HOST_FLAGS_NONE,
        ZIZHAN_HFI_PAYLOAD_NONE,
        ZIZHAN_HFI_PORT_NONE,
        (*io_packet_id)++,
        0,
        0u);
    return total;
}

/* Validates 32 B qcom_iris_hfi_header + all nested 32 B qcom_iris_hfi_packet descriptors and payload bounds. */
ZIZHAN_VPU_INLINE int zizhan_vpu_hfi_validate_message(const uint8_t *msg, uint32_t buf_len) {
    if (!msg || buf_len < 64u) {
        return 0;
    }
    const uint32_t msg_sz = zizhan_vpu_le32_get(msg + 0x00u);
    const uint32_t num_pkts = zizhan_vpu_le32_get(msg + 0x1cu);
    if (msg_sz < 64u || msg_sz > buf_len || msg_sz > ZIZHAN_IRIS_CORE_PKT_SIZE || (msg_sz & 3u) != 0u) {
        return 0;
    }
    if (num_pkts == 0u || num_pkts > (ZIZHAN_IRIS_CORE_PKT_SIZE / 32u)) {
        return 0;
    }
    uint32_t off = 32u;
    for (uint32_t i = 0u; i < num_pkts; ++i) {
        if (off > msg_sz - 32u) {
            return 0;
        }
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t payload_info = zizhan_vpu_le32_get(p + 0x0cu);
        if (pkt_sz < 32u || (pkt_sz & 3u) != 0u || pkt_sz > msg_sz - off) {
            return 0;
        }
        uint32_t min_payload = 0u;
        if (payload_info == ZIZHAN_HFI_PAYLOAD_U32 || payload_info == ZIZHAN_HFI_PAYLOAD_U32_ENUM) {
            min_payload = 4u;
        } else if (payload_info == ZIZHAN_HFI_PAYLOAD_STRING) {
            min_payload = 4u;
        }
        if (pkt_sz - 32u < min_payload) {
            return 0;
        }
        off += pkt_sz;
    }
    return off == msg_sz ? 1 : 0;
}

typedef struct {
    int sys_init_done;
    int sys_init_failed;
    int sys_error;
    uint32_t error_type;
    int got_version;
    char fw_version[128];
} ZizhanVpuHfiSysEvent;

ZIZHAN_VPU_INLINE int zizhan_vpu_hfi_parse_sys_response(const uint8_t *msg, uint32_t buf_len,
                                                        ZizhanVpuHfiSysEvent *ev) {
    if (!ev || !zizhan_vpu_hfi_validate_message(msg, buf_len)) {
        return -1;
    }
    if (zizhan_vpu_le32_get(msg + 0x04u) != 0u) {
        return -1; /* non-system session_id */
    }
    const uint32_t msg_sz = zizhan_vpu_le32_get(msg + 0x00u);
    const uint32_t num_pkts = zizhan_vpu_le32_get(msg + 0x1cu);
    uint32_t off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        const uint32_t pkt_flags = zizhan_vpu_le32_get(p + 0x08u);
        if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SYSTEM_ERROR) != 0u ||
            (pkt_type > ZIZHAN_HFI_SYSTEM_ERROR_BEGIN && pkt_type < ZIZHAN_HFI_SYSTEM_ERROR_END)) {
            ev->sys_error = 1;
            ev->error_type = pkt_type;
            return 0;
        }
        if (pkt_type == ZIZHAN_HFI_CMD_INIT) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) != 0u) {
                ev->sys_init_done = 1;
            } else {
                ev->sys_init_failed = 1;
            }
        } else if (pkt_type == ZIZHAN_HFI_PROP_IMAGE_VERSION && pkt_sz > 32u) {
            const uint8_t *s = p + 32u;
            const uint32_t plen = pkt_sz - 32u;
            const uint32_t copy_n = (plen < sizeof(ev->fw_version) - 1u) ? plen : (uint32_t)(sizeof(ev->fw_version) - 1u);
            uint32_t last_non_space = 0u;
            for (uint32_t k = 0u; k < copy_n; ++k) {
                const uint8_t ch = s[k];
                const char out_c = (ch >= 0x20u && ch <= 0x7eu) ? (char)ch : ' ';
                ev->fw_version[k] = out_c;
                if (out_c != ' ') {
                    last_non_space = k + 1u;
                }
            }
            ev->fw_version[last_non_space] = '\0';
            if (last_non_space > 0u) {
                ev->got_version = 1;
            }
        }
        off += pkt_sz;
    }
    return 0;
}

/* Extracts bounded printable Subsystem Failure Reason (SFR) text from the 4 KiB SFR buffer. */
ZIZHAN_VPU_INLINE void zizhan_vpu_extract_sfr_message(const volatile uint8_t *sfr_va,
                                                      char out_msg[128]) {
    if (!out_msg) {
        return;
    }
    out_msg[0] = '\0';
    if (!sfr_va) {
        return;
    }
    uint8_t hdr[4];
    for (uint32_t i = 0u; i < 4u; ++i) {
        hdr[i] = sfr_va[i];
    }
    uint32_t total = zizhan_vpu_le32_get(hdr);
    if (total <= 4u) {
        return;
    }
    if (total > ZIZHAN_IRIS_SFR_SIZE) {
        total = ZIZHAN_IRIS_SFR_SIZE;
    }
    const uint32_t avail = total - 4u;
    const uint32_t cap = avail < 127u ? avail : 127u;
    uint32_t pos = 0u;
    for (uint32_t i = 0u; i < cap; ++i) {
        const uint8_t c = sfr_va[4u + i];
        if (c == 0u) {
            break;
        }
        out_msg[pos++] = (c >= 0x20u && c <= 0x7eu) ? (char)c : '?';
    }
    out_msg[pos] = '\0';
}

/* =========================================================================
 * 6. SM8475 GCC + LUCID_OLE VideoCC & Iris2 Wrapper MMIO Sequences
 * ========================================================================= */

typedef struct {
    void *context;
    uint32_t (*read32)(void *context, uint32_t offset);
    void (*write32)(void *context, uint32_t offset, uint32_t value);
    void (*delay_us)(void *context, uint32_t us);
} ZizhanVpuMmioOps;

ZIZHAN_VPU_INLINE int zizhan_vpu_mmio_valid(const ZizhanVpuMmioOps *io) {
    return (io && io->read32 && io->write32 && io->delay_us) ? 1 : 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_poll_mask(const ZizhanVpuMmioOps *io, uint32_t offset,
                                           uint32_t mask, uint32_t expected,
                                           uint32_t step_us, uint32_t max_polls) {
    if (!zizhan_vpu_mmio_valid(io) || max_polls == 0u) {
        return -1;
    }
    for (uint32_t i = 0u; i < max_polls; ++i) {
        if ((io->read32(io->context, offset) & mask) == expected) {
            return 0;
        }
        io->delay_us(io->context, step_us);
    }
    return ((io->read32(io->context, offset) & mask) == expected) ? 0 : -1;
}

/* Mirrors Linux clk-branch.c:36,72 & PongAdrenoClocks.c:44,55-57:
 *   - Skips halt polling when HWCG (bit 1) is enabled (idle HWCG buses legally keep CLK_OFF == 1);
 *   - Otherwise accepts CLK_OFF == 0 or NOC FSM_STATUS_ON ((val & 0xf0000000u) == 0x20000000u). */
ZIZHAN_VPU_INLINE int zizhan_vpu_cbcr_set(const ZizhanVpuMmioOps *io, uint32_t cbcr_off,
                                          int enable, int check_halt, uint32_t max_polls) {
    if (!zizhan_vpu_mmio_valid(io)) {
        return -1;
    }
    const uint32_t cur = io->read32(io->context, cbcr_off);
    io->write32(io->context, cbcr_off,
                enable ? (cur | ZIZHAN_VPU_CBCR_CLK_ENABLE) : (cur & ~ZIZHAN_VPU_CBCR_CLK_ENABLE));
    if (!enable || !check_halt) {
        return 0;
    }
    if ((io->read32(io->context, cbcr_off) & ZIZHAN_VPU_CBCR_HWCG) != 0u) {
        return 0;
    }
    if (max_polls == 0u) {
        return -1;
    }
    for (uint32_t i = 0u; i < max_polls; ++i) {
        const uint32_t val = io->read32(io->context, cbcr_off);
        if ((val & ZIZHAN_VPU_CBCR_CLK_OFF) == 0u ||
            (val & ZIZHAN_VPU_CBCR_FSM_STATUS_MASK) == ZIZHAN_VPU_CBCR_FSM_STATUS_ON) {
            return 0;
        }
        io->delay_us(io->context, 10u);
    }
    {
        const uint32_t val = io->read32(io->context, cbcr_off);
        return ((val & ZIZHAN_VPU_CBCR_CLK_OFF) == 0u ||
                (val & ZIZHAN_VPU_CBCR_FSM_STATUS_MASK) == ZIZHAN_VPU_CBCR_FSM_STATUS_ON)
                   ? 0
                   : -1;
    }
}

ZIZHAN_VPU_INLINE int zizhan_vpu_gdsc_set(const ZizhanVpuMmioOps *io, uint32_t gdscr_off,
                                          int enable, uint32_t max_polls) {
    uint32_t cur = io->read32(io->context, gdscr_off);
    if (enable) {
        cur &= ~(ZIZHAN_VPU_GDSCR_SW_COLLAPSE | ZIZHAN_VPU_GDSCR_HW_CONTROL);
        io->write32(io->context, gdscr_off, cur);
        return zizhan_vpu_poll_mask(io, gdscr_off, ZIZHAN_VPU_GDSCR_PWR_ON,
                                    ZIZHAN_VPU_GDSCR_PWR_ON, 10u, max_polls);
    }
    cur &= ~ZIZHAN_VPU_GDSCR_HW_CONTROL;
    cur |= ZIZHAN_VPU_GDSCR_SW_COLLAPSE;
    io->write32(io->context, gdscr_off, cur);
    return zizhan_vpu_poll_mask(io, gdscr_off, ZIZHAN_VPU_GDSCR_PWR_ON, 0u, 10u, max_polls);
}

/* Qualcomm clk_rcg2_shared_ops helper (cf. PongAdrenoClocks.c:71-76 & Linux clk-rcg2.c):
 *   1. Force RCG root on: CMD_RCGR |= BIT(1) (ROOT_EN);
 *   2. Poll CMD_RCGR until ROOT_OFF (bit 31) == 0;
 *   3. Update CFG_RCGR (+4) under 0x10371f mask: (cfg & ~0x10371fu) | wanted;
 *   4. Trigger CMD_RCGR |= BIT(0) (CMD_UPDATE) & poll bit 0 == 0 (clear ROOT_EN first on timeout);
 *   5. Release temporary ROOT_EN: CMD_RCGR &= ~BIT(1). */
ZIZHAN_VPU_INLINE int zizhan_vpu_rcg_shared_set(const ZizhanVpuMmioOps *io, uint32_t cmd_off,
                                                uint32_t wanted, uint32_t max_polls) {
    if (!zizhan_vpu_mmio_valid(io) || max_polls == 0u || (wanted & ~ZIZHAN_VPU_RCGR_CFG_MASK) != 0u) {
        return -1;
    }
    const uint32_t cmd0 = io->read32(io->context, cmd_off);
    io->write32(io->context, cmd_off, cmd0 | ZIZHAN_VPU_RCGR_ROOT_EN);
    if (zizhan_vpu_poll_mask(io, cmd_off, ZIZHAN_VPU_RCGR_ROOT_OFF, 0u, 10u, max_polls) != 0) {
        const uint32_t cur = io->read32(io->context, cmd_off);
        io->write32(io->context, cmd_off, cur & ~ZIZHAN_VPU_RCGR_ROOT_EN);
        return -1;
    }
    const uint32_t cfg = io->read32(io->context, cmd_off + 4u);
    io->write32(io->context, cmd_off + 4u, (cfg & ~ZIZHAN_VPU_RCGR_CFG_MASK) | wanted);

    const uint32_t cmd1 = io->read32(io->context, cmd_off);
    io->write32(io->context, cmd_off, cmd1 | ZIZHAN_VPU_RCGR_CMD_UPDATE);
    if (zizhan_vpu_poll_mask(io, cmd_off, ZIZHAN_VPU_RCGR_CMD_UPDATE, 0u, 10u, max_polls) != 0) {
        const uint32_t cur = io->read32(io->context, cmd_off);
        io->write32(io->context, cmd_off, cur & ~ZIZHAN_VPU_RCGR_ROOT_EN);
        return -1;
    }
    const uint32_t cmd2 = io->read32(io->context, cmd_off);
    io->write32(io->context, cmd_off, cmd2 & ~ZIZHAN_VPU_RCGR_ROOT_EN);
    return 0;
}

/* Mirrors clk_alpha_pll_write_config (PongAdrenoClocks.c:94): skip zero config words so hardware
 * reset / firmware-reserved bits in PLL0_USER_CTL (0x18) & PLL0_TEST_CTL (0x2c) are preserved. */
ZIZHAN_VPU_INLINE void zizhan_vpu_pll_write_cfg(const ZizhanVpuMmioOps *io,
                                                uint32_t offset, uint32_t val) {
    if (val != 0u) {
        io->write32(io->context, offset, val);
    }
}

/* Phase 1 core clock/GDSC shutdown: gates MVS0_CBCR (+0x80b0) and collapses MVS0_GDSCR (+0x809c)
 * while keeping MVS0C controller clocks/GDSC alive for Phase 2 controller NOC LPI handshake. */
ZIZHAN_VPU_INLINE int zizhan_vpu_mvs0_core_clocks_off(const ZizhanVpuMmioOps *vcc_io,
                                                      uint32_t max_polls) {
    if (!zizhan_vpu_mmio_valid(vcc_io) || max_polls == 0u) {
        return -1;
    }
    (void)zizhan_vpu_cbcr_set(vcc_io, ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR, 0, 0, max_polls);
    return zizhan_vpu_gdsc_set(vcc_io, ZIZHAN_VPU_VIDEO_CC_MVS0_GDSCR, 0, max_polls);
}

/* Phase 2 controller clock/PLL0/GDSC shutdown: gates MVS0C_CBCR & GCC_VIDEO_AXI0_CBCR, parks
 * MVS0_RCG back onto BI_TCXO, places LUCID_OLE PLL0 in STANDBY, and collapses MVS0C_GDSCR
 * while preserving CLK_IS_CRITICAL GCC_VIDEO_AHB_CLK (+0x04) & GCC_VIDEO_XO_CLK (+0x28). */
ZIZHAN_VPU_INLINE int zizhan_vpu_mvs0c_ctrl_clocks_off(const ZizhanVpuMmioOps *gcc_io,
                                                       const ZizhanVpuMmioOps *vcc_io,
                                                       uint32_t max_polls) {
    if (!zizhan_vpu_mmio_valid(gcc_io) || !zizhan_vpu_mmio_valid(vcc_io) || max_polls == 0u) {
        return -1;
    }
    int rc = 0;
    (void)zizhan_vpu_cbcr_set(vcc_io, ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR, 0, 0, max_polls);
    (void)zizhan_vpu_cbcr_set(gcc_io, ZIZHAN_VPU_GCC_OFF_AXI0_CBCR, 0, 0, max_polls);

    /* Park MVS0_RCG (+0x8000) back onto 19.2 MHz BI_TCXO (src_sel=0, hid_div=1 -> cfg=1u)
     * BEFORE stopping LUCID_OLE PLL0 so RCG switching never stalls on a gated parent. */
    if (zizhan_vpu_rcg_shared_set(vcc_io, ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR,
                                  ZIZHAN_VPU_RCGR_CFG_TCXO_DIV1, max_polls) != 0) {
        rc = -1;
    }

    /* Put LUCID_OLE PLL0 back into STANDBY with outputs disabled (retaining USER_CTL reset bits) */
    const uint32_t mode = vcc_io->read32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_MODE);
    vcc_io->write32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_MODE, mode & ~ZIZHAN_VPU_PLL_OUTCTRL);
    const uint32_t uctl = vcc_io->read32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_USER_CTL);
    vcc_io->write32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_USER_CTL, uctl & ~ZIZHAN_VPU_PLL_OUT_MASK);
    vcc_io->write32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_OPMODE, ZIZHAN_VPU_PLL_OPMODE_STANDBY);

    if (zizhan_vpu_gdsc_set(vcc_io, ZIZHAN_VPU_VIDEO_CC_MVS0C_GDSCR, 0, max_polls) != 0) {
        rc = -1;
    }
    return rc;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_gcc_videocc_off(const ZizhanVpuMmioOps *gcc_io,
                                                 const ZizhanVpuMmioOps *vcc_io,
                                                 uint32_t max_polls) {
    if (!zizhan_vpu_mmio_valid(gcc_io) || !zizhan_vpu_mmio_valid(vcc_io) || max_polls == 0u) {
        return -1;
    }
    int rc = 0;
    if (zizhan_vpu_mvs0_core_clocks_off(vcc_io, max_polls) != 0) {
        rc = -1;
    }
    if (zizhan_vpu_mvs0c_ctrl_clocks_off(gcc_io, vcc_io, max_polls) != 0) {
        rc = -1;
    }
    return rc;
}

/* Powers on SM8475 GCC + LUCID_OLE VIDEO_CC in hardware dependency order:
 *   1. Ensure critical GCC_VIDEO_AHB_CLK / XO_CLK & VIDEO_CC AHB/XO/SLEEP branches are on;
 *   2. Enable MVS0C_GDSCR (+0x804c) and poll PWR_ON;
 *   3. Pulse GCC_VIDEO_AXI0_CLK_ARES (bit 2: 1 -> 1000 us -> 0 -> 1000 us) & enable AXI0 (+0x18);
 *   4. Configure & lock SM8475 LUCID_OLE video_cc_pll0, then switch MVS0_RCG (+0x8000) to PLL0;
 *   5. Enable MVS0C_CBCR (+0x8064) -> MVS0_GDSCR (+0x809c) -> MVS0_CBCR (+0x80b0). */
ZIZHAN_VPU_INLINE int zizhan_vpu_gcc_videocc_on(const ZizhanVpuMmioOps *gcc_io,
                                                const ZizhanVpuMmioOps *vcc_io,
                                                const ZizhanVpuPll0Config *pll_cfg,
                                                uint32_t max_polls) {
    if (!zizhan_vpu_mmio_valid(gcc_io) || !zizhan_vpu_mmio_valid(vcc_io) ||
        !zizhan_vpu_pll0_config_valid(pll_cfg) || max_polls == 0u) {
        return -1;
    }
    /* GCC_VIDEO_AHB_CLK & GCC_VIDEO_XO_CLK use BRANCH_HALT_DELAY (10 us settle, HWCG on AHB) */
    if (zizhan_vpu_cbcr_set(gcc_io, ZIZHAN_VPU_GCC_OFF_AHB_CBCR, 1, 0, max_polls) != 0) {
        return -1;
    }
    gcc_io->delay_us(gcc_io->context, 10u);
    if (zizhan_vpu_cbcr_set(gcc_io, ZIZHAN_VPU_GCC_OFF_XO_CBCR, 1, 0, max_polls) != 0) {
        return -1;
    }
    gcc_io->delay_us(gcc_io->context, 10u);

    /* Critical VIDEO_CC interface branches */
    (void)zizhan_vpu_cbcr_set(vcc_io, ZIZHAN_VPU_VIDEO_CC_AHB_CBCR, 1, 0, max_polls);
    (void)zizhan_vpu_cbcr_set(vcc_io, ZIZHAN_VPU_VIDEO_CC_XO_CBCR, 1, 0, max_polls);
    (void)zizhan_vpu_cbcr_set(vcc_io, ZIZHAN_VPU_VIDEO_CC_SLEEP_CBCR, 1, 0, max_polls);

    /* Power on MVS0C controller GDSC (+0x804c) before pulsing AXI0 reset */
    if (zizhan_vpu_gdsc_set(vcc_io, ZIZHAN_VPU_VIDEO_CC_MVS0C_GDSCR, 1, max_polls) != 0) {
        (void)zizhan_vpu_gdsc_set(vcc_io, ZIZHAN_VPU_VIDEO_CC_MVS0C_GDSCR, 0, max_polls);
        return -1;
    }

    /* Pulse GCC_VIDEO_AXI0_CLK_ARES (bit 2: assert 1000 us -> deassert 1000 us), then enable AXI0
     * with check_halt = 0 (BRANCH_HALT_SKIP + hwcg_bit = 1, gcc-sm8450.c:3085 / gcc-waipio.c:3668) */
    {
        const uint32_t axi0 = gcc_io->read32(gcc_io->context, ZIZHAN_VPU_GCC_OFF_AXI0_CBCR);
        gcc_io->write32(gcc_io->context, ZIZHAN_VPU_GCC_OFF_AXI0_CBCR, axi0 | ZIZHAN_VPU_CBCR_ARES);
        gcc_io->delay_us(gcc_io->context, 1000u);
        const uint32_t axi1 = gcc_io->read32(gcc_io->context, ZIZHAN_VPU_GCC_OFF_AXI0_CBCR);
        gcc_io->write32(gcc_io->context, ZIZHAN_VPU_GCC_OFF_AXI0_CBCR, axi1 & ~ZIZHAN_VPU_CBCR_ARES);
        gcc_io->delay_us(gcc_io->context, 1000u);
    }
    if (zizhan_vpu_cbcr_set(gcc_io, ZIZHAN_VPU_GCC_OFF_AXI0_CBCR, 1, 0, max_polls) != 0) {
        (void)zizhan_vpu_gcc_videocc_off(gcc_io, vcc_io, max_polls);
        return -1;
    }

    /* Configure SM8475 LUCID_OLE video_cc_pll0 unless already locked & enabled */
    const uint32_t init_mode = vcc_io->read32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_MODE);
    const uint32_t enabled_mask = ZIZHAN_VPU_PLL_OUTCTRL | ZIZHAN_VPU_PLL_RESET_N | ZIZHAN_VPU_PLL_LOCK_DET;
    if ((init_mode & enabled_mask) != enabled_mask) {
        const uint32_t lval = pll_cfg->l |
                              (ZIZHAN_VPU_PLL_TRION_CAL_VAL << 16) |
                              (ZIZHAN_VPU_PLL_TRION_CAL_VAL << 24);
        vcc_io->write32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_L_VAL, lval);
        vcc_io->write32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_ALPHA_VAL, pll_cfg->alpha);
        zizhan_vpu_pll_write_cfg(vcc_io, ZIZHAN_VPU_PLL0_OFF_CONFIG_CTL, pll_cfg->config_ctl);
        zizhan_vpu_pll_write_cfg(vcc_io, ZIZHAN_VPU_PLL0_OFF_CONFIG_CTL_U, pll_cfg->config_ctl_hi);
        zizhan_vpu_pll_write_cfg(vcc_io, ZIZHAN_VPU_PLL0_OFF_CONFIG_CTL_U1, pll_cfg->config_ctl_hi1);
        zizhan_vpu_pll_write_cfg(vcc_io, ZIZHAN_VPU_PLL0_OFF_USER_CTL, pll_cfg->user_ctl);
        zizhan_vpu_pll_write_cfg(vcc_io, ZIZHAN_VPU_PLL0_OFF_USER_CTL_U, pll_cfg->user_ctl_hi);
        zizhan_vpu_pll_write_cfg(vcc_io, ZIZHAN_VPU_PLL0_OFF_TEST_CTL, pll_cfg->test_ctl);
        zizhan_vpu_pll_write_cfg(vcc_io, ZIZHAN_VPU_PLL0_OFF_TEST_CTL_U, pll_cfg->test_ctl_hi);
        zizhan_vpu_pll_write_cfg(vcc_io, ZIZHAN_VPU_PLL0_OFF_TEST_CTL_U1, pll_cfg->test_ctl_hi1);
        zizhan_vpu_pll_write_cfg(vcc_io, ZIZHAN_VPU_PLL0_OFF_TEST_CTL_U2, pll_cfg->test_ctl_hi2);

        uint32_t m = vcc_io->read32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_MODE);
        m &= ~ZIZHAN_VPU_PLL_OUTCTRL;
        vcc_io->write32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_MODE, m);
        vcc_io->write32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_OPMODE, ZIZHAN_VPU_PLL_OPMODE_STANDBY);
        vcc_io->write32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_MODE, m | ZIZHAN_VPU_PLL_RESET_N);
        vcc_io->write32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_OPMODE, ZIZHAN_VPU_PLL_OPMODE_RUN);
        if (zizhan_vpu_poll_mask(vcc_io, ZIZHAN_VPU_PLL0_OFF_MODE,
                                 ZIZHAN_VPU_PLL_LOCK_DET, ZIZHAN_VPU_PLL_LOCK_DET, 10u, max_polls) != 0) {
            (void)zizhan_vpu_gcc_videocc_off(gcc_io, vcc_io, max_polls);
            return -1;
        }
        const uint32_t uctl = vcc_io->read32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_USER_CTL);
        vcc_io->write32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_USER_CTL, uctl | ZIZHAN_VPU_PLL_OUT_MASK);
        const uint32_t locked_m = vcc_io->read32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_MODE);
        vcc_io->write32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_MODE, locked_m | ZIZHAN_VPU_PLL_OUTCTRL);
    } else {
        const uint32_t uctl = vcc_io->read32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_USER_CTL);
        vcc_io->write32(vcc_io->context, ZIZHAN_VPU_PLL0_OFF_USER_CTL, uctl | ZIZHAN_VPU_PLL_OUT_MASK);
    }

    /* Switch video_cc_mvs0_clk_src RCG (+0x8000) to PLL0_OUT_MAIN via clk_rcg2_shared_ops */
    if (zizhan_vpu_rcg_shared_set(vcc_io, ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR,
                                  ZIZHAN_VPU_RCGR_CFG_PLL0_DIV1, max_polls) != 0) {
        (void)zizhan_vpu_gcc_videocc_off(gcc_io, vcc_io, max_polls);
        return -1;
    }

    /* Enable MVS0C clock (+0x8064) -> MVS0 GDSC (+0x809c) -> MVS0 clock (+0x80b0).
     * MVS0C_DIV2 (+0x806c, /3) & MVS0_DIV (+0x80b8, /2) are RO hardware-preset dividers (never written). */
    if (zizhan_vpu_cbcr_set(vcc_io, ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR, 1, 1, max_polls) != 0 ||
        zizhan_vpu_gdsc_set(vcc_io, ZIZHAN_VPU_VIDEO_CC_MVS0_GDSCR, 1, max_polls) != 0 ||
        zizhan_vpu_cbcr_set(vcc_io, ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR, 1, 0, max_polls) != 0) {
        (void)zizhan_vpu_gcc_videocc_off(gcc_io, vcc_io, max_polls);
        return -1;
    }
    return 0;
}

/* Step 7 preset + UC region setup + cold controller boot */
ZIZHAN_VPU_INLINE int zizhan_vpu_vidc_preset_and_boot(const ZizhanVpuMmioOps *vidc_io,
                                                      uint32_t queue_iova, uint32_t uc_region_size,
                                                      uint32_t sfr_iova, uint32_t max_polls,
                                                      uint32_t *ctrl_status_out) {
    if (!zizhan_vpu_mmio_valid(vidc_io) || max_polls == 0u) {
        return -1;
    }
    /* Preset register: WRAPPER_CORE_CLOCK_CONFIG (0xb0088) = 0 + mask all ~0xCu bits at
     * WRAPPER_INTR_MASK (0xb0010) so ONLY A2H (BIT(2)) and A2HWD (BIT(3)) drive GIC INTID 206. */
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_CORE_CLOCK_CONFIG, 0u);
    (void)vidc_io->read32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_INTR_MASK);
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_INTR_MASK,
                     ZIZHAN_VPU_WRAPPER_INTR_HOST_MASK);
    (void)vidc_io->read32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_INTR_MASK);

    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_UC_REGION_ADDR, queue_iova);
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_UC_REGION_SIZE, uc_region_size);
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_QTBL_ADDR, queue_iova);
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_QTBL_INFO, 1u);
    if (sfr_iova != 0u) {
        vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_SFR_ADDR, sfr_iova + ZIZHAN_HFI_VIDEO_ARCH_LX);
    }
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_CTRL_INIT, 1u);
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_SCIACMDARG3, 1u);

    uint32_t status = 0u;
    for (uint32_t i = 0u; ; ++i) {
        status = vidc_io->read32(vidc_io->context, ZIZHAN_VPU_REG_CTRL_STATUS);
        if ((status & ZIZHAN_VPU_CTRL_ERROR_MASK) == ZIZHAN_VPU_CTRL_ERROR_INVALID_UC) {
            if (ctrl_status_out) {
                *ctrl_status_out = status;
            }
            return -1;
        }
        if (status != 0u || i >= max_polls) {
            break;
        }
        vidc_io->delay_us(vidc_io->context, 50u);
    }
    if (ctrl_status_out) {
        *ctrl_status_out = status;
    }
    if (status == 0u) {
        return -2;
    }
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_CPU_CS_H2XSOFTINTEN, 1u);
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_CPU_CS_X2RPMH, 0u);
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_vidc_pc_wait(const ZizhanVpuMmioOps *vidc_io, uint32_t max_polls) {
    if (zizhan_vpu_poll_mask(vidc_io, ZIZHAN_VPU_REG_CTRL_STATUS,
                             ZIZHAN_VPU_CTRL_PC_READY, ZIZHAN_VPU_CTRL_PC_READY, 250u, max_polls) != 0) {
        return -1;
    }
    return zizhan_vpu_poll_mask(vidc_io, ZIZHAN_VPU_REG_WRAPPER_TZ_CPU_STATUS, 1u, 1u, 250u, max_polls);
}

/* Step 10 Phase 1 (Hardware Core Domain, MVS0):
 * Checks MVS0C-domain WRAPPER_CORE_POWER_STATUS (0xb0080) BIT(1) BEFORE touching MVS0 core
 * registers (0x00070..0x0007c) so an already-collapsed MVS0 never triggers an AHB SError.
 * When powered, clears WRAPPER_CORE_CLOCK_CONFIG, polls 4x VCODEC_SS_IDLE_STATUS, pulses
 * AON_MVP_NOC_RESET (0x3 -> 0x0) and runs CPU_CS_AHB_BRIDGE_SYNC_RESET (0x3 -> 0x2 -> 0x0). */
ZIZHAN_VPU_INLINE int zizhan_vpu_vidc_core_power_off_phase1(const ZizhanVpuMmioOps *vidc_io,
                                                            uint32_t vpp_pipes,
                                                            uint32_t max_polls) {
    if (!zizhan_vpu_mmio_valid(vidc_io) || vpp_pipes == 0u || max_polls == 0u) {
        return -1;
    }
    if ((vidc_io->read32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_CORE_POWER_STATUS) &
         ZIZHAN_VPU_CORE_POWER_MVS0_ON) == 0u) {
        return 0;
    }
    int rc = 0;
    if (vidc_io->read32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_CORE_CLOCK_CONFIG) != 0u) {
        vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_CORE_CLOCK_CONFIG, 0u);
    }
    for (uint32_t pipe = 0u; pipe < vpp_pipes; ++pipe) {
        if (zizhan_vpu_poll_mask(vidc_io, ZIZHAN_VPU_REG_VCODEC_SS_IDLE0 + 4u * pipe,
                                 ZIZHAN_VPU_VCODEC_SS_IDLE_BIT, ZIZHAN_VPU_VCODEC_SS_IDLE_BIT,
                                 200u, max_polls) != 0) {
            rc = -1;
        }
    }
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_AON_MVP_NOC_RESET_REQ, ZIZHAN_VPU_VIDEO_NOC_RESET_BITS);
    if (zizhan_vpu_poll_mask(vidc_io, ZIZHAN_VPU_REG_AON_MVP_NOC_RESET_ACK,
                             ZIZHAN_VPU_VIDEO_NOC_RESET_BITS, ZIZHAN_VPU_VIDEO_NOC_RESET_BITS,
                             100u, max_polls) != 0) {
        rc = -1;
    }
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_AON_MVP_NOC_RESET_REQ, 0u);
    if (zizhan_vpu_poll_mask(vidc_io, ZIZHAN_VPU_REG_AON_MVP_NOC_RESET_ACK,
                             ZIZHAN_VPU_VIDEO_NOC_RESET_BITS, 0u, 100u, max_polls) != 0) {
        rc = -1;
    }
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_CPU_CS_AHB_BRIDGE_SYNC_RESET, 0x3u);
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_CPU_CS_AHB_BRIDGE_SYNC_RESET, 0x2u);
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_CPU_CS_AHB_BRIDGE_SYNC_RESET, 0x0u);
    return rc;
}

/* Step 10 Phase 2 (Controller / Wrapper Domain, MVS0C — runs AFTER MVS0_CBCR & MVS0_GDSCR off):
 * CPU_CS_X2RPMH=0x3 -> AON_MVP_NOC_LPI -> WRAPPER_CPU_NOC_LPI -> Iris2 WRAPPER_DEBUG_BRIDGE_LPI
 * full 0x7 -> 0x0 handshake -> QNS4PDXFIFO_RST. */
ZIZHAN_VPU_INLINE int zizhan_vpu_vidc_ctrl_power_off_phase2(const ZizhanVpuMmioOps *vidc_io,
                                                            uint32_t max_polls) {
    if (!zizhan_vpu_mmio_valid(vidc_io) || max_polls == 0u) {
        return -1;
    }
    int rc = 0;
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_CPU_CS_X2RPMH, 0x3u);
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_AON_MVP_NOC_LPI_CTRL, 1u);
    if (zizhan_vpu_poll_mask(vidc_io, ZIZHAN_VPU_REG_AON_MVP_NOC_LPI_STATUS, 1u, 1u, 100u, max_polls) != 0) {
        rc = -1;
    }
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_CPU_NOC_LPI_CTRL, 1u);
    if (zizhan_vpu_poll_mask(vidc_io, ZIZHAN_VPU_REG_WRAPPER_CPU_NOC_LPI_STATUS, 1u, 1u, 100u, max_polls) != 0) {
        rc = -1;
    }
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_DBG_LPI_CTRL, ZIZHAN_VPU_DBG_LPI_BITS);
    if (zizhan_vpu_poll_mask(vidc_io, ZIZHAN_VPU_REG_WRAPPER_DBG_LPI_STATUS,
                             ZIZHAN_VPU_DBG_LPI_BITS, ZIZHAN_VPU_DBG_LPI_BITS, 100u, max_polls) != 0) {
        rc = -1;
    }
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_DBG_LPI_CTRL, 0u);
    if (zizhan_vpu_poll_mask(vidc_io, ZIZHAN_VPU_REG_WRAPPER_DBG_LPI_STATUS,
                             0xffffffffu, 0u, 100u, max_polls) != 0) {
        rc = -1;
    }
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_TZ_CTL_AXI_CLK_CFG, 0x3u);
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_TZ_QNS4PDXFIFO_RST, 1u);
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_TZ_QNS4PDXFIFO_RST, 0u);
    vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_TZ_CTL_AXI_CLK_CFG, 0u);
    return rc;
}

/* =========================================================================
 * 7. 10-Step Bounded zizhan_vpu_probe=2 State Machine & Reverse Rollback
 * ========================================================================= */

enum ZizhanVpuProbeStep {
    ZIZHAN_VPU_STEP_NONE = 0,
    ZIZHAN_VPU_STEP_1_FW_BOUNDS = 1,
    ZIZHAN_VPU_STEP_2_RPMH_VOTE = 2,
    ZIZHAN_VPU_STEP_3_CLOCKS_GDSCS = 3,
    ZIZHAN_VPU_STEP_4_SMMU_MAP = 4,
    ZIZHAN_VPU_STEP_5_PAS_INIT = 5,
    ZIZHAN_VPU_STEP_6_WC_LOAD_AUTH = 6,
    ZIZHAN_VPU_STEP_7_CP_AND_PRESET = 7,
    ZIZHAN_VPU_STEP_8_HFI_SYS_INIT = 8,
    ZIZHAN_VPU_STEP_9_RECORD_PASS = 9,
    ZIZHAN_VPU_STEP_10_TEARDOWN = 10,
    ZIZHAN_VPU_STEP_8B_SESSION = 85
};

enum ZizhanVpuError {
    ZIZHAN_VPU_OK = 0,
    ZIZHAN_VPU_ERR_ARG = -1,
    ZIZHAN_VPU_ERR_FW_BOUNDS = -2,
    ZIZHAN_VPU_ERR_IOVA_BOUNDS = -3,
    ZIZHAN_VPU_ERR_PA_BOUNDS = -4,
    ZIZHAN_VPU_ERR_RPMH = -5,
    ZIZHAN_VPU_ERR_CLOCKS = -6,
    ZIZHAN_VPU_ERR_SMMU_LOCK = -7,
    ZIZHAN_VPU_ERR_SMMU_MAP = -8,
    ZIZHAN_VPU_ERR_PAS_INIT = -9,
    ZIZHAN_VPU_ERR_PAS_MEM_SETUP = -10,
    ZIZHAN_VPU_ERR_WC_MAP = -11,
    ZIZHAN_VPU_ERR_FW_READ = -12,
    ZIZHAN_VPU_ERR_UNMAP_REQUIRED = -13,
    ZIZHAN_VPU_ERR_PAS_AUTH = -14,
    ZIZHAN_VPU_ERR_MP_VIDEO_VAR = -15,
    ZIZHAN_VPU_ERR_CTRL_BOOT = -16,
    ZIZHAN_VPU_ERR_HFI_WRITE = -17,
    ZIZHAN_VPU_ERR_HFI_TIMEOUT = -18,
    ZIZHAN_VPU_ERR_HFI_SYS_ERR = -19,
    ZIZHAN_VPU_ERR_RECORD_PASS = -20,
    ZIZHAN_VPU_ERR_TEARDOWN = -21,
    ZIZHAN_VPU_ERR_HFI_SESSION = -22
};

typedef struct {
    uint32_t pas_id;
    uint32_t queue_iova;
    uint32_t ctrl_status;
    uint32_t ubwc_max_channels;
    uint32_t ubwc_mal_length;
    uint32_t ubwc_hbb;
    uint32_t max_width;
    uint32_t max_height;
    uint32_t max_fps;
    char fw_version[128];
} ZizhanVpuProbeSummary;

typedef struct {
    const ZizhanVpuFwSegment *fw_segments;
    uint32_t fw_segment_count;
    uint64_t fw_span_bytes;
    uint64_t meta_pa;
    uint64_t meta_bytes;
    int relocatable;

    uint32_t queue_iova; /* must lie in [0x25800000, 0xe0000000) with 4 MiB room */
    const ZizhanVpuPhysRange *queue_pages;
    uint32_t queue_page_count;

    ZizhanVpuPll0Config pll0_cfg;
    uint32_t mmio_poll_limit;
    uint32_t hfi_poll_limit;
} ZizhanVpuProbeRequest;

typedef struct {
    void *context;
    ZizhanVpuMmioOps gcc_io;
    ZizhanVpuMmioOps videocc_io;
    ZizhanVpuMmioOps vidc_io;

    int (*rpmh_vote)(void *context, int enable);

    int (*smmu_lease_lock)(void *context);
    void (*smmu_lease_unlock)(void *context);
    int (*smmu_map_queues)(void *context, uint16_t sid_ns, uint16_t sid_pixel,
                           uint32_t queue_iova, uint32_t uc_region_bytes,
                           const ZizhanVpuPhysRange *pages, uint32_t page_count,
                           volatile uint8_t **uc_va_out, volatile uint32_t **sfr_va_out,
                           uint32_t *sfr_iova_out);
    int (*smmu_unmap_queues)(void *context);

    int (*pas_init_image)(void *context, uint32_t pas_id, uint64_t meta_pa, uint64_t meta_bytes);
    int (*pas_mem_setup)(void *context, uint32_t pas_id, uint64_t region_pa, uint64_t span_bytes);
    int (*map_carveout_wc)(void *context, uint64_t region_pa, uint64_t region_bytes,
                           volatile uint8_t **wc_va_out);
    int (*read_fw_segment)(void *context, uint32_t seg_index, uint64_t file_offset,
                           volatile uint8_t *wc_dst, uint64_t file_size);
    int (*unmap_carveout_wc)(void *context, volatile uint8_t *wc_va, uint64_t region_bytes);
    int (*pas_auth_and_reset)(void *context, uint32_t pas_id);
    int (*pas_shutdown)(void *context, uint32_t pas_id, int64_t *scm_x0_out);
    int (*mp_video_var)(void *context, uint32_t cp_start, uint32_t cp_size,
                        uint32_t nonpixel_start, uint32_t nonpixel_size);

    void (*poll_pause_us)(void *context, uint32_t us);
    int (*record_pass)(void *context, const ZizhanVpuProbeSummary *summary);
    /* Optional post-Step-8 session hook (NULL on zizhan_vpu_probe=2; used by zizhan_vpu_probe=3). */
    int (*run_session)(void *context, volatile uint8_t *uc_va, const volatile uint8_t *sfr_va,
                       uint32_t *io_header_id, uint32_t *io_packet_id);
} ZizhanVpuProbeOps;

typedef struct {
    uint32_t last_step_reached;
    uint32_t failed_step;
    int result_code;
    int teardown_rc;

    /* Live resource ownership invariants (ALL must return to 0 after Step 10!) */
    int rpmh_votes_held;
    int clocks_enabled;
    int smmu_lock_held;
    int smmu_mapped;
    int smmu_quarantined;
    int pas_initialized;
    int carveout_wc_mapped;
    int carveout_unmapped_before_auth;
    int auth_blocked_while_mapped;
    int pas_running;
    int vpu_hw_booted;
    int hfi_initialized;
    int probe_passed;

    uint32_t hfi_header_id;
    uint32_t hfi_packet_id;
    uint32_t ctrl_status;
    uint32_t hfi_error_type;
    int64_t pas_shutdown_x0;
    ZizhanVpuProbeSummary summary;
    char sfr_message[128];

    /* Heap/static-owned HFI scratch buffers (matches QcomIrisCore.h:58 ZIZHAN_IRIS_CORE_PKT_SIZE = 4096;
     * ZizhanVpuProbeState MUST be held in heap or static storage, NEVER on a kernel thread stack!). */
    uint8_t cmd_scratch[384];
    uint8_t msg_scratch[ZIZHAN_IRIS_CORE_PKT_SIZE];
} ZizhanVpuProbeState;

ZIZHAN_VPU_INLINE void zizhan_vpu_state_zero(ZizhanVpuProbeState *st) {
    if (st) {
        zizhan_vpu_mem_zero_local(st, sizeof(*st));
    }
}

/* Hard state-machine gate: refuses to execute PAS_AUTH_AND_RESET(9) if the Write-Combine
 * carveout mapping at 0x85700000 has not been unmapped first! */
ZIZHAN_VPU_INLINE int zizhan_vpu_pas_auth_and_reset_checked(ZizhanVpuProbeState *st,
                                                            const ZizhanVpuProbeOps *ops) {
    if (!st || !ops || !ops->pas_auth_and_reset) {
        return ZIZHAN_VPU_ERR_ARG;
    }
    if (st->carveout_wc_mapped != 0 || !st->carveout_unmapped_before_auth || !st->pas_initialized) {
        st->auth_blocked_while_mapped = 1;
        return ZIZHAN_VPU_ERR_UNMAP_REQUIRED;
    }
    if (ops->pas_auth_and_reset(ops->context, ZIZHAN_VPU_PAS_ID) != 0) {
        return ZIZHAN_VPU_ERR_PAS_AUTH;
    }
    st->pas_running = 1;
    return ZIZHAN_VPU_OK;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_ops_valid(const ZizhanVpuProbeOps *ops) {
    if (!ops) {
        return 0;
    }
    if (!zizhan_vpu_mmio_valid(&ops->gcc_io) ||
        !zizhan_vpu_mmio_valid(&ops->videocc_io) ||
        !zizhan_vpu_mmio_valid(&ops->vidc_io)) {
        return 0;
    }
    if (!ops->rpmh_vote || !ops->smmu_lease_lock || !ops->smmu_lease_unlock ||
        !ops->smmu_map_queues || !ops->smmu_unmap_queues ||
        !ops->pas_init_image || !ops->pas_mem_setup ||
        !ops->map_carveout_wc || !ops->read_fw_segment || !ops->unmap_carveout_wc ||
        !ops->pas_auth_and_reset || !ops->pas_shutdown || !ops->mp_video_var ||
        !ops->poll_pause_us) {
        return 0;
    }
    return 1;
}

/* Executes the 10-step bounded zizhan_vpu_probe=2 handshake and unconditional reverse-order
 * cleanup (both on PASS and on failure at any step 1..9). */
ZIZHAN_VPU_INLINE int zizhan_vpu_probe2_run(const ZizhanVpuProbeRequest *req,
                                            const ZizhanVpuProbeOps *ops,
                                            ZizhanVpuProbeState *st) {
    if (!st) {
        return ZIZHAN_VPU_ERR_ARG;
    }
    zizhan_vpu_state_zero(st);
    if (!req || !zizhan_vpu_ops_valid(ops) || req->mmio_poll_limit == 0u || req->hfi_poll_limit == 0u) {
        st->result_code = ZIZHAN_VPU_ERR_ARG;
        return st->result_code;
    }

    const uint32_t uc_bytes = zizhan_vpu_uc_region_size();
    volatile uint8_t *uc_va = NULL;
    volatile uint32_t *sfr_va = NULL;
    volatile uint8_t *wc_va = NULL;
    uint32_t sfr_iova = 0u;
    int rc = ZIZHAN_VPU_OK;

    /* Step 1: Validate firmware segments & video_region bounds (<= 7 MiB, no wraparound)
     * plus SMMU IOVA [0x25800000, 0xe0000000) & 36-bit physical page invariants. */
    st->last_step_reached = ZIZHAN_VPU_STEP_1_FW_BOUNDS;
    if (!zizhan_vpu_fw_segments_valid(req->fw_segments, req->fw_segment_count,
                                      req->fw_span_bytes, req->meta_pa, req->meta_bytes)) {
        rc = ZIZHAN_VPU_ERR_FW_BOUNDS;
        st->failed_step = ZIZHAN_VPU_STEP_1_FW_BOUNDS;
        goto teardown;
    }
    if (!zizhan_vpu_iova_range_valid(req->queue_iova, uc_bytes) ||
        (req->queue_iova & 0xfffffu) != 0u) {
        rc = ZIZHAN_VPU_ERR_IOVA_BOUNDS;
        st->failed_step = ZIZHAN_VPU_STEP_1_FW_BOUNDS;
        goto teardown;
    }
    if (!zizhan_vpu_dma_pages_valid(req->queue_pages, req->queue_page_count, uc_bytes)) {
        rc = ZIZHAN_VPU_ERR_PA_BOUNDS;
        st->failed_step = ZIZHAN_VPU_STEP_1_FW_BOUNDS;
        goto teardown;
    }

    /* Step 2: Acquire dynamic RPMh votes (mmcx / mxc / MM0; never held permanently). */
    st->last_step_reached = ZIZHAN_VPU_STEP_2_RPMH_VOTE;
    if (ops->rpmh_vote(ops->context, 1) != 0) {
        rc = ZIZHAN_VPU_ERR_RPMH;
        st->failed_step = ZIZHAN_VPU_STEP_2_RPMH_VOTE;
        goto teardown;
    }
    st->rpmh_votes_held = 1;

    /* Step 3: Enable GCC_VIDEO branches + SM8475 LUCID_OLE PLL0 + MVS0C/MVS0 GDSCs. */
    st->last_step_reached = ZIZHAN_VPU_STEP_3_CLOCKS_GDSCS;
    if (zizhan_vpu_gcc_videocc_on(&ops->gcc_io, &ops->videocc_io,
                                  &req->pll0_cfg, req->mmio_poll_limit) != 0) {
        rc = ZIZHAN_VPU_ERR_CLOCKS;
        st->failed_step = ZIZHAN_VPU_STEP_3_CLOCKS_GDSCS;
        goto teardown;
    }
    st->clocks_enabled = 1;

    /* Step 4: Hold pong_smmu_lease_lock, allocate free CB, map SID 0x2180/0x2187 & non-contiguous HFI/SFR pages. */
    st->last_step_reached = ZIZHAN_VPU_STEP_4_SMMU_MAP;
    if (ops->smmu_lease_lock(ops->context) != 0) {
        rc = ZIZHAN_VPU_ERR_SMMU_LOCK;
        st->failed_step = ZIZHAN_VPU_STEP_4_SMMU_MAP;
        goto teardown;
    }
    st->smmu_lock_held = 1;
    {
        const int map_rc = ops->smmu_map_queues(
            ops->context, ZIZHAN_VPU_SID_VENUS_NS, ZIZHAN_VPU_SID_VENUS_PIXEL,
            req->queue_iova, uc_bytes, req->queue_pages, req->queue_page_count,
            &uc_va, &sfr_va, &sfr_iova);
        if (map_rc != 0 || !uc_va || !sfr_va ||
            !zizhan_vpu_iova_range_valid(sfr_iova, ZIZHAN_IRIS_SFR_ALLOC_BYTES) ||
            sfr_iova < req->queue_iova + ZIZHAN_IRIS_QUEUE_BYTES ||
            sfr_iova > req->queue_iova + uc_bytes - ZIZHAN_IRIS_SFR_ALLOC_BYTES) {
            if (map_rc == 0) {
                if (ops->smmu_unmap_queues(ops->context) != 0) {
                    st->teardown_rc = ZIZHAN_VPU_ERR_TEARDOWN;
                    st->smmu_quarantined = 1;
                }
            }
            ops->smmu_lease_unlock(ops->context);
            st->smmu_lock_held = 0;
            rc = ZIZHAN_VPU_ERR_SMMU_MAP;
            st->failed_step = ZIZHAN_VPU_STEP_4_SMMU_MAP;
            goto teardown;
        }
    }
    ops->smmu_lease_unlock(ops->context);
    st->smmu_lock_held = 0;
    st->smmu_mapped = 1;
    zizhan_vpu_queues_init(uc_va, req->queue_iova, sfr_va);

    /* Step 5: Stage metadata in normal managed RAM -> PAS_INIT_IMAGE(9) -> PAS_MEM_SETUP(9, 0x85700000, span). */
    st->last_step_reached = ZIZHAN_VPU_STEP_5_PAS_INIT;
    if (ops->pas_init_image(ops->context, ZIZHAN_VPU_PAS_ID, req->meta_pa, req->meta_bytes) != 0) {
        rc = ZIZHAN_VPU_ERR_PAS_INIT;
        st->failed_step = ZIZHAN_VPU_STEP_5_PAS_INIT;
        goto teardown;
    }
    st->pas_initialized = 1;
    if (req->relocatable) {
        if (ops->pas_mem_setup(ops->context, ZIZHAN_VPU_PAS_ID,
                               ZIZHAN_VPU_REGION_BASE, req->fw_span_bytes) != 0) {
            rc = ZIZHAN_VPU_ERR_PAS_MEM_SETUP;
            st->failed_step = ZIZHAN_VPU_STEP_5_PAS_INIT;
            goto teardown;
        }
    }

    /* Step 6: Write-Combine map 0x85700000, write segments + volatile uint64_t zero BSS tail
     * (NEVER bzero/dc zva), then UNMAP BEFORE calling PAS_AUTH_AND_RESET(9)! */
    st->last_step_reached = ZIZHAN_VPU_STEP_6_WC_LOAD_AUTH;
    if (ops->map_carveout_wc(ops->context, ZIZHAN_VPU_REGION_BASE,
                             ZIZHAN_VPU_REGION_SIZE, &wc_va) != 0 || !wc_va) {
        rc = ZIZHAN_VPU_ERR_WC_MAP;
        st->failed_step = ZIZHAN_VPU_STEP_6_WC_LOAD_AUTH;
        goto teardown;
    }
    st->carveout_wc_mapped = 1;
    st->carveout_unmapped_before_auth = 0;

    for (uint32_t i = 0u; i < req->fw_segment_count; ++i) {
        const ZizhanVpuFwSegment *seg = &req->fw_segments[i];
        if (!seg->loadable) {
            continue;
        }
        if (seg->file_size > 0ULL) {
            if (ops->read_fw_segment(ops->context, i, seg->file_offset,
                                     wc_va + seg->region_offset, seg->file_size) != 0) {
                rc = ZIZHAN_VPU_ERR_FW_READ;
                st->failed_step = ZIZHAN_VPU_STEP_6_WC_LOAD_AUTH;
                goto teardown;
            }
        }
        if (seg->mem_size > seg->file_size) {
            zizhan_vpu_wc_zero(wc_va + seg->region_offset + seg->file_size,
                               (size_t)(seg->mem_size - seg->file_size));
        }
    }
    zizhan_vpu_fence_seq_cst();

    if (ops->unmap_carveout_wc(ops->context, wc_va, ZIZHAN_VPU_REGION_SIZE) == 0) {
        st->carveout_wc_mapped = 0;
        st->carveout_unmapped_before_auth = 1;
        wc_va = NULL;
    }
    rc = zizhan_vpu_pas_auth_and_reset_checked(st, ops);
    if (rc != ZIZHAN_VPU_OK) {
        st->failed_step = ZIZHAN_VPU_STEP_6_WC_LOAD_AUTH;
        goto teardown;
    }

    /* Step 7: MP_VIDEO_VAR(0, 0x25800000, 0x01000000, 0x24800000) + preset registers & controller boot. */
    st->last_step_reached = ZIZHAN_VPU_STEP_7_CP_AND_PRESET;
    if (ops->mp_video_var(ops->context, ZIZHAN_VPU_CP_START, ZIZHAN_VPU_CP_SIZE,
                          ZIZHAN_VPU_CP_NONPIXEL_START, ZIZHAN_VPU_CP_NONPIXEL_SIZE) != 0) {
        rc = ZIZHAN_VPU_ERR_MP_VIDEO_VAR;
        st->failed_step = ZIZHAN_VPU_STEP_7_CP_AND_PRESET;
        goto teardown;
    }
    if (zizhan_vpu_vidc_preset_and_boot(&ops->vidc_io, req->queue_iova, uc_bytes,
                                        sfr_iova, req->mmio_poll_limit, &st->ctrl_status) != 0) {
        zizhan_vpu_extract_sfr_message((const volatile uint8_t *)(uintptr_t)sfr_va, st->sfr_message);
        rc = ZIZHAN_VPU_ERR_CTRL_BOOT;
        st->failed_step = ZIZHAN_VPU_STEP_7_CP_AND_PRESET;
        goto teardown;
    }
    st->vpu_hw_booted = 1;

    /* Step 8: Send HFI Gen2 HFI_CMD_INIT (0x01000001 + LPDDR5 UBWC_CONFIG) & HFI_PROP_IMAGE_VERSION,
     * ring doorbell, and bounded-poll HFI_SYS_INIT_DONE. */
    st->last_step_reached = ZIZHAN_VPU_STEP_8_HFI_SYS_INIT;
    st->hfi_header_id = 1u;
    st->hfi_packet_id = 1u;
    {
        const uint32_t init_len = zizhan_vpu_hfi_build_sys_init(
            st->cmd_scratch, sizeof(st->cmd_scratch), &st->hfi_header_id, &st->hfi_packet_id);
        if (init_len == 0u || !zizhan_vpu_hfi_validate_message(st->cmd_scratch, init_len) ||
            zizhan_vpu_queue_write(uc_va, st->cmd_scratch, init_len) != 0) {
            rc = ZIZHAN_VPU_ERR_HFI_WRITE;
            st->failed_step = ZIZHAN_VPU_STEP_8_HFI_SYS_INIT;
            goto teardown;
        }
        const uint32_t ver_len = zizhan_vpu_hfi_build_image_version(
            st->cmd_scratch, sizeof(st->cmd_scratch), &st->hfi_header_id, &st->hfi_packet_id);
        if (ver_len == 0u || !zizhan_vpu_hfi_validate_message(st->cmd_scratch, ver_len) ||
            zizhan_vpu_queue_write(uc_va, st->cmd_scratch, ver_len) != 0) {
            rc = ZIZHAN_VPU_ERR_HFI_WRITE;
            st->failed_step = ZIZHAN_VPU_STEP_8_HFI_SYS_INIT;
            goto teardown;
        }
        ops->vidc_io.write32(ops->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);

        ZizhanVpuHfiSysEvent ev;
        zizhan_vpu_mem_zero_local(&ev, sizeof(ev));
        for (uint32_t poll = 0u; ; ++poll) {
            const uint32_t intr = ops->vidc_io.read32(ops->vidc_io.context, ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS);
            if (intr != 0u) {
                ops->vidc_io.write32(ops->vidc_io.context, ZIZHAN_VPU_REG_CPU_CS_A2HSOFTINTCLR, 1u);
            }
            if ((intr & ZIZHAN_VPU_WRAPPER_INTR_A2HWD) != 0u) {
                ev.sys_error = 1;
                ev.error_type = ZIZHAN_HFI_SYS_ERROR_WD_TIMEOUT;
                break;
            }
            for (uint32_t drain = 0u; drain < 8u; ++drain) {
                const int msg_len = zizhan_vpu_queue_read(
                    uc_va, ZIZHAN_IRIS_MSG_Q, st->msg_scratch, sizeof(st->msg_scratch));
                if (msg_len <= 0) {
                    if (msg_len < 0) {
                        ev.sys_error = 1;
                    }
                    break;
                }
                if (zizhan_vpu_hfi_parse_sys_response(st->msg_scratch, (uint32_t)msg_len, &ev) != 0) {
                    ev.sys_error = 1;
                    break;
                }
            }
            if (ev.sys_error || ev.sys_init_failed) {
                break;
            }
            if (ev.sys_init_done && ev.got_version) {
                break;
            }
            if (poll >= req->hfi_poll_limit) {
                break;
            }
            ops->poll_pause_us(ops->context, 5000u);
        }

        if (ev.sys_error || ev.sys_init_failed) {
            st->hfi_error_type = ev.error_type;
            zizhan_vpu_extract_sfr_message((const volatile uint8_t *)(uintptr_t)sfr_va, st->sfr_message);
            rc = ZIZHAN_VPU_ERR_HFI_SYS_ERR;
            st->failed_step = ZIZHAN_VPU_STEP_8_HFI_SYS_INIT;
            goto teardown;
        }
        if (ev.sys_init_done) {
            st->hfi_initialized = 1;
        }
        if (!ev.sys_init_done || !ev.got_version) {
            zizhan_vpu_extract_sfr_message((const volatile uint8_t *)(uintptr_t)sfr_va, st->sfr_message);
            rc = ZIZHAN_VPU_ERR_HFI_TIMEOUT;
            st->failed_step = ZIZHAN_VPU_STEP_8_HFI_SYS_INIT;
            goto teardown;
        }
        zizhan_vpu_mem_copy_local(st->summary.fw_version, ev.fw_version, sizeof(st->summary.fw_version));
    }

    if (ops->run_session) {
        st->last_step_reached = ZIZHAN_VPU_STEP_8B_SESSION;
        if (ops->run_session(ops->context, uc_va,
                             (const volatile uint8_t *)(uintptr_t)sfr_va,
                             &st->hfi_header_id, &st->hfi_packet_id) != 0) {
            zizhan_vpu_extract_sfr_message((const volatile uint8_t *)(uintptr_t)sfr_va, st->sfr_message);
            rc = ZIZHAN_VPU_ERR_HFI_SESSION;
            st->failed_step = ZIZHAN_VPU_STEP_8B_SESSION;
            goto teardown;
        }
    }

    /* Step 9: Record PASS (firmware version & capability summary). */
    st->last_step_reached = ZIZHAN_VPU_STEP_9_RECORD_PASS;
    st->summary.pas_id = ZIZHAN_VPU_PAS_ID;
    st->summary.queue_iova = req->queue_iova;
    st->summary.ctrl_status = st->ctrl_status;
    st->summary.ubwc_max_channels = ZIZHAN_VPU_UBWC_MAX_CHANNELS;
    st->summary.ubwc_mal_length = ZIZHAN_VPU_UBWC_MAL_LENGTH;
    st->summary.ubwc_hbb = ZIZHAN_VPU_UBWC_HBB;
    st->summary.max_width = 1920u;
    st->summary.max_height = 1088u;
    st->summary.max_fps = 60u;
    if (ops->record_pass) {
        if (ops->record_pass(ops->context, &st->summary) != 0) {
            rc = ZIZHAN_VPU_ERR_RECORD_PASS;
            st->failed_step = ZIZHAN_VPU_STEP_9_RECORD_PASS;
            goto teardown;
        }
    }
    st->probe_passed = 1;

teardown:
    /* Step 10: Unconditional strict firmware unload & two-phase power-off sequence (aligned with
     * Xiaomi SM8475 msm_vidc_iris2.c / Linux iris_core.c / UniXNU-sheng IrisCore.c):
     *   10a. Emergency Write-Combine carveout unmap (if Step 6 failed mid-copy);
     *   10b. PAS_SHUTDOWN(9) FIRST while controller clocks & NOCs are active (NEVER send runtime
     *        HFI_CMD_POWER_COLLAPSE or isolate NOCs into LPI before TZ PAS_SHUTDOWN(9));
     *   10c. Two-phase power-off:
     *        - Phase 1 (Hardware Core, MVS0): if WRAPPER_CORE_POWER_STATUS BIT(1) != 0, quiesce
     *          4x VCODEC_SS_IDLE0..3 + MVP_NOC_RESET + AHB_BRIDGE_SYNC_RESET, then gate MVS0_CBCR
     *          & collapse MVS0_GDSCR;
     *        - Phase 2 (Controller, MVS0C): CPU_CS_X2RPMH=0x3 + AON/CPU NOC LPI + Debug Bridge LPI
     *          (0x7 -> 0x0) + QNS4PDXFIFO_RST, then gate MVS0C_CBCR/AXI0, park RCG on BI_TCXO,
     *          stop PLL0 & collapse MVS0C_GDSCR;
     *   10d. APPS SMMU CB & queue unmap under smmu_lease_lock (quarantining on disable failure);
     *   10e. Restore shared APSS DRV2 RPMh rails to non-zero init floors. */
    if (st->probe_passed) {
        st->last_step_reached = ZIZHAN_VPU_STEP_10_TEARDOWN;
    }
    {
        const int need_vidc_quiesce = (st->vpu_hw_booted != 0 || st->pas_running != 0) ? 1 : 0;
        st->hfi_initialized = 0;

        /* 10a. Unmap Write-Combine carveout if Step 6 failed while still mapped */
        if (st->carveout_wc_mapped && wc_va) {
            if (ops->unmap_carveout_wc(ops->context, wc_va, ZIZHAN_VPU_REGION_SIZE) == 0) {
                st->carveout_wc_mapped = 0;
                wc_va = NULL;
            } else {
                st->teardown_rc = ZIZHAN_VPU_ERR_TEARDOWN;
            }
        }

        /* 10b. PAS_SHUTDOWN(9) FIRST while controller clocks & NOCs are active */
        if (st->pas_initialized) {
            int64_t x0 = -1LL;
            int shut_rc = ops->pas_shutdown(ops->context, ZIZHAN_VPU_PAS_ID, &x0);
            if (shut_rc != 0 &&
                (x0 == ZIZHAN_VPU_PAS_SHUTDOWN_BUSY_X0 || x0 == ZIZHAN_VPU_PAS_SHUTDOWN_RETRY_X0)) {
                ops->poll_pause_us(ops->context, 50000u);
                shut_rc = ops->pas_shutdown(ops->context, ZIZHAN_VPU_PAS_ID, &x0);
            }
            st->pas_shutdown_x0 = x0;
            if (shut_rc != 0) {
                st->teardown_rc = ZIZHAN_VPU_ERR_TEARDOWN;
            }
            st->pas_running = 0;
            st->pas_initialized = 0;
        }

        /* 10c. Two-phase hardware core (MVS0) -> controller wrapper (MVS0C) power-off */
        if (st->clocks_enabled) {
            if (need_vidc_quiesce) {
                if (zizhan_vpu_vidc_core_power_off_phase1(&ops->vidc_io, ZIZHAN_VPU_VPP_PIPES,
                                                          req->mmio_poll_limit) != 0) {
                    st->teardown_rc = ZIZHAN_VPU_ERR_TEARDOWN;
                }
            }
            if (zizhan_vpu_mvs0_core_clocks_off(&ops->videocc_io, req->mmio_poll_limit) != 0) {
                st->teardown_rc = ZIZHAN_VPU_ERR_TEARDOWN;
            }
            if (need_vidc_quiesce) {
                if (zizhan_vpu_vidc_ctrl_power_off_phase2(&ops->vidc_io, req->mmio_poll_limit) != 0) {
                    st->teardown_rc = ZIZHAN_VPU_ERR_TEARDOWN;
                }
            }
            if (zizhan_vpu_mvs0c_ctrl_clocks_off(&ops->gcc_io, &ops->videocc_io,
                                                 req->mmio_poll_limit) != 0) {
                st->teardown_rc = ZIZHAN_VPU_ERR_TEARDOWN;
            }
            st->vpu_hw_booted = 0;
            st->clocks_enabled = 0;
        } else {
            st->vpu_hw_booted = 0;
        }

        /* 10d. Teardown APPS SMMU CB & queue pages under pong_smmu_lease_lock */
        if (st->smmu_mapped) {
            if (ops->smmu_lease_lock(ops->context) == 0) {
                st->smmu_lock_held = 1;
                if (ops->smmu_unmap_queues(ops->context) != 0) {
                    st->teardown_rc = ZIZHAN_VPU_ERR_TEARDOWN;
                    st->smmu_quarantined = 1;
                } else {
                    st->smmu_mapped = 0;
                }
                ops->smmu_lease_unlock(ops->context);
                st->smmu_lock_held = 0;
            } else {
                st->teardown_rc = ZIZHAN_VPU_ERR_TEARDOWN;
                st->smmu_quarantined = 1;
            }
        }

        /* 10e. Restore shared APSS DRV2 RPMh rails to non-zero init floors */
        if (st->rpmh_votes_held) {
            if (ops->rpmh_vote(ops->context, 0) != 0) {
                st->teardown_rc = ZIZHAN_VPU_ERR_TEARDOWN;
            } else {
                st->rpmh_votes_held = 0;
            }
        }
    }

    if (rc == ZIZHAN_VPU_OK && st->teardown_rc != 0) {
        st->probe_passed = 0;
        st->failed_step = ZIZHAN_VPU_STEP_10_TEARDOWN;
        rc = ZIZHAN_VPU_ERR_TEARDOWN;
    }
    st->result_code = rc;
    return rc;
}

/* =========================================================================
 * 8. VPU-01a Dynamic Power Gating & 1080p Decode Resource Budget Policy
 * ========================================================================= */

#define ZIZHAN_VPU_AUTOSUSPEND_MS           1500u
#define ZIZHAN_VPU_MAX_SESSIONS             8u

#define ZIZHAN_VPU_MIN_DIM                  64u
#define ZIZHAN_VPU_MAX_WIDTH                1920u
#define ZIZHAN_VPU_MAX_HEIGHT               1088u
#define ZIZHAN_VPU_MAX_FPS                  60u
#define ZIZHAN_VPU_MAX_DPB_FRAMES           16u
#define ZIZHAN_VPU_SCRATCH_1080P_BYTES      (12u * 1024u * 1024u)
#define ZIZHAN_VPU_MAX_SESSION_BYTES        (64u * 1024u * 1024u)
#define ZIZHAN_VPU_MAX_TOTAL_BUDGET_BYTES   (192u * 1024u * 1024u)

enum ZizhanVpuPmAction {
    ZIZHAN_VPU_PM_ACT_REJECT_LIMIT = -2,
    ZIZHAN_VPU_PM_ACT_REJECT_SLEEPING = -1,
    ZIZHAN_VPU_PM_ACT_NONE = 0,
    ZIZHAN_VPU_PM_ACT_POWER_ON = 1,
    ZIZHAN_VPU_PM_ACT_POWER_OFF = 2
};

typedef struct {
    uint32_t active_sessions;
    uint32_t autosuspend_delay_ms;
    int powered;
    int system_sleeping;
    int suspended_for_sleep;
    int idle_timer_armed;
    uint64_t last_idle_ms;
    uint64_t idle_deadline_ms;
    uint32_t power_on_count;
    uint32_t autosuspend_count;
    uint32_t sleep_force_suspend_count;
} ZizhanVpuPmState;

ZIZHAN_VPU_INLINE void zizhan_vpu_pm_init(ZizhanVpuPmState *pm, uint32_t autosuspend_ms) {
    if (!pm) {
        return;
    }
    zizhan_vpu_mem_zero_local(pm, sizeof(*pm));
    pm->autosuspend_delay_ms = (autosuspend_ms != 0u) ? autosuspend_ms : ZIZHAN_VPU_AUTOSUSPEND_MS;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_pm_rpmh_votes_wanted(const ZizhanVpuPmState *pm) {
    if (!pm) {
        return 0;
    }
    return (pm->powered != 0 && pm->system_sleeping == 0) ? 1 : 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_pm_acquire(ZizhanVpuPmState *pm, uint64_t now_ms) {
    (void)now_ms;
    if (!pm) {
        return ZIZHAN_VPU_PM_ACT_REJECT_LIMIT;
    }
    if (pm->system_sleeping) {
        return ZIZHAN_VPU_PM_ACT_REJECT_SLEEPING;
    }
    if (pm->active_sessions >= ZIZHAN_VPU_MAX_SESSIONS) {
        return ZIZHAN_VPU_PM_ACT_REJECT_LIMIT;
    }
    ++pm->active_sessions;
    pm->idle_timer_armed = 0;
    if (!pm->powered) {
        pm->powered = 1;
        ++pm->power_on_count;
        return ZIZHAN_VPU_PM_ACT_POWER_ON;
    }
    return ZIZHAN_VPU_PM_ACT_NONE;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_pm_release(ZizhanVpuPmState *pm, uint64_t now_ms) {
    if (!pm || pm->active_sessions == 0u) {
        return ZIZHAN_VPU_PM_ACT_NONE;
    }
    --pm->active_sessions;
    if (pm->active_sessions == 0u && pm->powered) {
        if (pm->system_sleeping) {
            pm->powered = 0;
            pm->idle_timer_armed = 0;
            return ZIZHAN_VPU_PM_ACT_POWER_OFF;
        }
        pm->idle_timer_armed = 1;
        pm->last_idle_ms = now_ms;
        pm->idle_deadline_ms = (now_ms <= UINT64_MAX - pm->autosuspend_delay_ms)
                                   ? (now_ms + pm->autosuspend_delay_ms)
                                   : UINT64_MAX;
    }
    return ZIZHAN_VPU_PM_ACT_NONE;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_pm_poll_idle(ZizhanVpuPmState *pm, uint64_t now_ms) {
    if (!pm || !pm->powered || pm->active_sessions != 0u || !pm->idle_timer_armed) {
        return ZIZHAN_VPU_PM_ACT_NONE;
    }
    if (now_ms >= pm->idle_deadline_ms) {
        pm->powered = 0;
        pm->idle_timer_armed = 0;
        ++pm->autosuspend_count;
        return ZIZHAN_VPU_PM_ACT_POWER_OFF;
    }
    return ZIZHAN_VPU_PM_ACT_NONE;
}

/* ZizhanSleep entry preemption: forces immediate VPU power-off & drops RPMh votes to 0 even if
 * sessions are open or idle autosuspend is still pending. */
ZIZHAN_VPU_INLINE int zizhan_vpu_pm_on_system_sleep(ZizhanVpuPmState *pm) {
    if (!pm) {
        return ZIZHAN_VPU_PM_ACT_NONE;
    }
    pm->system_sleeping = 1;
    pm->idle_timer_armed = 0;
    if (pm->powered) {
        pm->powered = 0;
        pm->suspended_for_sleep = 1;
        ++pm->sleep_force_suspend_count;
        return ZIZHAN_VPU_PM_ACT_POWER_OFF;
    }
    return ZIZHAN_VPU_PM_ACT_NONE;
}

/* On ZizhanSleep wake, keeps VPU powered OFF (0 mW) until an active session submits work on demand. */
ZIZHAN_VPU_INLINE int zizhan_vpu_pm_on_system_wake(ZizhanVpuPmState *pm) {
    if (!pm) {
        return ZIZHAN_VPU_PM_ACT_NONE;
    }
    pm->system_sleeping = 0;
    return ZIZHAN_VPU_PM_ACT_NONE;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_pm_ensure_awake_for_work(ZizhanVpuPmState *pm) {
    if (!pm || pm->active_sessions == 0u) {
        return ZIZHAN_VPU_PM_ACT_REJECT_LIMIT;
    }
    if (pm->system_sleeping) {
        return ZIZHAN_VPU_PM_ACT_REJECT_SLEEPING;
    }
    if (!pm->powered) {
        pm->powered = 1;
        pm->suspended_for_sleep = 0;
        ++pm->power_on_count;
        return ZIZHAN_VPU_PM_ACT_POWER_ON;
    }
    return ZIZHAN_VPU_PM_ACT_NONE;
}

enum ZizhanVpuDecodeVerdict {
    ZIZHAN_VPU_DECODE_ALLOW_HW = 0,
    ZIZHAN_VPU_DECODE_FALLBACK_SW_RES = 1,
    ZIZHAN_VPU_DECODE_FALLBACK_SW_FPS = 2,
    ZIZHAN_VPU_DECODE_FALLBACK_SW_DPB = 3,
    ZIZHAN_VPU_DECODE_FALLBACK_SW_CODEC = 4
};

ZIZHAN_VPU_INLINE uint64_t zizhan_vpu_estimate_session_bytes(uint32_t width, uint32_t height,
                                                             uint32_t bit_depth, uint32_t dpb_frames) {
    if (width == 0u || height == 0u || width > 16384u || height > 16384u || dpb_frames > 64u) {
        return UINT64_MAX;
    }
    const uint64_t stride = ((uint64_t)width + 127ULL) & ~127ULL;
    const uint64_t scanlines = ((uint64_t)height + 31ULL) & ~31ULL;
    const uint64_t bytes_per_sample = (bit_depth > 8u) ? 2ULL : 1ULL;
    const uint64_t raw_nv12 = ((stride * scanlines * 3ULL) / 2ULL) * bytes_per_sample;
    const uint64_t frame_aligned = (raw_nv12 + 4095ULL) & ~4095ULL;
    const uint64_t eff_dpb = (dpb_frames == 0u) ? 8ULL : (uint64_t)dpb_frames;
    const uint64_t scratch = (width > ZIZHAN_VPU_MAX_WIDTH || height > ZIZHAN_VPU_MAX_HEIGHT)
                                 ? (84ULL * 1024ULL * 1024ULL)
                                 : (uint64_t)ZIZHAN_VPU_SCRATCH_1080P_BYTES;
    return eff_dpb * frame_aligned + scratch;
}

/* VPU-01a first-phase hardware decode admission gate:
 * Allows H.264/HEVC <= 1920x1088 @ 60fps within DPB/RAM budget; gracefully returns SW fallback
 * for 4K / high-FPS / oversized DPB streams so 9728 MiB managed RAM is never exhausted. */
ZIZHAN_VPU_INLINE int zizhan_vpu_check_decode_budget(uint32_t codec, uint32_t width, uint32_t height,
                                                     uint32_t fps, uint32_t bit_depth,
                                                     uint32_t dpb_frames, uint64_t active_vpu_bytes,
                                                     uint64_t *est_session_bytes_out) {
    const uint64_t est = zizhan_vpu_estimate_session_bytes(width, height, bit_depth, dpb_frames);
    if (est_session_bytes_out) {
        *est_session_bytes_out = est;
    }
    if ((codec != ZIZHAN_HFI_CODEC_DECODE_AVC && codec != ZIZHAN_HFI_CODEC_DECODE_HEVC) ||
        (bit_depth != 8u && bit_depth != 10u)) {
        return ZIZHAN_VPU_DECODE_FALLBACK_SW_CODEC;
    }
    if (width < ZIZHAN_VPU_MIN_DIM || width > ZIZHAN_VPU_MAX_WIDTH ||
        height < ZIZHAN_VPU_MIN_DIM || height > ZIZHAN_VPU_MAX_HEIGHT) {
        return ZIZHAN_VPU_DECODE_FALLBACK_SW_RES;
    }
    if (fps == 0u || fps > ZIZHAN_VPU_MAX_FPS) {
        return ZIZHAN_VPU_DECODE_FALLBACK_SW_FPS;
    }
    if (dpb_frames == 0u || dpb_frames > ZIZHAN_VPU_MAX_DPB_FRAMES ||
        est > (uint64_t)ZIZHAN_VPU_MAX_SESSION_BYTES ||
        active_vpu_bytes > (uint64_t)ZIZHAN_VPU_MAX_TOTAL_BUDGET_BYTES ||
        est > (uint64_t)ZIZHAN_VPU_MAX_TOTAL_BUDGET_BYTES - active_vpu_bytes) {
        return ZIZHAN_VPU_DECODE_FALLBACK_SW_DPB;
    }
    return ZIZHAN_VPU_DECODE_ALLOW_HW;
}

#ifdef __cplusplus
} /* extern "C" */
#endif

#endif /* ZIZHAN_VPU_PLAN_H */
