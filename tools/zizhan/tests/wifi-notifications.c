/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include <assert.h>
#include <stdio.h>
#include "PongWifiNotify.h"

int main(void)
{
    struct pong_wifi_notification_queue q = {0};
    struct pong_wifi_notification out;
    assert(!pong_wifi_notification_pop(&q, &out));
    /* Preserve connect/down/connect edges, including their actual result
     * and key state, instead of reducing them to the last link level. */
    const struct pong_wifi_notification transitions[] = {
        {3, 0, -42, 1, 10}, {4, -1, 0, 0, 11}, {3, 0, -55, 1, 12},
        {3, 21, 0, 1, 13}, {3, 0, -31, 0, 14}
    };
    for (unsigned i = 0; i < sizeof(transitions)/sizeof(transitions[0]); ++i) {
        assert(pong_wifi_notification_push(&q, transitions[i]));
    }
    for (unsigned i = 0; i < sizeof(transitions)/sizeof(transitions[0]); ++i) {
        assert(pong_wifi_notification_pop(&q, &out));
        assert(out.kind == transitions[i].kind && out.result == transitions[i].result);
        assert(out.rssi == transitions[i].rssi && out.keyed == transitions[i].keyed && out.gen == transitions[i].gen);
    }
    /* Several laps exercise wrapped occupancy and full-queue refusal. */
    for (unsigned lap = 0; lap < 4; ++lap) {
        for (unsigned i = 0; i < PONG_WIFI_NOTIFY_CAPACITY; ++i) {
            struct pong_wifi_notification event = {1, (int)(lap*100+i), 0, 0, lap * 100u + i};
            assert(pong_wifi_notification_push(&q, event));
        }
        struct pong_wifi_notification extra = {3, 999, -20, 1, 999};
        assert(!pong_wifi_notification_push(&q, extra));
        for (unsigned i = 0; i < PONG_WIFI_NOTIFY_CAPACITY; ++i) {
            assert(pong_wifi_notification_pop(&q, &out));
            assert(out.result == (int)(lap*100+i));
        }
    }
    /* A failed interface discards pending successes before its terminal
     * failure notification; stale success must not reappear afterward. */
    assert(pong_wifi_notification_push(&q, transitions[0]));
    pong_wifi_notification_reset(&q);
    struct pong_wifi_notification failure = {5, 1, 0, 0, 0};
    assert(pong_wifi_notification_push(&q, failure));
    assert(pong_wifi_notification_pop(&q, &out) && out.kind == 5);
    assert(!pong_wifi_notification_pop(&q, &out));
    /* F-02: a successful WPA2 join publishes identity, link quality and RSN completion before
     * the data link turns on; KEV_DL_LINK_ON is the last step. Open networks skip RSN. A failed
     * join never turns the link on. */
    enum pong_wifi_assoc_step steps[PONG_WIFI_ASSOC_STEPS_MAX];
    unsigned n = pong_wifi_assoc_sequence(true, true, false, steps);
    const enum pong_wifi_assoc_step keyed[] = {
        PONG_WIFI_STEP_ASSOC_DONE, PONG_WIFI_STEP_SSID_CHANGED, PONG_WIFI_STEP_BSSID_CHANGED,
        PONG_WIFI_STEP_LINK_CHANGED, PONG_WIFI_STEP_RSN_DONE, PONG_WIFI_STEP_LINK_ON
    };
    assert(n == sizeof(keyed) / sizeof(keyed[0]));
    for (unsigned i = 0; i < n; ++i) {
        assert(steps[i] == keyed[i]);
    }
    n = pong_wifi_assoc_sequence(true, false, false, steps);
    assert(n == 5 && steps[3] == PONG_WIFI_STEP_LINK_CHANGED && steps[4] == PONG_WIFI_STEP_LINK_ON);
    for (unsigned i = 0; i < n; ++i) {
        assert(steps[i] != PONG_WIFI_STEP_RSN_DONE);
    }
    n = pong_wifi_assoc_sequence(false, true, false, steps);
    assert(n == 1 && steps[0] == PONG_WIFI_STEP_ASSOC_DONE);
    /* zizhan_wifi_notify_legacy=1: the pre-F-02 order, KEV_DL_LINK_ON first, then the same events. */
    n = pong_wifi_assoc_sequence(true, true, true, steps);
    const enum pong_wifi_assoc_step legacy_keyed[] = {
        PONG_WIFI_STEP_LINK_ON, PONG_WIFI_STEP_ASSOC_DONE, PONG_WIFI_STEP_SSID_CHANGED,
        PONG_WIFI_STEP_BSSID_CHANGED, PONG_WIFI_STEP_LINK_CHANGED, PONG_WIFI_STEP_RSN_DONE
    };
    assert(n == sizeof(legacy_keyed) / sizeof(legacy_keyed[0]));
    for (unsigned i = 0; i < n; ++i) {
        assert(steps[i] == legacy_keyed[i]);
    }
    n = pong_wifi_assoc_sequence(true, false, true, steps);
    assert(n == 5 && steps[0] == PONG_WIFI_STEP_LINK_ON && steps[1] == PONG_WIFI_STEP_ASSOC_DONE &&
           steps[4] == PONG_WIFI_STEP_LINK_CHANGED);
    n = pong_wifi_assoc_sequence(false, true, true, steps);
    assert(n == 1 && steps[0] == PONG_WIFI_STEP_ASSOC_DONE);
    /* Both orders deliver the same set of events; only LINK_ON moves. */
    for (int ok = 0; ok < 2; ++ok) {
        for (int key = 0; key < 2; ++key) {
            enum pong_wifi_assoc_step a[PONG_WIFI_ASSOC_STEPS_MAX], b[PONG_WIFI_ASSOC_STEPS_MAX];
            const unsigned na = pong_wifi_assoc_sequence(ok != 0, key != 0, false, a);
            const unsigned nb = pong_wifi_assoc_sequence(ok != 0, key != 0, true, b);
            assert(na == nb);
            unsigned seen_a = 0, seen_b = 0;
            for (unsigned i = 0; i < na; ++i) {
                seen_a |= 1u << a[i];
                seen_b |= 1u << b[i];
            }
            assert(seen_a == seen_b);
            assert(!ok || (a[na - 1] == PONG_WIFI_STEP_LINK_ON && b[0] == PONG_WIFI_STEP_LINK_ON));
        }
    }
    /* F-02 (lost-discover): WPA2 settle delay before KEV_DL_LINK_ON. */
    assert(pong_wifi_linkon_delay_ms(true, true, false, PONG_WIFI_LINKON_DELAY_DEFAULT_MS) == 250u);
    assert(pong_wifi_linkon_delay_ms(true, true, false, 0u) == 0u);
    assert(pong_wifi_linkon_delay_ms(true, true, false, 9999u) == PONG_WIFI_LINKON_DELAY_MAX_MS);
    assert(pong_wifi_linkon_delay_ms(true, false, false, 250u) == 0u);
    assert(pong_wifi_linkon_delay_ms(false, true, false, 250u) == 0u);
    assert(pong_wifi_linkon_delay_ms(true, true, true, 250u) == 0u);
    /* DU-343: Rapid 5 GHz BSSID/channel roam sequence (ch36 -> down -> ch149 ->
     * stale-gen discard on failure -> clean ch149 re-assoc) must preserve
     * monotonic generation order and never replay superseded link-up edges. */
    pong_wifi_notification_reset(&q);
    const struct pong_wifi_notification roam_seq[] = {
        {3, 0, -48, 1, 200}, /* initial 5 GHz ch36 assoc */
        {4, 0, 0, 0, 201},   /* fast roam disassoc */
        {3, 0, -39, 1, 202}, /* 5 GHz ch149 new BSSID assoc */
    };
    for (unsigned i = 0; i < sizeof(roam_seq) / sizeof(roam_seq[0]); ++i) {
        assert(pong_wifi_notification_push(&q, roam_seq[i]));
    }
    unsigned prev_gen = 0;
    for (unsigned i = 0; i < sizeof(roam_seq) / sizeof(roam_seq[0]); ++i) {
        assert(pong_wifi_notification_pop(&q, &out));
        assert(out.gen > prev_gen);
        assert(out.kind == roam_seq[i].kind && out.rssi == roam_seq[i].rssi);
        prev_gen = out.gen;
    }
    /* Mid-roam link failure wipes queued stale-gen assoc before publishing down. */
    assert(pong_wifi_notification_push(&q, roam_seq[0]));
    pong_wifi_notification_reset(&q);
    struct pong_wifi_notification roam_fail = {4, -1, 0, 0, 203};
    struct pong_wifi_notification roam_recover = {3, 0, -41, 1, 204};
    assert(pong_wifi_notification_push(&q, roam_fail));
    assert(pong_wifi_notification_push(&q, roam_recover));
    assert(pong_wifi_notification_pop(&q, &out) && out.kind == 4 && out.gen == 203);
    assert(pong_wifi_notification_pop(&q, &out) && out.kind == 3 && out.gen == 204);
    assert(!pong_wifi_notification_pop(&q, &out));
    puts("PASS: notification FIFO preserves link edges, bounds occupancy and removes stale completions on failure");
    puts("PASS: join delivery publishes SSID/BSSID/RSN before KEV_DL_LINK_ON, failures never link on");
    puts("PASS: zizhan_wifi_notify_legacy=1 restores link-on first with the same event set");
    puts("PASS: WPA2 link-on settle delay respects keyed/legacy/clamp bounds");
    puts("PASS: DU-343 5 GHz BSSID roam preserves monotonic generation order and discards stale assoc on failure");
    return 0;
}
