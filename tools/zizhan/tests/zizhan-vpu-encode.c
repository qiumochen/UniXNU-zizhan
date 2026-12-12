/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host ASan/UBSan test suite for Phase 5 VPU-ENC-A (ZizhanVpuEncodePlan.h).
 * Verifies SM8475 VPU2 buffer sizing, guard-spaced IOVA disjointness, NV12 solid generator,
 * Annex-B encoder output validator, and a strict mock HFI encoder firmware enforcing:
 *   - internal buffers before START
 *   - BITSTREAM/RAW data buffers ONLY after START
 *   - DRAIN strictly on PORT_RAW (rejecting PORT_BITSTREAM)
 *   - ordered STOP(RAW) -> STOP(BITSTREAM) -> RELEASE(ARP) -> CLOSE. */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ZizhanVpuEncodePlan.h"

typedef struct {
    volatile uint8_t *uc_va;
    volatile uint8_t *enc_backing;
    const ZizhanVpuEncodeLayout *layout;
    int opened;
    int bs_started;
    int raw_started;
    int saw_color_fmt;
    int saw_raw_res;
    int saw_bs_res;
    int saw_crop_bs;
    int saw_arp;
    int saw_bin;
    int saw_comv;
    int saw_non_comv;
    int saw_line;
    int saw_dpb;
    uint32_t dpb_queued_count;
    uint32_t dpb_seen_iova[ZIZHAN_VPU_ENC_DPB_SLOTS];
    int saw_sub_pic_type;
    int bs_queued;
    int raw_queued;
    int saw_drain_raw;
    int drain_before_raw_done;
    int defer_fbd_until_drain;
    uint64_t pending_timestamp;
    struct zizhan_hfi_buffer pending_raw;
    int saw_stop_raw;
    int saw_stop_bs;
    int saw_arp_release;
    int closed;
    int protocol_error;
    int inject_fw_error;
    uint32_t fw_hdr_id;
    uint32_t fw_pkt_id;
} MockEncFw;

/* Helper: push a message into the firmware->host MSG_Q (queue index 1). */
static void mock_fw_push_msg(volatile uint8_t *uc_va, const uint8_t *msg, uint32_t msg_bytes) {
    volatile struct qcom_iris_queue_table *tbl =
        (volatile struct qcom_iris_queue_table *)(uintptr_t)uc_va;
    volatile struct qcom_iris_queue_header *h = &tbl->q_hdr[ZIZHAN_IRIS_MSG_Q];
    const uint32_t q_size = ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE;
    const uint32_t q_words = q_size / 4u;
    const uint32_t words = (msg_bytes + 3u) / 4u;
    uint32_t w_idx = h->write_idx;
    const uint32_t r_idx = h->read_idx;
    assert(q_words > words);
    volatile uint8_t *ring = uc_va + zizhan_vpu_queue_offset(ZIZHAN_IRIS_MSG_Q);
    for (uint32_t i = 0u; i < msg_bytes; ++i) {
        const uint32_t byte_pos = ((w_idx * 4u) + i) % q_size;
        ring[byte_pos] = msg[i];
    }
    w_idx = (w_idx + words) % q_words;
    assert(w_idx != r_idx);
    h->write_idx = w_idx;
}

static void mock_fw_reply(MockEncFw *fw, uint32_t sid, uint32_t type, uint32_t flags,
                          uint32_t pinfo, uint32_t port, const void *pl, uint32_t pl_len) {
    uint8_t msg[256];
    const uint32_t n = zizhan_vpu_hfi_build_single_pkt(
        msg, sizeof(msg), sid, &fw->fw_hdr_id, &fw->fw_pkt_id,
        type, flags, pinfo, port, (const uint8_t *)pl, pl_len);
    assert(n > 0u);
    mock_fw_push_msg(fw->uc_va, msg, n);
}

/* Drain CMD_Q (queue index 0) as the simulated Xtensa firmware whenever the host rings doorbell. */
static void mock_fw_step(MockEncFw *fw) {
    volatile struct qcom_iris_queue_table *tbl =
        (volatile struct qcom_iris_queue_table *)(uintptr_t)fw->uc_va;
    volatile struct qcom_iris_queue_header *h = &tbl->q_hdr[ZIZHAN_IRIS_CMD_Q];
    const uint32_t q_size = ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE;
    const uint32_t q_words = q_size / 4u;
    volatile uint8_t *ring = fw->uc_va + zizhan_vpu_queue_offset(ZIZHAN_IRIS_CMD_Q);

    while (1) {
        uint32_t r_idx = h->read_idx;
        const uint32_t w_idx = h->write_idx;
        if (r_idx == w_idx) {
            break;
        }
        uint8_t hdr4[4];
        for (uint32_t i = 0u; i < 4u; ++i) {
            hdr4[i] = ring[(r_idx * 4u + i) % q_size];
        }
        const uint32_t msg_bytes = zizhan_vpu_le32_get(hdr4);
        assert(msg_bytes >= 16u && msg_bytes <= 512u);
        uint8_t msg[512];
        for (uint32_t i = 0u; i < msg_bytes; ++i) {
            msg[i] = ring[(r_idx * 4u + i) % q_size];
        }
        const uint32_t words = (msg_bytes + 3u) / 4u;
        r_idx = (r_idx + words) % q_words;
        h->read_idx = r_idx;

        uint32_t off = 32u;
        while (off + 32u <= msg_bytes) {
            const uint32_t p_size = zizhan_vpu_le32_get(msg + off + 0u);
            assert(p_size >= 32u && off + p_size <= msg_bytes);
            const uint32_t p_type = zizhan_vpu_le32_get(msg + off + 4u);
            const uint32_t p_port = zizhan_vpu_le32_get(msg + off + 16u);
            const uint8_t *pl = msg + off + 32u;
            const uint32_t pl_len = p_size - 32u;

            if (p_type == ZIZHAN_HFI_CMD_OPEN) {
                fw->opened = 1;
                if (fw->inject_fw_error) {
                    mock_fw_reply(fw, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_ERROR_INVALID_STATE,
                                  ZIZHAN_HFI_FW_FLAGS_SYSTEM_ERROR, ZIZHAN_HFI_PAYLOAD_NONE,
                                  ZIZHAN_HFI_PORT_NONE, NULL, 0u);
                } else {
                    mock_fw_reply(fw, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_OPEN,
                                  0u, ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_NONE, NULL, 0u);
                }
            } else if (p_type == ZIZHAN_HFI_PROP_COLOR_FORMAT && p_port == ZIZHAN_HFI_PORT_RAW) {
                fw->saw_color_fmt = 1;
            } else if (p_type == ZIZHAN_HFI_PROP_RAW_RESOLUTION && p_port == ZIZHAN_HFI_PORT_RAW) {
                fw->saw_raw_res = 1;
            } else if (p_type == ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION && p_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                fw->saw_bs_res = 1;
            } else if (p_type == ZIZHAN_HFI_PROP_CROP_OFFSETS && p_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                fw->saw_crop_bs = 1;
            } else if (p_type == ZIZHAN_HFI_CMD_SUBSCRIBE_MODE) {
                fw->saw_sub_pic_type = 1;
            } else if (p_type == ZIZHAN_HFI_CMD_BUFFER && pl_len >= 64u) {
                struct zizhan_hfi_buffer b;
                zizhan_vpu_hfi_decode_buffer(pl, &b);
                if (b.type == ZIZHAN_HFI_BUFFER_ARP) {
                    if ((b.flags & ZIZHAN_HFI_BUF_HOST_FLAG_RELEASE) != 0u) {
                        fw->saw_arp_release = 1;
                    } else {
                        fw->saw_arp = 1;
                    }
                } else if (b.type == ZIZHAN_HFI_BUFFER_BIN) {
                    fw->saw_bin = 1;
                } else if (b.type == ZIZHAN_HFI_BUFFER_COMV) {
                    fw->saw_comv = 1;
                } else if (b.type == ZIZHAN_HFI_BUFFER_NON_COMV) {
                    fw->saw_non_comv = 1;
                } else if (b.type == ZIZHAN_HFI_BUFFER_LINE) {
                    fw->saw_line = 1;
                } else if (b.type == ZIZHAN_HFI_BUFFER_DPB) {
                    if (b.index >= ZIZHAN_VPU_ENC_DPB_SLOTS ||
                        b.buffer_size != zizhan_vpu_enc_dpb_frame_size(fw->layout->width, fw->layout->height)) {
                        fw->protocol_error = 1;
                    } else {
                        fw->dpb_seen_iova[b.index] = b.base_address;
                    }
                    fw->dpb_queued_count++;
                    if (fw->dpb_queued_count == ZIZHAN_VPU_ENC_DPB_SLOTS) {
                        fw->saw_dpb = 1;
                    }
                } else if (b.type == ZIZHAN_HFI_BUFFER_BITSTREAM) {
                    if (!fw->bs_started) {
                        fw->protocol_error = 1;
                    }
                    fw->bs_queued++;
                } else if (b.type == ZIZHAN_HFI_BUFFER_RAW) {
                    if (!fw->raw_started || fw->bs_queued == 0 || fw->saw_drain_raw) {
                        fw->protocol_error = 1;
                    }
                    fw->raw_queued++;
                    if (fw->defer_fbd_until_drain) {
                        fw->pending_raw = b;
                        fw->pending_timestamp = b.timestamp;
                    } else {
                        /* Copy canonical 106-byte 128x128 H.264 Annex-B IDR into bitstream[0] */
                        volatile uint8_t *dst = fw->enc_backing + fw->layout->bitstream[0].backing_offset;
                        for (size_t k = 0u; k < sizeof(kZizhanVpuH264Idr128x128); ++k) {
                            dst[k] = kZizhanVpuH264Idr128x128[k];
                        }
                        /* Emit EBD (PORT_RAW), PICTURE_TYPE (IDR=1), and FBD (PORT_BITSTREAM) */
                        uint8_t ebd_raw[64];
                        zizhan_vpu_hfi_encode_buffer(ebd_raw, &b);
                        mock_fw_reply(fw, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_BUFFER, 0u,
                                      ZIZHAN_HFI_PAYLOAD_STRUCTURE, ZIZHAN_HFI_PORT_RAW, ebd_raw, 64u);

                        uint8_t pic_raw[4];
                        zizhan_vpu_le32_put(pic_raw, ZIZHAN_HFI_PICTURE_IDR);
                        mock_fw_reply(fw, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_PROP_PICTURE_TYPE, 0u,
                                      ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, pic_raw, 4u);

                        struct zizhan_hfi_buffer fbd;
                        memset(&fbd, 0, sizeof(fbd));
                        fbd.type = ZIZHAN_HFI_BUFFER_BITSTREAM;
                        fbd.index = 0u;
                        fbd.base_address = fw->layout->bitstream[0].iova;
                        fbd.buffer_size = fw->layout->bitstream[0].alloc_bytes;
                        fbd.data_offset = 0u;
                        fbd.data_size = (uint32_t)sizeof(kZizhanVpuH264Idr128x128);
                        fbd.timestamp = b.timestamp;
                        uint8_t fbd_raw[64];
                        zizhan_vpu_hfi_encode_buffer(fbd_raw, &fbd);
                        mock_fw_reply(fw, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_BUFFER, 0u,
                                      ZIZHAN_HFI_PAYLOAD_STRUCTURE, ZIZHAN_HFI_PORT_BITSTREAM, fbd_raw, 64u);
                    }
                }
            } else if (p_type == ZIZHAN_HFI_CMD_START) {
                if (p_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                    if (!fw->saw_bs_res || !fw->saw_crop_bs || !fw->saw_arp ||
                        !fw->saw_bin || !fw->saw_comv || !fw->saw_non_comv || !fw->saw_line || !fw->saw_dpb) {
                        fw->protocol_error = 1;
                    }
                    fw->bs_started = 1;
                    mock_fw_reply(fw, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_START, 0u,
                                  ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u);
                } else if (p_port == ZIZHAN_HFI_PORT_RAW) {
                    if (!fw->saw_color_fmt || !fw->saw_raw_res) {
                        fw->protocol_error = 1;
                    }
                    fw->raw_started = 1;
                    mock_fw_reply(fw, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_START, 0u,
                                  ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u);
                }
            } else if (p_type == ZIZHAN_HFI_CMD_DRAIN) {
                if (p_port != ZIZHAN_HFI_PORT_RAW) {
                    fw->protocol_error = 1; /* venc_c2Drain strictly requires PORT_RAW! */
                }
                if (fw->raw_queued == 0) {
                    fw->drain_before_raw_done = 1;
                }
                fw->saw_drain_raw = 1;
                if (fw->defer_fbd_until_drain && fw->raw_queued > 0) {
                    volatile uint8_t *dst = fw->enc_backing + fw->layout->bitstream[0].backing_offset;
                    for (size_t k = 0u; k < sizeof(kZizhanVpuH264Idr128x128); ++k) {
                        dst[k] = kZizhanVpuH264Idr128x128[k];
                    }
                    uint8_t ebd_raw[64];
                    zizhan_vpu_hfi_encode_buffer(ebd_raw, &fw->pending_raw);
                    mock_fw_reply(fw, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_BUFFER, 0u,
                                  ZIZHAN_HFI_PAYLOAD_STRUCTURE, ZIZHAN_HFI_PORT_RAW, ebd_raw, 64u);

                    uint8_t pic_raw[4];
                    zizhan_vpu_le32_put(pic_raw, ZIZHAN_HFI_PICTURE_IDR);
                    mock_fw_reply(fw, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_PROP_PICTURE_TYPE, 0u,
                                  ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, pic_raw, 4u);

                    struct zizhan_hfi_buffer fbd;
                    memset(&fbd, 0, sizeof(fbd));
                    fbd.type = ZIZHAN_HFI_BUFFER_BITSTREAM;
                    fbd.index = 0u;
                    fbd.base_address = fw->layout->bitstream[0].iova;
                    fbd.buffer_size = fw->layout->bitstream[0].alloc_bytes;
                    fbd.data_offset = 0u;
                    fbd.data_size = (uint32_t)sizeof(kZizhanVpuH264Idr128x128);
                    fbd.flags = ZIZHAN_HFI_BUF_FW_FLAG_LAST;
                    fbd.timestamp = fw->pending_timestamp;
                    uint8_t fbd_raw[64];
                    zizhan_vpu_hfi_encode_buffer(fbd_raw, &fbd);
                    mock_fw_reply(fw, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_BUFFER, 0u,
                                  ZIZHAN_HFI_PAYLOAD_STRUCTURE, ZIZHAN_HFI_PORT_BITSTREAM, fbd_raw, 64u);
                }
                mock_fw_reply(fw, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_DRAIN, 0u,
                              ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u);
            } else if (p_type == ZIZHAN_HFI_CMD_STOP) {
                if (p_port == ZIZHAN_HFI_PORT_RAW) {
                    fw->saw_stop_raw = 1;
                    mock_fw_reply(fw, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_STOP, 0u,
                                  ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u);
                } else if (p_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                    fw->saw_stop_bs = 1;
                    mock_fw_reply(fw, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_STOP, 0u,
                                  ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u);
                }
            } else if (p_type == ZIZHAN_HFI_CMD_CLOSE) {
                fw->closed = 1;
                mock_fw_reply(fw, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_CLOSE, 0u,
                              ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_NONE, NULL, 0u);
            }
            off += p_size;
        }
    }
}

static uint32_t mock_vidc_read(void *ctx, uint32_t off) {
    (void)ctx;
    (void)off;
    return 0u;
}

static void mock_vidc_write(void *ctx, uint32_t off, uint32_t val) {
    MockEncFw *fw = (MockEncFw *)ctx;
    if (off == ZIZHAN_VPU_REG_CPU_IC_SOFTINT && (val & 1u) != 0u) {
        mock_fw_step(fw);
    }
}

static void mock_delay_us(void *ctx, uint32_t us) {
    (void)ctx;
    (void)us;
}

static void test_buffer_sizing_and_layout(void) {
    ZizhanVpuEncodeLayout ly128, ly1080_avc, ly1080_hevc;
    assert(zizhan_vpu_enc_layout_init(&ly128, ZIZHAN_VPU_ENC_IOVA_BASE,
                                      ZIZHAN_HFI_CODEC_ENCODE_AVC, 128u, 128u) == ZIZHAN_VPU_ENC_OK);
    assert(zizhan_vpu_enc_layout_valid(&ly128, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE,
                                       ZIZHAN_VPU_DEC_IOVA_BASE, ZIZHAN_VPU_DEC_IOVA_BASE + 0x00800000u));
    /* 128x128 total backing must be compact (~2.4..3.5 MiB) */
    assert(ly128.total_backing_bytes >= 2u * 1024u * 1024u &&
           ly128.total_backing_bytes <= 4u * 1024u * 1024u);

    /* Reject overlapping UC_REGION or decode window */
    assert(!zizhan_vpu_enc_layout_valid(&ly128, ZIZHAN_VPU_ENC_IOVA_BASE, 0x100000u, 0u, 0u));
    assert(!zizhan_vpu_enc_layout_valid(&ly128, 0u, 0u, ZIZHAN_VPU_ENC_IOVA_BASE, ZIZHAN_VPU_ENC_IOVA_BASE + 0x10000u));

    /* 1080p AVC & HEVC fit well inside single 384 MiB session IOVA window */
    assert(zizhan_vpu_enc_layout_init(&ly1080_avc, ZIZHAN_VPU_ENC_IOVA_BASE,
                                      ZIZHAN_HFI_CODEC_ENCODE_AVC, 1920u, 1080u) == ZIZHAN_VPU_ENC_OK);
    assert(zizhan_vpu_enc_layout_init(&ly1080_hevc, ZIZHAN_VPU_ENC_IOVA_BASE,
                                      ZIZHAN_HFI_CODEC_ENCODE_HEVC, 1920u, 1080u) == ZIZHAN_VPU_ENC_OK);
    assert(ly1080_avc.total_backing_bytes < 64u * 1024u * 1024u);
    assert(ly1080_hevc.total_backing_bytes < 64u * 1024u * 1024u);

    /* Invalid args rejected */
    assert(zizhan_vpu_enc_layout_init(&ly128, ZIZHAN_VPU_ENC_IOVA_BASE,
                                      ZIZHAN_HFI_CODEC_ENCODE_AVC, 129u, 128u) == ZIZHAN_VPU_ENC_ERR_ARG);
    assert(zizhan_vpu_enc_layout_init(&ly128, ZIZHAN_VPU_ENC_IOVA_BASE,
                                      ZIZHAN_HFI_CODEC_ENCODE_AVC, 3840u, 2160u) == ZIZHAN_VPU_ENC_ERR_ARG);
}

static void test_annexb_validator(void) {
    assert(zizhan_vpu_h264_enc_bitstream_valid(kZizhanVpuH264Idr128x128, sizeof(kZizhanVpuH264Idr128x128)) == 1);
    uint8_t bad[32];
    memset(bad, 0, sizeof(bad));
    assert(zizhan_vpu_h264_enc_bitstream_valid(bad, sizeof(bad)) == 0);
    /* Missing IDR should fail */
    assert(zizhan_vpu_h264_enc_bitstream_valid(kZizhanVpuH264Idr128x128, 34u) == 0);
}

typedef struct {
    unsigned count;
    const char *names[16];
} StepLog;

static void mock_step_cb(void *ctx, const char *step, uint32_t detail) {
    (void)detail;
    StepLog *sl = (StepLog *)ctx;
    if (sl && sl->count < 16u) {
        sl->names[sl->count++] = step;
    }
}

static void test_probe5_state_machine(void) {
    ZizhanVpuEncodeLayout ly;
    assert(zizhan_vpu_enc_layout_init(&ly, ZIZHAN_VPU_ENC_IOVA_BASE,
                                      ZIZHAN_HFI_CODEC_ENCODE_AVC, 128u, 128u) == ZIZHAN_VPU_ENC_OK);
    uint8_t *uc = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
    uint8_t *backing = (uint8_t *)calloc(1u, ly.total_backing_bytes);
    assert(uc != NULL && backing != NULL);
    zizhan_vpu_queues_init(uc, ZIZHAN_VPU_IOVA_BASE, NULL);

    MockEncFw fw;
    memset(&fw, 0, sizeof(fw));
    fw.uc_va = uc;
    fw.enc_backing = backing;
    fw.layout = &ly;
    fw.fw_hdr_id = 100u;
    fw.fw_pkt_id = 100u;

    uint8_t out_bs[4096];
    ZizhanVpuEncodeRequest req;
    memset(&req, 0, sizeof(req));
    req.layout = &ly;
    req.enc_backing_va = backing;
    req.enc_backing_bytes = ly.total_backing_bytes;
    req.codec = ZIZHAN_HFI_CODEC_ENCODE_AVC;
    req.width = 128u;
    req.height = 128u;
    req.bitrate_bps = 500000u;
    req.fps = 30u;
    req.solid_y = ZIZHAN_VPU_DEC_EXPECTED_Y;
    req.solid_u = ZIZHAN_VPU_DEC_EXPECTED_U;
    req.solid_v = ZIZHAN_VPU_DEC_EXPECTED_V;
    req.frame_poll_limit = 32u;
    req.close_poll_limit = 16u;
    req.vidc_io.context = &fw;
    req.vidc_io.read32 = mock_vidc_read;
    req.vidc_io.write32 = mock_vidc_write;
    req.vidc_io.delay_us = mock_delay_us;
    req.poll_pause_us = mock_delay_us;
    StepLog sl;
    memset(&sl, 0, sizeof(sl));
    req.step_cb = mock_step_cb;
    req.step_context = &sl;
    req.out_bitstream = out_bs;
    req.out_bitstream_cap = sizeof(out_bs);

    uint32_t hdr_id = 1u, pkt_id = 1u;
    ZizhanVpuDecodeState wire;
    ZizhanVpuEncodeState est;
    const int rc = zizhan_vpu_encode_probe5_run(&req, uc, &hdr_id, &pkt_id, &wire, &est);
    assert(rc == ZIZHAN_VPU_ENC_OK);
    assert(sl.count == 11u);
    assert(strcmp(sl.names[0], "E0_zero_enter") == 0);
    assert(strcmp(sl.names[9], "E5_queue_raw_ring") == 0);
    assert(strcmp(sl.names[10], "E6_drain_ring") == 0);
    assert(fw.protocol_error == 0);
    assert(fw.drain_before_raw_done == 0);
    assert(fw.dpb_queued_count == ZIZHAN_VPU_ENC_DPB_SLOTS);
    for (uint32_t d = 0u; d < ZIZHAN_VPU_ENC_DPB_SLOTS; ++d) {
        assert(fw.dpb_seen_iova[d] == ly.dpb_slots[d].iova);
        if (d > 0u) {
            assert(ly.dpb_slots[d].iova >=
                   ly.dpb_slots[d - 1u].iova + ly.dpb_slots[d - 1u].alloc_bytes + ZIZHAN_VPU_ENC_GUARD_BYTES);
        }
    }
    assert(fw.opened && fw.bs_started && fw.raw_started);
    assert(fw.saw_drain_raw && fw.saw_stop_raw && fw.saw_stop_bs && fw.saw_arp_release && fw.closed);
    assert(est.ebd_received == 1 && est.fbd_received == 1 && est.drain_done == 1 && est.session_closed == 1);
    assert(est.pic_type == ZIZHAN_HFI_PICTURE_IDR);
    assert(est.bs_bytes == sizeof(kZizhanVpuH264Idr128x128));
    assert(memcmp(out_bs, kZizhanVpuH264Idr128x128, sizeof(kZizhanVpuH264Idr128x128)) == 0);

    /* Mode B: firmware holds Frame 0 in reorder queue until HFI_CMD_DRAIN(PORT_RAW) arrives */
    memset(uc, 0, ZIZHAN_IRIS_UC_REGION_SIZE);
    zizhan_vpu_queues_init(uc, ZIZHAN_VPU_IOVA_BASE, NULL);
    memset(&fw, 0, sizeof(fw));
    fw.uc_va = uc;
    fw.enc_backing = backing;
    fw.layout = &ly;
    fw.fw_hdr_id = 200u;
    fw.fw_pkt_id = 200u;
    fw.defer_fbd_until_drain = 1;
    memset(&sl, 0, sizeof(sl));
    memset(out_bs, 0, sizeof(out_bs));
    assert(zizhan_vpu_encode_probe5_run(&req, uc, &hdr_id, &pkt_id, &wire, &est) == ZIZHAN_VPU_ENC_OK);
    assert(fw.protocol_error == 0);
    assert(est.ebd_received == 1 && est.fbd_received == 1 && est.drain_done == 1 && est.session_closed == 1);
    assert(memcmp(out_bs, kZizhanVpuH264Idr128x128, sizeof(kZizhanVpuH264Idr128x128)) == 0);

    /* Negative test: firmware fatal error on OPEN returns clean error without hang */
    memset(uc, 0, ZIZHAN_IRIS_UC_REGION_SIZE);
    zizhan_vpu_queues_init(uc, ZIZHAN_VPU_IOVA_BASE, NULL);
    memset(&fw, 0, sizeof(fw));
    fw.uc_va = uc;
    fw.enc_backing = backing;
    fw.layout = &ly;
    fw.inject_fw_error = 1;
    const int rc_err = zizhan_vpu_encode_probe5_run(&req, uc, &hdr_id, &pkt_id, &wire, &est);
    assert(rc_err == ZIZHAN_VPU_ENC_ERR_FW_ERROR);
    assert(est.first_error_code == ZIZHAN_HFI_ERROR_INVALID_STATE);

    free(backing);
    free(uc);
}

static void test_extra_smmu_smr_planner(void) {
    uint32_t smr[ZIZHAN_VPU_ENC_SMMU_MAX_GROUPS];
    uint32_t s2cr[ZIZHAN_VPU_ENC_SMMU_MAX_GROUPS];
    memset(smr, 0, sizeof(smr));
    memset(s2cr, 0, sizeof(s2cr));

    /* Simulate zizhan APPS_SMMU (113 groups, EXIDS=1, slot 111 occupied by unrelated peripheral,
     * slot 112 reserved for 0x2180, slot 110 reserved for 0x2187). */
    smr[111] = (0x0020u << 16) | 0x1000u;
    s2cr[111] = (1u << 10) | 12u;

    ZizhanVpuEncSmrPlan plan;
    zizhan_vpu_enc_plan_extra_smrs(113u, 1, 0xffffu, smr, s2cr, 112u, 110u, &plan);
    assert(plan.bind_count == 4u);
    assert(plan.already_active_mask == 0u);
    assert(plan.planned_mask == 0xfu);
    assert(plan.sid[0] == ZIZHAN_VPU_SID_VENUS_SEC_NP && plan.slot[0] == 109u);
    assert(plan.sid[1] == ZIZHAN_VPU_SID_VENUS_ENC_CCE && plan.slot[1] == 108u);
    assert(plan.sid[2] == ZIZHAN_VPU_SID_VENUS_SEC_BS && plan.slot[2] == 107u);
    assert(plan.sid[3] == ZIZHAN_VPU_SID_VENUS_SEC_PIX && plan.slot[3] == 106u);
    assert(plan.want_smr[0] == ((uint32_t)ZIZHAN_VPU_SID_MASK << 16 | ZIZHAN_VPU_SID_VENUS_SEC_NP));
    assert(plan.want_smr[2] == ((uint32_t)ZIZHAN_VPU_SID_VENUS_SEC_BS_MASK << 16 | ZIZHAN_VPU_SID_VENUS_SEC_BS));

    /* If slot 50 already covers 0x2184 (mask 0x0400) and slot 51 covers 0x2185 (matches 0x2181/0x0404),
     * planner must mark bits 0 and 2 as already_active_mask and NOT allocate duplicate SMRs. */
    smr[50] = (0x0400u << 16) | 0x2184u;
    s2cr[50] = (1u << 10) | 5u;
    smr[51] = (0x0400u << 16) | 0x2185u;
    s2cr[51] = (1u << 10) | 6u;
    zizhan_vpu_enc_plan_extra_smrs(113u, 1, 0xffffu, smr, s2cr, 112u, 110u, &plan);
    assert(plan.already_active_mask == ((1u << 0) | (1u << 2)));
    assert(plan.bind_count == 2u);
    assert(plan.slot[0] == 0xffffffffu && plan.slot[2] == 0xffffffffu);
    assert(plan.slot[1] == 109u && plan.slot[3] == 108u);
}

int main(void) {
    test_buffer_sizing_and_layout();
    test_annexb_validator();
    test_extra_smmu_smr_planner();
    test_probe5_state_machine();
    printf("PASS zizhan-vpu-encode\n");
    return 0;
}
