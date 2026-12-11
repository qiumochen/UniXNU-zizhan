// SPDX-License-Identifier: BSD-2-Clause-Patent
// Deterministic host ASan/UBSan + pthread regression suite for PERF-02B.

#include <arpa/inet.h>
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <time.h>

#include "cs4k_mock_shared.h"

#define ZIZHAN_BT_PROBE_HOST_TEST 1
#include "ZizhanBtProbe.h"

#define ZIZHAN_CPU_POLICY_HOST_TEST 1
#include "PongCpuPolicy.h"

#include "PongDsiLease.h"
#include "ZizhanPanelVrr.h"
#include "ZizhanSlpiSensors.h"
#include "ZizhanSlpiStd.h"

// ============================================================================
// 1. Standalone FIPS 180-4 SHA-256
// ============================================================================
namespace sha256_ref {

static const uint32_t kSha256K[64] = {
    0x428a2f98U, 0x71374491U, 0xb5c0fbcfU, 0xe9b5dba5U,
    0x3956c25bU, 0x59f111f1U, 0x923f82a4U, 0xab1c5ed5U,
    0xd807aa98U, 0x12835b01U, 0x243185beU, 0x550c7dc3U,
    0x72be5d74U, 0x80deb1feU, 0x9bdc06a7U, 0xc19bf174U,
    0xe49b69c1U, 0xefbe4786U, 0x0fc19dc6U, 0x240ca1ccU,
    0x2de92c6fU, 0x4a7484aaU, 0x5cb0a9dcU, 0x76f988daU,
    0x983e5152U, 0xa831c66dU, 0xb00327c8U, 0xbf597fc7U,
    0xc6e00bf3U, 0xd5a79147U, 0x06ca6351U, 0x14292967U,
    0x27b70a85U, 0x2e1b2138U, 0x4d2c6dfcU, 0x53380d13U,
    0x650a7354U, 0x766a0abbU, 0x81c2c92eU, 0x92722c85U,
    0xa2bfe8a1U, 0xa81a664bU, 0xc24b8b70U, 0xc76c51a3U,
    0xd192e819U, 0xd6990624U, 0xf40e3585U, 0x106aa070U,
    0x19a4c116U, 0x1e376c08U, 0x2748774cU, 0x34b0bcb5U,
    0x391c0cb3U, 0x4ed8aa4aU, 0x5b9cca4fU, 0x682e6ff3U,
    0x748f82eeU, 0x78a5636fU, 0x84c87814U, 0x8cc70208U,
    0x90befffaU, 0xa4506cebU, 0xbef9a3f7U, 0xc67178f2U
};

static inline uint32_t rotr32(uint32_t x, unsigned n)
{
    return (x >> n) | (x << (32U - n));
}

static void transform(Sha256State *c, const uint8_t blk[64])
{
    uint32_t w[64];
    for (unsigned i = 0; i < 16U; ++i) {
        w[i] = (uint32_t(blk[i * 4]) << 24) |
               (uint32_t(blk[i * 4 + 1]) << 16) |
               (uint32_t(blk[i * 4 + 2]) << 8) |
               uint32_t(blk[i * 4 + 3]);
    }
    for (unsigned i = 16U; i < 64U; ++i) {
        const uint32_t s0 = rotr32(w[i - 15], 7) ^ rotr32(w[i - 15], 18) ^ (w[i - 15] >> 3);
        const uint32_t s1 = rotr32(w[i - 2], 17) ^ rotr32(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    uint32_t a = c->state[0], b = c->state[1], cc = c->state[2], d = c->state[3];
    uint32_t e = c->state[4], f = c->state[5], g = c->state[6], h = c->state[7];
    for (unsigned i = 0; i < 64U; ++i) {
        const uint32_t S1 = rotr32(e, 6) ^ rotr32(e, 11) ^ rotr32(e, 25);
        const uint32_t ch = (e & f) ^ ((~e) & g);
        const uint32_t temp1 = h + S1 + ch + kSha256K[i] + w[i];
        const uint32_t S0 = rotr32(a, 2) ^ rotr32(a, 13) ^ rotr32(a, 22);
        const uint32_t maj = (a & b) ^ (a & cc) ^ (b & cc);
        const uint32_t temp2 = S0 + maj;
        h = g;
        g = f;
        f = e;
        e = d + temp1;
        d = cc;
        cc = b;
        b = a;
        a = temp1 + temp2;
    }
    c->state[0] += a;
    c->state[1] += b;
    c->state[2] += cc;
    c->state[3] += d;
    c->state[4] += e;
    c->state[5] += f;
    c->state[6] += g;
    c->state[7] += h;
}

static void init(Sha256State *c)
{
    c->state[0] = 0x6a09e667U;
    c->state[1] = 0xbb67ae85U;
    c->state[2] = 0x3c6ef372U;
    c->state[3] = 0xa54ff53aU;
    c->state[4] = 0x510e527fU;
    c->state[5] = 0x9b05688cU;
    c->state[6] = 0x1f83d9abU;
    c->state[7] = 0x5be0cd19U;
    c->bitlen = 0ULL;
    c->buflen = 0U;
}

static void update(Sha256State *c, const void *data, size_t len)
{
    const uint8_t *p = static_cast<const uint8_t *>(data);
    while (len > 0U) {
        const size_t take = (64U - c->buflen) < len ? (64U - c->buflen) : len;
        memcpy(c->buf + c->buflen, p, take);
        c->buflen += take;
        p += take;
        len -= take;
        if (c->buflen == 64U) {
            transform(c, c->buf);
            c->bitlen += 512ULL;
            c->buflen = 0U;
        }
    }
}

static void final_digest(uint8_t out[32], Sha256State *c)
{
    const uint64_t total_bits = c->bitlen + uint64_t(c->buflen) * 8ULL;
    c->buf[c->buflen++] = 0x80U;
    if (c->buflen > 56U) {
        while (c->buflen < 64U) {
            c->buf[c->buflen++] = 0U;
        }
        transform(c, c->buf);
        c->buflen = 0U;
    }
    while (c->buflen < 56U) {
        c->buf[c->buflen++] = 0U;
    }
    for (unsigned i = 0; i < 8U; ++i) {
        c->buf[56U + i] = uint8_t(total_bits >> ((7U - i) * 8U));
    }
    transform(c, c->buf);
    for (unsigned i = 0; i < 8U; ++i) {
        out[i * 4] = uint8_t(c->state[i] >> 24);
        out[i * 4 + 1] = uint8_t(c->state[i] >> 16);
        out[i * 4 + 2] = uint8_t(c->state[i] >> 8);
        out[i * 4 + 3] = uint8_t(c->state[i]);
    }
}

static void hash_once(const void *data, size_t len, uint8_t out[32])
{
    Sha256State c;
    init(&c);
    update(&c, data, len);
    final_digest(out, &c);
}

} // namespace sha256_ref

// ============================================================================
// 2. Shared C Callbacks for cs4k_unit.c AND miniamfi_entitlements.cpp
// ============================================================================
static pthread_mutex_t gCondTableMtx = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t gGlobalCond = PTHREAD_COND_INITIALIZER;
static volatile uint32_t gLiveHelperThreads = 0U;
static volatile uint32_t gPeakHelperThreads = 0U;
static int gBootArgCs4kParallel = -1;
static int gBootArgCs4kSerial = -1;
static int gBootArgAmfiCache = -1;

struct ThreadStartPack {
    thread_continue_t fn;
    void *arg;
};

static void *helper_entry(void *raw)
{
    ThreadStartPack *pack = static_cast<ThreadStartPack *>(raw);
    thread_continue_t fn = pack->fn;
    void *arg = pack->arg;
    delete pack;
    const uint32_t cur = __atomic_add_fetch(&gLiveHelperThreads, 1U, __ATOMIC_SEQ_CST);
    uint32_t prev_peak = __atomic_load_n(&gPeakHelperThreads, __ATOMIC_RELAXED);
    while (cur > prev_peak &&
           !__atomic_compare_exchange_n(&gPeakHelperThreads, &prev_peak, cur, false,
                                        __ATOMIC_RELAXED, __ATOMIC_RELAXED)) {
    }
    fn(arg, 0);
    __atomic_sub_fetch(&gLiveHelperThreads, 1U, __ATOMIC_SEQ_CST);
    return nullptr;
}

extern "C" {

vm_map_t kernel_map = nullptr;
uint32_t processor_avail_count = 8U;
unsigned long cs_validate_page_bad_hash = 0UL;

static void mock_sha256_init(union cs_hash_union *u) { sha256_ref::init(&u->sha256); }
static void mock_sha256_update(union cs_hash_union *u, const void *d, size_t n) { sha256_ref::update(&u->sha256, d, n); }
static void mock_sha256_final(uint8_t *out, union cs_hash_union *u) { sha256_ref::final_digest(out, &u->sha256); }

const struct cs_hash gSha256HashType = {
    32U, 32U, mock_sha256_init, mock_sha256_update, mock_sha256_final
};

void lck_mtx_lock(lck_mtx_t *l)
{
    pthread_mutex_lock(&l->m);
}

void lck_mtx_unlock(lck_mtx_t *l)
{
    pthread_mutex_unlock(&l->m);
}

wait_result_t lck_mtx_sleep(lck_mtx_t *l, int, event_t, int)
{
    pthread_mutex_lock(&gCondTableMtx);
    pthread_mutex_unlock(&l->m);
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    ts.tv_nsec += 5 * 1000 * 1000;
    if (ts.tv_nsec >= 1000000000L) {
        ts.tv_sec += 1;
        ts.tv_nsec -= 1000000000L;
    }
    pthread_cond_timedwait(&gGlobalCond, &gCondTableMtx, &ts);
    pthread_mutex_unlock(&gCondTableMtx);
    pthread_mutex_lock(&l->m);
    return 0;
}

void thread_wakeup(event_t)
{
    pthread_mutex_lock(&gCondTableMtx);
    pthread_cond_broadcast(&gGlobalCond);
    pthread_mutex_unlock(&gCondTableMtx);
}

kern_return_t kernel_thread_start(thread_continue_t fn, void *arg, thread_t *out_thr)
{
    ThreadStartPack *pack = new ThreadStartPack{ fn, arg };
    pthread_t pt;
    if (pthread_create(&pt, nullptr, helper_entry, pack) != 0) {
        delete pack;
        return KERN_FAILURE;
    }
    pthread_detach(pt);
    *out_thr = reinterpret_cast<void *>(uintptr_t(1));
    return KERN_SUCCESS;
}

void thread_deallocate(thread_t) {}
thread_t current_thread(void) { return reinterpret_cast<void *>(uintptr_t(1)); }

void thread_terminate(thread_t)
{
    __atomic_sub_fetch(&gLiveHelperThreads, 1U, __ATOMIC_SEQ_CST);
    pthread_exit(nullptr);
}

int PE_parse_boot_argn(const char *name, void *val, int sz)
{
    if (strcmp(name, "zizhan_cs4k_parallel") == 0 && gBootArgCs4kParallel >= 0 && sz == 4) {
        uint32_t v = uint32_t(gBootArgCs4kParallel);
        memcpy(val, &v, 4);
        return 1;
    }
    if (strcmp(name, "zizhan_cs4k_serial") == 0 && gBootArgCs4kSerial >= 0 && sz == 4) {
        uint32_t v = uint32_t(gBootArgCs4kSerial);
        memcpy(val, &v, 4);
        return 1;
    }
    if (strcmp(name, "zizhan_amfi_cache") == 0 && gBootArgAmfiCache >= 0 && sz == 4) {
        uint32_t v = uint32_t(gBootArgAmfiCache);
        memcpy(val, &v, 4);
        return 1;
    }
    return 0;
}

void vm_map_sizes(vm_map_t, vm_map_size_t *s, vm_map_size_t *f, vm_map_size_t *l)
{
    *s = 1ULL << 30;
    *f = 512ULL << 20;
    *l = 256ULL << 20;
}

kern_return_t kmem_alloc(vm_map_t, vm_offset_t *addr, vm_size_t sz, int, int)
{
    void *p = calloc(1, sz);
    if (!p) {
        return KERN_FAILURE;
    }
    *addr = reinterpret_cast<vm_offset_t>(p);
    return KERN_SUCCESS;
}

void kmem_free(vm_map_t, vm_offset_t addr, vm_size_t sz)
{
    if (addr) {
        memset(reinterpret_cast<void *>(addr), 0xdd, sz);
        free(reinterpret_cast<void *>(addr));
    }
}

kern_return_t mach_vm_protect(vm_map_t, vm_offset_t, vm_size_t, int, int)
{
    return KERN_SUCCESS;
}

void *kalloc_data(size_t sz, int flags)
{
    void *p = malloc(sz);
    if (p && (flags & Z_ZERO)) {
        memset(p, 0, sz);
    }
    return p;
}

void kfree_data(void *p, size_t sz)
{
    if (p) {
        memset(p, 0xcc, sz);
        free(p);
    }
}

int vfs_context_current(void) { return 0; }
int vfs_context_ucred(int) { return 0; }
int current_proc(void) { return 0; }

int vn_rdwr(int, vnode_t vp, caddr_t base, int len, off_t offset, int, int ioflg, int, int *aresid, int)
{
    if (!vp || offset < 0 || size_t(offset) > vp->size) {
        return EIO;
    }
    const size_t avail = vp->size - size_t(offset);
    const size_t n = size_t(len) < avail ? size_t(len) : avail;
    memcpy(base, vp->data + offset, n);
    *aresid = len - int(n);
    if (ioflg & IO_NOCACHE) {
        __atomic_add_fetch(&vp->nocache_reads, 1U, __ATOMIC_RELAXED);
    } else {
        __atomic_add_fetch(&vp->normal_reads, 1U, __ATOMIC_RELAXED);
    }
    return 0;
}

const uint8_t *hashes(const CS_CodeDirectory *cd, uint32_t page, size_t hash_len,
                      const char *lower, const char *upper)
{
    const char *base = reinterpret_cast<const char *>(cd) + ntohl(cd->hashOffset);
    const char *at = base + size_t(page) * hash_len;
    if (at < lower || at + hash_len > upper) {
        return nullptr;
    }
    return reinterpret_cast<const uint8_t *>(at);
}

struct proc {
    struct cs_blob *blob;
};

int cs_entitlements_blob_get(struct proc *p, void **out_start, size_t *out_length)
{
    if (!p || !p->blob || !(p->blob->mock_flags & CS_VALID) || !p->blob->mock_ent_blob) {
        return EINVAL;
    }
    *out_start = const_cast<void *>(p->blob->mock_ent_blob);
    *out_length = p->blob->mock_ent_len;
    return 0;
}

struct cs_blob *csproc_get_blob(struct proc *p) { return p ? p->blob : nullptr; }
unsigned int csblob_get_flags(struct cs_blob *b) { return b ? b->mock_flags : 0U; }
const uint8_t *csblob_get_cdhash(struct cs_blob *b) { return b ? b->mock_cdhash : nullptr; }
int csblob_get_entitlements(struct cs_blob *b, void **out_start, size_t *out_length)
{
    if (!b || !(b->mock_flags & CS_VALID) || !b->mock_ent_blob) {
        return EINVAL;
    }
    *out_start = const_cast<void *>(b->mock_ent_blob);
    *out_length = b->mock_ent_len;
    return 0;
}

} // extern "C"

// ============================================================================
// 3. Reconstructed miniamfi_entitlements.cpp Harness (Global Libkern Mock)
// ============================================================================
class OSObject {
public:
    mutable int refcount = 1;
    virtual ~OSObject() = default;
    void retain() const { __atomic_add_fetch(&refcount, 1, __ATOMIC_RELAXED); }
    void release() const
    {
        if (__atomic_sub_fetch(&refcount, 1, __ATOMIC_ACQ_REL) == 0) {
            delete this;
        }
    }
};

class OSCollection : public OSObject {
public:
    virtual OSCollection *copyCollection() const = 0;
};

class OSBoolean : public OSObject {
public:
    bool val;
    explicit OSBoolean(bool v) : val(v) {}
};

static OSBoolean gTrueObj(true);
static const OSBoolean *kOSBooleanTrue = &gTrueObj;

class OSString : public OSObject {
public:
    char str[64];
    explicit OSString(const char *s)
    {
        snprintf(str, sizeof(str), "%s", s ? s : "");
    }
    bool isEqualTo(const char *rhs) const { return rhs && strcmp(str, rhs) == 0; }
};

class OSArray : public OSCollection {
public:
    OSObject *items[8] = {};
    unsigned count = 0;
    ~OSArray() override
    {
        for (unsigned i = 0; i < count; ++i) {
            if (items[i]) {
                items[i]->release();
            }
        }
    }
    void append(OSObject *o)
    {
        assert(count < 8U);
        o->retain();
        items[count++] = o;
    }
    unsigned int getCount() const { return count; }
    OSObject *getObject(unsigned int idx) const { return idx < count ? items[idx] : nullptr; }
    OSCollection *copyCollection() const override
    {
        OSArray *cp = new OSArray();
        for (unsigned i = 0; i < count; ++i) {
            cp->append(items[i]);
        }
        return cp;
    }
};

class OSDictionary : public OSCollection {
public:
    struct Pair {
        char key[64];
        OSObject *val;
    };
    Pair entries[8] = {};
    unsigned count = 0;
    ~OSDictionary() override
    {
        for (unsigned i = 0; i < count; ++i) {
            if (entries[i].val) {
                entries[i].val->release();
            }
        }
    }
    void setObject(const char *k, OSObject *v)
    {
        assert(count < 8U);
        snprintf(entries[count].key, sizeof(entries[count].key), "%s", k);
        v->retain();
        entries[count].val = v;
        count++;
    }
    OSObject *getObject(const char *k) const
    {
        for (unsigned i = 0; i < count; ++i) {
            if (strcmp(entries[i].key, k) == 0) {
                return entries[i].val;
            }
        }
        return nullptr;
    }
    OSCollection *copyCollection() const override
    {
        OSDictionary *cp = new OSDictionary();
        for (unsigned i = 0; i < count; ++i) {
            cp->setObject(entries[i].key, entries[i].val);
        }
        return cp;
    }
};

#define OSDynamicCast(Type, obj) dynamic_cast<Type *>(obj)

static uint32_t gXmlParseCalls = 0U;

static OSObject *OSUnserializeXML(const char *text, OSString **)
{
    if (!text || strstr(text, "<dict>") == nullptr) {
        return nullptr;
    }
    gXmlParseCalls += 1U;
    OSDictionary *d = new OSDictionary();
    if (strstr(text, "com.apple.private.allow") != nullptr) {
        d->setObject("com.apple.private.allow", &gTrueObj);
    }
    if (strstr(text, "group.one") != nullptr) {
        OSArray *arr = new OSArray();
        OSString *s0 = new OSString("group.one");
        arr->append(s0);
        s0->release();
        d->setObject("com.apple.security.application-groups", arr);
        arr->release();
    }
    return d;
}

#define PONG 1
#define DEVELOPMENT 1
#define SECURE_KERNEL 0
#include "reconstructed_miniamfi.inc"

// ============================================================================
// 4. UFS 512 KiB Dual-PRDT Production Harness (RootTransportLayout.h + RootCommands.h)
// ============================================================================
namespace ufs_mock {

typedef int IOReturn;
enum : IOReturn {
    kIOReturnSuccess = 0,
    kIOReturnError = -1,
    kIOReturnNoMemory = -2,
    kIOReturnBadArgument = -3,
    kIOReturnBusy = -4,
    kIOReturnTimeout = -5,
    kIOReturnIOError = -6,
    kIOReturnNotReady = -7,
    kIOReturnUnsupported = -8,
    kIOReturnNotWritable = -9
};
enum : uint32_t { kMicrosecondScale = 1 };
typedef int IOLock;
static inline void IOLockLock(IOLock *) {}
static inline void IOLockUnlock(IOLock *) {}
static inline void IODelay(unsigned) {}
static uint64_t gFakeNow = 100ULL;
static inline uint64_t mach_absolute_time(void) { return ++gFakeNow; }
static inline void clock_interval_to_deadline(uint32_t us, uint32_t, uint64_t *dl)
{
    *dl = gFakeNow + uint64_t(us) * 100ULL;
}

#define ZIZHAN_UFS_HOST_TEST 1
#include "RootTransportLayout.h"
#include "RootDiagnostics.h"
#include "TransferPoll.h"
#include "UfsRecoveryPolicy.h"

static UfsRootDiagnostics gRootDiagnostic{};
struct UfsHost {
    uintptr_t hc = 0;
    uint8_t *virt = nullptr;
    uint64_t phys = 0, blocks = 0;
    IOLock *lock = nullptr;
    bool ready = false, poisoned = false, writable = false;
};
static UfsHost gHost{};
static uint32_t gHcRegs[64] = {};
static uint8_t gFakeDisk[2U * 1024U * 1024U] = {};

struct RecordedCmd {
    uint8_t opcode;
    uint32_t prdt_count;
    uint64_t prd_phys[2];
    uint32_t prd_bytes[2];
    uint32_t total_bytes;
};
static RecordedCmd gCmdLog[16] = {};
static unsigned gCmdLogCount = 0U;

static uint32_t read32(uintptr_t, unsigned offset)
{
    assert(offset / 4U < 64U);
    return gHcRegs[offset / 4U];
}

static IOReturn recordTransport(IOReturn r, uint32_t ocs)
{
    gRootDiagnostic.result = uint32_t(r);
    gRootDiagnostic.ocs = ocs;
    return r;
}

static void cacheCivac(const void *start, size_t size)
{
    const uintptr_t s = reinterpret_cast<uintptr_t>(start);
    const uintptr_t base = reinterpret_cast<uintptr_t>(gHost.virt);
    assert(s >= base && s + size <= base + kDmaBytes);
}

static void cacheInvalidate(const void *start, size_t size)
{
    const uintptr_t s = reinterpret_cast<uintptr_t>(start);
    const uintptr_t base = reinterpret_cast<uintptr_t>(gHost.virt);
    assert(s >= base && s + size <= base + kDmaBytes);
}

static void simulateDoorbell0(void)
{
    const uint32_t *utrd = reinterpret_cast<const uint32_t *>(gHost.virt);
    const uint32_t prdtCount = utrd[7] & 0xffffU;
    const uint32_t prdtOffBytes = (utrd[7] >> 16) * 4U;
    assert(prdtOffBytes == kPrdtOffset);
    assert(prdtCount <= kPrdtMaxEntries);

    const uint8_t *ucd = gHost.virt + kUcdOffset;
    uint8_t *rsp = gHost.virt + kUcdOffset + kRspOffset;
    memset(rsp, 0, 512U);

    if (ucd[0] == 0x01U) {
        const uint8_t cdb0 = ucd[16];
        const uint32_t lba = (uint32_t(ucd[18]) << 24) | (uint32_t(ucd[19]) << 16) |
                             (uint32_t(ucd[20]) << 8) | ucd[21];
        const uint32_t blocks = (uint32_t(ucd[23]) << 8) | ucd[24];
        const uint32_t expBytes = blocks * 4096U;

        const uint32_t *prd = reinterpret_cast<const uint32_t *>(ucd + kPrdtOffset);
        uint32_t sumBytes = 0U;
        assert(gCmdLogCount < 16U);
        RecordedCmd &rec = gCmdLog[gCmdLogCount++];
        memset(&rec, 0, sizeof(rec));
        rec.opcode = cdb0;
        rec.prdt_count = prdtCount;

        uint32_t diskOff = lba * 4096U;
        for (uint32_t i = 0; i < prdtCount; ++i) {
            const uint64_t p = uint64_t(prd[i * 4U]) | (uint64_t(prd[i * 4U + 1U]) << 32);
            const uint32_t dbc = prd[i * 4U + 3U];
            const uint32_t segBytes = dbc + 1U;
            assert((p & 4095ULL) == 0ULL);
            assert(segBytes <= kPrdtSegmentMax);
            assert(p >= gHost.phys + kDataOffset);
            assert(p + segBytes <= gHost.phys + kDmaBytes);
            rec.prd_phys[i] = p;
            rec.prd_bytes[i] = segBytes;
            uint8_t *dmaPtr = gHost.virt + (p - gHost.phys);
            assert(diskOff + segBytes <= sizeof(gFakeDisk));
            if (cdb0 == 0x28U) {
                memcpy(dmaPtr, gFakeDisk + diskOff, segBytes);
            } else if (cdb0 == 0x2aU) {
                memcpy(gFakeDisk + diskOff, dmaPtr, segBytes);
            }
            diskOff += segBytes;
            sumBytes += segBytes;
        }
        rec.total_bytes = sumBytes;
        assert(sumBytes == expBytes);

        rsp[0] = 0x21U;
        rsp[2] = ucd[2];
        rsp[3] = ucd[3];
    }
    *reinterpret_cast<uint32_t *>(gHost.virt + 8) = 0U;
    gHcRegs[0x58U / 4U] = 0U;
    gHcRegs[0x20U / 4U] |= 1U;
}

static void hostWrite(unsigned offset, uint32_t value)
{
    assert(offset / 4U < 64U);
    if (offset == 0x20U) {
        gHcRegs[offset / 4U] &= ~value;
        return;
    }
    gHcRegs[offset / 4U] = value;
    if (offset == 0x58U && value == 1U) {
        simulateDoorbell0();
    }
}

#include "RootCommands.h"

static inline void touch_unused_ufs_entrypoints(void)
{
    (void)&hostNop;
    (void)&hostScsi;
    (void)&hostQueryRead;
    (void)&hostRead4k;
    (void)&hostSyncCache;
}

} // namespace ufs_mock

// ============================================================================
// 5. Test Cases
// ============================================================================
static void test_sha256_nist_vector(void)
{
    static const uint8_t kExpectedAbc[32] = {
        0xba, 0x78, 0x16, 0xbf, 0x8f, 0x01, 0xcf, 0xea,
        0x41, 0x41, 0x40, 0xde, 0x5d, 0xae, 0x22, 0x23,
        0xb0, 0x03, 0x61, 0xa3, 0x96, 0x17, 0x7a, 0x9c,
        0xb4, 0x10, 0xff, 0x61, 0xf2, 0x00, 0x15, 0xad
    };
    uint8_t digest[32] = {};
    sha256_ref::hash_once("abc", 3U, digest);
    assert(memcmp(digest, kExpectedAbc, 32U) == 0);
}

static void test_cs4k_parallel_identity_and_tamper(void)
{
    const size_t kLimit = (16UL << 20) + 12288UL;
    const uint32_t kSlots16k = uint32_t((kLimit + 16383UL) >> 14);
    const size_t kPages4k = (kLimit + 4095UL) >> 12;
    assert(kSlots16k == 1025U && kPages4k == 4099U);

    uint8_t *fileBuf = static_cast<uint8_t *>(malloc(kLimit));
    assert(fileBuf != nullptr);
    for (size_t i = 0; i < kLimit; ++i) {
        fileBuf[i] = uint8_t((i * 1315423911ULL + (i >> 12) * 37ULL) & 0xffU);
    }

    const size_t cdBytes = sizeof(CS_CodeDirectory) + size_t(kSlots16k) * 32U;
    uint8_t *cdRaw = static_cast<uint8_t *>(calloc(1, cdBytes));
    assert(cdRaw != nullptr);
    auto *cd = reinterpret_cast<CS_CodeDirectory *>(cdRaw);
    cd->version = htonl(0x20400U);
    cd->hashOffset = htonl(uint32_t(sizeof(CS_CodeDirectory)));
    cd->nCodeSlots = htonl(kSlots16k);
    cd->codeLimit = htonl(uint32_t(kLimit));
    cd->hashSize = 32U;
    cd->pageSize = 14U;
    uint8_t *cdHashes = cdRaw + sizeof(CS_CodeDirectory);
    for (uint32_t b = 0; b < kSlots16k; ++b) {
        const size_t off = size_t(b) << 14;
        const size_t len = (kLimit - off) < 16384UL ? (kLimit - off) : 16384UL;
        sha256_ref::hash_once(fileBuf + off, len, cdHashes + size_t(b) * 32U);
    }

    auto makeBlob = [&](cs_blob *b) {
        memset(b, 0, sizeof(*b));
        b->csb_cd = cd;
        b->csb_hashtype = &gSha256HashType;
        b->csb_mem_kaddr = reinterpret_cast<const char *>(cdRaw);
        b->csb_mem_size = cdBytes;
        b->csb_base_offset = 0;
        b->csb_hash_pageshift = 14U;
    };

    // (a) Serial reference (zizhan_cs4k_parallel=0)
    FakeVnode vp{ fileBuf, kLimit, 0U, 0U };
    gBootArgCs4kParallel = 0;
    gBootArgCs4kSerial = -1;
    processor_avail_count = 8U;
    cs_blob serialBlob{};
    makeBlob(&serialBlob);
    assert(test_invoke_cs_native4k_prepare(&vp, &serialBlob, 1) == 0);
    assert(serialBlob.csb_native4k_hashes != nullptr);
    assert(serialBlob.csb_native4k_hash_count == kPages4k);

    // (b) 4-thread parallel fast path (default zizhan_cs4k_parallel=1, 8 CPUs -> 3 helpers + caller = 4 threads)
    vp.nocache_reads = 0U;
    vp.normal_reads = 0U;
    gPeakHelperThreads = 0U;
    gBootArgCs4kParallel = 1;
    cs_blob parBlob{};
    makeBlob(&parBlob);
    assert(test_invoke_cs_native4k_prepare(&vp, &parBlob, 1) == 0);
    assert(parBlob.csb_native4k_hashes != nullptr);
    assert(parBlob.csb_native4k_hash_count == kPages4k);
    assert(vp.nocache_reads == 17U && vp.normal_reads == 0U);
    assert(gPeakHelperThreads == 3U);

    for (unsigned spin = 0; spin < 200U && __atomic_load_n(&gLiveHelperThreads, __ATOMIC_SEQ_CST) != 0U; ++spin) {
        sched_yield();
    }
    assert(__atomic_load_n(&gLiveHelperThreads, __ATOMIC_SEQ_CST) == 0U);
    assert(memcmp(serialBlob.csb_native4k_hashes, parBlob.csb_native4k_hashes, kPages4k * 32U) == 0);

    uint8_t tailPageDigest[32] = {};
    sha256_ref::hash_once(fileBuf + (kPages4k - 1U) * 4096UL, 4096UL, tailPageDigest);
    assert(memcmp(parBlob.csb_native4k_hashes + (kPages4k - 1U) * 32U, tailPageDigest, 32U) == 0);

    // (c) Single-core early boot graceful fallback (processor_avail_count = 1 -> 0 helpers spawned)
    gPeakHelperThreads = 0U;
    processor_avail_count = 1U;
    cs_blob upBlob{};
    makeBlob(&upBlob);
    assert(test_invoke_cs_native4k_prepare(&vp, &upBlob, 0) == 0);
    assert(gPeakHelperThreads == 0U);
    assert(memcmp(serialBlob.csb_native4k_hashes, upBlob.csb_native4k_hashes, kPages4k * 32U) == 0);
    kmem_free(nullptr, reinterpret_cast<vm_offset_t>(const_cast<uint8_t *>(upBlob.csb_native4k_hashes)),
              upBlob.csb_native4k_hashes_size);

    // (d) Single-bit tamper must ALWAYS be rejected with EBADEXEC and publish NULL hashes!
    processor_avail_count = 8U;
    const size_t tamperOffsets[4] = {
        0UL,
        (8UL << 20) + 4097UL,
        (16UL << 20) - 1UL,
        (16UL << 20) + 9001UL
    };
    for (unsigned t = 0; t < 4U; ++t) {
        const size_t pos = tamperOffsets[t];
        const unsigned long badBefore = cs_validate_page_bad_hash;
        fileBuf[pos] ^= 0x01U;
        cs_blob badBlob{};
        makeBlob(&badBlob);
        const int err = test_invoke_cs_native4k_prepare(&vp, &badBlob, 0);
        fileBuf[pos] ^= 0x01U;
        assert(err == EBADEXEC);
        assert(badBlob.csb_native4k_hashes == nullptr);
        assert(badBlob.csb_native4k_hash_count == 0U);
        assert(cs_validate_page_bad_hash > badBefore);
    }

    kmem_free(nullptr, reinterpret_cast<vm_offset_t>(const_cast<uint8_t *>(serialBlob.csb_native4k_hashes)),
              serialBlob.csb_native4k_hashes_size);
    kmem_free(nullptr, reinterpret_cast<vm_offset_t>(const_cast<uint8_t *>(parBlob.csb_native4k_hashes)),
              parBlob.csb_native4k_hashes_size);
    free(cdRaw);
    free(fileBuf);
}

static void test_miniamfi_cache_and_eviction(void)
{
    const char *xmlA = "<plist><dict><key>com.apple.private.allow</key><true/>"
                       "<key>com.apple.security.application-groups</key><array><string>group.one</string></array></dict></plist>";
    const char *xmlB = "<plist><dict><key>other</key><string>val</string></dict></plist>";

    auto buildBlobPayload = [](const char *xml, size_t *outLen) -> uint8_t * {
        const size_t tlen = strlen(xml);
        const size_t total = sizeof(CS_GenericBlob) + tlen;
        uint8_t *buf = static_cast<uint8_t *>(calloc(1, total));
        assert(buf != nullptr);
        memcpy(buf + sizeof(CS_GenericBlob), xml, tlen);
        *outLen = total;
        return buf;
    };

    size_t lenA = 0, lenB = 0;
    uint8_t *payA = buildBlobPayload(xmlA, &lenA);
    uint8_t *payB = buildBlobPayload(xmlB, &lenB);

    cs_blob *blob = static_cast<cs_blob *>(calloc(1, sizeof(cs_blob)));
    assert(blob != nullptr);
    blob->mock_flags = CS_VALID;
    memset(blob->mock_cdhash, 0x11, CS_CDHASH_LEN);
    blob->mock_ent_blob = payA;
    blob->mock_ent_len = lenA;

    proc p{ blob };
    gXmlParseCalls = 0U;
    gBootArgAmfiCache = 1;
    gAmfiCacheCfg = -1;

    for (unsigned i = 0; i < 11U; ++i) {
        assert(miniamfi_entitlement_boolean(&p, "com.apple.private.allow") == KERN_SUCCESS);
        assert(miniamfi_entitlement_string(&p, "com.apple.security.application-groups", "group.one") == KERN_SUCCESS);
    }
    assert(gXmlParseCalls == 1U);

    // Caller mutation of returned OSCollection cannot poison cached dictionary
    void *objOut = nullptr;
    assert(miniamfi_entitlement_object(&p, "com.apple.security.application-groups", &objOut) == KERN_SUCCESS);
    auto *arrCopy = static_cast<OSArray *>(objOut);
    assert(arrCopy != nullptr && arrCopy->getCount() == 1U);
    auto *injected = new OSString("evil.group");
    arrCopy->append(injected);
    injected->release();
    arrCopy->release();
    assert(miniamfi_entitlement_string(&p, "com.apple.security.application-groups", "evil.group") == KERN_NOT_FOUND);

    // Invalid CS_VALID must be rejected
    blob->mock_flags = 0U;
    assert(miniamfi_entitlement_boolean(&p, "com.apple.private.allow") == KERN_NOT_FOUND);
    blob->mock_flags = CS_VALID;

    // Evict on cs_blob_ro_free + address reuse with different cdhash: zero stale privilege
    miniamfi_entitlements_evict_blob(blob);
    memset(blob->mock_cdhash, 0x22, CS_CDHASH_LEN);
    blob->mock_ent_blob = payB;
    blob->mock_ent_len = lenB;
    assert(miniamfi_entitlement_boolean(&p, "com.apple.private.allow") == KERN_NOT_FOUND);
    assert(gXmlParseCalls == 2U);

    // Fallback zizhan_amfi_cache=0 bypasses cache cleanly
    gBootArgAmfiCache = 0;
    gAmfiCacheCfg = -1;
    blob->mock_ent_blob = payA;
    blob->mock_ent_len = lenA;
    const uint32_t parsesBefore = gXmlParseCalls;
    assert(miniamfi_entitlement_boolean(&p, "com.apple.private.allow") == KERN_SUCCESS);
    assert(miniamfi_entitlement_boolean(&p, "com.apple.private.allow") == KERN_SUCCESS);
    assert(gXmlParseCalls == parsesBefore + 2U);

    miniamfi_entitlements_evict_blob(blob);
    free(blob);
    free(payA);
    free(payB);
}

static void test_ufs_dual_prdt_and_fallback(void)
{
    using namespace ufs_mock;
    touch_unused_ufs_entrypoints();
    static_assert(kDataMax == 524288U, "512 KiB UFS max payload");
    static_assert(kPrdtMaxEntries == 2U && kPrdtSegmentMax == 262144U, "2 x 256 KiB PRDT");

    uint32_t prd[8] = {};
    uint32_t cnt = 99U;
    const uint64_t basePhys = 0x90000000ULL;
    const uint32_t cap64 = 0x01000000U;

    assert(ufsBuildPrdt(basePhys, 0U, 0U, kDataMax, cap64, prd, &cnt) && cnt == 0U);
    assert(ufsBuildPrdt(basePhys, 0U, 131072U, kDataMax, cap64, prd, &cnt) && cnt == 1U);
    assert(prd[0] == uint32_t(basePhys + kDataOffset) && prd[3] == 131071U);
    assert(ufsBuildPrdt(basePhys, 0U, 262144U, kDataMax, cap64, prd, &cnt) && cnt == 1U);
    assert(prd[3] == 0x3ffffU && prd[4] == 0U && prd[7] == 0U);
    assert(ufsBuildPrdt(basePhys, 0U, 524288U, kDataMax, cap64, prd, &cnt) && cnt == 2U);
    assert(prd[0] == uint32_t(basePhys + kDataOffset) && prd[3] == 0x3ffffU);
    assert(prd[4] == uint32_t(basePhys + kDataOffset + 262144U) && prd[7] == 0x3ffffU);

    assert(!ufsBuildPrdt(basePhys + 4ULL, 0U, 4096U, kDataMax, cap64, prd, &cnt));
    assert(!ufsBuildPrdt(basePhys, 2048U, 4096U, kDataMax, cap64, prd, &cnt));
    assert(!ufsBuildPrdt(basePhys, 0U, 4098U, kDataMax, cap64, prd, &cnt));
    assert(!ufsBuildPrdt(basePhys, 0U, 524288U + 4096U, kDataMax, cap64, prd, &cnt));
    assert(!ufsBuildPrdt(basePhys, 262144U, 300000U, kDataMax, cap64, prd, &cnt));
    assert(!ufsBuildPrdt(0x100000000ULL, 0U, 4096U, kDataMax, 0U, prd, &cnt));
    assert(ufsBuildPrdt(0x100000000ULL, 0U, 524288U, kDataMax, cap64, prd, &cnt) && cnt == 2U);

    void *alignedDma = nullptr;
    assert(posix_memalign(&alignedDma, 4096U, kDmaBytes) == 0);
    memset(alignedDma, 0, kDmaBytes);
    IOLock dummyLock = 0;
    gHost.virt = static_cast<uint8_t *>(alignedDma);
    gHost.phys = 0x88000000ULL;
    gHost.blocks = sizeof(gFakeDisk) / 4096U;
    gHost.lock = &dummyLock;
    gHost.ready = true;
    gHost.poisoned = false;
    gHost.writable = true;
    gRootDiagnostic.cap = cap64;

    const size_t kPatternBytes = 524288U;
    uint8_t *pattern = static_cast<uint8_t *>(malloc(kPatternBytes));
    assert(pattern != nullptr);
    for (size_t i = 0; i < kPatternBytes; ++i) {
        pattern[i] = uint8_t((i * 73U + (i >> 9) * 19U) & 0xffU);
    }

    ufsSetTestMaxKib(-1);
    gCmdLogCount = 0U;
    memcpy(gHost.virt + kDataOffset, pattern, kPatternBytes);
    assert(hostWrite4kLocked(0U, 16ULL, 128U) == kIOReturnSuccess);
    assert(gCmdLogCount == 1U && gCmdLog[0].opcode == 0x2aU && gCmdLog[0].prdt_count == 2U);
    assert(gCmdLog[0].prd_bytes[0] == 262144U && gCmdLog[0].prd_bytes[1] == 262144U);

    ufsSetTestMaxKib(128);
    gCmdLogCount = 0U;
    memset(gHost.virt + kDataOffset, 0, kPatternBytes);
    assert(hostRead4kLocked(0U, 16ULL, 128U) == kIOReturnSuccess);
    assert(gCmdLogCount == 4U);
    for (unsigned i = 0; i < 4U; ++i) {
        assert(gCmdLog[i].opcode == 0x28U && gCmdLog[i].prdt_count == 1U && gCmdLog[i].total_bytes == 131072U);
    }
    assert(memcmp(gHost.virt + kDataOffset, pattern, kPatternBytes) == 0);
    free(pattern);
    free(alignedDma);
}

static int mock_bt_uart_tx(void *ctx, const uint8_t *data, unsigned len)
{
    uint8_t *last = static_cast<uint8_t *>(ctx);
    if (len > 0U) {
        *last = data[len - 1U];
    }
    return int(len);
}

static void test_bt_ibs_backoff_and_tx_wake(void)
{
    assert(zizhan_bt_ibs_backoff_ms(0, 0U, 0U, 0U, 0U, 1) == 0U);
    assert(zizhan_bt_ibs_backoff_ms(0, 1U, 0U, 0U, 0U, 1) == 20U);
    assert(zizhan_bt_ibs_backoff_ms(0, 1U, 0U, 0U, 0U, 0) == 25U);
    assert(zizhan_bt_ibs_backoff_ms(0, 1U, 0U, 0U, 4U, 1) == 0U);
    assert(zizhan_bt_ibs_backoff_ms(0, 1U, 2U, 0U, 0U, 1) == 0U);
    assert(zizhan_bt_ibs_backoff_ms(0, 1U, 0U, 1U, 0U, 1) == 0U);
    assert(zizhan_bt_ibs_backoff_ms(1, 1U, 0U, 0U, 0U, 1) == 0U);

    uint8_t ring[16] = {};
    volatile uint32_t head = 0U, tail = 0U, waiter = 1U;
    volatile uint8_t was_full = 0U;
    int wake = 0;
    const uint8_t pkt[4] = { 0x01, 0x03, 0x0c, 0x00 };
    assert(zizhan_bt_tx_ring_enqueue(ring, 16U, &head, &tail, &was_full, &waiter, pkt, 4U, &wake) == 4);
    assert(wake == 1 && head == 4U);
    waiter = 0U;
    assert(zizhan_bt_tx_ring_enqueue(ring, 16U, &head, &tail, &was_full, &waiter, pkt, 4U, &wake) == 4);
    assert(wake == 0 && head == 8U);

    ZizhanBtIbs ibs{};
    uint8_t out[16] = {}, tx_last = 0U;
    const uint8_t sleep_ind = 0xfeU;
    assert(zizhan_bt_ibs_rx(&ibs, mock_bt_uart_tx, &tx_last, &sleep_ind, 1U, out) == 0U);
    assert(ibs.asleep == 1U && zizhan_bt_ibs_backoff_ms(0, ibs.asleep, ibs.hdr_len, 0U, 0U, 1) == 20U);
    const uint8_t wake_ind = 0xfdU;
    assert(zizhan_bt_ibs_rx(&ibs, mock_bt_uart_tx, &tx_last, &wake_ind, 1U, out) == 0U);
    assert(ibs.asleep == 0U && tx_last == 0xfcU);
    assert(zizhan_bt_ibs_backoff_ms(0, ibs.asleep, ibs.hdr_len, 0U, 0U, 1) == 0U);
}

static void test_cpu_l3_tail_window_policy(void)
{
    static const unsigned kL3Lut[16] = {
        300000U, 403200U, 518400U, 614400U,
        729600U, 844800U, 960000U, 1075200U,
        1190400U, 1305600U, 1420800U, 1516800U,
        1593600U, 1689600U, 1747200U, 1804800U
    };
    assert(zizhan_l3_resolve_mode(3U, 0U) == 3U);
    assert(zizhan_l3_resolve_mode(3U, 1U) == 1U);

    assert(zizhan_l3_adaptive_row(kL3Lut, 16U, 3U, true, 0ULL, 0U, 200U, false, false) == 15U);
    assert(zizhan_l3_adaptive_row(kL3Lut, 16U, 15U, false, 400ULL, 5U, 200U, false, false) == 15U);
    assert(zizhan_l3_adaptive_row(kL3Lut, 16U, 15U, false, 800ULL, 5U, 200U, false, false) == 15U);
    assert(zizhan_l3_adaptive_row(kL3Lut, 16U, 3U, false, 5000ULL, 30U, 500U, false, false) == 15U);

    unsigned cur = 15U;
    cur = zizhan_l3_adaptive_row(kL3Lut, 16U, cur, false, 1200ULL, 4U, 200U, false, false);
    assert(cur == 11U);
    cur = zizhan_l3_adaptive_row(kL3Lut, 16U, cur, false, 1232ULL, 4U, 200U, false, false);
    assert(cur == 7U);
    cur = zizhan_l3_adaptive_row(kL3Lut, 16U, cur, false, 1264ULL, 4U, 200U, false, false);
    assert(cur == 3U && kL3Lut[cur] == 614400U);
    cur = zizhan_l3_adaptive_row(kL3Lut, 16U, cur, false, 2000ULL, 2U, 200U, false, false);
    assert(cur == 3U);

    assert(zizhan_l3_adaptive_row(kL3Lut, 16U, 3U, false, 2000ULL, 2U, 200U, true, false) == 0U);
    const unsigned therm = zizhan_l3_adaptive_row(kL3Lut, 16U, 15U, true, 10ULL, 90U, 500U, false, true);
    assert(therm < 15U && kL3Lut[therm] >= 902400U);

    assert(zizhan_cpu_policy_wait_ms(0, 1) == 32U);
    assert(zizhan_cpu_policy_wait_ms(0, 0) == 100U);
    assert(zizhan_cpu_policy_wait_ms(1, 1) == 8U);
}

namespace {
struct MockVrrBus {
    uint32_t lease_state;
    int switch_rc;
    bool may_release;
    uint32_t hw_hz;
};
static bool mock_vrr_try(uint32_t owner, void *ctx)
{
    auto *b = static_cast<MockVrrBus *>(ctx);
    return pong_dsi_lease_try(&b->lease_state, owner);
}
static bool mock_vrr_rel(uint32_t owner, void *ctx)
{
    auto *b = static_cast<MockVrrBus *>(ctx);
    return pong_dsi_lease_release(&b->lease_state, owner);
}
static int mock_vrr_switch(uint32_t target_hz, bool *out_may_rel, void *ctx)
{
    auto *b = static_cast<MockVrrBus *>(ctx);
    *out_may_rel = b->may_release;
    if (b->switch_rc == 0 && b->may_release) {
        b->hw_hz = target_hz;
    }
    return b->switch_rc;
}
} // namespace

static void test_vrr_state_machine_and_lease(void)
{
    assert(ZIZHAN_VRR_DEFAULT_ENABLED == 0U);
    ZizhanVrrState offSt{};
    zizhan_vrr_init(&offSt, ZIZHAN_VRR_DEFAULT_ENABLED, 120U, 100000ULL, 0U);
    assert(zizhan_vrr_decide(&offSt, 900000ULL, 0U, 1, 0, 0) == ZIZHAN_VRR_ACT_NONE);
    assert(zizhan_vrr_next_sleep_ms(&offSt, 900000ULL, 1, 0) == 0U);

    ZizhanVrrState st{};
    MockVrrBus bus{ 0U, 0, true, 120U };
    zizhan_vrr_init(&st, 1U, 120U, 100000ULL, 10U);
    assert(zizhan_vrr_decide(&st, 699999ULL, 10U, 1, 0, 0) == ZIZHAN_VRR_ACT_NONE);
    assert(zizhan_vrr_decide(&st, 700000ULL, 10U, 1, 0, 1) == ZIZHAN_VRR_ACT_NONE);
    const ZizhanVrrAction a60 = zizhan_vrr_decide(&st, 700000ULL, 10U, 1, 0, 0);
    assert(a60 == ZIZHAN_VRR_ACT_TO_60);
    assert(zizhan_vrr_execute_leased(&st, a60, 700000ULL, mock_vrr_try, mock_vrr_rel, mock_vrr_switch, &bus) == ZIZHAN_VRR_EXEC_OK);
    assert(st.cur_hz == 60U && bus.hw_hz == 60U && bus.lease_state == 0U);

    assert(pong_dsi_lease_try(&bus.lease_state, PongDsiBacklight));
    const ZizhanVrrAction a120 = zizhan_vrr_decide(&st, 710000ULL, 11U, 1, 0, 0);
    assert(a120 == ZIZHAN_VRR_ACT_TO_120);
    assert(zizhan_vrr_execute_leased(&st, a120, 710000ULL, mock_vrr_try, mock_vrr_rel, mock_vrr_switch, &bus) == ZIZHAN_VRR_EXEC_LEASE_BUSY);
    assert(st.cur_hz == 60U && st.lease_skips == 1ULL);
    assert(zizhan_vrr_next_sleep_ms(&st, 710000ULL, 1, 0) == 16U);
    assert(pong_dsi_lease_release(&bus.lease_state, PongDsiBacklight));

    const ZizhanVrrAction retry120 = zizhan_vrr_decide(&st, 726000ULL, 11U, 1, 0, 0);
    assert(retry120 == ZIZHAN_VRR_ACT_TO_120);
    assert(zizhan_vrr_execute_leased(&st, retry120, 726000ULL, mock_vrr_try, mock_vrr_rel, mock_vrr_switch, &bus) == ZIZHAN_VRR_EXEC_OK);
    assert(st.cur_hz == 120U && bus.hw_hz == 120U);

    assert(zizhan_vrr_execute_leased(&st, zizhan_vrr_decide(&st, 1400000ULL, 11U, 1, 0, 0),
                                     1400000ULL, mock_vrr_try, mock_vrr_rel, mock_vrr_switch, &bus) == ZIZHAN_VRR_EXEC_OK);
    assert(st.cur_hz == 60U);
    assert(zizhan_vrr_note_frame(&st, 1500000ULL) == 0);
    assert(zizhan_vrr_note_frame(&st, 1508333ULL) == 0);
    assert(zizhan_vrr_note_frame(&st, 1516666ULL) == 1);
    assert(zizhan_vrr_decide(&st, 1516700ULL, 11U, 1, 0, 0) == ZIZHAN_VRR_ACT_TO_120);

    assert(zizhan_vrr_next_sleep_ms(&st, 1520000ULL, 0, 0) == 0U);
    assert(zizhan_vrr_next_sleep_ms(&st, 1520000ULL, 1, 1) == 0U);

    bus.may_release = false;
    assert(zizhan_vrr_execute_leased(&st, ZIZHAN_VRR_ACT_TO_120, 1520000ULL,
                                     mock_vrr_try, mock_vrr_rel, mock_vrr_switch, &bus) == ZIZHAN_VRR_EXEC_RETAINED_QUARANTINE);
    assert(st.quarantined == 1U && bus.lease_state == PongDsiTiming);
}

static void test_slpi_hash_and_sensor_poll(void)
{
    auto *fs = static_cast<zizhan_slpi_std::Fs *>(calloc(1, sizeof(zizhan_slpi_std::Fs)));
    assert(fs != nullptr);
    const int idx = zizhan_slpi_std::add(*fs, "/vendor/etc/sensors/config/lsm6dso_0.json", false);
    assert(idx >= 0);
    assert(fs->nodes[idx].hash == zizhan_slpi_std::hashPath("/vendor/etc/sensors/config/lsm6dso_0.json"));
    assert(zizhan_slpi_std::find(*fs, "/vendor/etc/sensors/config/lsm6dso_0.json") == idx);
    assert(zizhan_slpi_std::find(*fs, "/vendor/etc/sensors/config/nonexistent.json") < 0);
    free(fs);

    zizhan_slpi_sensors::QuiesceState q{};
    assert(zizhan_slpi_sensors::poll_sleep_ms(q, true) == 1U);
    assert(zizhan_slpi_sensors::poll_sleep_ms(q, false) == 25U);
    q.quiesced = true;
    assert(zizhan_slpi_sensors::poll_sleep_ms(q, false) == 250U);
}

static void test_du301_clock_wrap_and_policy_boundaries(void)
{
    /* 1. BT IBS backoff & CPU policy boundary invariants */
    assert(zizhan_bt_ibs_backoff_ms(0, 1, 0, 0, 0, 1) >= 1U);
    assert(zizhan_bt_ibs_backoff_ms(1, 0, 0, 0, 0, 0) == 0U);
    assert(zizhan_cpu_policy_wait_ms(0, 1) >= zizhan_cpu_policy_wait_ms(1, 1));

    /* 2. VRR decide safety under large/near-wrap monotonic timestamps */
    ZizhanVrrState st{};
    zizhan_vrr_init(&st, 1U, 120U, UINT64_MAX - 100000ULL, 5U);
    assert(zizhan_vrr_decide(&st, UINT64_MAX - 50000ULL, 5U, 1, 0, 0) == ZIZHAN_VRR_ACT_NONE);
    assert(zizhan_vrr_decide(&st, UINT64_MAX - 200000ULL, 5U, 1, 0, 0) == ZIZHAN_VRR_ACT_NONE);
    assert(zizhan_vrr_next_sleep_ms(&st, UINT64_MAX - 50000ULL, 1, 0) > 0U);

    /* 3. SLPI quiesce clock-rewind immunity (DU-297) */
    zizhan_slpi_sensors::QuiesceState q{};
    assert(zizhan_slpi_sensors::step_quiesce(q, true, 0, 5000ULL) == zizhan_slpi_sensors::QuiesceAction::None);
    assert(zizhan_slpi_sensors::step_quiesce(q, true, 0, 4200ULL) == zizhan_slpi_sensors::QuiesceAction::None);
    assert(!q.quiesced && q.pauses == 0U);
    assert(zizhan_slpi_sensors::step_quiesce(q, true, 0, 4700ULL) == zizhan_slpi_sensors::QuiesceAction::Pause);
    assert(q.quiesced && q.pauses == 1U);
}

int main(void)
{
    test_sha256_nist_vector();
    test_cs4k_parallel_identity_and_tamper();
    test_miniamfi_cache_and_eviction();
    test_ufs_dual_prdt_and_fallback();
    test_bt_ibs_backoff_and_tx_wake();
    test_cpu_l3_tail_window_policy();
    test_vrr_state_machine_and_lease();
    test_slpi_hash_and_sensor_poll();
    test_du301_clock_wrap_and_policy_boundaries();
    puts("PASS perf02b-boot-power");
    return 0;
}
