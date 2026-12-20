/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Cross-process IOSurfaceSharedEvent core state machine for Darwin 24 / iPadOS 18 (22H374).
 *
 * Verified against live 22H374 klog (Maps, Photos, icloudmailagent) and Darwin 24 IOSurface.framework:
 *   - IOConnectCallMethod selector 36 (0x24): createSharedEvent(options) -> (eventPort, globalTraceID)
 *   - IOConnectCallAsyncMethod selector 40 (0x28): addEventListener(wakePort, asyncRef[3])
 *   - IOConnectCallMethod selector 41 (0x29): removeEventListener(eventPort)
 *   - IOConnectTrap3 index 6: waitUntilSignaledValue(eventPort, targetValue, timeoutMs)
 *   - IOConnectTrap2 index 7: setSignaledValue(eventPort, newValue)
 *
 * Pure freestanding C11/C++ header so both host ASan/UBSan tests and MiniIOSurface.cpp share
 * identical monotonic-value, rollback-guard, listener-delivery, and cleanup semantics. */
#ifndef ZIZHAN_SHARED_EVENT_PLAN_H
#define ZIZHAN_SHARED_EVENT_PLAN_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#ifndef ZIZHAN_SE_INLINE
#define ZIZHAN_SE_INLINE static inline
#endif

#define ZIZHAN_IOSURFACE_METHOD_CREATE_SHARED_EVENT       36u
#define ZIZHAN_IOSURFACE_METHOD_ADD_EVENT_LISTENER        40u
#define ZIZHAN_IOSURFACE_METHOD_REMOVE_EVENT_LISTENER     41u
#define ZIZHAN_IOSURFACE_TRAP_WAIT_SHARED_EVENT           6u
#define ZIZHAN_IOSURFACE_TRAP_SIGNAL_SHARED_EVENT         7u

#define ZIZHAN_SE_OPT_ALLOW_ROLLBACK                      (1u << 0)

#define ZIZHAN_SE_MAX_EVENTS                              64u
#define ZIZHAN_SE_MAX_LISTENERS                           64u
#define ZIZHAN_SE_MAX_PENDING_NOTIF                       128u

#define ZIZHAN_SE_OK                                      0
#define ZIZHAN_SE_ERR_ARG                                 (-1)
#define ZIZHAN_SE_ERR_FULL                                (-2)
#define ZIZHAN_SE_ERR_NOT_FOUND                           (-3)
#define ZIZHAN_SE_ERR_ROLLBACK                            (-4)

typedef struct {
    uint32_t in_use;
    uint32_t event_id;       /* opaque cross-process port/token identifier (>= 1) */
    uint64_t trace_id;       /* globally unique monotonic trace object ID */
    uint32_t options;        /* ZIZHAN_SE_OPT_* */
    uint32_t ref_count;
    uint64_t signaled_value;
} ZizhanSharedEventSlot;

typedef struct {
    uint32_t in_use;
    uint32_t client_id;      /* owning IOSurfaceRootUserClient instance ID */
    uint64_t wake_port;      /* Mach notification port token */
    uint64_t async_ref[3];   /* caller asyncRef[0..2] */
} ZizhanSharedEventListenerSlot;

typedef struct {
    uint32_t in_use;
    uint32_t event_id;
    uint32_t listener_idx;
    uint64_t target_value;
    uint64_t block_cookie;   /* opaque caller callback cookie */
} ZizhanSharedEventWaiter;

typedef struct {
    uint32_t event_id;
    uint32_t client_id;
    uint64_t wake_port;
    uint64_t reached_value;
    uint64_t block_cookie;
} ZizhanSharedEventDelivery;

typedef struct {
    uint32_t next_event_id;
    uint64_t next_trace_id;
    ZizhanSharedEventSlot events[ZIZHAN_SE_MAX_EVENTS];
    ZizhanSharedEventListenerSlot listeners[ZIZHAN_SE_MAX_LISTENERS];
    ZizhanSharedEventWaiter waiters[ZIZHAN_SE_MAX_PENDING_NOTIF];
} ZizhanSharedEventTable;

ZIZHAN_SE_INLINE void zizhan_se_table_init(ZizhanSharedEventTable *t) {
    if (!t) {
        return;
    }
    uint8_t *p = (uint8_t *)t;
    for (size_t i = 0u; i < sizeof(*t); ++i) {
        p[i] = 0u;
    }
    t->next_event_id = 1u;
    t->next_trace_id = 0x1000u;
}

ZIZHAN_SE_INLINE ZizhanSharedEventSlot *zizhan_se_find_event(ZizhanSharedEventTable *t, uint32_t event_id) {
    if (!t || event_id == 0u) {
        return NULL;
    }
    for (uint32_t i = 0u; i < ZIZHAN_SE_MAX_EVENTS; ++i) {
        if (t->events[i].in_use && t->events[i].event_id == event_id) {
            return &t->events[i];
        }
    }
    return NULL;
}

ZIZHAN_SE_INLINE void zizhan_se_clear_waiter(ZizhanSharedEventWaiter *w) {
    if (!w) {
        return;
    }
    w->in_use = 0u;
    w->event_id = 0u;
    w->listener_idx = 0u;
    w->target_value = 0ull;
    w->block_cookie = 0ull;
}

ZIZHAN_SE_INLINE int zizhan_se_create(ZizhanSharedEventTable *t,
                                      uint32_t options,
                                      uint32_t *out_event_id,
                                      uint64_t *out_trace_id) {
    if (!t || !out_event_id || !out_trace_id) {
        return ZIZHAN_SE_ERR_ARG;
    }
    for (uint32_t i = 0u; i < ZIZHAN_SE_MAX_EVENTS; ++i) {
        if (!t->events[i].in_use) {
            uint32_t eid = 0u;
            for (uint32_t tries = 0u; tries < ZIZHAN_SE_MAX_EVENTS + 2u; ++tries) {
                uint32_t cand = t->next_event_id++;
                if (cand != 0u && zizhan_se_find_event(t, cand) == NULL) {
                    eid = cand;
                    break;
                }
            }
            if (eid == 0u) {
                return ZIZHAN_SE_ERR_FULL;
            }
            uint64_t tid = t->next_trace_id++;
            if (tid == 0ull) {
                tid = t->next_trace_id++;
            }
            t->events[i].in_use = 1u;
            t->events[i].event_id = eid;
            t->events[i].trace_id = tid;
            t->events[i].options = options;
            t->events[i].ref_count = 1u;
            t->events[i].signaled_value = 0ull;
            *out_event_id = eid;
            *out_trace_id = tid;
            return ZIZHAN_SE_OK;
        }
    }
    return ZIZHAN_SE_ERR_FULL;
}

ZIZHAN_SE_INLINE int zizhan_se_retain(ZizhanSharedEventTable *t, uint32_t event_id) {
    ZizhanSharedEventSlot *s = zizhan_se_find_event(t, event_id);
    if (!s) {
        return ZIZHAN_SE_ERR_NOT_FOUND;
    }
    if (s->ref_count == UINT32_MAX) {
        return ZIZHAN_SE_ERR_FULL;
    }
    s->ref_count++;
    return ZIZHAN_SE_OK;
}

ZIZHAN_SE_INLINE int zizhan_se_release(ZizhanSharedEventTable *t, uint32_t event_id) {
    ZizhanSharedEventSlot *s = zizhan_se_find_event(t, event_id);
    if (!s) {
        return ZIZHAN_SE_ERR_NOT_FOUND;
    }
    if (s->ref_count > 1u) {
        s->ref_count--;
        return ZIZHAN_SE_OK;
    }
    for (uint32_t i = 0u; i < ZIZHAN_SE_MAX_PENDING_NOTIF; ++i) {
        if (t->waiters[i].in_use && t->waiters[i].event_id == event_id) {
            zizhan_se_clear_waiter(&t->waiters[i]);
        }
    }
    s->in_use = 0u;
    s->event_id = 0u;
    s->trace_id = 0ull;
    s->options = 0u;
    s->ref_count = 0u;
    s->signaled_value = 0ull;
    return ZIZHAN_SE_OK;
}

ZIZHAN_SE_INLINE int zizhan_se_add_listener(ZizhanSharedEventTable *t,
                                            uint32_t client_id,
                                            uint64_t wake_port,
                                            const uint64_t async_ref[3],
                                            uint32_t *out_listener_idx) {
    if (!t || client_id == 0u || wake_port == 0ull || !out_listener_idx) {
        return ZIZHAN_SE_ERR_ARG;
    }
    for (uint32_t i = 0u; i < ZIZHAN_SE_MAX_LISTENERS; ++i) {
        if (t->listeners[i].in_use &&
            t->listeners[i].client_id == client_id &&
            t->listeners[i].wake_port == wake_port) {
            if (async_ref) {
                for (uint32_t k = 0u; k < 3u; ++k) {
                    t->listeners[i].async_ref[k] = async_ref[k];
                }
            }
            *out_listener_idx = i;
            return ZIZHAN_SE_OK;
        }
    }
    for (uint32_t i = 0u; i < ZIZHAN_SE_MAX_LISTENERS; ++i) {
        if (!t->listeners[i].in_use) {
            t->listeners[i].in_use = 1u;
            t->listeners[i].client_id = client_id;
            t->listeners[i].wake_port = wake_port;
            for (uint32_t k = 0u; k < 3u; ++k) {
                t->listeners[i].async_ref[k] = async_ref ? async_ref[k] : 0ull;
            }
            *out_listener_idx = i;
            return ZIZHAN_SE_OK;
        }
    }
    return ZIZHAN_SE_ERR_FULL;
}

ZIZHAN_SE_INLINE int zizhan_se_remove_listener(ZizhanSharedEventTable *t,
                                               uint32_t client_id,
                                               uint64_t wake_port) {
    if (!t || client_id == 0u) {
        return ZIZHAN_SE_ERR_ARG;
    }
    int found = 0;
    for (uint32_t i = 0u; i < ZIZHAN_SE_MAX_LISTENERS; ++i) {
        if (t->listeners[i].in_use &&
            t->listeners[i].client_id == client_id &&
            (wake_port == 0ull || t->listeners[i].wake_port == wake_port)) {
            for (uint32_t w = 0u; w < ZIZHAN_SE_MAX_PENDING_NOTIF; ++w) {
                if (t->waiters[w].in_use && t->waiters[w].listener_idx == i) {
                    zizhan_se_clear_waiter(&t->waiters[w]);
                }
            }
            t->listeners[i].in_use = 0u;
            t->listeners[i].client_id = 0u;
            t->listeners[i].wake_port = 0ull;
            for (uint32_t k = 0u; k < 3u; ++k) {
                t->listeners[i].async_ref[k] = 0ull;
            }
            found = 1;
        }
    }
    return found ? ZIZHAN_SE_OK : ZIZHAN_SE_ERR_NOT_FOUND;
}

ZIZHAN_SE_INLINE int zizhan_se_cancel_waiter(ZizhanSharedEventTable *t,
                                             uint32_t event_id,
                                             uint32_t listener_idx,
                                             uint64_t block_cookie,
                                             uint32_t *out_canceled) {
    if (!t || event_id == 0u || listener_idx >= ZIZHAN_SE_MAX_LISTENERS) {
        return ZIZHAN_SE_ERR_ARG;
    }
    uint32_t canceled = 0u;
    for (uint32_t w = 0u; w < ZIZHAN_SE_MAX_PENDING_NOTIF; ++w) {
        if (t->waiters[w].in_use &&
            t->waiters[w].event_id == event_id &&
            t->waiters[w].listener_idx == listener_idx &&
            t->waiters[w].block_cookie == block_cookie) {
            zizhan_se_clear_waiter(&t->waiters[w]);
            ++canceled;
        }
    }
    if (out_canceled) {
        *out_canceled = canceled;
    }
    return ZIZHAN_SE_OK;
}

ZIZHAN_SE_INLINE int zizhan_se_notify_at(ZizhanSharedEventTable *t,
                                         uint32_t event_id,
                                         uint32_t listener_idx,
                                         uint64_t target_value,
                                         uint64_t block_cookie,
                                         ZizhanSharedEventDelivery *out_immediate,
                                         int *out_fired_immediately) {
    if (!t || !out_fired_immediately || listener_idx >= ZIZHAN_SE_MAX_LISTENERS ||
        !t->listeners[listener_idx].in_use) {
        return ZIZHAN_SE_ERR_ARG;
    }
    *out_fired_immediately = 0;
    ZizhanSharedEventSlot *s = zizhan_se_find_event(t, event_id);
    if (!s) {
        return ZIZHAN_SE_ERR_NOT_FOUND;
    }
    if (s->signaled_value >= target_value) {
        *out_fired_immediately = 1;
        if (out_immediate) {
            out_immediate->event_id = event_id;
            out_immediate->client_id = t->listeners[listener_idx].client_id;
            out_immediate->wake_port = t->listeners[listener_idx].wake_port;
            out_immediate->reached_value = s->signaled_value;
            out_immediate->block_cookie = block_cookie;
        }
        return ZIZHAN_SE_OK;
    }
    for (uint32_t w = 0u; w < ZIZHAN_SE_MAX_PENDING_NOTIF; ++w) {
        if (!t->waiters[w].in_use) {
            t->waiters[w].in_use = 1u;
            t->waiters[w].event_id = event_id;
            t->waiters[w].listener_idx = listener_idx;
            t->waiters[w].target_value = target_value;
            t->waiters[w].block_cookie = block_cookie;
            return ZIZHAN_SE_OK;
        }
    }
    return ZIZHAN_SE_ERR_FULL;
}

ZIZHAN_SE_INLINE int zizhan_se_signal(ZizhanSharedEventTable *t,
                                      uint32_t event_id,
                                      uint64_t new_value,
                                      ZizhanSharedEventDelivery *out_deliveries,
                                      uint32_t max_deliveries,
                                      uint32_t *out_delivery_count) {
    if (!t || !out_delivery_count || (!out_deliveries && max_deliveries > 0u)) {
        return ZIZHAN_SE_ERR_ARG;
    }
    *out_delivery_count = 0u;
    ZizhanSharedEventSlot *s = zizhan_se_find_event(t, event_id);
    if (!s) {
        return ZIZHAN_SE_ERR_NOT_FOUND;
    }
    if (new_value < s->signaled_value && (s->options & ZIZHAN_SE_OPT_ALLOW_ROLLBACK) == 0u) {
        return ZIZHAN_SE_ERR_ROLLBACK;
    }
    s->signaled_value = new_value;

    uint32_t count = 0u;
    for (uint32_t w = 0u; w < ZIZHAN_SE_MAX_PENDING_NOTIF; ++w) {
        if (!t->waiters[w].in_use || t->waiters[w].event_id != event_id) {
            continue;
        }
        if (s->signaled_value >= t->waiters[w].target_value) {
            const uint32_t li = t->waiters[w].listener_idx;
            if (li >= ZIZHAN_SE_MAX_LISTENERS || !t->listeners[li].in_use) {
                zizhan_se_clear_waiter(&t->waiters[w]);
            } else if (out_deliveries && count < max_deliveries) {
                out_deliveries[count].event_id = event_id;
                out_deliveries[count].client_id = t->listeners[li].client_id;
                out_deliveries[count].wake_port = t->listeners[li].wake_port;
                out_deliveries[count].reached_value = s->signaled_value;
                out_deliveries[count].block_cookie = t->waiters[w].block_cookie;
                ++count;
                zizhan_se_clear_waiter(&t->waiters[w]);
            }
        }
    }
    *out_delivery_count = count;
    return ZIZHAN_SE_OK;
}

ZIZHAN_SE_INLINE int zizhan_se_query_value(ZizhanSharedEventTable *t,
                                           uint32_t event_id,
                                           uint64_t *out_value) {
    if (!t || !out_value) {
        return ZIZHAN_SE_ERR_ARG;
    }
    ZizhanSharedEventSlot *s = zizhan_se_find_event(t, event_id);
    if (!s) {
        return ZIZHAN_SE_ERR_NOT_FOUND;
    }
    *out_value = s->signaled_value;
    return ZIZHAN_SE_OK;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_SHARED_EVENT_PLAN_H */
