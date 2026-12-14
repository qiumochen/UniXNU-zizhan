/* SPDX-License-Identifier: MIT
 * Data A Live's busiest-core/headroom/hysteresis policy, adapted to Pong's
 * EPSS LUTs and 4+3+1 topology. Register facts: NothingOSS cpufreq-hw and
 * Pong DT. No SCMI/Oryon addresses, boost modes or foreign thermal trips.
 */
#pragma once
#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    ZIZHAN_L3_TAIL_HOLD_MS = 800u,
    ZIZHAN_L3_IDLE_SETTLE_MS = 1000u,
    ZIZHAN_L3_ACTIVE_LOAD_PCT = 30u,
    ZIZHAN_L3_IDLE_LOAD_PCT = 15u,
    ZIZHAN_L3_IDLE_FLOOR_KHZ = 614400u,
    ZIZHAN_L3_MID_FLOOR_KHZ = 960000u,
    ZIZHAN_L3_STEP_DOWN_MAX = 4u,
    ZIZHAN_CPU_POLL_ON_MS = 32u,
    ZIZHAN_CPU_POLL_OFF_MS = 100u,
};

static inline unsigned zizhan_l3_resolve_mode(unsigned requested_mode, unsigned fixed_override)
{
    if (fixed_override != 0u) {
        return 1u;
    }
    return requested_mode <= 3u ? requested_mode : 3u;
}

static inline unsigned zizhan_l3_row_at_least(const unsigned *l3_khz, unsigned l3_levels, uint64_t want_khz)
{
    if (!l3_khz || l3_levels == 0u) {
        return 0u;
    }
    unsigned row = l3_levels - 1u;
    for (unsigned i = 0u; i < l3_levels; ++i) {
        if (l3_khz[i] >= want_khz) {
            row = i;
            break;
        }
    }
    return row;
}

static inline unsigned zizhan_l3_adaptive_row(const unsigned *l3_khz,
                                              unsigned l3_levels,
                                              unsigned cur_row,
                                              bool boosted,
                                              uint64_t since_touch_ms,
                                              unsigned max_cluster_load,
                                              unsigned fastest_share_permille,
                                              bool display_off,
                                              bool thermal_throttled)
{
    if (!l3_khz || l3_levels == 0u) {
        return 0u;
    }
    const unsigned top_row = l3_levels - 1u;
    const unsigned safe_cur = cur_row < l3_levels ? cur_row : top_row;
    const uint64_t cap_khz = l3_khz[top_row];
    const uint64_t prop_khz = (cap_khz * (uint64_t)fastest_share_permille) / 1000ull;
    const unsigned prop_row = zizhan_l3_row_at_least(l3_khz, l3_levels, prop_khz);

    if (thermal_throttled) {
        return prop_row;
    }
    if (boosted || since_touch_ms <= (uint64_t)ZIZHAN_L3_TAIL_HOLD_MS ||
        max_cluster_load >= ZIZHAN_L3_ACTIVE_LOAD_PCT) {
        return top_row;
    }
    if (display_off) {
        return safe_cur > ZIZHAN_L3_STEP_DOWN_MAX ? (safe_cur - ZIZHAN_L3_STEP_DOWN_MAX) : 0u;
    }
    if (since_touch_ms > (uint64_t)ZIZHAN_L3_IDLE_SETTLE_MS &&
        max_cluster_load < ZIZHAN_L3_IDLE_LOAD_PCT) {
        const unsigned idle_row = zizhan_l3_row_at_least(l3_khz, l3_levels, ZIZHAN_L3_IDLE_FLOOR_KHZ);
        if (safe_cur <= idle_row) {
            return idle_row;
        }
        const unsigned diff = safe_cur - idle_row;
        return diff > ZIZHAN_L3_STEP_DOWN_MAX ? (safe_cur - ZIZHAN_L3_STEP_DOWN_MAX) : idle_row;
    }
    const unsigned mid_row = zizhan_l3_row_at_least(l3_khz, l3_levels, ZIZHAN_L3_MID_FLOOR_KHZ);
    unsigned hold_row = safe_cur < mid_row ? mid_row : safe_cur;
    if (prop_row > hold_row) {
        hold_row = prop_row;
    }
    return hold_row;
}

static inline uint32_t zizhan_cpu_policy_wait_ms(int legacy_poll, int display_power)
{
    if (legacy_poll != 0) {
        return 8u;
    }
    return (display_power == 0) ? ZIZHAN_CPU_POLL_OFF_MS : ZIZHAN_CPU_POLL_ON_MS;
}

#ifdef __cplusplus
}
#endif

#if !defined(ZIZHAN_CPU_POLICY_HOST_TEST)
#include <IOKit/IOLib.h>
#include <IOKit/IODeviceMemory.h>
#include <kern/thread.h>
#include <kern/sched_prim.h>
#include <kern/clock.h>
#include <pexpert/pexpert.h>
#include "../ArmDTPlatform/ZizhanThermalPolicy.h"
extern "C" uint64_t pong_cpu_idle_mach(unsigned int);
extern "C" kern_return_t clear_wait(thread_t, wait_result_t);
extern "C" void (*pong_touch_activity_hook)(void) __attribute__((weak));
extern "C" int zizhan_display_power_state(void) __attribute__((weak));
extern "C" unsigned pong_thermal_domain_count(void);
extern "C" void pong_cpu_policy_on_touch(void);
/* zizhan touch boost (docs/progress/2026-11-01-120hz-and-cadence.md section 8): bsd/dev/pong_fts.c counts every touch report, real
 * or pong_touch_synth. A gesture's first frames were computed at the idle clock while the load windows ramped (at most doubling
 * per 32 ms): SpringBoard's main thread ran 200-300 ms before an app-open zoom moved. As data-a-live's fuxi_perf (0097) does on
 * input, every domain is held at its cap from the first report until pong_cpu_boost_ms (default 400, 0 = off) after the last;
 * the caps are the policy's own and no boost row is used. */
extern "C" volatile uint32_t pong_touch_activity __attribute__((weak));
/* zizhan THERM-01 (ZizhanThermalService.h): 0 = unrestricted, 20 = the
 * lowest usable EPSS row. Weak so a reduced kernel without the service links. */
extern "C" volatile uint32_t pong_cpu_thermal_level __attribute__((weak));
/* zizhan L3 (docs/progress/2026-11-01-120hz-and-cadence.md section 12): nothing voted the EPSS L3, the CPUs' shared cache clock.
 * Mainline osm-l3.c "qcom,epss-l3" (sm8450.dtsi interconnect@17d90000), as UniXNU-sheng package/CpuFreqProbe.cpp votes it on
 * SM8550: LUT at 0x100 in the domains' row format, vote at 0x90; no other offset is touched. The boot loader leaves level 13
 * (1593 MHz of 300-1804). pong_l3=0 leaves that, 1 (default) votes the top level once, 2 follows the fastest domain (the lowest
 * level at or above that domain's share of its cap times the L3 top, the top while touch-boosted), as mainline's CPU OPP tables
 * scale the L3 with the CPU clock. Synthetic app opens (g173 mode 2, g174 the top): return-home gap median 116 vs 58 ms, moving
 * 47.5 vs 54.3 fps; the following mode spends most of the time below the boot level.
 * pong_cpu_probe=1 measures, once at start and bound to cpu 0, 4 and 7 in turn, the clock (dependent adds) and load-to-use
 * latency (pointer chase) with the L3 as booted and again at its top. */
extern "C" processor_t cpu_to_processor(int cpu);
extern "C" processor_t thread_bind(processor_t processor);
namespace PongCpuPolicy {
struct Domain {
    unsigned first,count,cap_khz;
    IOMemoryMap *map=nullptr;
    volatile uint32_t *regs=nullptr,*pdmem=nullptr;
    unsigned khz[40]{},levels=0,down=0,sleep_row=0;
    bool live=false;
};
/* Caps: the highest row of each domain's hardware LUT that Android's cpufreq lists as a normal (non-boost) frequency on this
 * phone: 2016000 / 2745600 / 2995200 kHz (policy0/4/7 scaling_available_frequencies, 2026-11-23; 3187200 on the X2 is a boost
 * row and stays unused). The earlier 1804800 / 2496000 were the Nothing Phone (2)'s lower clocks.
 * boot-args pong_cpu_cap0 / pong_cpu_cap4 / pong_cpu_cap7=<kHz> override a domain's cap (e.g. the old values for an A/B). */
static Domain domains[]={{0,4,2016000},{4,3,2745600},{7,1,2995200}};
static volatile uint32_t gLiveDomains;
static Domain l3{0,0,0};
static IOMemoryMap *pdmem_map;
static IOLock *gPolicyLock;
static volatile uint32_t gSleepFloor;
static volatile uint32_t gTouchWakeSeq;
static volatile uint32_t gTouchWaiter;
static unsigned gL3Mode = 3;
static unsigned thermalLevel()
{
    if(!&pong_cpu_thermal_level)return 0;
    const unsigned level=__atomic_load_n(&pong_cpu_thermal_level,__ATOMIC_ACQUIRE);
    return level>20u?20u:level;
}
static unsigned thermalCapKhz(const Domain &d,unsigned level)
{
    return zizhan_thermal_cpu_cap_khz(level,d.khz,d.levels);
}
static unsigned stateKhz(const Domain &d){return (d.regs[0x20/4]&255)*19200u;}
static bool prepareL3()
{
    auto memory=IODeviceMemory::withRange(0x17d90000ull,4096);
    if(!memory)return false;
    l3.map=memory->map(kIOMapAnywhere|kIOMapInhibitCache);memory->release();
    if(!l3.map)return false;
    l3.regs=reinterpret_cast<volatile uint32_t *>(l3.map->getVirtualAddress());
    unsigned previous=0;
    for(unsigned i=0;i<40;++i) {
        const uint32_t row=l3.regs[(0x100+4*i)/4];
        const unsigned khz=(row>>30)?(row&255)*19200u:300000u;
        if(i && khz==previous)break;
        if(khz<300000 || khz>3200000 || (i && khz<previous))return false;
        l3.khz[i]=previous=khz;l3.levels=i+1;
    }
    if(l3.levels<2) {
        return false;
    }
    l3.cap_khz=l3.khz[l3.levels-1];
    IOLog("Pong CPU: L3 enable %u LUT=%u %u-%u kHz, boot vote %u\n",l3.regs[0]&1,l3.levels,l3.khz[0],l3.cap_khz,l3.regs[0x90/4]);
    const bool enabled=(l3.regs[0]&1)!=0;
    __atomic_store_n(&l3.live,enabled,__ATOMIC_RELEASE);
    return enabled;
}
static IOLock *ensurePolicyLock()
{
    IOLock *lock=__atomic_load_n(&gPolicyLock,__ATOMIC_ACQUIRE);
    if(lock) {
        return lock;
    }
    IOLock *fresh=IOLockAlloc();
    if(!fresh) {
        return nullptr;
    }
    IOLock *expected=nullptr;
    if(__atomic_compare_exchange_n(&gPolicyLock,&expected,fresh,false,__ATOMIC_RELEASE,__ATOMIC_ACQUIRE)) {
        return fresh;
    }
    IOLockFree(fresh);
    return expected;
}
static void lockPolicy()
{
    IOLock *lock=ensurePolicyLock();
    if(lock) {
        IOLockLock(lock);
    }
}
static void unlockPolicy()
{
    IOLock *lock=__atomic_load_n(&gPolicyLock,__ATOMIC_ACQUIRE);
    if(lock) {
        IOLockUnlock(lock);
    }
}
static void voteL3(unsigned level)
{
    if(!l3.live || level>=l3.levels || l3.regs[0x90/4]==level)return;
    l3.regs[0x90/4]=level;
    __asm__ volatile("dsb oshst":::"memory");
}
static void setTop(Domain &d)
{
    unsigned top=40;
    const unsigned thermal=thermalCapKhz(d,thermalLevel());
    for(unsigned i=0;i<d.levels;++i)if(d.khz[i] && d.khz[i]<=d.cap_khz &&
        (!thermal || d.khz[i]<=thermal))top=i;
    if(top!=40 && d.regs[0x320/4]!=top){*d.pdmem=top;d.regs[0x320/4]=top;}
    d.down=0;
}
static void setFloor(Domain &d)
{
    unsigned low=40;
    for(unsigned i=0;i<d.levels;++i)if(d.khz[i]){low=i;break;}
    if(low!=40 && d.regs[0x320/4]!=low){*d.pdmem=low;d.regs[0x320/4]=low;}
    d.down=0;
}
static uint64_t ticksToNs(uint64_t t){uint64_t ns=0;absolutetime_to_nanoseconds(t,&ns);return ns;}
/* load-to-use latency in tenths of ns over a random cycle of `bytes` worth of 64-byte lines */
static unsigned chase(uint64_t *buf,size_t bytes)
{
    const size_t lines=bytes/64;
    uint64_t seed=0x9e3779b97f4a7c15ull;
    for(size_t i=0;i<lines;++i)buf[i*8]=i;
    for(size_t i=lines-1;i>0;--i) {     /* Sattolo: one cycle through every line */
        seed^=seed<<13;seed^=seed>>7;seed^=seed<<17;
        const size_t j=seed%i,t=buf[i*8];buf[i*8]=buf[j*8];buf[j*8]=t;
    }
    for(size_t i=0;i<lines;++i)buf[i*8]=(uint64_t)&buf[buf[i*8]*8];
    uint64_t *p=buf;
    for(size_t i=0;i<lines;++i)p=(uint64_t *)*p;     /* warm */
    const unsigned steps=200000;
    const uint64_t t0=mach_absolute_time();
    for(unsigned i=0;i<steps;i+=8) {
        p=(uint64_t *)*p;p=(uint64_t *)*p;p=(uint64_t *)*p;p=(uint64_t *)*p;
        p=(uint64_t *)*p;p=(uint64_t *)*p;p=(uint64_t *)*p;p=(uint64_t *)*p;
    }
    const uint64_t ns=ticksToNs(mach_absolute_time()-t0);
    __asm__ volatile(""::"r"(p));
    return unsigned(ns*10/steps);
}
/* MHz from a chain of dependent adds (one cycle each on the A510, A710 and X2) over about 5 ms */
static unsigned clockMhz()
{
    uint64_t x=0;const unsigned loops=20000;
    const uint64_t t0=mach_absolute_time();
    for(unsigned i=0;i<loops;++i)__asm__ volatile(".rept 500\n add %0, %0, #1\n .endr":"+r"(x));
    const uint64_t ns=ticksToNs(mach_absolute_time()-t0);
    return ns?unsigned(uint64_t(loops)*500*1000/ns):0;
}
static void probe()
{
    const size_t big=32u<<20;
    auto buf=static_cast<uint64_t *>(IOMallocAligned(big,16384));
    if(!buf){IOLog("Pong CPU probe: no buffer\n");return;}
    static const int cpus[]={0,4,7};
    static const size_t sizes[]={32u<<10,256u<<10,3u<<20,32u<<20};
    for(unsigned pass=0;pass<2;++pass) {
        if(pass)voteL3(l3.levels-1);
        for(int cpu:cpus) {
            processor_t processor=cpu_to_processor(cpu);
            if(!processor)continue;
            thread_bind(processor);thread_block(THREAD_CONTINUE_NULL);
            Domain *dom=nullptr;for(auto &d:domains)if(d.live && unsigned(cpu)>=d.first && unsigned(cpu)<d.first+d.count)dom=&d;
            if(dom)setTop(*dom);
            __asm__ volatile("dsb oshst":::"memory");
            uint64_t warm=0;nanoseconds_to_absolutetime(100000000ull,&warm);   /* 100 ms busy: the clock settles */
            for(const uint64_t until=mach_absolute_time()+warm;mach_absolute_time()<until;)clockMhz();
            const unsigned mhz=clockMhz(),state=dom?stateKhz(*dom)/1000:0;
            unsigned lat[4];for(unsigned i=0;i<4;++i)lat[i]=chase(buf,sizes[i]);
            IOLog("Pong CPU probe: L3 vote %u (%u MHz) cpu%d %u MHz (state %u): latency 32K %u.%u 256K %u.%u 3M %u.%u 32M %u.%u ns\n",
                l3.live?l3.regs[0x90/4]:99,l3.live && l3.regs[0x90/4]<l3.levels?l3.khz[l3.regs[0x90/4]]/1000:0,cpu,mhz,state,
                lat[0]/10,lat[0]%10,lat[1]/10,lat[1]%10,lat[2]/10,lat[2]%10,lat[3]/10,lat[3]%10);
        }
    }
    thread_bind(PROCESSOR_NULL);thread_block(THREAD_CONTINUE_NULL);
    IOFreeAligned(buf,big);
}
static void stop() __attribute__((noreturn));
static void stop()
{thread_terminate(current_thread());thread_block(THREAD_CONTINUE_NULL);__builtin_unreachable();}
static bool prepare(Domain &d,unsigned index)
{
    auto memory=IODeviceMemory::withRange(0x17d91000ull+index*4096,4096);
    if(!memory)return false;
    d.map=memory->map(kIOMapAnywhere|kIOMapInhibitCache);memory->release();
    if(!d.map)return false;
    d.regs=reinterpret_cast<volatile uint32_t *>(d.map->getVirtualAddress());
    unsigned previous=0;
    for(unsigned i=0;i<40;++i) {
        const uint32_t row=d.regs[(0x100+4*i)/4];
        const unsigned src=row>>30,cores=(row>>16)&15;
        const unsigned khz=src?(row&255)*19200u:300000u;
        if(i && khz==previous)break;
        if(khz<300000 || khz>3200000 || (i && khz<previous))return false;
        previous=khz;
        // DT max_cores=4 in all three frequency domains. Different core
        // counts mark boost rows; preserve their LUT indices but skip them.
        if(cores==4 && khz<=d.cap_khz)d.khz[i]=khz;
        d.levels=i+1;
    }
    const unsigned current=d.regs[0x320/4];
    if(d.levels<2 || current>=d.levels)return false;
    bool usable=false;for(unsigned i=0;i<d.levels;++i)usable|=d.khz[i]!=0;
    if(!usable)return false;
    d.pdmem=reinterpret_cast<volatile uint32_t *>(pdmem_map->getVirtualAddress()+0x804+4*index);
    __atomic_store_n(&d.live,true,__ATOMIC_RELEASE);
    IOLog("Pong CPU: EPSS domain%u CPU%u-%u LUT=%u cap=%u kHz, hardware limits retained\n",
        index,d.first,d.first+d.count-1,d.levels,d.cap_khz);
    return true;
}
static void worker(void *,wait_result_t)
{
    IOSleep(3000);
    auto memory=IODeviceMemory::withRange(0x17d09000,4096);
    if(memory){pdmem_map=memory->map(kIOMapAnywhere|kIOMapInhibitCache);memory->release();}
    if(!pdmem_map){IOLog("Pong CPU: EPSS skipped: PDMEM unavailable\n");stop();}
    {static const char *const names[3]={"pong_cpu_cap0","pong_cpu_cap4","pong_cpu_cap7"};
     for(unsigned i=0;i<3;++i) {
         unsigned khz=0;
         if(PE_parse_boot_argn(names[i],&khz,sizeof khz) && khz>=300000 && khz<=domains[i].cap_khz){domains[i].cap_khz=khz;}
     }}
    unsigned live=0;
    lockPolicy();
    for(unsigned i=0;i<3;++i) {
        live+=prepare(domains[i],i);
    }
    unlockPolicy();
    __atomic_store_n(&gLiveDomains,live,__ATOMIC_RELEASE);
    if(!live){IOLog("Pong CPU: EPSS skipped: no valid native LUT\n");stop();}
    unsigned l3Mode=3u,l3Fixed=0u,legacyPoll=0u;
    (void)PE_parse_boot_argn("pong_l3",&l3Mode,sizeof l3Mode);
    (void)PE_parse_boot_argn("pong_cpu_l3",&l3Mode,sizeof l3Mode);
    (void)PE_parse_boot_argn("zizhan_l3_fixed",&l3Fixed,sizeof l3Fixed);
    (void)PE_parse_boot_argn("zizhan_cpu_poll_legacy",&legacyPoll,sizeof legacyPoll);
    l3Mode=zizhan_l3_resolve_mode(l3Mode,l3Fixed);
    lockPolicy();
    gL3Mode=l3Mode;
    if(l3Mode) {
        if(!prepareL3()) {
            IOLog("Pong CPU: L3 not voted (unmapped, invalid LUT or disabled)\n");
        }
    }
    unlockPolicy();
    unsigned probeOn=0;PE_parse_boot_argn("pong_cpu_probe",&probeOn,sizeof probeOn);
    if(probeOn){probe();}
    lockPolicy();
    if((l3Mode==1 || l3Mode==3) && __atomic_load_n(&l3.live,__ATOMIC_ACQUIRE)){voteL3(l3.levels-1);}
    unlockPolicy();
    if(&pong_touch_activity_hook) {
        __atomic_store_n(&pong_touch_activity_hook,pong_cpu_policy_on_touch,__ATOMIC_RELEASE);
    }
    IOLog("Pong CPU: policy ready l3Mode=%u l3Fixed=%u poll=%s\n",
        l3Mode,l3Fixed?1u:0u,legacyPoll?"legacy-8ms":"touch-event-32ms");
    uint64_t idle[8];for(unsigned c=0;c<8;++c){idle[c]=pong_cpu_idle_mach(c);}
    uint64_t stamp=mach_absolute_time();
    unsigned boostMs=400;PE_parse_boot_argn("pong_cpu_boost_ms",&boostMs,sizeof boostMs);
    uint64_t boostTicks=0,boostUntil=0,lastTouchAt=0,boosts=0,boostedTicks=0,reportAt=0,stateSum[3]{},stateN=0,l3Sum=0,l3N=0;
    /* POWER-03 diagnostic (pong_cpu_load_log=1): per-CPU busy and per-domain clock, averaged over each 30 s report window */
    unsigned loadLog=0;PE_parse_boot_argn("pong_cpu_load_log",&loadLog,sizeof loadLog);
    uint64_t busySum[8]{},busyN=0,khzSum[3]{};nanoseconds_to_absolutetime(uint64_t(boostMs)*1000000ull,&boostTicks);
    uint32_t touches=&pong_touch_activity?pong_touch_activity:0;
    uint32_t seenTouchSeq=__atomic_load_n(&gTouchWakeSeq,__ATOMIC_ACQUIRE);
    bool l3Thermal=false;
    unsigned lastThermal=0;
    for(unsigned tick=0;;++tick) {
        if(__atomic_load_n(&gSleepFloor,__ATOMIC_ACQUIRE)) {
            IOSleep(100);
            stamp=mach_absolute_time();
            continue;
        }
        if(legacyPoll) {
            IOSleep(8);
        } else {
            const int disp=&zizhan_display_power_state?zizhan_display_power_state():1;
            const uint32_t waitMs=zizhan_cpu_policy_wait_ms(0,disp);
            const uint64_t beforeWait=mach_absolute_time();
            const bool armTouchWake=(boostMs!=0u) && (beforeWait>=boostUntil || (boostUntil-beforeWait)<=(boostTicks/2u));
            if(armTouchWake) {
                __atomic_store_n(&gTouchWaiter,1u,__ATOMIC_SEQ_CST);
                assert_wait_timeout(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gTouchWakeSeq)),
                    THREAD_UNINT,waitMs,kMillisecondScale);
                if(__atomic_load_n(&gTouchWakeSeq,__ATOMIC_SEQ_CST)!=seenTouchSeq ||
                   (&pong_touch_activity && pong_touch_activity!=touches)) {
                    clear_wait(current_thread(),THREAD_AWAKENED);
                } else {
                    thread_block(THREAD_CONTINUE_NULL);
                }
                __atomic_store_n(&gTouchWaiter,0u,__ATOMIC_RELEASE);
            } else {
                IOSleep(waitMs);
            }
        }
        seenTouchSeq=__atomic_load_n(&gTouchWakeSeq,__ATOMIC_ACQUIRE);
        if(boostMs && &pong_touch_activity && pong_touch_activity!=touches) {
            touches=pong_touch_activity;
            const uint64_t at=mach_absolute_time();
            lastTouchAt=at;
            if(at>=boostUntil) {
                ++boosts;
                lockPolicy();
                if(!__atomic_load_n(&gSleepFloor,__ATOMIC_ACQUIRE)) {
                    for(auto &d:domains) {
                        if(d.live) {
                            setTop(d);
                        }
                    }
                    if((l3Mode==2 || l3Mode==3) && !thermalLevel()) {
                        voteL3(l3.levels-1);
                    }
                    __asm__ volatile("dsb oshst":::"memory");
                }
                unlockPolicy();
            } else if(l3Mode==3 && l3.live && !thermalLevel() && l3.regs[0x90/4]!=l3.levels-1) {
                lockPolicy();
                if(!__atomic_load_n(&gSleepFloor,__ATOMIC_ACQUIRE)) {
                    voteL3(l3.levels-1);
                }
                unlockPolicy();
            }
            boostUntil=at+boostTicks;
        }
        if(legacyPoll && (tick%4)) {
            continue;
        }
        const uint64_t now=mach_absolute_time(),rawElapsed=now-stamp;
        if(!legacyPoll && ticksToNs(rawElapsed)<24000000ull) {
            continue;
        }
        const uint64_t elapsed=rawElapsed;stamp=now;
        if(!elapsed) {
            continue;
        }
        const bool boosted=now<boostUntil;
        const unsigned thermalLevelNow=thermalLevel();
        const bool thermalNow=thermalLevelNow!=0;
        if(boosted) {
            boostedTicks+=elapsed;++stateN;
            for(unsigned i=0;i<3;++i)if(domains[i].live)stateSum[i]+=stateKhz(domains[i])/1000;
        }
        if(l3.live && l3.regs[0x90/4]<l3.levels){l3Sum+=l3.khz[l3.regs[0x90/4]]/1000;++l3N;}
        if(now>=reportAt) {
            if(reportAt && boosts) {
                /* state: the clock each domain runs (0x20, which also drops while a whole cluster idles), averaged over boosted windows */
                IOLog("Pong CPU: touch boosts %llu, %llu ms boosted in 30 s (pong_cpu_boost_ms=%u), state while boosted %llu/%llu/%llu MHz, L3 vote avg %llu MHz\n",
                    boosts,ticksToNs(boostedTicks)/1000000ull,boostMs,stateN?stateSum[0]/stateN:0,stateN?stateSum[1]/stateN:0,
                    stateN?stateSum[2]/stateN:0,l3N?l3Sum/l3N:0);
            }
            if(reportAt && loadLog && busyN) {
                IOLog("Pong CPU: load 30s busy%% %llu %llu %llu %llu %llu %llu %llu %llu clock %llu/%llu/%llu MHz\n",
                    busySum[0]/busyN,busySum[1]/busyN,busySum[2]/busyN,busySum[3]/busyN,busySum[4]/busyN,busySum[5]/busyN,
                    busySum[6]/busyN,busySum[7]/busyN,khzSum[0]/busyN/1000,khzSum[1]/busyN/1000,khzSum[2]/busyN/1000);
            }
            busyN=0;for(auto &v:busySum)v=0;for(auto &v:khzSum)v=0;
            boosts=0;boostedTicks=0;stateN=0;l3Sum=0;l3N=0;for(auto &v:stateSum)v=0;
            nanoseconds_to_absolutetime(30000000000ull,&reportAt);reportAt+=now;
        }
        unsigned busy[8]{};bool valid[8]{};
        for(unsigned c=0;c<8;++c) {
            const uint64_t value=pong_cpu_idle_mach(c);
            if(value!=UINT64_MAX && idle[c]!=UINT64_MAX && value>=idle[c]) {
                const uint64_t delta=value-idle[c];
                busy[c]=delta>=elapsed?0u:unsigned(100-(delta*100/elapsed));valid[c]=true;
            }
            idle[c]=value;
        }
        if(loadLog) {
            ++busyN;for(unsigned c=0;c<8;++c)busySum[c]+=busy[c];
            for(unsigned i=0;i<3;++i)if(domains[i].live)khzSum[i]+=stateKhz(domains[i]);
        }
        unsigned maxClusterLoad=0u;
        for(auto &d:domains)if(d.live) {
            unsigned load=0;bool sampled=false;
            for(unsigned c=d.first;c<d.first+d.count;++c)if(valid[c]) {
                sampled=true;if(busy[c]>load){load=busy[c];}
            }
            if(!sampled){continue;}
            if(load>maxClusterLoad){maxClusterLoad=load;}
            const unsigned current=d.regs[0x320/4];
            if(current>=d.levels){d.live=false;continue;}
            unsigned freq=d.khz[current];if(!freq)freq=d.cap_khz;
            uint64_t requested=uint64_t(freq)*load*125/10000;
            if(load>=90)requested=uint64_t(freq)*2;
            if(boosted)requested=d.cap_khz;   /* hold the cap until the touch boost ends */
            unsigned cap=d.cap_khz;
            if(d.regs[0x30c/4]&4) {
                const unsigned hardware=(d.regs[0x20/4]&255)*19200u;
                if(hardware && hardware<cap)cap=hardware;
            }
            const unsigned thermal=thermalCapKhz(d,thermalLevelNow);
            if(thermal && thermal<cap)cap=thermal;
            if(requested>cap)requested=cap;
            unsigned selected=40,last=40;
            for(unsigned i=0;i<d.levels;++i)if(d.khz[i] && d.khz[i]<=cap) {
                last=i;if(d.khz[i]>=requested){selected=i;break;}
            }
            if(selected==40)selected=last;
            if(selected==40 || selected==current){d.down=0;continue;}
            /* A thermal cap is a ceiling, not a load estimate: apply it in
             * this tick instead of waiting out the load-policy hysteresis. */
            if(d.khz[selected]<freq && !thermal && ++d.down<4)continue;
            d.down=0;
            // Voltage and thermal ceilings remain firmware-controlled.
            // Request only real, non-boost LUT indices through perf-lock.
            lockPolicy();
            if(!__atomic_load_n(&gSleepFloor,__ATOMIC_ACQUIRE)) {
                *d.pdmem=selected;
                d.regs[0x320/4]=selected;
                __asm__ volatile("dsb oshst":::"memory");
            }
            unlockPolicy();
        }
        if(thermalLevelNow!=lastThermal) {
            lastThermal=thermalLevelNow;
            unsigned state[3]{},selected[3]{};
            for(unsigned i=0;i<3;++i)if(domains[i].live) {
                const Domain &d=domains[i];
                state[i]=stateKhz(d)/1000;
                const unsigned row=d.regs[0x320/4];
                selected[i]=row<d.levels?d.khz[row]/1000:0;
            }
            IOLog("Pong CPU: thermal level %u state %u/%u/%u MHz selected %u/%u/%u MHz\n",
                thermalLevelNow,state[0],state[1],state[2],selected[0],selected[1],selected[2]);
        }
        lockPolicy();
        if(!__atomic_load_n(&gSleepFloor,__ATOMIC_ACQUIRE)) {
            if(l3Mode==1 && l3Thermal && !thermalNow) {
                voteL3(l3.levels-1);
            }
            if(l3.live && (l3Mode==2 || l3Mode==3 || (l3Mode==1 && thermalNow))) {
                unsigned share=0;   /* per mille of its cap, fastest domain */
                for(auto &d:domains) {
                    if(d.live && d.cap_khz) {
                        const unsigned current=d.regs[0x320/4];
                        const unsigned khz=current<d.levels && d.khz[current]?d.khz[current]:d.cap_khz;
                        const unsigned s=unsigned(uint64_t(khz)*1000/d.cap_khz);
                        if(s>share) {
                            share=s;
                        }
                    }
                }
                if(l3Mode==3) {
                    const uint64_t sinceTouchMs=(lastTouchAt && now>=lastTouchAt)
                        ? (ticksToNs(now-lastTouchAt)/1000000ull)
                        : UINT64_MAX;
                    const bool dispOff=&zizhan_display_power_state && zizhan_display_power_state()==0;
                    const unsigned curL3=l3.regs[0x90/4];
                    const unsigned nextL3=zizhan_l3_adaptive_row(
                        l3.khz,l3.levels,curL3,boosted,sinceTouchMs,
                        maxClusterLoad,share,dispOff,thermalNow);
                    voteL3(nextL3);
                } else {
                    uint64_t want=l3.cap_khz;
                    if(!boosted || thermalNow) {
                        want=uint64_t(l3.cap_khz)*share/1000;
                    }
                    unsigned level=l3.levels-1;
                    for(unsigned i=0;i<l3.levels;++i) {
                        if(l3.khz[i]>=want) {
                            level=i;
                            break;
                        }
                    }
                    voteL3(level);
                }
            }
        }
        unlockPolicy();
        l3Thermal=thermalNow;
    }
}
static void start()
{
    (void)ensurePolicyLock();
    unsigned enabled=1;PE_parse_boot_argn("pong_cpu_policy",&enabled,sizeof enabled);
    if(!enabled) {
        return;
    }
    thread_t thread=THREAD_NULL;
    kern_return_t result=kernel_thread_start(worker,nullptr,&thread);
    if(result==KERN_SUCCESS) {
        thread_deallocate(thread);
    } else {
        IOLog("Pong CPU: optional EPSS worker unavailable %d\n",result);
    }
}
}
extern "C" unsigned pong_thermal_domain_count(void)
{
    return __atomic_load_n(&PongCpuPolicy::gLiveDomains,__ATOMIC_ACQUIRE);
}
extern "C" void pong_cpu_policy_on_touch(void)
{
    __atomic_add_fetch(&PongCpuPolicy::gTouchWakeSeq,1u,__ATOMIC_SEQ_CST);
    if(__atomic_load_n(&PongCpuPolicy::gTouchWaiter,__ATOMIC_SEQ_CST)!=0u) {
        thread_wakeup(reinterpret_cast<event_t>(const_cast<uint32_t *>(&PongCpuPolicy::gTouchWakeSeq)));
    }
}
extern "C" void pong_cpu_policy_enter_sleep_floor_irqoff(void)
{
    using namespace PongCpuPolicy;
    /* Called from IOCPUSleepKernel boardPrepare() on CPU 0 with secondary CPUs offline
     * and interrupts masked, after IOPMrootDomain disk_sync_callout finishes. Lockless MMIO only. */
    if(!__atomic_load_n(&gSleepFloor,__ATOMIC_ACQUIRE)) {
        __atomic_store_n(&gSleepFloor,1u,__ATOMIC_RELEASE);
        for(auto &d:domains) {
            if(__atomic_load_n(&d.live,__ATOMIC_ACQUIRE)) {
                const unsigned cur=d.regs[0x320/4];
                d.sleep_row=cur<d.levels?cur:0u;
                setFloor(d);
            }
        }
        if(__atomic_load_n(&l3.live,__ATOMIC_ACQUIRE)) {
            const unsigned cur=l3.regs[0x90/4];
            l3.sleep_row=cur<l3.levels?cur:0u;
            voteL3(0u);
        }
        __asm__ volatile("dsb oshst":::"memory");
    }
}
extern "C" void pong_cpu_policy_set_sleep(int asleep)
{
    using namespace PongCpuPolicy;
    lockPolicy();
    if(asleep) {
        if(!__atomic_load_n(&gSleepFloor,__ATOMIC_ACQUIRE)) {
            __atomic_store_n(&gSleepFloor,1u,__ATOMIC_RELEASE);
            for(auto &d:domains) {
                if(__atomic_load_n(&d.live,__ATOMIC_ACQUIRE)) {
                    const unsigned cur=d.regs[0x320/4];
                    d.sleep_row=cur<d.levels?cur:0u;
                    setFloor(d);
                }
            }
            if(__atomic_load_n(&l3.live,__ATOMIC_ACQUIRE)) {
                const unsigned cur=l3.regs[0x90/4];
                l3.sleep_row=cur<l3.levels?cur:0u;
                voteL3(0u);
            }
            __asm__ volatile("dsb oshst":::"memory");
        }
    } else {
        if(__atomic_load_n(&gSleepFloor,__ATOMIC_ACQUIRE)) {
            const unsigned thermNow=thermalLevel();
            unsigned share=0u;
            for(auto &d:domains) {
                if(__atomic_load_n(&d.live,__ATOMIC_ACQUIRE)) {
                    const unsigned thermal=thermalCapKhz(d,thermNow);
                    unsigned maxRow=0u;
                    for(unsigned i=0;i<d.levels;++i) {
                        if(d.khz[i]) {
                            maxRow=i;
                            break;
                        }
                    }
                    for(unsigned i=0;i<d.levels;++i) {
                        if(d.khz[i] && d.khz[i]<=d.cap_khz && (!thermal || d.khz[i]<=thermal)) {
                            maxRow=i;
                        }
                    }
                    const unsigned target=(d.sleep_row<maxRow && d.khz[d.sleep_row])?d.sleep_row:maxRow;
                    if(target<d.levels && d.regs[0x320/4]!=target) {
                        *d.pdmem=target;
                        d.regs[0x320/4]=target;
                    }
                    d.down=0;
                    if(d.cap_khz) {
                        const unsigned khz=(target<d.levels && d.khz[target])?d.khz[target]:d.cap_khz;
                        const unsigned s=unsigned(uint64_t(khz)*1000u/d.cap_khz);
                        if(s>share) {
                            share=s;
                        }
                    }
                }
            }
            if(__atomic_load_n(&l3.live,__ATOMIC_ACQUIRE) && l3.levels>0) {
                unsigned wantRow=(gL3Mode==1 && !thermNow)
                    ? (l3.levels-1u)
                    : (l3.sleep_row<l3.levels ? l3.sleep_row : (l3.levels-1u));
                if(thermNow) {
                    const uint64_t want=uint64_t(l3.cap_khz)*share/1000u;
                    unsigned maxL3Row=l3.levels-1u;
                    for(unsigned i=0;i<l3.levels;++i) {
                        if(l3.khz[i]>=want) {
                            maxL3Row=i;
                            break;
                        }
                    }
                    wantRow=wantRow<maxL3Row?wantRow:maxL3Row;
                }
                voteL3(wantRow);
            }
            __asm__ volatile("dsb oshst":::"memory");
            __atomic_store_n(&gSleepFloor,0u,__ATOMIC_RELEASE);
        }
    }
    unlockPolicy();
}
#endif /* !ZIZHAN_CPU_POLICY_HOST_TEST */
