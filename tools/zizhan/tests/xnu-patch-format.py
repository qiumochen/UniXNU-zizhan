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
            for flags in (["--check"], [], ["--reverse", "--check"], ["--reverse"]):
                subprocess.run(["git", "apply", *flags, str(PATCH_0060)], cwd=td, check=True,
                               capture_output=True, timeout=10)
            for rel, content in originals.items():
                self.assertEqual((Path(td) / rel).read_text(), content)


if __name__ == "__main__":
    unittest.main()
