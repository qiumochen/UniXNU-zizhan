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
    uint32_t observed_out_seq;
    uint8_t initialized;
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
    uint64_t elapsed = zizhan_audio_hal_elapsed_frames(now_host, anchor, ticks_per_frame);
    uint64_t written = 0ull;
    if (!zizhan_audio_written_stable(c, &written)) {
        written = 0ull;
    }
    st->zero_origin = elapsed > written ? elapsed : written;
    st->observed_out_seq = seq;
    st->initialized = 1u;
    st->zero_seed += 1ull;
}

/* Reconciles the HAL write frame cursor before copying samples into the ring.
 * Detects kernel `out_seq` transitions (deep-sleep wake / ADSP restart) or
 * backward sampleTime skew relative to `out_written`, realigns `zero_origin`,
 * increments `zero_seed` so CoreAudio audiomxd refreshes its clock mapping, and
 * returns a contiguous starting sample index `t >= written`. */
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

    int seq_changed = (!st->initialized || seq != st->observed_out_seq) ? 1 : 0;
    if (seq_changed) {
        uint64_t elapsed = zizhan_audio_hal_elapsed_frames(now_host, anchor, ticks_per_frame);
        st->zero_origin = elapsed > written ? elapsed : written;
        st->observed_out_seq = seq;
        st->initialized = 1u;
        st->zero_seed += 1ull;
    }

    uint64_t cursor = requested_sample_time;
    if (seq_changed && written == 0ull) {
        cursor = st->zero_origin;
    } else if (have_written && cursor + (uint64_t)frames <= written) {
        cursor = written;
        if (!seq_changed && written - requested_sample_time > ZIZHAN_AUDIO_RING_FRAMES) {
            st->zero_origin = written;
            st->zero_seed += 1ull;
        }
    }
    return cursor;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_AUDIO_WAKE_SYNC_H */
