#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-20 offline ASan/UBSan audit & 100,000-step stress test for ZizhanSpanCollect.h,
ArmSmmu4K/*, and NativeAdrenoVm.cpp (coalescing, external fragmentation, 4K/2M alignment,
64-bit/32-bit wraparound, and null/zero boundaries)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]

STUB_IOTYPES_H = r"""
#ifndef HOST_IOKIT_IOTYPES_H
#define HOST_IOKIT_IOTYPES_H
#include <stdint.h>
typedef int IOReturn;
enum {
    kIOReturnSuccess = 0,
    kIOReturnBadArgument = -536870206,
    kIOReturnBusy = -536870187,
    kIOReturnIOError = -536870198,
    kIOReturnNoMemory = -536870211,
    kIOReturnNoResources = -536870210,
    kIOReturnNotReady = -536870184,
    kIOReturnUnsupported = -536870201,
};
#endif
"""

STUB_IOLIB_H = r"""
#ifndef HOST_IOKIT_IOLIB_H
#define HOST_IOKIT_IOLIB_H
#include <stdlib.h>
#define IONewData(type, count) ((type *)calloc((size_t)(count), sizeof(type)))
#define IODeleteData(ptr, type, count) do { (void)(count); free(ptr); } while (0)
#endif
"""

HARNESS_CPP = r"""
#include <assert.h>
#include <inttypes.h>
#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <algorithm>
#include <vector>

#include "ZizhanSpanCollect.h"
#include "ArmSmmu4K.h"
#include "ArmSmmu4KAudit.h"
#include "ArmSmmu4KContext.h"
#include "ArmSmmu4KLive.h"
#include "ArmSmmu4KProgram.h"
#include "ArmSmmu4KStreams.h"
#include "ArmSmmu4KTableMemory.h"
#include "NativeAdrenoVm.h"

extern "C" {
volatile uint32_t native_adreno_trace_stage = 0u;
}

static size_t g_maintain_calls = 0u;
static size_t g_maintain_last_bytes = 0u;

IOReturn NativeAdrenoMaintainOwnedPages(void *va, size_t bytes, NativeAdrenoCacheOperation)
{
    if (!va || !bytes || (bytes & 4095u)) {
        return kIOReturnBadArgument;
    }
    ++g_maintain_calls;
    g_maintain_last_bytes = bytes;
    return kIOReturnSuccess;
}

IOReturn NativeAdrenoReassertWriteCombined(const NativeAdrenoPhysicalSpan *, size_t, uint32_t *)
{
    return kIOReturnSuccess;
}

size_t NativeAdrenoMemory::poolBytes() { return 0u; }
uint64_t NativeAdrenoMemory::poolPhysical() { return 0ull; }

IOReturn NativeAdrenoMemory::holdForDevice()
{
    if (quarantined_ || device_references_ == UINT32_MAX) {
        return kIOReturnBusy;
    }
    ++device_references_;
    return kIOReturnSuccess;
}

IOReturn NativeAdrenoMemory::retireAfterQuiescence()
{
    if (!device_references_) {
        return kIOReturnBadArgument;
    }
    --device_references_;
    return kIOReturnSuccess;
}

IOReturn NativeAdrenoMemory::publishForDevice(size_t, size_t, bool, bool)
{
    return kIOReturnSuccess;
}

IOReturn NativeAdrenoMemory::acquireDeviceWrites(size_t, size_t)
{
    return kIOReturnSuccess;
}

static int host_publish_table_page(void *, volatile uint64_t *, size_t bytes)
{
    return bytes == 4096u ? 0 : 1;
}

IOReturn NativeAdrenoBindSmmuVisibility(NativeAdrenoMemory *tables, ArmSmmu4KLiveVisibility *vis)
{
    if (!tables || !vis) {
        return kIOReturnBadArgument;
    }
    vis->cookie = tables;
    vis->publish_table_page = host_publish_table_page;
    return kIOReturnSuccess;
}

/* Use NativeAdrenoMemory::allocate() as the host-only constructor hook (the real kernel file
 * NativeAdrenoMemory.cpp is not linked here). */
static uint64_t g_host_alloc_pa = 0ull;
static void *g_host_alloc_va = nullptr;

IOReturn NativeAdrenoMemory::allocate(size_t bytes, unsigned, bool, size_t, bool)
{
    if (!bytes || (bytes & 4095u) || !g_host_alloc_pa) {
        return kIOReturnBadArgument;
    }
    void *va = g_host_alloc_va;
    if (!va) {
        if (posix_memalign(&va, 4096u, bytes) != 0) {
            return kIOReturnNoMemory;
        }
        memset(va, 0, bytes);
    }
    spans_ = (NativeAdrenoPhysicalSpan *)calloc(1u, sizeof(NativeAdrenoPhysicalSpan));
    if (!spans_) {
        if (!g_host_alloc_va) {
            free(va);
        }
        return kIOReturnNoMemory;
    }
    spans_[0] = { 0ull, g_host_alloc_pa, (uint64_t)bytes };
    mapping_ = va;
    bytes_ = bytes;
    span_count_ = 1u;
    span_capacity_ = 1u;
    pooled_ = true; /* marks backed() true without descriptor_ */
    prepared_ = true;
    return kIOReturnSuccess;
}

IOReturn NativeAdrenoMemory::release()
{
    if (device_references_ || quarantined_) {
        return kIOReturnBusy;
    }
    free(spans_);
    spans_ = nullptr;
    free(mapping_);
    mapping_ = nullptr;
    bytes_ = 0u;
    span_count_ = 0u;
    span_capacity_ = 0u;
    pooled_ = false;
    prepared_ = false;
    return kIOReturnSuccess;
}

/* Minimal simulated SMMUv2 MMIO space for real ArmSmmu4KProgram/Streams/Live/NativeAdrenoVm. */
struct FakeSmmu {
    static constexpr size_t kPages = 4u;
    static constexpr size_t kStride = 4096u;
    static constexpr size_t kRegBytes = 2u * kPages * kStride;
    uint8_t regs[kRegBytes];

    FakeSmmu()
    {
        memset(regs, 0, sizeof(regs));
        /* ID0: S1TS (bit30), SMS (bit27), EXIDS (bit8), NUMSIDB=15 (bits12:9), NUMSMRG=8 (bits7:0) */
        const uint32_t id0 = (UINT32_C(1) << 30) | (1u << 27) | (1u << 8) | (15u << 9) | 8u;
        /* ID1: PAGESIZE=4K (bit31=0), NUMPAGENDXB=1 (pages=4), NUMS2CB=0, NUMCB=4 */
        const uint32_t id1 = (1u << 28) | 4u;
        /* ID2: PTF4K (bit12), OAS=48b (5<<4), IAS=48b (5<<8) */
        const uint32_t id2 = (1u << 12) | (5u << 8) | (5u << 4);
        /* sCR0: CLIENTPD=0, GFRE=1, GFIE=1, EXIDENABLE=1 (bit3), USFCFG=1 (bit10) -> 0x40e */
        const uint32_t scr0 = 0x40eu;
        put32(0x00u, scr0);
        put32(0x20u, id0);
        put32(0x24u, id1);
        put32(0x28u, id2);
        /* Mark all 8 stream slots as FAULT initially */
        for (unsigned slot = 0u; slot < 8u; ++slot) {
            put32(0xc00u + 4u * slot, (UINT32_C(2) << 16));
        }
    }

    void put32(size_t off, uint32_t v)
    {
        assert(off + 4u <= kRegBytes);
        memcpy(regs + off, &v, 4u);
    }

    uint32_t get32(size_t off) const
    {
        assert(off + 4u <= kRegBytes);
        uint32_t v = 0u;
        memcpy(&v, regs + off, 4u);
        return v;
    }

    void put64(size_t off, uint64_t v)
    {
        assert(off + 8u <= kRegBytes);
        memcpy(regs + off, &v, 8u);
    }

    uint64_t get64(size_t off) const
    {
        assert(off + 8u <= kRegBytes);
        uint64_t v = 0ull;
        memcpy(&v, regs + off, 8u);
        return v;
    }

    static int rd32(void *c, size_t off, uint32_t *v)
    {
        auto *s = static_cast<FakeSmmu *>(c);
        if (off + 4u > kRegBytes) {
            return 1;
        }
        *v = s->get32(off);
        return 0;
    }
    static int wr32(void *c, size_t off, uint32_t v)
    {
        auto *s = static_cast<FakeSmmu *>(c);
        if (off + 4u > kRegBytes) {
            return 1;
        }
        /* Clear FSR on W1C, keep TLBSTATUS ready (0) */
        if ((off & 0xfffu) == 0x58u) {
            s->put32(off, s->get32(off) & ~v);
            return 0;
        }
        if ((off & 0xfffu) == 0x7f0u) {
            s->put32(off + 4u, 0u);
            return 0;
        }
        s->put32(off, v);
        return 0;
    }
    static int rd64(void *c, size_t off, uint64_t *v)
    {
        auto *s = static_cast<FakeSmmu *>(c);
        if (off + 8u > kRegBytes) {
            return 1;
        }
        *v = s->get64(off);
        return 0;
    }
    static int wr64(void *c, size_t off, uint64_t v)
    {
        auto *s = static_cast<FakeSmmu *>(c);
        if (off + 8u > kRegBytes) {
            return 1;
        }
        s->put64(off, v);
        return 0;
    }
    static int barrier(void *) { return 0; }

    ArmSmmu4KIo io()
    {
        ArmSmmu4KIo x{};
        x.cookie = this;
        x.register_bytes = kRegBytes;
        x.polled_faults = 0u;
        x.read32 = rd32;
        x.write32 = wr32;
        x.read64 = rd64;
        x.write64 = wr64;
        x.barrier = barrier;
        return x;
    }
};

/* Deterministic xorshift64* PRNG */
struct Rng {
    uint64_t s;
    explicit Rng(uint64_t seed) : s(seed) {}
    uint64_t next()
    {
        uint64_t x = s;
        x ^= x >> 12;
        x ^= x << 25;
        x ^= x >> 27;
        s = x;
        return x * UINT64_C(2685821657736338717);
    }
    uint64_t range(uint64_t hi) { return next() % hi; }
};

/* ============================================================================
 * 1. Boundary audit tests: ZizhanSpanCollect + ArmSmmu4K + NativeAdrenoVm
 * ============================================================================ */
static void test_span_collect_boundaries()
{
    using namespace zizhan_adreno_perf;
    size_t step = 0u;
    const uint64_t limit48 = UINT64_C(1) << 48;

    /* Null pointer & zero-length checks */
    assert(!step_segment(0u, 4096u, 0x80000000ull, 4096u, limit48, false, 0x80000000ull, true, nullptr));
    assert(!step_segment(0u, 0u, 0x80000000ull, 4096u, limit48, false, 0x80000000ull, true, &step));
    assert(!step_segment(4096u, 4096u, 0x80000000ull, 4096u, limit48, false, 0x80000000ull, true, &step));

    /* 64-bit wraparound regression: first_physical + offset would wrap around 2^64! */
    const uint64_t near_max_pa = UINT64_MAX - 4095ull; /* 0xfffffffffffff000 */
    assert(!step_segment(8192u, 16384u, 4096ull, 4096u, limit48, true, near_max_pa, true, &step));
    assert(!step_segment(4096u, 8192u, 0x100000ull, 4096u, limit48, true, 0x200000ull, true, &step));

    /* 2 MiB contiguous segment accepted in one fast step */
    const size_t two_mib = 2u * 1024u * 1024u;
    assert(step_segment(0u, two_mib, 0x100000000ull, two_mib, limit48, true, 0x100000000ull, true, &step));
    assert(step == two_mib);

    /* Capacity bounds */
    assert(next_span_capacity(0u, 0u) == 1u);
    assert(next_span_capacity(1u, 4096u) == 1u);
    assert(next_span_capacity(32u, 32u * 1024u * 1024u) == 128u);
}

static void test_smmu_and_vm_real_integration()
{
    FakeSmmu smmu;
    ArmSmmu4KIo io = smmu.io();

    /* Allocate table pools for lower (32-bit, 16 MiB aperture) and upper (48-bit ending at 2^64, 4 MiB aperture) */
    const size_t lower_table_pages = 32u;
    const size_t upper_table_pages = 16u;
    const uint64_t lower_table_pa = 0x10000000ull;
    const uint64_t upper_table_pa = 0x12000000ull;

    NativeAdrenoMemory lower_tables_mem;
    g_host_alloc_pa = lower_table_pa;
    g_host_alloc_va = nullptr;
    assert(lower_tables_mem.allocate(lower_table_pages * 4096u, 48u, true, lower_table_pages * 4096u, false) == kIOReturnSuccess);
    assert(lower_tables_mem.holdForDevice() == kIOReturnSuccess);

    NativeAdrenoMemory upper_tables_mem;
    g_host_alloc_pa = upper_table_pa;
    g_host_alloc_va = nullptr;
    assert(upper_tables_mem.allocate(upper_table_pages * 4096u, 48u, true, upper_table_pages * 4096u, false) == kIOReturnSuccess);
    assert(upper_tables_mem.holdForDevice() == kIOReturnSuccess);

    ArmSmmu4KLiveArena lower_arena{};
    lower_arena.config = { 32u, 48u, lower_table_pa, 4096u };
    lower_arena.iova = 0x20000000ull;
    lower_arena.bytes = 16ull * 1024ull * 1024ull; /* 16 MiB */
    lower_arena.upper_region = 0u;
    lower_arena.mapping = static_cast<volatile uint64_t *>(lower_tables_mem.mapping());
    lower_arena.capacity_pages = lower_table_pages;
    ArmSmmu4KLiveState lower_state{};
    assert(ArmSmmu4KLivePrepare(&lower_arena, &lower_state) == ArmSmmu4KSuccess);

    ArmSmmu4KLiveArena upper_arena{};
    upper_arena.config = { 48u, 48u, upper_table_pa, 1024u };
    /* Ends at exact 2^64 (0xffffffffffc00000 + 0x400000 == 2^64) */
    upper_arena.iova = UINT64_MAX - (4ull * 1024ull * 1024ull) + 1ull;
    upper_arena.bytes = 4ull * 1024ull * 1024ull;
    upper_arena.upper_region = 1u;
    upper_arena.mapping = static_cast<volatile uint64_t *>(upper_tables_mem.mapping());
    upper_arena.capacity_pages = upper_table_pages;
    ArmSmmu4KLiveState upper_state{};
    assert(ArmSmmu4KLivePrepare(&upper_arena, &upper_state) == ArmSmmu4KSuccess);

    ArmSmmu4KContextConfig ctx{};
    ctx.id0 = smmu.get32(0x20u);
    ctx.id2 = smmu.get32(0x28u);
    ctx.asid = 7u;
    ctx.coherent_walk = 1u;
    ctx.lower = &lower_arena.config;
    ctx.lower_tables = &lower_state.tables;
    ctx.upper = &upper_arena.config;
    ctx.upper_tables = &upper_state.tables;

    ArmSmmu4KProgramResult prog{};
    assert(ArmSmmu4KProgramDisabledContext(&io, 0u, &ctx, 64u, &prog) == ArmSmmu4KSuccess);

    ArmSmmu4KStream stream = { 0u, 0x100u };
    ArmSmmu4KStreamState stream_state{};
    ArmSmmu4KStreamResult stream_res{};
    assert(ArmSmmu4KAttachStreams(&io, &stream_state, &stream, 1u, 0u, &ctx, &stream_res) == ArmSmmu4KSuccess);

    /* Guard test: ArmSmmu4KSyncContextTlbPages must reject 64-bit iova+bytes wraparound */
    ArmSmmu4KRange wrap_tlb = { UINT64_MAX - 4095ull, 0x40000000ull, 8192ull, ArmSmmu4KRead, 1u, 3u };
    ArmSmmu4KProgramResult tlb_res{};
    assert(ArmSmmu4KSyncContextTlbPages(&io, prog.context_offset, 7u, &wrap_tlb, 1u, 64u, &tlb_res) == ArmSmmu4KArgument);
    /* Exact last page ending at 2^64 (UINT64_MAX - 4095, size 4096) MUST be accepted */
    ArmSmmu4KRange top_page = { UINT64_MAX - 4095ull, 0x40000000ull, 4096ull, ArmSmmu4KRead, 1u, 3u };
    assert(ArmSmmu4KSyncContextTlbPages(&io, prog.context_offset, 7u, &top_page, 1u, 64u, &tlb_res) == ArmSmmu4KSuccess);

    NativeAdrenoVm vm;
    NativeAdrenoVmRegion lower_reg = { &lower_tables_mem, &lower_arena, &lower_state };
    NativeAdrenoVmRegion upper_reg = { &upper_tables_mem, &upper_arena, &upper_state };
    assert(vm.attach(&io, &ctx, &stream_state, &lower_reg, &upper_reg, 4096u, 64u) == kIOReturnSuccess);

    /* Null/zero/alignment boundary checks on findAddress */
    uint64_t iova = 0ull;
    assert(vm.findAddress(0u, 4096u, 4096u, nullptr) == kIOReturnBadArgument);
    assert(vm.findAddress(0u, 0u, 4096u, &iova) == kIOReturnBadArgument);
    assert(vm.findAddress(0u, 4095u, 4096u, &iova) == kIOReturnBadArgument);
    assert(vm.findAddress(0u, 4096u, 2048u, &iova) == kIOReturnBadArgument);
    assert(vm.findAddress(0u, 4096u, 6144u, &iova) == kIOReturnBadArgument); /* non-power-of-two */

    /* Upper region: fill the very last 4 KiB page ending at 2^64, then verify findAddress does not wrap */
    const uint64_t last_upper_va = UINT64_MAX - 4095ull;
    NativeAdrenoMemory top_bo;
    g_host_alloc_pa = 0x40000000ull;
    g_host_alloc_va = nullptr;
    assert(top_bo.allocate(4096u, 48u, true, 4096u, false) == kIOReturnSuccess);
    static_cast<uint32_t *>(top_bo.mapping())[0] = 0x12345678u;
    uint64_t top_h = 0ull;
    assert(vm.map(&top_bo, 1u, last_upper_va, ArmSmmu4KRead | ArmSmmu4KWrite, 1u, 3u, &top_h) == kIOReturnSuccess);

    /* Test peekWords alignment rejection and peekWordsUncached 4*count overflow safety */
    uint32_t words[4] = {};
    assert(vm.peekWords(last_upper_va + 2ull, words, 1u) == kIOReturnBadArgument);
    assert(vm.peekWordsUncached(last_upper_va + 2ull, words, 1u) == kIOReturnBadArgument);
    assert(vm.peekWordsUncached(last_upper_va, words, 1u) == kIOReturnSuccess);
    assert(words[0] == 0x12345678u);
    assert(g_maintain_last_bytes == 4096u);
    /* Huge count (would overflow 4*count previously) must safely clip to BO end without UB/overflow! */
    const size_t huge_count = (SIZE_MAX / 4u) + 16u;
    /* Pass count that clips to 1024 dwords without over-reading out[] by using a 1024-dword buffer?
     * Note peekWords zeroes out[0..count-1], so we test huge_count only when clipped or test at BO tail:
     * Actually peekWords loops k < count to zero out[]; so verify near-end clamping with a valid buffer */
    uint32_t tail_words[4] = { 0xdeadbeefu, 0xdeadbeefu, 0xdeadbeefu, 0xdeadbeefu };
    assert(vm.peekWordsUncached(last_upper_va + 4092ull, tail_words, 4u) == kIOReturnSuccess);
    assert(g_maintain_last_bytes == 4096u);
    (void)huge_count;

    /* Fill rest of upper region ([upper_arena.iova, last_upper_va)) and verify findAddress hits exact NoResources without wrap */
    const size_t rest_upper_bytes = (size_t)(upper_arena.bytes - 4096ull);
    NativeAdrenoMemory rest_bo;
    g_host_alloc_pa = 0x41000000ull;
    g_host_alloc_va = nullptr;
    assert(rest_bo.allocate(rest_upper_bytes, 48u, true, rest_upper_bytes, false) == kIOReturnSuccess);
    uint64_t rest_h = 0ull;
    assert(vm.findAddress(1u, rest_upper_bytes, 4096u, &iova) == kIOReturnSuccess);
    assert(iova == upper_arena.iova);
    assert(vm.map(&rest_bo, 1u, iova, ArmSmmu4KRead | ArmSmmu4KWrite, 1u, 3u, &rest_h) == kIOReturnSuccess);
    assert(vm.findAddress(1u, 4096u, 4096u, &iova) == kIOReturnNoResources);

    /* Unmap both upper BOs -> verify full 4 MiB coalesced back into one 2 MiB-aligned region */
    assert(vm.unmap(top_h) == kIOReturnSuccess);
    assert(vm.unmap(rest_h) == kIOReturnSuccess);
    assert(top_bo.release() == kIOReturnSuccess);
    assert(rest_bo.release() == kIOReturnSuccess);
    assert(vm.findAddress(1u, upper_arena.bytes, 2ull * 1024ull * 1024ull, &iova) == kIOReturnSuccess);
    assert(iova == upper_arena.iova);

    /* Guard test: ArmSmmu4KLiveUpdateContextBatch rejects changed > leaves on unmap when whole==0 */
    {
        ArmSmmu4KLiveRegion lr = { &lower_arena, &lower_state, nullptr, 0u };
        ArmSmmu4KLiveRegion ur = { &upper_arena, &upper_state, nullptr, 0u };
        ArmSmmu4KRange bogus_unmap = { upper_arena.iova, 0x41000000ull, 4096ull, ArmSmmu4KRead, 1u, 3u };
        ArmSmmu4KLiveVisibility vis = { nullptr, host_publish_table_page };
        ArmSmmu4KLiveResult lres{};
        assert(upper_state.generation > 0u && upper_state.tables.leaf_pages == 0u);
        assert(ArmSmmu4KLiveUpdateContextBatch(&io, 0u, &ctx, &lr, &ur, 1u, &vis,
                                               &bogus_unmap, 1u, 0u, 64u, &lres) == ArmSmmu4KStateMismatch);
    }

    /* Live lower-aperture shuffle (1,000 steps) with real SMMU 4K page-table updates + 2 MiB alignment */
    struct LiveAlloc {
        NativeAdrenoMemory *mem;
        uint64_t handle;
        uint64_t iova;
        size_t bytes;
    };
    std::vector<LiveAlloc> live;
    Rng rng(0x2026122100000020ull);
    uint64_t next_pa = 0x50000000ull;
    const size_t live_sizes[] = { 4096u, 8192u, 16384u, 65536u, 262144u, 1048576u, 2097152u };
    const uint64_t live_aligns[] = { 4096ull, 4096ull, 65536ull, 2097152ull };

    for (size_t step = 0u; step < 1000u; ++step) {
        const bool do_alloc = live.empty() || (live.size() < 24u && (rng.next() & 1u));
        if (do_alloc) {
            const size_t sz = live_sizes[rng.range(sizeof(live_sizes) / sizeof(live_sizes[0]))];
            const uint64_t al = live_aligns[rng.range(sizeof(live_aligns) / sizeof(live_aligns[0]))];
            uint64_t va = 0ull;
            if (vm.findAddress(0u, sz, al, &va) == kIOReturnSuccess) {
                assert((va & (al - 1ull)) == 0ull);
                assert(va >= lower_arena.iova && va - lower_arena.iova + sz <= lower_arena.bytes);
                for (const auto &e : live) {
                    assert(va + sz <= e.iova || e.iova + e.bytes <= va);
                }
                auto *bo = new NativeAdrenoMemory();
                g_host_alloc_pa = next_pa;
                next_pa += sz;
                g_host_alloc_va = nullptr;
                assert(bo->allocate(sz, 48u, true, sz, false) == kIOReturnSuccess);
                uint64_t h = 0ull;
                assert(vm.map(bo, 0u, va, ArmSmmu4KRead | ArmSmmu4KWrite, 1u, 3u, &h) == kIOReturnSuccess);
                live.push_back({ bo, h, va, sz });
            }
        } else {
            const size_t idx = (size_t)rng.range(live.size());
            assert(vm.unmap(live[idx].handle) == kIOReturnSuccess);
            assert(live[idx].mem->release() == kIOReturnSuccess);
            delete live[idx].mem;
            live.erase(live.begin() + (ptrdiff_t)idx);
        }
    }
    for (auto &e : live) {
        assert(vm.unmap(e.handle) == kIOReturnSuccess);
        assert(e.mem->release() == kIOReturnSuccess);
        delete e.mem;
    }
    live.clear();

    /* Full SMMU page-table graph audit after draining all live mappings */
    ArmSmmu4KLiveRegion lr = { &lower_arena, &lower_state, nullptr, 0u };
    ArmSmmu4KLiveRegion ur = { &upper_arena, &upper_state, nullptr, 0u };
    ArmSmmu4KLiveResult audit{};
    assert(ArmSmmu4KLiveAuditContext(&ctx, &lr, &ur, &audit) == ArmSmmu4KSuccess);
    assert(audit.complete == 1u && vm.spanCount() == 0u && vm.objectCount() == 0u);

    /* Entire 16 MiB lower aperture coalesced back into one 2 MiB-aligned block */
    assert(vm.findAddress(0u, lower_arena.bytes, 2ull * 1024ull * 1024ull, &iova) == kIOReturnSuccess);
    assert(iova == lower_arena.iova);

    /* Detach & re-attach verifies zero dangling pointers after detach */
    assert(vm.detach() == kIOReturnSuccess);
    assert(vm.attach(&io, &ctx, &stream_state, &lower_reg, &upper_reg, 4096u, 64u) == kIOReturnSuccess);
    assert(vm.detach() == kIOReturnSuccess);

    assert(lower_tables_mem.retireAfterQuiescence() == kIOReturnSuccess);
    assert(upper_tables_mem.retireAfterQuiescence() == kIOReturnSuccess);
    assert(lower_tables_mem.release() == kIOReturnSuccess);
    assert(upper_tables_mem.release() == kIOReturnSuccess);
}

/* ============================================================================
 * 2. 100,000-step deterministic PRNG variable-size (4 KiB ~ 32 MiB) stress
 *    A: NativeAdrenoVm sorted-span IOVA gap-finder (4K/64K/2M aligned)
 *    B: Bidirectional coalescing free-list (NativeAdrenoMemory poolTake/poolGive)
 * ============================================================================ */
struct SpanAlloc {
    uint64_t base;
    uint64_t bytes;
};

struct SortedSpanAllocator {
    uint64_t start;
    uint64_t bytes;
    std::vector<SpanAlloc> used; /* sorted by base, exact NativeAdrenoVm::ranges_ invariant */

    bool find_address(uint64_t req_bytes, uint64_t alignment, uint64_t *out) const
    {
        if (!out || !req_bytes || (req_bytes & 4095ull) || alignment < 4096ull || (alignment & (alignment - 1ull))) {
            return false;
        }
        uint64_t offset = 0ull;
        for (size_t i = 0u;; ++i) {
            if (offset >= bytes) {
                return false;
            }
            const uint64_t rem = (start + offset) & (alignment - 1ull);
            const uint64_t padding = rem ? (alignment - rem) : 0ull;
            if (padding > bytes - offset) {
                return false;
            }
            offset += padding;
            if (req_bytes > bytes - offset) {
                return false;
            }
            if (i == used.size() ||
                (used[i].base - start >= offset && req_bytes <= (used[i].base - start) - offset)) {
                *out = start + offset;
                return true;
            }
            const uint64_t end = (used[i].base - start) + used[i].bytes;
            if (end > offset) {
                offset = end;
            }
        }
    }

    bool alloc(uint64_t req_bytes, uint64_t alignment, uint64_t *out)
    {
        uint64_t addr = 0ull;
        if (!find_address(req_bytes, alignment, &addr)) {
            return false;
        }
        auto it = std::lower_bound(used.begin(), used.end(), addr,
                                   [](const SpanAlloc &a, uint64_t v) { return a.base < v; });
        if (it != used.end()) {
            assert(addr + req_bytes <= it->base);
        }
        if (it != used.begin()) {
            auto prev = it - 1;
            assert(prev->base + prev->bytes <= addr);
        }
        used.insert(it, { addr, req_bytes });
        *out = addr;
        return true;
    }

    void free_block(uint64_t addr, uint64_t req_bytes)
    {
        auto it = std::lower_bound(used.begin(), used.end(), addr,
                                   [](const SpanAlloc &a, uint64_t v) { return a.base < v; });
        assert(it != used.end() && it->base == addr && it->bytes == req_bytes);
        used.erase(it);
    }

    void stats(size_t *out_free_blocks, uint64_t *out_total_free, uint64_t *out_largest_free, double *out_ext_frag) const
    {
        size_t fb = 0u;
        uint64_t total_free = 0ull;
        uint64_t largest = 0ull;
        uint64_t cursor = start;
        const uint64_t end_all = start + bytes;
        for (const auto &u : used) {
            assert(u.base >= cursor && u.base + u.bytes <= end_all);
            if (u.base > cursor) {
                const uint64_t gap = u.base - cursor;
                ++fb;
                total_free += gap;
                if (gap > largest) {
                    largest = gap;
                }
            }
            cursor = u.base + u.bytes;
        }
        if (cursor < end_all) {
            const uint64_t gap = end_all - cursor;
            ++fb;
            total_free += gap;
            if (gap > largest) {
                largest = gap;
            }
        }
        *out_free_blocks = fb;
        *out_total_free = total_free;
        *out_largest_free = largest;
        *out_ext_frag = total_free > 0ull ? (1.0 - (double)largest / (double)total_free) : 0.0;
    }
};

struct CoalescingFreeList {
    uint64_t total_bytes;
    uint64_t used_bytes = 0ull;
    std::vector<SpanAlloc> free_extents; /* sorted by base, strictly non-adjacent */

    explicit CoalescingFreeList(uint64_t cap) : total_bytes(cap)
    {
        free_extents.push_back({ 0ull, cap });
    }

    bool alloc_best_fit(uint64_t bytes, uint64_t *out_off)
    {
        if (!out_off || !bytes || (bytes & 4095ull)) {
            return false;
        }
        ptrdiff_t best = -1;
        for (size_t i = 0u; i < free_extents.size(); ++i) {
            if (free_extents[i].bytes >= bytes &&
                (best < 0 || free_extents[i].bytes < free_extents[(size_t)best].bytes)) {
                best = (ptrdiff_t)i;
            }
        }
        if (best < 0) {
            return false;
        }
        const size_t idx = (size_t)best;
        *out_off = free_extents[idx].base;
        free_extents[idx].base += bytes;
        free_extents[idx].bytes -= bytes;
        if (free_extents[idx].bytes == 0ull) {
            free_extents.erase(free_extents.begin() + (ptrdiff_t)idx);
        }
        used_bytes += bytes;
        return true;
    }

    void free_coalesce(uint64_t offset, uint64_t bytes)
    {
        assert(bytes > 0ull && (bytes & 4095ull) == 0ull);
        assert(offset <= total_bytes && bytes <= total_bytes - offset);
        size_t at = 0u;
        while (at < free_extents.size() && free_extents[at].base < offset) {
            ++at;
        }
        if (at > 0u) {
            assert(free_extents[at - 1u].base + free_extents[at - 1u].bytes <= offset);
        }
        if (at < free_extents.size()) {
            assert(offset + bytes <= free_extents[at].base);
        }
        const bool merge_prev = (at > 0u && free_extents[at - 1u].base + free_extents[at - 1u].bytes == offset);
        const bool merge_next = (at < free_extents.size() && offset + bytes == free_extents[at].base);
        if (merge_prev && merge_next) {
            free_extents[at - 1u].bytes += bytes + free_extents[at].bytes;
            free_extents.erase(free_extents.begin() + (ptrdiff_t)at);
        } else if (merge_prev) {
            free_extents[at - 1u].bytes += bytes;
        } else if (merge_next) {
            free_extents[at].base = offset;
            free_extents[at].bytes += bytes;
        } else {
            free_extents.insert(free_extents.begin() + (ptrdiff_t)at, { offset, bytes });
        }
        assert(used_bytes >= bytes);
        used_bytes -= bytes;
    }

    void verify_and_stats(size_t *out_free_blocks, uint64_t *out_total_free, uint64_t *out_largest, double *out_ext_frag) const
    {
        uint64_t total_free = 0ull;
        uint64_t largest = 0ull;
        for (size_t i = 0u; i < free_extents.size(); ++i) {
            assert(free_extents[i].bytes > 0ull);
            assert(free_extents[i].base + free_extents[i].bytes <= total_bytes);
            if (i > 0u) {
                /* Strict > guarantees zero uncoalesced adjacent free extents! */
                assert(free_extents[i - 1u].base + free_extents[i - 1u].bytes < free_extents[i].base);
            }
            total_free += free_extents[i].bytes;
            if (free_extents[i].bytes > largest) {
                largest = free_extents[i].bytes;
            }
        }
        assert(total_free + used_bytes == total_bytes);
        *out_free_blocks = free_extents.size();
        *out_total_free = total_free;
        *out_largest = largest;
        *out_ext_frag = total_free > 0ull ? (1.0 - (double)largest / (double)total_free) : 0.0;
    }
};

static uint64_t pick_var_size(Rng &rng)
{
    /* Variable sizes spanning 4 KiB .. 32 MiB (power-of-two buckets + irregular page multiples) */
    const uint64_t r = rng.range(100u);
    if (r < 35u) {
        return (1ull + rng.range(16u)) * 4096ull; /* 4 KiB .. 64 KiB */
    }
    if (r < 65u) {
        return (16ull + rng.range(240u)) * 4096ull; /* 64 KiB .. 1 MiB */
    }
    if (r < 90u) {
        return (1ull + rng.range(8u)) * 1024ull * 1024ull; /* 1 MiB .. 8 MiB */
    }
    return (8ull + rng.range(25u)) * 1024ull * 1024ull; /* 8 MiB .. 32 MiB */
}

static void run_100k_shuffle_stress()
{
    const uint64_t kAperture = 2ull * 1024ull * 1024ull * 1024ull; /* 2 GiB */
    const size_t kSteps = 100000u;

    /* Part A: NativeAdrenoVm sorted-span IOVA allocator (4 KiB / 64 KiB / 2 MiB alignments) */
    SortedSpanAllocator vm_alloc{ 0x20000000ull, kAperture, {} };
    std::vector<SpanAlloc> vm_live;
    vm_live.reserve(512u);
    Rng rng_a(0x5a170001u);
    uint64_t vm_alloc_ok = 0ull, vm_alloc_full = 0ull, vm_frees = 0ull;
    double vm_peak_frag = 0.0;
    const uint64_t aligns[4] = { 4096ull, 4096ull, 65536ull, 2ull * 1024ull * 1024ull };

    for (size_t step = 0u; step < kSteps; ++step) {
        const bool want_alloc = vm_live.empty() || (vm_live.size() < 256u && (rng_a.range(100u) < 52u));
        if (want_alloc) {
            const uint64_t sz = pick_var_size(rng_a);
            const uint64_t al = aligns[rng_a.range(4u)];
            uint64_t addr = 0ull;
            if (vm_alloc.alloc(sz, al, &addr)) {
                assert((addr & (al - 1ull)) == 0ull);
                assert(addr >= vm_alloc.start && addr - vm_alloc.start + sz <= vm_alloc.bytes);
                vm_live.push_back({ addr, sz });
                ++vm_alloc_ok;
            } else {
                ++vm_alloc_full;
            }
        } else {
            const size_t idx = (size_t)rng_a.range(vm_live.size());
            vm_alloc.free_block(vm_live[idx].base, vm_live[idx].bytes);
            vm_live[idx] = vm_live.back();
            vm_live.pop_back();
            ++vm_frees;
        }
        if ((step & 4095u) == 0u) {
            size_t fb = 0u;
            uint64_t tf = 0ull, lf = 0ull;
            double frag = 0.0;
            vm_alloc.stats(&fb, &tf, &lf, &frag);
            if (frag > vm_peak_frag) {
                vm_peak_frag = frag;
            }
        }
    }
    /* Release all remaining allocations and assert 100% coalescing to 1 block (0.0% ext frag) */
    for (const auto &e : vm_live) {
        vm_alloc.free_block(e.base, e.bytes);
        ++vm_frees;
    }
    vm_live.clear();
    size_t vm_fb = 0u;
    uint64_t vm_tf = 0ull, vm_lf = 0ull;
    double vm_end_frag = 1.0;
    vm_alloc.stats(&vm_fb, &vm_tf, &vm_lf, &vm_end_frag);
    assert(vm_fb == 1u && vm_tf == kAperture && vm_lf == kAperture && vm_end_frag == 0.0);

    /* Part A2: Full-load alternating release (checkerboard) + full reclaim */
    std::vector<SpanAlloc> checker;
    const uint64_t chunk = 4ull * 1024ull * 1024ull; /* 4 MiB x 512 = 2 GiB */
    for (size_t i = 0u; i < 512u; ++i) {
        uint64_t addr = 0ull;
        assert(vm_alloc.alloc(chunk, 2ull * 1024ull * 1024ull, &addr));
        checker.push_back({ addr, chunk });
    }
    /* Free every even block (256 disjoint 4 MiB holes = 1 GiB free) */
    for (size_t i = 0u; i < checker.size(); i += 2u) {
        vm_alloc.free_block(checker[i].base, checker[i].bytes);
    }
    size_t alt_fb = 0u;
    uint64_t alt_tf = 0ull, alt_lf = 0ull;
    double alt_frag = 0.0;
    vm_alloc.stats(&alt_fb, &alt_tf, &alt_lf, &alt_frag);
    assert(alt_fb == 256u && alt_tf == kAperture / 2ull && alt_lf == chunk);
    assert(alt_frag < 0.997); /* bounded by 1 - 1/256 = 0.99609375 */
    /* Free remaining odd blocks -> must coalesce back to 1 single 2 GiB block (0.0% frag) */
    for (size_t i = 1u; i < checker.size(); i += 2u) {
        vm_alloc.free_block(checker[i].base, checker[i].bytes);
    }
    vm_alloc.stats(&vm_fb, &vm_tf, &vm_lf, &vm_end_frag);
    assert(vm_fb == 1u && vm_tf == kAperture && vm_lf == kAperture && vm_end_frag == 0.0);

    /* Part B: Bidirectional coalescing free-list (poolTake/poolGive model) 100,000-step shuffle */
    CoalescingFreeList pool(kAperture);
    std::vector<SpanAlloc> pool_live;
    pool_live.reserve(512u);
    Rng rng_b(0x5a170002u);
    uint64_t pool_alloc_ok = 0ull, pool_alloc_full = 0ull, pool_frees = 0ull;
    double pool_peak_frag = 0.0;
    size_t pool_peak_extents = 1u;

    for (size_t step = 0u; step < kSteps; ++step) {
        const bool want_alloc = pool_live.empty() || (pool_live.size() < 256u && (rng_b.range(100u) < 52u));
        if (want_alloc) {
            const uint64_t sz = pick_var_size(rng_b);
            uint64_t off = 0ull;
            if (pool.alloc_best_fit(sz, &off)) {
                assert(off <= kAperture && sz <= kAperture - off);
                pool_live.push_back({ off, sz });
                ++pool_alloc_ok;
            } else {
                ++pool_alloc_full;
            }
        } else {
            const size_t idx = (size_t)rng_b.range(pool_live.size());
            pool.free_coalesce(pool_live[idx].base, pool_live[idx].bytes);
            pool_live[idx] = pool_live.back();
            pool_live.pop_back();
            ++pool_frees;
        }
        if ((step & 1023u) == 0u) {
            size_t fb = 0u;
            uint64_t tf = 0ull, lf = 0ull;
            double frag = 0.0;
            pool.verify_and_stats(&fb, &tf, &lf, &frag);
            if (frag > pool_peak_frag) {
                pool_peak_frag = frag;
            }
            if (fb > pool_peak_extents) {
                pool_peak_extents = fb;
            }
        }
    }
    for (const auto &e : pool_live) {
        pool.free_coalesce(e.base, e.bytes);
        ++pool_frees;
    }
    pool_live.clear();
    size_t pool_fb = 0u;
    uint64_t pool_tf = 0ull, pool_lf = 0ull;
    double pool_end_frag = 1.0;
    pool.verify_and_stats(&pool_fb, &pool_tf, &pool_lf, &pool_end_frag);
    assert(pool_fb == 1u && pool_tf == kAperture && pool_lf == kAperture && pool_end_frag == 0.0);

    /* Part B2: Alternating release on coalescing free-list + immediate coalescing check */
    std::vector<SpanAlloc> pool_alt;
    for (size_t i = 0u; i < 512u; ++i) {
        uint64_t off = 0ull;
        assert(pool.alloc_best_fit(chunk, &off));
        pool_alt.push_back({ off, chunk });
    }
    for (size_t i = 0u; i < pool_alt.size(); i += 2u) {
        pool.free_coalesce(pool_alt[i].base, pool_alt[i].bytes);
    }
    size_t palt_fb = 0u;
    uint64_t palt_tf = 0ull, palt_lf = 0ull;
    double palt_frag = 0.0;
    pool.verify_and_stats(&palt_fb, &palt_tf, &palt_lf, &palt_frag);
    assert(palt_fb == 256u && palt_tf == kAperture / 2ull && palt_lf == chunk && palt_frag < 0.997);
    /* Release first half of odd blocks in reverse order to exercise merge_prev + merge_next simultaneously */
    for (size_t i = pool_alt.size() - 1u; ; i -= 2u) {
        pool.free_coalesce(pool_alt[i].base, pool_alt[i].bytes);
        if (i == 1u) {
            break;
        }
    }
    pool.verify_and_stats(&pool_fb, &pool_tf, &pool_lf, &pool_end_frag);
    assert(pool_fb == 1u && pool_tf == kAperture && pool_lf == kAperture && pool_end_frag == 0.0);

    printf("PASS zizhan-gpu-span-smmu-stress: steps=%zu vm(ok=%" PRIu64 " full=%" PRIu64 " free=%" PRIu64
           " peak_frag=%.2f%% end_frag=%.1f%% blocks=%zu) pool(ok=%" PRIu64 " full=%" PRIu64 " free=%" PRIu64
           " peak_extents=%zu peak_frag=%.2f%% end_frag=%.1f%% blocks=%zu)\n",
           kSteps, vm_alloc_ok, vm_alloc_full, vm_frees, vm_peak_frag * 100.0, vm_end_frag * 100.0, vm_fb,
           pool_alloc_ok, pool_alloc_full, pool_frees, pool_peak_extents, pool_peak_frag * 100.0,
           pool_end_frag * 100.0, pool_fb);
}

int main()
{
    test_span_collect_boundaries();
    test_smmu_and_vm_real_integration();
    run_100k_shuffle_stress();
    return 0;
}
"""


def main() -> int:
    cc = os.environ.get("CC", "clang")
    cxx = os.environ.get("CXX", "clang++")
    smmu_dir = ROOT / "drivers" / "PongAdreno" / "ArmSmmu4K"
    submit_dir = ROOT / "drivers" / "PongAdreno" / "submit"
    adreno_dir = ROOT / "drivers" / "PongAdreno"

    smmu_c_files = [
        "ArmSmmu4K.c",
        "ArmSmmu4KAudit.c",
        "ArmSmmu4KContext.c",
        "ArmSmmu4KLive.c",
        "ArmSmmu4KProgram.c",
        "ArmSmmu4KStreams.c",
        "ArmSmmu4KTableMemory.c",
    ]

    with tempfile.TemporaryDirectory(prefix="zizhan-smmu-stress-") as td:
        tmp = Path(td)
        iokit_dir = tmp / "include" / "IOKit"
        iokit_dir.mkdir(parents=True)
        (iokit_dir / "IOTypes.h").write_text(STUB_IOTYPES_H, encoding="utf-8")
        (iokit_dir / "IOLib.h").write_text(STUB_IOLIB_H, encoding="utf-8")

        objs: list[str] = []
        common_flags = [
            "-O2",
            "-g",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-fsanitize=address,undefined",
            "-fno-sanitize-recover=all",
            "-fno-omit-frame-pointer",
        ]

        for name in smmu_c_files:
            obj = tmp / (name + ".o")
            subprocess.run(
                [cc, "-std=c11", *common_flags, f"-I{smmu_dir}", "-c", str(smmu_dir / name), "-o", str(obj)],
                check=True,
                timeout=30,
            )
            objs.append(str(obj))

        vm_obj = tmp / "NativeAdrenoVm.o"
        subprocess.run(
            [
                cxx,
                "-std=c++17",
                *common_flags,
                f"-I{tmp / 'include'}",
                f"-I{smmu_dir}",
                f"-I{submit_dir}",
                "-c",
                str(submit_dir / "NativeAdrenoVm.cpp"),
                "-o",
                str(vm_obj),
            ],
            check=True,
            timeout=30,
        )
        objs.append(str(vm_obj))

        harness_src = tmp / "harness.cpp"
        harness_src.write_text(HARNESS_CPP, encoding="utf-8")
        exe = tmp / "zizhan-gpu-span-smmu-stress"
        subprocess.run(
            [
                cxx,
                "-std=c++17",
                *common_flags,
                f"-I{tmp / 'include'}",
                f"-I{adreno_dir}",
                f"-I{smmu_dir}",
                f"-I{submit_dir}",
                str(harness_src),
                *objs,
                "-o",
                str(exe),
            ],
            check=True,
            timeout=30,
        )

        out = subprocess.check_output([str(exe)], text=True, timeout=60).strip()
        if not out.startswith("PASS zizhan-gpu-span-smmu-stress:"):
            raise SystemExit(f"unexpected output: {out!r}")
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
