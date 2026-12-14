// SPDX-License-Identifier: BSD-2-Clause-Patent
//
// Generic AArch64 Darwin platform expert for a supplied Apple-format device
// tree. It derives from XNU's real IODTPlatformExpert and relies on the
// platform's own DT root name ("device-tree") for matching. Optional zizhan
// observation gets its board resources from the supplied DT, not constants here.
//
// The DT must contain the nodes XNU's IODT platform path consumes:
//   /chosen with a CHRP NVRAM proxy (nvram-bank-size, nvram-proxy-data)
//   /options, /cpus, /arm-io and /defaults
// The NVRAM proxy is required so the real IODTNVRAM is published before any
// security initialization. This driver does not fabricate NVRAM or suppress
// a missing one; absent inputs make configure() fail.

#include <IOKit/IOPlatformExpert.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOLib.h>
#include <libkern/c++/OSData.h>
#include <libkern/c++/OSIterator.h>
#include <pexpert/pexpert.h>
#include <kern/clock.h>
#include "PongBootReset.h"
#include "PongCpuPark.h"
#include "ZizhanHallProbe.h"
#include "ZizhanBtProbe.h"
#include "ZizhanTop.h"
#include "ZizhanCpuOffline.h"
#include "ZizhanOuterProbe.h"
#include "ZizhanPowerInject.h"
#include "ZizhanVolumeInject.h"
#include "ZizhanTsensProbe.h"
#include "ZizhanThermalService.h"
#include "ZizhanPowerAudit.h"
#include "ZizhanDisplayPowerService.h"
#include "ZizhanSleep.h"
#include "ZizhanDebugBridge.h"

extern "C" bool pong_cpu_start(IOService *platform);

/* The zizhan services refer to display, scanout and backlight entry points weakly, but the static kernel link has no
 * undefined weak symbols. Reduced kernels (pong_ipados18_ci_defconfig) lack those components, so define stand-ins:
 * no scanout ever flips, and every display/backlight request fails, which the services already treat as unavailable. */
#if !XNU_PONG_ADRENO_PLATFORM
extern "C" {
volatile uint32_t pong_zc_flipped_tag = 0;
int zizhan_dsi_power_sequence(const uint8_t *, const uint16_t *, uint32_t, int) { return -1; }
void pong_scanout_set_cover_redirect(int) {}
uint32_t pong_scanout_cover_snapshot(const uint8_t **, uint64_t *, uint32_t *, uint32_t *, uint32_t *) { return 0; }
void pong_gpu_dcvs_wake(void) {}
}
#endif
#if !XNU_PONG_WIFI
extern "C" void pong_wifi_set_system_sleep(int) {}
extern "C" int pong_wifi_dhcp_handshake_busy(void) { return 0; }
#endif
#if !(XNU_PONG_WIFI || XNU_PONG_POWER)
extern "C" {
int pong_backlight_level(uint32_t *) { return -1; }
int pong_backlight_set(uint32_t, uint32_t) { return -1; }
int pong_backlight_set_noclamp(uint32_t, uint32_t) { return -1; }
void pong_backlight_set_muted(int) {}
int zizhan_slpi_proximity_near(void) { return 0; }
int32_t zizhan_slpi_ambient_lux_milli(void) { return -1; }
void zizhan_slpi_set_prox_sim(int) {}
int zizhan_slpi_hinge_closed(void) { return -1; }
int32_t zizhan_slpi_hinge_deg_milli(void) { return -1; }
void zizhan_slpi_set_hinge_sim(int) {}
volatile int32_t native_battery_stats[16] = {};
void zizhan_standby_rpmh_sleep(int) {}
void zizhan_standby_rpmh_prepare_sleep(void) {}
void zizhan_standby_rpmh_commit_sleep(void) {}
void zizhan_mpss_set_system_sleep(int) {}
int pong_battery_request_refresh(int) { return -1; }
int pong_battery_gauge_snapshot(int32_t *, int32_t *, int32_t *, uint32_t *) { return -1; }
int pong_battery_status_snapshot(int32_t *, int32_t *, int32_t *, uint32_t *) { return -1; }
int pong_battery_thermal_snapshot(ZizhanBatteryTempSnapshot *) { return -1; }
int pong_battery_set_thermal_level(uint8_t) { return -1; }
int zizhan_audio_sleep_busy(void) { return 0; }
int zizhan_cam_sleep_busy(void) { return 0; }
int zizhan_vpu_sleep_busy(void) { return 0; }
void zizhan_vpu_sleep_preempt(void) {}
void zizhan_vpu_sleep_wake(void) {}
}
#endif
#if XNU_PONG_WIFI
extern "C" void pong_wifi_start_optional(void);
#endif
#if XNU_PONG_WIFI || XNU_PONG_POWER
extern "C" void pong_power_start_optional(void);
#endif
#if XNU_PONG_ADRENO_PLATFORM
extern "C" void pong_adreno_start_optional(void);
#endif

// Observation counters describe actual published nubs, not started drivers.
extern "C" {
volatile uint32_t armdt_platform_configured = 0;
volatile uint32_t armdt_platform_child_count = 0;
volatile uint32_t armdt_platform_cpu_count = 0;
volatile uint32_t armdt_platform_bus_count = 0;
volatile uint32_t armdt_platform_defaults_count = 0;
volatile uint32_t armdt_platform_nvram_proxy = 0;
volatile uint32_t armdt_platform_device_count = 0;
volatile uint32_t pong_cpu_thermal_level = 0;
volatile uint32_t pong_gpu_thermal_level = 0;
}

class ArmDTPlatform : public IODTPlatformExpert {
  OSDeclareDefaultStructors (ArmDTPlatform)
public:
  bool configure (IOService *provider) override;
  const char *deleteList (void) override;
  const char *excludeList (void) override;
  long getGMTTimeOfDay (void) override;
  void setGMTTimeOfDay (long seconds) override;
  void sleepKernel (void) override;
private:
  long fCalendarOffset;
  bool hasNVRAMProxy (IOService *provider);
  bool createDeviceNubs (IOService *provider);
};

OSDefineMetaClassAndStructors (ArmDTPlatform, IODTPlatformExpert)

// Boot-epoch clock, backed by a supplied host/firmware UTC sample
// and the real continuous arch timer (CNTVCT_EL0 / CNTFRQ_EL0) so wall clock
// keeps advancing across IOPMrootDomain deep sleep. Software clock, not a claimed PMIC RTC.
static long continuousClockSeconds (void)
{
  uint64_t ticks = 0, freq = 0, sec = 0;
  __asm__ volatile ("isb; mrs %0, cntvct_el0" : "=r" (ticks));
  __asm__ volatile ("mrs %0, cntfrq_el0" : "=r" (freq));
  if (zizhan_rtc_continuous_sec (ticks, freq, &sec)) {
    return (long) sec;
  }
  clock_sec_t uptime;
  clock_usec_t microseconds;
  clock_get_system_microtime (&uptime, &microseconds);
  return (long) uptime;
}

long ArmDTPlatform::getGMTTimeOfDay (void)
{
  long offset = __atomic_load_n (&fCalendarOffset, __ATOMIC_ACQUIRE);
  if (offset == 0) {
    return 0;
  }
  return offset + continuousClockSeconds ();
}

void ArmDTPlatform::setGMTTimeOfDay (long seconds)
{
  __atomic_store_n (&fCalendarOffset, seconds - continuousClockSeconds (), __ATOMIC_RELEASE);
}

void ArmDTPlatform::sleepKernel (void)
{
  zizhan_sleep::on_sleep_kernel_enter ();
  IODTPlatformExpert::sleepKernel ();
}

// Serialized empty name lists: XNU's processTopLevel() treats a null pointer
// as "every entry" (remove every child), not as "nothing". An empty list
// genuinely selects no entry, so the supplied device tree is preserved.
const char *ArmDTPlatform::deleteList (void)
{
  return "()";
}

const char *ArmDTPlatform::excludeList (void)
{
  return "()";
}

bool ArmDTPlatform::hasNVRAMProxy (IOService *provider)
{
  IORegistryEntry *chosen = provider->childFromPath ("chosen", gIODTPlane);
  if (chosen == nullptr) {
    return false;
  }
  OSData *bankSize = OSDynamicCast (OSData, chosen->getProperty ("nvram-bank-size"));
  OSData *proxyData = OSDynamicCast (OSData, chosen->getProperty ("nvram-proxy-data"));
  bool valid = (bankSize != nullptr) && (bankSize->getLength () == sizeof (uint32_t)) &&
               (proxyData != nullptr) && (proxyData->getLength () != 0);
  chosen->release ();
  return valid;
}

bool ArmDTPlatform::createDeviceNubs (IOService *provider)
{
  IORegistryEntry *bus = provider->childFromPath ("arm-io", gIODTPlane);
  if (bus == nullptr) {
    return false;
  }
  // IODTPlatformExpert's IOPlatformDevice nubs resolve resources through
  // their provider's IOPlatformExpert::getNubResources. They must therefore
  // be attached to this platform expert, not to the arm-io IOPlatformDevice
  // (ArmVirtPlatform uses the same parent relationship). The device-tree
  // parent remains arm-io, so reg/ranges resolution still follows the bus.
  // Publish every real arm-io child, not only the first pattern match. The
  // GIC lives here, and the UFS host/PHY nodes must be visible to their native
  // drivers too. processTopLevel() still uses deleteList()/excludeList().
  OSIterator *iterator = bus->getChildIterator (gIODTPlane);
  bus->release ();
  if (iterator == nullptr) {
    return false;
  }
  uint32_t count = 0;
  IORegistryEntry *entry;
  while ((entry = OSDynamicCast (IORegistryEntry, iterator->getNextObject ())) != nullptr) {
    IOService *nub = createNub (entry);
    if (nub == nullptr) {
      continue;
    }
    if (!nub->attach (this)) {
      nub->release ();
      continue;
    }
    nub->registerService ();
    IOLog ("ArmDTPlatform: published DT nub %s\n", nub->getName ());
    nub->release ();
    count++;
  }
  iterator->release ();
  armdt_platform_device_count = count;
  return true;
}

bool ArmDTPlatform::configure (IOService *provider)
{
  // zizhan unattended bring-up (pong_autoreset=<s>): later resets land in fastboot with the ramoops intact.
  pong_boot_reset::start ();
  pong_cpu_park::start ();
  __atomic_store_n (&fCalendarOffset, 0, __ATOMIC_RELAXED);
  IORegistryEntry *chosen = provider->childFromPath ("chosen", gIODTPlane);
  OSData *sample = chosen ? OSDynamicCast (OSData, chosen->getProperty ("boot-epoch")) : nullptr;
  uint64_t epoch = 0;
  if (sample && sample->getLength () == sizeof (epoch))
    memcpy (&epoch, sample->getBytesNoCopy (), sizeof (epoch));
  if (chosen) chosen->release ();
  if (epoch >= 978307200ULL && epoch <= 4102444800ULL) {
    setGMTTimeOfDay ((long) epoch);
    IOLog ("ArmDTPlatform: software calendar anchored to boot-epoch %llu\n", epoch);
  }
  IORegistryEntry *cpus = provider->childFromPath ("cpus", gIODTPlane);
  IORegistryEntry *bus = provider->childFromPath ("arm-io", gIODTPlane);
  IORegistryEntry *defaults = provider->childFromPath ("defaults", gIODTPlane);
  IORegistryEntry *options = provider->childFromPath ("options", gIODTPlane);
  bool structure = (cpus != nullptr) && (bus != nullptr) &&
                   (defaults != nullptr) && (options != nullptr);
  if (cpus != nullptr) { cpus->release (); }
  if (bus != nullptr) { bus->release (); }
  if (defaults != nullptr) { defaults->release (); }
  if (options != nullptr) { options->release (); }
  if (!structure) {
    IOLog ("ArmDTPlatform: required /cpus, /arm-io, /defaults or /options node is absent\n");
    return false;
  }
  if (!hasNVRAMProxy (provider)) {
    IOLog ("ArmDTPlatform: /chosen does not supply a usable CHRP NVRAM proxy\n");
    return false;
  }

  // The inherited implementation publishes real IODTNVRAM from /chosen,
  // then attaches the CPU and top-level nubs. No identity or resource is
  // invented here; failure is returned instead of replaced with a stub.
  if (!IODTPlatformExpert::configure (provider)) {
    return false;
  }

  OSIterator *iterator = getChildIterator (gIOServicePlane);
  if (iterator == nullptr) {
    return false;
  }
  uint32_t count = 0;
  uint32_t cpuCount = 0;
  uint32_t busCount = 0;
  uint32_t defaultsCount = 0;
  IORegistryEntry *child;
  while ((child = OSDynamicCast (IORegistryEntry, iterator->getNextObject ())) != nullptr) {
    count++;
    OSData *type = OSDynamicCast (OSData, child->getProperty ("device_type"));
    if ((type != nullptr) && (type->getLength () == 4) &&
        (memcmp (type->getBytesNoCopy (), "cpu", 4) == 0)) {
      cpuCount++;
    }
    if (strcmp (child->getName (), "arm-io") == 0) {
      busCount++;
    }
    if (strcmp (child->getName (), "defaults") == 0) {
      defaultsCount++;
    }
  }
  iterator->release ();
  armdt_platform_child_count = count;
  armdt_platform_cpu_count = cpuCount;
  armdt_platform_bus_count = busCount;
  armdt_platform_defaults_count = defaultsCount;
  armdt_platform_nvram_proxy = 1;
  // Publish the bus child devices (interrupt controller, VirtIO MMIO, ...)
  // as real IOPlatformDevice nubs. No driver is started here.
  if (!createDeviceNubs (provider)) {
    return false;
  }
  // All CPU nubs now exist. Register them together before PSCI CPU_ON.
  if (!pong_cpu_start(this)) {
    IOLog("ArmDTPlatform: boot CPU startup failed\n");
    return false;
  }
  armdt_platform_configured = 1;
  zizhan_display_power_service::init();
  IOLog("ZIZHAN_DAILY: profile=%u (thermal=2 cpu90 gpu85, display_power=1, power_observe=1, hall_observe=2, outer_fold=1, outer_touch=1, cpu_offline=1, sleep=1, chg_ma=1500, slpi=4, sensors_all=1, als_autobright=0, bt_probe=4, audio_svc=1, audio_cap=1, audio_prm=42, cam_raw10=1, vrr=0, inject_apps=1 unless set; zizhan_daily=0 disables)\n",
        zizhan_daily::profile_on() ? 1u : 0u);
  zizhan_tsens::start(provider);
  zizhan_thermal::start(provider);
  zizhan_hall::start(provider);
  zizhan_power_audit::start(provider);
  zizhan_power_inject::start();
  zizhan_vol_inject::start();
  zizhan_bt_probe::start();
  zizhan_top::start();          // default off; zizhan_top=1 logs the busiest processes every 30 s (POWER-03)
  zizhan_cpu_offline::start();  // daily default: CPU 2..7 offline while the display is off (zizhan_cpu_offline=0 disables)
  zizhan_sleep::start(provider); // POWER-02: IOPMrootDomain platform sleep (zizhan_sleep=1 / platform-sleep=1)
  zizhan_outer_probe::start();
  zizhan_debug_bridge::start();
#if XNU_PONG_WIFI || XNU_PONG_POWER
  pong_power_start_optional();   // ADSP and battery (pong_adsp), independent of the Wi-Fi stack
#endif
#if XNU_PONG_WIFI
  pong_wifi_start_optional();
#endif
  IOLog ("ArmDTPlatform: registered platform cpus=%u arm-io=%u devices=%u nvram-proxy=%u\n",
         cpuCount, busCount, armdt_platform_device_count, armdt_platform_nvram_proxy);
  registerService ();
#if XNU_PONG_ADRENO_PLATFORM
  pong_adreno_start_optional();
#endif
  return true;
}
