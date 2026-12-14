/* Pong adaptation (NothingOSS qti_battery_charger.c), renumbered for zizhan's Xiaomi firmware as UniXNU-sheng; no charger writes. */
/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "ShengBattmgr.h"
#include "ZizhanBatteryPolicy.h"

/* Battery properties as this board's firmware numbers them (one more after charge control limit max than the common list): status 0,
 * health 1, present 2, charge type 3, capacity 4 (hundredths of a percent), SOH 5, OCV 6, voltage now 7 (uV), voltage max 8, current
 * now 9 (uA), thermal level 10, its max 11, charge current 12 (uA), temperature 13 (hundredths of a degree), technology 14, charge
 * counter 15 (uAh), cycle count 16, full design 17 (uAh), full 18 (uAh), model 19 (a string), time to full 20 (s), time to empty 21 (s).
 * USB: online 0, voltage now 1 (uV), voltage max 2, current now 3 (uA), current max 4, input current limit 5, type 6, adapter type 7.
 * Board: battery authenticated 3, adapter type 7, PD adapter authenticated 0x18, input suspended 0x2a, adapter watts 0x33, the fuel
 * gauges 0x8a/0x8b and 0xa6/0xa7, second cell authenticated 0xa5. */
/* zizhan (docs/progress/2026-11-01-battery.md): Xiaomi's battery manager inserts one property at 12, as UniXNU-sheng found on its
 * Xiaomi SM8550 (porting.toml: "Battery properties after 11 are shifted by one"): temperature 13, charge counter 15, cycles 16, design
 * 17, full 18, time to full 20, to empty 21. Pong (Nothing) used the unshifted QTI numbers; checked against Android's sysfs on this
 * phone (g204: property 12 read as a temperature of 0). */
static const struct {uint8_t opcode, property, slow;} kFields[BmFields] = {
    [BmStatus] = {SHENG_BATTMGR_OP_BATTERY_GET, 0, 0},
    [BmPresent] = {SHENG_BATTMGR_OP_BATTERY_GET, 2, 0},
    [BmCapacity] = {SHENG_BATTMGR_OP_BATTERY_GET, 4, 0},
    [BmVoltage] = {SHENG_BATTMGR_OP_BATTERY_GET, 7, 0},
    [BmCurrent] = {SHENG_BATTMGR_OP_BATTERY_GET, 9, 0},
    [BmTemperature] = {SHENG_BATTMGR_OP_BATTERY_GET, 13, 0},
    [BmCharge] = {SHENG_BATTMGR_OP_BATTERY_GET, 15, 0},
    [BmUsbOnline] = {SHENG_BATTMGR_OP_USB_GET, 0, 0},
    [BmUsbType] = {SHENG_BATTMGR_OP_USB_GET, 6, 0},
    [BmUsbVoltage] = {SHENG_BATTMGR_OP_USB_GET, 1, 0},
    [BmUsbCurrent] = {SHENG_BATTMGR_OP_USB_GET, 3, 0},
    [BmTimeToEmpty] = {SHENG_BATTMGR_OP_BATTERY_GET, 21, 0},
    [BmTimeToFull] = {SHENG_BATTMGR_OP_BATTERY_GET, 20, 0},
    /* the fuel gauges: remaining and full charge of each (mAh) */
    [BmGauge1Remaining] = {SHENG_BATTMGR_OP_BOARD_GET, 0x8a, 0},
    [BmGauge1Full] = {SHENG_BATTMGR_OP_BOARD_GET, 0x8b, 0},
    [BmGauge2Remaining] = {SHENG_BATTMGR_OP_BOARD_GET, 0xa6, 0},
    [BmGauge2Full] = {SHENG_BATTMGR_OP_BOARD_GET, 0xa7, 0},
    [BmFull] = {SHENG_BATTMGR_OP_BATTERY_GET, 18, 1},
    [BmDesign] = {SHENG_BATTMGR_OP_BATTERY_GET, 17, 1},
    [BmCycles] = {SHENG_BATTMGR_OP_BATTERY_GET, 16, 1},
    [BmUsbAdapter] = {SHENG_BATTMGR_OP_USB_GET, 7, 0},
    [BmUsbLimit] = {SHENG_BATTMGR_OP_USB_GET, 5, 0},
    [BmUsbMax] = {SHENG_BATTMGR_OP_USB_GET, 4, 0},
    [BmChargeType] = {SHENG_BATTMGR_OP_BATTERY_GET, 3, 0},
    [BmThermalLevel] = {SHENG_BATTMGR_OP_BATTERY_GET, 10, 0},
    [BmChargeCurrent] = {SHENG_BATTMGR_OP_BATTERY_GET, 12, 0},
    [BmRealType] = {SHENG_BATTMGR_OP_BOARD_GET, 0x07, 0},
    [BmPowerMax] = {SHENG_BATTMGR_OP_BOARD_GET, 0x33, 0},
    [BmPdVerified] = {SHENG_BATTMGR_OP_BOARD_GET, 0x18, 0},
    [BmAuthentic] = {SHENG_BATTMGR_OP_BOARD_GET, 0x03, 1},
    [BmSlaveAuthentic] = {SHENG_BATTMGR_OP_BOARD_GET, 0xa5, 1},
    [BmInputSuspend] = {SHENG_BATTMGR_OP_BOARD_GET, 0x2a, 0},
    [BmHealth] = {SHENG_BATTMGR_OP_BATTERY_GET, 1, 1},
    [BmSoh] = {SHENG_BATTMGR_OP_BATTERY_GET, 5, 1},
};
#define NO_CYCLE 0xff

/* DAILY-02 (BAT-1): Verified SM8475 (zizhan / mi8450 qti_battery_charger.ko) OEM BOARD_GET IDs.
 * Preserves ShengBmBoardSheng (1) unchanged for PongPlatform24 / SM8550 compatibility. */
uint8_t sheng_bm_board_property_zizhan(unsigned field)
{
    switch (field) {
    case BmAuthentic:        return 0x03u; /* authentic */
    case BmRealType:         return 0x06u; /* real_type (0x07 on mi8450 is verify_process) */
    case BmPdVerified:       return 0x13u; /* pd_verifed (0x18 on mi8450 is bq2597x_bus_current -> errors=1) */
    case BmInputSuspend:     return 0x25u; /* input_suspend (read-only status) */
    case BmPowerMax:         return 0x2cu; /* power_max */
    case BmGauge1Remaining:  return 0x77u; /* fg1_rm */
    case BmGauge1Full:       return 0x78u; /* fg1_fcc */
    case BmSlaveAuthentic:   return 0x88u; /* slave_authentic */
    case BmGauge2Remaining:  return 0x95u; /* fg2_rm */
    case BmGauge2Full:       return 0x96u; /* fg2_fcc */
    default:                 return field < BmFields ? kFields[field].property : 0xffu;
    }
}

static uint8_t field_property(const ShengBattmgr *b, unsigned idx)
{
    if (idx >= BmFields) {
        return 0xffu;
    }
    if (b && b->board_get == ShengBmBoardZizhan && kFields[idx].opcode == SHENG_BATTMGR_OP_BOARD_GET) {
        return sheng_bm_board_property_zizhan(idx);
    }
    return kFields[idx].property;
}

static void put32(uint8_t *p, uint32_t v) {p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);}
static uint32_t le32(const uint8_t *p) {return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;}
static void header(uint8_t *out, uint32_t opcode)
{
    put32(out, SHENG_BATTMGR_OWNER);
    put32(out + 4, SHENG_BATTMGR_TYPE_REQUEST);
    put32(out + 8, opcode);
}

void sheng_battmgr_init(ShengBattmgr *b)
{
    for (unsigned i = 0; i < sizeof *b; ++i) ((uint8_t *)b)[i] = 0;
    b->cursor = NO_CYCLE;
    b->last_timeout = -1;
    b->sdp_limit_ua = 0;  /* a configured USB 3 port's 900 mA; the firmware's current limiting backs off if the port sags */
    b->limit_port = -1;
}

uint32_t sheng_battmgr_enable_request(uint8_t out[SHENG_BATTMGR_ENABLE_BYTES])
{
    header(out, SHENG_BATTMGR_OP_REQUEST_NOTIFICATION);
    put32(out + 12, 0);    /* battery 0 */
    put32(out + 16, 0);    /* power state */
    put32(out + 20, 1);    /* low capacity notification threshold, percent */
    put32(out + 24, 100);  /* high */
    return SHENG_BATTMGR_ENABLE_BYTES;
}

static void skip_to_wanted(ShengBattmgr *b)
{
    // Nothing's single battery does not implement Xiaomi BOARD_GET fields; zizhan opts in via b->board_get.
    while(b->cursor<BmFields &&
       ((!b->board_get && (kFields[b->cursor].opcode==SHENG_BATTMGR_OP_BOARD_GET || b->cursor==BmChargeCurrent)) ||
        (kFields[b->cursor].slow&&!b->slow_due)))b->cursor++;
}

static void advance(ShengBattmgr *b)
{
    b->in_flight = 0;
    b->cursor++;
    skip_to_wanted(b);
}

void sheng_battmgr_refresh(ShengBattmgr *b, int slow)
{
    if (b->cursor != NO_CYCLE) {b->refresh_wanted = 1 + (slow != 0); return;}
    b->slow_due = slow || !(b->valid & (1ull << BmFull));
    b->cursor = 0;
    b->in_flight = 0;
    skip_to_wanted(b);
}

int sheng_battmgr_set_thermal_level(ShengBattmgr *b, uint8_t level)
{
    if (!b) {
        return ZIZHAN_BATT_WRITE_ERR_NULL;
    }
    int rc = zizhan_batt_write_guard(SHENG_BATTMGR_OP_BATTERY_SET, ZIZHAN_BM_PROP_CHG_CTRL_LIM, (int32_t)level);
    if (rc != ZIZHAN_BATT_WRITE_OK) {
        return rc;
    }
    if (b->chg_therm_wanted != level) {
        b->chg_therm_wanted = level;
        b->chg_therm_synced = 0u;
        b->chg_therm_tries = 0u;
    }
    if ((b->chg_therm_synced && b->chg_therm_applied == level) || b->chg_therm_tries >= 3u) {
        b->chg_therm_due = 0u;
        return 0;
    }
    b->chg_therm_due = 1u;
    return 0;
}

int sheng_battmgr_set_fcc_limit_ua(ShengBattmgr *b, uint32_t fcc_ua)
{
    if (!b) {
        return ZIZHAN_BATT_WRITE_ERR_NULL;
    }
    if (fcc_ua == 0u) {
        b->fcc_limit_ua = 0u;
        b->fcc_applied_ua = 0u;
        b->fcc_due = 0u;
        b->fcc_tries = 0u;
        return 0;
    }
    int rc = zizhan_batt_write_guard(SHENG_BATTMGR_OP_BATTERY_SET, ZIZHAN_BM_PROP_CHG_CURRENT, (int32_t)fcc_ua);
    if (rc != ZIZHAN_BATT_WRITE_OK) {
        return rc;
    }
    if (b->fcc_limit_ua != fcc_ua) {
        b->fcc_limit_ua = fcc_ua;
        b->fcc_tries = 0u;
        b->fcc_due = 0u;
    }
    return 0;
}

uint32_t sheng_battmgr_next(ShengBattmgr *b, uint8_t out[SHENG_BATTMGR_REQUEST_BYTES])
{
    if (b->in_flight || b->limit_in_flight || b->batt_set_in_flight) {
        return 0;
    }
    if (b->chg_therm_due) {
        if ((!b->chg_therm_synced || b->chg_therm_wanted != b->chg_therm_applied) &&
            b->chg_therm_tries < 3u &&
            zizhan_batt_encode_thermal_level_req(b->chg_therm_wanted, out) == SHENG_BATTMGR_REQUEST_BYTES) {
            b->chg_therm_due = 0u;
            b->chg_therm_tries++;
            b->batt_set_in_flight = 1u;
            b->batt_set_prop = ZIZHAN_BM_PROP_CHG_CTRL_LIM;
            b->batt_set_value = b->chg_therm_wanted;
            return SHENG_BATTMGR_REQUEST_BYTES;
        }
        b->chg_therm_due = 0u;
    }
    if (b->fcc_due) {
        if (b->fcc_limit_ua == 0u || b->fcc_applied_ua == b->fcc_limit_ua || b->fcc_tries >= 3u ||
            zizhan_batt_encode_set_request(
                SHENG_BATTMGR_OP_BATTERY_SET, ZIZHAN_BM_PROP_CHG_CURRENT, (int32_t)b->fcc_limit_ua, out) !=
            (int)SHENG_BATTMGR_REQUEST_BYTES) {
            b->fcc_due = 0u;
        } else {
            b->fcc_due = 0u;
            b->fcc_tries++;
            b->batt_set_in_flight = 1u;
            b->batt_set_prop = ZIZHAN_BM_PROP_CHG_CURRENT;
            b->batt_set_value = b->fcc_limit_ua;
            return SHENG_BATTMGR_REQUEST_BYTES;
        }
    }
    if (b->limit_due) {
        if (zizhan_batt_encode_set_request(
                SHENG_BATTMGR_OP_USB_SET, ZIZHAN_BM_USB_PROP_ICL, (int32_t)b->limit_due, out) !=
            (int)SHENG_BATTMGR_REQUEST_BYTES) {
            b->limit_due = 0;
            return 0;
        }
        b->limit_in_flight = b->limit_due;
        b->limit_due = 0;
        b->limit_tries++;
        return SHENG_BATTMGR_REQUEST_BYTES;
    }
    if (b->cursor == NO_CYCLE || b->cursor >= BmFields) {
        return 0;
    }
    header(out, kFields[b->cursor].opcode);
    put32(out + 12, 0);
    put32(out + 16, field_property(b, b->cursor));
    put32(out + 20, 0);
    b->in_flight = 1;
    return SHENG_BATTMGR_REQUEST_BYTES;
}

/* The input current limit a port type gets from the host side: a standard port (SDP 1) the configured value, a charging downstream port
 * (CDP 3) its 1.5 A; others (dedicated chargers, Type-C current, PD contracts) are the firmware's own. */
static uint32_t wanted_limit(const ShengBattmgr *b, int port)
{
    if (!b || !b->sdp_limit_ua) {
        return 0;
    }
    uint32_t clamped = b->sdp_limit_ua;
    if (clamped < ZIZHAN_BATT_MIN_CURRENT_UA) {
        clamped = ZIZHAN_BATT_MIN_CURRENT_UA;
    } else if (clamped > ZIZHAN_BATT_MAX_CURRENT_UA) {
        clamped = ZIZHAN_BATT_MAX_CURRENT_UA;
    }
    if (port == 1) {
        return clamped;
    }
    if (port == 3) {
        return clamped > 1500000u ? clamped : 1500000u;
    }
    return 0; /* Dedicated chargers, Type-C, PD, and PPS contracts stay 100% firmware/JEITA-owned. */
}

/* After a cycle: a set is due when the port wants a higher limit than the firmware reports, at most three tries per port type. */
static void check_limit(ShengBattmgr *b)
{
    const int port = (b->valid >> BmUsbAdapter) & 1 ? b->value[BmUsbAdapter] : (b->valid >> BmUsbType) & 1 ? b->value[BmUsbType] : 0;
    if (port != b->limit_port) {b->limit_port = port; b->limit_tries = 0;}
    const uint32_t want = wanted_limit(b, port);
    if (!want || b->limit_tries >= 3) return;
    if ((b->valid >> BmUsbLimit) & 1 && b->value[BmUsbLimit] >= (int32_t)want - 100000) return;  /* 100 mA under it: input limiting */
    b->limit_due = want;
}

/* After a cycle: schedule opt-in FCC soft limit if not yet applied, bounded to three tries so b->cursor never starves. */
static void check_fcc(ShengBattmgr *b)
{
    if (!b->fcc_limit_ua || b->fcc_tries >= 3u) {
        return;
    }
    if (b->fcc_applied_ua == b->fcc_limit_ua) {
        return;
    }
    b->fcc_due = 1u;
}

/* Ends the cycle when the cursor ran past the last field; starts the remembered one. Returns 1 when a cycle ended. */
static int finish(ShengBattmgr *b)
{
    if (b->cursor == NO_CYCLE || b->cursor < BmFields) {
        return 0;
    }
    b->cursor = NO_CYCLE;
    b->cycles_done++;
    check_limit(b);
    check_fcc(b);
    if (b->refresh_wanted) {
        const int slow = b->refresh_wanted == 2;
        b->refresh_wanted = 0;
        sheng_battmgr_refresh(b, slow);
    }
    return 1;
}

void sheng_battmgr_timeout(ShengBattmgr *b)
{
    if (b->batt_set_in_flight) {
        const uint8_t prop = b->batt_set_prop;
        b->batt_set_in_flight = 0u;
        b->batt_set_result = -60;
        b->timeouts++;
        if (prop == ZIZHAN_BM_PROP_CHG_CTRL_LIM && b->chg_therm_tries < 3u &&
            (!b->chg_therm_synced || b->chg_therm_applied != b->chg_therm_wanted)) {
            b->chg_therm_due = 1u;
        }
        return;
    }
    if (b->limit_in_flight) {
        b->limit_in_flight = 0;
        b->limit_result = -60;
        b->timeouts++;
        return;
    }
    if (b->cursor == NO_CYCLE || !b->in_flight) {
        return;
    }
    b->timeouts++;
    b->last_timeout = b->cursor;
    b->valid &= ~(1ull << b->cursor);
    advance(b);
    finish(b);
}

int sheng_battmgr_receive(ShengBattmgr *b, const uint8_t *data, uint32_t length)
{
    if (length < 12 || le32(data) != SHENG_BATTMGR_OWNER) {
        b->ignored++;
        return BmIgnored;
    }
    const uint32_t type = le32(data + 4), opcode = le32(data + 8);
    if (opcode == SHENG_BATTMGR_OP_NOTIFICATION) {
        b->notifications++;
        sheng_battmgr_refresh(b, 0);
        return BmNotified;
    }
    if (type != SHENG_BATTMGR_TYPE_REQUEST) {
        b->ignored++;
        return BmIgnored;
    }
    if (opcode == SHENG_BATTMGR_OP_REQUEST_NOTIFICATION) {
        b->enabled = 1;
        return BmEnabled;
    }
    if (opcode == SHENG_BATTMGR_OP_BATTERY_SET) {
        if (!b->batt_set_in_flight || length < 16) {
            b->ignored++;
            return BmIgnored;
        }
        const int32_t set_res = (length >= 24) ? (int32_t)le32(data + 20) : (int32_t)le32(data + 12);
        b->batt_set_result = set_res;
        if (set_res == 0) {
            b->batt_sets++;
            if (b->batt_set_prop == ZIZHAN_BM_PROP_CHG_CTRL_LIM) {
                b->chg_therm_applied = (uint8_t)(b->batt_set_value & 0xffu);
                if (b->chg_therm_applied == b->chg_therm_wanted) {
                    b->chg_therm_synced = 1u;
                    b->chg_therm_tries = 0u;
                } else {
                    b->chg_therm_synced = 0u;
                    b->chg_therm_tries = 0u;
                    b->chg_therm_due = 1u;
                }
            } else if (b->batt_set_prop == ZIZHAN_BM_PROP_CHG_CURRENT) {
                b->fcc_applied_ua = b->batt_set_value;
                b->fcc_tries = 0u;
                if (b->fcc_limit_ua != 0u && b->fcc_applied_ua != b->fcc_limit_ua) {
                    b->fcc_due = 1u;
                }
            }
        } else if (b->batt_set_prop == ZIZHAN_BM_PROP_CHG_CTRL_LIM && b->chg_therm_tries < 3u &&
                   (!b->chg_therm_synced || b->chg_therm_applied != b->chg_therm_wanted)) {
            b->chg_therm_due = 1u;
        }
        b->batt_set_in_flight = 0u;
        return BmAnswer;
    }
    if (opcode == SHENG_BATTMGR_OP_USB_SET) {
        if (!b->limit_in_flight || length < 24) {
            b->ignored++;
            return BmIgnored;
        }
        b->limit_result = (int32_t)le32(data + 20);
        if (!b->limit_result) {
            b->limit_sets++;
        }
        b->limit_in_flight = 0;
        sheng_battmgr_refresh(b, 0);  /* read the limit back */
        return BmAnswer;
    }
    if (b->cursor == NO_CYCLE || b->cursor >= BmFields || !b->in_flight || length < 24) {
        b->ignored++;
        return BmIgnored;
    }
    const uint32_t property = le32(data + 12), value = le32(data + 16), result = le32(data + 20);
    if (opcode != kFields[b->cursor].opcode || property != field_property(b, b->cursor)) {
        b->ignored++;
        return BmIgnored;
    }
    b->responses++;
    if (result) {
        b->errors++;
        b->valid &= ~(1ull << b->cursor);
    } else {
        /* zizhan: property 13 is already hundredths of a degree (Pong's tenths took * 10, which put 34.1 C at 34100, out of range) */
        b->value[b->cursor] = (int32_t)value;
        b->valid |= 1ull << b->cursor;
    }
    advance(b);
    return finish(b) ? BmCycleDone : BmAnswer;
}

/* POWER_SUPPLY_USB_TYPE (unknown 0, SDP 1, DCP 2, CDP 3, ACA 4, C 5, PD 6, PD_DRP 7, PD_PPS 8) to the kIOPSFamilyCode values (the
 * USB family's error space, 0xe0004000 + n: host 0, dedicated charging port 4, downstream charging port 5, unknown 7, Type-C 9, PD 10). */
static uint32_t family(int type)
{
    switch (type) {
    case 1: return 0xe0004000u;
    case 2: return 0xe0004004u;
    case 3: return 0xe0004005u;
    case 5: return 0xe0004009u;
    case 6: case 7: case 8: return 0xe000400au;
    default: return 0xe0004007u;
    }
}

void sheng_battmgr_snapshot(const ShengBattmgr *b, ShengBatterySnapshot *s)
{
#define HAS(f) ((b->valid >> (f)) & 1ull)
#define V(f) (b->value[(f)])
    const int status = HAS(BmStatus) ? V(BmStatus) : 0;  /* POWER_SUPPLY_STATUS: 1 charging, 2 discharging, 3 not charging, 4 full */
    s->present = HAS(BmPresent) ? V(BmPresent) != 0 : HAS(BmCapacity);
    s->external = HAS(BmUsbOnline) && V(BmUsbOnline) != 0;
    const int gauges = HAS(BmGauge1Remaining) && HAS(BmGauge1Full) && HAS(BmGauge2Remaining) && HAS(BmGauge2Full) &&
                       V(BmGauge1Full) >= 500 && V(BmGauge1Full) <= 4000 &&
                       V(BmGauge2Full) >= 500 && V(BmGauge2Full) <= 4000 &&
                       V(BmGauge1Remaining) >= 0 && V(BmGauge1Remaining) <= V(BmGauge1Full) + 200 &&
                       V(BmGauge2Remaining) >= 0 && V(BmGauge2Remaining) <= V(BmGauge2Full) + 200;
    const int64_t remaining = gauges ? (int64_t)(uint32_t)V(BmGauge1Remaining) + (uint32_t)V(BmGauge2Remaining) : 0;
    const int64_t full = gauges ? (int64_t)(uint32_t)V(BmGauge1Full) + (uint32_t)V(BmGauge2Full) : 0;
    s->gauge_cells = gauges ? 2 : 0;
    s->gauge1_rem_mah = HAS(BmGauge1Remaining) ? V(BmGauge1Remaining) : 0;
    s->gauge1_full_mah = HAS(BmGauge1Full) ? V(BmGauge1Full) : 0;
    s->gauge2_rem_mah = HAS(BmGauge2Remaining) ? V(BmGauge2Remaining) : 0;
    s->gauge2_full_mah = HAS(BmGauge2Full) ? V(BmGauge2Full) : 0;
    int percent = full > 0 ? (int)((remaining * 100 + full / 2) / full) : HAS(BmCapacity) ? (V(BmCapacity) + 50) / 100 : 0;
    s->percent = percent < 0 ? 0 : percent > 100 ? 100 : percent;
    s->charge_known = full > 0 || HAS(BmCapacity);
    s->charging = s->external && status == 1;
    s->fully_charged = s->external && (status == 4 || s->percent == 100);
    s->critical = s->present && !s->external && s->percent <= 2;
    s->voltage_mv = HAS(BmVoltage) ? V(BmVoltage) / 1000 : 0;
    s->current_ma = HAS(BmCurrent) ? -V(BmCurrent) / 1000 : 0;
    /* -40 to 90 C; the firmware answers a fixed out-of-range value when it has no reading */
    s->temperature_valid = HAS(BmTemperature) && V(BmTemperature) >= -4000 && V(BmTemperature) <= 9000;
    s->temperature = s->temperature_valid ? V(BmTemperature) : 0;
    if (HAS(BmCharge)) {
        const int32_t raw_chg = V(BmCharge);
        /* DAILY-02 (BAT-2): zizhan firmware returns property 15 (charge_counter) directly in mAh
         * (e.g. 3255), whereas SM8550/Pong reports uAh (e.g. 3400000). */
        s->raw_mah = (raw_chg > 0 && raw_chg < 20000) ? raw_chg : (raw_chg / 1000);
    } else {
        s->raw_mah = 0;
    }
    s->full_mah = HAS(BmFull) ? V(BmFull) / 1000 : 0;
    s->design_mah = HAS(BmDesign) ? V(BmDesign) / 1000 : 0;
    s->cycles = HAS(BmCycles) ? V(BmCycles) : 0;
    s->health = HAS(BmHealth) && V(BmHealth) > 0 && V(BmHealth) <= 16 ? V(BmHealth) : 0;
    s->soh = HAS(BmSoh) && V(BmSoh) >= 1 && V(BmSoh) <= 150 ? V(BmSoh) : 0;
    /* The gauge reports times in seconds, and a negative or huge value when it has none. */
    s->time_to_empty_min = HAS(BmTimeToEmpty) && V(BmTimeToEmpty) > 0 && V(BmTimeToEmpty) < 100 * 3600 ? V(BmTimeToEmpty) / 60 : -1;
    s->time_to_full_min = HAS(BmTimeToFull) && V(BmTimeToFull) > 0 && V(BmTimeToFull) < 100 * 3600 ? V(BmTimeToFull) / 60 : -1;
    if (s->external) {
        s->adapter_family = family(HAS(BmUsbType) ? V(BmUsbType) : 0);
        s->adapter_mv = HAS(BmUsbVoltage) ? V(BmUsbVoltage) / 1000 : 0;
        s->adapter_ma = HAS(BmUsbCurrent) ? V(BmUsbCurrent) / 1000 : 0;
        if (s->adapter_mv < 0) s->adapter_mv = 0;
        if (s->adapter_ma < 0) s->adapter_ma = -s->adapter_ma;
        s->adapter_watts = (int)(((int64_t)s->adapter_mv * s->adapter_ma + 500000) / 1000000);
        if (HAS(BmPowerMax) && V(BmPowerMax) > s->adapter_watts && V(BmPowerMax) <= 150) {
            s->adapter_watts = V(BmPowerMax);
        }
    } else {
        s->adapter_family = 0;
        s->adapter_mv = s->adapter_ma = s->adapter_watts = 0;
    }
#undef HAS
#undef V
}
