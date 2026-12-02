#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host verifier for configs/zizhan-memory-sm8475.json against dts/zizhan.dts.

Validates:
  1. Automatic parsing of dts/zizhan.dts memory@80000000 (6 banks, 12,049 MiB +
     3 physical carveout holes = 12,288 MiB) and all 39 no-map reserved-memory
     regions (604.1445 MiB).
  2. Every managed/reclaimable interval in baseline_9728m, tier1_high_reclaim,
     tier2_low_candidates and allocatable is 4 KiB (and 16 KiB XNU page) aligned,
     satisfies base < end, and lies strictly inside a memory@80000000 DRAM bank.
  3. Zero intersection with all 39 no-map regions, all 3 physical DRAM holes,
     non-WB XBL RAMDUMP [0x80640000, 0x80800000), and M3 dual-boot magic pages
     (0x85600000, 0x880000000, 0xa75ff000).
  4. All intervals stay strictly below the 36-bit SMMU/DMA physical ceiling
     0x10_0000_0000 (64 GiB), are pairwise non-overlapping, and account for the
     entire 12 GiB physical address map without unexplained gaps.
  5. Negative self-tests (synthetic bad configs overlapping no-map / physical
     holes, crossing 36-bit, unaligned, touching XBL RAMDUMP or 0x880000000 /
     0x85600000, internal overlaps, or missing EFI_MEMORY_WB flags) all fail.
  6. Regression witness confirming legacy configs/pong-memory-sm8475.json
     violates zizhan's map (6 no-map overlaps + 50 MiB TZApps hole = 102.5 MiB
     non-M3 overlap / 103.5 MiB total DT overlap, plus 0x880000000 M3 collision).
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
from pong_adt_contract import audit_adt, parse_adt
from zizhan_memory_profile import (
    ZIZHAN_L2_BLOCK_MASK,
    ZIZHAN_LOW_RAM_FLOOR,
    ZIZHAN_M3_HIGH_GUARD_BASE,
    ZIZHAN_M3_HIGH_GUARD_BYTES,
    ZIZHAN_TIER1_VERSION,
    ZIZHAN_TIER2_VERSION,
    ZIZHAN_UEFI_CORE_GUARD,
    encode_memory_profile_chosen,
    normalize_memory_profile,
)

DTS_PATH = ROOT / "dts/zizhan.dts"
ZIZHAN_CFG_PATH = ROOT / "configs/zizhan-memory-sm8475.json"
PONG_CFG_PATH = ROOT / "configs/pong-memory-sm8475.json"
RECLAIM_C_TEST = ROOT / "tools/zizhan/tests/zizhan-memory-reclaim.c"
RECLAIM_HDR = ROOT / "drivers/DarwinBoot24/DarwinBootPkg/Driver/ZizhanMemoryReclaim.h"

PAGE_4K = 0x1000
XNU_PAGE_16K = 0x4000
SMMU_36BIT_LIMIT = 1 << 36  # 0x10_0000_0000 (64 GiB)
PONG_RAM_MAX = 64

XBL_RAMDUMP_SPAN = (0x80640000, 0x80800000, "XBL RAMDUMP (non-WB Conv)")
M3_MAGIC_PAGES = (
    (0x85600000, 0x85601000, "M3 low magic page 0x85600000"),
    (0x880000000, 0x880001000, "M3 high magic page 0x880000000"),
    (0xA75FF000, 0xA7600000, "M3 direct record page 0xa75ff000"),
)
PHYSICAL_ENVELOPE = (
    (0x80000000, 0x100000000),
    (0x800000000, 0xA80000000),
)


def parse_u64(raw) -> int:
    if isinstance(raw, str) and raw.strip():
        return int(raw, 0)
    raise ValueError(f"expected hex string address/size, got {raw!r}")


def subtract_spans(spans: list[tuple[int, int]], cuts: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out = list(spans)
    for cb, ce in cuts:
        nxt = []
        for sb, se in out:
            if ce <= sb or cb >= se:
                nxt.append((sb, se))
            else:
                if sb < cb:
                    nxt.append((sb, cb))
                if ce < se:
                    nxt.append((ce, se))
        out = nxt
    return out


def coalesce_within_banks(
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


def parse_zizhan_dts(text: str) -> dict:
    if 'compatible = "xiaomi,zizhan", "qcom,sm8475";' not in text:
        raise ValueError("DTS is missing xiaomi,zizhan compatible identity")

    mem_match = re.search(r'memory@80000000\s*\{\s*device_type\s*=\s*"memory";\s*reg\s*=\s*([^;]+);', text)
    if not mem_match:
        raise ValueError("missing memory@80000000 node in DTS")
    cells = [int(x, 16) for x in re.findall(r"0x[0-9a-fA-F]+", mem_match.group(1))]
    if not cells or len(cells) % 4 != 0:
        raise ValueError("malformed memory@80000000 reg cells")
    dram = []
    for i in range(0, len(cells), 4):
        base = (cells[i] << 32) | cells[i + 1]
        size = (cells[i + 2] << 32) | cells[i + 3]
        if size <= 0:
            raise ValueError(f"non-positive DRAM bank at {base:#x}")
        dram.append((base, base + size))
    dram.sort()

    rm_pos = text.find("reserved-memory {")
    if rm_pos < 0:
        raise ValueError("missing reserved-memory node in DTS")
    depth = 0
    end_pos = rm_pos
    while end_pos < len(text):
        if text[end_pos] == "{":
            depth += 1
        elif text[end_pos] == "}":
            depth -= 1
            if depth == 0:
                break
        end_pos += 1
    if depth != 0:
        raise ValueError("unbalanced braces in reserved-memory node")
    rm_body = text[rm_pos : end_pos + 1]
    if "#address-cells = <2>;" not in rm_body or "#size-cells = <2>;" not in rm_body:
        raise ValueError("reserved-memory must declare 2 address/size cells")

    nomap = []
    for node_match in re.finditer(r"([A-Za-z0-9_@.-]+)\s*\{([^{}]*)\};", rm_body):
        name, body = node_match.group(1), node_match.group(2)
        if "no-map;" not in body:
            continue
        reg_match = re.search(r"reg\s*=\s*<([^>]+)>;", body)
        if not reg_match:
            raise ValueError(f"no-map region {name} missing reg")
        rc = [int(x, 16) for x in re.findall(r"0x[0-9a-fA-F]+", reg_match.group(1))]
        if not rc or len(rc) % 4 != 0:
            raise ValueError(f"no-map region {name} has malformed reg cells")
        for i in range(0, len(rc), 4):
            base = (rc[i] << 32) | rc[i + 1]
            size = (rc[i + 2] << 32) | rc[i + 3]
            nomap.append((base, base + size, name))
    nomap.sort()
    holes = subtract_spans(list(PHYSICAL_ENVELOPE), dram)
    return {"dram": dram, "nomap": nomap, "holes": holes}


def parse_range_list(entries: list[dict], section: str, require_16k: bool = False) -> list[tuple[int, int]]:
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{section}: must be a non-empty list")
    spans: list[tuple[int, int]] = []
    for idx, item in enumerate(entries):
        if not isinstance(item, dict) or "base" not in item or "size" not in item:
            raise ValueError(f"{section}[{idx}]: missing base/size")
        base = parse_u64(item["base"])
        size = parse_u64(item["size"])
        if size <= 0:
            raise ValueError(f"{section}[{idx}]: non-positive size {size:#x} (base < end violated)")
        end = base + size
        if base >= end:
            raise ValueError(f"{section}[{idx}]: base {base:#x} >= end {end:#x}")
        if (base & (PAGE_4K - 1)) != 0 or (size & (PAGE_4K - 1)) != 0:
            raise ValueError(f"{section}[{idx}]: [{base:#x}, {end:#x}) is not 4 KiB aligned")
        if require_16k and ((base & (XNU_PAGE_16K - 1)) != 0 or (size & (XNU_PAGE_16K - 1)) != 0):
            raise ValueError(f"{section}[{idx}]: [{base:#x}, {end:#x}) is not 16 KiB XNU page aligned")
        if base >= SMMU_36BIT_LIMIT or end > SMMU_36BIT_LIMIT:
            raise ValueError(
                f"{section}[{idx}]: [{base:#x}, {end:#x}) exceeds 36-bit SMMU/DMA limit {SMMU_36BIT_LIMIT:#x}"
            )
        spans.append((base, end))
    for i in range(len(spans)):
        for j in range(i):
            b1, e1 = spans[j]
            b2, e2 = spans[i]
            if b1 < e2 and b2 < e1:
                raise ValueError(
                    f"{section}: overlapping ranges [{b1:#x}, {e1:#x}) and [{b2:#x}, {e2:#x})"
                )
        if i > 0 and spans[i - 1][1] > spans[i][0]:
            raise ValueError(f"{section}: ranges are not sorted in ascending physical order")
    return spans


def check_spans_against_zizhan_hazards(
    spans: list[tuple[int, int]], dts_info: dict, section: str
) -> None:
    dram = dts_info["dram"]
    for base, end in spans:
        # Must lie completely within an actual memory@80000000 physical bank (zero hole spill)
        outside = subtract_spans([(base, end)], dram)
        if outside:
            ob, oe = outside[0]
            raise ValueError(
                f"{section}: [{base:#x}, {end:#x}) spills outside zizhan memory@80000000 at [{ob:#x}, {oe:#x})"
            )
        if not any(bb <= base and end <= be for bb, be in dram):
            raise ValueError(
                f"{section}: [{base:#x}, {end:#x}) crosses a memory@80000000 bank boundary"
            )
        # Zero intersection with all 39 no-map reserved-memory regions
        for nb, ne, nname in dts_info["nomap"]:
            if max(base, nb) < min(end, ne):
                raise ValueError(
                    f"{section}: [{base:#x}, {end:#x}) overlaps no-map {nname} [{nb:#x}, {ne:#x})"
                )
        # Zero intersection with non-WB XBL RAMDUMP [0x80640000, 0x80800000)
        xb, xe, xname = XBL_RAMDUMP_SPAN
        if max(base, xb) < min(end, xe):
            raise ValueError(
                f"{section}: [{base:#x}, {end:#x}) overlaps {xname} [{xb:#x}, {xe:#x})"
            )
        # Zero intersection with M3 dual-boot magic pages (0x85600000, 0x880000000, 0xa75ff000)
        for mb, me, mname in M3_MAGIC_PAGES:
            if max(base, mb) < min(end, me):
                raise ValueError(
                    f"{section}: [{base:#x}, {end:#x}) overlaps {mname} [{mb:#x}, {me:#x})"
                )


def validate_zizhan_memory_config(cfg: dict, dts_info: dict) -> None:
    if cfg.get("board") != "zizhan" or cfg.get("soc") != "SM8475":
        raise ValueError(f"foreign or missing board/soc metadata: {cfg.get('board')!r}/{cfg.get('soc')!r}")
    if cfg.get("format") != "zizhan-sm8475-dram-v1":
        raise ValueError(f"unexpected format: {cfg.get('format')!r}")
    if cfg.get("physical_bytes") != 12 * (1 << 30):
        raise ValueError(f"unexpected physical_bytes: {cfg.get('physical_bytes')!r}")
    if cfg.get("address_bits_limit") != 36 or parse_u64(cfg.get("max_physical_address", "")) != SMMU_36BIT_LIMIT:
        raise ValueError("36-bit SMMU/DMA ceiling metadata mismatch")

    cfg_dram = parse_range_list(cfg.get("dram", []), "dram")
    if cfg_dram != dts_info["dram"]:
        raise ValueError(f"dram mismatch vs dts/zizhan.dts: {cfg_dram} != {dts_info['dram']}")
    if cfg.get("dram_bytes") != sum(e - b for b, e in cfg_dram):
        raise ValueError("dram_bytes does not match sum of dram banks")

    cfg_holes = parse_range_list(cfg.get("physical_holes", []), "physical_holes")
    if cfg_holes != dts_info["holes"]:
        raise ValueError(f"physical_holes mismatch vs dts/zizhan.dts: {cfg_holes} != {dts_info['holes']}")

    cfg_reserved_raw = cfg.get("reserved", [])
    cfg_reserved = parse_range_list(cfg_reserved_raw, "reserved")
    dts_nomap_spans = [(b, e) for b, e, _ in dts_info["nomap"]]
    if len(cfg_reserved_raw) != 39 or cfg_reserved != dts_nomap_spans:
        raise ValueError("reserved list does not match the 39 no-map regions in dts/zizhan.dts")
    if [r.get("name") for r in cfg_reserved_raw] != [n for _, _, n in dts_info["nomap"]]:
        raise ValueError("reserved region names do not match dts/zizhan.dts")

    # Validate explicit hazard exclusions metadata
    excl = cfg.get("excluded", {})
    xbl = excl.get("xbl_ramdump_non_wb", {})
    if (parse_u64(xbl.get("base", "")), parse_u64(xbl.get("base", "")) + parse_u64(xbl.get("size", ""))) != (
        XBL_RAMDUMP_SPAN[0],
        XBL_RAMDUMP_SPAN[1],
    ):
        raise ValueError("excluded.xbl_ramdump_non_wb must be [0x80640000, 0x80800000)")
    m3_slots = excl.get("m3_dualboot_slots", [])
    m3_bases = {(parse_u64(s["base"]), parse_u64(s["base"]) + parse_u64(s["size"])) for s in m3_slots}
    for mb, me, mname in M3_MAGIC_PAGES:
        if (mb, me) not in m3_bases:
            raise ValueError(f"excluded.m3_dualboot_slots missing {mname}")

    # Validate baseline_9728m, tier1_high_reclaim, tier2_low_candidates and allocatable
    baseline = parse_range_list(cfg.get("baseline_9728m", []), "baseline_9728m", require_16k=True)
    tier1 = parse_range_list(cfg.get("tier1_high_reclaim", []), "tier1_high_reclaim", require_16k=True)
    tier2 = parse_range_list(cfg.get("tier2_low_candidates", []), "tier2_low_candidates", require_16k=True)
    allocatable = parse_range_list(cfg.get("allocatable", []), "allocatable", require_16k=True)

    if len(allocatable) > PONG_RAM_MAX:
        raise ValueError(f"allocatable exceeds DarwinBoot24 PONG_RAM_MAX ({PONG_RAM_MAX})")

    for section_name, spans in (
        ("baseline_9728m", baseline),
        ("tier1_high_reclaim", tier1),
        ("tier2_low_candidates", tier2),
        ("allocatable", allocatable),
    ):
        check_spans_against_zizhan_hazards(spans, dts_info, section_name)

    if tier1 != [(0xA70000000, 0xA80000000)]:
        raise ValueError(f"tier1_high_reclaim must be [0xa70000000, 0xa80000000), got {tier1}")
    t1_entry = cfg["tier1_high_reclaim"][0]
    if t1_entry.get("reclaim_mib_vs_fastboot_9728m") != 256 or t1_entry.get("reclaim_mib_vs_m3_9632m") != 352:
        raise ValueError("tier1_high_reclaim must record +256/+352 MiB reclaim metrics")

    if any(b < 0x100000000 for b, _ in baseline + tier1):
        raise ValueError("baseline_9728m and tier1_high_reclaim must stay >= 4 GiB")
    for idx, item in enumerate(cfg["tier2_low_candidates"]):
        b, e = tier2[idx]
        if e > 0x100000000:
            raise ValueError(f"tier2_low_candidates[{idx}] must stay < 4 GiB")
        if item.get("requires_efi_memory_wb") is not True:
            raise ValueError(f"tier2_low_candidates[{idx}] must require EFI_MEMORY_WB filtering")

    # Cross-tier mutual disjointness and exact coalesced equality with allocatable
    combined = baseline + tier1 + tier2
    for i in range(len(combined)):
        for j in range(i):
            b1, e1 = combined[j]
            b2, e2 = combined[i]
            if b1 < e2 and b2 < e1:
                raise ValueError(
                    f"cross-tier overlap between [{b1:#x}, {e1:#x}) and [{b2:#x}, {e2:#x})"
                )
    expected_alloc = coalesce_within_banks(combined, dts_info["dram"])
    if allocatable != expected_alloc:
        raise ValueError(f"allocatable {allocatable} != coalesced tiers {expected_alloc}")

    # Full 12 GiB accounting check: DRAM == reserved U xbl_ramdump U m3_high_guard U uefi_deferred U allocatable
    deferred = parse_range_list(
        excl.get("uefi_firmware_and_tier3_deferred", []), "uefi_firmware_and_tier3_deferred"
    )
    m3_high_guard = next(
        (parse_u64(s["guard_base"]), parse_u64(s["guard_base"]) + parse_u64(s["guard_size"]))
        for s in m3_slots
        if parse_u64(s["base"]) == 0x880000000
    )
    accounted = (
        cfg_reserved
        + [(XBL_RAMDUMP_SPAN[0], XBL_RAMDUMP_SPAN[1]), m3_high_guard]
        + deferred
        + allocatable
    )
    unaccounted = subtract_spans(dts_info["dram"], accounted)
    if unaccounted:
        raise ValueError(f"unaccounted DRAM spans in zizhan-memory-sm8475.json: {unaccounted}")


def audit_pong_overlap_against_zizhan(pong_cfg: dict, dts_info: dict) -> dict:
    alloc = parse_range_list(pong_cfg["allocatable"], "pong.allocatable")
    nomap_hits = []
    for ab, ae in alloc:
        for nb, ne, nname in dts_info["nomap"]:
            ib, ie = max(ab, nb), min(ae, ne)
            if ib < ie:
                nomap_hits.append((ib, ie, nname))
    hole_hits = subtract_spans(alloc, dts_info["dram"])
    m3_hits = []
    for ab, ae in alloc:
        for mb, me, mname in M3_MAGIC_PAGES:
            if max(ab, mb) < min(ae, me):
                m3_hits.append((max(ab, mb), min(ae, me), mname))
    return {"nomap_hits": nomap_hits, "hole_hits": hole_hits, "m3_hits": m3_hits}


class ZizhanMemoryMapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dts_info = parse_zizhan_dts(DTS_PATH.read_text())
        cls.cfg = json.loads(ZIZHAN_CFG_PATH.read_text())
        cls.pong_cfg = json.loads(PONG_CFG_PATH.read_text())

    def test_dts_ground_truth_counts_and_sizes(self):
        self.assertEqual(len(self.dts_info["dram"]), 6)
        self.assertEqual(len(self.dts_info["nomap"]), 39)
        self.assertEqual(len(self.dts_info["holes"]), 3)
        dram_bytes = sum(e - b for b, e in self.dts_info["dram"])
        hole_bytes = sum(e - b for b, e in self.dts_info["holes"])
        nomap_bytes = sum(e - b for b, e, _ in self.dts_info["nomap"])
        self.assertEqual(dram_bytes, 12049 * 1024 * 1024)
        self.assertEqual(hole_bytes, 239 * 1024 * 1024)
        self.assertEqual(dram_bytes + hole_bytes, 12288 * 1024 * 1024)
        self.assertEqual(nomap_bytes, 0x25C25000)  # 604.14453125 MiB
        self.assertTrue(all(e <= 0x100000000 for _, e, _ in self.dts_info["nomap"]))

    def test_zizhan_config_passes_all_invariants_and_adt_wire_pack(self):
        validate_zizhan_memory_config(self.cfg, self.dts_info)
        # Verify drop-in compatibility with make-pong-adt-ipados18.py '<QQ' packing
        wire = b"".join(
            struct.pack("<QQ", int(bank["base"], 0), int(bank["size"], 0))
            for bank in self.cfg["allocatable"]
        )
        self.assertEqual(len(wire), 9 * 16)
        self.assertLessEqual(len(wire) // 16, PONG_RAM_MAX)

        # Verify exact tier capacities: 9728 MiB - 64 KiB M3 guard, +256 MiB Tier 1, 546 MiB gross Tier 2
        base_bytes = sum(int(x["size"], 0) for x in self.cfg["baseline_9728m"])
        t1_bytes = sum(int(x["size"], 0) for x in self.cfg["tier1_high_reclaim"])
        t2_bytes = sum(int(x["size"], 0) for x in self.cfg["tier2_low_candidates"])
        self.assertEqual(base_bytes, 9728 * 1024 * 1024 - 0x10000)
        self.assertEqual(t1_bytes, 256 * 1024 * 1024)
        self.assertEqual(base_bytes + t1_bytes, 9984 * 1024 * 1024 - 0x10000)
        self.assertEqual(t2_bytes, 546 * 1024 * 1024)

    def test_negative_nomap_overlap_rejected(self):
        for bad_base, bad_size, region_tag in (
            ("0xa0400000", "0x100000", "region24@9fd00000"),
            ("0x85200000", "0x10000", "region11@85200000"),
            ("0xe9b00000", "0x10000", "region38@e9b00000"),
        ):
            bad = copy.deepcopy(self.cfg)
            bad["tier2_low_candidates"].insert(
                0, {"base": bad_base, "size": bad_size, "requires_efi_memory_wb": True}
            )
            bad["tier2_low_candidates"].sort(key=lambda r: int(r["base"], 0))
            with self.assertRaisesRegex(ValueError, region_tag):
                validate_zizhan_memory_config(bad, self.dts_info)

    def test_negative_physical_hole_spill_rejected(self):
        for bad_list, bad_entry in (
            ("tier2_low_candidates", {"base": "0xf1400000", "size": "0x3200000", "requires_efi_memory_wb": True}),
            ("baseline_9728m", {"base": "0x839900000", "size": "0x600000"}),
        ):
            bad = copy.deepcopy(self.cfg)
            bad[bad_list].append(bad_entry)
            bad[bad_list].sort(key=lambda r: int(r["base"], 0))
            with self.assertRaisesRegex(ValueError, "spills outside zizhan memory@80000000"):
                validate_zizhan_memory_config(bad, self.dts_info)

    def test_negative_36bit_smmu_ceiling_rejected(self):
        for base, size in (("0xff0000000", "0x20000000"), ("0x1000000000", "0x1000000")):
            bad = copy.deepcopy(self.cfg)
            bad["allocatable"].append({"base": base, "size": size})
            with self.assertRaisesRegex(ValueError, "36-bit SMMU/DMA limit"):
                validate_zizhan_memory_config(bad, self.dts_info)

    def test_negative_unaligned_and_zero_size_rejected(self):
        bad_base = copy.deepcopy(self.cfg)
        bad_base["allocatable"][0]["base"] = "0xa2e00800"
        with self.assertRaisesRegex(ValueError, "not 4 KiB aligned"):
            validate_zizhan_memory_config(bad_base, self.dts_info)

        bad_size = copy.deepcopy(self.cfg)
        bad_size["allocatable"][0]["size"] = "0x3200100"
        with self.assertRaisesRegex(ValueError, "not 4 KiB aligned"):
            validate_zizhan_memory_config(bad_size, self.dts_info)

        bad_16k = copy.deepcopy(self.cfg)
        bad_16k["allocatable"][0]["size"] = "0x3201000"
        with self.assertRaisesRegex(ValueError, "not 16 KiB XNU page aligned"):
            validate_zizhan_memory_config(bad_16k, self.dts_info)

        zero_sz = copy.deepcopy(self.cfg)
        zero_sz["allocatable"][0]["size"] = "0x0"
        with self.assertRaisesRegex(ValueError, "non-positive size"):
            validate_zizhan_memory_config(zero_sz, self.dts_info)

    def test_negative_xbl_ramdump_and_m3_magic_pages_rejected(self):
        # Touching non-WB XBL RAMDUMP [0x80640000, 0x80800000)
        bad_xbl = copy.deepcopy(self.cfg)
        bad_xbl["tier2_low_candidates"].insert(
            0, {"base": "0x80640000", "size": "0x1c0000", "requires_efi_memory_wb": True}
        )
        with self.assertRaisesRegex(ValueError, "XBL RAMDUMP"):
            validate_zizhan_memory_config(bad_xbl, self.dts_info)

        # Touching M3 high magic page 0x880000000 (e.g. unsplit Bank 4 [0x840000000, 0x900000000))
        bad_m3_hi = copy.deepcopy(self.cfg)
        bad_m3_hi["baseline_9728m"] = [
            {"base": "0x800000000", "size": "0x30000000"},
            {"base": "0x840000000", "size": "0xc0000000"},
            {"base": "0x900000000", "size": "0x170000000"},
        ]
        with self.assertRaisesRegex(ValueError, "0x880000000"):
            validate_zizhan_memory_config(bad_m3_hi, self.dts_info)

        # Touching M3 low magic page 0x85600000 (even when isolated from no-map list)
        synthetic_dts = {"dram": self.dts_info["dram"], "nomap": [], "holes": self.dts_info["holes"]}
        with self.assertRaisesRegex(ValueError, "0x85600000"):
            check_spans_against_zizhan_hazards([(0x85600000, 0x85610000)], synthetic_dts, "synthetic_m3_low")

        # Touching M3 direct-record page 0xa75ff000
        bad_m3_dir = copy.deepcopy(self.cfg)
        bad_m3_dir["tier2_low_candidates"].insert(
            1, {"base": "0xa75fc000", "size": "0x4000", "requires_efi_memory_wb": True}
        )
        with self.assertRaisesRegex(ValueError, "0xa75ff000"):
            validate_zizhan_memory_config(bad_m3_dir, self.dts_info)

    def test_negative_internal_overlap_and_missing_wb_flag_rejected(self):
        bad_ov = copy.deepcopy(self.cfg)
        bad_ov["baseline_9728m"][-1]["size"] = "0x170100000"  # overlaps tier1 0xa70000000
        with self.assertRaisesRegex(ValueError, "cross-tier overlap"):
            validate_zizhan_memory_config(bad_ov, self.dts_info)

        bad_wb = copy.deepcopy(self.cfg)
        bad_wb["tier2_low_candidates"][0]["requires_efi_memory_wb"] = False
        with self.assertRaisesRegex(ValueError, "EFI_MEMORY_WB"):
            validate_zizhan_memory_config(bad_wb, self.dts_info)

    def test_pong_baseline_regression_witness(self):
        # 1. Pong config MUST be rejected by zizhan validator
        with self.assertRaises(ValueError):
            validate_zizhan_memory_config(self.pong_cfg, self.dts_info)
        with self.assertRaisesRegex(ValueError, "spills outside zizhan memory@80000000|overlaps no-map"):
            check_spans_against_zizhan_hazards(
                parse_range_list(self.pong_cfg["allocatable"], "pong.allocatable"),
                self.dts_info,
                "pong.allocatable",
            )

        # 2. Witness exact historical overlaps of configs/pong-memory-sm8475.json vs zizhan.dts
        audit = audit_pong_overlap_against_zizhan(self.pong_cfg, self.dts_info)
        expected_nomap = [
            (0x85600000, 0x85700000, "region11@85200000"),  # 1.0 MiB (also M3 low magic slot)
            (0xA0400000, 0xA2E00000, "region24@9fd00000"),  # 42.0 MiB
            (0xA6B80000, 0xA6E00000, "region25@a6b80000"),  # 2.5 MiB
            (0xA6F00000, 0xA7000000, "region27@a6f00000"),  # 1.0 MiB
            (0xE0000000, 0xE0600000, "region30@e0000000"),  # 6.0 MiB
            (0xE0A00000, 0xE0B00000, "region32@e0a00000"),  # 1.0 MiB
        ]
        self.assertEqual(audit["nomap_hits"], expected_nomap)
        self.assertEqual(audit["hole_hits"], [(0xF1400000, 0xF4600000)])  # 50.0 MiB TZApps hole

        non_m3_overlap_mib = (
            sum(e - b for b, e, _ in audit["nomap_hits"] if b != 0x85600000)
            + sum(e - b for b, e in audit["hole_hits"])
        ) / (1024 * 1024)
        total_dt_overlap_mib = (
            sum(e - b for b, e, _ in audit["nomap_hits"])
            + sum(e - b for b, e in audit["hole_hits"])
        ) / (1024 * 1024)
        self.assertEqual(non_m3_overlap_mib, 102.5)
        self.assertEqual(total_dt_overlap_mib, 103.5)
        self.assertEqual(
            [name for _, _, name in audit["m3_hits"]],
            [
                "M3 low magic page 0x85600000",
                "M3 direct record page 0xa75ff000",
                "M3 high magic page 0x880000000",
            ],
        )

    def test_baseline_default_adt_byte_identical_and_pong_json_untouched(self):
        # Default None/'' must resolve to zizhan-tier1; explicit 'baseline' preserves configs/pong-memory-sm8475.json byte-for-byte
        self.assertEqual(normalize_memory_profile(None), "zizhan-tier1")
        self.assertEqual(normalize_memory_profile(""), "zizhan-tier1")
        self.assertEqual(normalize_memory_profile("tier1"), "zizhan-tier1")
        self.assertEqual(normalize_memory_profile("zizhan-tier1"), "zizhan-tier1")
        self.assertEqual(normalize_memory_profile("baseline"), "baseline")
        self.assertEqual(normalize_memory_profile("pong-baseline"), "baseline")
        self.assertEqual(normalize_memory_profile("tier2"), "zizhan-tier2")
        self.assertEqual(normalize_memory_profile("zizhan-tier2"), "zizhan-tier2")

        expected_pong_wire = b"".join(
            struct.pack("<QQ", int(b["base"], 0), int(b["size"], 0))
            for b in self.pong_cfg["allocatable"]
        )
        self.assertEqual(encode_memory_profile_chosen("baseline", ROOT), [("pong-allocatable-ram", expected_pong_wire)])
        self.assertEqual(encode_memory_profile_chosen("pong-baseline", ROOT), [("pong-allocatable-ram", expected_pong_wire)])
        self.assertEqual(
            hashlib.sha256(expected_pong_wire).hexdigest(),
            "37bad08cd1cae0e5ba232836a38f5cf58bb962e41ca99de10bb3bcf1b07536b2",
        )
        self.assertEqual(
            encode_memory_profile_chosen(None, ROOT),
            encode_memory_profile_chosen("zizhan-tier1", ROOT),
        )
        self.assertEqual(
            encode_memory_profile_chosen("tier1", ROOT),
            encode_memory_profile_chosen("zizhan-tier1", ROOT),
        )
        t1_chosen = dict(encode_memory_profile_chosen(None, ROOT))
        self.assertEqual(
            hashlib.sha256(t1_chosen["pong-allocatable-ram"]).hexdigest(),
            "a76ca0dc31660b60bbe47ed412ebf9950713935a1fe4b293efc7e99015b57d2d",
        )
        self.assertEqual(
            hashlib.sha256(t1_chosen["zizhan-memory-tier1"]).hexdigest(),
            "e50e0bfb017200afb383bc7aedee6c3fe3e9a6941d8c899b80aece828011f644",
        )

        # Run make-pong-adt-ipados18.py under deterministic randomness/clock:
        #   - omitted flag (default) == 'tier1' == 'zizhan-tier1' (903951979831...)
        #   - explicit '--memory-profile baseline' == legacy 9728 MiB ADT byte-for-byte (fe6533de8263...)
        with tempfile.TemporaryDirectory(prefix="zizhan-mem-adt-base-") as td:
            td_path = Path(td)
            manifest = td_path / "manifest.json"
            manifest.write_bytes(
                json.dumps(
                    {
                        "format": "pong-development-boot-manifest-v1",
                        "apple_personalization": False,
                        "development_debug": True,
                        "amfi_only_platform_code": False,
                        "system_volume_auth_blob_sha256": None,
                        "kernel_sha384": "0" * 96,
                        "loader_sha384": "1" * 96,
                        "board": "Nothing Phone (2) / Pong / SM8475",
                        "boot_args": "-v keepsyms=1 cpus=1",
                        "root_volume_uuid": None,
                        "requested_memory_window_bytes": 0x100000000,
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
                + b"\n"
            )
            adt_default = td_path / "default.adt"
            adt_baseline = td_path / "baseline.adt"
            adt_tier1 = td_path / "tier1.adt"
            driver_code = (
                "import os, runpy, sys, time\n"
                f"sys.path.insert(0, {str(ROOT / 'scripts')!r})\n"
                "os.urandom = lambda n: bytes((i * 17 + 3) & 0xff for i in range(n))\n"
                "time.time = lambda: 1796000000\n"
                "sys.argv = sys.argv[1:]\n"
                f"runpy.run_path({str(ROOT / 'scripts/make-pong-adt-ipados18.py')!r}, run_name='__main__')\n"
            )
            common = [
                str(ROOT / "scripts/make-pong-adt-ipados18.py"),
                "--cpus",
                "1",
                "--dram-size",
                "0x300000000",
                "--window-size",
                "0x100000000",
                "--development-debug",
                "--boot-manifest",
                str(manifest),
            ]
            # Explicit --memory-profile baseline must stay 100% byte-identical to the legacy 9728 MiB ADT
            subprocess.run(
                [sys.executable, "-c", driver_code, *common, "--memory-profile", "baseline", "--output", str(adt_baseline)],
                check=True,
            )
            self.assertEqual(len(adt_baseline.read_bytes()), 14492)
            self.assertEqual(
                hashlib.sha256(adt_baseline.read_bytes()).hexdigest(),
                "fe6533de82636a74336a1148adf3f9c771d9bb5e229ab2fd3c8d48173e263e24",
            )
            nodes_base = parse_adt(adt_baseline.read_bytes())
            self.assertNotIn("zizhan-memory-tier1", nodes_base["/chosen"])
            self.assertEqual(nodes_base["/chosen"]["pong-allocatable-ram"], expected_pong_wire)
            audit_res = audit_adt(adt_baseline.read_bytes(), boot_manifest=manifest.read_bytes())
            self.assertEqual(audit_res["status"], "PASS")
            self.assertNotIn("memory_profile", audit_res)

            # Manifest mismatch (default Tier 1 ADT requested against baseline manifest) must be refused
            bad_proc = subprocess.run(
                [sys.executable, "-c", driver_code, *common, "--output", str(adt_default)],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(bad_proc.returncode, 0)
            self.assertIn("memory profile disagrees", bad_proc.stderr)

            # Now emit default (no flag), alias 'tier1' and canonical 'zizhan-tier1' ADTs with matching manifest_t1
            manifest_t1 = td_path / "manifest-t1.json"
            m_dict = json.loads(manifest.read_text())
            m_dict["memory_profile"] = "zizhan-tier1"
            manifest_t1.write_bytes(json.dumps(m_dict, sort_keys=True, separators=(",", ":")).encode() + b"\n")
            common_t1 = [*common[:-1], str(manifest_t1)]

            # Baseline ADT against Tier 1 manifest must also be refused
            bad_base_proc = subprocess.run(
                [sys.executable, "-c", driver_code, *common_t1, "--memory-profile", "baseline", "--output", str(td_path / "bad-base.adt")],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(bad_base_proc.returncode, 0)
            self.assertIn("memory profile disagrees", bad_base_proc.stderr)

            subprocess.run(
                [sys.executable, "-c", driver_code, *common_t1, "--output", str(adt_default)],
                check=True,
            )
            subprocess.run(
                [sys.executable, "-c", driver_code, *common_t1, "--memory-profile", "tier1", "--output", str(adt_tier1)],
                check=True,
            )
            adt_tier1_canon = td_path / "tier1-canon.adt"
            subprocess.run(
                [
                    sys.executable,
                    "-c",
                    driver_code,
                    *common_t1,
                    "--memory-profile",
                    "zizhan-tier1",
                    "--output",
                    str(adt_tier1_canon),
                ],
                check=True,
            )
            self.assertEqual(adt_default.read_bytes(), adt_tier1.read_bytes())
            self.assertEqual(adt_tier1.read_bytes(), adt_tier1_canon.read_bytes())
            self.assertEqual(len(adt_default.read_bytes()), 14392)
            self.assertEqual(
                hashlib.sha256(adt_default.read_bytes()).hexdigest(),
                "903951979831faa9927e62b6fef58340c6efbe22e8564fe4fc495d2c06632046",
            )
            nodes_t1 = parse_adt(adt_tier1.read_bytes())
            self.assertEqual(
                struct.unpack("<QQQ", nodes_t1["/chosen"]["zizhan-memory-tier1"]),
                (ZIZHAN_TIER1_VERSION, ZIZHAN_M3_HIGH_GUARD_BASE, ZIZHAN_M3_HIGH_GUARD_BYTES),
            )
            raw_t1_ram = nodes_t1["/chosen"]["pong-allocatable-ram"]
            t1_spans = [
                (b, b + sz)
                for b, sz in (struct.unpack_from("<QQ", raw_t1_ram, off) for off in range(0, len(raw_t1_ram), 16))
            ]
            self.assertEqual(
                t1_spans,
                [
                    (0x800000000, 0x830000000),
                    (0x840000000, 0x880000000),
                    (0x880010000, 0x900000000),
                    (0x900000000, 0xA80000000),
                ],
            )
            # Zero overlap against all 39 no-map regions, 3 physical holes, XBL RAMDUMP and all M3 guard windows
            check_spans_against_zizhan_hazards(t1_spans, self.dts_info, "adt.zizhan-tier1")
            for m3_slot in self.cfg["excluded"]["m3_dualboot_slots"]:
                gb = parse_u64(m3_slot["guard_base"])
                ge = gb + parse_u64(m3_slot["guard_size"])
                for sb, se in t1_spans:
                    self.assertFalse(max(sb, gb) < min(se, ge))

            # Direct audit_adt cross-check: Tier 1 ADT paired with baseline manifest fails, matching manifest_t1 passes
            with self.assertRaisesRegex(ValueError, "DT boot manifest hash|memory profile disagrees"):
                audit_adt(adt_tier1.read_bytes(), boot_manifest=manifest.read_bytes())
            t1_audit = audit_adt(adt_tier1.read_bytes(), boot_manifest=manifest_t1.read_bytes())
            self.assertEqual(t1_audit["memory_profile"], "zizhan-tier1")
            self.assertEqual(t1_audit["zizhan_tier1"]["bytes"], 9984 * 1024 * 1024 - 0x10000)

            # Emit Tier 2 ADT via alias 'tier2' and canonical 'zizhan-tier2' with matching manifest_t2
            self.assertEqual(
                encode_memory_profile_chosen("tier2", ROOT),
                encode_memory_profile_chosen("zizhan-tier2", ROOT),
            )
            manifest_t2 = td_path / "manifest-t2.json"
            m2_dict = json.loads(manifest.read_text())
            m2_dict["memory_profile"] = "zizhan-tier2"
            manifest_t2.write_bytes(json.dumps(m2_dict, sort_keys=True, separators=(",", ":")).encode() + b"\n")
            common_t2 = [*common[:-1], str(manifest_t2)]
            adt_tier2 = td_path / "tier2.adt"
            adt_tier2_canon = td_path / "tier2-canon.adt"
            subprocess.run(
                [sys.executable, "-c", driver_code, *common_t2, "--memory-profile", "tier2", "--output", str(adt_tier2)],
                check=True,
            )
            subprocess.run(
                [sys.executable, "-c", driver_code, *common_t2, "--memory-profile", "zizhan-tier2", "--output", str(adt_tier2_canon)],
                check=True,
            )
            self.assertEqual(adt_tier2.read_bytes(), adt_tier2_canon.read_bytes())
            nodes_t2 = parse_adt(adt_tier2.read_bytes())
            self.assertEqual(
                struct.unpack("<QQQ", nodes_t2["/chosen"]["zizhan-memory-tier1"]),
                (ZIZHAN_TIER2_VERSION, ZIZHAN_M3_HIGH_GUARD_BASE, ZIZHAN_M3_HIGH_GUARD_BYTES),
            )
            raw_t2_ram = nodes_t2["/chosen"]["pong-allocatable-ram"]
            t2_spans = [
                (b, b + sz)
                for b, sz in (struct.unpack_from("<QQ", raw_t2_ram, off) for off in range(0, len(raw_t2_ram), 16))
            ]
            expected_t2_spans = [
                (int(x["base"], 0), int(x["base"], 0) + int(x["size"], 0))
                for x in self.cfg["allocatable"]
            ]
            self.assertEqual(len(t2_spans), 9)
            self.assertEqual(t2_spans, expected_t2_spans)
            check_spans_against_zizhan_hazards(t2_spans, self.dts_info, "adt.zizhan-tier2")
            with self.assertRaisesRegex(ValueError, "DT boot manifest hash|memory profile disagrees"):
                audit_adt(adt_tier2.read_bytes(), boot_manifest=manifest.read_bytes())
            with self.assertRaisesRegex(ValueError, "DT boot manifest hash|memory profile disagrees"):
                audit_adt(adt_tier2.read_bytes(), boot_manifest=manifest_t1.read_bytes())
            t2_audit = audit_adt(adt_tier2.read_bytes(), boot_manifest=manifest_t2.read_bytes())
            self.assertEqual(t2_audit["memory_profile"], "zizhan-tier2")
            self.assertEqual(t2_audit["zizhan_tier2"]["version"], 2)
            self.assertEqual(t2_audit["zizhan_tier2"]["banks"], 9)
            self.assertEqual(t2_audit["zizhan_tier2"]["bytes"], (9984 + 546) * 1024 * 1024 - 0x10000)

        with self.assertRaises(ValueError):
            normalize_memory_profile("unknown-tier")

    def test_bootimg_packager_stale_loader_rejection_and_ci_boot_ufs_contract(self):
        # Verify ci_boot_ufs.sh preserves zizhan_mem_tier on cmdline, defaults ZIZHAN_MEM_PROFILE=zizhan-tier1,
        # and forwards explicit --memory-profile baseline when requested
        ci_boot_txt = (ROOT / "tools/zizhan/mac/ci_boot_ufs.sh").read_text()
        self.assertIn('"ZIZHAN_MEM_PROFILE", "zizhan-tier1"', ci_boot_txt)
        self.assertIn('["--memory-profile", "baseline"]', ci_boot_txt)
        self.assertIn('"zizhan_mem_tier"', ci_boot_txt)
        self.assertIn("mac-build/darwinboot24-tier1/DarwinBoot24.efi", ci_boot_txt)
        self.assertIn("mac-build/darwinboot24-tier2/DarwinBoot24.efi", ci_boot_txt)
        self.assertIn("ZIZHAN_TIER2_LOADER", ci_boot_txt)
        self.assertIn("zizhan_mem_tier=2", ci_boot_txt)

        # Verify build-ipados18-bootimg-local.py refuses a stale loader lacking zizhan-memory-tier1 by default
        with tempfile.TemporaryDirectory(prefix="zizhan-bootimg-tier1-") as td:
            td_path = Path(td)
            fake_kernel = td_path / "kernel.macho"
            fake_kernel.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 4092)
            fake_sha = hashlib.sha256(fake_kernel.read_bytes()).hexdigest()
            fake_result = td_path / "PONG_BUILD_RESULT.json"
            fake_result.write_text(
                json.dumps(
                    {
                        "build_complete": True,
                        "machine_config": "PONG",
                        "kernel": {"bytes": 4096, "sha256": fake_sha},
                        "unstripped_kernel": {"raspberry_pi_hardware_symbols": []},
                    }
                )
            )
            stale_loader = td_path / "stale-DarwinBoot24.efi"
            stale_loader.write_bytes(b"MZ" + b"\x00" * 256 + b"pong-allocatable-ram\x00")
            template = td_path / "template.img"
            hdr = bytearray(4096)
            hdr[:8] = b"ANDROID!"
            struct.pack_into("<2I", hdr, 8, 4096, 4096)
            struct.pack_into("<I", hdr, 20, 1584)
            struct.pack_into("<I", hdr, 40, 4)
            template.write_bytes(bytes(hdr) + b"\x11" * 4096 + b"\x22" * 4096 + bytes(4096))

            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/build-ipados18-bootimg-local.py"),
                    "--kernel",
                    str(fake_kernel),
                    "--result",
                    str(fake_result),
                    "--loader",
                    str(stale_loader),
                    "--template",
                    str(template),
                    "--output-dir",
                    str(td_path / "out-stale"),
                    "--development-debug",
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("zizhan-memory-tier1", proc.stderr)

            # Old Tier 1 loader (has zizhan-memory-tier1, lacks zizhan_mem_tier=2) MUST be refused for zizhan-tier2!
            old_tier1_loader = td_path / "old-tier1-DarwinBoot24.efi"
            old_tier1_loader.write_bytes(b"MZ" + b"\x00" * 256 + b"pong-allocatable-ram\x00zizhan-memory-tier1\x00")
            proc_t2_stale = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/build-ipados18-bootimg-local.py"),
                    "--kernel",
                    str(fake_kernel),
                    "--result",
                    str(fake_result),
                    "--loader",
                    str(old_tier1_loader),
                    "--template",
                    str(template),
                    "--output-dir",
                    str(td_path / "out-t2-stale"),
                    "--memory-profile",
                    "zizhan-tier2",
                    "--development-debug",
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc_t2_stale.returncode, 0)
            self.assertIn("zizhan_mem_tier=2", proc_t2_stale.stderr)

            if shutil.which("mformat") and shutil.which("mcopy"):
                tier1_loader = old_tier1_loader
                # Default invocation (no --memory-profile flag) emits zizhan-tier1 with 0 extra cmdline bytes
                out_ok = td_path / "out-default-tier1"
                subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "scripts/build-ipados18-bootimg-local.py"),
                        "--kernel",
                        str(fake_kernel),
                        "--result",
                        str(fake_result),
                        "--loader",
                        str(tier1_loader),
                        "--template",
                        str(template),
                        "--output-dir",
                        str(out_ok),
                        "--development-debug",
                    ],
                    check=True,
                )
                build_meta = json.loads((out_ok / "build.json").read_text())
                self.assertEqual(build_meta["memory_profile"], "zizhan-tier1")
                self.assertEqual(build_meta["adt_audit"]["memory_profile"], "zizhan-tier1")
                toml_default = (out_ok / "stage/EFI/UniXNU/unixnu.toml").read_text()
                self.assertIn('args = "keepsyms=1 cpus=1"\n', toml_default)
                self.assertNotIn("zizhan_mem_tier", toml_default)

                # Explicit --memory-profile baseline emits legacy 9728 MiB ADT without zizhan-memory-tier1
                out_base_ok = td_path / "out-baseline"
                subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "scripts/build-ipados18-bootimg-local.py"),
                        "--kernel",
                        str(fake_kernel),
                        "--result",
                        str(fake_result),
                        "--loader",
                        str(stale_loader),
                        "--template",
                        str(template),
                        "--output-dir",
                        str(out_base_ok),
                        "--memory-profile",
                        "baseline",
                        "--development-debug",
                    ],
                    check=True,
                )
                build_meta_base = json.loads((out_base_ok / "build.json").read_text())
                self.assertNotIn("memory_profile", build_meta_base)
                self.assertNotIn("memory_profile", build_meta_base["adt_audit"])
                base_adt_nodes = parse_adt((out_base_ok / "stage/EFI/UniXNU/kernel.macho.adt").read_bytes())
                self.assertNotIn("zizhan-memory-tier1", base_adt_nodes["/chosen"])

                tier2_loader = td_path / "tier2-DarwinBoot24.efi"
                tier2_loader.write_bytes(
                    b"MZ" + b"\x00" * 256 + b"pong-allocatable-ram\x00zizhan-memory-tier1\x00zizhan_mem_tier=2\x00"
                )
                out_t2_ok = td_path / "out-tier2"
                subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "scripts/build-ipados18-bootimg-local.py"),
                        "--kernel",
                        str(fake_kernel),
                        "--result",
                        str(fake_result),
                        "--loader",
                        str(tier2_loader),
                        "--template",
                        str(template),
                        "--output-dir",
                        str(out_t2_ok),
                        "--memory-profile",
                        "zizhan-tier2",
                        "--kernel-arg",
                        "zizhan_mem_tier=2",
                        "--development-debug",
                    ],
                    check=True,
                )
                build_meta_t2 = json.loads((out_t2_ok / "build.json").read_text())
                self.assertEqual(build_meta_t2["memory_profile"], "zizhan-tier2")
                self.assertEqual(build_meta_t2["adt_audit"]["memory_profile"], "zizhan-tier2")

    def _run_c_reclaim_binary(self, extra_args=()):
        cc = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
        self.assertIsNotNone(cc, "C compiler required for ZizhanMemoryReclaim.h ASan/UBSan test")
        with tempfile.TemporaryDirectory(prefix="zizhan-mem-reclaim-run-") as td:
            exe = Path(td) / "zizhan-memory-reclaim"
            subprocess.run(
                [
                    cc,
                    "-std=c11",
                    "-O2",
                    "-g",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-Werror=misleading-indentation",
                    "-fsanitize=address,undefined",
                    "-fno-omit-frame-pointer",
                    str(RECLAIM_C_TEST),
                    "-o",
                    str(exe),
                ],
                check=True,
            )
            env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0")
            return subprocess.check_output([str(exe), *extra_args], text=True, env=env)

    def test_tier2_all_39_nomap_and_holes_rejected(self):
        # Verify ZizhanMemoryReclaim.h constants and 39 no-map + 3 hole tables match live dts/zizhan.dts
        hdr_txt = RECLAIM_HDR.read_text()
        self.assertRegex(hdr_txt, r"#define\s+ZIZHAN_TIER2_VERSION\s+2ULL")
        self.assertRegex(hdr_txt, r"#define\s+ZIZHAN_LOW_RAM_FLOOR\s+0x80000000ULL")
        self.assertRegex(hdr_txt, r"#define\s+ZIZHAN_L2_BLOCK_MASK\s+0x1FFFFFULL")
        self.assertRegex(hdr_txt, r"#define\s+ZIZHAN_UEFI_CORE_GUARD_BASE\s+0xA7000000ULL")
        self.assertRegex(hdr_txt, r"#define\s+ZIZHAN_UEFI_CORE_GUARD_END\s+0xA8000000ULL")
        self.assertEqual(ZIZHAN_LOW_RAM_FLOOR, 0x80000000)
        self.assertEqual(ZIZHAN_L2_BLOCK_MASK, 0x1FFFFF)
        self.assertEqual(ZIZHAN_UEFI_CORE_GUARD, (0xA7000000, 0xA8000000))

        hazards_46 = (
            [(b, e, name) for b, e, name in self.dts_info["nomap"]]
            + [(b, e, f"hole_{i}") for i, (b, e) in enumerate(self.dts_info["holes"])]
            + [
                (0x80640000, 0x80800000, "XBL_RAMDUMP"),
                (0xA7000000, 0xA8000000, "UEFI_CORE_STACK_FD"),
                (0xAA000000, 0xB2000000, "pong_panel_pool"),
                (0xF9DAA000, 0xF9DBA000, "pong_audio_dma"),
            ]
        )
        self.assertEqual(len(self.dts_info["nomap"]), 39)
        self.assertEqual(len(self.dts_info["holes"]), 3)
        self.assertEqual(len(hazards_46), 46)

        with tempfile.TemporaryDirectory(prefix="zizhan-tier2-46haz-") as td:
            hfile = Path(td) / "hazards46.txt"
            hfile.write_text(
                "".join(f"0x{b:x} 0x{e:x} # {tag}\n" for b, e, tag in hazards_46)
            )
            out = self._run_c_reclaim_binary(["--hazards-file", str(hfile)])
        self.assertIn("TIER2_46_HAZARDS_PASS hazards_checked=46 overlap_bytes=0", out)

    def test_tier2_dxe_heap_fragmentation_2m_coalesce(self):
        out = self._run_c_reclaim_binary()
        self.assertIn("TIER2_DXE_FRAG_PASS fragments=40", out)
        self.assertIn("low_unaligned=0 bs_rt_overlap_bytes=0", out)
        m = re.search(r"TIER2_DXE_FRAG_PASS fragments=40 owned_count=(\d+)", out)
        self.assertIsNotNone(m)
        self.assertLessEqual(int(m.group(1)), 12)

    def test_tier2_cmdline_downgrade_matrix(self):
        out = self._run_c_reclaim_binary()
        self.assertIn(
            "TIER2_CMDLINE_MATRIX_PASS "
            f"t2={10842210304} "
            f"t1={9984 * 1024 * 1024 - 0x10000} "
            f"t0={9728 * 1024 * 1024} "
            f"nobanks={4096 * 1024 * 1024}",
            out,
        )

    def test_c_reclaim_header_asan_ubsan_and_mkernel(self):
        out = self._run_c_reclaim_binary().strip()
        self.assertIn("PASS zizhan-memory-reclaim", out)
        with tempfile.TemporaryDirectory(prefix="zizhan-mem-reclaim-mkernel-") as td:
            if sys.platform == "darwin" and shutil.which("xcrun"):
                sdk_res = subprocess.run(
                    ["xcrun", "--sdk", "iphoneos", "--show-sdk-path"],
                    capture_output=True,
                    text=True,
                )
                if sdk_res.returncode == 0 and sdk_res.stdout.strip():
                    sdk = sdk_res.stdout.strip()
                    common_flags = [
                        "-target",
                        "arm64-apple-ios18.0",
                        "-isysroot",
                        sdk,
                        "-mkernel",
                        "-ffreestanding",
                        "-fno-builtin",
                        "-fno-stack-protector",
                        "-mgeneral-regs-only",
                        "-O2",
                        "-Wall",
                        "-Wextra",
                        "-Werror",
                        f"-I{ROOT / 'drivers/DarwinBoot24/DarwinBootPkg/Driver'}",
                    ]
                    anchor = (
                        '#include "ZizhanMemoryReclaim.h"\n'
                        "int zizhan_tier1_mkernel_anchor(const char *cmd);\n"
                        "int zizhan_tier1_mkernel_anchor(const char *cmd) {\n"
                        "    struct zizhan_ram_bank b = { 0x880200000ULL, 0x100000000ULL };\n"
                        "    uint64_t cnt = 1U;\n"
                        "    return zizhan_effective_mem_tier(ZIZHAN_TIER2_VERSION, cmd) + "
                        "zizhan_tier1_cmdline_enabled(cmd) + (int)zizhan_reclaim_post_exit_ram("
                        "0, 0, 0, 0, 0, 0, 0, 0, 0, &b, &cnt, 0, 0, 0, 0, 0, cmd);\n"
                        "}\n"
                    )
                    c_tu = Path(td) / "mkernel_tier1.c"
                    cpp_tu = Path(td) / "mkernel_tier1.cpp"
                    c_tu.write_text(anchor)
                    cpp_tu.write_text(anchor)
                    subprocess.run(
                        ["xcrun", "clang", "-std=c11", *common_flags, "-c", str(c_tu), "-o", str(Path(td) / "c.o")],
                        check=True,
                    )
                    subprocess.run(
                        [
                            "xcrun",
                            "clang++",
                            "-std=gnu++17",
                            "-fno-exceptions",
                            "-fno-rtti",
                            *common_flags,
                            "-c",
                            str(cpp_tu),
                            "-o",
                            str(Path(td) / "cpp.o"),
                        ],
                        check=True,
                    )


if __name__ == "__main__":
    unittest.main()
