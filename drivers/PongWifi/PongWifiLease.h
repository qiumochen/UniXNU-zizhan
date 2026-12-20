/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#ifndef PONG_WIFI_LEASE_H
#define PONG_WIFI_LEASE_H
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>

#define PONG_WIFI_GET_LEASE 0x50574c01
#define PONG_WIFI_TEST_RECONNECT 0x50574c02
#define PONG_WIFI_LEASE_VERSION 2
#define PONG_WIFI_LEASE_DNS_MAX 4

struct pong_wifi_lease {
    uint32_t version, dns_count, lease_seconds, reserved;
    uint64_t link, sequence;
    uint8_t address[4], mask[4], router[4], dns[PONG_WIFI_LEASE_DNS_MAX][4];
};

static inline unsigned pong_wifi_be16(const uint8_t *p)
{
    if (!p) {
        return 0u;
    }
    return ((unsigned)p[0] << 8) | (unsigned)p[1];
}

/* Shared parser for the live DHCP witness. It returns only the fields used to
 * restore native publication. It does not change, accept, or transmit packets. */
static inline unsigned pong_wifi_dhcp_fields(const uint8_t *b, size_t n,
    const uint8_t mac[6], struct pong_wifi_lease *lease)
{
    if (!b || !mac || n < 241 || b[1] != 1 || b[2] != 6 || memcmp(b + 28, mac, 6) ||
        memcmp(b + 236, "\x63\x82\x53\x63", 4)) {
        return 0;
    }
    unsigned type = 0;
    bool end = false, classless = false, mask = false, router = false;
    struct pong_wifi_lease result = {};
    memcpy(result.address, b + 16, 4);
    for (size_t i = 240; i < n;) {
        const unsigned code = b[i++];
        if (!code) {
            continue;
        }
        if (code == 255) {
            end = true;
            break;
        }
        if (i == n) {
            return 0;
        }
        const unsigned len = b[i++];
        if (len > n - i) {
            return 0;
        }
        if (code == 53 && len == 1) {
            type = b[i];
        }
        if (code == 51 && len == 4) {
            result.lease_seconds = ((uint32_t)b[i] << 24) | ((uint32_t)b[i + 1] << 16) |
                                   ((uint32_t)b[i + 2] << 8) | b[i + 3];
        }
        if (code == 121 || code == 249) {
            classless = true;
        }
        if (code == 1 && len == 4) {
            memcpy(result.mask, b + i, 4);
            mask = true;
        }
        if (code == 3 && len >= 4 && len % 4 == 0) {
            memcpy(result.router, b + i, 4);
            router = true;
        }
        if (code == 6 && len % 4 == 0) {
            for (unsigned j = 0; j < len && result.dns_count < PONG_WIFI_LEASE_DNS_MAX; j += 4) {
                memcpy(result.dns[result.dns_count++], b + i + j, 4);
            }
        }
        i += len;
    }
    if (!end) {
        return 0;
    }
    if (type == 5 && b[0] == 2 && !classless && mask && router && result.dns_count && result.lease_seconds) {
        result.version = PONG_WIFI_LEASE_VERSION;
        if (lease) {
            *lease = result;
        }
    }
    return type;
}
struct pong_wifi_lease_tracker {
    struct pong_wifi_lease current;
    uint64_t link, sequence, expires, request_until;
    uint8_t xid[4];
    bool up, requested;
};

static inline void pong_wifi_lease_link(struct pong_wifi_lease_tracker *t, bool up)
{
    if (!t) {
        return;
    }
    if (up != t->up) {
        ++t->link;
    }
    t->up = up;
    t->requested = false;
    t->current.version = 0;
}

static inline void pong_wifi_lease_packet(struct pong_wifi_lease_tracker *t,
    bool out, unsigned type, const uint8_t *bootp, const struct pong_wifi_lease *ack, uint64_t seconds)
{
    if (!t || !bootp || !t->up) {
        return;
    }
    if (out && bootp[0] == 1) {
        if (type == 3) {
            memcpy(t->xid, bootp + 4, 4);
            t->request_until = (seconds > UINT64_MAX - 120ull) ? UINT64_MAX : (seconds + 120ull);
            t->requested = true;
        } else if (type == 4 || type == 7) {
            t->current.version = 0;
            t->requested = false;
        }
    } else if (!out && bootp[0] == 2 && (type == 5 || type == 6) &&
               t->requested && seconds < t->request_until && !memcmp(t->xid, bootp + 4, 4)) {
        t->requested = false;
        if (type == 6) {
            memset(&t->current, 0, sizeof(t->current));
            t->current.sequence = ++t->sequence;
            t->expires = 0;
        } else if (ack) {
            const uint64_t dur = (uint64_t)ack->lease_seconds;
            t->current = *ack;
            t->current.sequence = ++t->sequence;
            t->expires = (seconds > UINT64_MAX - dur) ? UINT64_MAX : (seconds + dur);
        }
    }
}

static inline struct pong_wifi_lease pong_wifi_lease_snapshot(const struct pong_wifi_lease_tracker *t, uint64_t seconds)
{
    struct pong_wifi_lease s = {};
    if (!t) {
        return s;
    }
    s.link = t->link;
    if (t->up && t->current.version && seconds < t->expires) {
        s = t->current;
        s.link = t->link;
    }
    return s;
}
/* F-02: what the DHCP client did between data-link up and its first ACK on this link. The
 * attended run showed "in dhcp 2 / out dhcp 6": four client messages went unanswered before the
 * lease, while Settings showed 169.254 for a while. Which messages they were separates the two
 * possible causes: unanswered DISCOVERs (data path or AP not ready yet at link-on) versus
 * unanswered REQUESTs before any DISCOVER (INIT-REBOOT of a lease from another network, which a
 * server must ignore, RFC 2131 4.3.2). Observation only: packets are never changed or sent. */
struct pong_wifi_dhcp_timeline {
    uint64_t link_ms, ack_ms;
    uint32_t links, out_total, out_discover, out_request, in_offer, in_nak;
    uint8_t first_out_type;
    bool up, acked;
};

static inline void pong_wifi_dhcp_timeline_link(struct pong_wifi_dhcp_timeline *t, bool up, uint64_t now_ms)
{
    if (!t) {
        return;
    }
    if (up && !t->up) {
        const uint32_t links = (t->links < UINT32_MAX) ? (t->links + 1u) : UINT32_MAX;
        memset(t, 0, sizeof(*t));
        t->links = links;
        t->link_ms = now_ms;
    }
    t->up = up;
}

/* Count client messages until the first ACK of this link; later renewals do not move it. */
static inline void pong_wifi_dhcp_timeline_packet(struct pong_wifi_dhcp_timeline *t, bool out,
    unsigned type, uint64_t now_ms)
{
    if (!t || !t->up || t->acked) {
        return;
    }
    if (out) {
        if (!t->out_total) {
            t->first_out_type = (type <= 255u) ? (uint8_t)type : 0u;
        }
        if (t->out_total < UINT32_MAX) {
            ++t->out_total;
        }
        if (type == 1) {
            if (t->out_discover < UINT32_MAX) {
                ++t->out_discover;
            }
        } else if (type == 3) {
            if (t->out_request < UINT32_MAX) {
                ++t->out_request;
            }
        }
        return;
    }
    if (type == 2) {
        if (t->in_offer < UINT32_MAX) {
            ++t->in_offer;
        }
    } else if (type == 6) {
        if (t->in_nak < UINT32_MAX) {
            ++t->in_nak;
        }
    } else if (type == 5) {
        t->acked = true;
        t->ack_ms = now_ms >= t->link_ms ? now_ms - t->link_ms : 0;
    }
}

enum pong_wifi_dhcp_delay {
    PONG_WIFI_DHCP_PENDING = 0,          /* no ACK yet on this link */
    PONG_WIFI_DHCP_DIRECT,               /* ACK for the first exchange (<= 2 client messages) */
    PONG_WIFI_DHCP_LOST_DISCOVER,        /* DISCOVERs retried before an OFFER came back */
    PONG_WIFI_DHCP_STALE_REBOOT,         /* REQUESTs for an old lease ignored/NAKed before DISCOVER */
    PONG_WIFI_DHCP_RETRIED               /* other retries */
};

static inline enum pong_wifi_dhcp_delay pong_wifi_dhcp_timeline_class(const struct pong_wifi_dhcp_timeline *t)
{
    if (!t || !t->acked) {
        return PONG_WIFI_DHCP_PENDING;
    }
    if (t->out_total <= 2u) {
        return PONG_WIFI_DHCP_DIRECT;
    }
    if (t->first_out_type == 3 && (t->in_nak || t->out_request > 1u) && t->out_discover) {
        return PONG_WIFI_DHCP_STALE_REBOOT;
    }
    if (t->out_discover > 1u) {
        return PONG_WIFI_DHCP_LOST_DISCOVER;
    }
    return PONG_WIFI_DHCP_RETRIED;
}

static inline const char *pong_wifi_dhcp_delay_name(enum pong_wifi_dhcp_delay d)
{
    switch (d) {
    case PONG_WIFI_DHCP_PENDING: return "pending";
    case PONG_WIFI_DHCP_DIRECT: return "direct";
    case PONG_WIFI_DHCP_LOST_DISCOVER: return "lost-discover";
    case PONG_WIFI_DHCP_STALE_REBOOT: return "stale-init-reboot";
    case PONG_WIFI_DHCP_RETRIED: return "retried";
    }
    return "unknown";
}

/* F-02 (lost-discover): while the initial DHCP exchange on a freshly brought-up link
 * has not yet received an ACK, keep 802.11 CAM awake for a bounded window so an early
 * display-off transition does not enable 802.11 power save and drop DHCP OFFER/ACK. */
#define PONG_WIFI_DHCP_PS_HOLD_MS 15000ull

static inline int pong_wifi_dhcp_ps_inhibit(const struct pong_wifi_dhcp_timeline *t,
                                            uint64_t now_ms)
{
    if (!t || !t->up || t->acked) {
        return 0;
    }
    if (now_ms < t->link_ms) {
        return 0;
    }
    return (now_ms - t->link_ms) < PONG_WIFI_DHCP_PS_HOLD_MS ? 1 : 0;
}
#endif
