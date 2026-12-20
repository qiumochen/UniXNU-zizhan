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
    depth, end, n = 1, begin + 1, len(text)
    in_str = None
    in_line_comment = False
    in_block_comment = False
    while depth and end < n:
        ch = text[end]
        nxt = text[end + 1] if end + 1 < n else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            end += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                end += 2
            else:
                end += 1
            continue
        if in_str:
            if ch == "\\":
                end += 2
                continue
            if ch == in_str:
                in_str = None
            end += 1
            continue
        if ch == "/" and nxt == "/":
            in_line_comment = True
            end += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            end += 2
            continue
        if ch in ('"', "'"):
            in_str = ch
            end += 1
            continue
        depth += (ch == "{") - (ch == "}")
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
                [cc, "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-Werror=misleading-indentation",
                 "-fsanitize=address,undefined", str(src), "-o", str(exe)],
                check=True,
            )
            out = subprocess.check_output([str(exe)], text=True)
            self.assertIn("PASS ipa-install18", out)

    def test_nested_bundle_signing_policy_macos(self):
        if sys.platform != "darwin" or not shutil.which("xcrun"):
            return
        inst_m = (REPO / "userland/installer/ZizhanInstaller.m").read_text(encoding="utf-8")
        fn_stream = extract_c_func(inst_m, "static int resign_thin_macho_file_streaming(")
        fn_inspect = extract_c_func(inst_m, "static int inspect_or_sign_macho_file(")
        fn_rec = extract_c_func(inst_m, "static BOOL sign_nested_bundles_recursive(")
        fn_top = extract_c_func(inst_m, "static BOOL sign_nested_bundles_in_app(")

        objc_src = f"""
#import <Foundation/Foundation.h>
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include "zizhan-ipa-install18.h"

{fn_stream}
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

    def test_d2_07_uninstall_ls_guard_and_iconstate_fsync_macos(self):
        if sys.platform != "darwin" or not shutil.which("xcrun"):
            return
        inst_m = (REPO / "userland/installer/ZizhanInstaller.m").read_text(encoding="utf-8")
        # Verify uninstallBundleID: guards _LSPrivateRebuild... with zizhan_ipa_uninstall_needs_ls_rebuild
        uninst_start = inst_m.index("- (BOOL)uninstallBundleID:(NSString *)bid {")
        inst_start = inst_m.index("- (BOOL)installIpaAtPath:(NSString *)ipaPath", uninst_start)
        uninst_slice = inst_m[uninst_start:inst_start]
        self.assertIn("zizhan_ipa_uninstall_needs_ls_rebuild(miDone ? 1 : 0, ws != nil ? 1 : 0)", uninst_slice)
        self.assertIn("return miDone || lsDone;", uninst_slice)

        fn_fsync = extract_c_func(inst_m, "static void fsync_file_and_parent_dir(")
        fn_rewrite = extract_c_func(inst_m, "static BOOL rewrite_springboard_icon_state_paths(")

        objc_src = f"""
#import <Foundation/Foundation.h>
#import <objc/message.h>
#import <objc/runtime.h>
#include <assert.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include "zizhan-ipa-install18.h"

{fn_fsync}
{fn_rewrite}

@interface MockLSWorkspace : NSObject
@property (nonatomic, assign) int rebuildCalls;
@property (nonatomic, assign) int uninstallCalls;
@end

@implementation MockLSWorkspace
- (BOOL)uninstallApplication:(NSString *)bid withOptions:(NSDictionary *)opts {{
    (void)bid; (void)opts;
    self.uninstallCalls += 1;
    return YES;
}}
- (BOOL)_LSPrivateRebuildApplicationDatabasesForSystemApps:(BOOL)sys internal:(BOOL)intl user:(BOOL)usr {{
    (void)sys; (void)intl; (void)usr;
    self.rebuildCalls += 1;
    return YES;
}}
@end

static void run_uninstall_tail(BOOL miDone, id ws, NSString *bid) {{
    if (!miDone && ws) {{
        SEL sUninst = sel_registerName("uninstallApplication:withOptions:");
        if ([ws respondsToSelector:sUninst]) {{
            ((BOOL(*)(id, SEL, id, id))objc_msgSend)(ws, sUninst, bid, nil);
        }}
    }}
    if (zizhan_ipa_uninstall_needs_ls_rebuild(miDone ? 1 : 0, ws != nil ? 1 : 0)) {{
        SEL sRebuild = sel_registerName("_LSPrivateRebuildApplicationDatabasesForSystemApps:internal:user:");
        if ([ws respondsToSelector:sRebuild]) {{
            ((BOOL(*)(id, SEL, BOOL, BOOL, BOOL))objc_msgSend)(ws, sRebuild, NO, NO, YES);
        }}
    }}
}}

int main(int argc, char **argv) {{
    @autoreleasepool {{
        assert(argc == 2);
        NSString *root = [NSString stringWithUTF8String:argv[1]];
        NSArray<NSString *> *targets = @[@"com.zizhan.installer", @"com.zizhan.demoapp", @"com.zizhan.compatsuite"];

        /* 1. miDone=YES -> 0 LS rebuild calls; miDone=NO -> 1 LS rebuild call */
        MockLSWorkspace *ws = [[MockLSWorkspace alloc] init];
        run_uninstall_tail(YES, ws, @"com.example.a");
        assert(ws.uninstallCalls == 0 && ws.rebuildCalls == 0);
        run_uninstall_tail(NO, ws, @"com.example.b");
        assert(ws.uninstallCalls == 1 && ws.rebuildCalls == 1);

        /* 2. Missing IconState.plist -> clean SKIP returning NO */
        NSString *missingPath = [root stringByAppendingPathComponent:@"MissingIconState.plist"];
        assert(rewrite_springboard_icon_state_paths(@[missingPath], targets, NO) == NO);

        /* 3. Corrupt IconState.plist -> clean fallback returning NO */
        NSString *corruptPath = [root stringByAppendingPathComponent:@"CorruptIconState.plist"];
        [@"not-a-plist-binary" writeToFile:corruptPath atomically:YES encoding:NSUTF8StringEncoding error:nil];
        assert(rewrite_springboard_icon_state_paths(@[corruptPath], targets, NO) == NO);

        /* 4. Valid IconState.plist with 1 widget + 16 icons -> pins 3 targets after widget & overflows 2 icons to Page 2 */
        NSMutableArray *p0 = [NSMutableArray array];
        [p0 addObject:@{{@"widgetIdentifier": @"com.apple.weather"}}];
        for (int i = 0; i < 16; ++i) {{
            [p0 addObject:[NSString stringWithFormat:@"com.stock.app%d", i]];
        }}
        NSDictionary *validDict = @{{@"iconLists": @[p0]}};
        NSString *validPath = [root stringByAppendingPathComponent:@"IconState.plist"];
        NSData *raw = [NSPropertyListSerialization dataWithPropertyList:validDict
                                                                 format:NSPropertyListBinaryFormat_v1_0
                                                                options:0 error:nil];
        assert([raw writeToFile:validPath atomically:YES]);
        assert(rewrite_springboard_icon_state_paths(@[validPath], targets, NO) == YES);

        NSDictionary *after = [NSDictionary dictionaryWithContentsOfFile:validPath];
        NSArray *lists = after[@"iconLists"];
        assert(lists.count == 2);
        NSArray *afterP0 = lists[0];
        NSArray *afterP1 = lists[1];
        assert(afterP0.count == 17);
        assert([afterP0[1] isEqualToString:@"com.zizhan.installer"]);
        assert([afterP0[2] isEqualToString:@"com.zizhan.demoapp"]);
        assert([afterP0[3] isEqualToString:@"com.zizhan.compatsuite"]);
        assert(afterP1.count == 3);

        /* 5. DU-344: 75-icon multi-page stress (4 pages) preserves every icon with 0 drops/duplicates */
        NSMutableArray *mp0 = [NSMutableArray array];
        [mp0 addObject:@{{@"widgetIdentifier": @"com.apple.clock"}}];
        for (int i = 0; i < 16; ++i) {{
            [mp0 addObject:[NSString stringWithFormat:@"com.user.p0.app%d", i]];
        }}
        NSMutableArray *mp1 = [NSMutableArray array];
        for (int i = 0; i < 20; ++i) {{
            [mp1 addObject:[NSString stringWithFormat:@"com.user.p1.app%d", i]];
        }}
        NSMutableArray *mp2 = [NSMutableArray array];
        for (int i = 0; i < 20; ++i) {{
            [mp2 addObject:[NSString stringWithFormat:@"com.user.p2.app%d", i]];
        }}
        NSMutableArray *mp3 = [NSMutableArray array];
        for (int i = 0; i < 19; ++i) {{
            [mp3 addObject:[NSString stringWithFormat:@"com.user.p3.app%d", i]];
        }}
        [mp2 addObject:@"com.zizhan.installer"];
        NSString *multiPath = [root stringByAppendingPathComponent:@"IconState75.plist"];
        NSData *mraw = [NSPropertyListSerialization dataWithPropertyList:@{{@"iconLists": @[mp0, mp1, mp2, mp3]}}
                                                                  format:NSPropertyListBinaryFormat_v1_0
                                                                 options:0 error:nil];
        assert([mraw writeToFile:multiPath atomically:YES]);
        assert(rewrite_springboard_icon_state_paths(@[multiPath], targets, NO) == YES);
        NSDictionary *mafter = [NSDictionary dictionaryWithContentsOfFile:multiPath];
        NSArray *mlists = mafter[@"iconLists"];
        assert(mlists.count == 4);
        NSMutableSet *seen = [NSMutableSet set];
        NSUInteger totalStrings = 0;
        for (NSArray *pg in mlists) {{
            for (id item in pg) {{
                if ([item isKindOfClass:[NSString class]]) {{
                    assert(![seen containsObject:item]);
                    [seen addObject:item];
                    totalStrings++;
                }}
            }}
        }}
        /* 16 + 20 + 20 + 19 original user apps + 3 pinned zizhan targets = 78 unique string icons */
        assert(totalStrings == 78);
        assert([mlists[0] count] == 17);
    }}
    return 0;
}}
"""
        with tempfile.TemporaryDirectory(prefix="zizhan-ipa-d207-") as td:
            td_p = Path(td)
            src_m = td_p / "d207_test.m"
            bin_p = td_p / "d207_test"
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

            # Also verify full ZizhanInstaller.m compiles cleanly against ARM64 iOS 18 SDK (-Werror)
            sdk = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
            subprocess.run(
                ["xcrun", "--sdk", "iphoneos", "clang", "-target", "arm64-apple-ios18.0",
                 "-isysroot", sdk, "-Os", "-fobjc-arc", "-fblocks", "-Wall", "-Wextra", "-Werror",
                 "-c", str(REPO / "userland/installer/ZizhanInstaller.m"), "-o", str(td_p / "ZizhanInstaller.o")],
                check=True,
                timeout=60,
            )

    def test_installd_adhoc_signer_type_not_local_key(self):
        ui_c = (REPO / "userland/ui_compat18.c").read_text(encoding="utf-8")
        fn = extract_c_func(ui_c, "static id zizhan_mi_validate_and_copy(")
        # 22H374 InstalledContentLibrary maps MIS signer type 6 -> MICodeSignerTypeLocalSigningKey (5),
        # which rejects third-party IPAs lacking com.apple.developer.app-management-domain.
        # AdHoc is 1 (MICodeSignerTypeAdHoc).
        self.assertIn("int stype=1;", fn)
        self.assertNotIn("int stype=6;", fn)

    def test_streaming_upload_invariants_and_part_cleanup(self):
        # DU-114: Verify ZizhanInstaller :8088 PUT /upload uses constant-RAM streaming (256 KiB chunk),
        # safe O_CREAT|O_EXCL|O_NOFOLLOW .part.<uuid> temp files, atomic fsync+rename on exact
        # written==contentLen, and guaranteed unlink(part) on interrupted/partial uploads.
        inst_m = (REPO / "userland/installer/ZizhanInstaller.m").read_text(encoding="utf-8")
        self.assertIn("const long long kMaxUpload = (12LL << 30);", inst_m)
        self.assertIn("const size_t kChunk = 262144;", inst_m)
        self.assertIn("O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC", inst_m)
        self.assertIn("if (ioOk && written == contentLen && fsync(fd) == 0 && close(fd) == 0)", inst_m)
        self.assertIn("(void)unlink([part fileSystemRepresentation]);", inst_m)
        # Phase 82: streaming signer 64-bit sb_len overflow guard, padding retry loop, direct ARC call,
        # real uninstall BOOL status & active_job, and hidden-file/.tipa reloadAll parity.
        self.assertIn("(uint64_t)aligned_limit + sb_len64 > 0xffffffffull", inst_m)
        self.assertIn("ok = [gMainController installIpaAtPath:ipaPath installedBundleOut:&bid errorMessage:&err];", inst_m)
        self.assertIn("BOOL uninstOk = [gMainController uninstallBundleID:bidStr];", inst_m)
        self.assertIn('if ([n hasPrefix:@"."])', inst_m)
        self.assertIn('[low hasSuffix:@".tipa"]', inst_m)

    def test_http8088_batch_routes_error_codes_and_idle_timer(self):
        # DU-138 / DU-189: Verify :8088 HTTP status/install/uninstall routes enforce standardized
        # JSON error codes (400/404/409/411/413/500/507), disk headroom precheck, trylock mutex,
        # protect system bundle IDs from uninstall, and keep idleTimerDisabled=YES.
        inst_m = (REPO / "userland/installer/ZizhanInstaller.m").read_text(encoding="utf-8")
        self.assertIn('strncmp(hdr, "GET /status", 11) == 0', inst_m)
        self.assertIn('strncmp(hdr, "POST /install", 13) == 0', inst_m)
        self.assertIn('strncmp(hdr, "POST /uninstall", 15) == 0', inst_m)
        self.assertIn('send_http_json_err(cfd, 400, "Bad Request"', inst_m)
        self.assertIn('send_http_json_err(cfd, 404, "Not Found"', inst_m)
        self.assertIn('send_http_json_err(cfd, 409, "Conflict"', inst_m)
        self.assertIn('send_http_json_err(cfd, 507, "Insufficient Storage"', inst_m)
        self.assertIn('send_http_json_err(cfd, 500, "Internal Server Error"', inst_m)
        self.assertIn('send_http_json_err(cfd, 431, "Request Header Fields Too Large"', inst_m)
        self.assertIn("dupContentLen", inst_m)
        self.assertIn("signal(SIGPIPE, SIG_IGN);", inst_m)
        self.assertIn('[sub hasSuffix:@".framework"] || [sub hasSuffix:@".appex"]', inst_m)
        self.assertIn('[rawFbid containsString:@"$("]', inst_m)
        self.assertIn("pthread_mutex_trylock(&gHttpInstallLock)", inst_m)
        self.assertIn("zizhan_ipa_disk_headroom_ok(", inst_m)
        self.assertIn('拒绝卸载无效或受保护的 Bundle ID', inst_m)
        self.assertIn("application.idleTimerDisabled = YES;", inst_m)

    def test_uat54_uat58_installer_rpath_eocd_space_and_watch_guards(self):
        inst_m = (REPO / "userland/installer/ZizhanInstaller.m").read_text(encoding="utf-8")
        self.assertIn("zizhan_macho_links_rpath_swift(", inst_m)
        self.assertIn('zizhan_macho_inject_rpath_inplace(hdrBuf, hdrCap, "/usr/lib/swift"', inst_m)
        self.assertIn("zizhan_ipa_check_free_space(", inst_m)
        self.assertIn("zizhan_ipa_validate_zip_eocd(", inst_m)
        self.assertIn("zizhan_ipa_is_watch_stub_relpath(", inst_m)


if __name__ == "__main__":
    unittest.main()
