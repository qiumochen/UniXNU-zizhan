/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3..4 (VPU-03b..VPU-05): Default-ON SM8475 Iris2 kernel service (ZizhanVpuService +
 * ZizhanVpuUserClient; zizhan_vpu_service=0 disables, yields on zizhan_vpu_probe!=0) and
 * AppleVideoToolboxParavirtualizationDriver (zizhan_vpu_vt=0 disables) internal session hooks. */
#ifndef ZIZHAN_VPU_SERVICE_H
#define ZIZHAN_VPU_SERVICE_H

#include "ZizhanVpuServiceProto.h"

#ifdef __cplusplus
extern "C" {
#endif

void zizhan_vpu_service_start(void);
void zizhan_vpu_vt_start(void);
int zizhan_vpu_service_ensure_ready(void);

int zizhan_vpu_sleep_busy(void);
void zizhan_vpu_sleep_preempt(void);
void zizhan_vpu_sleep_wake(void);
void zizhan_vpu_vt_on_sleep_preempt(void);

/* Internal kernel-client session hooks shared with AppleVideoToolboxParavirtualizationDriver */
int zizhan_vpu_kern_open_session(const ZizhanVpuOpenArgs *in,
                                 void *owner_tag,
                                 ZizhanVpuOpenOut *out);
int zizhan_vpu_kern_configure(void *owner_tag,
                              const ZizhanVpuConfigArgs *in,
                              uint32_t *out_min_bufs);
int zizhan_vpu_kern_update_nal_params(void *owner_tag,
                                      uint32_t session_id,
                                      uint32_t width,
                                      uint32_t height,
                                      uint32_t nal_format,
                                      const uint8_t *extradata,
                                      uint32_t extradata_bytes);
void zizhan_vpu_kern_set_owner_abort(void *owner_tag,
                                     uint32_t session_id,
                                     int (*abort_fn)(void *),
                                     void *abort_ctx);
void zizhan_vpu_kern_wake_waiters(void);
int zizhan_vpu_kern_stage_iosurface(void *owner_tag,
                                    uint32_t session_id,
                                    uint32_t iosurface_id,
                                    int *out_zero_copy_ok);
int zizhan_vpu_kern_disable_zero_copy(void *owner_tag, uint32_t session_id);
uint32_t zizhan_vpu_kern_pop_aborted_zc_sids(void *owner_tag,
                                             uint32_t session_id,
                                             uint32_t *out_sids,
                                             uint32_t max_sids);
int zizhan_vpu_kern_decode_bitstream(void *owner_tag,
                                     uint32_t session_id,
                                     uint32_t flags,
                                     uint64_t frame_id,
                                     int64_t pts_us,
                                     const uint8_t *bitstream,
                                     uint32_t bitstream_bytes,
                                     uint32_t timeout_ms,
                                     ZizhanVpuDecodeOut *out);
int zizhan_vpu_kern_drain_step(void *owner_tag,
                               uint32_t session_id,
                               uint32_t timeout_ms,
                               ZizhanVpuDecodeOut *out,
                               int *out_done);
int zizhan_vpu_kern_needs_hw_drain(void *owner_tag, uint32_t session_id);
int zizhan_vpu_kern_is_output_started(void *owner_tag, uint32_t session_id);
int zizhan_vpu_kern_bounce_to_iosurface(void *owner_tag,
                                        uint32_t session_id,
                                        uint32_t iosurface_id,
                                        const ZizhanVpuDecodeOut *dec);
void zizhan_vpu_kern_close_session(void *owner_tag, uint32_t session_id);
void zizhan_vpu_kern_close_owner(void *owner_tag);

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_VPU_SERVICE_H */
