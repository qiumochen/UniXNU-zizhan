/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 98A (Carbon R13 C2 / OBS-17): Pure-C state machine for the audiomxd
 * VirtualAudioDevice_Default ('vdef') leaked-prewarm guard.
 *
 * Shared between userland/ZizhanAudioPlugIn.c (running inside audiomxd) and
 * host ASan/UBSan tests in tools/zizhan/tests/zizhan-audio-plugin.py.
 *
 * Background (docs/research/2026-12-18-carbon-r13-c2-vdef-prewarm-leak.md):
 *   AVHapticServer -> SynthOutput::StartPrewarm() -> AQMEIO_HAL::startNullIOProc()
 *   calls AudioDeviceStart('vdef', NULL), moving 'vdef' HALS_IOEngine2::mEngineState
 *   to 1 (Prewarming). When AQMEIO_HAL::RouteChanged clears mNullIOClients without
 *   calling AudioDeviceStop('vdef', NULL), physical ZizhanAudioPlugIn reaches
 *   StopIO (gIoUsers == 0) while 'vdef' stays stuck at mEngineState == 1 ('goin' == 1).
 *   Subsequent cold AudioQueueStart -> AudioDeviceStart('vdef', mIOProcID) observes
 *   old_mEngineState != 0, skips ZizhanAudioPlugIn::StartIO, and times out after
 *   3.000 s (-66681). Draining leaked NULL prewarm refs via AudioDeviceStop(vdef, NULL)
 *   only when physical HAL is completely idle (io_users == 0 && start_in_flight == 0)
 *   restores 'vdef' to 0 (Stopped) without ever interrupting active playback. */
#ifndef ZIZHAN_AUDIO_VDEF_GUARD_H
#define ZIZHAN_AUDIO_VDEF_GUARD_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

#define ZIZHAN_VDEF_GUARD_MAX_STOPS 4u
#define ZIZHAN_VDEF_NOTIFY_NAME "com.zizhan.audio.drain_vdef"

/* Phase 98D (OBS-17 / C2): Buffer frame size contract & idle reset thresholds.
 * 22H374 HALS_IOContext_Legacy_Impl::SetBufferFrameSize queries 'cfsz'
 * (kAudioDevicePropertyCalculateBufferFrameSize) with a 4-byte UInt32 qualifier
 * representing the requested frame size. Clamping 'cfsz' to [256..1024] while
 * advertising 'fsz#' [256..4096] and resetting idle virtual/aggregate devices
 * from >1024 back to 1024 keeps Playback IOContexts in the healthy 1024-frame
 * (21.33 ms) regime. Opt-out: zizhan_fsiz_fix=0. */
#define ZIZHAN_AUDIO_FSIZ_MIN 256u
#define ZIZHAN_AUDIO_FSIZ_DEFAULT 1024u
#define ZIZHAN_AUDIO_FSIZ_MAX_CAP 1024u
#define ZIZHAN_AUDIO_FSIZ_RANGE_MAX 4096u

typedef struct {
    int (*is_busy)(void *ctx);
    int (*read_running)(void *ctx, uint32_t *out_running);
    int (*stop_null)(void *ctx);
    uint32_t (*read_io_users)(void *ctx);
} ZizhanVdefGuardOps;

typedef enum {
    ZIZHAN_VDEF_DRAIN_SKIPPED_BUSY = 0,
    ZIZHAN_VDEF_DRAIN_READ_ERR = 1,
    ZIZHAN_VDEF_DRAIN_ALREADY_IDLE = 2,
    ZIZHAN_VDEF_DRAIN_EXECUTED = 3
} ZizhanVdefDrainStatus;

typedef struct {
    ZizhanVdefDrainStatus status;
    uint32_t pre_running;
    uint32_t post_running;
    uint32_t stops;
    uint32_t io_users;
    int last_err;
} ZizhanVdefDrainResult;

static inline bool zizhan_bootarg_has_token(const char *buf, const char *key)
{
    if (!buf || !key || !key[0]) {
        return false;
    }
    const size_t len = strlen(key);
    for (const char *p = buf; (p = strstr(p, key)) != NULL; p += len) {
        if ((p == buf || p[-1] == ' ' || p[-1] == '\t') &&
            (p[len] == '\0' || p[len] == ' ' || p[len] == '\t')) {
            return true;
        }
    }
    return false;
}

/* Phase 98B: Generalized virtual audio device UID matcher & bounded dump budget.
 * Matches VirtualAudioDevice_Default and any other VirtualAudioDevice_* device
 * (e.g. Media, LowLatency, SystemSound, etc.) without touching physical Codec. */
static inline bool zizhan_vdef_uid_is_virtual(const char *uid)
{
    if (!uid) {
        return false;
    }
    static const char kPrefix[] = "VirtualAudioDevice_";
    return strncmp(uid, kPrefix, sizeof(kPrefix) - 1u) == 0;
}

/* Phase 98C: Physical HAL device exclusion & generalized hidden/visible device drain gate.
 * Any non-physical AudioDevice (including hidden dOut=47, VirtualAudioDevice_*, VAD * AggDev)
 * stuck at goin != 0 while physical HAL is idle (gIoUsers == 0) is eligible for bounded drain. */
static inline bool zizhan_hdev_is_physical_codec_uid(const char *uid)
{
    if (!uid) {
        return false;
    }
    return strcmp(uid, "Codec") == 0 || strcmp(uid, "ZizhanAudioDevice") == 0;
}

static inline bool zizhan_hdev_should_drain(const char *uid, uint32_t goin)
{
    if (goin == 0u || !uid) {
        return false;
    }
    return !zizhan_hdev_is_physical_codec_uid(uid);
}

static inline bool zizhan_hal_valid_buffer_frame_size(uint32_t frames)
{
    return frames >= ZIZHAN_AUDIO_FSIZ_MIN && frames <= ZIZHAN_AUDIO_FSIZ_RANGE_MAX;
}

static inline uint32_t zizhan_hal_calc_buffer_frame_size(
    uint32_t requested, uint32_t current, bool cap_to_1024)
{
    uint32_t frames = requested ? requested : (current ? current : ZIZHAN_AUDIO_FSIZ_DEFAULT);
    if (frames < ZIZHAN_AUDIO_FSIZ_MIN) {
        frames = ZIZHAN_AUDIO_FSIZ_MIN;
    }
    const uint32_t ceiling = cap_to_1024 ? ZIZHAN_AUDIO_FSIZ_MAX_CAP : ZIZHAN_AUDIO_FSIZ_RANGE_MAX;
    if (frames > ceiling) {
        frames = ceiling;
    }
    return frames;
}

static inline bool zizhan_hal_fsiz_should_reset(
    const char *uid, uint32_t fsiz, bool fsiz_fix_enabled)
{
    if (!fsiz_fix_enabled || !uid || fsiz <= ZIZHAN_AUDIO_FSIZ_MAX_CAP) {
        return false;
    }
    return !zizhan_hdev_is_physical_codec_uid(uid);
}

static inline bool zizhan_hal_id_list_contains(const uint32_t *list, uint32_t count, uint32_t id)
{
    if (!list) {
        return false;
    }
    for (uint32_t i = 0u; i < count; ++i) {
        if (list[i] == id) {
            return true;
        }
    }
    return false;
}

static inline bool zizhan_hal_id_list_add(uint32_t *list, uint32_t *count, uint32_t cap, uint32_t id)
{
    if (!list || !count || id == 0u || *count >= cap) {
        return false;
    }
    if (zizhan_hal_id_list_contains(list, *count, id)) {
        return false;
    }
    list[*count] = id;
    (*count)++;
    return true;
}

static inline void zizhan_hal_id_list_sort(uint32_t *list, uint32_t count)
{
    if (!list || count < 2u) {
        return;
    }
    for (uint32_t i = 1u; i < count; ++i) {
        const uint32_t key = list[i];
        uint32_t j = i;
        while (j > 0u && list[j - 1u] > key) {
            list[j] = list[j - 1u];
            j--;
        }
        list[j] = key;
    }
}

#define ZIZHAN_HAL_FNV1A_OFFSET 14695981039346656037ull
#define ZIZHAN_HAL_FNV1A_PRIME  1099511628211ull

static inline uint64_t zizhan_hal_hash_mix_u32(uint64_t h, uint32_t v)
{
    for (unsigned i = 0u; i < 4u; ++i) {
        h ^= (uint64_t)((v >> (i * 8u)) & 0xffu);
        h *= ZIZHAN_HAL_FNV1A_PRIME;
    }
    return h;
}

static inline uint64_t zizhan_hal_hash_mix_str(uint64_t h, const char *s)
{
    if (!s) {
        return zizhan_hal_hash_mix_u32(h, 0u);
    }
    for (const unsigned char *p = (const unsigned char *)s; *p; ++p) {
        h ^= (uint64_t)(*p);
        h *= ZIZHAN_HAL_FNV1A_PRIME;
    }
    h ^= 0xffull;
    h *= ZIZHAN_HAL_FNV1A_PRIME;
    return h;
}

static inline bool zizhan_hal_dump_budget_allow(uint32_t *counter, uint32_t limit)
{
    if (!counter || *counter >= limit) {
        return false;
    }
    (*counter)++;
    return true;
}

static inline ZizhanVdefDrainResult zizhan_vdef_guard_drain(
    const ZizhanVdefGuardOps *ops, void *ctx, uint32_t max_stops)
{
    ZizhanVdefDrainResult res;
    memset(&res, 0, sizeof(res));
    if (!ops || !ops->is_busy || !ops->read_running || !ops->stop_null || !ops->read_io_users) {
        res.status = ZIZHAN_VDEF_DRAIN_READ_ERR;
        res.last_err = -50;
        return res;
    }
    res.io_users = ops->read_io_users(ctx);
    if (ops->is_busy(ctx)) {
        res.status = ZIZHAN_VDEF_DRAIN_SKIPPED_BUSY;
        return res;
    }
    uint32_t pre = 0u;
    int err = ops->read_running(ctx, &pre);
    if (err != 0) {
        res.status = ZIZHAN_VDEF_DRAIN_READ_ERR;
        res.last_err = err;
        res.io_users = ops->read_io_users(ctx);
        return res;
    }
    res.pre_running = pre;
    res.post_running = pre;
    res.io_users = ops->read_io_users(ctx);
    if (pre == 0u) {
        res.status = ZIZHAN_VDEF_DRAIN_ALREADY_IDLE;
        return res;
    }
    if (ops->is_busy(ctx)) {
        res.status = ZIZHAN_VDEF_DRAIN_SKIPPED_BUSY;
        res.io_users = ops->read_io_users(ctx);
        return res;
    }
    if (max_stops == 0u) {
        max_stops = ZIZHAN_VDEF_GUARD_MAX_STOPS;
    }
    uint32_t cur = pre;
    for (uint32_t i = 0u; i < max_stops; ++i) {
        if (ops->is_busy(ctx)) {
            break;
        }
        int stop_err = ops->stop_null(ctx);
        res.stops++;
        if (stop_err != 0) {
            res.last_err = stop_err;
        }
        uint32_t after = cur;
        int rd_err = ops->read_running(ctx, &after);
        if (rd_err != 0) {
            res.last_err = rd_err;
            break;
        }
        cur = after;
        if (cur == 0u || ops->is_busy(ctx)) {
            break;
        }
    }
    res.post_running = cur;
    res.io_users = ops->read_io_users(ctx);
    res.status = ZIZHAN_VDEF_DRAIN_EXECUTED;
    return res;
}

#ifdef __cplusplus
}
#endif

#endif
