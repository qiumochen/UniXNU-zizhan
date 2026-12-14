// SPDX-License-Identifier: BSD-2-Clause-Patent
// The battery as iOS reads it (boot argument sheng-battery=1, started by BatteryProbe.cpp; needs sheng-adsp=2): an IOPMPowerSource whose
// values come from the battery manager in the audio DSP over the PMIC GLINK channel (ShengBattmgr.c). powerd finds every IOPMPowerSource,
// reads CurrentCapacity/MaxCapacity, IsCharging, ExternalConnected, voltage, amperage and AdapterDetails and listens for the status change
// message updateStatus sends; the status bar, the lock screen's charging state and Settings > Battery follow from that.
//
// Design: everything runs on the service's work loop. The DSP thread's callbacks only copy a message into a small ring and signal an
// IOInterruptEventSource (no provider: a software event), so the DSP thread never waits for this driver. One request is in flight at a
// time; a 2 s timer gives up on an unanswered one. Battery notifications start a refresh at once, and a 60 s timer refreshes in any case
// (the fields that hardly change, every tenth time). Charging itself is the DSP firmware's; the one setting written is the input current
// limit on a computer's USB port (ShengBattmgr.c; boot argument pong_usb_sdp_ma, 0 leaves the firmware's limit).
#include <IOKit/IOLib.h>
#include <IOKit/IOWorkLoop.h>
#include <IOKit/IOTimerEventSource.h>
#include <IOKit/IOInterruptEventSource.h>
#include <IOKit/IOPlatformExpert.h>
#include <IOKit/pwr_mgt/IOPM.h>
#include <IOKit/pwr_mgt/IOPMPowerSource.h>
#include <libkern/c++/OSBoolean.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSString.h>
#include <libkern/c++/OSSymbol.h>
#include <kern/clock.h>
#include <mach/mach_time.h>
#include <pexpert/pexpert.h>
#include "../ArmDTPlatform/ZizhanDailyProfile.h"
extern "C" {
#include "ShengAdsp.h"
#include "ShengBattmgr.h"
#include "ZizhanBatteryPolicy.h"
}

extern "C" ShengAdspChannel *sheng_adsp_channel(const char *, uint32_t, uint32_t, int, const ShengAdspClient *, void *) __attribute__((weak_import));
extern "C" int sheng_adsp_send(ShengAdspChannel *, const void *, uint32_t) __attribute__((weak_import));
// [0] stage (1 class up, 2 channel registered, 3 channel up, 4 published; negative: the step that failed), [1] percent, [2] mV,
// [3] mA, [4] temperature (raw), [5] flags (bit 0 present, 1 external, 2 charging, 3 full, 4 notifications enabled), [6] refresh
// cycles, [7] answers, [8] timeouts | errors << 16, [9] notifications, [10] USB type (raw), [11] full mAh, [12] design mAh,
// [13] cycles, [14] messages dropped (ring full) | ignored << 16, [15] send refusals
extern "C" {extern volatile int32_t native_battery_stats[16];}
// The raw readings behind the values: [0] capacity property (hundredths of a percent), [1] gauge 1 remaining, [2] gauge 1 full, [3] gauge 2
// remaining, [4] gauge 2 full, [5] temperature property, [6] current property (uA, discharge positive), [7] valid field bits, [8] the field
// the last timeout skipped (-1 none)
extern "C" {volatile int32_t native_battery_raw[10];}
// The charger as the firmware reports it (-1 no reading): [0] USB online, [1] USB type, [2] adapter type, [3] the board's adapter type,
// [4] input current limit mA, [5] the most the port offers mA, [6] USB mV, [7] USB mA, [8] battery status, [9] charge type, [10] thermal
// level, [11] charge current mA, [12] adapter watts, [13] bits: 0 cell 1 authenticated, 1 cell 2, 2 PD adapter authenticated, 3 input
// suspended (each with bit +8 set when read), [14] limit sets | tries << 8 | port type << 16, [15] last limit result
extern "C" {volatile int32_t native_charger_stats[16];}

namespace {
constexpr uint32_t kRequestMs = 2000, kRefreshMs = 60000, kSlowEvery = 10, kRing = 16, kMessage = 64;
static ZizhanBatteryTempSlot gBatteryTempSlot;

uint64_t monoSecNow() {
    uint64_t ns = 0;
    absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
    return ns / 1000000000ull;
}

// zizhan_batt_ms=<5000..60000>: a faster refresh for power measurement rounds (POWER-05); the default stays one minute
// when unplugged/sleeping, and 15 s when USB-online and awake (DAILY-02 T-2).
uint32_t refreshMs() {
    static uint32_t ms;
    if (!ms) {
        uint32_t v = kRefreshMs;
        if (!PE_parse_boot_argn("zizhan_batt_ms", &v, sizeof v) || v < 5000 || v > kRefreshMs) {
            v = kRefreshMs;
        }
        ms = v;
    }
    return ms;
}
}

// Named as Apple's battery driver: PerfPowerServices' PLBatteryAgent records the battery (Settings > Battery charts) and answers the
// health queries only when hasAppleSmartBattery finds this class; powerd derives "Maximum Capacity Percent" and "Battery Service State"
// from the same entry's NominalChargeCapacity / DesignCapacity / CycleCount / Serial (11-01 v10: health spinner, empty charts).
class AppleSmartBattery : public IOPMPowerSource {
    OSDeclareDefaultStructors(AppleSmartBattery)
    IOWorkLoop *loop = nullptr;
    IOTimerEventSource *request = nullptr, *refresh = nullptr;
    IOInterruptEventSource *inbox = nullptr;
    IOSimpleLock *ringLock = nullptr;
    struct {uint32_t length; uint8_t data[kMessage];} ring[kRing];
    uint32_t ringHead = 0, ringCount = 0;
    volatile uint32_t channelUp = 0, channelChanged = 0, forceRefresh = 0, pendingThermReq = 0, syncedThermState = 0;
    bool wasUp = false, published = false, healthDiagLogged = false, usbOnline = false;
    uint8_t boardGet = ShengBmBoardZizhan;
    int bootVoltageMv = 0;
    uint32_t refreshes = 0;
    ShengBattmgr bm;
    uint32_t sdpLimit = 0;
    uint32_t fccLimitUa = 0;
    ShengAdspChannel *channel = nullptr;

    static void dspState(void *context, int up) {
        AppleSmartBattery *self = static_cast<AppleSmartBattery *>(context);
        if (!up) {
            zizhan_batt_temp_mark_adsp_down(&gBatteryTempSlot);
        }
        __atomic_store_n(&self->channelUp, up ? 1u : 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&self->channelChanged, 1u, __ATOMIC_RELEASE);
        self->inbox->interruptOccurred(nullptr, nullptr, 0);
    }
    static void dspReceive(void *context, const uint8_t *data, uint32_t length) {
        AppleSmartBattery *self = static_cast<AppleSmartBattery *>(context);
        IOSimpleLockLock(self->ringLock);
        if (self->ringCount < kRing && length <= kMessage) {
            auto &slot = self->ring[(self->ringHead + self->ringCount) % kRing];
            memcpy(slot.data, data, length);
            slot.length = length;
            self->ringCount++;
        } else {
            native_battery_stats[14] = native_battery_stats[14] + 1;
        }
        IOSimpleLockUnlock(self->ringLock);
        self->inbox->interruptOccurred(nullptr, nullptr, 0);
    }

    void pump() {
        uint8_t out[SHENG_BATTMGR_REQUEST_BYTES];
        const uint32_t n = sheng_battmgr_next(&bm, out);
        if (!n) return;
        if (sheng_adsp_send(channel, out, n)) native_battery_stats[15] = native_battery_stats[15] + 1;  // the timer skips the field
        request->setTimeoutMS(kRequestMs);
    }
    void number(const char *key, int64_t value) {
        const OSSymbol *symbol = OSSymbol::withCString(key);
        OSNumber *n = OSNumber::withNumber((unsigned long long)value, 32);
        if (symbol && n) setPSProperty(symbol, n);
        OSSafeReleaseNULL(n); OSSafeReleaseNULL(symbol);
    }
    void flag(const char *key, bool value) {
        const OSSymbol *symbol = OSSymbol::withCString(key);
        if (symbol) setPSProperty(symbol, value ? kOSBooleanTrue : kOSBooleanFalse);
        OSSafeReleaseNULL(symbol);
    }
    void recordRaw() {
        static const int fields[8] = {BmCapacity, BmGauge1Remaining, BmGauge1Full, BmGauge2Remaining, BmGauge2Full, BmTemperature, BmCurrent, -1};
        for (unsigned i = 0; i < 7; ++i) native_battery_raw[i] = (bm.valid >> fields[i]) & 1 ? bm.value[fields[i]] : -999999;
        native_battery_raw[7] = (int32_t)bm.valid;
        native_battery_raw[8] = bm.last_timeout;
        native_battery_raw[9] = (bm.valid >> BmCharge) & 1 ? bm.value[BmCharge] : -999999;
        static const int charger[13] = {BmUsbOnline, BmUsbType, BmUsbAdapter, BmRealType, BmUsbLimit, BmUsbMax, BmUsbVoltage, BmUsbCurrent,
                                        BmStatus, BmChargeType, BmThermalLevel, BmChargeCurrent, BmPowerMax};
        static const int milli[13] = {0, 0, 0, 0, 1, 1, 1, 1, 0, 0, 0, 1, 0};
        for (unsigned i = 0; i < 13; ++i)
            native_charger_stats[i] = (bm.valid >> charger[i]) & 1 ? (milli[i] ? bm.value[charger[i]] / 1000 : bm.value[charger[i]]) : -1;
        static const int bits[4] = {BmAuthentic, BmSlaveAuthentic, BmPdVerified, BmInputSuspend};
        int32_t flags = 0;
        for (unsigned i = 0; i < 4; ++i)
            if ((bm.valid >> bits[i]) & 1) flags |= (bm.value[bits[i]] != 0) << i | 1 << (i + 8);
        native_charger_stats[13] = flags;
        native_charger_stats[14] = (int32_t)(bm.limit_sets | bm.limit_tries << 8 | (uint32_t)(bm.limit_port & 0xff) << 16);
        native_charger_stats[15] = bm.limit_result;
    }
    void publish() {
        ShengBatterySnapshot s;
        sheng_battmgr_snapshot(&bm, &s);
        setBatteryInstalled(s.present);
        setExternalConnected(s.external);
        setExternalChargeCapable(s.external);
        setIsCharging(s.charging);
        setAtCriticalLevel(s.critical);
        setCurrentCapacity((unsigned)s.percent);
        setMaxCapacity(100);
        setVoltage((unsigned)(s.voltage_mv > 0 ? s.voltage_mv : 0));
        setAmperage(s.current_ma);
        if (s.cycles > 0) setCycleCount((unsigned)s.cycles);
        setTimeRemaining(s.charging ? (s.time_to_full_min >= 0 ? s.time_to_full_min : 0xffff)
                                    : (s.time_to_empty_min >= 0 ? s.time_to_empty_min : 0xffff));
        flag("FullyCharged", s.fully_charged);
        number("InstantAmperage", s.current_ma);
        if (s.voltage_mv > 0) {
            if (!bootVoltageMv) bootVoltageMv = s.voltage_mv;
            number("AppleRawBatteryVoltage", s.voltage_mv);
            number("BootVoltage", bootVoltageMv);
        }
        if (s.health > 0) number("PermanentFailureStatus", s.health == 3 ? 1 : 0);
        if (s.temperature_valid) number("Temperature", s.temperature);
        if (s.raw_mah > 0) number("AppleRawCurrentCapacity", s.raw_mah);
        if (s.full_mah > 0) {number("AppleRawMaxCapacity", s.full_mah); number("NominalChargeCapacity", s.full_mah);}
        if (s.design_mah > 0) number("DesignCapacity", s.design_mah);
        if (s.full_mah > 0 && s.design_mah > 0) number("MaximumCapacityPercent", s.full_mah * 100 / s.design_mah);
        // powerd keeps its health history per battery serial: a stable one, the cell has none the battmgr protocol reports.
        const OSSymbol *serialKey = OSSymbol::withCString("Serial");
        OSString *serial = OSString::withCString("ZIZHAN-BM4V");
        if (serialKey && serial) setPSProperty(serialKey, serial);
        OSSafeReleaseNULL(serial); OSSafeReleaseNULL(serialKey);
        OSDictionary *data = OSDictionary::withCapacity(9);
        if (data) {
            const struct {const char *key; int64_t value; bool ok;} fields[] = {
                {"DesignCapacity", s.design_mah, s.design_mah > 0}, {"CycleCount", s.cycles, s.cycles > 0},
                {"NominalChargeCapacity", s.full_mah, s.full_mah > 0}, {"StateOfCharge", s.percent, true},
                {"Voltage", s.voltage_mv, s.voltage_mv > 0}, {"Temperature", s.temperature, s.temperature_valid != 0},
                {"InstantAmperage", s.current_ma, true}, {"StateOfHealth", s.soh, s.soh > 0}};
            for (const auto &f : fields) {
                OSNumber *n = f.ok ? OSNumber::withNumber((unsigned long long)f.value, 32) : nullptr;
                if (n) {data->setObject(f.key, n); n->release();}
            }
            const OSSymbol *key = OSSymbol::withCString("BatteryData");
            if (key) setPSProperty(key, data);
            OSSafeReleaseNULL(key);
            data->release();
        }
        OSDictionary *adapter = OSDictionary::withCapacity(5);
        if (adapter) {
            OSNumber *family = OSNumber::withNumber(s.adapter_family, 32);
            if (family) {adapter->setObject(kIOPMPSAdapterDetailsFamilyKey, family); family->release();}
            if (s.external) {
                OSNumber *w = OSNumber::withNumber((unsigned long long)s.adapter_watts, 32), *mv = OSNumber::withNumber((unsigned long long)s.adapter_mv, 32),
                         *ma = OSNumber::withNumber((unsigned long long)s.adapter_ma, 32);
                if (w) {adapter->setObject(kIOPMPSAdapterDetailsWattsKey, w); w->release();}
                if (mv) {adapter->setObject(kIOPMPSAdapterDetailsVoltage, mv); mv->release();}
                if (ma) {adapter->setObject(kIOPMPSAdapterDetailsAmperageKey, ma); ma->release();}
            }
            const OSSymbol *key = OSSymbol::withCString(kIOPMPSAdapterDetailsKey);
            if (key) setPSProperty(key, adapter);
            OSSafeReleaseNULL(key);
            adapter->release();
        }
        native_battery_stats[1] = s.percent; native_battery_stats[2] = s.voltage_mv; native_battery_stats[3] = s.current_ma;
        native_battery_stats[4] = s.temperature;
        native_battery_stats[5] = s.present | s.external << 1 | s.charging << 2 | s.fully_charged << 3 | bm.enabled << 4;
        native_battery_stats[10] = (bm.valid >> BmUsbType) & 1 ? bm.value[BmUsbType] : -1;
        native_battery_stats[11] = s.full_mah; native_battery_stats[12] = s.design_mah; native_battery_stats[13] = s.cycles;
        usbOnline = s.external != 0;
        if (__atomic_load_n(&channelUp, __ATOMIC_ACQUIRE) != 0u) {
            zizhan_batt_temp_publish(&gBatteryTempSlot, s.temperature / 10, monoSecNow(), s.external, s.charging, s.temperature_valid);
        }
        refresh->setTimeoutMS(zizhan_batt_poll_interval_ms(refreshMs(), s.external, 1));
        recordRaw();
        if (!published && !s.charge_known) return;  // no charge reading yet: 0 % would read as an empty battery
        if (!published) {
            // The properties are in place before anyone finds the service.
            published = true;
            registerService();
            native_battery_stats[0] = 4;IOLog("PongBattery: physical battery power source published %d%% %dmV\n",s.percent,s.voltage_mv);
        }
        updateStatus();
        uint32_t healthDiag = 0;
        if (!healthDiagLogged && PE_parse_boot_argn("zizhan_batt_health_diag", &healthDiag, sizeof healthDiag) && healthDiag) {
            healthDiagLogged = true;
            char keysBuf[180] = {};
            size_t koff = 0;
            unsigned kpart = 0;
            OSObject *psObj = copyProperty("PSProperties");
            OSDictionary *psDict = OSDynamicCast(OSDictionary, psObj);
            if (!psDict) {
                OSSafeReleaseNULL(psObj);
                psObj = getPropertyTable() ? (OSObject *)getPropertyTable() : nullptr;
                if (psObj) { psObj->retain(); }
                psDict = OSDynamicCast(OSDictionary, psObj);
            }
            if (psDict) {
                OSCollectionIterator *it = OSCollectionIterator::withCollection(psDict);
                if (it) {
                    while (const OSSymbol *sym = OSDynamicCast(OSSymbol, it->getNextObject())) {
                        const char *k = sym->getCStringNoCopy();
                        if (!k) { continue; }
                        if (koff && koff + strlen(k) + 2 >= sizeof(keysBuf)) {
                            IOLog("ZIZHAN_BATT_HEALTH_KEYS[%u]: %s\n", kpart++, keysBuf);
                            keysBuf[0] = 0;
                            koff = 0;
                        }
                        if (koff + strlen(k) + 2 < sizeof(keysBuf)) {
                            int n = snprintf(keysBuf + koff, sizeof(keysBuf) - koff, "%s%s", koff ? "," : "", k);
                            if (n > 0) { koff += (size_t)n; }
                        }
                    }
                    if (koff) {
                        IOLog("ZIZHAN_BATT_HEALTH_KEYS[%u]: %s\n", kpart, keysBuf);
                    }
                    it->release();
                }
            }
            OSSafeReleaseNULL(psObj);
            const int32_t auth = native_charger_stats[13];
            IOLog("ZIZHAN_BATT_DATA_KV: DesignCapacity=%d NominalChargeCapacity=%d CycleCount=%d StateOfCharge=%d Voltage=%d Temperature=%d InstantAmperage=%d StateOfHealth=%d\n",
                  s.design_mah, s.full_mah, s.cycles, s.percent, s.voltage_mv, s.temperature, s.current_ma, s.soh);
            IOLog("ZIZHAN_BATT_HEALTH_DATA: Design=%d Nominal=%d Cycle=%d SoC=%d Volt=%d Health=%d SOH=%d board_get=%u gauges=%d(%d/%d+%d/%d) timeouts=%u errors=%u auth=0x%x(c1=%d/%d,c2=%d/%d,pd=%d/%d,susp=%d/%d)\n",
                  s.design_mah, s.full_mah, s.cycles, s.percent, s.voltage_mv, s.health, s.soh, (unsigned)bm.board_get,
                  s.gauge_cells, s.gauge1_rem_mah, s.gauge1_full_mah, s.gauge2_rem_mah, s.gauge2_full_mah,
                  bm.timeouts, bm.errors, (unsigned)auth,
                  (auth >> 8) & 1, auth & 1, (auth >> 9) & 1, (auth >> 1) & 1,
                  (auth >> 10) & 1, (auth >> 2) & 1, (auth >> 11) & 1, (auth >> 3) & 1);
        }
        // "in" is the charger input as the firmware reports it (-1: no reading): system power = input + battery discharge, whatever
        // the USB state (tools/zizhan/mac/zlog.py).
        IOLog("PongBattery: %d%% %dmV %dmA temp %d flags 0x%x usb %d full %d design %d mAh cycles %d in %dmV %dmA\n",native_battery_stats[1],
            native_battery_stats[2],native_battery_stats[3],native_battery_stats[4],native_battery_stats[5],native_battery_stats[10],
            native_battery_stats[11],native_battery_stats[12],native_battery_stats[13],native_charger_stats[6],native_charger_stats[7]);
    }
    void counters() {
        native_battery_stats[6] = (int32_t)bm.cycles_done;
        native_battery_stats[7] = (int32_t)bm.responses;
        native_battery_stats[8] = (int32_t)(bm.timeouts | bm.errors << 16);
        native_battery_stats[9] = (int32_t)bm.notifications;
        native_battery_stats[14] = (native_battery_stats[14] & 0xffff) | (int32_t)(bm.ignored << 16);
    }
    void handle(int result) {
        if (result == BmCycleDone) {
            publish();
        }
        if (bm.chg_therm_synced) {
            __atomic_store_n(&syncedThermState, static_cast<uint32_t>(bm.chg_therm_applied) + 1u, __ATOMIC_RELEASE);
        } else if (bm.chg_therm_tries >= 3u) {
            __atomic_store_n(&syncedThermState, static_cast<uint32_t>(bm.chg_therm_wanted) + 1u, __ATOMIC_RELEASE);
        }
        pump();
        counters();
    }

    static void inboxAction(OSObject *owner, IOInterruptEventSource *, int) {
        AppleSmartBattery *self = OSDynamicCast(AppleSmartBattery, owner);
        if (!self) return;
        if (__atomic_exchange_n(&self->channelChanged, 0u, __ATOMIC_ACQ_REL)) {
            const bool up = __atomic_load_n(&self->channelUp, __ATOMIC_ACQUIRE) != 0;
            if (up && !self->wasUp) {
                self->request->cancelTimeout();
                sheng_battmgr_init(&self->bm);
                self->bm.sdp_limit_ua = self->sdpLimit;
                self->bm.board_get = self->boardGet;
                (void)sheng_battmgr_set_fcc_limit_ua(&self->bm, self->fccLimitUa);
                native_battery_stats[0] = self->published ? 4 : 3;
                uint8_t enable[SHENG_BATTMGR_ENABLE_BYTES];
                sheng_adsp_send(self->channel, enable, sheng_battmgr_enable_request(enable));
                sheng_battmgr_refresh(&self->bm, 1);
                self->pump();
                self->refresh->setTimeoutMS(refreshMs());
            }
            if (!up && self->wasUp) {
                zizhan_batt_temp_mark_adsp_down(&gBatteryTempSlot);
                __atomic_store_n(&self->syncedThermState, 0u, __ATOMIC_RELEASE);
                self->usbOnline = false;
                self->setBatteryInstalled(false);
                self->setExternalConnected(false);
                self->setIsCharging(false);
                self->updateStatus();
                self->request->cancelTimeout();
                self->refresh->cancelTimeout();
                IOSimpleLockLock(self->ringLock);
                self->ringHead = 0;
                self->ringCount = 0;
                IOSimpleLockUnlock(self->ringLock);
                sheng_battmgr_init(&self->bm);
                self->bm.sdp_limit_ua = self->sdpLimit;
                self->bm.board_get = self->boardGet;
                (void)sheng_battmgr_set_fcc_limit_ua(&self->bm, self->fccLimitUa);
            }
            self->wasUp = up;
        }
        const uint32_t thermReq = __atomic_exchange_n(&self->pendingThermReq, 0u, __ATOMIC_ACQ_REL);
        if (thermReq != 0u && self->wasUp) {
            const uint8_t wantedLvl = static_cast<uint8_t>((thermReq - 1u) & 0xffu);
            if (sheng_battmgr_set_thermal_level(&self->bm, wantedLvl) == 0) {
                self->pump();
            }
        }
        const uint32_t forced = __atomic_exchange_n(&self->forceRefresh, 0u, __ATOMIC_ACQ_REL);
        if (forced && self->wasUp) {
            sheng_battmgr_refresh(&self->bm, forced > 1u ? 1 : 0);
            self->handle(BmAnswer);
        }
        for (;;) {
            uint8_t data[kMessage];
            uint32_t length = 0;
            IOSimpleLockLock(self->ringLock);
            if (!self->wasUp) {
                self->ringHead = 0;
                self->ringCount = 0;
            } else if (self->ringCount) {
                auto &slot = self->ring[self->ringHead];
                length = slot.length;
                memcpy(data, slot.data, length);
                self->ringHead = (self->ringHead + 1) % kRing;
                self->ringCount--;
            }
            IOSimpleLockUnlock(self->ringLock);
            if (!length) {
                break;
            }
            const int result = sheng_battmgr_receive(&self->bm, data, length);
            if (result == BmAnswer || result == BmCycleDone) {
                self->request->cancelTimeout();
            }
            self->handle(result);
        }
    }
    static void requestAction(OSObject *owner, IOTimerEventSource *) {
        AppleSmartBattery *self = OSDynamicCast(AppleSmartBattery, owner);
        if (!self || !self->wasUp) return;
        const uint32_t before = self->bm.cycles_done;
        sheng_battmgr_timeout(&self->bm);
        self->handle(self->bm.cycles_done != before ? BmCycleDone : BmAnswer);
    }
    static void refreshAction(OSObject *owner, IOTimerEventSource *sender) {
        AppleSmartBattery *self = OSDynamicCast(AppleSmartBattery, owner);
        if (!self || !self->wasUp) {
            return;
        }
        sheng_battmgr_refresh(&self->bm, ++self->refreshes % kSlowEvery == 0);
        self->handle(BmAnswer);
        sender->setTimeoutMS(zizhan_batt_poll_interval_ms(refreshMs(), self->usbOnline ? 1 : 0, 1));
    }

public:
    void free() override {
        if (request) {
            request->cancelTimeout();
            if (loop) {
                loop->removeEventSource(request);
            }
            request->release();
            request = nullptr;
        }
        if (refresh) {
            refresh->cancelTimeout();
            if (loop) {
                loop->removeEventSource(refresh);
            }
            refresh->release();
            refresh = nullptr;
        }
        if (inbox) {
            if (loop) {
                loop->removeEventSource(inbox);
            }
            inbox->release();
            inbox = nullptr;
        }
        if (loop) {
            loop->release();
            loop = nullptr;
        }
        if (ringLock) {
            IOSimpleLockFree(ringLock);
            ringLock = nullptr;
        }
        IOPMPowerSource::free();
    }
    bool startBattery() {
        sheng_battmgr_init(&bm);
        uint32_t ma = 0, bg = ShengBmBoardZizhan, chgMa = 0;
        if (PE_parse_boot_argn("pong_usb_sdp_ma", &ma, sizeof ma)) {
            bm.sdp_limit_ua = zizhan_batt_clamp_current_ma_to_ua(ma);
        }
        if (zizhan_daily::arg("zizhan_chg_ma", &chgMa, zizhan_daily::kChgMa) && chgMa != 0u) {
            fccLimitUa = zizhan_batt_clamp_current_ma_to_ua(chgMa);
            (void)sheng_battmgr_set_fcc_limit_ua(&bm, fccLimitUa);
        }
        if (PE_parse_boot_argn("zizhan_batt_board", &bg, sizeof bg)) {
            boardGet = (bg == 0u) ? ShengBmBoardOff : (bg == 1u ? ShengBmBoardSheng : ShengBmBoardZizhan);
        } else {
            boardGet = ShengBmBoardZizhan;
        }
        bm.board_get = boardGet;
        sdpLimit = bm.sdp_limit_ua;
        loop = IOWorkLoop::workLoop();
        ringLock = IOSimpleLockAlloc();
        inbox = IOInterruptEventSource::interruptEventSource(this, &AppleSmartBattery::inboxAction);
        request = IOTimerEventSource::timerEventSource(this, &AppleSmartBattery::requestAction);
        refresh = IOTimerEventSource::timerEventSource(this, &AppleSmartBattery::refreshAction);
        if (!loop || !ringLock || !inbox || !request || !refresh || loop->addEventSource(inbox) != kIOReturnSuccess ||
            loop->addEventSource(request) != kIOReturnSuccess || loop->addEventSource(refresh) != kIOReturnSuccess)
            return false;
        native_battery_stats[0] = 1;
        const ShengAdspClient client = {&AppleSmartBattery::dspState, &AppleSmartBattery::dspReceive};
        channel = sheng_adsp_channel ? sheng_adsp_channel("PMIC_RTR_ADSP_APPS", 1024, 4, 0, &client, this) : nullptr;
        if (!channel) return false;
        native_battery_stats[0] = 2;
        return true;
    }
    int triggerImmediateRefresh(int slow) {
        if (!inbox || !__atomic_load_n(&channelUp, __ATOMIC_ACQUIRE)) {
            return -1;
        }
        __atomic_store_n(&forceRefresh, slow ? 2u : 1u, __ATOMIC_RELEASE);
        inbox->interruptOccurred(nullptr, nullptr, 0);
        return 0;
    }
    int requestThermalLevel(uint8_t level) {
        if (zizhan_batt_write_guard(SHENG_BATTMGR_OP_BATTERY_SET, ZIZHAN_BM_PROP_CHG_CTRL_LIM, (int32_t)level) !=
            ZIZHAN_BATT_WRITE_OK) {
            return -1;
        }
        if (!inbox || !__atomic_load_n(&channelUp, __ATOMIC_ACQUIRE)) {
            return -1;
        }
        const uint32_t targetState = static_cast<uint32_t>(level) + 1u;
        if (__atomic_load_n(&syncedThermState, __ATOMIC_ACQUIRE) == targetState &&
            __atomic_load_n(&pendingThermReq, __ATOMIC_ACQUIRE) == 0u) {
            return 0;
        }
        __atomic_store_n(&pendingThermReq, targetState, __ATOMIC_RELEASE);
        inbox->interruptOccurred(nullptr, nullptr, 0);
        return 0;
    }
};
OSDefineMetaClassAndStructors(AppleSmartBattery, IOPMPowerSource)
static AppleSmartBattery *gBatteryInstance;

extern "C" int pong_battery_request_refresh(int slow) {
    return gBatteryInstance ? gBatteryInstance->triggerImmediateRefresh(slow) : -1;
}

extern "C" void pong_battery_note_adsp_down(void) {
    zizhan_batt_temp_mark_adsp_down(&gBatteryTempSlot);
}

extern "C" int pong_battery_thermal_snapshot(ZizhanBatteryTempSnapshot *out) {
    return zizhan_batt_temp_read(&gBatteryTempSlot, out) ? 0 : -1;
}

extern "C" int pong_battery_set_thermal_level(uint8_t level) {
    return gBatteryInstance ? gBatteryInstance->requestThermalLevel(level) : -1;
}

extern "C" int pong_battery_gauge_snapshot(int32_t *charge_uah, int32_t *volt_mv, int32_t *curr_ma, uint32_t *cycles) {
    if (native_battery_stats[0] < 4) { return -1; }
    const int32_t q = __atomic_load_n(&native_battery_raw[9], __ATOMIC_ACQUIRE);
    if (q <= 0) { return -1; }
    if (charge_uah) { *charge_uah = q; }
    if (volt_mv) { *volt_mv = __atomic_load_n(&native_battery_stats[2], __ATOMIC_ACQUIRE); }
    if (curr_ma) { *curr_ma = __atomic_load_n(&native_battery_stats[3], __ATOMIC_ACQUIRE); }
    if (cycles) { *cycles = static_cast<uint32_t>(__atomic_load_n(&native_battery_stats[6], __ATOMIC_ACQUIRE)); }
    return 0;
}

extern "C" int pong_battery_status_snapshot(int32_t *soc_pct, int32_t *volt_mv, int32_t *curr_ma, uint32_t *charging) {
    if (native_battery_stats[0] < 4) { return -1; }
    int32_t pct = __atomic_load_n(&native_battery_stats[1], __ATOMIC_ACQUIRE);
    if (pct < 0 || pct > 100) {
        return -1;
    }
    const int32_t flags = __atomic_load_n(&native_battery_stats[5], __ATOMIC_ACQUIRE);
    if (soc_pct) { *soc_pct = pct; }
    if (volt_mv) { *volt_mv = __atomic_load_n(&native_battery_stats[2], __ATOMIC_ACQUIRE); }
    if (curr_ma) { *curr_ma = __atomic_load_n(&native_battery_stats[3], __ATOMIC_ACQUIRE); }
    if (charging) { *charging = (flags & 4) ? 1u : 0u; }
    return 0;
}

// Called by BatteryProbe.cpp once this file's classes are registered.
extern "C" void sheng_battery_start(void) {
    AppleSmartBattery *battery = OSTypeAlloc(AppleSmartBattery);
    if (!battery || !battery->init() || !battery->attach(IOService::getPlatform())) {
        if (battery) battery->release();
        native_battery_stats[0] = -1;
        return;
    }
    if (!battery->startBattery()) {
        native_battery_stats[0] = native_battery_stats[0] > 0 ? -native_battery_stats[0] - 1 : -1;
        battery->detach(IOService::getPlatform());
        battery->release();
        return;
    }
    gBatteryInstance = battery;
    battery->release();  // the platform's attachment keeps it
}
