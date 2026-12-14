#!/usr/bin/env python3
"""Regress the BOOT-01 patch format that broke repeat kernel builds."""
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

PATCH = Path(__file__).resolve().parents[3] / "patches/xnu-ipados18/0019-zizhan-cs-cache-map-diagnostics.patch"
PATCH_0045 = Path(__file__).resolve().parents[3] / "patches/xnu-ipados18/0045-zizhan-ux-hygiene-upl-fastpath.patch"
PATCH_0046 = Path(__file__).resolve().parents[3] / "patches/xnu-ipados18/0046-zizhan-platform-sleep.patch"
PATCH_0047 = Path(__file__).resolve().parents[3] / "patches/xnu-ipados18/0047-zizhan-app-inject-and-cam-sysctl.patch"
PATCH_0048 = Path(__file__).resolve().parents[3] / "patches/xnu-ipados18/0048-zizhan-cover-power-key.patch"
PATCH_0049 = Path(__file__).resolve().parents[3] / "patches/xnu-ipados18/0049-zizhan-live-debug-bridge.patch"
PATCH_0050 = Path(__file__).resolve().parents[3] / "patches/xnu-ipados18/0050-zizhan-pong-multibank-isphysmem.patch"
PATCH_0051 = Path(__file__).resolve().parents[3] / "patches/xnu-ipados18/0051-zizhan-ramoops-linebuf.patch"
PATCH_0052 = Path(__file__).resolve().parents[3] / "patches/xnu-ipados18/0052-zizhan-cs4k-parallel-and-amfi-cache.patch"
PATCH_0055 = Path(__file__).resolve().parents[3] / "patches/xnu-ipados18/0055-zizhan-3p-container-ipc-guard-policy.patch"
PATCH_0059 = Path(__file__).resolve().parents[3] / "patches/xnu-ipados18/0059-zizhan-outer-native-modes.patch"
PATCH_0060 = Path(__file__).resolve().parents[3] / "patches/xnu-ipados18/0060-zizhan-outer-native-o2.patch"
PATCH_0061 = Path(__file__).resolve().parents[3] / "patches/xnu-ipados18/0061-zizhan-input-iomfb-races.patch"
PATCH_0062 = Path(__file__).resolve().parents[3] / "patches/xnu-ipados18/0062-zizhan-xnu-audit-fixes.patch"


class XnuPatchFormatTests(unittest.TestCase):
    def test_actual_patch_roundtrip(self):
        text = PATCH.read_text()
        source = []
        for section in re.split(r"(?=^@@ )", text, flags=re.MULTILINE)[1:]:
            header, *lines = section.splitlines()
            start = int(re.match(r"@@ -(\d+)", header)[1])
            while len(source) < start - 1:
                source.append(f"/* unused context {len(source)} */")
            source.extend(line[1:] for line in lines if line.startswith((" ", "-")))
        before = "\n".join(source) + "\n"
        with tempfile.TemporaryDirectory(prefix="zizhan-cs-patch-") as td:
            file = Path(td) / "bsd/kern/ubc_subr.c"
            file.parent.mkdir(parents=True)
            file.write_text(before)
            for flags in (["--check"], [], ["--reverse", "--check"], ["--reverse"]):
                subprocess.run(["git", "apply", *flags, str(PATCH)], cwd=td, check=True,
                               capture_output=True, timeout=10)
            self.assertEqual(file.read_text(), before)

    def test_missing_context_prefix_negative_control(self):
        broken = PATCH.read_text().replace(" \t\treturn ENOMEM;", "\t\treturn ENOMEM;")
        result = subprocess.run(["git", "apply", "--numstat", "-"], input=broken,
                                text=True, capture_output=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("corrupt patch", result.stderr)

    def test_ux_hygiene_upl_patch_roundtrip(self):
        text = PATCH_0045.read_text()
        files = {}
        cur = None
        for line in text.splitlines():
            if line.startswith("--- a/"):
                cur = line[6:]
                files[cur] = []
            elif line.startswith("+++ b/"):
                continue
            elif line.startswith("@@ ") and cur:
                start = int(re.match(r"@@ -(\d+)", line)[1])
                while len(files[cur]) < start - 1:
                    files[cur].append(f"/* unused context {len(files[cur])} */")
            elif cur and line.startswith((" ", "-")):
                files[cur].append(line[1:])
        originals = {rel: "\n".join(src) + "\n" for rel, src in files.items()}
        with tempfile.TemporaryDirectory(prefix="zizhan-ux-patch-") as td:
            for rel, content in originals.items():
                p = Path(td) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            for flags in (["--check"], [], ["--reverse", "--check"], ["--reverse"]):
                subprocess.run(["git", "apply", *flags, str(PATCH_0045)], cwd=td, check=True,
                               capture_output=True, timeout=10)
            for rel, content in originals.items():
                self.assertEqual((Path(td) / rel).read_text(), content)

    def test_platform_sleep_patch_roundtrip(self):
        text = PATCH_0046.read_text()
        files = {}
        cur = None
        for line in text.splitlines():
            if line.startswith("--- a/"):
                cur = line[6:]
                files[cur] = []
            elif line.startswith("+++ b/"):
                continue
            elif line.startswith("@@ ") and cur:
                start = int(re.match(r"@@ -(\d+)", line)[1])
                while len(files[cur]) < start - 1:
                    files[cur].append(f"/* unused context {len(files[cur])} */")
            elif cur and line.startswith((" ", "-")):
                files[cur].append(line[1:])
        originals = {rel: "\n".join(src) + "\n" for rel, src in files.items()}
        with tempfile.TemporaryDirectory(prefix="zizhan-sleep-patch-") as td:
            for rel, content in originals.items():
                p = Path(td) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            for flags in (["--check"], [], ["--reverse", "--check"], ["--reverse"]):
                subprocess.run(["git", "apply", *flags, str(PATCH_0046)], cwd=td, check=True,
                               capture_output=True, timeout=10)
            for rel, content in originals.items():
                self.assertEqual((Path(td) / rel).read_text(), content)

    def test_app_inject_cam_sysctl_patch_roundtrip(self):
        text = PATCH_0047.read_text()
        files = {}
        cur = None
        for line in text.splitlines():
            if line.startswith("--- a/"):
                cur = line[6:]
                files[cur] = []
            elif line.startswith("+++ b/"):
                continue
            elif line.startswith("@@ ") and cur:
                start = int(re.match(r"@@ -(\d+)", line)[1])
                while len(files[cur]) < start - 1:
                    files[cur].append(f"/* unused context {len(files[cur])} */")
            elif cur and line.startswith((" ", "-")):
                files[cur].append(line[1:])
        originals = {rel: "\n".join(src) + "\n" for rel, src in files.items()}
        with tempfile.TemporaryDirectory(prefix="zizhan-cam-patch-") as td:
            for rel, content in originals.items():
                p = Path(td) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            for flags in (["--check"], [], ["--reverse", "--check"], ["--reverse"]):
                subprocess.run(["git", "apply", *flags, str(PATCH_0047)], cwd=td, check=True,
                               capture_output=True, timeout=10)
            for rel, content in originals.items():
                self.assertEqual((Path(td) / rel).read_text(), content)

    def test_cover_power_key_patch_roundtrip(self):
        text = PATCH_0048.read_text()
        files = {}
        cur = None
        for line in text.splitlines():
            if line.startswith("--- a/"):
                cur = line[6:]
                files[cur] = []
            elif line.startswith("+++ b/"):
                continue
            elif line.startswith("@@ ") and cur:
                start = int(re.match(r"@@ -(\d+)", line)[1])
                while len(files[cur]) < start - 1:
                    files[cur].append(f"/* unused context {len(files[cur])} */")
            elif cur and line.startswith((" ", "-")):
                files[cur].append(line[1:])
        originals = {rel: "\n".join(src) + "\n" for rel, src in files.items()}
        with tempfile.TemporaryDirectory(prefix="zizhan-cover-pwr-patch-") as td:
            for rel, content in originals.items():
                p = Path(td) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            for flags in (["--check"], [], ["--reverse", "--check"], ["--reverse"]):
                subprocess.run(["git", "apply", *flags, str(PATCH_0048)], cwd=td, check=True,
                               capture_output=True, timeout=10)
            for rel, content in originals.items():
                self.assertEqual((Path(td) / rel).read_text(), content)

    def test_live_debug_bridge_patch_roundtrip(self):
        text = PATCH_0049.read_text()
        files = {}
        cur = None
        for line in text.splitlines():
            if line.startswith("--- a/"):
                cur = line[6:]
                files[cur] = []
            elif line.startswith("+++ b/"):
                continue
            elif line.startswith("@@ ") and cur:
                start = int(re.match(r"@@ -(\d+)", line)[1])
                while len(files[cur]) < start - 1:
                    files[cur].append(f"/* unused context {len(files[cur])} */")
            elif cur and line.startswith((" ", "-")):
                files[cur].append(line[1:])
        originals = {rel: "\n".join(src) + "\n" for rel, src in files.items()}
        with tempfile.TemporaryDirectory(prefix="zizhan-dbg-patch-") as td:
            for rel, content in originals.items():
                p = Path(td) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            for flags in (["--check"], [], ["--reverse", "--check"], ["--reverse"]):
                subprocess.run(["git", "apply", *flags, str(PATCH_0049)], cwd=td, check=True,
                               capture_output=True, timeout=10)
            for rel, content in originals.items():
                self.assertEqual((Path(td) / rel).read_text(), content)

    def test_multibank_isphysmem_patch_roundtrip(self):
        text = PATCH_0050.read_text()
        files = {}
        cur = None
        for line in text.splitlines():
            if line.startswith("--- a/"):
                cur = line[6:]
                files[cur] = []
            elif line.startswith("+++ b/"):
                continue
            elif line.startswith("@@ ") and cur:
                start = int(re.match(r"@@ -(\d+)", line)[1])
                while len(files[cur]) < start - 1:
                    files[cur].append(f"/* unused context {len(files[cur])} */")
            elif cur and line.startswith((" ", "-")):
                files[cur].append(line[1:])
        originals = {rel: "\n".join(src) + "\n" for rel, src in files.items()}
        with tempfile.TemporaryDirectory(prefix="zizhan-isphysmem-patch-") as td:
            for rel, content in originals.items():
                p = Path(td) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            for flags in (["--check"], [], ["--reverse", "--check"], ["--reverse"]):
                subprocess.run(["git", "apply", *flags, str(PATCH_0050)], cwd=td, check=True,
                               capture_output=True, timeout=10)
            for rel, content in originals.items():
                self.assertEqual((Path(td) / rel).read_text(), content)

    def test_ramoops_linebuf_patch_roundtrip(self):
        text = PATCH_0051.read_text()
        files = {}
        cur = None
        for line in text.splitlines():
            if line.startswith("--- a/"):
                cur = line[6:]
                files[cur] = []
            elif line.startswith("+++ b/"):
                continue
            elif line.startswith("@@ ") and cur:
                start = int(re.match(r"@@ -(\d+)", line)[1])
                while len(files[cur]) < start - 1:
                    files[cur].append(f"/* unused context {len(files[cur])} */")
            elif cur and line.startswith((" ", "-")):
                files[cur].append(line[1:])
        originals = {rel: "\n".join(src) + "\n" for rel, src in files.items()}
        with tempfile.TemporaryDirectory(prefix="zizhan-ramoops-patch-") as td:
            for rel, content in originals.items():
                p = Path(td) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            for flags in (["--check", "--whitespace=error"], [], ["--reverse", "--check"], ["--reverse"]):
                subprocess.run(["git", "apply", *flags, str(PATCH_0051)], cwd=td, check=True,
                               capture_output=True, timeout=10)
            for rel, content in originals.items():
                self.assertEqual((Path(td) / rel).read_text(), content)

    def test_cs4k_parallel_amfi_cache_patch_roundtrip(self):
        text = PATCH_0052.read_text()
        files = {}
        cur = None
        for line in text.splitlines():
            if line.startswith("--- a/"):
                cur = line[6:]
                files[cur] = []
            elif line.startswith("+++ b/"):
                continue
            elif line.startswith("@@ ") and cur:
                start = int(re.match(r"@@ -(\d+)", line)[1])
                while len(files[cur]) < start - 1:
                    files[cur].append(f"/* unused context {len(files[cur])} */")
            elif cur and line.startswith((" ", "-")):
                files[cur].append(line[1:])
        originals = {rel: "\n".join(src) + "\n" for rel, src in files.items()}
        with tempfile.TemporaryDirectory(prefix="zizhan-cs4k-amfi-patch-") as td:
            for rel, content in originals.items():
                p = Path(td) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            for flags in (["--check", "--whitespace=error"], [], ["--reverse", "--check"], ["--reverse"]):
                subprocess.run(["git", "apply", *flags, str(PATCH_0052)], cwd=td, check=True,
                               capture_output=True, timeout=10)
            for rel, content in originals.items():
                self.assertEqual((Path(td) / rel).read_text(), content)

    def test_perf02b_boot_power_suite(self):
        runner = Path(__file__).resolve().parent / "perf02b-boot-power.py"
        subprocess.run([sys.executable, str(runner)], check=True, timeout=120)

    def test_3p_container_ipc_guard_policy_patch_and_model(self):
        text = PATCH_0055.read_text()
        files = {}
        cur = None
        for line in text.splitlines():
            if line.startswith("--- a/"):
                cur = line[6:]
                files[cur] = []
            elif line.startswith("+++ b/"):
                continue
            elif line.startswith("@@ ") and cur:
                start = int(re.match(r"@@ -(\d+)", line)[1])
                while len(files[cur]) < start - 1:
                    files[cur].append(f"/* unused context {len(files[cur])} */")
            elif cur and line.startswith((" ", "-")):
                files[cur].append(line[1:])
        originals = {rel: "\n".join(src) + "\n" for rel, src in files.items()}
        with tempfile.TemporaryDirectory(prefix="zizhan-3p-ipc-patch-") as td:
            for rel, content in originals.items():
                p = Path(td) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            for flags in (["--check", "--whitespace=error"], [], ["--reverse", "--check"], ["--reverse"]):
                subprocess.run(["git", "apply", *flags, str(PATCH_0055)], cwd=td, check=True,
                               capture_output=True, timeout=10)
            for rel, content in originals.items():
                self.assertEqual((Path(td) / rel).read_text(), content)

            # Behavioral C verification of 3P container path matching and PINNED_HARD -> PINNED_SOFT transition.
            c_src = Path(td) / "model.c"
            c_exe = Path(td) / "model"
            c_src.write_text(r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#define EXECUTABLE_KEY "executable_path="
#define TASK_CONTROL_PORT_PINNED_SOFT    0x01u
#define TASK_CONTROL_PORT_PINNED_HARD    0x02u
#define TASK_CONTROL_PORT_IMMOVABLE_HARD 0x08u
#define ICP_OPTIONS_1P_MASK              0x0fu
#define ICP_OPTIONS_3P_MASK              0xf0u
#define ICP_OPTIONS_3P_SHIFT             4u
/* Darwin 24 iOS default: ICP_OPTIONS_IMMOVABLE_ALL_HARD (0x88) | PINNED_1P_HARD (0x02) | PINNED_3P_SOFT (0x10) */
#define IPC_CONTROL_PORT_OPTIONS_DEFAULT 0x9au
#define kGUARD_EXC_MOD_REFS              2u
#define kGUARD_EXC_MOD_REFS_NON_FATAL    (1u << 21)

static bool wants_3p_ipc_policy(int cfg, const char *ip_strings) {
    if (cfg != 0 && ip_strings != NULL &&
        strncmp(ip_strings, EXECUTABLE_KEY, sizeof(EXECUTABLE_KEY) - 1) == 0) {
        const char *ep = ip_strings + (sizeof(EXECUTABLE_KEY) - 1);
        const char kPfx1[] = "/private/var/containers/Bundle/Application/";
        const char kPfx2[] = "/var/containers/Bundle/Application/";
        if (strncmp(ep, kPfx1, sizeof(kPfx1) - 1) == 0 ||
            strncmp(ep, kPfx2, sizeof(kPfx2) - 1) == 0) {
            return true;
        }
    }
    return false;
}

static uint32_t effective_ctrl_opts(int cfg, const char *ip_strings, uint32_t tunable) {
    uint32_t opts = tunable & ICP_OPTIONS_1P_MASK; /* MiniAMFI CS_PLATFORM_BINARY initial classification */
    if (wants_3p_ipc_policy(cfg, ip_strings)) {
        opts = (tunable & ICP_OPTIONS_3P_MASK) >> ICP_OPTIONS_3P_SHIFT;
    }
    return opts;
}

static unsigned pinned_guard_flavor(uint32_t ctrl_opts) {
    bool hard = (ctrl_opts & TASK_CONTROL_PORT_PINNED_HARD) != 0u;
    return hard ? kGUARD_EXC_MOD_REFS : kGUARD_EXC_MOD_REFS_NON_FATAL;
}

int main(void) {
    const char *wechat = "executable_path=/private/var/containers/Bundle/Application/B2E7C022/WeChat.app/WeChat";
    const char *wechat_ext = "executable_path=/var/containers/Bundle/Application/B2E7C022/WeChat.app/PlugIns/Widget.appex/Widget";
    const char *sb = "executable_path=/System/Library/CoreServices/SpringBoard.app/SpringBoard";
    const char *cam = "executable_path=/Applications/Camera.app/Camera";

    /* Without fix (cfg=0), MiniAMFI CS_PLATFORM_BINARY forces 1P PINNED_HARD -> fatal kGUARD_EXC_MOD_REFS (2) */
    uint32_t wc_old = effective_ctrl_opts(0, wechat, IPC_CONTROL_PORT_OPTIONS_DEFAULT);
    assert(wc_old == (TASK_CONTROL_PORT_IMMOVABLE_HARD | TASK_CONTROL_PORT_PINNED_HARD));
    assert(pinned_guard_flavor(wc_old) == kGUARD_EXC_MOD_REFS);

    /* With fix (cfg=1 default), WeChat & its appex get stock iOS 18 3P PINNED_SOFT -> non-fatal 0x200000 */
    uint32_t wc_new = effective_ctrl_opts(1, wechat, IPC_CONTROL_PORT_OPTIONS_DEFAULT);
    assert(wc_new == (TASK_CONTROL_PORT_IMMOVABLE_HARD | TASK_CONTROL_PORT_PINNED_SOFT));
    assert(pinned_guard_flavor(wc_new) == kGUARD_EXC_MOD_REFS_NON_FATAL);
    assert(wants_3p_ipc_policy(1, wechat_ext));

    /* 1P system daemons & /Applications stay on 1P PINNED_HARD */
    assert(effective_ctrl_opts(1, sb, IPC_CONTROL_PORT_OPTIONS_DEFAULT) == wc_old);
    assert(effective_ctrl_opts(1, cam, IPC_CONTROL_PORT_OPTIONS_DEFAULT) == wc_old);
    assert(!wants_3p_ipc_policy(1, NULL));
    return 0;
}
""")
            subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            str(c_src), "-o", str(c_exe)], check=True, timeout=20)
            subprocess.run([str(c_exe)], check=True, timeout=10)

    def test_outer_native_o2_patch_roundtrip(self):
        text_0059 = PATCH_0059.read_text()
        self.assertIn("zizhan_outer_mode_sysctl_authorized", text_0059)
        self.assertIn("pong_mfb_register_outer_present_swap", text_0059)

        text = PATCH_0060.read_text()
        # O3-FAIL-01 hard guard: O-2 must NEVER kill or signal backboardd
        self.assertNotIn("zizhan_o3_signal_backboardd", text)
        self.assertNotIn("SIGTERM", text)
        self.assertIn("dispext0", text)
        self.assertIn("gOuterNative == 2", text)
        # P0 primary-display protection: exact 22H374 _iomfb_match_callback "external" key + IsMainDisplay + idx<=4 + DT type
        self.assertIn('setProperty("external", kOSBooleanTrue)', text)
        self.assertIn("ExternalDisplay", text)
        self.assertIn("IOMFBUUID", text)
        self.assertIn("ext-display-subsystem", text)
        self.assertIn("kFBMethodIsMainDisplay", text)
        self.assertIn("in[0] <= 4", text)
        self.assertIn("gSecondaryConnected = 0", text)
        self.assertIn("kFBMethodGetDigitalOutState", text)
        self.assertIn("notifyHotPlug", text)
        self.assertIn("SWAP_DEST(0)", text)
        # Carbon R8 DU-812 O-2 dispext0 zero-swap root-cause invariants:
        # 1) SignalType==2 (0x184616cd8) requires EOTF==0 for SDR Gamma (EOTF==1 empties ModeSet -> SetDisplayDevice(1))
        # 2) ModeSet::preferred_mode_with_criteria_internal (0x18451dfb4) filters refresh <= 60.5 Hz -> secondaryRefreshHz()=60
        # 3) Adreno GPU fence wait before CPU readback/blit on dispext0 show()
        self.assertIn("secondaryRefreshHz(void)", text)
        self.assertIn("eotf = fIsSecondary ? 0 : 1", text)
        self.assertIn('!setNumber(color, "EOTF", eotf)', text)
        self.assertIn("pong_adreno_wait_fence_kern(2u, fActiveSwapFence", text)
        self.assertIn("#if XNU_PONG_ADRENO_PLATFORM", text)
        self.assertIn("fOwner->fActiveTimingID = (uint32_t) in[1]", text)
        # O3-FAIL-04 hard guard: gOuterNative == 2 branch must NOT mutate primary disp0 dimensions/surface
        o2_block_m = re.search(
            r"\+if \(gOuterNative == 2\) \{.*?\+\t\treturn 0;\n\+\t\}",
            text.replace("+\tif (gOuterNative == 2)", "+if (gOuterNative == 2)"),
            re.S,
        )
        self.assertIsNotNone(o2_block_m, "missing gOuterNative == 2 hotplug branch in 0060")
        o2_block = o2_block_m.group(0)
        for forbidden in ("fb->fWidth", "fb->fHeight", "fb->fDefaultSurface", "fb->fActiveTimingID"):
            self.assertNotIn(forbidden, o2_block, f"O-2 branch must not mutate primary disp0 ({forbidden})")
        files = {}
        cur = None
        for line in text.splitlines():
            if line.startswith("--- a/"):
                cur = line[6:]
                files[cur] = []
            elif line.startswith("+++ b/"):
                continue
            elif line.startswith("@@ ") and cur:
                start = int(re.match(r"@@ -(\d+)", line)[1])
                while len(files[cur]) < start - 1:
                    files[cur].append(f"/* unused context {len(files[cur])} */")
            elif cur and line.startswith((" ", "-")):
                files[cur].append(line[1:])
        originals = {rel: "\n".join(src) + "\n" for rel, src in files.items()}
        with tempfile.TemporaryDirectory(prefix="zizhan-o2-patch-") as td:
            for rel, content in originals.items():
                p = Path(td) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            for flags in (["--check", "--whitespace=error"], [], ["--reverse", "--check"], ["--reverse"]):
                subprocess.run(["git", "apply", *flags, str(PATCH_0060)], cwd=td, check=True,
                               capture_output=True, timeout=10)
            for rel, content in originals.items():
                self.assertEqual((Path(td) / rel).read_text(), content)

            # Behavioral C model of 22H374 QuartzCore IOMFBDisplay::update_digital_modes (0x184616cc8..0x184616cd8)
            # and Display::ModeSet::preferred_mode_with_criteria_internal (0x18451dfa8..0x18451e05c).
            c_src = Path(td) / "o2_r8_model.c"
            c_exe = Path(td) / "o2_r8_model"
            c_src.write_text(r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>

typedef struct {
    uint32_t width;
    uint32_t height;
    uint32_t refresh_16_16;
    uint32_t pixel_encoding; /* 0 = RGB */
    uint32_t depth;          /* 8 = 8bpc */
    uint32_t colorimetry;    /* 1 = sRGB/709 */
    uint32_t eotf;           /* 0 = SDR Gamma, 1 = invalid on SignalType 2, 2 = PQ */
    uint32_t dynamic_range;  /* 0 = SDR */
} PublishedMode;

typedef struct {
    uint32_t set_display_device_idx;
    bool called_set_digital_out_mode;
} HotplugOutcome;

static uint32_t secondary_refresh_hz(uint32_t primary_hz) {
    return primary_hz > 60u ? 60u : primary_hz;
}

static PublishedMode kernel_publish_mode(bool is_secondary, uint32_t primary_hz) {
    uint32_t hz = is_secondary ? secondary_refresh_hz(primary_hz) : primary_hz;
    PublishedMode m;
    m.width = is_secondary ? 1080u : 2160u;
    m.height = is_secondary ? 2520u : 1916u;
    m.refresh_16_16 = hz << 16;
    m.pixel_encoding = 0u;
    m.depth = 8u;
    m.colorimetry = 1u;
    m.eotf = is_secondary ? 0u : 1u;
    m.dynamic_range = 0u;
    return m;
}

/* Exact 22H374 QuartzCore 0x184616cc8..0x184616cd8 + 0x18451dfa8..0x18451e05c gate */
static bool qc_accepts_digital_mode(uint32_t signal_type, const PublishedMode *m, bool criteria_pick) {
    if (m->dynamic_range == 0u && m->colorimetry == 1u) {
        /* 0x184616cd0: cmp w8, #1; b.eq skip; 0x184616cd8: cbnz w21, reject */
        if (signal_type != 1u && m->eotf != 0u) {
            return false;
        }
    }
    if (criteria_pick) {
        /* 0x18451dfa8..0x18451dfb8: 23.9f <= hz <= 60.5f (0x42720000) */
        float hz = (float)m->refresh_16_16 * (1.0f / 65536.0f);
        if (!(hz >= 23.9f && hz <= 60.5f)) {
            return false;
        }
    }
    return true;
}

static HotplugOutcome qc_update_framebuffer_locked(uint32_t signal_type, const PublishedMode *m, bool criteria_pick) {
    HotplugOutcome out = { 1u, false };
    if (qc_accepts_digital_mode(signal_type, m, criteria_pick)) {
        out.set_display_device_idx = 2u;     /* 0x1844b35c4: SetDisplayDevice(fb, 2) */
        out.called_set_digital_out_mode = true; /* 0x1844b3ad4: SetDigitalOutMode */
    }
    return out;
}

int main(void) {
    /* Reproduce Wave 1 bug: SignalType=2 (AppleExternalDisplay) + old EOTF=1 @ 120Hz -> idx=1, zero SetDigitalOutMode */
    PublishedMode old_o2 = { 1080u, 2520u, 120u << 16, 0u, 8u, 1u, 1u, 0u };
    HotplugOutcome bug = qc_update_framebuffer_locked(2u, &old_o2, false);
    assert(bug.set_display_device_idx == 1u && !bug.called_set_digital_out_mode);

    /* EOTF=0 alone at 120Hz still fails criteria_pick (60.5f cap at 0x18451dfb4) */
    PublishedMode eotf0_120 = { 1080u, 2520u, 120u << 16, 0u, 8u, 1u, 0u, 0u };
    HotplugOutcome half = qc_update_framebuffer_locked(2u, &eotf0_120, true);
    assert(half.set_display_device_idx == 1u && !half.called_set_digital_out_mode);

    /* R8 fix: fIsSecondary=true publishes EOTF=0 @ 60Hz -> accepted by both ModeSet & criteria -> idx=2 + SetDigitalOutMode */
    PublishedMode r8_o2 = kernel_publish_mode(true, 120u);
    assert(r8_o2.eotf == 0u && (r8_o2.refresh_16_16 >> 16) == 60u);
    HotplugOutcome fixed_no_crit = qc_update_framebuffer_locked(2u, &r8_o2, false);
    HotplugOutcome fixed_crit = qc_update_framebuffer_locked(2u, &r8_o2, true);
    assert(fixed_no_crit.set_display_device_idx == 2u && fixed_no_crit.called_set_digital_out_mode);
    assert(fixed_crit.set_display_device_idx == 2u && fixed_crit.called_set_digital_out_mode);

    /* Zero regression on primary disp0 (fIsSecondary=false, SignalType=1): stays EOTF=1 @ 120Hz */
    PublishedMode disp0 = kernel_publish_mode(false, 120u);
    assert(disp0.eotf == 1u && (disp0.refresh_16_16 >> 16) == 120u);
    assert(qc_accepts_digital_mode(1u, &disp0, false));
    return 0;
}
""")
            subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            str(c_src), "-o", str(c_exe)], check=True, timeout=20)
            subprocess.run([str(c_exe)], check=True, timeout=10)

    def test_phase60_input_iomfb_races_patch_roundtrip_and_models(self):
        text = PATCH_0061.read_text()
        for sym in (
            "fPresenterSwap[SWAP_SIZE]",
            "fHotPlugClients[kFBMaxHotPlugSlots]",
            "MiniIOSurfaceCopy(fDefaultSurface->sid)",
            "MiniIOSurfaceDrop(s);",
            "bool latchAsync=false;",
            "swapPresentedLocked(swapID);",
            "memset(contact, 0, sizeof(contact));",
            "vol_state_lock",
        ):
            self.assertIn(sym, text, f"missing expected Phase 60 fix {sym} in 0061")

        files = {}
        cur = None
        for line in text.splitlines():
            if line.startswith("--- a/"):
                cur = line[6:]
                files[cur] = []
            elif line.startswith("+++ b/"):
                continue
            elif line.startswith("@@ ") and cur:
                start = int(re.match(r"@@ -(\d+)", line)[1])
                while len(files[cur]) < start - 1:
                    files[cur].append(f"/* unused context {len(files[cur])} */")
            elif cur and line.startswith((" ", "-")):
                files[cur].append(line[1:])
        originals = {rel: "\n".join(src) + "\n" for rel, src in files.items()}
        with tempfile.TemporaryDirectory(prefix="zizhan-p60-patch-") as td:
            for rel, content in originals.items():
                p = Path(td) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            for flags in (["--check", "--whitespace=error"], [], ["--reverse", "--check"], ["--reverse"]):
                subprocess.run(["git", "apply", *flags, str(PATCH_0061)], cwd=td, check=True,
                               capture_output=True, timeout=10)
            for rel, content in originals.items():
                self.assertEqual((Path(td) / rel).read_text(), content)

            # ASan/UBSan behavioral model verifying FTS pause/resume, power-key consumed_down pairing,
            # defaultSurface refcount under concurrent O-3 drop, and volume spinlock serialization.
            c_src = Path(td) / "p60_model.c"
            c_exe = Path(td) / "p60_model"
            c_src.write_text(r"""
#include <assert.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

/* 1. FTS pause/resume contact state machine (P1-4) */
typedef struct { bool down; uint32_t x, y; } Contact;
static Contact g_contact[10];
static uint32_t g_paused = 0, g_suppressed = 0;
static uint32_t g_posted_types[16];
static unsigned g_posted_n = 0;

static void fts_model_event(uint8_t ev, uint32_t id, uint32_t x, uint32_t y) {
    if (ev == 0x33u) {
        if (g_contact[id].down) {
            g_contact[id].down = false;
            if (!g_paused) { g_posted_types[g_posted_n++] = 3u; }
        }
        return;
    }
    if (g_paused) {
        g_suppressed++;
        return;
    }
    if (!g_contact[id].down) {
        g_posted_types[g_posted_n++] = 1u;
    } else if (ev == 0x13u) {
        g_posted_types[g_posted_n++] = 3u;
        g_posted_types[g_posted_n++] = 1u;
    } else if (g_contact[id].x != x || g_contact[id].y != y) {
        g_posted_types[g_posted_n++] = 2u;
    }
    g_contact[id].down = true;
    g_contact[id].x = x;
    g_contact[id].y = y;
}

/* 2. Power-key inject vs concurrent fold physical press (P1-6) */
static int g_swallowed_down = 0;
static int g_cover_clicks = 0;
static int g_lid_closed = 0;
static int mock_power_hook(int down) {
    if (down) {
        if (g_lid_closed) { g_swallowed_down = 1; return 1; }
        return 0;
    }
    if (__atomic_exchange_n(&g_swallowed_down, 0, __ATOMIC_ACQ_REL) != 0) {
        g_cover_clicks++;
        return 1;
    }
    return 0;
}

/* 3. defaultSurface refcount under concurrent O-3 drop (P0-3) */
typedef struct { int refs; uint32_t magic; } MockSurf;
static void surf_drop(MockSurf *s) {
    if (__atomic_sub_fetch(&s->refs, 1, __ATOMIC_ACQ_REL) == 0) {
        s->magic = 0xdeadbeefu;
        free(s);
    }
}

/* 4. Volume spinlock concurrent test (P1-5) */
static struct { uint32_t held_ms; uint8_t down; } g_vol[2];
static volatile uint32_t g_vol_lock = 0;
static uint32_t g_vol_fires = 0;
static unsigned vol_sample(uint32_t code, int down, uint32_t dt_ms) {
    unsigned idx = (code == 1u) ? 0u : 1u;
    unsigned fire = 0u;
    while (__atomic_exchange_n(&g_vol_lock, 1u, __ATOMIC_ACQUIRE) != 0u) {}
    if (!down) {
        g_vol[idx].down = 0; g_vol[idx].held_ms = 0;
    } else if (!g_vol[idx].down) {
        g_vol[idx].down = 1; g_vol[idx].held_ms = 0; fire = 1u;
    } else {
        uint32_t prev = g_vol[idx].held_ms;
        uint32_t next = (dt_ms > 0xffffu - prev) ? 0xffffu : (prev + dt_ms);
        g_vol[idx].held_ms = next;
        if (next >= 400u && (prev < 400u || (next - 400u) / 112u > (prev - 400u) / 112u)) {
            fire = 1u;
        }
    }
    __atomic_store_n(&g_vol_lock, 0u, __ATOMIC_RELEASE);
    if (fire) { __atomic_fetch_add(&g_vol_fires, 1u, __ATOMIC_RELAXED); }
    return fire;
}
static void *vol_worker(void *arg) {
    (void)arg;
    for (int i = 0; i < 200; ++i) {
        (void)vol_sample(1u, 1, 16u);
        (void)vol_sample(1u, 0, 0u);
    }
    return NULL;
}

int main(void) {
    /* Verify P1-4: paused ENTER never sets contact.down, resume clears, next ENTER emits DOWN */
    g_paused = 1;
    fts_model_event(0x13u, 0, 100, 200);
    assert(g_suppressed == 1 && !g_contact[0].down && g_posted_n == 0);
    memset(g_contact, 0, sizeof(g_contact));
    g_paused = 0;
    fts_model_event(0x13u, 0, 100, 200);
    assert(g_posted_n == 1 && g_posted_types[0] == 1u && g_contact[0].down);
    /* Second ENTER while already down emits UP then DOWN cleanly */
    fts_model_event(0x13u, 0, 300, 400);
    assert(g_posted_n == 3 && g_posted_types[1] == 3u && g_posted_types[2] == 1u);

    /* Verify P1-6: unfolded injectKey DOWN -> mid-sleep fold + physical press -> injectKey UP still posts HID UP */
    int hid_downs = 0, hid_ups = 0;
    g_lid_closed = 0;
    bool consumed_down = (mock_power_hook(1) != 0);
    assert(!consumed_down);
    hid_downs++;
    g_lid_closed = 1;
    assert(mock_power_hook(1) == 1); /* physical press swallowed while folded */
    if (consumed_down) {
        (void)mock_power_hook(0);
    } else {
        hid_ups++;
    }
    assert(hid_downs == 1 && hid_ups == 1 && g_swallowed_down == 1);
    assert(mock_power_hook(0) == 1 && g_cover_clicks == 1);

    /* Verify P0-3: retained defaultSurface survives O-3 drop until MakeSendRight finishes */
    MockSurf *def = (MockSurf *)calloc(1u, sizeof(*def));
    def->refs = 1; def->magic = 0x12345678u;
    __atomic_fetch_add(&def->refs, 1, __ATOMIC_ACQ_REL); /* MiniIOSurfaceCopy inside defaultSurface() */
    MockSurf *held = def;
    surf_drop(def); /* concurrent O-3 MiniIOSurfaceDrop(oldDef) */
    assert(held->refs == 1 && held->magic == 0x12345678u);
    surf_drop(held); /* caller MiniIOSurfaceDrop(s) after MakeSendRight */

    /* Verify P1-5: concurrent vol_sample threads run cleanly under ASan/UBSan */
    pthread_t t1, t2;
    assert(pthread_create(&t1, NULL, vol_worker, NULL) == 0);
    assert(pthread_create(&t2, NULL, vol_worker, NULL) == 0);
    pthread_join(t1, NULL);
    pthread_join(t2, NULL);
    assert(g_vol_fires > 0u);
    return 0;
}
""")
            subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            str(c_src), "-lpthread", "-o", str(c_exe)], check=True, timeout=20)
            subprocess.run([str(c_exe)], check=True, timeout=10)

    def test_phase65_xnu_audit_fixes_patch_roundtrip_and_models(self):
        text = PATCH_0062.read_text()
        for sym in (
            "bt_kctl_lock",
            "if (*len < sizeof(struct termios))",
            "stage_ui_lock",
            "PONG_RAMOOPS_IRQ_SAVE()",
            "zizhan_pm_callout_snapshot",
            "gZizhanPmCalloutSvc[64]",
            "__atomic_load_n(&gZizhanSleepCancelHook, __ATOMIC_ACQUIRE)",
            "__atomic_load_n(&zizhan_power_button_hook, __ATOMIC_ACQUIRE)",
            "__atomic_load_n(&zizhan_inject_apps_inited, __ATOMIC_ACQUIRE)",
        ):
            self.assertIn(sym, text, f"missing expected Phase 65 fix {sym} in 0062")

        files = {}
        cur = None
        for line in text.splitlines():
            if line.startswith("--- a/"):
                cur = line[6:]
                files[cur] = []
            elif line.startswith("+++ b/"):
                continue
            elif line.startswith("@@ ") and cur:
                start = int(re.match(r"@@ -(\d+)", line)[1])
                while len(files[cur]) < start - 1:
                    files[cur].append(f"/* unused context {len(files[cur])} */")
            elif cur and line.startswith((" ", "-")):
                files[cur].append(line[1:])
        originals = {rel: "\n".join(src) + "\n" for rel, src in files.items()}
        with tempfile.TemporaryDirectory(prefix="zizhan-p65-patch-") as td:
            for rel, content in originals.items():
                p = Path(td) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            for flags in (["--check", "--whitespace=error"], [], ["--reverse", "--check"], ["--reverse"]):
                subprocess.run(["git", "apply", *flags, str(PATCH_0062)], cwd=td, check=True,
                               capture_output=True, timeout=10)
            for rel, content in originals.items():
                self.assertEqual((Path(td) / rel).read_text(), content)

            c_src = Path(td) / "p65_model.c"
            c_exe = Path(td) / "p65_model"
            c_src.write_text(r"""
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

/* 1. F-0023-1/2/3: bt_kctl getopt short-buffer guard, connect/disconnect isolation, send retry bound */
typedef struct { uint64_t c_iflag, c_oflag, c_cflag, c_lflag; uint64_t c_ispeed, c_ospeed; } MockTermios;
static pthread_mutex_t g_kctl_mtx = PTHREAD_MUTEX_INITIALIZER;
static uint32_t g_kctl_connected = 0, g_kctl_unit = 0;
static MockTermios g_kctl_termios = { 0, 0, 0x300, 0, 115200, 115200 };

static int mock_kctl_connect(uint32_t unit) {
    pthread_mutex_lock(&g_kctl_mtx);
    if (g_kctl_connected) {
        pthread_mutex_unlock(&g_kctl_mtx);
        return EBUSY;
    }
    g_kctl_unit = unit;
    g_kctl_connected = 1;
    pthread_mutex_unlock(&g_kctl_mtx);
    return 0;
}
static int mock_kctl_disconnect(uint32_t unit) {
    pthread_mutex_lock(&g_kctl_mtx);
    if (g_kctl_connected && g_kctl_unit == unit) {
        g_kctl_connected = 0;
    }
    pthread_mutex_unlock(&g_kctl_mtx);
    return 0;
}
static int mock_kctl_getopt(void *data, size_t *len) {
    if (!len) { return 0; }
    if (data != NULL) {
        if (*len < sizeof(MockTermios)) {
            return EINVAL;
        }
        pthread_mutex_lock(&g_kctl_mtx);
        memcpy(data, &g_kctl_termios, sizeof(MockTermios));
        pthread_mutex_unlock(&g_kctl_mtx);
    }
    *len = sizeof(MockTermios);
    return 0;
}
static unsigned mock_kctl_send_bounded(size_t len, int (*tx_fn)(const uint8_t *, uint32_t)) {
    size_t done = 0;
    unsigned sleeps = 0;
    for (unsigned tries = 0; done < len && tries < 200; ) {
        int room = tx_fn(NULL, 0);
        if (room <= 0) { sleeps++; tries++; continue; }
        size_t chunk = len - done < (size_t)room ? len - done : (size_t)room;
        int sent = tx_fn((const uint8_t *)"abcd", (uint32_t)chunk);
        if (sent > 0) { done += (size_t)sent; }
        else { sleeps++; tries++; }
    }
    return sleeps;
}
static int racing_tx_always_zero(const uint8_t *buf, uint32_t len) {
    (void)len;
    return (buf == NULL) ? 64 : 0;
}

/* 2. F-0058-1: IOServicePM callout string snapshot eliminates dangling pointer UAF */
static volatile uint32_t g_pm_lock = 0;
static char g_pm_svc[64] = "-";
static char g_pm_drv[64] = "-";
static void pm_copy_str(char *dst, size_t dst_sz, const char *src) {
    size_t n = strlen(src);
    if (n >= dst_sz) { n = dst_sz - 1; }
    memcpy(dst, src, n);
    dst[n] = '\0';
}
static void pm_callout_set(const char *svc, const char *drv) {
    while (__atomic_exchange_n(&g_pm_lock, 1u, __ATOMIC_ACQUIRE) != 0u) {}
    if (svc != NULL) { pm_copy_str(g_pm_svc, sizeof(g_pm_svc), svc); }
    if (drv != NULL) { pm_copy_str(g_pm_drv, sizeof(g_pm_drv), drv); }
    __atomic_store_n(&g_pm_lock, 0u, __ATOMIC_RELEASE);
}
static void pm_callout_snapshot(char *svc_out, size_t svc_sz, char *drv_out, size_t drv_sz) {
    while (__atomic_exchange_n(&g_pm_lock, 1u, __ATOMIC_ACQUIRE) != 0u) {}
    pm_copy_str(svc_out, svc_sz, g_pm_svc[0] ? g_pm_svc : "-");
    pm_copy_str(drv_out, drv_sz, g_pm_drv[0] ? g_pm_drv : "-");
    __atomic_store_n(&g_pm_lock, 0u, __ATOMIC_RELEASE);
}

int main(void) {
    /* F-0023-1: short non-null buffer MUST return EINVAL without growing *len */
    uint8_t small[4] = {0};
    size_t slen = sizeof(small);
    assert(mock_kctl_getopt(small, &slen) == EINVAL);
    assert(slen == sizeof(small));
    /* NULL buffer size-probe MUST return 0 and exact sizeof(MockTermios) */
    size_t plen = 0;
    assert(mock_kctl_getopt(NULL, &plen) == 0 && plen == sizeof(MockTermios));
    /* Full buffer copy succeeds */
    MockTermios out;
    size_t flen = sizeof(out);
    assert(mock_kctl_getopt(&out, &flen) == 0 && flen == sizeof(out) && out.c_ospeed == 115200);

    /* F-0023-2: room > 0 with racing tx returning 0 terminates after 200 bounded retries */
    assert(mock_kctl_send_bounded(4, racing_tx_always_zero) == 200u);

    /* F-0023-3: second concurrent connect rejected with EBUSY; wrong-unit disconnect does not drop unit 1 */
    assert(mock_kctl_connect(1) == 0);
    assert(mock_kctl_connect(2) == EBUSY);
    assert(mock_kctl_disconnect(2) == 0 && g_kctl_connected == 1 && g_kctl_unit == 1);
    assert(mock_kctl_disconnect(1) == 0 && g_kctl_connected == 0);

    /* F-0058-1: dynamic service/driver names freed before watchdog snapshot -> zero UAF under ASan */
    char *dyn_svc = (char *)malloc(32);
    char *dyn_drv = (char *)malloc(32);
    strcpy(dyn_svc, "DynamicIOUserClient");
    strcpy(dyn_drv, "TransientDriver");
    pm_callout_set(dyn_svc, dyn_drv);
    memset(dyn_svc, 'X', 31);
    memset(dyn_drv, 'Y', 31);
    free(dyn_svc);
    free(dyn_drv);
    char snap_svc[64], snap_drv[64];
    pm_callout_snapshot(snap_svc, sizeof(snap_svc), snap_drv, sizeof(snap_drv));
    assert(strcmp(snap_svc, "DynamicIOUserClient") == 0);
    assert(strcmp(snap_drv, "TransientDriver") == 0);
    return 0;
}
""")
            subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            str(c_src), "-lpthread", "-o", str(c_exe)], check=True, timeout=20)
            subprocess.run([str(c_exe)], check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
