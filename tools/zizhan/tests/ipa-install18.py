#!/usr/bin/env python3
"""Host ASan/UBSan test runner for userland/zizhan-ipa-install18.h."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]


def extract_c_func(text: str, sig: str) -> str:
    start = text.index(sig)
    begin = text.index("{", start)
    depth, end = 1, begin + 1
    while depth:
        depth += (text[end] == "{") - (text[end] == "}")
        end += 1
    return text[start:end]


class IpaInstall18Tests(unittest.TestCase):
    def test_c_harness(self):
        cc = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
        self.assertIsNotNone(cc)
        src = Path(__file__).resolve().with_name("ipa-install18.c")
        with tempfile.TemporaryDirectory(prefix="zizhan-ipa-test-") as td:
            exe = Path(td) / "ipa-install18"
            subprocess.run(
                [cc, "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror",
                 "-fsanitize=address,undefined", str(src), "-o", str(exe)],
                check=True,
            )
            out = subprocess.check_output([str(exe)], text=True)
            self.assertIn("PASS ipa-install18", out)

    def test_nested_bundle_signing_policy_macos(self):
        if sys.platform != "darwin" or not shutil.which("xcrun"):
            return
        inst_m = (REPO / "userland/installer/ZizhanInstaller.m").read_text(encoding="utf-8")
        fn_inspect = extract_c_func(inst_m, "static int inspect_or_sign_macho_file(")
        fn_rec = extract_c_func(inst_m, "static BOOL sign_nested_bundles_recursive(")
        fn_top = extract_c_func(inst_m, "static BOOL sign_nested_bundles_in_app(")

        objc_src = f"""
#import <Foundation/Foundation.h>
#include <assert.h>
#include <sys/stat.h>
#include <unistd.h>
#include "zizhan-ipa-install18.h"

{fn_inspect}
{fn_rec}
{fn_top}

static void write_arm64_macho(NSString *path, int encrypted, int no_hdr_space) {{
    const size_t base_len = 0x4100u;
    NSMutableData *d = [NSMutableData dataWithLength:base_len];
    uint8_t *buf = (uint8_t *)d.mutableBytes;
    zizhan_ipa_put_le32(buf + 0,  0xfeedfacfu);
    zizhan_ipa_put_le32(buf + 4,  0x0100000cu);
    zizhan_ipa_put_le32(buf + 12, 6u);
    uint32_t off = 32u, ncmds = 0u;
    zizhan_ipa_put_le32(buf + off + 0, 0x19u);
    zizhan_ipa_put_le32(buf + off + 4, 152u);
    memcpy(buf + off + 8, "__TEXT", 6);
    zizhan_ipa_put_le64(buf + off + 24, 0ull);
    zizhan_ipa_put_le64(buf + off + 32, 0x4000ull);
    zizhan_ipa_put_le64(buf + off + 40, 0ull);
    zizhan_ipa_put_le64(buf + off + 48, 0x4000ull);
    zizhan_ipa_put_le32(buf + off + 64, 1u);
    memcpy(buf + off + 72, "__text", 6);
    memcpy(buf + off + 88, "__TEXT", 6);
    zizhan_ipa_put_le32(buf + off + 72 + 48, no_hdr_space ? 0x104u : 0x800u);
    off += 152u; ++ncmds;

    zizhan_ipa_put_le32(buf + off + 0, 0x19u);
    zizhan_ipa_put_le32(buf + off + 4, 72u);
    memcpy(buf + off + 8, "__LINKEDIT", 10);
    zizhan_ipa_put_le64(buf + off + 24, 0x4000ull);
    zizhan_ipa_put_le64(buf + off + 32, 0x4000ull);
    zizhan_ipa_put_le64(buf + off + 40, 0x4000ull);
    zizhan_ipa_put_le64(buf + off + 48, base_len - 0x4000ull);
    off += 72u; ++ncmds;

    if (encrypted) {{
        zizhan_ipa_put_le32(buf + off + 0, 0x2cu);
        zizhan_ipa_put_le32(buf + off + 4, 24u);
        zizhan_ipa_put_le32(buf + off + 8, 0x800u);
        zizhan_ipa_put_le32(buf + off + 12, 0x1000u);
        zizhan_ipa_put_le32(buf + off + 16, 1u);
        off += 24u; ++ncmds;
    }}
    zizhan_ipa_put_le32(buf + 16, ncmds);
    zizhan_ipa_put_le32(buf + 20, off - 32u);
    assert([d writeToFile:path atomically:YES]);
    chmod([path fileSystemRepresentation], 0644);
}}

int main(int argc, char **argv) {{
    @autoreleasepool {{
        assert(argc == 2);
        NSString *root = [NSString stringWithUTF8String:argv[1]];
        NSFileManager *fm = [NSFileManager defaultManager];

        /* 1. Valid unsigned nested .dylib + .appex + non-Mach-O resource .bundle -> YES,
         *    Mach-O signed & 0755, resource .bundle file stays 0644! */
        NSString *app1 = [root stringByAppendingPathComponent:@"Good.app"];
        NSString *fw1 = [app1 stringByAppendingPathComponent:@"Frameworks"];
        NSString *pi1 = [app1 stringByAppendingPathComponent:@"PlugIns/Share.appex"];
        NSString *bd1 = [app1 stringByAppendingPathComponent:@"PlugIns/Theme.bundle"];
        [fm createDirectoryAtPath:fw1 withIntermediateDirectories:YES attributes:nil error:nil];
        [fm createDirectoryAtPath:pi1 withIntermediateDirectories:YES attributes:nil error:nil];
        [fm createDirectoryAtPath:bd1 withIntermediateDirectories:YES attributes:nil error:nil];
        NSString *dylib1 = [fw1 stringByAppendingPathComponent:@"LibA.dylib"];
        NSString *appex1 = [pi1 stringByAppendingPathComponent:@"Share"];
        NSString *res1 = [bd1 stringByAppendingPathComponent:@"Theme"];
        write_arm64_macho(dylib1, 0, 0);
        write_arm64_macho(appex1, 0, 0);
        [@"tiny-json-resource" writeToFile:res1 atomically:YES encoding:NSUTF8StringEncoding error:nil];
        chmod([res1 fileSystemRepresentation], 0644);

        NSString *err = nil;
        assert(sign_nested_bundles_in_app(app1, @"com.test.good", &err) == YES);
        struct stat st;
        assert(lstat([dylib1 fileSystemRepresentation], &st) == 0 && (st.st_mode & 0777) == 0755);
        assert(lstat([appex1 fileSystemRepresentation], &st) == 0 && (st.st_mode & 0777) == 0755);
        assert(lstat([res1 fileSystemRepresentation], &st) == 0 && (st.st_mode & 0777) == 0644);

        /* 2. FairPlay-encrypted nested .dylib -> aborts with NO & keeps 0644 */
        NSString *app2 = [root stringByAppendingPathComponent:@"Enc.app"];
        NSString *fw2 = [app2 stringByAppendingPathComponent:@"Frameworks"];
        [fm createDirectoryAtPath:fw2 withIntermediateDirectories:YES attributes:nil error:nil];
        NSString *dylib2 = [fw2 stringByAppendingPathComponent:@"EncLib.dylib"];
        write_arm64_macho(dylib2, 1, 0);
        err = nil;
        assert(sign_nested_bundles_in_app(app2, @"com.test.enc", &err) == NO);
        assert(err != nil && [err containsString:@"FairPlay"]);
        assert(lstat([dylib2 fileSystemRepresentation], &st) == 0 && (st.st_mode & 0777) == 0644);

        /* 3. Unsigned nested .framework with no header space -> aborts with NO */
        NSString *app3 = [root stringByAppendingPathComponent:@"NoSpace.app"];
        NSString *fw3 = [app3 stringByAppendingPathComponent:@"Frameworks/Tight.framework"];
        [fm createDirectoryAtPath:fw3 withIntermediateDirectories:YES attributes:nil error:nil];
        write_arm64_macho([fw3 stringByAppendingPathComponent:@"Tight"], 0, 1);
        err = nil;
        assert(sign_nested_bundles_in_app(app3, @"com.test.nospace", &err) == NO);
        assert(err != nil);
    }}
    return 0;
}}
"""
        with tempfile.TemporaryDirectory(prefix="zizhan-ipa-nested-") as td:
            td_p = Path(td)
            src_m = td_p / "nested_test.m"
            bin_p = td_p / "nested_test"
            stage_p = td_p / "stage"
            stage_p.mkdir()
            src_m.write_text(objc_src, encoding="utf-8")
            subprocess.run(
                ["xcrun", "--sdk", "macosx", "clang", "-fobjc-arc", "-Wall", "-Wextra", "-Werror",
                 "-I" + str(REPO / "userland"), str(src_m), "-framework", "Foundation", "-o", str(bin_p)],
                check=True,
                timeout=30,
            )
            subprocess.run([str(bin_p), str(stage_p)], check=True, timeout=15)


if __name__ == "__main__":
    unittest.main()
