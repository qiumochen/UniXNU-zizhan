#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Memory profile encoder and contract helper for UniXNU-zizhan (U-04).

Profiles:
  - 'zizhan-tier1' (default, alias 'tier1'): zizhan-specific high-RAM
    baseline_9728m + tier1_high_reclaim ([0xa_7000_0000, 0xa_8000_0000),
    +255.9375 MiB net -> 9,983.9375 MiB vs 9,728 MiB) coalesced within DRAM
    banks, excluding XBL RAMDUMP, 39 no-map regions, 3 physical holes and all
    M3 magic guard windows, paired with the 24-byte /chosen/zizhan-memory-tier1
    (version=1) contract consumed by DarwinBoot24 (runtime zizhan_mem_tier=0
    downgrades immediately back to 9,728 MiB).
  - 'baseline' (alias 'pong-baseline'): 100% byte-identical legacy
    configs/pong-memory-sm8475.json /chosen/pong-allocatable-ram payload with
    no extra ADT properties (9,728 MiB fallback).
  - 'zizhan-tier2' (alias 'tier2', strict opt-in): all 9 zizhan allocatable
    spans (5 <4 GiB + 4 >=4 GiB) paired with /chosen/zizhan-memory-tier1
    (version=2), requiring explicit zizhan_mem_tier=2 on DarwinBoot24's command
    line and enforcing post-ExitBootServices 2 MiB-aligned WB reclaim below 4 GiB.
"""
from __future__ import annotations

import json
from pathlib import Path
import struct

ROOT = Path(__file__).resolve().parents[1]

ZIZHAN_TIER1_VERSION = 1
ZIZHAN_TIER2_VERSION = 2
ZIZHAN_TIER1_WIRE_BYTES = 24
ZIZHAN_M3_HIGH_GUARD_BASE = 0x880000000
ZIZHAN_M3_HIGH_GUARD_BYTES = 0x10000
ZIZHAN_LOW_RAM_FLOOR = 0x80000000
ZIZHAN_HIGH_RAM_FLOOR = 0x100000000
ZIZHAN_HIGH_DRAM_BASE = 0x800000000
ZIZHAN_SMMU_36BIT_LIMIT = 0x1000000000
ZIZHAN_L2_BLOCK_MASK = 0x1FFFFF
ZIZHAN_UEFI_CORE_GUARD = (0xA7000000, 0xA8000000)
ZIZHAN_HYP_RESERVED = (0x830000000, 0x840000000)
ZIZHAN_XBL_RAMDUMP = (0x80640000, 0x80800000)
ZIZHAN_XNU_PAGE_MASK = 0x3FFF
PONG_RAM_MAX = 64


DEFAULT_MEMORY_PROFILE = 'zizhan-tier1'


def normalize_memory_profile(raw: str | None) -> str:
    if raw is None:
        return DEFAULT_MEMORY_PROFILE
    token = raw.strip().lower()
    if token == '':
        return DEFAULT_MEMORY_PROFILE
    if token in ('baseline', 'pong-baseline'):
        return 'baseline'
    if token in ('tier1', 'zizhan-tier1'):
        return 'zizhan-tier1'
    if token in ('tier2', 'zizhan-tier2'):
        return 'zizhan-tier2'
    raise ValueError(
        f"Unsupported memory profile {raw!r}; expected 'zizhan-tier1' (default, alias 'tier1'), "
        "'baseline' or 'zizhan-tier2' (alias 'tier2')"
    )


def _coalesce_within_banks(
    spans: list[tuple[int, int]], banks: list[tuple[int, int]]
) -> list[tuple[int, int]]:
    ordered = sorted(spans)
    merged: list[tuple[int, int]] = []
    for b, e in ordered:
        if merged:
            pb, pe = merged[-1]
            same_bank = any(bb <= pb and e <= be for bb, be in banks)
            if pe == b and same_bank:
                merged[-1] = (pb, e)
                continue
        merged.append((b, e))
    return merged


def _extract_zizhan_metadata(cfg: dict) -> tuple[
    list[tuple[int, int]],
    list[tuple[int, int]],
    tuple[int, int],
]:
    if cfg.get('format') != 'zizhan-sm8475-dram-v1' or cfg.get('board') != 'zizhan' or cfg.get('soc') != 'SM8475':
        raise ValueError('Invalid zizhan memory config metadata')
    dram = sorted((int(x['base'], 0), int(x['base'], 0) + int(x['size'], 0)) for x in cfg['dram'])
    holes = [(int(x['base'], 0), int(x['base'], 0) + int(x['size'], 0)) for x in cfg['physical_holes']]
    reserved = [(int(x['base'], 0), int(x['base'], 0) + int(x['size'], 0)) for x in cfg['reserved']]
    m3_slots = cfg['excluded']['m3_dualboot_slots']
    m3_guards = [
        (int(s['guard_base'], 0), int(s['guard_base'], 0) + int(s['guard_size'], 0))
        for s in m3_slots
    ]
    high_guard = next(
        (int(s['guard_base'], 0), int(s['guard_size'], 0))
        for s in m3_slots
        if int(s['base'], 0) == ZIZHAN_M3_HIGH_GUARD_BASE
    )
    if high_guard != (ZIZHAN_M3_HIGH_GUARD_BASE, ZIZHAN_M3_HIGH_GUARD_BYTES):
        raise ValueError(f'Unexpected M3 high guard window: {high_guard}')
    hazards = reserved + holes + m3_guards + [
        ZIZHAN_XBL_RAMDUMP,
        ZIZHAN_UEFI_CORE_GUARD,
        ZIZHAN_HYP_RESERVED,
    ]
    return dram, hazards, high_guard


def build_zizhan_tier1_spans(cfg: dict) -> tuple[list[tuple[int, int]], int, int]:
    dram, hazards, high_guard = _extract_zizhan_metadata(cfg)
    raw_spans = [
        (int(x['base'], 0), int(x['base'], 0) + int(x['size'], 0))
        for x in (cfg['baseline_9728m'] + cfg['tier1_high_reclaim'])
    ]
    spans = _coalesce_within_banks(raw_spans, dram)
    if not spans or len(spans) > PONG_RAM_MAX:
        raise ValueError(f'Invalid zizhan-tier1 bank count: {len(spans)}')

    prev_end = 0
    for b, e in spans:
        size = e - b
        if size <= 0 or ((b | size) & ZIZHAN_XNU_PAGE_MASK) != 0:
            raise ValueError(f'Unaligned or empty zizhan-tier1 span [{b:#x}, {e:#x})')
        if b < ZIZHAN_HIGH_RAM_FLOOR or e > ZIZHAN_SMMU_36BIT_LIMIT:
            raise ValueError(f'zizhan-tier1 span [{b:#x}, {e:#x}) outside [4 GiB, 64 GiB)')
        if b < prev_end:
            raise ValueError(f'Overlapping/unsorted zizhan-tier1 span [{b:#x}, {e:#x})')
        if not any(db <= b and e <= de for db, de in dram):
            raise ValueError(f'zizhan-tier1 span [{b:#x}, {e:#x}) crosses/exits DRAM bank')
        for hb, he in hazards:
            if max(b, hb) < min(e, he):
                raise ValueError(f'zizhan-tier1 span [{b:#x}, {e:#x}) overlaps hazard [{hb:#x}, {he:#x})')
        prev_end = e

    return spans, high_guard[0], high_guard[1]


def build_zizhan_tier2_spans(cfg: dict) -> tuple[list[tuple[int, int]], int, int]:
    dram, hazards, high_guard = _extract_zizhan_metadata(cfg)
    spans = [
        (int(x['base'], 0), int(x['base'], 0) + int(x['size'], 0))
        for x in cfg['allocatable']
    ]
    expected = _coalesce_within_banks(
        [
            (int(x['base'], 0), int(x['base'], 0) + int(x['size'], 0))
            for x in (cfg['baseline_9728m'] + cfg['tier1_high_reclaim'] + cfg['tier2_low_candidates'])
        ],
        dram,
    )
    if spans != expected:
        raise ValueError(f'zizhan-tier2 allocatable mismatch vs coalesced tiers: {spans} != {expected}')
    if not spans or len(spans) > PONG_RAM_MAX:
        raise ValueError(f'Invalid zizhan-tier2 bank count: {len(spans)}')

    prev_end = 0
    low_count = 0
    high_count = 0
    for b, e in spans:
        size = e - b
        if size <= 0 or ((b | size) & ZIZHAN_XNU_PAGE_MASK) != 0:
            raise ValueError(f'Unaligned or empty zizhan-tier2 span [{b:#x}, {e:#x})')
        in_low = ZIZHAN_LOW_RAM_FLOOR <= b and e <= ZIZHAN_HIGH_RAM_FLOOR
        in_high = ZIZHAN_HIGH_DRAM_BASE <= b and e <= ZIZHAN_SMMU_36BIT_LIMIT
        if not (in_low or in_high):
            raise ValueError(f'zizhan-tier2 span [{b:#x}, {e:#x}) outside valid DRAM windows')
        if in_low:
            low_count += 1
        else:
            high_count += 1
        if b < prev_end:
            raise ValueError(f'Overlapping/unsorted zizhan-tier2 span [{b:#x}, {e:#x})')
        if not any(db <= b and e <= de for db, de in dram):
            raise ValueError(f'zizhan-tier2 span [{b:#x}, {e:#x}) crosses/exits DRAM bank')
        for hb, he in hazards:
            if max(b, hb) < min(e, he):
                raise ValueError(f'zizhan-tier2 span [{b:#x}, {e:#x}) overlaps hazard [{hb:#x}, {he:#x})')
        prev_end = e

    if low_count == 0 or high_count == 0:
        raise ValueError('zizhan-tier2 requires both <4 GiB and >=4 GiB allocatable spans')

    return spans, high_guard[0], high_guard[1]


def encode_memory_profile_chosen(profile: str | None, root: Path = ROOT) -> list[tuple[str, bytes]]:
    canonical = normalize_memory_profile(profile)
    if canonical == 'baseline':
        pong_cfg = json.loads((root / 'configs/pong-memory-sm8475.json').read_text())
        wire = b''.join(
            struct.pack('<QQ', int(bank['base'], 0), int(bank['size'], 0))
            for bank in pong_cfg['allocatable']
        )
        return [('pong-allocatable-ram', wire)]

    zizhan_cfg = json.loads((root / 'configs/zizhan-memory-sm8475.json').read_text())
    if canonical == 'zizhan-tier1':
        spans, guard_base, guard_size = build_zizhan_tier1_spans(zizhan_cfg)
        version = ZIZHAN_TIER1_VERSION
    else:
        spans, guard_base, guard_size = build_zizhan_tier2_spans(zizhan_cfg)
        version = ZIZHAN_TIER2_VERSION

    wire = b''.join(struct.pack('<QQ', b, e - b) for b, e in spans)
    tier_cell = struct.pack('<QQQ', version, guard_base, guard_size)
    return [
        ('pong-allocatable-ram', wire),
        ('zizhan-memory-tier1', tier_cell),
    ]
