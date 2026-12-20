/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Pure header-only deterministic QCA6490 board MAC derivation (Phase 102 / UAT-47).
 * Derives 02:03:7f:XX:YY:ZZ from /chosen unique-chip-id (+ optional chip-id) with
 * zero IOKit/OS dependencies so kernel PongWifiPlatform.cpp and host ASan/UBSan tests
 * execute the exact same source. */
#ifndef ZIZHAN_WIFI_MAC_PLAN_H
#define ZIZHAN_WIFI_MAC_PLAN_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    ZIZHAN_WIFI_MAC_LEN = 6u,
    ZIZHAN_WIFI_MIN_ECID_LEN = 8u,
    ZIZHAN_WIFI_MAX_ID_LEN = 64u,
    ZIZHAN_WIFI_MAC_OUI_0 = 0x02u, /* IEEE 802 locally-administered unicast */
    ZIZHAN_WIFI_MAC_OUI_1 = 0x03u,
    ZIZHAN_WIFI_MAC_OUI_2 = 0x7fu
};

typedef enum {
    ZIZHAN_WIFI_MAC_SOURCE_NONE = 0,
    ZIZHAN_WIFI_MAC_SOURCE_EXPLICIT = 1,
    ZIZHAN_WIFI_MAC_SOURCE_DERIVED = 2
} ZizhanWifiMacSource;

typedef struct {
    uint32_t random_mac_flag;
    const uint8_t *explicit_mac;
    size_t explicit_mac_len;
    const uint8_t *unique_chip_id;
    size_t unique_chip_id_len;
    const uint8_t *chip_id;
    size_t chip_id_len;
} ZizhanWifiMacInput;

static inline int zizhan_wifi_mac_is_valid_unicast(const uint8_t mac[6])
{
    if (mac == NULL) {
        return 0;
    }
    if ((mac[0] & 0x01u) != 0u) {
        return 0;
    }
    unsigned any_nonzero = 0u;
    unsigned all_ff = 1u;
    for (size_t i = 0u; i < ZIZHAN_WIFI_MAC_LEN; ++i) {
        if (mac[i] != 0x00u) {
            any_nonzero = 1u;
        }
        if (mac[i] != 0xffu) {
            all_ff = 0u;
        }
    }
    if (any_nonzero == 0u || all_ff != 0u) {
        return 0;
    }
    return 1;
}

static inline int zizhan_wifi_derive_board_mac(const ZizhanWifiMacInput *in,
                                               uint8_t out[6],
                                               ZizhanWifiMacSource *source_out)
{
    if (source_out != NULL) {
        *source_out = ZIZHAN_WIFI_MAC_SOURCE_NONE;
    }
    if (out == NULL) {
        return -1;
    }
    for (size_t i = 0u; i < ZIZHAN_WIFI_MAC_LEN; ++i) {
        out[i] = 0u;
    }
    if (in == NULL) {
        return -1;
    }
    if (in->random_mac_flag != 0u) {
        return -1;
    }
    if (in->explicit_mac != NULL &&
        in->explicit_mac_len == ZIZHAN_WIFI_MAC_LEN &&
        zizhan_wifi_mac_is_valid_unicast(in->explicit_mac) != 0) {
        for (size_t i = 0u; i < ZIZHAN_WIFI_MAC_LEN; ++i) {
            out[i] = in->explicit_mac[i];
        }
        if (source_out != NULL) {
            *source_out = ZIZHAN_WIFI_MAC_SOURCE_EXPLICIT;
        }
        return 0;
    }
    if (in->unique_chip_id == NULL ||
        in->unique_chip_id_len < ZIZHAN_WIFI_MIN_ECID_LEN ||
        in->unique_chip_id_len > ZIZHAN_WIFI_MAX_ID_LEN) {
        return -1;
    }
    if (in->chip_id_len > ZIZHAN_WIFI_MAX_ID_LEN) {
        return -1;
    }
    if (in->chip_id == NULL && in->chip_id_len != 0u) {
        return -1;
    }

    unsigned all_zero = 1u;
    unsigned all_ff = 1u;
    for (size_t i = 0u; i < in->unique_chip_id_len; ++i) {
        if (in->unique_chip_id[i] != 0x00u) {
            all_zero = 0u;
        }
        if (in->unique_chip_id[i] != 0xffu) {
            all_ff = 0u;
        }
    }
    if (all_zero != 0u || all_ff != 0u) {
        return -1;
    }

    uint64_t seed = 0x5a495a48414e5746ULL; /* "ZIZHANWF" */
    for (size_t i = 0u; i < in->unique_chip_id_len; ++i) {
        seed ^= (uint64_t)in->unique_chip_id[i];
        seed *= 0x100000001b3ULL;
    }
    if (in->chip_id != NULL && in->chip_id_len > 0u) {
        for (size_t i = 0u; i < in->chip_id_len; ++i) {
            seed ^= ((uint64_t)in->chip_id[i]) << 8u;
            seed *= 0x100000001b3ULL;
        }
    }

    /* SplitMix64 finalizer */
    uint64_t h = seed + 0x9e3779b97f4a7c15ULL;
    h = (h ^ (h >> 30u)) * 0xbf58476d1ce4e5b9ULL;
    h = (h ^ (h >> 27u)) * 0x94d049bb133111ebULL;
    h = h ^ (h >> 31u);

    out[0] = (uint8_t)ZIZHAN_WIFI_MAC_OUI_0;
    out[1] = (uint8_t)ZIZHAN_WIFI_MAC_OUI_1;
    out[2] = (uint8_t)ZIZHAN_WIFI_MAC_OUI_2;
    out[3] = (uint8_t)((h >> 16u) & 0xffu);
    out[4] = (uint8_t)((h >> 8u) & 0xffu);
    out[5] = (uint8_t)(h & 0xffu);
    if ((out[3] | out[4] | out[5]) == 0u) {
        out[5] = 0x01u;
    }
    if (source_out != NULL) {
        *source_out = ZIZHAN_WIFI_MAC_SOURCE_DERIVED;
    }
    return 0;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_WIFI_MAC_PLAN_H */
