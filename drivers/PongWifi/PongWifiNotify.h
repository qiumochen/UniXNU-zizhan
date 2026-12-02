/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#ifndef PONG_WIFI_NOTIFY_H
#define PONG_WIFI_NOTIFY_H
#include <stdint.h>
#include <stdbool.h>

/* Protected by the network driver's lock. Producers never deliver socket
 * or ifnet events from the cooperative firmware dispatcher. */
struct pong_wifi_notification {
    uint32_t kind;
    int32_t result, rssi;
    uint32_t keyed;
};
#define PONG_WIFI_NOTIFY_CAPACITY 32
struct pong_wifi_notification_queue {
    struct pong_wifi_notification entries[PONG_WIFI_NOTIFY_CAPACITY];
    unsigned first, count;
};
static inline bool pong_wifi_notification_push(struct pong_wifi_notification_queue *q,
                                              struct pong_wifi_notification event)
{
    if (q->count == PONG_WIFI_NOTIFY_CAPACITY) return false;
    q->entries[(q->first + q->count) % PONG_WIFI_NOTIFY_CAPACITY] = event;
    ++q->count;
    return true;
}
static inline bool pong_wifi_notification_pop(struct pong_wifi_notification_queue *q,
                                             struct pong_wifi_notification *event)
{
    if (!q->count) return false;
    *event = q->entries[q->first];
    q->first = (q->first + 1) % PONG_WIFI_NOTIFY_CAPACITY;
    --q->count;
    return true;
}
static inline void pong_wifi_notification_reset(struct pong_wifi_notification_queue *q)
{
    q->first = q->count = 0;
}
/* F-02: delivery order for a successful join, as IO80211 drivers do it: the network identity
 * (SSID, BSSID), link quality and, for WPA2, the completed RSN handshake are published before the
 * data link turns on, and KEV_DL_LINK_ON is last. ipconfigd and wifid act on link-on (lease
 * reuse, "firstIPUpdateAfterSSIDTransition"), so they must already see the new network. A failed
 * join only reports association-done and never turns the link on. */
/* zizhan_wifi_notify_legacy=1 (boot argument, read once at interface start) restores the order shipped
 * before F-02 for device A/B runs and a one-argument fallback: KEV_DL_LINK_ON first, then
 * association-done, SSID, BSSID, link quality and RSN completion. Absent or 0 = the F-02 order. */
enum pong_wifi_assoc_step {
    PONG_WIFI_STEP_ASSOC_DONE = 1,
    PONG_WIFI_STEP_SSID_CHANGED,
    PONG_WIFI_STEP_BSSID_CHANGED,
    PONG_WIFI_STEP_LINK_CHANGED,
    PONG_WIFI_STEP_RSN_DONE,
    PONG_WIFI_STEP_LINK_ON
};
#define PONG_WIFI_ASSOC_STEPS_MAX 6
static inline unsigned pong_wifi_assoc_sequence(bool ok, bool keyed, bool legacy,
                                                enum pong_wifi_assoc_step out[PONG_WIFI_ASSOC_STEPS_MAX])
{
    unsigned n = 0;
    if (legacy) {
        if (ok) {
            out[n++] = PONG_WIFI_STEP_LINK_ON;
        }
        out[n++] = PONG_WIFI_STEP_ASSOC_DONE;
        if (!ok) {
            return n;
        }
        out[n++] = PONG_WIFI_STEP_SSID_CHANGED;
        out[n++] = PONG_WIFI_STEP_BSSID_CHANGED;
        out[n++] = PONG_WIFI_STEP_LINK_CHANGED;
        if (keyed) {
            out[n++] = PONG_WIFI_STEP_RSN_DONE;
        }
        return n;
    }
    out[n++] = PONG_WIFI_STEP_ASSOC_DONE;
    if (!ok) {
        return n;
    }
    out[n++] = PONG_WIFI_STEP_SSID_CHANGED;
    out[n++] = PONG_WIFI_STEP_BSSID_CHANGED;
    out[n++] = PONG_WIFI_STEP_LINK_CHANGED;
    if (keyed) {
        out[n++] = PONG_WIFI_STEP_RSN_DONE;
    }
    out[n++] = PONG_WIFI_STEP_LINK_ON;
    return n;
}
#endif
