// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan/UBSan + ARM64 ABI test suite for patches/xnu-ipados18/0050-zizhan-pong-multibank-isphysmem.patch
// Covers K-1 (isphysmem / pmap_pong_pa_valid + !kva_active || pong_ram_range_count == 0 early-boot fallback),
//        K-2 (invalidate_icache / invalidate_icache64 unconditional mov w1, w1 + phystokv + x1/x30/sp ABI),
//        K-3 (vm_page_find_contiguous multi-bank disordered scan + bounded lock yield).

#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define PAGE_SHIFT_4K 12U
#define PAGE_SIZE_4K (1ULL << PAGE_SHIFT_4K)
#define PAGE_MASK_4K (PAGE_SIZE_4K - 1ULL)
#define PONG_RAM_RANGE_MAX 64U
#define PTOV_TABLE_SIZE (8U + PONG_RAM_RANGE_MAX)
#define MAX_CONSIDERED_BEFORE_YIELD 1000U

#ifndef __improbable
#define __improbable(x) __builtin_expect(!!(x), 0)
#endif

typedef uint32_t ppnum_t;
typedef uintptr_t vm_address_t;

struct pong_ram_range {
    uint64_t start;
    uint64_t end;
    uint64_t first_page;
};

struct ptov_table_entry {
    uint64_t pa;
    uint64_t va;
    uint64_t len;
};

typedef int boolean_t;
#ifndef FALSE
#define FALSE 0
#endif
#ifndef TRUE
#define TRUE 1
#endif

static uint64_t gVirtBase;
static uint64_t gPhysBase;
static uint64_t gPhysSize;
static boolean_t kva_active = FALSE;
static struct pong_ram_range pong_ram_ranges[PONG_RAM_RANGE_MAX];
static unsigned pong_ram_range_count;
static uint64_t pong_ram_bytes;
static struct ptov_table_entry ptov_table[PTOV_TABLE_SIZE];

/* Exact K-1 logic from patches/xnu-ipados18/0050-zizhan-pong-multibank-isphysmem.patch */
bool pmap_pong_pa_valid(uint64_t pa);

bool
pmap_pong_pa_valid(uint64_t pa)
{
    if (__improbable(!kva_active || (pong_ram_range_count == 0))) {
        return ((pa >= gPhysBase) && ((pa - gPhysBase) < gPhysSize));
    }
    for (unsigned i = 0; i < pong_ram_range_count; i++) {
        if ((pa >= pong_ram_ranges[i].start) && (pa < pong_ram_ranges[i].end)) {
            return true;
        }
    }
    return false;
}

#define isphysmem(a) (pmap_pong_pa_valid((uint64_t)(a)))
#define physmap_enclosed(a) isphysmem(a)
#define legacy_isphysmem(a) (((uint64_t)(a) - gPhysBase) < gPhysSize)

static unsigned
pmap_pong_pa_index(uint64_t pa)
{
    for (unsigned i = 0; i < pong_ram_range_count; i++) {
        const struct pong_ram_range *r = &pong_ram_ranges[i];
        if ((pa >= r->start) && (pa < r->end)) {
            return (unsigned)(r->first_page + ((pa - r->start) >> PAGE_SHIFT_4K));
        }
    }
    return UINT32_MAX;
}

static uint64_t
pmap_pong_index_pa(unsigned index)
{
    for (unsigned i = 0; i < pong_ram_range_count; i++) {
        const struct pong_ram_range *r = &pong_ram_ranges[i];
        uint64_t pages = (r->end - r->start) >> PAGE_SHIFT_4K;
        if ((uint64_t)index >= r->first_page) {
            uint64_t offset = (uint64_t)index - r->first_page;
            if (offset < pages) {
                return r->start + (offset << PAGE_SHIFT_4K);
            }
        }
    }
    abort();
}

static void
reset_pong_ram_state(void)
{
    gVirtBase = 0;
    gPhysBase = 0;
    gPhysSize = 0;
    kva_active = FALSE;
    memset(pong_ram_ranges, 0, sizeof(pong_ram_ranges));
    pong_ram_range_count = 0;
    pong_ram_bytes = 0;
    memset(ptov_table, 0, sizeof(ptov_table));
}

static void
configure_pong_banks(const uint64_t (*banks)[2], unsigned count, uint64_t virt_base)
{
    assert(count >= 1U && count <= PONG_RAM_RANGE_MAX);
    reset_pong_ram_state();
    gVirtBase = virt_base;
    gPhysBase = banks[0][0];
    gPhysSize = banks[0][1];
    uint64_t next_extra_va = virt_base + banks[0][1] + 0x00400000ULL;
    for (unsigned i = 0; i < count; i++) {
        uint64_t start = banks[i][0];
        uint64_t size = banks[i][1];
        assert((start & PAGE_MASK_4K) == 0ULL);
        assert((size & PAGE_MASK_4K) == 0ULL);
        assert(size > 0ULL);
        pong_ram_ranges[i].start = start;
        pong_ram_ranges[i].end = start + size;
        pong_ram_ranges[i].first_page = pong_ram_bytes >> PAGE_SHIFT_4K;
        pong_ram_bytes += size;

        ptov_table[i].pa = start;
        if (i == 0U) {
            ptov_table[i].va = virt_base;
        } else {
            ptov_table[i].va = next_extra_va;
            next_extra_va += size + 0x00200000ULL;
        }
        ptov_table[i].len = size;
    }
    pong_ram_range_count = count;
    kva_active = TRUE;
}

static uint64_t
model_phystokv(uint64_t pa, bool *out_ok)
{
    for (unsigned i = 0; (i < PTOV_TABLE_SIZE) && (ptov_table[i].len != 0ULL); i++) {
        if ((pa >= ptov_table[i].pa) && (pa < (ptov_table[i].pa + ptov_table[i].len))) {
            *out_ok = true;
            return pa - ptov_table[i].pa + ptov_table[i].va;
        }
    }
    if ((pa < gPhysBase) || ((pa - gPhysBase) >= gPhysSize)) {
        *out_ok = false;
        return 0ULL;
    }
    *out_ok = true;
    return pa - gPhysBase + gVirtBase;
}

/* ---------- Test 1: K-1 Early-boot & Multi-bank PA validation ---------- */

static void
test_k1_early_boot_fallback(void)
{
    reset_pong_ram_state();

    /* Stage 0: Before gPhysBase/gPhysSize or pong_ram_init() are set (!kva_active, count == 0) */
    assert(!isphysmem(0ULL));
    assert(!isphysmem(0x80000000ULL));
    assert(!isphysmem(0x880200000ULL));
    assert(!isphysmem(UINT64_MAX));
    assert(!physmap_enclosed(0x880200000ULL));

    /* Stage 1: Primary bootstrap window active, pong_ram_range_count == 0, !kva_active */
    gVirtBase = 0xfffffff000000000ULL;
    gPhysBase = 0x880200000ULL;
    gPhysSize = 0x100000000ULL;
    pong_ram_range_count = 0U;
    kva_active = FALSE;

    assert(isphysmem(0x880200000ULL));
    assert(isphysmem(0x900000000ULL));
    assert(isphysmem(0x9801fffffULL));
    assert(physmap_enclosed(0x880200000ULL));

    /* Must NOT underflow on pa < gPhysBase when !kva_active || pong_ram_range_count == 0 */
    assert(!isphysmem(0ULL));
    assert(!isphysmem(0x80000000ULL));
    assert(!isphysmem(0x800000000ULL));
    assert(!isphysmem(0x8801fffffULL));
    assert(!isphysmem(0x980200000ULL));
    assert(!isphysmem(UINT64_MAX));

    /*
     * Stage 2a: [arm_vm_init.c:2036, 1797) window after pong_ram_init() sets
     * pong_ram_range_count > 1, while ptov_table[] is still all zeros and
     * TTBR1_EL1 has not switched (kva_active == FALSE).
     * owned[0] MUST remain valid via bootstrap [gPhysBase, gPhysBase + gPhysSize),
     * while owned[1..N-1] MUST return false so phystokv(pa) never panics!
     */
    static const uint64_t early_banks[5][2] = {
        { 0x880200000ULL, 0x100000000ULL }, /* owned[0]: primary bootstrap window */
        { 0x800000000ULL, 0x030000000ULL }, /* owned[1]: < gPhysBase */
        { 0x840000000ULL, 0x040000000ULL }, /* owned[2]: < gPhysBase */
        { 0x980200000ULL, 0x0ffe00000ULL }, /* owned[3]: > owned[0] */
        { 0x0a2e00000ULL, 0x003200000ULL }, /* owned[4]: < 4 GiB */
    };
    pong_ram_bytes = 0ULL;
    for (unsigned i = 0U; i < 5U; i++) {
        uint64_t s = early_banks[i][0];
        uint64_t sz = early_banks[i][1];
        pong_ram_ranges[i].start = s;
        pong_ram_ranges[i].end = s + sz;
        pong_ram_ranges[i].first_page = pong_ram_bytes >> PAGE_SHIFT_4K;
        pong_ram_bytes += sz;
    }
    pong_ram_range_count = 5U;
    assert(kva_active == FALSE);

    assert(isphysmem(0x880200000ULL));
    assert(isphysmem(0x900000000ULL));
    assert(isphysmem(0x9801fffffULL));
    assert(physmap_enclosed(0x880200000ULL));
    {
        bool ok0 = false;
        uint64_t kva0 = model_phystokv(0x880200000ULL, &ok0);
        assert(ok0 && kva0 == gVirtBase);
    }
    for (unsigned i = 1U; i < 5U; i++) {
        uint64_t s = early_banks[i][0];
        uint64_t sz = early_banks[i][1];
        bool ok_extra = true;
        (void)model_phystokv(s, &ok_extra);
        assert(!ok_extra);
        assert(!isphysmem(s));
        assert(!isphysmem(s + (sz / 2ULL)));
        assert(!isphysmem(s + sz - 1ULL));
        assert(!physmap_enclosed(s));
    }
    assert(!isphysmem(0x8801fffffULL));
    assert(!isphysmem(0xa80000000ULL));

    /*
     * Stage 2b: [arm_vm_init.c:1797, 2389) window after arm_vm_physmap_init()
     * populates ptov_table[], before set_mmu_ttb_alternate() + flush_mmu_tlb()
     * flips kva_active = TRUE. Extra banks are still unmapped in active TTBR1!
     */
    uint64_t next_va = gVirtBase + early_banks[0][1] + 0x00400000ULL;
    for (unsigned i = 0U; i < 5U; i++) {
        ptov_table[i].pa = early_banks[i][0];
        ptov_table[i].len = early_banks[i][1];
        if (i == 0U) {
            ptov_table[i].va = gVirtBase;
        } else {
            ptov_table[i].va = next_va;
            next_va += early_banks[i][1] + 0x00200000ULL;
        }
    }
    assert(kva_active == FALSE);
    assert(isphysmem(0x880200000ULL));
    assert(isphysmem(0x9801fffffULL));
    for (unsigned i = 1U; i < 5U; i++) {
        uint64_t s = early_banks[i][0];
        uint64_t sz = early_banks[i][1];
        assert(!isphysmem(s));
        assert(!isphysmem(s + sz - 1ULL));
        assert(!physmap_enclosed(s));
    }

    /* Stage 3: arm_vm_init.c:2389 flips kva_active = TRUE -> owned[0..4] ALL hit! */
    kva_active = TRUE;
    for (unsigned i = 0U; i < 5U; i++) {
        uint64_t s = early_banks[i][0];
        uint64_t sz = early_banks[i][1];
        bool ok_live = false;
        uint64_t kva_live = model_phystokv(s, &ok_live);
        assert(ok_live && kva_live >= gVirtBase);
        assert(isphysmem(s));
        assert(isphysmem(s + (sz / 2ULL)));
        assert(isphysmem(s + sz - 1ULL));
        assert(physmap_enclosed(s));
        assert(physmap_enclosed(s + sz - 1ULL));
    }
    assert(!isphysmem(0ULL));
    assert(!isphysmem(0x8801fffffULL));
    assert(!isphysmem(0xa80000000ULL));
    assert(!isphysmem(UINT64_MAX));

    /* Defensive check: kva_active == TRUE with pong_ram_range_count == 0 still falls back safely */
    pong_ram_range_count = 0U;
    assert(isphysmem(0x880200000ULL));
    assert(!isphysmem(0x800000000ULL));
}

static void
test_k1_multibank_hit_and_reject(void)
{
    /* Mirrors zizhan Tier 1 + Tier 2a layout (owned[0] primary + 3 high <gPhysBase/top + 5 low <4G) */
    static const uint64_t zizhan_banks[9][2] = {
        { 0x880200000ULL, 0x100000000ULL }, /* owned[0]: 4 GiB primary bootstrap bank */
        { 0x800000000ULL, 0x030000000ULL }, /* owned[1]: 768 MiB < gPhysBase */
        { 0x840000000ULL, 0x040000000ULL }, /* owned[2]: 1024 MiB < gPhysBase */
        { 0x880010000ULL, 0x0001f0000ULL }, /* owned[3]: 1984 KiB above M3 high guard, < gPhysBase */
        { 0x980200000ULL, 0x0ffe00000ULL }, /* owned[4]: 4094 MiB high bank (includes Tier 1 top 256M) */
        { 0x0a2e00000ULL, 0x003200000ULL }, /* owned[5]: <4G Bank 0 L1 */
        { 0x0a8000000ULL, 0x002000000ULL }, /* owned[6]: <4G Bank 0 L2 pre-panel-pool */
        { 0x0b2000000ULL, 0x006000000ULL }, /* owned[7]: <4G Bank 0 L2 post-panel-pool */
        { 0x0f4600000ULL, 0x003a00000ULL }, /* owned[8]: <4G Bank 1 L5a */
    };
    configure_pong_banks(zizhan_banks, 9U, 0xfffffff000000000ULL);

    /* Single-evaluation guarantee for macro argument */
    unsigned eval_count = 0U;
    bool hit = isphysmem((eval_count++, 0x800000000ULL));
    assert(hit);
    assert(eval_count == 1U);

    /* Witness legacy bug: owned[1..8] ALL falsely failed legacy_isphysmem()! */
    for (unsigned i = 0; i < 9U; i++) {
        uint64_t start = zizhan_banks[i][0];
        uint64_t size = zizhan_banks[i][1];
        uint64_t mid = start + (size / 2ULL);
        uint64_t last = start + size - 1ULL;

        assert(isphysmem(start));
        assert(isphysmem(mid));
        assert(isphysmem(last));
        assert(physmap_enclosed(start));
        assert(physmap_enclosed(last));

        bool ok = false;
        uint64_t kva = model_phystokv(start, &ok);
        assert(ok && kva >= gVirtBase);

        if (i == 0U) {
            assert(legacy_isphysmem(start));
        } else {
            assert(!legacy_isphysmem(start));
            assert(!legacy_isphysmem(last));
        }
    }

    /* Reject all carveouts, physical holes, M3 magic pages, UEFI guards, panel pool, and OOB */
    static const uint64_t rejected[][2] = {
        { 0x000000000ULL, 0x080000000ULL }, /* MMIO below DRAM */
        { 0x080000000ULL, 0x080600000ULL }, /* region0 hyp_region no-map */
        { 0x080640000ULL, 0x080800000ULL }, /* non-WB XBL RAMDUMP */
        { 0x080860000ULL, 0x080880000ULL }, /* region3 aop_cmd_db_region */
        { 0x080900000ULL, 0x080b00000ULL }, /* region8 smem_region */
        { 0x085200000ULL, 0x085700000ULL }, /* region11 ramoops + M3 0x85600000 */
        { 0x085700000ULL, 0x085e00000ULL }, /* region12 video_region PAS 9 */
        { 0x088000000ULL, 0x089900000ULL }, /* region13 slpi_region PAS 12 */
        { 0x08b91a000ULL, 0x08b91c000ULL }, /* region17 gpu_microcode ZAP */
        { 0x08bc00000ULL, 0x09ee00000ULL }, /* region21 mpss_region */
        { 0x09f500000ULL, 0x09fd00000ULL }, /* region23 camera_region */
        { 0x09fd00000ULL, 0x0a2e00000ULL }, /* region24 adsp_region */
        { 0x0a7000000ULL, 0x0a8000000ULL }, /* UEFI FD / active stack / M3 0xa75ff000 */
        { 0x0aa000000ULL, 0x0b2000000ULL }, /* 128 MiB pong-panel-pool */
        { 0x0b8000000ULL, 0x0bab00000ULL }, /* region29 cont_splash */
        { 0x0e9b00000ULL, 0x0ea000000ULL }, /* region38 qtee_region */
        { 0x0ea000000ULL, 0x0f4600000ULL }, /* Physical hole #1 TZApps (166 MiB) */
        { 0x0f8000000ULL, 0x100000000ULL }, /* Unclaimed DXE heap + pong-audio-dma */
        { 0x100000000ULL, 0x800000000ULL }, /* 28 GiB architectural hole */
        { 0x830000000ULL, 0x839900000ULL }, /* HYP Reserved Bank 2 tail */
        { 0x839900000ULL, 0x839f00000ULL }, /* Physical hole #2 Gunyah (6 MiB) */
        { 0x839f00000ULL, 0x83bd00000ULL }, /* HYP Reserved Bank 3 */
        { 0x83bd00000ULL, 0x840000000ULL }, /* Physical hole #3 Gunyah (67 MiB) */
        { 0x880000000ULL, 0x880010000ULL }, /* 64 KiB M3 high magic guard */
        { 0xa80000000ULL, 0xb00000000ULL }, /* Absent 16 GiB top range */
    };
    for (size_t i = 0; i < (sizeof(rejected) / sizeof(rejected[0])); i++) {
        uint64_t b = rejected[i][0];
        uint64_t e = rejected[i][1];
        assert(!isphysmem(b));
        assert(!isphysmem(b + ((e - b) / 2ULL)));
        assert(!isphysmem(e - 1ULL));
    }
    assert(!isphysmem(UINT64_MAX));
}

/* ---------- Test 2: K-3 vm_page_find_contiguous C state-machine ---------- */

enum {
    VM_PAGE_NOT_ON_Q = 0,
    VM_PAGE_ON_FREE_Q = 1,
    VM_PAGE_IS_WIRED = 2
};

#define KMA_LOMEM 0x01

struct mock_vm_page {
    uint8_t vmp_q_state;
    bool relocatable;
    bool vmp_pmapped;
    bool vmp_dirty;
    bool vmp_precious;
};

struct contig_search_stats {
    unsigned int scanned;
    unsigned int yielded;
    ppnum_t start_pnum;
    unsigned int start_idx;
};

#define RESET_STATE_OF_RUN()       \
    do {                           \
        prevcontaddr = (ppnum_t)-2;\
        start_pnum = (ppnum_t)-1;  \
        free_considered = 0;       \
        substitute_needed = 0;     \
        npages = 0U;               \
    } while (0)

static bool
run_vm_page_find_contiguous_model(
    const struct mock_vm_page *vm_pages,
    unsigned int vm_pages_count,
    unsigned int vm_pages_first_pong_index,
    int free_available_init,
    unsigned int contig_pages,
    ppnum_t max_pnum,
    ppnum_t pnum_mask,
    int flags,
    bool pong_multibank_fix,
    unsigned int *io_last_idx,
    unsigned int *io_lomem_last_idx,
    struct contig_search_stats *out_stats)
{
    ppnum_t prevcontaddr = 0U;
    ppnum_t start_pnum = 0U;
    unsigned int npages = 0U;
    unsigned int considered = 0U;
    unsigned int scanned = 0U;
    unsigned int page_idx = 0U;
    unsigned int start_idx = 0U;
    unsigned int last_idx = 0U;
    unsigned int orig_last_idx = 0U;
    unsigned int idx_last_contig_page_found = 0U;
    int free_considered = 0;
    int free_available = free_available_init;
    int substitute_needed = 0;
    bool wrapped = false;
    unsigned int yielded = 0U;
    unsigned int hard_iter_guard = (vm_pages_count * 4U) + 64U;
    unsigned int total_iters = 0U;

    if (contig_pages == 0U) {
        return false;
    }

    RESET_STATE_OF_RUN();
    if ((flags & KMA_LOMEM) != 0) {
        idx_last_contig_page_found = *io_lomem_last_idx;
    } else {
        idx_last_contig_page_found = *io_last_idx;
    }
    orig_last_idx = idx_last_contig_page_found;
    last_idx = orig_last_idx;

    for (page_idx = last_idx, start_idx = last_idx;
         npages < contig_pages && page_idx < vm_pages_count;
         page_idx++) {
        const struct mock_vm_page *m = NULL;
        ppnum_t m_pnum = 0U;

retry:
        total_iters++;
        assert(total_iters <= hard_iter_guard);

        if (wrapped && npages == 0U && page_idx >= orig_last_idx) {
            break;
        }
        scanned++;
        m = &vm_pages[page_idx];
        m_pnum = (ppnum_t)(pmap_pong_index_pa(vm_pages_first_pong_index + page_idx) >> PAGE_SHIFT_4K);

        if (max_pnum != 0U && m_pnum > max_pnum) {
            if (pong_multibank_fix) {
                RESET_STATE_OF_RUN();
                goto did_consider;
            } else {
                break;
            }
        }
        if ((!npages) & ((m_pnum & pnum_mask) != 0U)) {
            RESET_STATE_OF_RUN();
        } else if (!m->relocatable) {
            RESET_STATE_OF_RUN();
        } else {
            if (m_pnum != prevcontaddr + 1U) {
                if ((m_pnum & pnum_mask) != 0U) {
                    RESET_STATE_OF_RUN();
                    goto did_consider;
                } else {
                    npages = 1U;
                    start_idx = page_idx;
                    start_pnum = m_pnum;
                }
            } else {
                npages++;
            }
            prevcontaddr = m_pnum;

            if (m->vmp_q_state == VM_PAGE_ON_FREE_Q) {
                free_considered++;
            } else if (m->vmp_pmapped || m->vmp_dirty || m->vmp_precious) {
                substitute_needed++;
            }

            if ((free_considered + substitute_needed) > free_available) {
                RESET_STATE_OF_RUN();
                if (free_available > 0 && considered <= MAX_CONSIDERED_BEFORE_YIELD) {
                    considered++;
                    goto retry;
                }
            }
        }
did_consider:
        if (considered > MAX_CONSIDERED_BEFORE_YIELD && npages <= 1U) {
            RESET_STATE_OF_RUN();
            free_available = free_available_init;
            considered = 0U;
            yielded++;
            goto retry;
        }
        considered++;
    }

    if (npages != contig_pages) {
        if (!wrapped) {
            RESET_STATE_OF_RUN();
            if ((flags & KMA_LOMEM) != 0) {
                idx_last_contig_page_found = *io_lomem_last_idx = 0U;
            } else {
                idx_last_contig_page_found = *io_last_idx = 0U;
            }
            last_idx = 0U;
            page_idx = last_idx;
            wrapped = true;
            goto retry;
        }
        if (out_stats != NULL) {
            out_stats->scanned = scanned;
            out_stats->yielded = yielded;
            out_stats->start_pnum = 0U;
            out_stats->start_idx = 0U;
        }
        return false;
    }

    assert((page_idx - start_idx) == contig_pages);
    /* Verify physical contiguity and max_pnum bound across every returned page */
    for (unsigned int k = 0U; k < contig_pages; k++) {
        ppnum_t p = (ppnum_t)(pmap_pong_index_pa(vm_pages_first_pong_index + start_idx + k) >> PAGE_SHIFT_4K);
        assert(p == (start_pnum + k));
        if (max_pnum != 0U) {
            assert(p <= max_pnum);
        }
    }
    assert((start_pnum & pnum_mask) == 0U);

    if ((flags & KMA_LOMEM) != 0) {
        *io_lomem_last_idx = page_idx;
    } else {
        *io_last_idx = page_idx;
    }
    if (out_stats != NULL) {
        out_stats->scanned = scanned;
        out_stats->yielded = yielded;
        out_stats->start_pnum = start_pnum;
        out_stats->start_idx = start_idx;
    }
    return true;
}

static void
test_k3_vm_page_find_contiguous(void)
{
    /*
     * Build a compact multi-bank arena exceeding 2 * MAX_CONSIDERED_BEFORE_YIELD (2000)
     * high-address pages in owned[0..1] followed by two <4 GiB banks separated by a gap:
     *   bank 0: [0x8_8020_0000, +2200 pages)  pnum 0x880200..0x880a97 (owned[0] primary)
     *   bank 1: [0x8_0000_0000, +200 pages)   pnum 0x800000..0x8000c7 (< gPhysBase high bank)
     *   bank 2: [0x0_a5ff_e000, +2 pages)     pnum 0x0a5ffe..0x0a5fff (tail of Bank 0 L1, only 2 pages!)
     *   bank 3: [0x0_a800_0000, +64 pages)    pnum 0x0a8000..0x0a803f (Bank 0 L2 <4 GiB)
     */
    static const uint64_t banks[4][2] = {
        { 0x880200000ULL, 2200ULL * PAGE_SIZE_4K },
        { 0x800000000ULL, 200ULL * PAGE_SIZE_4K },
        { 0x0a5ffe000ULL, 2ULL * PAGE_SIZE_4K },
        { 0x0a8000000ULL, 64ULL * PAGE_SIZE_4K },
    };
    configure_pong_banks(banks, 4U, 0xfffffff000000000ULL);

    const unsigned int total_pages = (unsigned int)(pong_ram_bytes >> PAGE_SHIFT_4K);
    assert(total_pages == 2466U);
    struct mock_vm_page *pages = (struct mock_vm_page *)calloc(total_pages, sizeof(*pages));
    assert(pages != NULL);
    for (unsigned int i = 0U; i < total_pages; i++) {
        pages[i].vmp_q_state = VM_PAGE_ON_FREE_Q;
        pages[i].relocatable = true;
    }

    /* Make first 5 pages of bank 3 wired/non-relocatable so 16-page alignment (mask 0xf) must skip to +16 */
    for (unsigned int i = 2402U; i < 2407U; i++) {
        pages[i].vmp_q_state = VM_PAGE_IS_WIRED;
        pages[i].relocatable = false;
    }

    unsigned int last_idx = 0U;
    unsigned int lomem_last_idx = 0U;
    struct contig_search_stats stats;
    memset(&stats, 0, sizeof(stats));

    /* 1. Legacy unpatched behavior breaks immediately at page_idx == 0 (owned[0] > 0xfffff)! */
    bool ok_legacy = run_vm_page_find_contiguous_model(
        pages, total_pages, 0U, 2400, 4U, 0xfffffU, 0xfU, KMA_LOMEM,
        false, &last_idx, &lomem_last_idx, &stats);
    assert(!ok_legacy);
    assert(stats.scanned == 1U);

    /* 2. Patched PONG behavior crosses 2400 high pages (yielding twice!), skips 2-page bank 2
     *    without merging across the 0xa5fff -> 0xa8000 hole, skips unaligned/wired prefix of bank 3,
     *    and finds 4 contiguous 64 KiB-aligned pages at pnum 0xa8010! */
    last_idx = 0U;
    lomem_last_idx = 0U;
    bool ok_patched = run_vm_page_find_contiguous_model(
        pages, total_pages, 0U, 2400, 4U, 0xfffffU, 0xfU, KMA_LOMEM,
        true, &last_idx, &lomem_last_idx, &stats);
    assert(ok_patched);
    assert(stats.start_pnum == 0x0a8010U);
    assert(stats.yielded >= 2U);

    /* 3. Baseline 9728 MiB benefit: max_pnum = 0x87ffff (< gPhysBase, >= 4 GiB) skips owned[0]
     *    and finds contiguous pages in bank 1 (0x8_0000_0000)! */
    last_idx = 0U;
    bool ok_high_below_physbase = run_vm_page_find_contiguous_model(
        pages, total_pages, 0U, 2400, 8U, 0x87ffffU, 0x7U, 0,
        true, &last_idx, &lomem_last_idx, &stats);
    assert(ok_high_below_physbase);
    assert(stats.start_pnum == 0x800000U);

    /* 4. Partial low run right before a > max_pnum bank + non-zero orig_last_idx wraparound:
     *    Move a > 4 GiB bank AFTER a 2-page < 4 GiB bank to verify RESET_STATE_OF_RUN() clears npages! */
    static const uint64_t interleaved_banks[4][2] = {
        { 0x880200000ULL, 1200ULL * PAGE_SIZE_4K }, /* [0..1199]   high */
        { 0x0a8000000ULL, 8ULL * PAGE_SIZE_4K },    /* [1200..1207] <4G 8 pages */
        { 0x0a5ffe000ULL, 2ULL * PAGE_SIZE_4K },    /* [1208..1209] <4G 2 pages right before high bank */
        { 0x800000000ULL, 100ULL * PAGE_SIZE_4K },  /* [1210..1309] high */
    };
    configure_pong_banks(interleaved_banks, 4U, 0xfffffff000000000ULL);
    const unsigned int inter_total = (unsigned int)(pong_ram_bytes >> PAGE_SHIFT_4K);
    struct mock_vm_page *inter_pages = (struct mock_vm_page *)calloc(inter_total, sizeof(*inter_pages));
    assert(inter_pages != NULL);
    for (unsigned int i = 0U; i < inter_total; i++) {
        inter_pages[i].vmp_q_state = VM_PAGE_ON_FREE_Q;
        inter_pages[i].relocatable = true;
    }

    /* Start cursor at 1208 (sees only 2 <4G pages, then hits high bank at 1210, wraps to 0, finds [1200..1203]!) */
    lomem_last_idx = 1208U;
    last_idx = 0U;
    bool ok_wrap = run_vm_page_find_contiguous_model(
        inter_pages, inter_total, 0U, 1300, 4U, 0xfffffU, 0U, KMA_LOMEM,
        true, &last_idx, &lomem_last_idx, &stats);
    assert(ok_wrap);
    assert(stats.start_pnum == 0x0a8000U);
    assert(lomem_last_idx == 1204U);

    /* 5. Unsatisfiable max_pnum with non-zero orig_last_idx wraps once and terminates without infinite loop */
    lomem_last_idx = 777U;
    bool ok_none = run_vm_page_find_contiguous_model(
        inter_pages, inter_total, 0U, 1300, 4U, 0x00010U, 0U, KMA_LOMEM,
        true, &last_idx, &lomem_last_idx, &stats);
    assert(!ok_none);
    assert(stats.scanned <= inter_total + 4U);

    /* 6. Zero free_available also terminates cleanly without infinite retry loop */
    lomem_last_idx = 0U;
    bool ok_zero_free = run_vm_page_find_contiguous_model(
        inter_pages, inter_total, 0U, 0, 4U, 0xfffffU, 0U, KMA_LOMEM,
        true, &last_idx, &lomem_last_idx, &stats);
    assert(!ok_zero_free);

    free(inter_pages);
    free(pages);
}

/* ---------- Test 3: K-2 invalidate_icache64 phystokv & ARM64 ABI ---------- */

#if defined(__aarch64__)
static uint64_t g_spy_icache_va;
static uint64_t g_spy_icache_len;
static unsigned g_spy_phystokv_calls;
static unsigned g_spy_icache_calls;

#if defined(__APPLE__)
#define ASM_SYM(name) "_" #name
#else
#define ASM_SYM(name) #name
#endif

uint64_t zizhan_test_phystokv_abi(uint64_t pa, uintptr_t sp_at_call);
void zizhan_test_icache_region_abi(uint64_t va, uint64_t len, uintptr_t sp_at_call);
void zizhan_test_invalidate_icache64_asm(uint64_t addr, unsigned length, int phys);
uint64_t zizhan_test_call_with_callee_canaries(uint64_t addr, uint64_t polluted_x1, int phys);

uint64_t
zizhan_test_phystokv_abi(uint64_t pa, uintptr_t sp_at_call)
{
    /* Verify 16-byte stack alignment at the exact point bl EXT(phystokv) lands */
    assert((sp_at_call & 0xfUL) == 0UL);
    g_spy_phystokv_calls++;
    bool ok = false;
    uint64_t va = model_phystokv(pa, &ok);
    assert(ok);
    return va;
}

void
zizhan_test_icache_region_abi(uint64_t va, uint64_t len, uintptr_t sp_at_call)
{
    assert((sp_at_call & 0xfUL) == 0UL);
    g_spy_icache_va = va;
    g_spy_icache_len = len;
    g_spy_icache_calls++;
}

__asm__(
    ".text\n"
    ".align 2\n"
    ASM_SYM(zizhan_phystokv_clobber_trampoline) ":\n"
    "stp x29, x30, [sp, #-16]!\n"
    "mov x29, sp\n"
    "add x1, sp, #16\n"
    "bl " ASM_SYM(zizhan_test_phystokv_abi) "\n"
    /* Deliberately clobber caller-saved x1..x15 to prove invalidate_icache saved x1! */
    "mov x1, #0xdead\n"
    "movk x1, #0xbeef, lsl #16\n"
    "movk x1, #0xcafe, lsl #32\n"
    "movk x1, #0xbabe, lsl #48\n"
    "mov x2, x1\n"
    "mov x3, x1\n"
    "mov x4, x1\n"
    "mov x5, x1\n"
    "mov x6, x1\n"
    "mov x7, x1\n"
    "mov x8, x1\n"
    "mov x9, x1\n"
    "mov x10, x1\n"
    "mov x11, x1\n"
    "mov x12, x1\n"
    "mov x13, x1\n"
    "mov x14, x1\n"
    "mov x15, x1\n"
    "mov sp, x29\n"
    "ldp x29, x30, [sp], #16\n"
    "ret\n"

    ".align 2\n"
    ASM_SYM(zizhan_icache_region_spy_trampoline) ":\n"
    "stp x29, x30, [sp, #-16]!\n"
    "mov x29, sp\n"
    "add x2, sp, #16\n"
    "bl " ASM_SYM(zizhan_test_icache_region_abi) "\n"
    "mov sp, x29\n"
    "ldp x29, x30, [sp], #16\n"
    "ret\n"

    /* Exact instruction sequence of 0050-zizhan-pong-multibank-isphysmem.patch */
    ".align 2\n"
    ".globl " ASM_SYM(zizhan_test_invalidate_icache64_asm) "\n"
    ASM_SYM(zizhan_test_invalidate_icache64_asm) ":\n"
    "stp x29, x30, [sp, #-16]!\n"
    "mov x29, sp\n"
    "mov w1, w1\n"
    "cbz w2, 1f\n"
    "str x1, [sp, #-16]!\n"
    "bl " ASM_SYM(zizhan_phystokv_clobber_trampoline) "\n"
    "ldr x1, [sp], #16\n"
    "1:\n"
    "bl " ASM_SYM(zizhan_icache_region_spy_trampoline) "\n"
    "mov sp, x29\n"
    "ldp x29, x30, [sp], #16\n"
    "ret\n"

    /* Wrapper that plants canaries in x19..x28, pollutes upper 32 bits of x1, and checks sp/fp/canaries */
    ".align 2\n"
    ".globl " ASM_SYM(zizhan_test_call_with_callee_canaries) "\n"
    ASM_SYM(zizhan_test_call_with_callee_canaries) ":\n"
    "stp x29, x30, [sp, #-16]!\n"
    "mov x29, sp\n"
    "stp x19, x20, [sp, #-16]!\n"
    "stp x21, x22, [sp, #-16]!\n"
    "mov x19, sp\n"
    "mov x20, #0x5a5\n"
    "mov x21, #0xa5a\n"
    "mov x22, x29\n"
    "bl " ASM_SYM(zizhan_test_invalidate_icache64_asm) "\n"
    "cmp sp, x19\n"
    "b.ne 2f\n"
    "cmp x20, #0x5a5\n"
    "b.ne 2f\n"
    "cmp x21, #0xa5a\n"
    "b.ne 2f\n"
    "cmp x29, x22\n"
    "b.ne 2f\n"
    "mov x0, #1\n"
    "b 3f\n"
    "2:\n"
    "mov x0, #0\n"
    "3:\n"
    "ldp x21, x22, [sp], #16\n"
    "ldp x19, x20, [sp], #16\n"
    "ldp x29, x30, [sp], #16\n"
    "ret\n"
);
#endif /* defined(__aarch64__) */

static void
test_k2_invalidate_icache_underflow_and_abi(void)
{
    static const uint64_t banks[3][2] = {
        { 0x880200000ULL, 0x100000000ULL }, /* owned[0]: gPhysBase = 0x8_8020_0000 */
        { 0x800000000ULL, 0x030000000ULL }, /* owned[1]: 0x8_0000_0000 < gPhysBase */
        { 0x0a2e00000ULL, 0x003200000ULL }, /* owned[2]: 0x0_a2e0_0000 < 4 GiB < gPhysBase */
    };
    configure_pong_banks(banks, 3U, 0xfffffff000000000ULL);

    /* Witness legacy x0 = pa - gPhysBase + gVirtBase unsigned underflow below gVirtBase */
    uint64_t pa_high_below = 0x800001000ULL;
    uint64_t legacy_va = (pa_high_below - gPhysBase) + gVirtBase;
    assert(legacy_va < gVirtBase);

    bool ok1 = false;
    bool ok2 = false;
    uint64_t expected_va1 = model_phystokv(pa_high_below, &ok1);
    uint64_t expected_va2 = model_phystokv(0x0a2e02000ULL, &ok2);
    assert(ok1 && expected_va1 == (ptov_table[1].va + 0x1000ULL));
    assert(ok2 && expected_va2 == (ptov_table[2].va + 0x2000ULL));

#if defined(__aarch64__)
    /* Execute actual ARM64 assembly routine with dirty upper 32 bits in x1 and x1..x15 clobbers */
    g_spy_phystokv_calls = 0U;
    g_spy_icache_calls = 0U;
    g_spy_icache_va = 0ULL;
    g_spy_icache_len = 0ULL;

    uint64_t polluted_len = (0xfeedfaceULL << 32) | 0x1000ULL;
    assert(zizhan_test_call_with_callee_canaries(pa_high_below, polluted_len, 1) == 1ULL);
    assert(g_spy_phystokv_calls == 1U);
    assert(g_spy_icache_calls == 1U);
    assert(g_spy_icache_va == expected_va1);
    assert(g_spy_icache_len == 0x1000ULL);

    assert(zizhan_test_call_with_callee_canaries(0x0a2e02000ULL, (0xffffffffULL << 32) | 0x240ULL, 1) == 1ULL);
    assert(g_spy_phystokv_calls == 2U);
    assert(g_spy_icache_calls == 2U);
    assert(g_spy_icache_va == expected_va2);
    assert(g_spy_icache_len == 0x240ULL);

    /* Virtual fast-path (phys == 0) must NOT call phystokv, and MUST zero-extend dirty upper 32 bits of x1 */
    uint64_t direct_va = 0xfffffff007123400ULL;
    assert(zizhan_test_call_with_callee_canaries(direct_va, 0xdeadbeef00000080ULL, 0) == 1ULL);
    assert(g_spy_phystokv_calls == 2U);
    assert(g_spy_icache_calls == 3U);
    assert(g_spy_icache_va == direct_va);
    assert(g_spy_icache_len == 0x80ULL);

    assert(zizhan_test_call_with_callee_canaries(direct_va + 0x100ULL, (0xffffffffULL << 32) | 0U, 0) == 1ULL);
    assert(g_spy_phystokv_calls == 2U);
    assert(g_spy_icache_calls == 4U);
    assert(g_spy_icache_va == (direct_va + 0x100ULL));
    assert(g_spy_icache_len == 0ULL);
#endif
}

/* ---------- Optional CLI mode: validate exhaustive DTS intervals ---------- */

static void
run_dts_interval_stdin_check(void)
{
    unsigned owned_n = 0U;
    unsigned reject_n = 0U;
    if (scanf("%u %u", &owned_n, &reject_n) != 2) {
        abort();
    }
    uint64_t (*owned)[2] = (uint64_t (*)[2])calloc(owned_n, sizeof(*owned));
    assert(owned != NULL);
    for (unsigned i = 0U; i < owned_n; i++) {
        unsigned long long s = 0ULL;
        unsigned long long sz = 0ULL;
        if (scanf("%llx %llx", &s, &sz) != 2) {
            abort();
        }
        owned[i][0] = (uint64_t)s;
        owned[i][1] = (uint64_t)sz;
    }
    configure_pong_banks(owned, owned_n, 0xfffffff000000000ULL);

    for (unsigned i = 0U; i < owned_n; i++) {
        uint64_t s = owned[i][0];
        uint64_t e = s + owned[i][1];
        assert(isphysmem(s));
        assert(isphysmem(s + ((e - s) / 2ULL)));
        assert(isphysmem(e - 1ULL));
        assert(pmap_pong_pa_index(s) != UINT32_MAX);
        assert(pmap_pong_pa_index(e - PAGE_SIZE_4K) != UINT32_MAX);
    }

    for (unsigned i = 0U; i < reject_n; i++) {
        unsigned long long s = 0ULL;
        unsigned long long e = 0ULL;
        if (scanf("%llx %llx", &s, &e) != 2) {
            abort();
        }
        uint64_t b = (uint64_t)s;
        uint64_t end = (uint64_t)e;
        assert(b < end);
        assert(!isphysmem(b));
        assert(!isphysmem(b + ((end - b) / 2ULL)));
        assert(!isphysmem(end - 1ULL));
        assert(pmap_pong_pa_index(b) == UINT32_MAX);
    }
    free(owned);
}

int
main(int argc, char **argv)
{
    test_k1_early_boot_fallback();
    test_k1_multibank_hit_and_reject();
    test_k3_vm_page_find_contiguous();
    test_k2_invalidate_icache_underflow_and_abi();
    if (argc == 2 && strcmp(argv[1], "--stdin-intervals") == 0) {
        run_dts_interval_stdin_check();
    }
    printf("zizhan-memory-isphysmem C suite: PASS\n");
    return 0;
}
