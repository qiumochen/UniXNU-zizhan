#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-47: Host ASan/UBSan C++17 tests for deterministic QCA6490 MAC derivation (ZizhanWifiMacPlan.h).

Compiles and executes directly against drivers/PongWifi/ZizhanWifiMacPlan.h (the exact header
included by drivers/PongWifi/PongWifiPlatform.cpp) using synthetic constants only.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]

CPP_HARNESS = r"""
#include <cassert>
#include <cstdint>
#include <cstring>
#include <vector>

#include "ZizhanWifiMacPlan.h"

static void u64_to_le(uint64_t v, uint8_t out[8]) {
    for (size_t i = 0; i < 8; ++i) {
        out[i] = static_cast<uint8_t>((v >> (8u * i)) & 0xffu);
    }
}

static bool is_all_zero(const uint8_t b[6]) {
    for (size_t i = 0; i < 6; ++i) {
        if (b[i] != 0u) {
            return false;
        }
    }
    return true;
}

static bool is_broadcast(const uint8_t b[6]) {
    for (size_t i = 0; i < 6; ++i) {
        if (b[i] != 0xffu) {
            return false;
        }
    }
    return true;
}

int main() {
    // 1. Valid synthetic 8-byte unique-chip-id derives deterministic 02:03:7f:XX:YY:ZZ
    uint8_t ecid_a[8] = {};
    uint8_t ecid_b[8] = {};
    uint8_t ecid_c[8] = {};
    u64_to_le(0x1122334455667788ULL, ecid_a);
    u64_to_le(0x8877665544332211ULL, ecid_b);
    u64_to_le(0x0102030405060708ULL, ecid_c);

    ZizhanWifiMacInput in_a = {};
    in_a.unique_chip_id = ecid_a;
    in_a.unique_chip_id_len = sizeof(ecid_a);

    uint8_t mac_a1[6] = {};
    ZizhanWifiMacSource src = ZIZHAN_WIFI_MAC_SOURCE_NONE;
    assert(zizhan_wifi_derive_board_mac(&in_a, mac_a1, &src) == 0);
    assert(src == ZIZHAN_WIFI_MAC_SOURCE_DERIVED);
    assert(mac_a1[0] == 0x02u);
    assert(mac_a1[1] == 0x03u);
    assert(mac_a1[2] == 0x7fu);
    assert((mac_a1[0] & 0x03u) == 0x02u); // locally-administered unicast
    assert(!is_all_zero(mac_a1));
    assert(!is_broadcast(mac_a1));
    assert(zizhan_wifi_mac_is_valid_unicast(mac_a1) == 1);

    // Same input across repeated invocations must be 100% identical
    for (int iter = 0; iter < 16; ++iter) {
        uint8_t mac_repeat[6] = {0xaa, 0xaa, 0xaa, 0xaa, 0xaa, 0xaa};
        ZizhanWifiMacSource src_rep = ZIZHAN_WIFI_MAC_SOURCE_NONE;
        assert(zizhan_wifi_derive_board_mac(&in_a, mac_repeat, &src_rep) == 0);
        assert(src_rep == ZIZHAN_WIFI_MAC_SOURCE_DERIVED);
        assert(std::memcmp(mac_a1, mac_repeat, 6) == 0);
    }

    // Distinct unique-chip-id inputs must produce distinct MACs
    ZizhanWifiMacInput in_b = {};
    in_b.unique_chip_id = ecid_b;
    in_b.unique_chip_id_len = sizeof(ecid_b);
    uint8_t mac_b[6] = {};
    assert(zizhan_wifi_derive_board_mac(&in_b, mac_b, &src) == 0);
    assert(src == ZIZHAN_WIFI_MAC_SOURCE_DERIVED);
    assert(mac_b[0] == 0x02u && mac_b[1] == 0x03u && mac_b[2] == 0x7fu);
    assert(std::memcmp(mac_a1, mac_b, 6) != 0);

    ZizhanWifiMacInput in_c = {};
    in_c.unique_chip_id = ecid_c;
    in_c.unique_chip_id_len = sizeof(ecid_c);
    uint8_t mac_c[6] = {};
    assert(zizhan_wifi_derive_board_mac(&in_c, mac_c, &src) == 0);
    assert(std::memcmp(mac_a1, mac_c, 6) != 0);
    assert(std::memcmp(mac_b, mac_c, 6) != 0);

    // Optional chip-id deterministically perturbs derived MAC
    const uint8_t cid[4] = {0x75, 0x84, 0x00, 0x01};
    ZizhanWifiMacInput in_a_cid = in_a;
    in_a_cid.chip_id = cid;
    in_a_cid.chip_id_len = sizeof(cid);
    uint8_t mac_a_cid1[6] = {};
    uint8_t mac_a_cid2[6] = {};
    assert(zizhan_wifi_derive_board_mac(&in_a_cid, mac_a_cid1, &src) == 0);
    assert(zizhan_wifi_derive_board_mac(&in_a_cid, mac_a_cid2, &src) == 0);
    assert(std::memcmp(mac_a_cid1, mac_a_cid2, 6) == 0);
    assert(std::memcmp(mac_a1, mac_a_cid1, 6) != 0);

    // 2. zizhan_wifi_random_mac=1 skips fixed derivation and explicit MAC
    const uint8_t explicit_ok[6] = {0x02, 0x11, 0x22, 0x33, 0x44, 0x55};
    ZizhanWifiMacInput in_rand = in_a;
    in_rand.random_mac_flag = 1u;
    in_rand.explicit_mac = explicit_ok;
    in_rand.explicit_mac_len = sizeof(explicit_ok);
    uint8_t mac_rand[6] = {0xcc, 0xcc, 0xcc, 0xcc, 0xcc, 0xcc};
    src = ZIZHAN_WIFI_MAC_SOURCE_DERIVED;
    assert(zizhan_wifi_derive_board_mac(&in_rand, mac_rand, &src) == -1);
    assert(src == ZIZHAN_WIFI_MAC_SOURCE_NONE);
    assert(is_all_zero(mac_rand));

    // Explicit valid 6-byte unicast MAC honored when random_mac_flag == 0
    ZizhanWifiMacInput in_exp = {};
    in_exp.explicit_mac = explicit_ok;
    in_exp.explicit_mac_len = sizeof(explicit_ok);
    uint8_t mac_exp[6] = {};
    assert(zizhan_wifi_derive_board_mac(&in_exp, mac_exp, &src) == 0);
    assert(src == ZIZHAN_WIFI_MAC_SOURCE_EXPLICIT);
    assert(std::memcmp(mac_exp, explicit_ok, 6) == 0);

    // Invalid explicit MACs (all-zero, broadcast, multicast, wrong len) are ignored
    const uint8_t exp_zero[6] = {0, 0, 0, 0, 0, 0};
    const uint8_t exp_bcast[6] = {0xff, 0xff, 0xff, 0xff, 0xff, 0xff};
    const uint8_t exp_mcast[6] = {0x01, 0x02, 0x03, 0x04, 0x05, 0x06};
    const uint8_t *bad_exps[3] = {exp_zero, exp_bcast, exp_mcast};
    for (int i = 0; i < 3; ++i) {
        ZizhanWifiMacInput in_bad_exp = {};
        in_bad_exp.explicit_mac = bad_exps[i];
        in_bad_exp.explicit_mac_len = 6u;
        uint8_t out_bad[6] = {0xdd, 0xdd, 0xdd, 0xdd, 0xdd, 0xdd};
        assert(zizhan_wifi_derive_board_mac(&in_bad_exp, out_bad, &src) == -1);
        assert(src == ZIZHAN_WIFI_MAC_SOURCE_NONE);
        assert(is_all_zero(out_bad));
    }

    // 3. Missing property, null pointers, short lengths (< 8), oversized lengths,
    //    all-0x00 and all-0xFF unique-chip-id must safely reject with zero OOB reads.
    {
        uint8_t out_null[6] = {0xee, 0xee, 0xee, 0xee, 0xee, 0xee};
        assert(zizhan_wifi_derive_board_mac(nullptr, out_null, &src) == -1);
        assert(is_all_zero(out_null));
        assert(zizhan_wifi_derive_board_mac(&in_a, nullptr, &src) == -1);

        // Missing unique-chip-id (nullptr, len=0) and null pointer with len=8
        ZizhanWifiMacInput in_missing = {};
        uint8_t out_m[6] = {0xee, 0xee, 0xee, 0xee, 0xee, 0xee};
        assert(zizhan_wifi_derive_board_mac(&in_missing, out_m, &src) == -1);
        assert(is_all_zero(out_m));

        ZizhanWifiMacInput in_null_len = {};
        in_null_len.unique_chip_id = nullptr;
        in_null_len.unique_chip_id_len = 8u;
        assert(zizhan_wifi_derive_board_mac(&in_null_len, out_m, &src) == -1);
        assert(is_all_zero(out_m));

        // Exact heap-allocated short buffers (len = 0..7) so ASan catches any OOB read
        for (size_t short_len = 0u; short_len < 8u; ++short_len) {
            std::vector<uint8_t> buf(short_len, 0x5au);
            ZizhanWifiMacInput in_short = {};
            in_short.unique_chip_id = buf.empty() ? nullptr : buf.data();
            in_short.unique_chip_id_len = short_len;
            uint8_t out_s[6] = {0x99, 0x99, 0x99, 0x99, 0x99, 0x99};
            assert(zizhan_wifi_derive_board_mac(&in_short, out_s, &src) == -1);
            assert(src == ZIZHAN_WIFI_MAC_SOURCE_NONE);
            assert(is_all_zero(out_s));
        }

        // Exact heap-allocated 8-byte valid buffer passes cleanly under ASan
        {
            std::vector<uint8_t> exact8(ecid_a, ecid_a + 8);
            ZizhanWifiMacInput in_exact = {};
            in_exact.unique_chip_id = exact8.data();
            in_exact.unique_chip_id_len = exact8.size();
            uint8_t out_exact[6] = {};
            assert(zizhan_wifi_derive_board_mac(&in_exact, out_exact, &src) == 0);
            assert(std::memcmp(out_exact, mac_a1, 6) == 0);
        }

        // All-0x00 and all-0xFF unique-chip-id rejected (8-byte and 16-byte)
        for (size_t sz : {size_t(8), size_t(16)}) {
            std::vector<uint8_t> zeros(sz, 0x00u);
            std::vector<uint8_t> ffs(sz, 0xffu);
            for (const auto &bad_buf : {zeros, ffs}) {
                ZizhanWifiMacInput in_deg = {};
                in_deg.unique_chip_id = bad_buf.data();
                in_deg.unique_chip_id_len = bad_buf.size();
                uint8_t out_deg[6] = {0x77, 0x77, 0x77, 0x77, 0x77, 0x77};
                assert(zizhan_wifi_derive_board_mac(&in_deg, out_deg, &src) == -1);
                assert(src == ZIZHAN_WIFI_MAC_SOURCE_NONE);
                assert(is_all_zero(out_deg));
            }
        }

        // Oversized unique-chip-id (> 64 bytes) and null chip_id with non-zero len rejected
        std::vector<uint8_t> huge(65, 0x33u);
        ZizhanWifiMacInput in_huge = {};
        in_huge.unique_chip_id = huge.data();
        in_huge.unique_chip_id_len = huge.size();
        assert(zizhan_wifi_derive_board_mac(&in_huge, out_m, &src) == -1);
        assert(is_all_zero(out_m));

        ZizhanWifiMacInput in_bad_cid = in_a;
        in_bad_cid.chip_id = nullptr;
        in_bad_cid.chip_id_len = 4u;
        assert(zizhan_wifi_derive_board_mac(&in_bad_cid, out_m, &src) == -1);
        assert(is_all_zero(out_m));
    }

    return 0;
}
"""


def resolve_cxx(cc: str | None) -> str:
    if cc:
        name = Path(cc).name
        if name.startswith("clang") and "++" not in name:
            return str(Path(cc).with_name(name.replace("clang", "clang++", 1))) if "/" in cc else name.replace("clang", "clang++", 1)
        if name.startswith("gcc"):
            return str(Path(cc).with_name(name.replace("gcc", "g++", 1))) if "/" in cc else name.replace("gcc", "g++", 1)
        if "++" in name:
            return cc
    return os.environ.get("CXX") or "clang++"


def verify_check_wifi_host_shared_fallback() -> None:
    """UAT-08: Verify check-wifi-host.py auto-probes $ZIZHAN_SRC/sheng and <repo>/../sheng."""
    spec = importlib.util.spec_from_file_location("check_wifi_host", ROOT / "tools/zizhan/mac/check-wifi-host.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    with tempfile.TemporaryDirectory(prefix="zizhan-uat08-") as td:
        base = Path(td)
        fake_missing = base / "no-such-volume/UniXNU-sheng"
        env_sheng = base / "env-src/sheng/drivers/Ath12kWifi"
        sib_root = base / "sib-parent/repo"
        sib_sheng = base / "sib-parent/sheng/drivers/Ath12kWifi"
        env_sheng.mkdir(parents=True)
        sib_root.mkdir(parents=True)
        sib_sheng.mkdir(parents=True)

        # 1. Explicit --shared always wins (cloud CI behavior unchanged)
        explicit_path = base / "explicit-shared"
        assert mod.resolve_shared_dir(explicit_path) == explicit_path

        # 2. When primary sheng_root() is absent, $ZIZHAN_SRC/sheng/drivers/Ath12kWifi is preferred
        with mock.patch.object(mod.pong_paths, "sheng_root", return_value=fake_missing), \
                mock.patch.object(mod, "ROOT", sib_root), \
                mock.patch.dict(os.environ, {"ZIZHAN_SRC": str(base / "env-src")}, clear=False):
            assert mod.resolve_shared_dir(None) == env_sheng

        # 3. When ZIZHAN_SRC fallback is absent, <repo_root>/../sheng/drivers/Ath12kWifi is used
        with mock.patch.object(mod.pong_paths, "sheng_root", return_value=fake_missing), \
                mock.patch.object(mod, "ROOT", sib_root), \
                mock.patch.dict(os.environ, {"ZIZHAN_SRC": str(base / "empty-src")}, clear=False):
            assert mod.resolve_shared_dir(None) == sib_sheng


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cc", default=os.environ.get("CC", "clang"))
    args = parser.parse_args()

    verify_check_wifi_host_shared_fallback()

    # Single-source-of-truth check: PongWifiPlatform.cpp must include and call ZizhanWifiMacPlan.h
    platform_cpp = (ROOT / "drivers/PongWifi/PongWifiPlatform.cpp").read_text(encoding="utf-8")
    assert '#include "ZizhanWifiMacPlan.h"' in platform_cpp, "PongWifiPlatform.cpp must include ZizhanWifiMacPlan.h"
    assert "zizhan_wifi_derive_board_mac(" in platform_cpp, "PongWifiPlatform.cpp must call zizhan_wifi_derive_board_mac"

    cxx = resolve_cxx(args.cc)
    with tempfile.TemporaryDirectory(prefix="zizhan-wifi-mac-") as td:
        src = Path(td) / "wifi_deterministic_mac.cpp"
        exe = Path(td) / "wifi_deterministic_mac"
        src.write_text(CPP_HARNESS, encoding="utf-8")
        subprocess.run(
            [
                cxx,
                "-std=c++17",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=all",
                "-I",
                str(ROOT / "drivers/PongWifi"),
                str(src),
                "-o",
                str(exe),
            ],
            check=True,
            timeout=30,
        )
        subprocess.run([str(exe)], check=True, timeout=15)

    print("PASS: deterministic QCA6490 MAC derivation (02:03:7f:XX:YY:ZZ), random_mac opt-out, "
          "and missing/short/null/all-00/all-FF ECID rejection verified under ASan+UBSan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
