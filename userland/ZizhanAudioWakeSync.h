/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* DAILY-02 (D2-08): Zizhan CoreAudio HAL deep-sleep / ADSP restart watermark & clock resync.
 *
 * Pure-C helper shared by userland/ZizhanAudioPlugIn.c and host unit tests.
 * When deep sleep/wake or ADSP SSR re-establishes `out_anchor_host` / `out_seq`
 * (or resets `out_written` to 0 while CoreAudio keeps an active IO stream),
 * `gZeroOrigin`, `gZeroSeed` and the next write cursor must realign immediately
 * so `DoIOOperation` never stalls in a `t <= written` silent catch-up window.
 */
#ifndef ZIZHAN_AUDIO_WAKE_SYNC_H
#define ZIZHAN_AUDIO_WAKE_SYNC_H

#include <stdint.h>
#include "ZizhanAudioAbi.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint64_t zero_origin;
    uint64_t zero_seed;
    uint32_t clock_out_seq;
    uint32_t io_out_seq;
    uint8_t clock_initialized;
    uint8_t io_initialized;
} ZizhanAudioHalSyncState;

static inline void zizhan_audio_hal_read_anchor(
    const volatile ZizhanAudioControl *c,
    uint32_t *seq_out,
    uint64_t *anchor_out)
{
    if (!c) {
        if (seq_out) {
            *seq_out = 0u;
        }
        if (anchor_out) {
            *anchor_out = 0ull;
        }
        return;
    }
    uint32_t seq = 0u;
    uint64_t anchor = 0ull;
    unsigned guard = 0u;
    do {
        seq = c->out_seq;
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        anchor = c->out_anchor_host;
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        ++guard;
    } while (((seq & 1u) != 0u || seq != c->out_seq) && guard < 1024u);
    if (seq_out) {
        *seq_out = seq & ~1u;
    }
    if (anchor_out) {
        *anchor_out = anchor;
    }
}

static inline uint64_t zizhan_audio_hal_elapsed_frames(
    uint64_t now_host,
    uint64_t anchor_host,
    double ticks_per_frame)
{
    if (now_host <= anchor_host || ticks_per_frame <= 0.0) {
        return 0ull;
    }
    return (uint64_t)((double)(now_host - anchor_host) / ticks_per_frame);
}

static inline int zizhan_audio_hal_seq_newer(uint32_t candidate, uint32_t current)
{
    return ((int32_t)(candidate - current) > 0) ? 1 : 0;
}

static inline void zizhan_audio_hal_wait_clock_stable(const ZizhanAudioHalSyncState *st)
{
    if (!st) {
        return;
    }
    unsigned guard = 0u;
    while ((__atomic_load_n(&st->clock_out_seq, __ATOMIC_ACQUIRE) & 1u) != 0u && guard < 4096u) {
        ++guard;
    }
}

static inline void zizhan_audio_hal_rebase_clock(
    ZizhanAudioHalSyncState *st,
    uint32_t seq,
    uint64_t anchor,
    uint64_t written,
    uint64_t now_host,
    double ticks_per_frame)
{
    seq &= ~1u;
    zizhan_audio_hal_wait_clock_stable(st);
    __atomic_store_n(&st->clock_out_seq, seq | 1u, __ATOMIC_RELEASE);
    uint64_t elapsed = zizhan_audio_hal_elapsed_frames(now_host, anchor, ticks_per_frame);
    uint64_t origin = elapsed > written ? elapsed : written;
    __atomic_store_n(&st->zero_origin, origin, __ATOMIC_RELEASE);
    __atomic_store_n(&st->clock_initialized, 1u, __ATOMIC_RELEASE);
    (void)__atomic_add_fetch(&st->zero_seed, 1ull, __ATOMIC_ACQ_REL);
    __atomic_store_n(&st->clock_out_seq, seq, __ATOMIC_RELEASE);
}

/* Monotonic CAS rebase for lock-free callers (GetZeroTimeStamp / DoIOOperation):
 * holds odd bit 0 in clock_out_seq while publishing zero_origin / clock_initialized / zero_seed
 * so concurrent readers never observe a newly-committed clock_out_seq paired with a stale
 * zero_origin or roll back after a newer session started. */
static inline int zizhan_audio_hal_try_rebase_clock_newer(
    ZizhanAudioHalSyncState *st,
    uint32_t seq,
    uint64_t anchor,
    uint64_t written,
    uint64_t now_host,
    double ticks_per_frame)
{
    if (!st) {
        return 0;
    }
    seq &= ~1u;
    unsigned guard = 0u;
    uint32_t cur_seq = __atomic_load_n(&st->clock_out_seq, __ATOMIC_ACQUIRE);
    for (;;) {
        if ((cur_seq & 1u) != 0u) {
            if (++guard >= 4096u) {
                return 0;
            }
            cur_seq = __atomic_load_n(&st->clock_out_seq, __ATOMIC_ACQUIRE);
            continue;
        }
        uint8_t init = __atomic_load_n(&st->clock_initialized, __ATOMIC_ACQUIRE);
        if (init != 0u && !zizhan_audio_hal_seq_newer(seq, cur_seq)) {
            return 0;
        }
        if (__atomic_compare_exchange_n(
                &st->clock_out_seq, &cur_seq, seq | 1u, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            uint64_t elapsed = zizhan_audio_hal_elapsed_frames(now_host, anchor, ticks_per_frame);
            uint64_t origin = elapsed > written ? elapsed : written;
            __atomic_store_n(&st->zero_origin, origin, __ATOMIC_RELEASE);
            __atomic_store_n(&st->clock_initialized, 1u, __ATOMIC_RELEASE);
            (void)__atomic_add_fetch(&st->zero_seed, 1ull, __ATOMIC_ACQ_REL);
            __atomic_store_n(&st->clock_out_seq, seq, __ATOMIC_RELEASE);
            return 1;
        }
    }
}

static inline void zizhan_audio_hal_sync_start(
    const volatile ZizhanAudioControl *c,
    ZizhanAudioHalSyncState *st,
    uint64_t now_host,
    double ticks_per_frame)
{
    if (!c || !st) {
        return;
    }
    uint32_t seq = 0u;
    uint64_t anchor = 0ull;
    zizhan_audio_hal_read_anchor(c, &seq, &anchor);
    uint64_t written = 0ull;
    if (!zizhan_audio_written_stable(c, &written)) {
        written = 0ull;
    }
    zizhan_audio_hal_rebase_clock(st, seq, anchor, written, now_host, ticks_per_frame);
    __atomic_store_n(&st->io_out_seq, seq, __ATOMIC_RELEASE);
    __atomic_store_n(&st->io_initialized, 1u, __ATOMIC_RELEASE);
}

/* Lock-free GetZeroTimeStamp helper: updates only `clock_out_seq` (never `io_out_seq`),
 * so `GetZeroTimeStamp` observing a new `out_seq` before `DoIOOperation` never masks
 * `DoIOOperation`'s write-cursor resynchronization or allows stale sampleTime writes. */
static inline void zizhan_audio_hal_get_zero_timestamp(
    const volatile ZizhanAudioControl *c,
    ZizhanAudioHalSyncState *st,
    uint64_t now_host,
    double ticks_per_frame,
    uint64_t *sample_time_out,
    uint64_t *host_time_out,
    uint64_t *seed_out)
{
    uint32_t seq = 0u;
    uint64_t anchor = 0ull;
    zizhan_audio_hal_read_anchor(c, &seq, &anchor);
    if (st && __atomic_load_n(&st->clock_initialized, __ATOMIC_ACQUIRE) != 0u) {
        zizhan_audio_hal_wait_clock_stable(st);
        uint32_t cur_seq = __atomic_load_n(&st->clock_out_seq, __ATOMIC_ACQUIRE) & ~1u;
        if (zizhan_audio_hal_seq_newer(seq, cur_seq)) {
            uint64_t written = 0ull;
            if (!zizhan_audio_written_stable(c, &written)) {
                written = 0ull;
            }
            (void)zizhan_audio_hal_try_rebase_clock_newer(st, seq, anchor, written, now_host, ticks_per_frame);
        } else if (zizhan_audio_hal_seq_newer(cur_seq, seq)) {
            /* A newer session already rebased while we were preempted; re-read fresh anchor. */
            zizhan_audio_hal_read_anchor(c, &seq, &anchor);
        }
    }
    uint64_t z_origin = 0ull;
    uint64_t z_seed = 0ull;
    if (st) {
        unsigned rguard = 0u;
        uint32_t s0 = 0u, s1 = 0u;
        do {
            zizhan_audio_hal_wait_clock_stable(st);
            s0 = __atomic_load_n(&st->clock_out_seq, __ATOMIC_ACQUIRE);
            z_origin = __atomic_load_n(&st->zero_origin, __ATOMIC_ACQUIRE);
            z_seed = __atomic_load_n(&st->zero_seed, __ATOMIC_ACQUIRE);
            s1 = __atomic_load_n(&st->clock_out_seq, __ATOMIC_ACQUIRE);
            ++rguard;
        } while (((s0 & 1u) != 0u || s0 != s1) && rguard < 64u);
    }
    double period = (ticks_per_frame > 0.0) ? (ticks_per_frame * (double)ZIZHAN_AUDIO_RING_FRAMES) : 0.0;
    uint64_t origin_host = (ticks_per_frame > 0.0)
                               ? (anchor + (uint64_t)((double)z_origin * ticks_per_frame))
                               : anchor;
    uint64_t wraps = (now_host > origin_host && period > 0.0)
                     ? (uint64_t)((double)(now_host - origin_host) / period)
                     : 0ull;
    if (sample_time_out) {
        *sample_time_out = z_origin + wraps * (uint64_t)ZIZHAN_AUDIO_RING_FRAMES;
    }
    if (host_time_out) {
        *host_time_out = origin_host + (uint64_t)((double)wraps * period);
    }
    if (seed_out) {
        *seed_out = 1ull + (uint64_t)(seq / 2u) + z_seed;
    }
}

/* Reconciles the HAL write frame cursor before copying samples into the ring.
 * Tracks `io_out_seq` independently of `GetZeroTimeStamp`, uses atomic loads/stores
 * on shared `zero_origin` / `zero_seed`, and guards against both initial `out_seq`
 * resets and any subsequent pre-seed stale `sampleTime` when `written == 0`. */
static inline uint64_t zizhan_audio_hal_reconcile_write_cursor(
    const volatile ZizhanAudioControl *c,
    ZizhanAudioHalSyncState *st,
    uint64_t requested_sample_time,
    uint32_t frames,
    uint64_t now_host,
    double ticks_per_frame)
{
    if (!c || !st) {
        return requested_sample_time;
    }
    uint32_t seq = 0u;
    uint64_t anchor = 0ull;
    zizhan_audio_hal_read_anchor(c, &seq, &anchor);

    uint64_t written = 0ull;
    int have_written = zizhan_audio_written_stable(c, &written);
    if (!have_written) {
        written = 0ull;
    }

    uint8_t io_init = __atomic_load_n(&st->io_initialized, __ATOMIC_ACQUIRE);
    uint32_t prev_io_seq = __atomic_load_n(&st->io_out_seq, __ATOMIC_ACQUIRE);
    int seq_changed = (!io_init || zizhan_audio_hal_seq_newer(seq, prev_io_seq)) ? 1 : 0;
    if (seq_changed) {
        (void)zizhan_audio_hal_try_rebase_clock_newer(st, seq, anchor, written, now_host, ticks_per_frame);
        __atomic_store_n(&st->io_out_seq, seq, __ATOMIC_RELEASE);
        __atomic_store_n(&st->io_initialized, 1u, __ATOMIC_RELEASE);
    }

    zizhan_audio_hal_wait_clock_stable(st);
    uint64_t zero_origin = __atomic_load_n(&st->zero_origin, __ATOMIC_ACQUIRE);
    uint64_t elapsed = zizhan_audio_hal_elapsed_frames(now_host, anchor, ticks_per_frame);
    uint64_t timeline_head = zero_origin;
    if (have_written && written > timeline_head) {
        timeline_head = written;
    }
    uint64_t live_ceiling = timeline_head;
    if (elapsed > live_ceiling) {
        live_ceiling = elapsed;
    }
    uint64_t cursor = requested_sample_time;
    uint64_t forward_jump = (cursor > live_ceiling) ? (cursor - live_ceiling) : 0ull;
    if ((seq_changed && written == 0ull) ||
        (have_written && forward_jump > ZIZHAN_AUDIO_RING_FRAMES)) {
        cursor = (seq_changed && written == 0ull) ? zero_origin : timeline_head;
        if (!seq_changed && written > 0ull) {
            (void)__atomic_add_fetch(&st->zero_seed, 1ull, __ATOMIC_ACQ_REL);
        }
    } else if (have_written && (uint64_t)frames <= written && cursor <= written - (uint64_t)frames) {
        cursor = written;
        if (!seq_changed && written - requested_sample_time > ZIZHAN_AUDIO_RING_FRAMES) {
            __atomic_store_n(&st->zero_origin, written, __ATOMIC_RELEASE);
            (void)__atomic_add_fetch(&st->zero_seed, 1ull, __ATOMIC_ACQ_REL);
        }
    }
    return cursor;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_AUDIO_WAKE_SYNC_H */
