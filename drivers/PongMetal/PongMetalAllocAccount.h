/* SPDX-License-Identifier: MIT */
/* Header-only allocation accounting for the PongMetal frontend (Host Task #34, Top-2).
 *
 * C++17, no Objective-C / Foundation dependency, so the same header compiles into
 * NativeBridgeMetalFrontend.mm and into the plain host unit test
 * tools/zizhan/tests/pong-metal-alloc-account.cpp (ASan/UBSan/TSan).
 *
 * Contents
 *  - AllocAccount: lock-free live/peak bytes + objects, refused and underflow counters.
 *    Adds saturate at UINT64_MAX; a free larger than the live total clamps to 0 and is
 *    counted in underflow_count, never wrapping around.
 *  - estimateTextureBytes(): pure texture byte estimate using the NBBlockShape convention
 *    of NativeBridgeMetalFrontend.mm (rows of texels or compressed blocks, every mip level
 *    one after another, depth images of a 3D level, cube = 6 slices), plus sampleCount.
 *    Every multiplication and addition saturates.
 *  - ProbeStepGate / stepCrossed(): 32 MiB staircase trigger that throttles the diagnostic
 *    log of the default-off `zizhan_metal_alloc_probe=1` boot argument.
 *
 * Nothing here talks to hardware, allocates memory or logs by itself. */
#pragma once

#include <atomic>
#include <cstdint>
#include <limits>

namespace pongmetal {
namespace alloc {

constexpr uint64_t kU64Max = std::numeric_limits<uint64_t>::max();
/* Staircase for the zizhan_metal_alloc_probe diagnostic log. */
constexpr uint64_t kProbeStepBytes = UINT64_C(32) << 20;

constexpr uint64_t satAdd(uint64_t a, uint64_t b) {
    return a > kU64Max - b ? kU64Max : a + b;
}

constexpr uint64_t satMul(uint64_t a, uint64_t b) {
    if (a == 0 || b == 0) {
        return 0;
    }
    return a > kU64Max / b ? kU64Max : a * b;
}

constexpr uint64_t satSub(uint64_t a, uint64_t b) {
    return a > b ? a - b : 0;
}

constexpr uint64_t alignUpSat(uint64_t value, uint64_t alignment) {
    if (alignment == 0) {
        return value;
    }
    const uint64_t rem = value % alignment;
    return rem == 0 ? value : satAdd(value, alignment - rem);
}

/* ------------------------------------------------------------------ accounting */

struct AllocSnapshot {
    uint64_t live_bytes;
    uint64_t peak_bytes;
    uint64_t live_objs;
    uint64_t peak_objs;
    uint64_t refused_count;
    uint64_t underflow_count;
};

class AllocAccount {
public:
    /* Returns the live byte total after the add. */
    uint64_t onAlloc(uint64_t bytes) {
        const uint64_t live = addSaturating(live_bytes_, bytes);
        raiseMax(peak_bytes_, live);
        const uint64_t objs = addSaturating(live_objs_, 1);
        raiseMax(peak_objs_, objs);
        return live;
    }

    /* Returns the live byte total after the subtract. Freeing more than is live (or
     * freeing with no live object) clamps at 0 and bumps underflow_count once. */
    uint64_t onFree(uint64_t bytes) {
        bool under = false;
        const uint64_t live = subClamped(live_bytes_, bytes, under);
        bool objUnder = false;
        subClamped(live_objs_, 1, objUnder);
        if (under || objUnder) {
            underflow_count_.fetch_add(1, std::memory_order_relaxed);
        }
        return live;
    }

    /* An allocation the guard declined (never reached onAlloc). */
    void onRefused() { refused_count_.fetch_add(1, std::memory_order_relaxed); }

    uint64_t liveBytes() const { return live_bytes_.load(std::memory_order_relaxed); }
    uint64_t peakBytes() const { return peak_bytes_.load(std::memory_order_relaxed); }
    uint64_t liveObjs() const { return live_objs_.load(std::memory_order_relaxed); }
    uint64_t peakObjs() const { return peak_objs_.load(std::memory_order_relaxed); }
    uint64_t refusedCount() const { return refused_count_.load(std::memory_order_relaxed); }
    uint64_t underflowCount() const { return underflow_count_.load(std::memory_order_relaxed); }

    /* Field-wise relaxed reads: each value is exact, the set is not one atomic cut. */
    AllocSnapshot snapshot() const {
        return AllocSnapshot{liveBytes(), peakBytes(), liveObjs(), peakObjs(), refusedCount(), underflowCount()};
    }

    void reset() {
        live_bytes_.store(0, std::memory_order_relaxed);
        peak_bytes_.store(0, std::memory_order_relaxed);
        live_objs_.store(0, std::memory_order_relaxed);
        peak_objs_.store(0, std::memory_order_relaxed);
        refused_count_.store(0, std::memory_order_relaxed);
        underflow_count_.store(0, std::memory_order_relaxed);
    }

private:
    static uint64_t addSaturating(std::atomic<uint64_t> &cell, uint64_t delta) {
        uint64_t cur = cell.load(std::memory_order_relaxed);
        uint64_t next;
        do {
            next = satAdd(cur, delta);
        } while (!cell.compare_exchange_weak(cur, next, std::memory_order_relaxed, std::memory_order_relaxed));
        return next;
    }

    static uint64_t subClamped(std::atomic<uint64_t> &cell, uint64_t delta, bool &underflowed) {
        uint64_t cur = cell.load(std::memory_order_relaxed);
        uint64_t next;
        bool under;
        do {
            under = delta > cur;
            next = under ? 0 : cur - delta;
        } while (!cell.compare_exchange_weak(cur, next, std::memory_order_relaxed, std::memory_order_relaxed));
        underflowed = under;
        return next;
    }

    static void raiseMax(std::atomic<uint64_t> &cell, uint64_t value) {
        uint64_t cur = cell.load(std::memory_order_relaxed);
        while (value > cur &&
               !cell.compare_exchange_weak(cur, value, std::memory_order_relaxed, std::memory_order_relaxed)) {
        }
    }

    std::atomic<uint64_t> live_bytes_{0};
    std::atomic<uint64_t> peak_bytes_{0};
    std::atomic<uint64_t> live_objs_{0};
    std::atomic<uint64_t> peak_objs_{0};
    std::atomic<uint64_t> refused_count_{0};
    std::atomic<uint64_t> underflow_count_{0};
};

/* ------------------------------------------------------------ texture estimate */

/* MTLTextureType values, as NativeBridgeMetalFrontend.mm sees them. */
enum TextureType : uint64_t {
    kTexture1D = 0,
    kTexture1DArray = 1,
    kTexture2D = 2,
    kTexture2DArray = 3,
    kTexture2DMultisample = 4,
    kTextureCube = 5,
    kTextureCubeArray = 6,
    kTexture3D = 7,
    kTexture2DMultisampleArray = 8,
};

/* MTLPixelFormat values for the common formats the frontend and tests name. */
enum PixelFormat : uint64_t {
    kFormatA8Unorm = 1,
    kFormatR8Unorm = 10,
    kFormatRG8Unorm = 30,
    kFormatRGBA8Unorm = 70,
    kFormatRGBA8UnormSRGB = 71,
    kFormatBGRA8Unorm = 80,
    kFormatBGRA8UnormSRGB = 81,
    kFormatRGBA16Float = 115,
    kFormatBC1RGBA = 130,
    kFormatASTC4x4LDR = 204,
    kFormatASTC8x8LDR = 212,
    kFormatDepth32Float = 252,
    kFormatDepth32FloatStencil8 = 260,
};

struct BlockFormat {
    uint64_t bw; /* block width in texels */
    uint64_t bh; /* block height in texels */
    uint64_t bb; /* bytes per block (or per texel when the block is 1x1) */
};

/* Same ASTC table and ranges as blockShape() in NativeBridgeMetalFrontend.mm. */
inline constexpr uint8_t kAstcBlock[16][2] = {{4, 2},  {4, 4},  {5, 4},   {5, 5},   {6, 5},   {6, 6},   {8, 4},   {8, 5},
                                              {8, 6},  {8, 8},  {10, 5},  {10, 6},  {10, 8},  {10, 10}, {12, 10}, {12, 12}};

/* Block shape of `format`. Compressed families mirror the frontend's blockShape();
 * uncompressed ones come from a table of the common formats (the frontend asks
 * MTLPixelFormatGetInfo for the rest: pass TextureDesc::texel_bytes_override then).
 * Returns false for PVRTC and for formats this header does not know. */
constexpr bool blockFormat(uint64_t format, BlockFormat &out) {
    out = BlockFormat{1, 1, 0};
    if (format >= 185 && format <= 200) {
        out = BlockFormat{kAstcBlock[format - 185][0], kAstcBlock[format - 185][1], 16};
        return true;
    }
    if (format >= 203 && format <= 218) {
        out = BlockFormat{kAstcBlock[format - 203][0], kAstcBlock[format - 203][1], 16};
        return true;
    }
    if (format >= 221 && format <= 236) {
        out = BlockFormat{kAstcBlock[format - 221][0], kAstcBlock[format - 221][1], 16};
        return true;
    }
    switch (format) {
    case 130: case 131: case 140: case 141: case 170: case 172: case 180: case 181: case 182: case 183:
        out = BlockFormat{4, 4, 8}; /* BC1, BC4, EAC R11, ETC2 */
        return true;
    case 132: case 133: case 134: case 135: case 142: case 143: case 150: case 151: case 152: case 153:
    case 174: case 176: case 178: case 179:
        out = BlockFormat{4, 4, 16}; /* BC2/3/5/6H/7, EAC RG11, EAC RGBA8 */
        return true;
    default:
        break;
    }
    if (format >= 160 && format <= 167) {
        return false; /* PVRTC is not in rows of blocks */
    }
    uint64_t texel = 0;
    switch (format) {
    case 1: /* A8Unorm */
    case 10: case 11: case 12: case 13: case 14: /* R8 */
    case 253: /* Stencil8 */
        texel = 1;
        break;
    case 20: case 22: case 23: case 24: case 25: /* R16 */
    case 30: case 31: case 32: case 33: case 34: /* RG8 */
    case 40: case 41: case 42: case 43: /* packed 16-bit */
    case 250: /* Depth16Unorm */
        texel = 2;
        break;
    case 53: case 54: case 55: /* R32 */
    case 60: case 62: case 63: case 64: case 65: /* RG16 */
    case 70: case 71: case 72: case 73: case 74: /* RGBA8 */
    case 80: case 81: /* BGRA8 */
    case 90: case 91: case 92: case 93: /* RGB10A2 / RG11B10F / RGB9E5 */
    case 252: /* Depth32Float */
    case 255: /* Depth24Unorm_Stencil8 */
        texel = 4;
        break;
    case 260: /* Depth32Float_Stencil8: 4-byte depth plane + 1-byte stencil plane */
        texel = 5;
        break;
    case 103: case 104: case 105: /* RG32 */
    case 110: case 112: case 113: case 114: case 115: /* RGBA16 */
        texel = 8;
        break;
    case 123: case 124: case 125: /* RGBA32 */
        texel = 16;
        break;
    default:
        return false;
    }
    out = BlockFormat{1, 1, texel};
    return true;
}

struct TextureDesc {
    uint64_t format = 0;
    uint64_t type = kTexture2D;
    uint64_t width = 0;
    uint64_t height = 1;
    uint64_t depth = 1;
    uint64_t mip_levels = 1;    /* 0 is treated as 1 */
    uint64_t array_length = 1;  /* 0 is treated as 1 */
    uint64_t sample_count = 1;  /* 0 is treated as 1 */
    uint64_t texel_bytes_override = 0; /* >0: uncompressed 1x1 format of this many bytes */
};

namespace detail {
constexpr uint64_t shiftDown(uint64_t v, uint64_t level) {
    return level >= 64 ? 0 : (v >> level);
}
constexpr uint64_t atLeastOne(uint64_t v) {
    return v == 0 ? 1 : v;
}
constexpr uint64_t ceilDiv(uint64_t v, uint64_t d) {
    return v / d + (v % d != 0 ? 1 : 0);
}
} // namespace detail

/* Packed size of every level of every slice, times sample_count. On success `out` holds
 * the byte estimate, saturated at UINT64_MAX on overflow. Returns false (out = 0) for a
 * zero width/height or a format that has no known block shape. */
inline bool estimateTextureBytes(const TextureDesc &d, uint64_t &out) {
    out = 0;
    if (d.width == 0 || d.height == 0) {
        return false;
    }
    BlockFormat bf{1, 1, 0};
    if (d.texel_bytes_override != 0) {
        bf = BlockFormat{1, 1, d.texel_bytes_override};
    } else if (!blockFormat(d.format, bf)) {
        return false;
    }
    const uint64_t levels = detail::atLeastOne(d.mip_levels);
    const uint64_t depth = d.type == kTexture3D ? detail::atLeastOne(d.depth) : 1;
    uint64_t slices = detail::atLeastOne(d.array_length);
    if (d.type == kTextureCube || d.type == kTextureCubeArray) {
        slices = satMul(slices, 6);
    }
    const uint64_t samples = detail::atLeastOne(d.sample_count);

    uint64_t perSlice = 0;
    uint64_t lastLevelBytes = 0;
    /* Past level 64 every dimension is 1, so the remaining levels repeat the last one. */
    const uint64_t explicitLevels = levels < 65 ? levels : 65;
    for (uint64_t l = 0; l < explicitLevels; ++l) {
        const uint64_t w = detail::atLeastOne(detail::shiftDown(d.width, l));
        const uint64_t h = detail::atLeastOne(detail::shiftDown(d.height, l));
        const uint64_t z = detail::atLeastOne(detail::shiftDown(depth, l));
        const uint64_t rowBytes = satMul(detail::ceilDiv(w, bf.bw), bf.bb);
        const uint64_t rows = detail::ceilDiv(h, bf.bh);
        lastLevelBytes = satMul(satMul(rowBytes, rows), z);
        perSlice = satAdd(perSlice, lastLevelBytes);
    }
    if (levels > explicitLevels) {
        perSlice = satAdd(perSlice, satMul(lastLevelBytes, levels - explicitLevels));
    }
    out = satMul(satMul(perSlice, slices), samples);
    return true;
}

/* Convenience: 0 when the descriptor cannot be estimated. */
inline uint64_t textureBytes(const TextureDesc &d) {
    uint64_t out = 0;
    return estimateTextureBytes(d, out) ? out : 0;
}

/* --------------------------------------------------------- 32 MiB probe staircase */

constexpr uint64_t stepIndex(uint64_t bytes, uint64_t step = kProbeStepBytes) {
    return step == 0 ? 0 : bytes / step;
}

/* True when moving from `previous` to `current` crossed at least one step boundary
 * (in either direction). Pure; a log site that wants upward crossings only compares
 * stepIndex() itself. */
constexpr bool stepCrossed(uint64_t previous, uint64_t current, uint64_t step = kProbeStepBytes) {
    return stepIndex(previous, step) != stepIndex(current, step);
}

/* Fires exactly once for every newly reached step of a monotonic watermark such as
 * peak_bytes: a jump over several steps fires once, concurrent callers never both fire
 * for the same step, and a step already logged never fires again. */
class ProbeStepGate {
public:
    explicit ProbeStepGate(uint64_t step = kProbeStepBytes) : step_(step) {}

    bool shouldLog(uint64_t watermark_bytes) {
        const uint64_t idx = stepIndex(watermark_bytes, step_);
        uint64_t last = last_step_.load(std::memory_order_relaxed);
        while (idx > last) {
            if (last_step_.compare_exchange_weak(last, idx, std::memory_order_relaxed, std::memory_order_relaxed)) {
                return true;
            }
        }
        return false;
    }

    uint64_t lastStep() const { return last_step_.load(std::memory_order_relaxed); }

private:
    const uint64_t step_;
    std::atomic<uint64_t> last_step_{0};
};

} // namespace alloc
} // namespace pongmetal
