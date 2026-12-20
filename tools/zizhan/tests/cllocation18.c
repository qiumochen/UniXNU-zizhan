/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include "zizhan-cllocation18.h"

static void test_pack_unpack_baseline(void) {
    ZizhanGnssSnapshot snap;
    /* 1. Round-trip pack/unpack with signed negative coordinates & altitude. */
    uint64_t sv = zizhan_gnss_pack_sv(1u, 2u, 14u, 8u, 423u, 77u);
    uint64_t ll = zizhan_gnss_pack_latlon(-338688197, 1512092955);
    uint64_t aa = zizhan_gnss_pack_accalt(38, -125);
    uint64_t vl = zizhan_gnss_pack_vel(142, 2745, 7u);
    assert(zizhan_gnss_unpack(sv, ll, aa, vl, &snap) == 1);
    assert(snap.engine_state == 1u && snap.fix_status == 2u);
    assert(snap.sv_visible == 14u && snap.sv_tracking == 8u && snap.sv_used == 7u);
    assert(snap.max_cn0_tenths == 423u && snap.seq == 77u);
    assert(snap.lat_e7 == -338688197 && snap.lon_e7 == 1512092955);
    assert(snap.hor_unc_dm == 38 && snap.alt_dm == -125);
    assert(snap.speed_cms == 142 && snap.heading_ddeg == 2745);

    /* 2. Unknown heading (< 0) round-trips as -1. */
    vl = zizhan_gnss_pack_vel(0, -1, 4u);
    assert(zizhan_gnss_unpack(sv, ll, aa, vl, &snap) == 1);
    assert(snap.heading_ddeg == -1 && snap.speed_cms == 0);

    /* 3. No fix (fix_status == 0), (0, 0), or out-of-range coordinates return 0 so native locationd is preserved. */
    assert(zizhan_gnss_unpack(zizhan_gnss_pack_sv(1u, 0u, 9u, 2u, 310u, 1u), ll, aa, vl, &snap) == 0);
    assert(snap.sv_visible == 9u && snap.sv_tracking == 2u);
    assert(zizhan_gnss_unpack(sv, zizhan_gnss_pack_latlon(0, 0), aa, vl, &snap) == 0);
    assert(zizhan_gnss_unpack(sv, zizhan_gnss_pack_latlon(950000000, 1200000000), aa, vl, &snap) == 0);

    /* 4. DU-539: Corrupted heading > 3600 (hdg > 3601) maps safely to -1 and negative hor_unc_dm clamps to 0. */
    uint64_t bad_vel = ((uint64_t)500u << 32) | ((uint64_t)4000u << 16) | 5u;
    uint64_t bad_aa = zizhan_gnss_pack_accalt(-25, 100);
    assert(zizhan_gnss_unpack(sv, ll, bad_aa, bad_vel, &snap) == 1);
    assert(snap.heading_ddeg == -1);
    assert(snap.hor_unc_dm == 0 && snap.alt_dm == 100);
    assert(zizhan_gnss_unpack(sv, ll, aa, vl, NULL) == 0);

    /* 5. DU-728: 360.0 deg heading (3600) normalizes to 0 deg [0, 360) in both pack and legacy unpack (3601). */
    uint64_t h360_vel = zizhan_gnss_pack_vel(250, 3600, 6u);
    assert(zizhan_gnss_unpack(sv, ll, aa, h360_vel, &snap) == 1);
    assert(snap.heading_ddeg == 0 && snap.speed_cms == 250 && snap.sv_used == 6u);
    uint64_t legacy_3601 = ((uint64_t)250u << 32) | ((uint64_t)3601u << 16) | 6u;
    assert(zizhan_gnss_unpack(sv, ll, aa, legacy_3601, &snap) == 1);
    assert(snap.heading_ddeg == 0);
}

static void test_uat53_permission_denied(void) {
    ZizhanClFallbackState st;
    int32_t err = -1;
    ZizhanGnssSnapshot out;

    /* Denied at request start immediately yields kCLErrorDenied and returns seq 0. */
    zizhan_cl_state_init(&st, ZIZHAN_CL_AUTH_DENIED, 60000ull, 2000ull);
    assert(zizhan_cl_state_begin_request(&st, ZIZHAN_CL_REQ_ONE_SHOT, 1000ull, &err) == 0u);
    assert(err == ZIZHAN_CL_ERR_DENIED);
    assert(st.req_mode == ZIZHAN_CL_REQ_NONE);

    /* Restricted also fails immediately with kCLErrorDenied. */
    zizhan_cl_state_set_auth(&st, ZIZHAN_CL_AUTH_RESTRICTED);
    err = -1;
    assert(zizhan_cl_state_begin_request(&st, ZIZHAN_CL_REQ_UPDATING, 1500ull, &err) == 0u);
    assert(err == ZIZHAN_CL_ERR_DENIED);

    /* Mid-flight permission revocation terminates active updating session with kCLErrorDenied. */
    zizhan_cl_state_set_auth(&st, ZIZHAN_CL_AUTH_AUTHORIZED_WHEN_USE);
    uint32_t seq = zizhan_cl_state_begin_request(&st, ZIZHAN_CL_REQ_UPDATING, 2000ull, &err);
    assert(seq != 0u && err == -1);
    zizhan_cl_state_set_auth(&st, ZIZHAN_CL_AUTH_DENIED);
    int act = zizhan_cl_state_poll(&st, seq, 2100ull, NULL, &out, &err);
    assert(act == ZIZHAN_CL_ACTION_FAIL_ERROR);
    assert(err == ZIZHAN_CL_ERR_DENIED);
    assert(st.req_mode == ZIZHAN_CL_REQ_NONE);
}

static void test_uat53_indoor_nofix_and_cache_ttl(void) {
    ZizhanClFallbackState st;
    ZizhanGnssSnapshot out;
    int32_t err = -1;

    /* 1. No cache + indoor no-fix -> fast fail with kCLErrorLocationUnknown at timeout. */
    zizhan_cl_state_init(&st, ZIZHAN_CL_AUTH_AUTHORIZED_ALWAYS, 10000ull, 2500ull);
    uint32_t seq = zizhan_cl_state_begin_request(&st, ZIZHAN_CL_REQ_ONE_SHOT, 10000ull, &err);
    assert(seq != 0u);
    assert(zizhan_cl_state_poll(&st, seq, 12499ull, NULL, &out, &err) == ZIZHAN_CL_ACTION_NONE);
    assert(zizhan_cl_state_poll(&st, seq, 12500ull, NULL, &out, &err) == ZIZHAN_CL_ACTION_FAIL_ERROR);
    assert(err == ZIZHAN_CL_ERR_LOCATION_UNKNOWN);
    assert(st.req_mode == ZIZHAN_CL_REQ_NONE);
    /* Polling again after completion is a clean no-op. */
    assert(zizhan_cl_state_poll(&st, seq, 15000ull, NULL, &out, &err) == ZIZHAN_CL_ACTION_NONE);

    /* 2. Synthetic coordinate injection -> indoor timeout delivers cached location within TTL. */
    assert(zizhan_cl_cache_inject_coords(&st.cache, -33.8688197, 151.2092955, 19.5, 12.0, 20000ull) == 1);
    seq = zizhan_cl_state_begin_request(&st, ZIZHAN_CL_REQ_ONE_SHOT, 21000ull, &err);
    assert(seq != 0u);
    assert(zizhan_cl_state_poll(&st, seq, 23499ull, NULL, &out, &err) == ZIZHAN_CL_ACTION_NONE);
    assert(zizhan_cl_state_poll(&st, seq, 23500ull, NULL, &out, &err) == ZIZHAN_CL_ACTION_DELIVER_CACHED);
    assert(out.lat_e7 == -338688197 && out.lon_e7 == 1512092955);
    assert(out.alt_dm == 195 && out.hor_unc_dm == 120);
    assert(st.cache.source == ZIZHAN_CL_CACHE_SRC_SYNTHETIC);

    /* 3. After cache TTL expires (cached_at=20000, ttl=10000 -> expired at 30001), indoor timeout
     *    must NOT return stale coordinates; must fast-fail with kCLErrorLocationUnknown. */
    seq = zizhan_cl_state_begin_request(&st, ZIZHAN_CL_REQ_ONE_SHOT, 29000ull, &err);
    assert(seq != 0u);
    err = -1;
    assert(zizhan_cl_state_poll(&st, seq, 31500ull, NULL, &out, &err) == ZIZHAN_CL_ACTION_FAIL_ERROR);
    assert(err == ZIZHAN_CL_ERR_LOCATION_UNKNOWN);

    /* 4. Clock rollback before cached_at_ms rejects cache read safely. */
    assert(zizhan_cl_cache_read(&st.cache, 19999ull, &out) == 0);
    zizhan_cl_cache_clear(&st.cache);
    assert(zizhan_cl_cache_read(&st.cache, 20500ull, &out) == 0);
}

static void test_uat53_nan_inf_and_invalid_coords(void) {
    ZizhanClOfflineCache cache;
    zizhan_cl_cache_init(&cache, 60000ull);

    const double qnan = (double)NAN;
    const double pinf = (double)INFINITY;
    const double ninf = -(double)INFINITY;

    assert(zizhan_cl_cache_inject_coords(&cache, qnan, 10.0, 0.0, 10.0, 1000ull) == 0);
    assert(zizhan_cl_cache_inject_coords(&cache, 10.0, qnan, 0.0, 10.0, 1000ull) == 0);
    assert(zizhan_cl_cache_inject_coords(&cache, pinf, 10.0, 0.0, 10.0, 1000ull) == 0);
    assert(zizhan_cl_cache_inject_coords(&cache, 10.0, ninf, 0.0, 10.0, 1000ull) == 0);
    assert(zizhan_cl_cache_inject_coords(&cache, 12.34, 56.78, qnan, 10.0, 1000ull) == 0);
    assert(zizhan_cl_cache_inject_coords(&cache, 12.34, 56.78, 5.0, pinf, 1000ull) == 0);
    assert(zizhan_cl_cache_inject_coords(&cache, 90.0001, 10.0, 0.0, 10.0, 1000ull) == 0);
    assert(zizhan_cl_cache_inject_coords(&cache, -90.0001, 10.0, 0.0, 10.0, 1000ull) == 0);
    assert(zizhan_cl_cache_inject_coords(&cache, 10.0, 180.0001, 0.0, 10.0, 1000ull) == 0);
    assert(zizhan_cl_cache_inject_coords(&cache, 10.0, -180.0001, 0.0, 10.0, 1000ull) == 0);
    assert(zizhan_cl_cache_inject_coords(&cache, 0.0, 0.0, 0.0, 10.0, 1000ull) == 0);
    assert(zizhan_cl_cache_inject_coords(&cache, 12.34, 56.78, 0.0, -1.0, 1000ull) == 0);
    assert(zizhan_cl_cache_inject_coords(&cache, 12.34, 56.78, -2000.0, 10.0, 1000ull) == 0);
    assert(zizhan_cl_cache_inject_coords(NULL, 12.34, 56.78, 0.0, 10.0, 1000ull) == 0);
    assert(cache.valid == 0u);
}

static void test_uat53_concurrent_transitions_and_live_fix(void) {
    ZizhanClFallbackState st;
    ZizhanGnssSnapshot live;
    ZizhanGnssSnapshot out;
    int32_t err = -1;

    zizhan_cl_state_init(&st, ZIZHAN_CL_AUTH_AUTHORIZED_ALWAYS, 60000ull, 1000ull);

    /* 1. Start updating -> stop -> restart: stale seq1 timer must be ignored! */
    uint32_t seq1 = zizhan_cl_state_begin_request(&st, ZIZHAN_CL_REQ_UPDATING, 5000ull, &err);
    assert(seq1 != 0u);
    zizhan_cl_state_stop(&st);
    assert(zizhan_cl_state_poll(&st, seq1, 7000ull, NULL, &out, &err) == ZIZHAN_CL_ACTION_NONE);

    uint32_t seq2 = zizhan_cl_state_begin_request(&st, ZIZHAN_CL_REQ_UPDATING, 5100ull, &err);
    assert(seq2 != 0u && seq2 != seq1);
    /* Stale seq1 callback firing past timeout must NOT trigger error on seq2. */
    assert(zizhan_cl_state_poll(&st, seq1, 9000ull, NULL, &out, &err) == ZIZHAN_CL_ACTION_NONE);
    assert(st.fallback_emitted == 0u);

    /* 2. Clock rollback on active request resets req_started_ms instead of instant false timeout. */
    assert(zizhan_cl_state_poll(&st, seq2, 4000ull, NULL, &out, &err) == ZIZHAN_CL_ACTION_NONE);
    assert(st.req_started_ms == 4000ull);
    assert(zizhan_cl_state_poll(&st, seq2, 4999ull, NULL, &out, &err) == ZIZHAN_CL_ACTION_NONE);

    /* 3. Live GNSS fix arrives before timeout -> delivers live, populates cache, suppresses error. */
    uint64_t sv = zizhan_gnss_pack_sv(1u, 2u, 12u, 8u, 410u, 9u);
    uint64_t ll = zizhan_gnss_pack_latlon(123456789, 987654321);
    uint64_t aa = zizhan_gnss_pack_accalt(45, 210);
    uint64_t vl = zizhan_gnss_pack_vel(0, -1, 6u);
    assert(zizhan_gnss_unpack(sv, ll, aa, vl, &live) == 1);

    assert(zizhan_cl_state_poll(&st, seq2, 4500ull, &live, &out, &err) == ZIZHAN_CL_ACTION_DELIVER_LIVE);
    assert(out.lat_e7 == 123456789 && out.lon_e7 == 987654321);
    assert(st.cache.valid == 1u && st.cache.source == ZIZHAN_CL_CACHE_SRC_GNSS_LIVE);
    assert(st.req_mode == ZIZHAN_CL_REQ_UPDATING);
    /* Later indoor blackout on the same updating session does not emit stale timeout error. */
    assert(zizhan_cl_state_poll(&st, seq2, 10000ull, NULL, &out, &err) == ZIZHAN_CL_ACTION_NONE);

    /* 4. New one-shot request indoors reuses the live-populated RAM cache within TTL. */
    zizhan_cl_state_stop(&st);
    uint32_t seq3 = zizhan_cl_state_begin_request(&st, ZIZHAN_CL_REQ_ONE_SHOT, 20000ull, &err);
    assert(zizhan_cl_state_poll(&st, seq3, 21000ull, NULL, &out, &err) == ZIZHAN_CL_ACTION_DELIVER_CACHED);
    assert(out.lat_e7 == 123456789 && out.lon_e7 == 987654321);

    /* Null pointer safety. */
    zizhan_cl_state_init(NULL, 3, 0ull, 0ull);
    zizhan_cl_state_set_auth(NULL, 2);
    zizhan_cl_state_stop(NULL);
    assert(zizhan_cl_state_begin_request(NULL, ZIZHAN_CL_REQ_ONE_SHOT, 0ull, NULL) == 0u);
    assert(zizhan_cl_state_poll(NULL, 0u, 0ull, NULL, NULL, NULL) == ZIZHAN_CL_ACTION_NONE);
}

int main(void) {
    test_pack_unpack_baseline();
    test_uat53_permission_denied();
    test_uat53_indoor_nofix_and_cache_ttl();
    test_uat53_nan_inf_and_invalid_coords();
    test_uat53_concurrent_transitions_and_live_fix();
    printf("PASS cllocation18\n");
    return 0;
}
