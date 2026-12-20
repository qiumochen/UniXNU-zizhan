/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Pure-C 64-bit notifyd RAM state packing/unpacking, bounded RAM offline cache,
 * and indoor no-fix fast-fallback state machine for Zizhan GNSS -> CoreLocation
 * bridge (UAT-53).
 *
 * Privacy invariant: all coordinates stay in volatile RAM only (never persisted
 * to disk or diagnostic logs), and zero real location coordinates are hardcoded
 * anywhere in source. */
#ifndef ZIZHAN_CLLOCATION18_H
#define ZIZHAN_CLLOCATION18_H

#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

#define ZIZHAN_GNSS_NOTIFY_SV      "com.zizhan.gnss.sv"
#define ZIZHAN_GNSS_NOTIFY_LATLON  "com.zizhan.gnss.latlon"
#define ZIZHAN_GNSS_NOTIFY_ACCALT  "com.zizhan.gnss.accalt"
#define ZIZHAN_GNSS_NOTIFY_VEL     "com.zizhan.gnss.vel"
#define ZIZHAN_GNSS_NOTIFY_UPDATED "com.zizhan.gnss.updated"

enum {
    ZIZHAN_CL_AUTH_NOT_DETERMINED       = 0,
    ZIZHAN_CL_AUTH_RESTRICTED           = 1,
    ZIZHAN_CL_AUTH_DENIED               = 2,
    ZIZHAN_CL_AUTH_AUTHORIZED_ALWAYS    = 3,
    ZIZHAN_CL_AUTH_AUTHORIZED_WHEN_USE  = 4
};

enum {
    ZIZHAN_CL_ERR_LOCATION_UNKNOWN      = 0, /* kCLErrorLocationUnknown */
    ZIZHAN_CL_ERR_DENIED                = 1, /* kCLErrorDenied */
    ZIZHAN_CL_ERR_NETWORK               = 2  /* kCLErrorNetwork */
};

enum {
    ZIZHAN_CL_REQ_NONE                  = 0u,
    ZIZHAN_CL_REQ_ONE_SHOT              = 1u, /* requestLocation */
    ZIZHAN_CL_REQ_UPDATING              = 2u  /* startUpdatingLocation */
};

enum {
    ZIZHAN_CL_ACTION_NONE               = 0,
    ZIZHAN_CL_ACTION_DELIVER_LIVE       = 1,
    ZIZHAN_CL_ACTION_DELIVER_CACHED     = 2,
    ZIZHAN_CL_ACTION_FAIL_ERROR         = 3
};

enum {
    ZIZHAN_CL_CACHE_SRC_NONE            = 0u,
    ZIZHAN_CL_CACHE_SRC_GNSS_LIVE       = 1u,
    ZIZHAN_CL_CACHE_SRC_SYNTHETIC       = 2u
};

enum {
    ZIZHAN_CL_CACHE_TTL_MS_DEFAULT      = 300000u, /* 5 minutes */
    ZIZHAN_CL_INDOOR_TIMEOUT_MS_DEFAULT = 2500u,   /* 2.5 s indoor fast fallback */
    ZIZHAN_CL_INDOOR_TIMEOUT_MS_MIN     = 200u,
    ZIZHAN_CL_INDOOR_TIMEOUT_MS_MAX     = 30000u
};

typedef struct {
    uint8_t engine_state;     /* 0 unknown, 1 ON, 2 OFF */
    uint8_t fix_status;       /* 0 none, 1 intermediate, 2 valid final fix */
    uint8_t sv_visible;
    uint8_t sv_tracking;
    uint8_t sv_used;
    uint16_t max_cn0_tenths;  /* 0.1 dB-Hz */
    uint16_t seq;
    int32_t lat_e7;           /* [-900000000 .. +900000000] */
    int32_t lon_e7;           /* [-1800000000 .. +1800000000] */
    int32_t hor_unc_dm;       /* 0.1 m */
    int32_t alt_dm;           /* 0.1 m */
    int32_t speed_cms;        /* cm/s */
    int32_t heading_ddeg;     /* 0.1 deg, < 0 unknown */
} ZizhanGnssSnapshot;

typedef struct {
    uint8_t valid;
    uint8_t source;           /* ZIZHAN_CL_CACHE_SRC_* */
    uint16_t reserved;
    uint32_t gen;
    uint64_t cached_at_ms;
    uint64_t ttl_ms;
    ZizhanGnssSnapshot snap;
} ZizhanClOfflineCache;

typedef struct {
    int32_t auth_status;
    uint32_t req_mode;
    uint32_t state_seq;
    uint8_t delivered_since_start;
    uint8_t fallback_emitted;
    uint16_t reserved;
    uint64_t req_started_ms;
    uint64_t timeout_ms;
    ZizhanClOfflineCache cache;
} ZizhanClFallbackState;

static inline uint64_t zizhan_gnss_pack_sv(uint8_t engine, uint8_t fix, uint8_t vis, uint8_t trk,
                                           uint16_t cn0_tenths, uint16_t seq) {
    return (uint64_t)engine |
           ((uint64_t)fix << 8) |
           ((uint64_t)vis << 16) |
           ((uint64_t)trk << 24) |
           ((uint64_t)cn0_tenths << 32) |
           ((uint64_t)seq << 48);
}

static inline uint64_t zizhan_gnss_pack_latlon(int32_t lat_e7, int32_t lon_e7) {
    return ((uint64_t)(uint32_t)lat_e7 << 32) | (uint64_t)(uint32_t)lon_e7;
}

static inline uint64_t zizhan_gnss_pack_accalt(int32_t hor_unc_dm, int32_t alt_dm) {
    return ((uint64_t)(uint32_t)hor_unc_dm << 32) | (uint64_t)(uint32_t)alt_dm;
}

static inline uint64_t zizhan_gnss_pack_vel(int32_t speed_cms, int32_t heading_ddeg, uint8_t sv_used) {
    const uint32_t spd = speed_cms > 0 ? (speed_cms > 65535 ? 65535u : (uint32_t)speed_cms) : 0u;
    /* DU-728: CoreLocation course is in [0.0, 360.0); normalize 360.0 deg (3600) to 0 deg. */
    const int32_t norm_hdg = (heading_ddeg == 3600) ? 0 : heading_ddeg;
    const uint32_t hdg = (norm_hdg >= 0 && norm_hdg < 3600) ? (uint32_t)(norm_hdg + 1) : 0u;
    return ((uint64_t)spd << 32) | ((uint64_t)hdg << 16) | (uint64_t)sv_used;
}

static inline int zizhan_gnss_snapshot_is_valid(const ZizhanGnssSnapshot *s) {
    if (s == NULL) {
        return 0;
    }
    if (s->fix_status == 0u) {
        return 0;
    }
    if (s->lat_e7 < -900000000 || s->lat_e7 > 900000000) {
        return 0;
    }
    if (s->lon_e7 < -1800000000 || s->lon_e7 > 1800000000) {
        return 0;
    }
    if (s->lat_e7 == 0 && s->lon_e7 == 0) {
        return 0;
    }
    if (s->hor_unc_dm < 0) {
        return 0;
    }
    return 1;
}

static inline int zizhan_gnss_unpack(uint64_t sv, uint64_t latlon, uint64_t accalt, uint64_t vel,
                                     ZizhanGnssSnapshot *out) {
    if (out == NULL) {
        return 0;
    }
    memset(out, 0, sizeof(*out));
    out->engine_state = (uint8_t)(sv & 0xffu);
    out->fix_status = (uint8_t)((sv >> 8) & 0xffu);
    out->sv_visible = (uint8_t)((sv >> 16) & 0xffu);
    out->sv_tracking = (uint8_t)((sv >> 24) & 0xffu);
    out->max_cn0_tenths = (uint16_t)((sv >> 32) & 0xffffu);
    out->seq = (uint16_t)((sv >> 48) & 0xffffu);
    out->lat_e7 = (int32_t)(uint32_t)(latlon >> 32);
    out->lon_e7 = (int32_t)(uint32_t)(latlon & 0xffffffffull);
    out->hor_unc_dm = (int32_t)(uint32_t)(accalt >> 32);
    if (out->hor_unc_dm < 0) {
        out->hor_unc_dm = 0;
    }
    out->alt_dm = (int32_t)(uint32_t)(accalt & 0xffffffffull);
    out->speed_cms = (int32_t)((vel >> 32) & 0xffffu);
    const uint32_t hdg = (uint32_t)((vel >> 16) & 0xffffu);
    if (hdg == 3601u) {
        out->heading_ddeg = 0;
    } else if (hdg > 0u && hdg <= 3600u) {
        out->heading_ddeg = (int32_t)(hdg - 1u);
    } else {
        out->heading_ddeg = -1;
    }
    out->sv_used = (uint8_t)(vel & 0xffu);
    return zizhan_gnss_snapshot_is_valid(out);
}

/* Pure IEEE-754 finiteness check without linking libm. */
static inline int zizhan_cl_double_is_finite(double v) {
    uint64_t bits = 0ull;
    memcpy(&bits, &v, sizeof(bits));
    return ((bits & 0x7ff0000000000000ull) != 0x7ff0000000000000ull) ? 1 : 0;
}

static inline int zizhan_cl_validate_coords(double lat, double lon, double alt_m, double hor_acc_m) {
    if (zizhan_cl_double_is_finite(lat) == 0 ||
        zizhan_cl_double_is_finite(lon) == 0 ||
        zizhan_cl_double_is_finite(alt_m) == 0 ||
        zizhan_cl_double_is_finite(hor_acc_m) == 0) {
        return 0;
    }
    if (lat < -90.0 || lat > 90.0) {
        return 0;
    }
    if (lon < -180.0 || lon > 180.0) {
        return 0;
    }
    if (lat == 0.0 && lon == 0.0) {
        return 0;
    }
    if (alt_m < -1000.0 || alt_m > 100000.0) {
        return 0;
    }
    if (hor_acc_m < 0.0 || hor_acc_m > 100000.0) {
        return 0;
    }
    return 1;
}

static inline int32_t zizhan_cl_round_to_i32(double scaled) {
    if (scaled >= 0.0) {
        return (int32_t)(scaled + 0.5);
    }
    return (int32_t)(scaled - 0.5);
}

static inline void zizhan_cl_cache_init(ZizhanClOfflineCache *cache, uint64_t ttl_ms) {
    if (cache == NULL) {
        return;
    }
    memset(cache, 0, sizeof(*cache));
    cache->ttl_ms = (ttl_ms == 0ull) ? (uint64_t)ZIZHAN_CL_CACHE_TTL_MS_DEFAULT : ttl_ms;
}

static inline void zizhan_cl_cache_clear(ZizhanClOfflineCache *cache) {
    if (cache == NULL) {
        return;
    }
    const uint64_t ttl = cache->ttl_ms;
    const uint32_t next_gen = cache->gen + 1u;
    memset(cache, 0, sizeof(*cache));
    cache->ttl_ms = ttl;
    cache->gen = next_gen;
}

static inline int zizhan_cl_cache_store_snapshot(ZizhanClOfflineCache *cache,
                                                 const ZizhanGnssSnapshot *snap,
                                                 uint64_t now_ms) {
    if (cache == NULL || zizhan_gnss_snapshot_is_valid(snap) == 0) {
        return 0;
    }
    cache->snap = *snap;
    cache->cached_at_ms = now_ms;
    cache->source = (uint8_t)ZIZHAN_CL_CACHE_SRC_GNSS_LIVE;
    cache->valid = 1u;
    cache->gen++;
    return 1;
}

/* Explicitly inject synthetic/cached coordinates into volatile RAM cache.
 * Rejects NaN, +/-Inf, out-of-range latitude/longitude, negative accuracy, and (0, 0). */
static inline int zizhan_cl_cache_inject_coords(ZizhanClOfflineCache *cache,
                                                double lat,
                                                double lon,
                                                double alt_m,
                                                double hor_acc_m,
                                                uint64_t now_ms) {
    if (cache == NULL || zizhan_cl_validate_coords(lat, lon, alt_m, hor_acc_m) == 0) {
        return 0;
    }
    ZizhanGnssSnapshot snap;
    memset(&snap, 0, sizeof(snap));
    snap.engine_state = 1u;
    snap.fix_status = 2u;
    snap.lat_e7 = zizhan_cl_round_to_i32(lat * 1e7);
    snap.lon_e7 = zizhan_cl_round_to_i32(lon * 1e7);
    snap.alt_dm = zizhan_cl_round_to_i32(alt_m * 10.0);
    snap.hor_unc_dm = zizhan_cl_round_to_i32(hor_acc_m * 10.0);
    snap.heading_ddeg = -1;
    snap.speed_cms = 0;
    if (zizhan_gnss_snapshot_is_valid(&snap) == 0) {
        return 0;
    }
    cache->snap = snap;
    cache->cached_at_ms = now_ms;
    cache->source = (uint8_t)ZIZHAN_CL_CACHE_SRC_SYNTHETIC;
    cache->valid = 1u;
    cache->gen++;
    return 1;
}

static inline int zizhan_cl_cache_read(const ZizhanClOfflineCache *cache,
                                       uint64_t now_ms,
                                       ZizhanGnssSnapshot *out) {
    if (cache == NULL || out == NULL || cache->valid == 0u) {
        return 0;
    }
    if (now_ms < cache->cached_at_ms) {
        return 0;
    }
    const uint64_t age_ms = now_ms - cache->cached_at_ms;
    const uint64_t ttl = (cache->ttl_ms == 0ull)
                             ? (uint64_t)ZIZHAN_CL_CACHE_TTL_MS_DEFAULT
                             : cache->ttl_ms;
    if (age_ms > ttl) {
        return 0;
    }
    if (zizhan_gnss_snapshot_is_valid(&cache->snap) == 0) {
        return 0;
    }
    *out = cache->snap;
    return 1;
}

static inline int zizhan_cl_auth_is_denied(int32_t auth_status) {
    if (auth_status == ZIZHAN_CL_AUTH_DENIED || auth_status == ZIZHAN_CL_AUTH_RESTRICTED) {
        return 1;
    }
    return 0;
}

static inline void zizhan_cl_state_init(ZizhanClFallbackState *st,
                                        int32_t auth_status,
                                        uint64_t cache_ttl_ms,
                                        uint64_t indoor_timeout_ms) {
    if (st == NULL) {
        return;
    }
    memset(st, 0, sizeof(*st));
    st->auth_status = auth_status;
    st->req_mode = ZIZHAN_CL_REQ_NONE;
    st->state_seq = 1u;
    uint64_t tmo = (indoor_timeout_ms == 0ull)
                       ? (uint64_t)ZIZHAN_CL_INDOOR_TIMEOUT_MS_DEFAULT
                       : indoor_timeout_ms;
    if (tmo < (uint64_t)ZIZHAN_CL_INDOOR_TIMEOUT_MS_MIN) {
        tmo = (uint64_t)ZIZHAN_CL_INDOOR_TIMEOUT_MS_MIN;
    }
    if (tmo > (uint64_t)ZIZHAN_CL_INDOOR_TIMEOUT_MS_MAX) {
        tmo = (uint64_t)ZIZHAN_CL_INDOOR_TIMEOUT_MS_MAX;
    }
    st->timeout_ms = tmo;
    zizhan_cl_cache_init(&st->cache, cache_ttl_ms);
}

static inline uint32_t zizhan_cl_state_seq_bump(ZizhanClFallbackState *st) {
    uint32_t next = __atomic_add_fetch(&st->state_seq, 1u, __ATOMIC_ACQ_REL);
    if (next == 0u) {
        next = __atomic_add_fetch(&st->state_seq, 1u, __ATOMIC_ACQ_REL);
    }
    return next;
}

static inline void zizhan_cl_state_set_auth(ZizhanClFallbackState *st, int32_t auth_status) {
    if (st == NULL) {
        return;
    }
    __atomic_store_n(&st->auth_status, auth_status, __ATOMIC_RELEASE);
    (void)zizhan_cl_state_seq_bump(st);
}

static inline uint32_t zizhan_cl_state_begin_request(ZizhanClFallbackState *st,
                                                     uint32_t req_mode,
                                                     uint64_t now_ms,
                                                     int32_t *error_out) {
    if (error_out != NULL) {
        *error_out = -1;
    }
    if (st == NULL) {
        return 0u;
    }
    if (req_mode != ZIZHAN_CL_REQ_ONE_SHOT && req_mode != ZIZHAN_CL_REQ_UPDATING) {
        return 0u;
    }
    const int32_t auth = __atomic_load_n(&st->auth_status, __ATOMIC_ACQUIRE);
    if (zizhan_cl_auth_is_denied(auth) != 0) {
        st->req_mode = ZIZHAN_CL_REQ_NONE;
        if (error_out != NULL) {
            *error_out = ZIZHAN_CL_ERR_DENIED;
        }
        return 0u;
    }
    st->req_mode = req_mode;
    st->req_started_ms = now_ms;
    st->delivered_since_start = 0u;
    st->fallback_emitted = 0u;
    return zizhan_cl_state_seq_bump(st);
}

static inline void zizhan_cl_state_stop(ZizhanClFallbackState *st) {
    if (st == NULL) {
        return;
    }
    st->req_mode = ZIZHAN_CL_REQ_NONE;
    st->delivered_since_start = 0u;
    st->fallback_emitted = 0u;
    (void)zizhan_cl_state_seq_bump(st);
}

/* Poll / timer step for requestLocation or startUpdatingLocation.
 *  - expected_seq: non-zero token from zizhan_cl_state_begin_request() to drop stale timers
 *    after concurrent stop/restart/auth changes (0 ignores sequence filtering).
 *  - live_opt: optional current GNSS snapshot (NULL or invalid when indoors with no fix).
 * Returns ZIZHAN_CL_ACTION_* and populates *out_loc or *error_out accordingly. */
static inline int zizhan_cl_state_poll(ZizhanClFallbackState *st,
                                       uint32_t expected_seq,
                                       uint64_t now_ms,
                                       const ZizhanGnssSnapshot *live_opt,
                                       ZizhanGnssSnapshot *out_loc,
                                       int32_t *error_out) {
    if (error_out != NULL) {
        *error_out = -1;
    }
    if (st == NULL || st->req_mode == ZIZHAN_CL_REQ_NONE) {
        return ZIZHAN_CL_ACTION_NONE;
    }
    const int32_t auth = __atomic_load_n(&st->auth_status, __ATOMIC_ACQUIRE);
    if (zizhan_cl_auth_is_denied(auth) != 0) {
        st->req_mode = ZIZHAN_CL_REQ_NONE;
        if (error_out != NULL) {
            *error_out = ZIZHAN_CL_ERR_DENIED;
        }
        return ZIZHAN_CL_ACTION_FAIL_ERROR;
    }
    const uint32_t cur_seq = __atomic_load_n(&st->state_seq, __ATOMIC_ACQUIRE);
    if (expected_seq != 0u && expected_seq != cur_seq) {
        return ZIZHAN_CL_ACTION_NONE;
    }

    if (live_opt != NULL && zizhan_gnss_snapshot_is_valid(live_opt) != 0) {
        (void)zizhan_cl_cache_store_snapshot(&st->cache, live_opt, now_ms);
        if (out_loc != NULL) {
            *out_loc = *live_opt;
        }
        st->delivered_since_start = 1u;
        if (st->req_mode == ZIZHAN_CL_REQ_ONE_SHOT) {
            st->req_mode = ZIZHAN_CL_REQ_NONE;
        }
        return ZIZHAN_CL_ACTION_DELIVER_LIVE;
    }

    if (now_ms < st->req_started_ms) {
        st->req_started_ms = now_ms;
        return ZIZHAN_CL_ACTION_NONE;
    }
    if (st->delivered_since_start == 0u && st->fallback_emitted == 0u &&
        (now_ms - st->req_started_ms) >= st->timeout_ms) {
        st->fallback_emitted = 1u;
        if (st->req_mode == ZIZHAN_CL_REQ_ONE_SHOT) {
            st->req_mode = ZIZHAN_CL_REQ_NONE;
        }
        ZizhanGnssSnapshot cached;
        if (zizhan_cl_cache_read(&st->cache, now_ms, &cached) != 0) {
            if (out_loc != NULL) {
                *out_loc = cached;
            }
            return ZIZHAN_CL_ACTION_DELIVER_CACHED;
        }
        if (error_out != NULL) {
            *error_out = ZIZHAN_CL_ERR_LOCATION_UNKNOWN;
        }
        return ZIZHAN_CL_ACTION_FAIL_ERROR;
    }
    return ZIZHAN_CL_ACTION_NONE;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_CLLOCATION18_H */
