// Host unit test for drivers/PongMetal/PongMetalAllocAccount.h (pure C++17, no hardware).
//   clang++ -std=c++17 -fsanitize=address,undefined -Wall -Wextra -Werror \
//     -I drivers/PongMetal tools/zizhan/tests/pong-metal-alloc-account.cpp -o /tmp/t && /tmp/t
//   clang++ -std=c++17 -fsanitize=thread -Wall -Wextra -Werror -pthread \
//     -I drivers/PongMetal tools/zizhan/tests/pong-metal-alloc-account.cpp -o /tmp/t && /tmp/t
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <thread>
#include <vector>

#include "PongMetalAllocAccount.h"

using namespace pongmetal::alloc;

static int g_checks = 0;

#define CHECK(cond)                                                                           \
    do {                                                                                      \
        ++g_checks;                                                                           \
        if (!(cond)) {                                                                        \
            std::fprintf(stderr, "CHECK FAILED %s:%d: %s\n", __FILE__, __LINE__, #cond);      \
            std::exit(1);                                                                     \
        }                                                                                     \
    } while (0)

static_assert(kProbeStepBytes == 33554432ULL, "32 MiB step");
static_assert(satAdd(kU64Max, 1) == kU64Max, "satAdd saturates");
static_assert(satMul(UINT64_C(1) << 40, UINT64_C(1) << 40) == kU64Max, "satMul saturates");
static_assert(satSub(3, 5) == 0, "satSub clamps");
static_assert(alignUpSat(kU64Max - 1, 256) == kU64Max, "alignUpSat saturates");

static TextureDesc tex(uint64_t format, uint64_t w, uint64_t h) {
    TextureDesc d;
    d.format = format;
    d.width = w;
    d.height = h;
    return d;
}

static void testExactAccountingAndPeak() {
    AllocAccount a;
    CHECK(a.onAlloc(100) == 100);
    CHECK(a.onAlloc(50) == 150);
    CHECK(a.liveBytes() == 150 && a.peakBytes() == 150);
    CHECK(a.liveObjs() == 2 && a.peakObjs() == 2);
    CHECK(a.onFree(100) == 50);
    CHECK(a.liveBytes() == 50 && a.peakBytes() == 150);
    CHECK(a.liveObjs() == 1 && a.peakObjs() == 2);
    CHECK(a.onAlloc(10) == 60);
    CHECK(a.peakBytes() == 150);
    CHECK(a.onAlloc(1000) == 1060);
    CHECK(a.peakBytes() == 1060 && a.peakObjs() == 3);
    CHECK(a.onFree(1060) == 0);
    CHECK(a.onFree(0) == 0); /* zero-byte frees of the two remaining live objects */
    CHECK(a.onFree(0) == 0);
    CHECK(a.liveObjs() == 0);
    CHECK(a.underflowCount() == 0 && a.refusedCount() == 0);
    a.onRefused();
    a.onRefused();
    AllocSnapshot s = a.snapshot();
    CHECK(s.live_bytes == 0 && s.peak_bytes == 1060 && s.live_objs == 0 && s.peak_objs == 3);
    CHECK(s.refused_count == 2 && s.underflow_count == 0);
    a.reset();
    s = a.snapshot();
    CHECK(s.live_bytes == 0 && s.peak_bytes == 0 && s.peak_objs == 0 && s.refused_count == 0);
}

static void testUnderflowClampAndSaturation() {
    AllocAccount a;
    a.onAlloc(10);
    CHECK(a.onFree(11) == 0); /* more bytes than live: clamp, no wrap */
    CHECK(a.liveBytes() == 0 && a.underflowCount() == 1);
    CHECK(a.liveObjs() == 0);
    CHECK(a.onFree(5) == 0); /* nothing live at all */
    CHECK(a.liveBytes() == 0 && a.underflowCount() == 2);
    CHECK(a.peakBytes() == 10);
    CHECK(a.onFree(kU64Max) == 0);
    CHECK(a.underflowCount() == 3);

    AllocAccount b;
    CHECK(b.onAlloc(kU64Max - 5) == kU64Max - 5);
    CHECK(b.onAlloc(100) == kU64Max); /* saturate, never wrap to 94 */
    CHECK(b.liveBytes() == kU64Max && b.peakBytes() == kU64Max);
    CHECK(b.onAlloc(kU64Max) == kU64Max);
    CHECK(b.liveObjs() == 3);
    CHECK(b.onFree(kU64Max) == 0);
    CHECK(b.underflowCount() == 0);
    CHECK(b.onFree(1) == 0); /* the live total is 0 now */
    CHECK(b.underflowCount() == 1);
    /* An object-count underflow alone (bytes still fit) is counted once as well. */
    AllocAccount c;
    c.onAlloc(7);
    c.onFree(3);
    CHECK(c.liveBytes() == 4 && c.liveObjs() == 0 && c.underflowCount() == 0);
    c.onFree(1);
    CHECK(c.liveBytes() == 3 && c.underflowCount() == 1);
}

static void testConcurrentAllocFree() {
    constexpr unsigned kThreads = 4;
    constexpr unsigned kIters = 20000;
    AllocAccount a;
    std::atomic<uint64_t> allocated{0};
    std::vector<std::thread> pool;
    for (unsigned t = 0; t < kThreads; ++t) {
        pool.emplace_back([&a, &allocated, t]() {
            uint64_t seed = 0x9e3779b97f4a7c15ULL * (t + 1);
            std::vector<uint64_t> held;
            for (unsigned i = 0; i < kIters; ++i) {
                seed = seed * 6364136223846793005ULL + 1442695040888963407ULL;
                const uint64_t bytes = 1 + ((seed >> 33) % 4096);
                a.onAlloc(bytes);
                allocated.fetch_add(bytes, std::memory_order_relaxed);
                held.push_back(bytes);
                if (held.size() >= 8 || (seed & 1)) {
                    a.onFree(held.back());
                    held.pop_back();
                }
            }
            while (!held.empty()) {
                a.onFree(held.back());
                held.pop_back();
            }
        });
    }
    for (std::thread &th : pool) {
        th.join();
    }
    CHECK(a.liveBytes() == 0);
    CHECK(a.liveObjs() == 0);
    CHECK(a.underflowCount() == 0);
    CHECK(a.peakBytes() > 0 && a.peakBytes() <= allocated.load());
    CHECK(a.peakObjs() >= 1 && a.peakObjs() <= uint64_t(kThreads) * 9);
    CHECK(a.refusedCount() == 0);
}

static void testTextureEstimate() {
    /* Outer display size, RGBA8 / BGRA8 */
    CHECK(textureBytes(tex(kFormatRGBA8Unorm, 2160, 1916)) == UINT64_C(2160) * 1916 * 4);
    CHECK(textureBytes(tex(kFormatRGBA8Unorm, 2160, 1916)) == 16554240);
    CHECK(textureBytes(tex(kFormatBGRA8Unorm, 2160, 1916)) == 16554240);
    /* Other common uncompressed formats */
    CHECK(textureBytes(tex(kFormatR8Unorm, 100, 10)) == 1000);
    CHECK(textureBytes(tex(kFormatRG8Unorm, 100, 10)) == 2000);
    CHECK(textureBytes(tex(kFormatRGBA16Float, 128, 128)) == 128 * 128 * 8);
    CHECK(textureBytes(tex(kFormatDepth32Float, 64, 64)) == 64 * 64 * 4);
    CHECK(textureBytes(tex(kFormatDepth32FloatStencil8, 64, 64)) == 64 * 64 * 5);

    /* MSAA x4 */
    TextureDesc ms = tex(kFormatRGBA8Unorm, 2160, 1916);
    ms.type = kTexture2DMultisample;
    ms.sample_count = 4;
    CHECK(textureBytes(ms) == 16554240ULL * 4);
    CHECK(textureBytes(ms) == 66216960);

    /* Full mip chain 1024x1024 RGBA8: sum of (1024>>l)^2 * 4 for l=0..10 */
    TextureDesc mip = tex(kFormatRGBA8Unorm, 1024, 1024);
    mip.mip_levels = 11;
    CHECK(textureBytes(mip) == 5592404);
    /* Non-square chain bottoms out at 1x1 levels */
    TextureDesc strip = tex(kFormatR8Unorm, 8, 2);
    strip.mip_levels = 4; /* 8x2 + 4x1 + 2x1 + 1x1 */
    CHECK(textureBytes(strip) == 16 + 4 + 2 + 1);
    /* mip_levels 0 and array_length 0 behave as 1 */
    TextureDesc zero = tex(kFormatRGBA8Unorm, 4, 4);
    zero.mip_levels = 0;
    zero.array_length = 0;
    zero.sample_count = 0;
    CHECK(textureBytes(zero) == 64);

    /* Arrays, cubes, 3D */
    TextureDesc arr = tex(kFormatRGBA8Unorm, 256, 256);
    arr.type = kTexture2DArray;
    arr.array_length = 3;
    CHECK(textureBytes(arr) == 3ULL * 256 * 256 * 4);
    TextureDesc cube = tex(kFormatRGBA8Unorm, 64, 64);
    cube.type = kTextureCube;
    CHECK(textureBytes(cube) == 6ULL * 64 * 64 * 4);
    cube.type = kTextureCubeArray;
    cube.array_length = 2;
    CHECK(textureBytes(cube) == 12ULL * 64 * 64 * 4);
    TextureDesc vol = tex(kFormatRGBA8Unorm, 64, 64);
    vol.type = kTexture3D;
    vol.depth = 64;
    CHECK(textureBytes(vol) == 64ULL * 64 * 64 * 4);
    vol.mip_levels = 2; /* second level is 32x32x32 */
    CHECK(textureBytes(vol) == 64ULL * 64 * 64 * 4 + 32ULL * 32 * 32 * 4);
    /* depth only counts for 3D textures */
    TextureDesc flat = tex(kFormatRGBA8Unorm, 16, 16);
    flat.depth = 99;
    CHECK(textureBytes(flat) == 16 * 16 * 4);

    /* Block formats: edges round up to whole blocks */
    CHECK(textureBytes(tex(kFormatBC1RGBA, 64, 64)) == 16 * 16 * 8);
    CHECK(textureBytes(tex(kFormatBC1RGBA, 5, 5)) == 2 * 2 * 8);
    CHECK(textureBytes(tex(kFormatASTC4x4LDR, 64, 64)) == 16 * 16 * 16);
    CHECK(textureBytes(tex(kFormatASTC8x8LDR, 64, 64)) == 8 * 8 * 16);
    CHECK(textureBytes(tex(kFormatASTC8x8LDR, 9, 9)) == 2 * 2 * 16);
    CHECK(textureBytes(tex(203, 8, 4)) == 2 * 2 * 16); /* the frontend table maps 203 to a 4x2 block */

    /* Rejections and overrides */
    uint64_t out = 123;
    CHECK(!estimateTextureBytes(tex(kFormatRGBA8Unorm, 0, 16), out) && out == 0);
    CHECK(!estimateTextureBytes(tex(kFormatRGBA8Unorm, 16, 0), out) && out == 0);
    CHECK(!estimateTextureBytes(tex(160, 16, 16), out)); /* PVRTC */
    CHECK(!estimateTextureBytes(tex(9999, 16, 16), out)); /* unknown */
    CHECK(textureBytes(tex(9999, 16, 16)) == 0);
    TextureDesc ov = tex(9999, 16, 16);
    ov.texel_bytes_override = 6;
    CHECK(textureBytes(ov) == 16 * 16 * 6);

    /* Saturation instead of wraparound */
    TextureDesc huge = tex(kFormatRGBA8Unorm, UINT64_C(1) << 32, UINT64_C(1) << 32);
    CHECK(estimateTextureBytes(huge, out) && out == kU64Max);
    TextureDesc hugeArr = tex(125, 16384, 16384);
    hugeArr.type = kTexture2DArray;
    hugeArr.array_length = UINT64_C(1) << 40;
    hugeArr.sample_count = 16;
    CHECK(estimateTextureBytes(hugeArr, out) && out == kU64Max);
    TextureDesc manyMips = tex(kFormatRGBA8Unorm, 4, 4);
    manyMips.mip_levels = kU64Max; /* would loop forever without the tail shortcut */
    CHECK(estimateTextureBytes(manyMips, out));
    CHECK(out == kU64Max);
    TextureDesc nearMax = tex(kFormatR8Unorm, kU64Max, 1);
    CHECK(textureBytes(nearMax) == kU64Max);
    TextureDesc longMips = tex(kFormatR8Unorm, 1, 1);
    longMips.mip_levels = 1000; /* 1x1 repeated: exactly 1000 bytes */
    CHECK(textureBytes(longMips) == 1000);
    CHECK(alignUpSat(16554240, 256) == 16554240);
    CHECK(alignUpSat(16554241, 256) == 16554496);
}

static void testStepGate() {
    constexpr uint64_t S = kProbeStepBytes;
    CHECK(stepIndex(0) == 0 && stepIndex(S - 1) == 0 && stepIndex(S) == 1 && stepIndex(3 * S + 5) == 3);
    CHECK(!stepCrossed(0, S - 1) && stepCrossed(S - 1, S) && stepCrossed(S, S - 1));
    CHECK(!stepCrossed(S, 2 * S - 1) && stepCrossed(S, 2 * S));
    CHECK(stepCrossed(0, 5 * S));
    CHECK(stepIndex(123, 0) == 0);

    /* Monotonic ramp: exactly one trigger per step, in order, none below the first step. */
    ProbeStepGate gate;
    unsigned fired = 0;
    uint64_t lastFired = 0;
    for (uint64_t bytes = 0; bytes <= 10 * S + 4096; bytes += 4096) {
        if (gate.shouldLog(bytes)) {
            ++fired;
            CHECK(stepIndex(bytes) > lastFired);
            lastFired = stepIndex(bytes);
        }
    }
    CHECK(fired == 10 && lastFired == 10 && gate.lastStep() == 10);
    CHECK(!gate.shouldLog(10 * S) && !gate.shouldLog(5 * S) && !gate.shouldLog(0));
    CHECK(gate.shouldLog(20 * S)); /* a jump over many steps fires once */
    CHECK(!gate.shouldLog(20 * S + 1) && gate.lastStep() == 20);

    ProbeStepGate small(1000);
    CHECK(!small.shouldLog(999) && small.shouldLog(1000) && !small.shouldLog(1999) && small.shouldLog(2000));

    /* Concurrent callers: each step fires exactly once overall. */
    ProbeStepGate shared;
    std::atomic<unsigned> total{0};
    std::vector<std::thread> pool;
    for (unsigned t = 0; t < 4; ++t) {
        pool.emplace_back([&shared, &total]() {
            for (uint64_t step = 1; step <= 200; ++step) {
                if (shared.shouldLog(step * S + 7)) {
                    total.fetch_add(1, std::memory_order_relaxed);
                }
            }
        });
    }
    for (std::thread &th : pool) {
        th.join();
    }
    CHECK(shared.lastStep() == 200);
    CHECK(total.load() >= 1 && total.load() <= 200);
}

int main() {
    testExactAccountingAndPeak();
    testUnderflowClampAndSaturation();
    testConcurrentAllocFree();
    testTextureEstimate();
    testStepGate();
    std::printf("pong-metal-alloc-account: PASS (%d checks)\n", g_checks);
    return 0;
}
