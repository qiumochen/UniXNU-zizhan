/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "../../../userland/zizhan-ipa-install18.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void build_synthetic_macho64(uint8_t *buf, size_t total_len, int with_encrypt, uint32_t cryptid) {
    memset(buf, 0, total_len);
    /* mach_header_64 */
    zizhan_ipa_put_le32(buf + 0,  0xfeedfacfu);
    zizhan_ipa_put_le32(buf + 4,  0x0100000cu); /* CPU_TYPE_ARM64 */
    zizhan_ipa_put_le32(buf + 8,  0u);
    zizhan_ipa_put_le32(buf + 12, 2u);          /* MH_EXECUTE */

    uint32_t off = 32u;
    uint32_t ncmds = 0;

    /* LC_SEGMENT_64 __TEXT (72 + 1 section * 80 = 152 bytes) */
    zizhan_ipa_put_le32(buf + off + 0, 0x19u);
    zizhan_ipa_put_le32(buf + off + 4, 152u);
    memcpy(buf + off + 8, "__TEXT", 6);
    zizhan_ipa_put_le64(buf + off + 24, 0x100000000ull);
    zizhan_ipa_put_le64(buf + off + 32, 0x4000ull);
    zizhan_ipa_put_le64(buf + off + 40, 0ull);
    zizhan_ipa_put_le64(buf + off + 48, 0x4000ull);
    zizhan_ipa_put_le32(buf + off + 56, 5u);
    zizhan_ipa_put_le32(buf + off + 60, 5u);
    zizhan_ipa_put_le32(buf + off + 64, 1u); /* 1 section */
    /* section_64 __text at fileoff 0x800 */
    memcpy(buf + off + 72, "__text", 6);
    memcpy(buf + off + 88, "__TEXT", 6);
    zizhan_ipa_put_le32(buf + off + 72 + 48, 0x800u);
    off += 152u;
    ++ncmds;

    /* LC_SEGMENT_64 __LINKEDIT at fileoff 0x4000 */
    zizhan_ipa_put_le32(buf + off + 0, 0x19u);
    zizhan_ipa_put_le32(buf + off + 4, 72u);
    memcpy(buf + off + 8, "__LINKEDIT", 10);
    zizhan_ipa_put_le64(buf + off + 24, 0x100004000ull);
    zizhan_ipa_put_le64(buf + off + 32, 0x4000ull);
    zizhan_ipa_put_le64(buf + off + 40, 0x4000ull);
    zizhan_ipa_put_le64(buf + off + 48, total_len - 0x4000ull);
    zizhan_ipa_put_le32(buf + off + 56, 1u);
    zizhan_ipa_put_le32(buf + off + 60, 1u);
    off += 72u;
    ++ncmds;

    if (with_encrypt) {
        zizhan_ipa_put_le32(buf + off + 0, 0x2cu); /* LC_ENCRYPTION_INFO_64 */
        zizhan_ipa_put_le32(buf + off + 4, 24u);
        zizhan_ipa_put_le32(buf + off + 8, 0x800u);
        zizhan_ipa_put_le32(buf + off + 12, 0x1000u);
        zizhan_ipa_put_le32(buf + off + 16, cryptid);
        off += 24u;
        ++ncmds;
    }

    zizhan_ipa_put_le32(buf + 16, ncmds);
    zizhan_ipa_put_le32(buf + 20, off - 32u);
    /* Put deterministic arm64 ret instruction in __text */
    zizhan_ipa_put_le32(buf + 0x800u, 0xd65f03c0u);
}

static void test_sha256_vector(void) {
    /* NIST SHA-256("abc") = ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad */
    uint8_t dig[32];
    zizhan_ipa_sha256((const uint8_t *)"abc", 3, dig);
    static const uint8_t kExp[8] = {0xbau, 0x78u, 0x16u, 0xbfu, 0x8fu, 0x01u, 0xcfu, 0xeau};
    assert(memcmp(dig, kExp, 8) == 0);
}

static void test_fairplay_rejection_and_decrypted_pass(void) {
    uint8_t bin[0x4200];
    ZizhanMachoReport rep;

    /* FairPlay encrypted (cryptid = 1) must be rejected cleanly */
    build_synthetic_macho64(bin, sizeof(bin), 1, 1u);
    assert(zizhan_macho_inspect(bin, sizeof(bin), &rep) == ZIZHAN_IPA_ERR_FAIRPLAY_ENCRYPTED);
    assert(rep.has_encryption_info == 1u && rep.cryptid == 1u);

    /* Decrypted (cryptid = 0) passes inspection */
    build_synthetic_macho64(bin, sizeof(bin), 1, 0u);
    assert(zizhan_macho_inspect(bin, sizeof(bin), &rep) == ZIZHAN_IPA_OK);
    assert(rep.has_encryption_info == 1u && rep.cryptid == 0u);
    assert(rep.has_code_sig == 0u);
}

static void test_adhoc_4k_sign_and_re_inspect(void) {
    const size_t base_len = 0x4100u;
    const size_t cap = base_len + zizhan_macho_adhoc_blob_bound(base_len, "com.zizhan.demoapp");
    uint8_t *bin = (uint8_t *)calloc(1, cap);
    assert(bin != NULL);
    build_synthetic_macho64(bin, base_len, 1, 0u);

    size_t signed_len = 0;
    assert(zizhan_macho_sign_adhoc_4k(bin, base_len, cap, "com.zizhan.demoapp", &signed_len) == ZIZHAN_IPA_OK);
    assert(signed_len > base_len && signed_len <= cap);

    ZizhanMachoReport rep;
    assert(zizhan_macho_inspect(bin, signed_len, &rep) == ZIZHAN_IPA_OK);
    assert(rep.has_code_sig == 1u);
    assert(rep.cd_page_shift == 12u && rep.cd_page_bytes == 4096u);
    assert(rep.cd_hash_type == 2u);
    assert(strcmp(rep.signing_id, "com.zizhan.demoapp") == 0);
    assert(rep.entitlements_len > 64u && rep.entitlements_len < 640u);
    {
        char xml_copy[640];
        memcpy(xml_copy, bin + rep.entitlements_off, rep.entitlements_len);
        xml_copy[rep.entitlements_len] = '\0';
        assert(strstr(xml_copy, "keychain-access-groups") != NULL);
        assert(strstr(xml_copy, "group.com.zizhan.shared") != NULL);
    }
    int nonzero_cdhash = 0;
    for (unsigned i = 0; i < 20; ++i) nonzero_cdhash |= rep.cdhash[i];
    assert(nonzero_cdhash != 0);

    /* Also wrap inside a Universal FAT header (x86_64 dummy slice + arm64 signed slice) */
    const size_t fat_off = 0x1000u;
    const size_t fat_len = fat_off + signed_len;
    uint8_t *fat = (uint8_t *)calloc(1, fat_len);
    assert(fat != NULL);
    zizhan_ipa_put_be32(fat + 0, 0xcafebabeu);
    zizhan_ipa_put_be32(fat + 4, 2u);
    /* arch 0: x86_64 */
    zizhan_ipa_put_be32(fat + 8,  0x01000007u);
    zizhan_ipa_put_be32(fat + 16, 0x200u);
    zizhan_ipa_put_be32(fat + 20, 64u);
    /* arch 1: arm64 */
    zizhan_ipa_put_be32(fat + 28, 0x0100000cu);
    zizhan_ipa_put_be32(fat + 36, (uint32_t)fat_off);
    zizhan_ipa_put_be32(fat + 40, (uint32_t)signed_len);
    memcpy(fat + fat_off, bin, signed_len);

    ZizhanMachoReport frep;
    assert(zizhan_macho_inspect(fat, fat_len, &frep) == ZIZHAN_IPA_OK);
    assert(frep.slice_offset == fat_off);
    assert(frep.has_code_sig == 1u);
    assert(memcmp(frep.cdhash, rep.cdhash, 20) == 0);

    free(fat);
    free(bin);
}

static void test_16k_pagesize_and_entitlements_inspect(void) {
    uint8_t bin[0x4400];
    build_synthetic_macho64(bin, 0x4100u, 0, 0u);
    /* Manually attach a 16K-page (shift=14) CodeDirectory + XML Entitlements blob (0xfade7171) */
    const uint32_t ncmds = zizhan_ipa_le32(bin + 16u);
    const uint32_t sizeofcmds = zizhan_ipa_le32(bin + 20u);
    const uint32_t cs_off = 0x4100u;
    const char *xml = "<?xml version=\"1.0\"?><plist><dict><key>get-task-allow</key><true/></dict></plist>";
    const uint32_t xml_len = (uint32_t)strlen(xml);
    const uint32_t ent_blob_len = 8u + xml_len;
    const uint32_t cd_len = 64u;
    const uint32_t sb_len = 28u + cd_len + ent_blob_len;

    zizhan_ipa_put_le32(bin + 32u + sizeofcmds + 0, 0x1du);
    zizhan_ipa_put_le32(bin + 32u + sizeofcmds + 4, 16u);
    zizhan_ipa_put_le32(bin + 32u + sizeofcmds + 8, cs_off);
    zizhan_ipa_put_le32(bin + 32u + sizeofcmds + 12, sb_len);
    zizhan_ipa_put_le32(bin + 16u, ncmds + 1u);
    zizhan_ipa_put_le32(bin + 20u, sizeofcmds + 16u);

    uint8_t *sb = bin + cs_off;
    zizhan_ipa_put_be32(sb + 0, 0xfade0cc0u);
    zizhan_ipa_put_be32(sb + 4, sb_len);
    zizhan_ipa_put_be32(sb + 8, 2u);
    zizhan_ipa_put_be32(sb + 12, 0u);
    zizhan_ipa_put_be32(sb + 16, 28u);
    zizhan_ipa_put_be32(sb + 20, 5u);
    zizhan_ipa_put_be32(sb + 24, 28u + cd_len);

    uint8_t *cd = sb + 28u;
    zizhan_ipa_put_be32(cd + 0, 0xfade0c02u);
    zizhan_ipa_put_be32(cd + 4, cd_len);
    zizhan_ipa_put_be32(cd + 8, 0x20400u);
    zizhan_ipa_put_be32(cd + 20, 48u); /* ident at +48 */
    cd[36] = 32u;
    cd[37] = 2u;
    cd[39] = 14u; /* 16384-byte page signature! */
    memcpy(cd + 48u, "com.16k.app", 12u);

    uint8_t *eb = sb + 28u + cd_len;
    zizhan_ipa_put_be32(eb + 0, 0xfade7171u);
    zizhan_ipa_put_be32(eb + 4, ent_blob_len);
    memcpy(eb + 8u, xml, xml_len);

    ZizhanMachoReport rep;
    assert(zizhan_macho_inspect(bin, cs_off + sb_len, &rep) == ZIZHAN_IPA_OK);
    assert(rep.has_code_sig == 1u);
    assert(rep.cd_page_shift == 14u && rep.cd_page_bytes == 16384u);
    assert(strcmp(rep.signing_id, "com.16k.app") == 0);
    assert(rep.entitlements_len == xml_len);
    assert(memcmp(bin + rep.entitlements_off, xml, xml_len) == 0);
}

static void test_zip_relpath_and_upload_sanitizers(void) {
    /* 1. ZIP entry path traversal, harmless './' tolerance & separator checks */
    assert(zizhan_ipa_safe_zip_relpath("Payload/Demo.app/Demo") == 1);
    assert(zizhan_ipa_safe_zip_relpath("./Payload/Demo.app/Demo") == 1);
    assert(zizhan_ipa_safe_zip_relpath("././Payload/./Demo.app/Info.plist") == 1);
    assert(zizhan_ipa_safe_zip_relpath("Payload/Demo.app/PlugIns/Ext.appex/Frameworks/Foo.framework/Foo") == 1);
    assert(zizhan_ipa_safe_zip_relpath("") == 0);
    assert(zizhan_ipa_safe_zip_relpath(".") == 0);
    assert(zizhan_ipa_safe_zip_relpath("./") == 0);
    assert(zizhan_ipa_safe_zip_relpath("./.") == 0);
    assert(zizhan_ipa_safe_zip_relpath("/etc/passwd") == 0);
    assert(zizhan_ipa_safe_zip_relpath("../outside") == 0);
    assert(zizhan_ipa_safe_zip_relpath("./../outside") == 0);
    assert(zizhan_ipa_safe_zip_relpath("Payload/..") == 0);
    assert(zizhan_ipa_safe_zip_relpath("Payload/../../var/mobile/test") == 0);
    assert(zizhan_ipa_safe_zip_relpath("Payload\\..\\evil.dylib") == 0);
    assert(zizhan_ipa_safe_zip_relpath("Payload/bad\nname") == 0);

    char cleaned[128];
    assert(zizhan_ipa_clean_zip_relpath(".", cleaned, sizeof(cleaned)) == 0);
    assert(zizhan_ipa_clean_zip_relpath("./", cleaned, sizeof(cleaned)) == 0);
    assert(zizhan_ipa_clean_zip_relpath("./Payload/./Demo.app/Demo", cleaned, sizeof(cleaned)) == 1);
    assert(strcmp(cleaned, "Payload/Demo.app/Demo") == 0);
    assert(zizhan_ipa_clean_zip_relpath("./../evil", cleaned, sizeof(cleaned)) == -1);

    /* 32-bit armv7 Mach-O (0xfeedface) must report NO_ARM64_SLICE rather than NOT_MACHO */
    uint8_t mh32[64];
    memset(mh32, 0, sizeof(mh32));
    zizhan_ipa_put_le32(mh32, 0xfeedfaceu);
    ZizhanMachoReport rep32;
    assert(zizhan_macho_inspect(mh32, sizeof(mh32), &rep32) == ZIZHAN_IPA_ERR_NO_ARM64_SLICE);

    /* 2. HTTP upload `?name=` percent-decoding, traversal defense & UTF-8-safe `.ipa` suffix */
    char fname[40];
    zizhan_ipa_sanitize_upload_name("..%2F..%2Fetc%2Fpasswd", 22u, fname, sizeof(fname));
    assert(strcmp(fname, "passwd.ipa") == 0);

    zizhan_ipa_sanitize_upload_name("..", 2u, fname, sizeof(fname));
    assert(strcmp(fname, "uploaded.ipa") == 0);

    zizhan_ipa_sanitize_upload_name(".hidden.ipa", 11u, fname, sizeof(fname));
    assert(strcmp(fname, "hidden.ipa") == 0);

    zizhan_ipa_sanitize_upload_name("evil%00.txt", 11u, fname, sizeof(fname));
    assert(strcmp(fname, "uploaded.ipa") == 0);

    /* Percent-encoded UTF-8 ("微信_8.0.ipa") truncated cleanly without splitting UTF-8 codepoints */
    const char *utf8_q = "%E5%BE%AE%E4%BF%A1_%E6%B5%8B%E8%AF%95%E8%B6%85%E9%95%BF%E5%8C%85%E5%90%8D.IPA";
    char utf8_out[24];
    zizhan_ipa_sanitize_upload_name(utf8_q, strlen(utf8_q), utf8_out, sizeof(utf8_out));
    assert(strlen(utf8_out) < sizeof(utf8_out));
    assert(strcmp(utf8_out + strlen(utf8_out) - 4u, ".ipa") == 0);
    /* Byte right before ".ipa" must not be a truncated UTF-8 lead byte (>= 0xC0) */
    const unsigned char prev = (unsigned char)utf8_out[strlen(utf8_out) - 5u];
    assert(prev < 0xc0u);

    /* 3. AppGroup identifier sanitizer rejects '.' and '..' traversal */
    char grp[64];
    assert(zizhan_ipa_sanitize_app_group_id("group.com.zizhan.shared", grp, sizeof(grp)) == 1);
    assert(strcmp(grp, "group.com.zizhan.shared") == 0);
    assert(zizhan_ipa_sanitize_app_group_id(".", grp, sizeof(grp)) == 0);
    assert(zizhan_ipa_sanitize_app_group_id("..", grp, sizeof(grp)) == 0);
    assert(zizhan_ipa_sanitize_app_group_id("../Shared", grp, sizeof(grp)) == 0);

    /* 4. D2-07: Uninstall LS rebuild gate & graceful SpringBoard SIGTERM->SIGKILL schedule */
    assert(zizhan_ipa_uninstall_needs_ls_rebuild(1, 1) == 0); /* miDone=YES -> 0 redundant LS rebuilds */
    assert(zizhan_ipa_uninstall_needs_ls_rebuild(0, 1) == 1); /* miDone=NO  -> 1 fallback LS rebuild */
    assert(zizhan_ipa_uninstall_needs_ls_rebuild(0, 0) == 0); /* no workspace -> 0 */
    assert(zizhan_ipa_sb_restart_signal_for_step(0u, 20u) == ZIZHAN_IPA_SB_RESTART_SIGTERM);
    for (unsigned step = 1u; step < 20u; ++step) {
        assert(zizhan_ipa_sb_restart_signal_for_step(step, 20u) == ZIZHAN_IPA_SB_RESTART_POLL);
    }
    assert(zizhan_ipa_sb_restart_signal_for_step(20u, 20u) == ZIZHAN_IPA_SB_RESTART_SIGKILL);
    /* 5. DU-60: Overwrite upgrade LSInstallType, data-restore trigger & /uninstall safety gate */
    assert(zizhan_ipa_ls_install_type(0) == 1u);
    assert(zizhan_ipa_ls_install_type(1) == 2u);
    assert(zizhan_ipa_needs_data_restore("/var/mobile/Containers/Data/Application/AAA",
                                         "/var/mobile/Containers/Data/Application/AAA") == 0);
    assert(zizhan_ipa_needs_data_restore("/var/mobile/Containers/Data/Application/AAA",
                                         "/var/mobile/Containers/Data/Application/BBB") == 1);
    assert(zizhan_ipa_needs_data_restore(NULL, "/var/mobile/Containers/Data/Application/BBB") == 0);
    assert(zizhan_ipa_needs_data_restore("relative/path", "/var/mobile/Containers/Data/Application/BBB") == 0);
    assert(zizhan_ipa_uninstall_bundle_allowed("com.zizhan.compatsuite") == 1);
    assert(zizhan_ipa_uninstall_bundle_allowed("org.ppsspp.ppsspp") == 1);
    assert(zizhan_ipa_uninstall_bundle_allowed("com.apple.mobilesafari") == 0);
    assert(zizhan_ipa_uninstall_bundle_allowed("com.zizhan.installer") == 0);
    assert(zizhan_ipa_uninstall_bundle_allowed("../etc") == 0);
    assert(zizhan_ipa_uninstall_bundle_allowed("nodot") == 0);
    assert(zizhan_ipa_uninstall_bundle_allowed("") == 0);
    assert(zizhan_ipa_uninstall_bundle_allowed(NULL) == 0);
}

static void test_corrupt_sig_resign_preserves_cloudkit_entitlements(void) {
    /* Simulate a decrypted App Store Mach-O (like SenPlayer) carrying a stale 16 KiB
     * CodeDirectory whose page 0 hash no longer matches after cryptid -> 0, plus a >640 B
     * CloudKit XML entitlements blob that must survive 4 KiB Ad-hoc re-signing verbatim. */
    static const char kCloudKitEnt[] =
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
        "<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"https://www.apple.com/DTDs/PropertyList-1.0.dtd\">"
        "<plist version=\"1.0\"><dict>"
        "<key>application-identifier</key><string>N43L2KH7JD.com.wuziqi.SenPlayer</string>"
        "<key>aps-environment</key><string>production</string>"
        "<key>com.apple.developer.icloud-container-environment</key><string>Production</string>"
        "<key>com.apple.developer.icloud-container-identifiers</key>"
        "<array><string>iCloud.com.wuziqi.SenPlayer</string></array>"
        "<key>com.apple.developer.icloud-services</key><array><string>CloudKit</string></array>"
        "<key>com.apple.security.application-groups</key>"
        "<array><string>group.com.wuziqi.SenPlayer</string></array>"
        "<key>com.apple.developer.networking.multicast</key><true/>"
        "<key>com.apple.developer.team-identifier</key><string>N43L2KH7JD</string>"
        "</dict></plist>";
    const size_t ent_len = strlen(kCloudKitEnt);
    assert(ent_len > 640u);

    uint8_t bin[49152];
    const size_t base_len = 0x4200u;
    build_synthetic_macho64(bin, base_len, 1, 0u);
    /* Also verify DER entitlements (CSSLOT_DER_ENTITLEMENTS=7, 0xfade7172) survive re-signing verbatim */
    static const uint8_t kMockDer[16] = {
        0x30u, 0x0eu, 0x02u, 0x01u, 0x01u, 0x31u, 0x09u, 0x30u,
        0x07u, 0x0cu, 0x05u, 'c', 'l', 'o', 'u', 'd'
    };
    size_t signed_len = 0;
    assert(zizhan_macho_sign_adhoc_4k_with_entitlements_der(
        bin, base_len, sizeof(bin), "com.wuziqi.SenPlayer",
        (const uint8_t *)kCloudKitEnt, ent_len,
        kMockDer, sizeof(kMockDer), &signed_len) == ZIZHAN_IPA_OK);

    ZizhanMachoReport rep;
    assert(zizhan_macho_inspect(bin, signed_len, &rep) == ZIZHAN_IPA_OK);
    assert(zizhan_macho_code_sig_valid_sample(bin, signed_len, &rep) == 1);
    assert(rep.entitlements_len == ent_len);
    assert(memcmp(bin + rep.entitlements_off, kCloudKitEnt, ent_len) == 0);
    assert(rep.der_entitlements_len == sizeof(kMockDer));
    assert(memcmp(bin + rep.der_entitlements_off, kMockDer, sizeof(kMockDer)) == 0);

    /* Mutate a byte in page 0 to emulate decryption modifying LC_ENCRYPTION_INFO cryptid */
    bin[0x400] ^= 0x5au;
    assert(zizhan_macho_inspect(bin, signed_len, &rep) == ZIZHAN_IPA_OK);
    assert(zizhan_macho_code_sig_valid_sample(bin, signed_len, &rep) == 0);

    /* Copy saved XML + DER entitlements out before re-signing in-place */
    uint8_t saved_ent[1024];
    uint8_t saved_der[64];
    assert(rep.entitlements_len < sizeof(saved_ent));
    assert(rep.der_entitlements_len < sizeof(saved_der));
    memcpy(saved_ent, bin + rep.entitlements_off, rep.entitlements_len);
    memcpy(saved_der, bin + rep.der_entitlements_off, rep.der_entitlements_len);

    size_t resigned_len = 0;
    assert(zizhan_macho_sign_adhoc_4k_with_entitlements_der(
        bin, signed_len, sizeof(bin), rep.signing_id,
        saved_ent, rep.entitlements_len,
        saved_der, rep.der_entitlements_len, &resigned_len) == ZIZHAN_IPA_OK);

    ZizhanMachoReport rep2;
    assert(zizhan_macho_inspect(bin, resigned_len, &rep2) == ZIZHAN_IPA_OK);
    assert(rep2.has_code_sig == 1u && rep2.cd_page_bytes == 4096u);
    assert(zizhan_macho_code_sig_valid_sample(bin, resigned_len, &rep2) == 1);
    assert(rep2.entitlements_len == ent_len);
    assert(memcmp(bin + rep2.entitlements_off, kCloudKitEnt, ent_len) == 0);
    assert(rep2.der_entitlements_len == sizeof(kMockDer));
    assert(memcmp(bin + rep2.der_entitlements_off, kMockDer, sizeof(kMockDer)) == 0);
}

static void test_ident_mismatch_forces_resign(void) {
    /* DU-59: GitHub Actions ad-hoc IPAs (e.g. PPSSPP) sign with cd_ident="PPSSPP" while
     * Info.plist declares CFBundleIdentifier="org.ppsspp.ppsspp", which installd rejects. */
    uint8_t bin[49152];
    const size_t base_len = 0x4200u;
    build_synthetic_macho64(bin, base_len, 1, 0u);
    size_t signed_len = 0;
    assert(zizhan_macho_sign_adhoc_4k(bin, base_len, sizeof(bin), "PPSSPP", &signed_len) == ZIZHAN_IPA_OK);

    ZizhanMachoReport rep;
    assert(zizhan_macho_inspect(bin, signed_len, &rep) == ZIZHAN_IPA_OK);
    assert(zizhan_macho_code_sig_valid_sample(bin, signed_len, &rep) == 1);
    assert(zizhan_ipa_ident_mismatch(&rep, "org.ppsspp.ppsspp") == 1);
    assert(zizhan_ipa_ident_mismatch(&rep, "PPSSPP") == 0);
    assert(zizhan_ipa_ident_mismatch(&rep, NULL) == 0);
    assert(zizhan_ipa_ident_mismatch(&rep, "") == 0);

    size_t resigned_len = 0;
    assert(zizhan_macho_sign_adhoc_4k(bin, signed_len, sizeof(bin), "org.ppsspp.ppsspp", &resigned_len) == ZIZHAN_IPA_OK);
    ZizhanMachoReport rep2;
    assert(zizhan_macho_inspect(bin, resigned_len, &rep2) == ZIZHAN_IPA_OK);
    assert(strcmp(rep2.signing_id, "org.ppsspp.ppsspp") == 0);
    assert(zizhan_ipa_ident_mismatch(&rep2, "org.ppsspp.ppsspp") == 0);
}

static void test_http8088_content_length_and_part_guards(void) {
    /* DU-162: strict Content-Length parsing & .part. filename rejection */
    const int64_t kMax = (12LL << 30);
    int64_t out = -1;
    assert(zizhan_ipa_parse_content_length("  1048576\r\n", kMax, &out) == 1 && out == 1048576);
    assert(zizhan_ipa_parse_content_length("12884901888", kMax, &out) == 1 && out == kMax);
    assert(zizhan_ipa_parse_content_length("12884901889\r\n", kMax, &out) == -1);
    assert(zizhan_ipa_parse_content_length("999999999999999999999999\r\n", kMax, &out) == -1);
    assert(zizhan_ipa_parse_content_length("0\r\n", kMax, &out) == 0);
    assert(zizhan_ipa_parse_content_length("-5\r\n", kMax, &out) == 0);
    assert(zizhan_ipa_parse_content_length("+100\r\n", kMax, &out) == 0);
    assert(zizhan_ipa_parse_content_length("123abc\r\n", kMax, &out) == 0);
    assert(zizhan_ipa_parse_content_length("", kMax, &out) == 0);
    assert(zizhan_ipa_parse_content_length(NULL, kMax, &out) == 0);

    assert(zizhan_ipa_upload_name_safe("DemoApp.ipa") == 1);
    assert(zizhan_ipa_upload_name_safe(".hidden.ipa") == 0);
    assert(zizhan_ipa_upload_name_safe("evil.part.123.ipa") == 0);
    assert(zizhan_ipa_upload_name_safe("a..b.ipa") == 0);
    assert(zizhan_ipa_upload_name_safe("dir/a.ipa") == 0);
    assert(zizhan_ipa_upload_name_safe("") == 0);

    /* DU-189: Disk headroom & canonical JSON error code mapping */
    assert(zizhan_ipa_disk_headroom_ok(1ull << 30, 100ull << 20) == 1);
    assert(zizhan_ipa_disk_headroom_ok(ZIZHAN_IPA_MIN_FREE_MARGIN_BYTES + 1024ull, 1024ull) == 1);
    assert(zizhan_ipa_disk_headroom_ok(ZIZHAN_IPA_MIN_FREE_MARGIN_BYTES + 1023ull, 1024ull) == 0);
    assert(zizhan_ipa_disk_headroom_ok(UINT64_MAX, UINT64_MAX) == 0); /* overflow guard */
    assert(strcmp(zizhan_ipa_http_err_code(400), "ERR_BAD_REQUEST") == 0);
    assert(strcmp(zizhan_ipa_http_err_code(404), "ERR_NOT_FOUND") == 0);
    assert(strcmp(zizhan_ipa_http_err_code(409), "ERR_BUSY_INSTALL_IN_PROGRESS") == 0);
    assert(strcmp(zizhan_ipa_http_err_code(411), "ERR_LENGTH_REQUIRED") == 0);
    assert(strcmp(zizhan_ipa_http_err_code(413), "ERR_PAYLOAD_TOO_LARGE") == 0);
    assert(strcmp(zizhan_ipa_http_err_code(431), "ERR_REQUEST_HEADER_FIELDS_TOO_LARGE") == 0);
    assert(strcmp(zizhan_ipa_http_err_code(507), "ERR_INSUFFICIENT_STORAGE") == 0);
    assert(strcmp(zizhan_ipa_http_err_code(500), "ERR_INSTALL_FAILED") == 0);
}

static void test_fat64_and_multi_plugin_der_xml_fuzz(void) {
    /* DU-188: Verify 64-bit FAT_MAGIC_64 (0xcafebabf) slice extraction, overflow rejection,
     * and multi-extension (PlugIns appex) independent DER + XML entitlements preservation. */
    const size_t base_len = 0x4200u;
    const size_t cap = base_len + 16384u;
    uint8_t *ext_bins[3];
    const char *ext_ids[3] = {
        "com.example.host.widget",
        "com.example.host.share",
        "com.example.host.notif",
    };
    static const uint8_t kDerTemplates[3][14] = {
        { 0x30u, 0x0cu, 0x0cu, 0x0au, 'w','i','d','g','e','t','_','d','e','r' },
        { 0x30u, 0x0cu, 0x0cu, 0x0au, 's','h','a','r','e','_','_','d','e','r' },
        { 0x30u, 0x0cu, 0x0cu, 0x0au, 'n','o','t','i','f','_','_','d','e','r' },
    };

    for (unsigned idx = 0u; idx < 3u; ++idx) {
        ext_bins[idx] = (uint8_t *)calloc(1u, cap);
        assert(ext_bins[idx] != NULL);
        build_synthetic_macho64(ext_bins[idx], base_len, 1, 0u);
        char xml[256];
        snprintf(xml, sizeof(xml),
                 "<?xml version=\"1.0\"?><plist><dict><key>application-identifier</key>"
                 "<string>TEAM.%s</string></dict></plist>", ext_ids[idx]);
        size_t slen = 0u;
        assert(zizhan_macho_sign_adhoc_4k_with_entitlements_der(
            ext_bins[idx], base_len, cap, ext_ids[idx],
            (const uint8_t *)xml, strlen(xml),
            kDerTemplates[idx], sizeof(kDerTemplates[idx]), &slen) == ZIZHAN_IPA_OK);

        /* Wrap slice inside a FAT_MAGIC_64 (0xcafebabf) universal binary (x86_64 + arm64) */
        const size_t fat_off = 0x1000u;
        const size_t fat_len = fat_off + slen;
        uint8_t *fat64 = (uint8_t *)calloc(1u, fat_len);
        assert(fat64 != NULL);
        zizhan_ipa_put_be32(fat64 + 0u, 0xcafebabfu);
        zizhan_ipa_put_be32(fat64 + 4u, 2u);
        /* arch 0: x86_64 (32 bytes) */
        zizhan_ipa_put_be32(fat64 + 8u, 0x01000007u);
        zizhan_ipa_put_be32(fat64 + 16u, 0u);
        zizhan_ipa_put_be32(fat64 + 20u, 0x200u);
        zizhan_ipa_put_be32(fat64 + 24u, 0u);
        zizhan_ipa_put_be32(fat64 + 28u, 64u);
        /* arch 1: arm64 (32 bytes at offset +40) */
        zizhan_ipa_put_be32(fat64 + 40u, 0x0100000cu);
        zizhan_ipa_put_be32(fat64 + 48u, 0u);
        zizhan_ipa_put_be32(fat64 + 52u, (uint32_t)fat_off);
        zizhan_ipa_put_be32(fat64 + 56u, 0u);
        zizhan_ipa_put_be32(fat64 + 60u, (uint32_t)slen);
        memcpy(fat64 + fat_off, ext_bins[idx], slen);

        ZizhanMachoReport frep;
        assert(zizhan_macho_inspect(fat64, fat_len, &frep) == ZIZHAN_IPA_OK);
        assert(frep.slice_offset == fat_off && frep.slice_size == slen);
        assert(strcmp(frep.signing_id, ext_ids[idx]) == 0);
        assert(frep.entitlements_len == strlen(xml));
        assert(memcmp(fat64 + frep.entitlements_off, xml, strlen(xml)) == 0);
        assert(frep.der_entitlements_len == sizeof(kDerTemplates[idx]));
        assert(memcmp(fat64 + frep.der_entitlements_off, kDerTemplates[idx], sizeof(kDerTemplates[idx])) == 0);

        /* Overflowing 64-bit FAT offset must return ZIZHAN_IPA_ERR_TRUNCATED cleanly */
        zizhan_ipa_put_be32(fat64 + 48u, 0x00000001u); /* >4 GiB slice offset */
        ZizhanMachoReport bad;
        assert(zizhan_macho_inspect(fat64, fat_len, &bad) == ZIZHAN_IPA_ERR_TRUNCATED);

        free(fat64);
        free(ext_bins[idx]);
    }
}

static void test_du218_plist_utf8_and_symlink_fuzz(void) {
    /* 1. Binary bplist00 vs XML vs truncated/corrupt Info.plist detection */
    uint8_t bplist[48];
    memset(bplist, 0, sizeof(bplist));
    memcpy(bplist, "bplist00", 8u);
    bplist[sizeof(bplist) - 32u + 6u] = 2u; /* offset_int_size */
    bplist[sizeof(bplist) - 32u + 7u] = 1u; /* object_ref_size */
    assert(zizhan_ipa_plist_detect_format(bplist, sizeof(bplist)) == 2);
    assert(zizhan_ipa_plist_detect_format(bplist, 20u) == 0); /* truncated */
    bplist[sizeof(bplist) - 32u + 6u] = 3u; /* invalid trailer size */
    assert(zizhan_ipa_plist_detect_format(bplist, sizeof(bplist)) == 0);

    const char *xml1 = "<?xml version=\"1.0\"?><plist version=\"1.0\"></plist>";
    const char *xml2 = "\xef\xbb\xbf  \n<plist version=\"1.0\"></plist>";
    assert(zizhan_ipa_plist_detect_format((const uint8_t *)xml1, strlen(xml1)) == 1);
    assert(zizhan_ipa_plist_detect_format((const uint8_t *)xml2, strlen(xml2)) == 1);
    assert(zizhan_ipa_plist_detect_format((const uint8_t *)"not a plist", 11u) == 0);
    assert(zizhan_ipa_plist_detect_format(NULL, 100u) == 0);

    /* 2. UTF-8 Chinese / Emoji CFBundleDisplayName sanitization + rune-safe truncation */
    char clean[64];
    const char *cn = "微信\n/测试\tApp🚀\\evil";
    size_t n = zizhan_ipa_display_name_sanitize(cn, clean, sizeof(clean));
    assert(n > 0u && strchr(clean, '\n') == NULL && strchr(clean, '/') == NULL && strchr(clean, '\\') == NULL);
    assert(strstr(clean, "微信") != NULL && strstr(clean, "测试") != NULL && strstr(clean, "App") != NULL);

    /* Tight buffer cap=8 must not split a 3-byte Chinese UTF-8 char ("微信测试" = 12 bytes) */
    char tight[8];
    size_t tn = zizhan_ipa_display_name_sanitize("微信测试", tight, sizeof(tight));
    assert(tn == 6u && strcmp(tight, "微信") == 0);
    /* Invalid lone continuation bytes skipped cleanly */
    const char bad_utf8[] = {'A', (char)0x80, (char)0xff, 'B', '\0'};
    assert(zizhan_ipa_display_name_sanitize(bad_utf8, clean, sizeof(clean)) == 2u && strcmp(clean, "AB") == 0);

    /* 3. Nested .framework / .appex symlink escape rejection */
    assert(zizhan_ipa_nested_symlink_safe("Frameworks/Foo.framework/Foo", "Versions/A/Foo") == 1);
    assert(zizhan_ipa_nested_symlink_safe("PlugIns/Widget.appex/Frameworks/Lib.dylib", "../../Frameworks/Lib.dylib") == 1);
    assert(zizhan_ipa_nested_symlink_safe("Frameworks/Foo.framework/Foo", "../../../etc/passwd") == 0);
    assert(zizhan_ipa_nested_symlink_safe("PlugIns/Widget.appex/Link", "/private/var/mobile/x") == 0);
    assert(zizhan_ipa_nested_symlink_safe("../escape/Foo", "Bar") == 0);
    assert(zizhan_ipa_nested_symlink_safe("Info.plist", "../outside") == 0);
    assert(zizhan_ipa_nested_symlink_safe("", "ok") == 0);
    assert(zizhan_ipa_nested_symlink_safe("Frameworks/A", "") == 0);
}

static void test_du239_batch16_sequential_resign_and_headroom(void) {
    /* DU-239: Simulate 16 consecutive IPA re-signs (mirroring Wave C 14+ app blitz)
     * verifying zero stale state, unique bundle IDs, and cumulative disk headroom checks. */
    uint8_t bin[49152];
    const size_t base_len = 0x4200u;
    uint64_t avail = 4ull << 30; /* 4 GiB remaining */
    for (unsigned idx = 0u; idx < 16u; ++idx) {
        char bid[64];
        snprintf(bid, sizeof(bid), "com.zizhan.batch16.app%02u", idx);
        uint64_t payload = (uint64_t)(10u + idx * 5u) << 20;
        assert(zizhan_ipa_disk_headroom_ok(avail, payload) == 1);
        avail -= payload;

        build_synthetic_macho64(bin, base_len, 1, 0u);
        size_t slen = 0u;
        assert(zizhan_macho_sign_adhoc_4k(bin, base_len, sizeof(bin), bid, &slen) == ZIZHAN_IPA_OK);
        ZizhanMachoReport rep;
        assert(zizhan_macho_inspect(bin, slen, &rep) == ZIZHAN_IPA_OK);
        assert(strcmp(rep.signing_id, bid) == 0);
        assert(zizhan_macho_code_sig_valid_sample(bin, slen, &rep) == 1);
        assert(zizhan_ipa_ident_mismatch(&rep, bid) == 0);
    }
    /* Exhausted disk headroom must reject cleanly before extraction */
    assert(zizhan_ipa_disk_headroom_ok(ZIZHAN_IPA_MIN_FREE_MARGIN_BYTES - 1u, 1024u) == 0);
}

static void test_du257_oversized_entitlements_and_codesig_overflow_fuzz(void) {
    /* 1. Oversized XML (>16 KiB) + duplicate keys + oversized DER (>16 KiB) round-trip */
    const size_t base_len = 0x4200u;
    const size_t cap = 131072u;
    uint8_t *bin = (uint8_t *)calloc(1u, cap);
    assert(bin != NULL);
    build_synthetic_macho64(bin, base_len, 1, 0u);

    char *big_xml = (char *)calloc(1u, 24576u);
    assert(big_xml != NULL);
    size_t pos = (size_t)snprintf(
        big_xml, 24576u,
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?><plist version=\"1.0\"><dict>"
        "<key>application-identifier</key><string>TEAM.com.zizhan.du257</string>"
        "<key>application-identifier</key><string>TEAM.com.zizhan.du257.dup</string>");
    for (unsigned i = 0u; i < 240u && pos + 96u < 24000u; ++i) {
        pos += (size_t)snprintf(
            big_xml + pos, 24576u - pos,
            "<key>com.zizhan.du257.k%03u</key><string>v%03u_0123456789abcdef</string>",
            i, i);
    }
    pos += (size_t)snprintf(big_xml + pos, 24576u - pos, "</dict></plist>");
    assert(pos > 16384u);

    const size_t der_len = 17000u;
    uint8_t *big_der = (uint8_t *)calloc(1u, der_len);
    assert(big_der != NULL);
    big_der[0] = 0x30u;
    big_der[1] = 0x82u;
    big_der[2] = (uint8_t)((der_len - 4u) >> 8);
    big_der[3] = (uint8_t)((der_len - 4u) & 0xffu);
    for (size_t i = 4u; i < der_len; ++i) {
        big_der[i] = (uint8_t)((i * 37u + 11u) & 0xffu);
    }

    size_t slen = 0u;
    assert(zizhan_macho_sign_adhoc_4k_with_entitlements_der(
        bin, base_len, cap, "com.zizhan.du257",
        (const uint8_t *)big_xml, pos, big_der, der_len, &slen) == ZIZHAN_IPA_OK);
    ZizhanMachoReport rep;
    assert(zizhan_macho_inspect(bin, slen, &rep) == ZIZHAN_IPA_OK);
    assert(rep.has_code_sig == 1u);
    assert(rep.entitlements_len == pos);
    assert(memcmp(bin + rep.entitlements_off, big_xml, pos) == 0);
    assert(rep.der_entitlements_len == der_len);
    assert(memcmp(bin + rep.der_entitlements_off, big_der, der_len) == 0);
    assert(zizhan_macho_code_sig_valid_sample(bin, slen, &rep) == 1);

    /* 2. Malformed SuperBlob slot offset 0xfffffffc (uint32 boff + 8 wraparound fuzz) */
    uint8_t *sb = bin + rep.cs_offset;
    zizhan_ipa_put_be32(sb + 16u, 0xfffffffcu); /* slot 0 boff wraparound */
    ZizhanMachoReport fuzz_rep;
    assert(zizhan_macho_inspect(bin, slen, &fuzz_rep) == ZIZHAN_IPA_OK);
    assert(fuzz_rep.has_code_sig == 0u); /* wrapped CodeDirectory skipped safely without OOB */

    /* 3. Overflowing LC_CODE_SIGNATURE dataoff + datasize must return ZIZHAN_IPA_ERR_TRUNCATED */
    const uint32_t ncmds = zizhan_ipa_le32(bin + 16u);
    size_t off = 32u;
    int patched_cs = 0;
    for (uint32_t i = 0u; i < ncmds; ++i) {
        const uint32_t cmd = zizhan_ipa_le32(bin + off);
        const uint32_t cmdsize = zizhan_ipa_le32(bin + off + 4u);
        if (cmd == 0x1du && cmdsize == 16u) {
            zizhan_ipa_put_le32(bin + off + 8u, 0xfffff000u);
            zizhan_ipa_put_le32(bin + off + 12u, 0x2000u);
            patched_cs = 1;
            break;
        }
        off += cmdsize;
    }
    assert(patched_cs == 1);
    assert(zizhan_macho_inspect(bin, slen, &fuzz_rep) == ZIZHAN_IPA_ERR_TRUNCATED);

    free(big_der);
    free(big_xml);
    free(bin);
}

static void test_du273_concurrent_install_mutex_and_part_cleanup(void) {
    ZizhanInstallLock lk = {0u, 0u, 0u};
    /* Null / zero job rejected safely */
    assert(zizhan_ipa_install_lock_try_acquire(NULL, 1u) == 0);
    assert(zizhan_ipa_install_lock_try_acquire(&lk, 0u) == 0);
    /* First caller acquires; second concurrent POST /install gets 409 conflict */
    assert(zizhan_ipa_install_lock_try_acquire(&lk, 101u) == 1);
    assert(zizhan_ipa_install_lock_try_acquire(&lk, 102u) == 0);
    assert(zizhan_ipa_install_lock_try_acquire(&lk, 103u) == 0);
    assert(lk.conflict_count == 2u);
    /* Wrong job_id cannot release another job's lock */
    assert(zizhan_ipa_install_lock_release(&lk, 102u) == 0);
    assert(lk.busy == 1u);
    /* Owner releases cleanly -> next job succeeds */
    assert(zizhan_ipa_install_lock_release(&lk, 101u) == 1);
    assert(zizhan_ipa_install_lock_release(&lk, 101u) == 0); /* double release safe */
    assert(zizhan_ipa_install_lock_try_acquire(&lk, 202u) == 1);
    assert(zizhan_ipa_install_lock_release(&lk, 202u) == 1);

    /* .part upload staleness / interrupted stream cleanup rules */
    assert(zizhan_ipa_part_is_stale(1048576u, 1048576u, 1, 5u, 300u) == 0);
    assert(zizhan_ipa_part_is_stale(1048576u, 524288u, 0, 1u, 300u) == 1);  /* interrupted stream */
    assert(zizhan_ipa_part_is_stale(1048576u, 524288u, 1, 1u, 300u) == 1);  /* truncated EOF */
    assert(zizhan_ipa_part_is_stale(1048576u, 1048576u, 1, 300u, 300u) == 1); /* idle timeout */
}

static void test_du294_deep_appex_paths_and_oversized_codedirectory_fuzz(void) {
    /* 1. Deep nested .appex + .framework path (>256 B) sanitizer & output buffer truncation guard */
    char deep_path[384];
    snprintf(
        deep_path, sizeof(deep_path),
        "./Payload/LongContainerApp.app/PlugIns/WidgetExtension.appex/Frameworks/"
        "NestedSubFrameworkA.framework/Frameworks/NestedSubFrameworkB.framework/"
        "Frameworks/NestedSubFrameworkC.framework/Resources/zh-Hans.lproj/"
        "Localizable_deep_extension_payload_0123456789abcdef.strings");
    assert(strlen(deep_path) > 256u);
    assert(zizhan_ipa_safe_zip_relpath(deep_path) == 1);
    char cleaned[384];
    assert(zizhan_ipa_clean_zip_relpath(deep_path, cleaned, sizeof(cleaned)) == 1);
    assert(strncmp(cleaned, "Payload/LongContainerApp.app/", 29u) == 0);
    /* Undersized output buffer must cleanly refuse instead of truncating silently */
    char tiny[32];
    assert(zizhan_ipa_clean_zip_relpath(deep_path, tiny, sizeof(tiny)) == -1);
    /* Deep traversal hidden after 6 valid segments must still be rejected */
    assert(zizhan_ipa_safe_zip_relpath(
        "Payload/App.app/PlugIns/Ext.appex/Frameworks/A.framework/../../../../evil") == 0);

    /* 2. Oversized CodeDirectory header fields (nCodeSlots=0x7fffffff, identOffset OOB, length > sb_len) */
    const size_t base_len = 0x4200u;
    const size_t cap = 65536u;
    uint8_t *bin = (uint8_t *)calloc(1u, cap);
    assert(bin != NULL);
    build_synthetic_macho64(bin, base_len, 1, 0u);
    size_t slen = 0u;
    assert(zizhan_macho_sign_adhoc_4k(bin, base_len, cap, "com.zizhan.du294", &slen) == ZIZHAN_IPA_OK);
    ZizhanMachoReport rep;
    assert(zizhan_macho_inspect(bin, slen, &rep) == ZIZHAN_IPA_OK);
    assert(rep.has_code_sig == 1u);

    /* Locate CodeDirectory inside SuperBlob and fuzz length/identOffset/nCodeSlots */
    uint8_t *sb = bin + rep.cs_offset;
    const uint32_t cd_off = zizhan_ipa_be32(sb + 16u);
    uint8_t *cd = sb + cd_off;
    const uint32_t orig_len = zizhan_ipa_be32(cd + 4u);
    const uint32_t orig_ident_off = zizhan_ipa_be32(cd + 20u);
    const uint32_t orig_ncodeslots = zizhan_ipa_be32(cd + 28u);

    /* Case A: identOffset beyond CodeDirectory length -> no OOB read, empty signing_id */
    zizhan_ipa_put_be32(cd + 20u, 0xffffff00u);
    ZizhanMachoReport r_ident;
    assert(zizhan_macho_inspect(bin, slen, &r_ident) == ZIZHAN_IPA_OK);
    assert(r_ident.signing_id[0] == '\0');
    zizhan_ipa_put_be32(cd + 20u, orig_ident_off);

    /* Case B: huge nCodeSlots (0x7fffffff) -> sample validator must reject without OOB */
    zizhan_ipa_put_be32(cd + 28u, 0x7fffffffu);
    ZizhanMachoReport r_slots;
    assert(zizhan_macho_inspect(bin, slen, &r_slots) == ZIZHAN_IPA_OK);
    assert(zizhan_macho_code_sig_valid_sample(bin, slen, &r_slots) == 0);
    zizhan_ipa_put_be32(cd + 28u, orig_ncodeslots);

    /* Case C: CodeDirectory length exceeding SuperBlob length -> safely ignored */
    zizhan_ipa_put_be32(cd + 4u, 0x80000000u);
    ZizhanMachoReport r_biglen;
    assert(zizhan_macho_inspect(bin, slen, &r_biglen) == ZIZHAN_IPA_OK);
    assert(r_biglen.has_code_sig == 0u);
    zizhan_ipa_put_be32(cd + 4u, orig_len);

    /* Case D: Monotonic adhoc blob bound up to 256 MiB binaries (no 32-bit truncation) */
    const size_t b_1m = zizhan_macho_adhoc_blob_bound(1u << 20, "com.zizhan.du294");
    const size_t b_64m = zizhan_macho_adhoc_blob_bound(64u << 20, "com.zizhan.du294");
    const size_t b_256m = zizhan_macho_adhoc_blob_bound(256u << 20, "com.zizhan.du294");
    assert(b_1m < b_64m && b_64m < b_256m);
    assert(b_256m >= (65536u * 32u));

    free(bin);
}

static void test_du315_three_slice_universal_fat_and_unaligned_fuzz(void) {
    /* DU-315: 3-slice Universal FAT (armv7 + x86_64 + arm64) extraction & unaligned slice rejection */
    const size_t slice_len = 0x4200u;
    const size_t cap = 0x20000u;
    uint8_t *fat = (uint8_t *)calloc(1u, cap);
    assert(fat != NULL);

    /* FAT_MAGIC (0xcafebabe), nfat_arch = 3 */
    zizhan_ipa_put_be32(fat + 0u, 0xcafebabeu);
    zizhan_ipa_put_be32(fat + 4u, 3u);

    /* Arch 0: armv7 (cputype=12, cpusubtype=9) at 0x4000, size 0x1000 */
    zizhan_ipa_put_be32(fat + 8u, 12u);
    zizhan_ipa_put_be32(fat + 12u, 9u);
    zizhan_ipa_put_be32(fat + 16u, 0x4000u);
    zizhan_ipa_put_be32(fat + 20u, 0x1000u);
    zizhan_ipa_put_be32(fat + 24u, 12u);

    /* Arch 1: x86_64 (cputype=0x01000007, cpusubtype=3) at 0x8000, size 0x1000 */
    zizhan_ipa_put_be32(fat + 28u, 0x01000007u);
    zizhan_ipa_put_be32(fat + 32u, 3u);
    zizhan_ipa_put_be32(fat + 36u, 0x8000u);
    zizhan_ipa_put_be32(fat + 40u, 0x1000u);
    zizhan_ipa_put_be32(fat + 44u, 12u);

    /* Arch 2: arm64 (cputype=0x0100000c, cpusubtype=0) at 0xc000, size slice_len */
    const uint32_t arm64_off = 0xc000u;
    zizhan_ipa_put_be32(fat + 48u, 0x0100000cu);
    zizhan_ipa_put_be32(fat + 52u, 0u);
    zizhan_ipa_put_be32(fat + 56u, arm64_off);
    zizhan_ipa_put_be32(fat + 60u, (uint32_t)slice_len);
    zizhan_ipa_put_be32(fat + 64u, 14u);

    build_synthetic_macho64(fat + arm64_off, slice_len, 1, 0u);
    const size_t total_len = arm64_off + slice_len;

    ZizhanMachoReport rep;
    assert(zizhan_macho_inspect(fat, total_len, &rep) == ZIZHAN_IPA_OK);
    assert(rep.cputype == 0x0100000cu);
    assert(rep.slice_offset == arm64_off);
    assert(rep.slice_size == slice_len);

    /* Unaligned / truncated arm64 slice offset pointing past EOF must be rejected cleanly */
    zizhan_ipa_put_be32(fat + 56u, (uint32_t)(total_len - 13u));
    ZizhanMachoReport rep_bad;
    assert(zizhan_macho_inspect(fat, total_len, &rep_bad) != ZIZHAN_IPA_OK);

    /* Slice offset overlapping FAT header (offset=3, unaligned) -> invalid Mach-O magic rejected */
    zizhan_ipa_put_be32(fat + 56u, 3u);
    assert(zizhan_macho_inspect(fat, total_len, &rep_bad) != ZIZHAN_IPA_OK);

    free(fat);
}

static void test_du512_zip_eocd_and_traversal_fuzz(void) {
    /* 1. Valid minimal ZIP EOCD (0-byte comment, cd_off=100, cd_size=200 in 500B file) */
    uint8_t eocd[32];
    memset(eocd, 0, sizeof(eocd));
    eocd[0] = 0x50u; eocd[1] = 0x4bu; eocd[2] = 0x05u; eocd[3] = 0x06u;
    eocd[12] = 200u; /* cd_size = 200 */
    eocd[16] = 100u; /* cd_off = 100 */
    assert(zizhan_ipa_validate_zip_eocd(eocd, 22u, 500ull) == 1);

    /* 2. Valid EOCD with 6-byte trailing comment */
    eocd[20] = 6u;
    assert(zizhan_ipa_validate_zip_eocd(eocd, 28u, 500ull) == 1);
    /* Wrong comment length -> rejected */
    eocd[20] = 10u;
    assert(zizhan_ipa_validate_zip_eocd(eocd, 28u, 500ull) == 0);
    eocd[20] = 0u;

    /* 3. Central directory overlapping EOCD or exceeding file_size -> rejected */
    assert(zizhan_ipa_validate_zip_eocd(eocd, 22u, 321ull) == 0); /* 100+200 > 321-22=299 */
    assert(zizhan_ipa_validate_zip_eocd(eocd, 22u, 322ull) == 1); /* 100+200 == 300 */

    /* 4. Truncated / NULL / bad signature -> rejected */
    assert(zizhan_ipa_validate_zip_eocd(NULL, 22u, 500ull) == 0);
    assert(zizhan_ipa_validate_zip_eocd(eocd, 21u, 500ull) == 0);
    eocd[0] = 0x00u;
    assert(zizhan_ipa_validate_zip_eocd(eocd, 22u, 500ull) == 0);

    /* 5. Nested traversal / control char / NUL-truncated paths -> rejected */
    assert(zizhan_ipa_safe_zip_relpath("Payload/App.app/../../etc/passwd") == 0);
    assert(zizhan_ipa_safe_zip_relpath("Payload/App.app/sub\r\n/bad") == 0);
    assert(zizhan_ipa_safe_zip_relpath("Payload\\App.app\\bin") == 0);
    assert(zizhan_ipa_safe_zip_relpath("./Payload/App.app/Info.plist") == 1);
}

static void test_du611_macho_cmdsize_wrap_rejected(void) {
    /* Crafted arm64 Mach-O where cmdsize = 0xfffffff0 would wrap 32 + cmdsize -> 16 <= end
     * if checked with `off + cmdsize > end` instead of `cmdsize > end - off`. */
    uint8_t bad[128];
    memset(bad, 0, sizeof(bad));
    zizhan_ipa_put_le32(bad + 0u, 0xfeedfacfu);
    zizhan_ipa_put_le32(bad + 4u, 0x0100000cu);
    zizhan_ipa_put_le32(bad + 12u, 2u);
    zizhan_ipa_put_le32(bad + 16u, 1u);   /* ncmds = 1 */
    zizhan_ipa_put_le32(bad + 20u, 64u);  /* sizeofcmds = 64 */
    zizhan_ipa_put_le32(bad + 32u, 0x19u);
    zizhan_ipa_put_le32(bad + 36u, 0xfffffff0u); /* wrapping cmdsize */
    ZizhanMachoReport rep;
    assert(zizhan_macho_inspect(bad, sizeof(bad), &rep) == ZIZHAN_IPA_ERR_TRUNCATED);
    size_t out_len = 0u;
    assert(zizhan_macho_sign_adhoc_4k_with_entitlements_der(
               bad, sizeof(bad), sizeof(bad), "com.test.bad",
               NULL, 0u, NULL, 0u, &out_len) == ZIZHAN_IPA_ERR_TRUNCATED);
}

static void test_du798_large_ipa_free_space_preflight(void) {
    uint64_t req = 0u;
    const uint64_t mib = 1024ull * 1024ull;
    /* 450 MiB IPA requires 2.5*450 + 128 = 1253 MiB */
    assert(zizhan_ipa_check_free_space(1252ull * mib, 450ull * mib, &req) == 0);
    assert(req == 1253ull * mib);
    assert(zizhan_ipa_check_free_space(1253ull * mib, 450ull * mib, &req) == 1);
    /* Zero-byte archive still requires 128 MiB headroom */
    assert(zizhan_ipa_check_free_space(64ull * mib, 0u, &req) == 0);
    assert(req == 128ull * mib);
    /* Overflow guard on absurd uint64 archive size */
    assert(zizhan_ipa_check_free_space(UINT64_MAX - 1u, UINT64_MAX / 2u, &req) == 0);
    assert(req == UINT64_MAX);
}

static void build_synthetic_macho64_with_dylib(uint8_t *buf,
                                               size_t total_len,
                                               uint32_t text_fileoff,
                                               const char *dylib_path) {
    build_synthetic_macho64(buf, total_len, 0, 0u);
    /* Override __text section fileoff & size so header padding is exact. */
    zizhan_ipa_put_le64(buf + 32u + 72u + 40u, 16ull);
    zizhan_ipa_put_le32(buf + 32u + 72u + 48u, text_fileoff);
    if (dylib_path && dylib_path[0] != '\0') {
        const uint32_t ncmds = zizhan_ipa_le32(buf + 16u);
        const uint32_t sizeofcmds = zizhan_ipa_le32(buf + 20u);
        const size_t dlen = strlen(dylib_path);
        const uint32_t cmdsize = (uint32_t)(((24u + dlen + 1u) + 7u) & ~7u);
        uint8_t *dst = buf + 32u + sizeofcmds;
        memset(dst, 0, cmdsize);
        zizhan_ipa_put_le32(dst + 0u, 0x0cu); /* LC_LOAD_DYLIB */
        zizhan_ipa_put_le32(dst + 4u, cmdsize);
        zizhan_ipa_put_le32(dst + 8u, 24u);
        memcpy(dst + 24u, dylib_path, dlen);
        zizhan_ipa_put_le32(buf + 16u, ncmds + 1u);
        zizhan_ipa_put_le32(buf + 20u, sizeofcmds + cmdsize);
    }
}

static void test_uat54_rpath_swift_inject_idempotent_and_resign(void) {
    /* 1. Thin arm64 Mach-O linking @rpath/libswiftCoreMedia.dylib with ample header padding */
    const size_t base_len = 0x4200u;
    const size_t cap = base_len + zizhan_macho_adhoc_blob_bound(base_len, "com.example.sameboy");
    uint8_t *bin = (uint8_t *)calloc(1u, cap);
    assert(bin != NULL);
    build_synthetic_macho64_with_dylib(bin, base_len, 0x800u, "@rpath/libswiftCoreMedia.dylib");

    assert(zizhan_macho_links_rpath_swift(bin, base_len) == 1);
    assert(zizhan_macho_has_rpath(bin, base_len, "/usr/lib/swift") == 0);

    const uint32_t ncmds_before = zizhan_ipa_le32(bin + 16u);
    const uint32_t sz_before = zizhan_ipa_le32(bin + 20u);
    int injected = 0;
    assert(zizhan_macho_inject_rpath_inplace(bin, base_len, "/usr/lib/swift", &injected) == ZIZHAN_IPA_OK);
    assert(injected == 1);
    assert(zizhan_ipa_le32(bin + 16u) == ncmds_before + 1u);
    assert(zizhan_ipa_le32(bin + 20u) == sz_before + 32u); /* 8-byte aligned */
    assert((zizhan_ipa_le32(bin + 20u) % 8u) == 0u);
    assert(zizhan_macho_has_rpath(bin, base_len, "/usr/lib/swift") == 1);

    /* 2. Idempotency: second injection leaves binary byte-identical and sets injected=0 */
    uint8_t *snap = (uint8_t *)malloc(base_len);
    assert(snap != NULL);
    memcpy(snap, bin, base_len);
    injected = 99;
    assert(zizhan_macho_inject_rpath_inplace(bin, base_len, "/usr/lib/swift", &injected) == ZIZHAN_IPA_OK);
    assert(injected == 0);
    assert(memcmp(bin, snap, base_len) == 0);
    free(snap);

    /* 3. 4K Ad-hoc resigning after LC_RPATH injection passes full verification */
    size_t signed_len = 0u;
    assert(zizhan_macho_sign_adhoc_4k(bin, base_len, cap, "com.example.sameboy", &signed_len) == ZIZHAN_IPA_OK);
    ZizhanMachoReport rep;
    assert(zizhan_macho_inspect(bin, signed_len, &rep) == ZIZHAN_IPA_OK);
    assert(rep.has_code_sig == 1u && rep.cd_page_bytes == 4096u);
    assert(zizhan_macho_code_sig_valid_sample(bin, signed_len, &rep) == 1);
    assert(zizhan_macho_has_rpath(bin, signed_len, "/usr/lib/swift") == 1);
    free(bin);

    /* 4. Tight header padding: clean ZIZHAN_IPA_ERR_NO_HEADER_SPACE with 0 bytes modified */
    uint8_t tight[0x4200];
    build_synthetic_macho64_with_dylib(tight, sizeof(tight), 0x160u, "@rpath/libswiftCoreMedia.dylib");
    const uint32_t tight_end = 32u + zizhan_ipa_le32(tight + 20u);
    /* Force __text section to start only 8 bytes after load commands (< 32 needed) */
    zizhan_ipa_put_le32(tight + 32u + 72u + 48u, tight_end + 8u);
    uint8_t tight_copy[sizeof(tight)];
    memcpy(tight_copy, tight, sizeof(tight));
    injected = 1;
    assert(zizhan_macho_inject_rpath_inplace(tight, sizeof(tight), "/usr/lib/swift", &injected) ==
           ZIZHAN_IPA_ERR_NO_HEADER_SPACE);
    assert(injected == 0);
    assert(memcmp(tight, tight_copy, sizeof(tight)) == 0);

    /* 5. Universal FAT wrapper with arm64 slice */
    const size_t fat_off = 0x1000u;
    const size_t fat_len = fat_off + base_len;
    uint8_t *fat = (uint8_t *)calloc(1u, fat_len);
    assert(fat != NULL);
    zizhan_ipa_put_be32(fat + 0u, 0xcafebabeu);
    zizhan_ipa_put_be32(fat + 4u, 1u);
    zizhan_ipa_put_be32(fat + 8u, 0x0100000cu);
    zizhan_ipa_put_be32(fat + 16u, (uint32_t)fat_off);
    zizhan_ipa_put_be32(fat + 20u, (uint32_t)base_len);
    build_synthetic_macho64_with_dylib(fat + fat_off, base_len, 0x800u, "@rpath/libswiftCoreMedia.dylib");
    assert(zizhan_macho_inject_rpath_inplace(fat, fat_len, "/usr/lib/swift", &injected) == ZIZHAN_IPA_OK);
    assert(injected == 1);
    assert(zizhan_macho_has_rpath(fat, fat_len, "/usr/lib/swift") == 1);
    free(fat);
}

static void test_uat58_zip64_watch_and_malformed_fuzz(void) {
    /* 1. Valid >4 GiB (5 GiB) ZIP64 EOCD Record + ZIP64 Locator + EOCD */
    const uint64_t gib = 1024ull * 1024ull * 1024ull;
    const uint64_t file_size = 5ull * gib;
    uint8_t z64_tail[128];
    memset(z64_tail, 0, sizeof(z64_tail));
    /* Layout inside tail (128 bytes at file offset file_size - 128):
     *   [30..85]  ZIP64 EOCD Record (56 bytes, sig 0x06064b50)
     *   [86..105] ZIP64 EOCD Locator (20 bytes, sig 0x07064b50)
     *   [106..127] Standard EOCD (22 bytes, sig 0x06054b50, cd_size=0xffffffff, cd_off=0xffffffff) */
    const uint64_t tail_base = file_size - 128ull;
    const uint64_t rec_file_off = tail_base + 30ull;
    /* ZIP64 EOCD Record */
    zizhan_ipa_put_le32(z64_tail + 30u, 0x06064b50u);
    zizhan_ipa_put_le64(z64_tail + 34u, 44ull);           /* size of remaining record */
    zizhan_ipa_put_le64(z64_tail + 70u, 1024ull * 1024ull); /* 64-bit cd_size = 1 MiB */
    zizhan_ipa_put_le64(z64_tail + 78u, 4ull * gib);      /* 64-bit cd_off = 4 GiB */
    /* ZIP64 EOCD Locator */
    zizhan_ipa_put_le32(z64_tail + 86u, 0x07064b50u);
    zizhan_ipa_put_le64(z64_tail + 94u, rec_file_off);
    zizhan_ipa_put_le32(z64_tail + 102u, 1u);
    /* Standard EOCD */
    zizhan_ipa_put_le32(z64_tail + 106u, 0x06054b50u);
    zizhan_ipa_put_le32(z64_tail + 118u, 0xffffffffu);
    zizhan_ipa_put_le32(z64_tail + 122u, 0xffffffffu);

    uint64_t cd_off = 0ull;
    uint64_t cd_size = 0ull;
    assert(zizhan_ipa_validate_zip_eocd(z64_tail, sizeof(z64_tail), file_size) == 1);
    assert(zizhan_ipa_validate_zip64_eocd(z64_tail, sizeof(z64_tail), 106u, file_size, &cd_off, &cd_size) == 1);
    assert(cd_off == 4ull * gib && cd_size == 1024ull * 1024ull);

    /* Corrupt ZIP64 cd_off + cd_size overflowing past ZIP64 EOCD Record -> rejected! */
    zizhan_ipa_put_le64(z64_tail + 78u, rec_file_off);
    assert(zizhan_ipa_validate_zip_eocd(z64_tail, sizeof(z64_tail), file_size) == 0);
    /* Restore valid cd_off, corrupt UINT64_MAX cd_size -> rejected! */
    zizhan_ipa_put_le64(z64_tail + 78u, 4ull * gib);
    zizhan_ipa_put_le64(z64_tail + 70u, UINT64_MAX);
    assert(zizhan_ipa_validate_zip_eocd(z64_tail, sizeof(z64_tail), file_size) == 0);
    /* Restore valid cd_size, corrupt locator signature -> rejected! */
    zizhan_ipa_put_le64(z64_tail + 70u, 1024ull * 1024ull);
    zizhan_ipa_put_le32(z64_tail + 86u, 0xdeadbeefu);
    assert(zizhan_ipa_validate_zip_eocd(z64_tail, sizeof(z64_tail), file_size) == 0);

    /* 2. >1 GiB disk-space preflight (1.5 GiB IPA needs 3.75 GiB + 128 MiB) */
    uint64_t req = 0ull;
    const uint64_t ipa_15g = (3ull * gib) / 2ull;
    const uint64_t exp_req = (ipa_15g * 2u) + (ipa_15g / 2u) + (128ull * 1024ull * 1024ull);
    assert(zizhan_ipa_check_free_space(exp_req - 1ull, ipa_15g, &req) == 0 && req == exp_req);
    assert(zizhan_ipa_check_free_space(exp_req, ipa_15g, &req) == 1);

    /* 3. WatchKit stub path classification */
    assert(zizhan_ipa_is_watch_stub_relpath("Payload/Demo.app/Watch/Companion.app/Companion") == 1);
    assert(zizhan_ipa_is_watch_stub_relpath("./Payload/Demo.app/Watch/") == 1);
    assert(zizhan_ipa_is_watch_stub_relpath("Watch/Stub.app/Info.plist") == 1);
    assert(zizhan_ipa_is_watch_stub_relpath("Payload/Demo.app/Frameworks/WatchKit.framework/WatchKit") == 0);
    assert(zizhan_ipa_is_watch_stub_relpath("Payload/Demo.app/Watchlist.json") == 0);
    assert(zizhan_ipa_is_watch_stub_relpath("../Watch/evil") == 0);

    /* 4. Deterministic ASan/UBSan fuzzing of malformed Mach-O, FAT/FAT64, LC_RPATH, and ZIP EOCD (2048 cases) */
    uint64_t rng = 0x51a7c0de9e3779b9ull;
    uint8_t fuzz[256];
    for (unsigned iter = 0u; iter < 2048u; ++iter) {
        for (size_t i = 0u; i < sizeof(fuzz); ++i) {
            rng ^= rng << 13;
            rng ^= rng >> 7;
            rng ^= rng << 17;
            fuzz[i] = (uint8_t)(rng & 0xffu);
        }
        /* Seed realistic magics on 75% of iterations to stress deep parser branches */
        const unsigned kind = iter % 8u;
        if (kind == 0u || kind == 1u) {
            zizhan_ipa_put_le32(fuzz + 0u, 0xfeedfacfu);
            zizhan_ipa_put_le32(fuzz + 4u, 0x0100000cu);
        } else if (kind == 2u) {
            zizhan_ipa_put_be32(fuzz + 0u, 0xcafebabeu);
        } else if (kind == 3u) {
            zizhan_ipa_put_be32(fuzz + 0u, 0xcafebabfu);
        } else if (kind == 4u) {
            fuzz[sizeof(fuzz) - 22u] = 0x50u;
            fuzz[sizeof(fuzz) - 21u] = 0x4bu;
            fuzz[sizeof(fuzz) - 20u] = 0x05u;
            fuzz[sizeof(fuzz) - 19u] = 0x06u;
        } else if (kind == 5u) {
            zizhan_ipa_put_le32(fuzz + 0u, 0xfeedfacfu);
            zizhan_ipa_put_le32(fuzz + 4u, 0x0100000cu);
            zizhan_ipa_put_le32(fuzz + 16u, (iter % 3u == 0u) ? UINT32_MAX : 4u);
            zizhan_ipa_put_le32(fuzz + 20u, (iter % 2u == 0u) ? UINT32_MAX : 128u);
        }
        const size_t flen = 1u + (size_t)(rng % sizeof(fuzz));
        ZizhanMachoReport rep;
        (void)zizhan_macho_inspect(fuzz, flen, &rep);
        (void)zizhan_macho_has_rpath(fuzz, flen, "/usr/lib/swift");
        (void)zizhan_macho_links_rpath_swift(fuzz, flen);
        int inj = 0;
        (void)zizhan_macho_inject_rpath_inplace(fuzz, flen, "/usr/lib/swift", &inj);
        (void)zizhan_ipa_validate_zip_eocd(fuzz, flen, (uint64_t)flen + (rng & 0xffffull));
    }
}

int main(void) {
    test_sha256_vector();
    test_fairplay_rejection_and_decrypted_pass();
    test_adhoc_4k_sign_and_re_inspect();
    test_16k_pagesize_and_entitlements_inspect();
    test_corrupt_sig_resign_preserves_cloudkit_entitlements();
    test_ident_mismatch_forces_resign();
    test_zip_relpath_and_upload_sanitizers();
    test_http8088_content_length_and_part_guards();
    test_fat64_and_multi_plugin_der_xml_fuzz();
    test_du218_plist_utf8_and_symlink_fuzz();
    test_du239_batch16_sequential_resign_and_headroom();
    test_du257_oversized_entitlements_and_codesig_overflow_fuzz();
    test_du273_concurrent_install_mutex_and_part_cleanup();
    test_du294_deep_appex_paths_and_oversized_codedirectory_fuzz();
    test_du315_three_slice_universal_fat_and_unaligned_fuzz();
    test_du512_zip_eocd_and_traversal_fuzz();
    test_du611_macho_cmdsize_wrap_rejected();
    test_du798_large_ipa_free_space_preflight();
    test_uat54_rpath_swift_inject_idempotent_and_resign();
    test_uat58_zip64_watch_and_malformed_fuzz();
    puts("PASS ipa-install18");
    return 0;
}
