/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* ZizhanInstaller.app v2 (/Applications/ZizhanInstaller.app, com.zizhan.installer):
 * Native iPadOS 18 (22H374) third-party decrypted .ipa installer & manager for Xiaomi MIX Fold 2.
 *
 * v2 Upgrades (Tier 2.1 APP-03):
 *  - Streaming chunked HTTP upload up to 12 GiB (256 KiB socket buffer) + live XHR progress bar (%, MB/MB, MB/s).
 *  - Recursive Mach-O inspection & Ad-hoc 4K + XML entitlements signing across main executable,
 *    Frameworks (.dylib / .framework), and PlugIns (.appex)!
 *  - Installed-app action sheet: Launch / View Bundle & Log Summary / One-Tap Uninstall.
 *  - Unattended modes: zizhan_ipa_autotest=1 (ZizhanDemoApp-16k.ipa) & zizhan_ipa_autotest=2 (ZizhanCompatSuite-16k.ipa).
 */
#import <UIKit/UIKit.h>
#import <objc/message.h>
#import <objc/runtime.h>
#include <arpa/inet.h>
#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <ifaddrs.h>
#include <netinet/in.h>
#include <pthread.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/sysctl.h>
#include <unistd.h>
#include <uuid/uuid.h>
#include "../zizhan-ipa-install18.h"

struct archive;
struct archive_entry;
static struct archive *(*p_archive_read_new)(void);
static int (*p_archive_read_support_format_zip)(struct archive *);
static int (*p_archive_read_open_filename)(struct archive *, const char *, size_t);
static int (*p_archive_read_next_header)(struct archive *, struct archive_entry **);
static const char *(*p_archive_entry_pathname)(struct archive_entry *);
static mode_t (*p_archive_entry_filetype)(struct archive_entry *);
static mode_t (*p_archive_entry_perm)(struct archive_entry *);
static ssize_t (*p_archive_read_data)(struct archive *, void *, size_t);
static int (*p_archive_read_free)(struct archive *);

static bool ensure_libarchive(void) {
    static dispatch_once_t once;
    static bool ok = false;
    dispatch_once(&once, ^{
        void *h = dlopen("/usr/lib/libarchive.2.dylib", RTLD_LAZY);
        if (!h) return;
        p_archive_read_new                = dlsym(h, "archive_read_new");
        p_archive_read_support_format_zip = dlsym(h, "archive_read_support_format_zip");
        p_archive_read_open_filename      = dlsym(h, "archive_read_open_filename");
        p_archive_read_next_header        = dlsym(h, "archive_read_next_header");
        p_archive_entry_pathname          = dlsym(h, "archive_entry_pathname");
        p_archive_entry_filetype          = dlsym(h, "archive_entry_filetype");
        p_archive_entry_perm              = dlsym(h, "archive_entry_perm");
        p_archive_read_data               = dlsym(h, "archive_read_data");
        p_archive_read_free               = dlsym(h, "archive_read_free");
        ok = p_archive_read_new && p_archive_read_support_format_zip &&
             p_archive_read_open_filename && p_archive_read_next_header &&
             p_archive_entry_pathname && p_archive_entry_filetype &&
             p_archive_read_data && p_archive_read_free;
    });
    return ok;
}

static bool installer_has_token(const char *args, const char *opt) {
    const size_t n = strlen(opt);
    for (const char *p = args; (p = strstr(p, opt)) != NULL; ++p) {
        if ((p == args || p[-1] == ' ' || p[-1] == '\t') &&
            (p[n] == '\0' || p[n] == ' ' || p[n] == '\t')) return true;
    }
    return false;
}

static bool installer_boot_option(const char *opt) {
    char args[2048] = {0};
    size_t len = sizeof(args) - 1;
    if (sysctlbyname("kern.zizhan_bootargs", args, &len, NULL, 0) == 0 && installer_has_token(args, opt))
        return true;
    memset(args, 0, sizeof(args));
    len = sizeof(args) - 1;
    if (sysctlbyname("kern.bootargs", args, &len, NULL, 0) == 0 && installer_has_token(args, opt))
        return true;
    return false;
}

static NSString *current_lan_ip(void) {
    struct ifaddrs *ifap = NULL;
    NSString *best = @"127.0.0.1";
    if (getifaddrs(&ifap) == 0) {
        for (struct ifaddrs *ifa = ifap; ifa; ifa = ifa->ifa_next) {
            if (!ifa->ifa_addr || ifa->ifa_addr->sa_family != AF_INET) continue;
            if (!strcmp(ifa->ifa_name, "lo0")) continue;
            char ip[INET_ADDRSTRLEN] = {0};
            struct sockaddr_in *sin = (struct sockaddr_in *)ifa->ifa_addr;
            if (inet_ntop(AF_INET, &sin->sin_addr, ip, sizeof(ip))) {
                best = [NSString stringWithUTF8String:ip];
                if (!strcmp(ifa->ifa_name, "en0")) break;
            }
        }
        freeifaddrs(ifap);
    }
    return best;
}

static double data_free_gib(double *totalGibOut) {
    struct statvfs vfs;
    if (statvfs("/private/var/mobile", &vfs) == 0) {
        if (totalGibOut) *totalGibOut = ((double)vfs.f_blocks * vfs.f_frsize) / (1024.0 * 1024.0 * 1024.0);
        return ((double)vfs.f_bavail * vfs.f_frsize) / (1024.0 * 1024.0 * 1024.0);
    }
    if (totalGibOut) *totalGibOut = 0.0;
    return 0.0;
}

static bool extract_zip_to_dir(NSString *ipaPath, NSString *destDir, NSString **errOut) {
    if (!ensure_libarchive()) {
        if (errOut) {
            *errOut = @"libarchive.2.dylib 不可用";
        }
        return false;
    }
    NSFileManager *fm = [NSFileManager defaultManager];
    struct archive *a = p_archive_read_new();
    if (!a) {
        if (errOut) {
            *errOut = @"无法初始化 libarchive 读取器";
        }
        return false;
    }
    p_archive_read_support_format_zip(a);
    if (p_archive_read_open_filename(a, [ipaPath fileSystemRepresentation], 262144) != 0) {
        p_archive_read_free(a);
        if (errOut) {
            *errOut = @"无法打开 .ipa ZIP 压缩包";
        }
        return false;
    }
    struct archive_entry *entry = NULL;
    const size_t kBufSz = 262144;
    const uint64_t kMaxExtractBytes = (16ull << 30); /* 16 GiB total extracted cap */
    uint8_t *chunk = malloc(kBufSz);
    bool ok = chunk != NULL;
    unsigned extractedFiles = 0;
    uint64_t totalExtractedBytes = 0ull;
    int hdrRc = 0;
    while (ok && (hdrRc = p_archive_read_next_header(a, &entry)) == 0) {
        const char *rawRel = p_archive_entry_pathname(entry);
        if (!rawRel || !rawRel[0]) {
            continue;
        }
        const size_t rawLen = strlen(rawRel);
        const mode_t ftype = p_archive_entry_filetype(entry) & S_IFMT;
        const bool isDir = (ftype == S_IFDIR) || (rawRel[rawLen - 1] == '/');
        char cleanRel[520];
        const int relRc = zizhan_ipa_clean_zip_relpath(rawRel, cleanRel, sizeof(cleanRel));
        if (relRc == 0 && isDir) {
            /* Harmless archive-root '.' or './' directory entry */
            continue;
        }
        if (relRc <= 0 || !zizhan_ipa_safe_zip_relpath(rawRel)) {
            ok = false;
            if (errOut) {
                *errOut = @"IPA 包含非法路径条目，已拒绝解压";
            }
            break;
        }
        /* UAT-58: Skip incompatible WatchKit companion stubs during streaming extraction. */
        if (zizhan_ipa_is_watch_stub_relpath(cleanRel) != 0) {
            continue;
        }
        NSString *rel = [NSString stringWithUTF8String:cleanRel];
        if (!rel.length) {
            ok = false;
            break;
        }
        NSString *full = [destDir stringByAppendingPathComponent:rel];

        if (isDir) {
            if (![fm createDirectoryAtPath:full withIntermediateDirectories:YES attributes:nil error:nil]) {
                ok = false;
                break;
            }
            struct stat dstSt;
            if (lstat([full fileSystemRepresentation], &dstSt) != 0 || !S_ISDIR(dstSt.st_mode)) {
                ok = false;
                break;
            }
            (void)chmod([full fileSystemRepresentation], 0755);
            continue;
        }
        /* Reject symlinks, FIFOs, sockets and device nodes inside untrusted IPAs */
        if (ftype != S_IFREG && ftype != 0) {
            ok = false;
            if (errOut) {
                *errOut = @"IPA 包含符号链接或特殊设备节点，出于安全策略已拒绝";
            }
            break;
        }
        NSString *parentDir = [full stringByDeletingLastPathComponent];
        if (![fm createDirectoryAtPath:parentDir withIntermediateDirectories:YES attributes:nil error:nil]) {
            ok = false;
            break;
        }
        struct stat parSt;
        if (lstat([parentDir fileSystemRepresentation], &parSt) != 0 || !S_ISDIR(parSt.st_mode)) {
            ok = false;
            break;
        }
        (void)chmod([parentDir fileSystemRepresentation], 0755);
        int fd = open([full fileSystemRepresentation], O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0644);
        if (fd < 0) {
            ok = false;
            break;
        }
        ssize_t r = 0;
        while ((r = p_archive_read_data(a, chunk, kBufSz)) > 0) {
            if ((uint64_t)r > kMaxExtractBytes - totalExtractedBytes) {
                ok = false;
                if (errOut) {
                    *errOut = @"IPA 解压总大小超过 16 GiB 安全上限，已拒绝";
                }
                break;
            }
            totalExtractedBytes += (uint64_t)r;
            ssize_t off = 0;
            while (off < r) {
                ssize_t w = write(fd, chunk + off, (size_t)(r - off));
                if (w < 0 && errno == EINTR) {
                    continue;
                }
                if (w <= 0) {
                    ok = false;
                    break;
                }
                off += w;
            }
            if (!ok) {
                break;
            }
        }
        if (r < 0) {
            ok = false;
        }
        mode_t perm = p_archive_entry_perm ? p_archive_entry_perm(entry) : 0644;
        if (ok) {
            (void)fchmod(fd, (perm & 0111) ? 0755 : 0644);
        }
        if (close(fd) != 0) {
            ok = false;
        } else if (ok) {
            ++extractedFiles;
        }
    }
    /* libarchive ARCHIVE_EOF == 1; negative hdrRc indicates truncated/corrupt ZIP */
    if (ok && hdrRc != 1) {
        ok = false;
    }
    free(chunk);
    p_archive_read_free(a);
    if ((!ok || extractedFiles == 0) && errOut && !*errOut) {
        *errOut = @"解压 .ipa 文件失败（压缩包损坏或 Data 空间不足）";
    }
    return ok && extractedFiles > 0;
}

static int resign_thin_macho_file_streaming(NSString *binPath, const char *ident,
                                            const uint8_t *customEnt, size_t customEntLen,
                                            const uint8_t *customDer, size_t customDerLen) {
    int fd = open([binPath fileSystemRepresentation], O_RDWR | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) {
        return ZIZHAN_IPA_ERR_TRUNCATED;
    }
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size < 64) {
        close(fd);
        return ZIZHAN_IPA_ERR_TRUNCATED;
    }
    const size_t curLen = (size_t)st.st_size;
    const size_t hdrCap = curLen < 65536u ? curLen : 65536u;
    uint8_t *hdr = (uint8_t *)malloc(hdrCap);
    if (!hdr) {
        close(fd);
        return ZIZHAN_IPA_ERR_ARGS;
    }
    size_t hdrGot = 0u;
    while (hdrGot < hdrCap) {
        ssize_t r = pread(fd, hdr + hdrGot, hdrCap - hdrGot, (off_t)hdrGot);
        if (r < 0 && errno == EINTR) {
            continue;
        }
        if (r <= 0) {
            free(hdr);
            close(fd);
            return ZIZHAN_IPA_ERR_TRUNCATED;
        }
        hdrGot += (size_t)r;
    }
    if (zizhan_ipa_le32(hdr) != 0xfeedfacfu || zizhan_ipa_le32(hdr + 4u) != 0x0100000cu) {
        free(hdr);
        close(fd);
        return ZIZHAN_IPA_ERR_NOT_MACHO;
    }
    const uint32_t ncmds = zizhan_ipa_le32(hdr + 16u);
    const uint32_t sizeofcmds = zizhan_ipa_le32(hdr + 20u);
    if (ncmds > 4096u || 32ull + (uint64_t)sizeofcmds > hdrCap) {
        free(hdr);
        close(fd);
        return ZIZHAN_IPA_ERR_TRUNCATED;
    }

    uint32_t linkedit_cmd_off = 0u;
    uint32_t cs_cmd_off = 0u;
    uint32_t first_sect_fileoff = (curLen > 0xffffffffu) ? 0xffffffffu : (uint32_t)curLen;
    uint64_t text_fileoff = 0ull, text_filesize = 0ull;
    uint32_t off = 32u;
    const uint32_t cmds_end = 32u + sizeofcmds;
    for (uint32_t i = 0u; i < ncmds; ++i) {
        if (off > cmds_end || cmds_end - off < 8u) {
            free(hdr);
            close(fd);
            return ZIZHAN_IPA_ERR_TRUNCATED;
        }
        const uint32_t cmd = zizhan_ipa_le32(hdr + off);
        const uint32_t cmdsize = zizhan_ipa_le32(hdr + off + 4u);
        if (cmdsize < 8u || cmdsize > cmds_end - off) {
            free(hdr);
            close(fd);
            return ZIZHAN_IPA_ERR_TRUNCATED;
        }
        if (cmd == 0x19u && cmdsize >= 72u) {
            if (memcmp(hdr + off + 8u, "__LINKEDIT\0", 11u) == 0) {
                linkedit_cmd_off = off;
            } else if (memcmp(hdr + off + 8u, "__TEXT\0", 7u) == 0) {
                text_fileoff = zizhan_ipa_le64(hdr + off + 40u);
                text_filesize = zizhan_ipa_le64(hdr + off + 48u);
                const uint32_t nsects = zizhan_ipa_le32(hdr + off + 64u);
                if (72ull + (uint64_t)nsects * 80ull <= cmdsize) {
                    for (uint32_t s = 0u; s < nsects; ++s) {
                        const uint32_t soff = zizhan_ipa_le32(hdr + off + 72u + s * 80u + 48u);
                        if (soff > 0u && soff < first_sect_fileoff) {
                            first_sect_fileoff = soff;
                        }
                    }
                }
            }
        } else if (cmd == 0x1du && cmdsize == 16u) {
            cs_cmd_off = off;
        }
        off += cmdsize;
    }
    if (!linkedit_cmd_off) {
        free(hdr);
        close(fd);
        return ZIZHAN_IPA_ERR_NO_LINKEDIT;
    }

    size_t code_limit = curLen;
    if (cs_cmd_off) {
        const uint32_t old_off = zizhan_ipa_le32(hdr + cs_cmd_off + 8u);
        if (old_off >= 64u && old_off <= curLen) {
            code_limit = old_off;
        }
    } else {
        if (32u + sizeofcmds + 16u > first_sect_fileoff || 32u + sizeofcmds + 16u > hdrCap) {
            free(hdr);
            close(fd);
            return ZIZHAN_IPA_ERR_NO_HEADER_SPACE;
        }
    }

    const char *sig_id = (ident && ident[0]) ? ident : "com.zizhan.adhoc";
    const int has_der = (customDer != NULL && customDerLen > 0u && customDerLen <= 65536u) ? 1 : 0;
    if (code_limit > 0xfffffff0ull) {
        free(hdr);
        close(fd);
        return ZIZHAN_IPA_ERR_ARGS;
    }
    const size_t aligned_limit = (code_limit + 15u) & ~15u;
    const size_t id_len = strlen(sig_id) + 1u;
    if (aligned_limit > 0xfffffff0ull || id_len > 1024u || (customEnt && customEntLen > 65536u)) {
        free(hdr);
        close(fd);
        return ZIZHAN_IPA_ERR_ARGS;
    }
    const size_t id_padded = (id_len + 3u) & ~3u;
    const uint32_t n_special = has_der ? 7u : 5u;
    const uint32_t n_slots = (uint32_t)((aligned_limit + 4095u) / 4096u);
    const uint32_t cd_hdr_len = 88u;
    const uint32_t hash_off = cd_hdr_len + (uint32_t)id_padded + n_special * 32u;
    const uint64_t cd_len64 = (uint64_t)hash_off + (uint64_t)n_slots * 32ull;
    if (cd_len64 > 0x7fffffffu) {
        free(hdr);
        close(fd);
        return ZIZHAN_IPA_ERR_ARGS;
    }
    const uint32_t cd_len = (uint32_t)cd_len64;

    char default_ent_xml[640];
    const uint8_t *ent_src = customEnt;
    uint32_t ent_xml_len = (uint32_t)customEntLen;
    if (!ent_src || ent_xml_len == 0u) {
        ent_xml_len = (uint32_t)zizhan_ipa_build_default_entitlements_xml(
            sig_id, default_ent_xml, sizeof(default_ent_xml));
        ent_src = (const uint8_t *)default_ent_xml;
    }
    const uint32_t ent_blob_len = 8u + ent_xml_len;
    const uint32_t der_blob_len = has_der ? (8u + (uint32_t)customDerLen) : 0u;
    const uint32_t sb_cnt = has_der ? 3u : 2u;
    const uint32_t sb_hdr_len = 12u + sb_cnt * 8u;
    const uint64_t sb_len64 = (uint64_t)sb_hdr_len + (uint64_t)cd_len + (uint64_t)ent_blob_len + (uint64_t)der_blob_len;
    if (!ent_xml_len || sb_len64 > 0x7fffffffull || aligned_limit > 0xfffffff0ull ||
        (uint64_t)aligned_limit + sb_len64 > 0xffffffffull) {
        free(hdr);
        close(fd);
        return ZIZHAN_IPA_ERR_ARGS;
    }
    const uint32_t sb_len = (uint32_t)sb_len64;

    if (!cs_cmd_off) {
        cs_cmd_off = 32u + sizeofcmds;
        zizhan_ipa_put_le32(hdr + cs_cmd_off, 0x1du);
        zizhan_ipa_put_le32(hdr + cs_cmd_off + 4u, 16u);
        zizhan_ipa_put_le32(hdr + 16u, ncmds + 1u);
        zizhan_ipa_put_le32(hdr + 20u, sizeofcmds + 16u);
    }
    zizhan_ipa_put_le32(hdr + cs_cmd_off + 8u, (uint32_t)aligned_limit);
    zizhan_ipa_put_le32(hdr + cs_cmd_off + 12u, sb_len);

    const uint64_t le_fileoff = zizhan_ipa_le64(hdr + linkedit_cmd_off + 40u);
    const uint64_t new_total = aligned_limit + sb_len;
    if (new_total < le_fileoff) {
        free(hdr);
        close(fd);
        return ZIZHAN_IPA_ERR_NO_LINKEDIT;
    }
    const uint64_t le_filesz = new_total - le_fileoff;
    const uint64_t le_vmsz = (le_filesz + 16383ull) & ~16383ull;
    zizhan_ipa_put_le64(hdr + linkedit_cmd_off + 32u, le_vmsz);
    zizhan_ipa_put_le64(hdr + linkedit_cmd_off + 48u, le_filesz);

    const uint32_t filetype = zizhan_ipa_le32(hdr + 12u);
    const size_t hdrWriteLen = 32u + zizhan_ipa_le32(hdr + 20u);
    size_t hw = 0u;
    while (hw < hdrWriteLen) {
        ssize_t w = pwrite(fd, hdr + hw, hdrWriteLen - hw, (off_t)hw);
        if (w < 0 && errno == EINTR) {
            continue;
        }
        if (w <= 0) {
            free(hdr);
            close(fd);
            return ZIZHAN_IPA_ERR_TRUNCATED;
        }
        hw += (size_t)w;
    }
    free(hdr);

    if (aligned_limit > code_limit) {
        uint8_t zeros[16] = {0};
        const size_t pad = aligned_limit - code_limit;
        size_t pw = 0u;
        while (pw < pad) {
            ssize_t w = pwrite(fd, zeros + pw, pad - pw, (off_t)(code_limit + pw));
            if (w < 0 && errno == EINTR) {
                continue;
            }
            if (w <= 0) {
                close(fd);
                return ZIZHAN_IPA_ERR_TRUNCATED;
            }
            pw += (size_t)w;
        }
    }

    uint8_t *sb = (uint8_t *)calloc(1u, sb_len);
    uint8_t *ioBuf = (uint8_t *)malloc(262144u);
    if (!sb || !ioBuf) {
        free(sb);
        free(ioBuf);
        close(fd);
        return ZIZHAN_IPA_ERR_ARGS;
    }

    zizhan_ipa_put_be32(sb + 0u,  0xfade0cc0u);
    zizhan_ipa_put_be32(sb + 4u,  sb_len);
    zizhan_ipa_put_be32(sb + 8u,  sb_cnt);
    zizhan_ipa_put_be32(sb + 12u, 0u);
    zizhan_ipa_put_be32(sb + 16u, sb_hdr_len);
    zizhan_ipa_put_be32(sb + 20u, 5u);
    zizhan_ipa_put_be32(sb + 24u, sb_hdr_len + cd_len);
    if (has_der) {
        zizhan_ipa_put_be32(sb + 28u, 7u);
        zizhan_ipa_put_be32(sb + 32u, sb_hdr_len + cd_len + ent_blob_len);
    }

    uint8_t *eb = sb + sb_hdr_len + cd_len;
    zizhan_ipa_put_be32(eb + 0u, 0xfade7171u);
    zizhan_ipa_put_be32(eb + 4u, ent_blob_len);
    memcpy(eb + 8u, ent_src, ent_xml_len);

    uint8_t *deb = NULL;
    if (has_der) {
        deb = sb + sb_hdr_len + cd_len + ent_blob_len;
        zizhan_ipa_put_be32(deb + 0u, 0xfade7172u);
        zizhan_ipa_put_be32(deb + 4u, der_blob_len);
        memcpy(deb + 8u, customDer, customDerLen);
    }

    uint8_t *cd = sb + sb_hdr_len;
    zizhan_ipa_put_be32(cd + 0u,  0xfade0c02u);
    zizhan_ipa_put_be32(cd + 4u,  cd_len);
    zizhan_ipa_put_be32(cd + 8u,  0x00020400u);
    zizhan_ipa_put_be32(cd + 12u, 0x00000002u);
    zizhan_ipa_put_be32(cd + 16u, hash_off);
    zizhan_ipa_put_be32(cd + 20u, cd_hdr_len);
    zizhan_ipa_put_be32(cd + 24u, n_special);
    zizhan_ipa_put_be32(cd + 28u, n_slots);
    zizhan_ipa_put_be32(cd + 32u, (uint32_t)aligned_limit);
    cd[36u] = 32u;
    cd[37u] = 2u;
    cd[38u] = 0u;
    cd[39u] = 12u;
    zizhan_ipa_put_be32(cd + 64u, (uint32_t)(text_fileoff >> 32));
    zizhan_ipa_put_be32(cd + 68u, (uint32_t)text_fileoff);
    zizhan_ipa_put_be32(cd + 72u, (uint32_t)(text_filesize >> 32));
    zizhan_ipa_put_be32(cd + 76u, (uint32_t)text_filesize);
    zizhan_ipa_put_be32(cd + 84u, filetype == 2u ? 1u : 0u);
    memcpy(cd + cd_hdr_len, sig_id, id_len);
    zizhan_ipa_sha256(eb, ent_blob_len, cd + hash_off - 5u * 32u);
    if (has_der && deb) {
        zizhan_ipa_sha256(deb, der_blob_len, cd + hash_off - 7u * 32u);
    }

    uint32_t p = 0u;
    while (p < n_slots) {
        const size_t chunkStart = (size_t)p * 4096u;
        const size_t rem = aligned_limit - chunkStart;
        const size_t want = rem < 262144u ? rem : 262144u;
        size_t got = 0u;
        while (got < want) {
            ssize_t r = pread(fd, ioBuf + got, want - got, (off_t)(chunkStart + got));
            if (r < 0 && errno == EINTR) {
                continue;
            }
            if (r <= 0) {
                free(sb);
                free(ioBuf);
                close(fd);
                return ZIZHAN_IPA_ERR_TRUNCATED;
            }
            got += (size_t)r;
        }
        size_t boff = 0u;
        while (boff < want && p < n_slots) {
            const size_t plen = (want - boff) >= 4096u ? 4096u : (want - boff);
            zizhan_ipa_sha256(ioBuf + boff, plen, cd + hash_off + (size_t)p * 32u);
            boff += plen;
            ++p;
        }
    }
    free(ioBuf);

    size_t sw = 0u;
    while (sw < sb_len) {
        ssize_t w = pwrite(fd, sb + sw, sb_len - sw, (off_t)(aligned_limit + sw));
        if (w < 0 && errno == EINTR) {
            continue;
        }
        if (w <= 0) {
            free(sb);
            close(fd);
            return ZIZHAN_IPA_ERR_TRUNCATED;
        }
        sw += (size_t)w;
    }
    free(sb);
    if (ftruncate(fd, (off_t)new_total) != 0) {
        close(fd);
        return ZIZHAN_IPA_ERR_TRUNCATED;
    }
    (void)fchmod(fd, 0755);
    (void)fsync(fd);
    if (close(fd) != 0) {
        return ZIZHAN_IPA_ERR_TRUNCATED;
    }
    return ZIZHAN_IPA_OK;
}

static int inspect_or_sign_macho_file(NSString *binPath, NSString *bundleId, BOOL requireIdentMatch,
                                      ZizhanMachoReport *repOut, NSString **errOut) {
    struct stat lst;
    if (lstat([binPath fileSystemRepresentation], &lst) != 0 || !S_ISREG(lst.st_mode)) {
        if (errOut) {
            *errOut = @"可执行文件缺失或非常规文件";
        }
        return ZIZHAN_IPA_ERR_TRUNCATED;
    }
    NSData *data = [NSData dataWithContentsOfFile:binPath options:NSDataReadingMappedIfSafe error:nil];
    if (!data) {
        if (errOut) {
            *errOut = @"无法读取可执行文件";
        }
        return ZIZHAN_IPA_ERR_TRUNCATED;
    }
    if (data.length < 4) {
        if (errOut) {
            *errOut = @"非 Mach-O 二进制文件";
        }
        return ZIZHAN_IPA_ERR_NOT_MACHO;
    }
    if (data.length < 64) {
        const uint8_t *hdr4 = (const uint8_t *)data.bytes;
        const uint32_t mbe = zizhan_ipa_be32(hdr4);
        const uint32_t mle = zizhan_ipa_le32(hdr4);
        if (mbe == 0xcafebabeu || mbe == 0xcafebabfu || mle == 0xfeedfacfu) {
            if (errOut) {
                *errOut = @"Mach-O 可执行文件截断或过小";
            }
            return ZIZHAN_IPA_ERR_TRUNCATED;
        }
        if (mle == 0xfeedfaceu || mbe == 0xfeedfaceu) {
            if (errOut) {
                *errOut = @"缺少 64 位 arm64 Mach-O 切片";
            }
            return ZIZHAN_IPA_ERR_NO_ARM64_SLICE;
        }
        if (errOut) {
            *errOut = @"非 Mach-O 二进制文件";
        }
        return ZIZHAN_IPA_ERR_NOT_MACHO;
    }
    ZizhanMachoReport rep;
    int rc = zizhan_macho_inspect((const uint8_t *)data.bytes, data.length, &rep);
    if (rc == ZIZHAN_IPA_ERR_FAIRPLAY_ENCRYPTED) {
        if (repOut) {
            *repOut = rep;
        }
        if (errOut) {
            *errOut = [NSString stringWithFormat:@"检测到 App Store FairPlay 硬件加密 (cryptid=%u)，请使用已脱壳 (Decrypted) IPA", rep.cryptid];
        }
        return rc;
    }
    if (rc != ZIZHAN_IPA_OK) {
        if (errOut) {
            *errOut = [NSString stringWithFormat:@"非标准 arm64 Mach-O 可执行文件 (rc=%d)", rc];
        }
        return rc;
    }
    /* UAT-54: Auto-inject LC_RPATH /usr/lib/swift into header padding when a thin arm64 Mach-O
     * links @rpath/libswift*.dylib (e.g. sdk 27.1 SameBoy) and lacks /usr/lib/swift LC_RPATH. */
    BOOL rpathInjected = NO;
    if (rep.slice_offset == 0u &&
        zizhan_macho_links_rpath_swift((const uint8_t *)data.bytes, data.length) != 0 &&
        zizhan_macho_has_rpath((const uint8_t *)data.bytes, data.length, "/usr/lib/swift") == 0) {
        const size_t hdrCap = data.length < 65536u ? data.length : 65536u;
        uint8_t *hdrBuf = (uint8_t *)malloc(hdrCap);
        if (hdrBuf != NULL) {
            memcpy(hdrBuf, data.bytes, hdrCap);
            int didInject = 0;
            if (zizhan_macho_inject_rpath_inplace(hdrBuf, hdrCap, "/usr/lib/swift", &didInject) == ZIZHAN_IPA_OK &&
                didInject != 0) {
                const size_t hdrWriteLen = 32u + (size_t)zizhan_ipa_le32(hdrBuf + 20u);
                if (hdrWriteLen <= hdrCap) {
                    int rfd = open([binPath fileSystemRepresentation], O_RDWR | O_NOFOLLOW | O_CLOEXEC);
                    if (rfd >= 0) {
                        size_t rw = 0u;
                        bool writeOk = true;
                        while (rw < hdrWriteLen) {
                            ssize_t w = pwrite(rfd, hdrBuf + rw, hdrWriteLen - rw, (off_t)rw);
                            if (w < 0 && errno == EINTR) {
                                continue;
                            }
                            if (w <= 0) {
                                writeOk = false;
                                break;
                            }
                            rw += (size_t)w;
                        }
                        if (close(rfd) != 0) {
                            writeOk = false;
                        }
                        if (writeOk) {
                            rpathInjected = YES;
                            NSData *reloaded = [NSData dataWithContentsOfFile:binPath options:NSDataReadingMappedIfSafe error:nil];
                            if (reloaded) {
                                data = reloaded;
                                (void)zizhan_macho_inspect((const uint8_t *)data.bytes, data.length, &rep);
                            }
                        }
                    }
                }
            }
            free(hdrBuf);
        }
    }
    const bool identMismatch = requireIdentMatch && bundleId.length &&
        zizhan_ipa_ident_mismatch(&rep, [bundleId UTF8String]);
    const bool needResign = rpathInjected ||
        (!rep.has_code_sig) ||
        identMismatch ||
        (!zizhan_macho_code_sig_valid_sample((const uint8_t *)data.bytes, data.length, &rep));
    if (needResign) {
        /* Preserve embedded XML (slot 5) AND DER (slot 7) entitlements (e.g. CloudKit
         * container identifiers read via csops CS_OPS_DER_ENTITLEMENTS_BLOB in Darwin 24). */
        NSData *savedEnt = nil;
        if (rep.entitlements_off != 0u && rep.entitlements_len > 0u &&
            rep.entitlements_len <= 65536u &&
            (uint64_t)rep.entitlements_off + (uint64_t)rep.entitlements_len <= data.length) {
            savedEnt = [NSData dataWithBytes:((const uint8_t *)data.bytes + rep.entitlements_off)
                                      length:rep.entitlements_len];
        }
        NSData *savedDer = nil;
        if (rep.der_entitlements_off != 0u && rep.der_entitlements_len > 0u &&
            rep.der_entitlements_len <= 65536u &&
            (uint64_t)rep.der_entitlements_off + (uint64_t)rep.der_entitlements_len <= data.length) {
            savedDer = [NSData dataWithBytes:((const uint8_t *)data.bytes + rep.der_entitlements_off)
                                      length:rep.der_entitlements_len];
        }
        const char *ident = (identMismatch && bundleId.length) ? [bundleId UTF8String] :
                            (rep.signing_id[0] ? rep.signing_id :
                            (bundleId.length ? [bundleId UTF8String] : "com.zizhan.adhoc"));
        bool signedOk = false;
        if (rep.slice_offset == 0u) {
            /* Stream-sign thin arm64 binaries in-place (~5 MiB RAM even for 600 MiB apps). */
            data = nil;
            int src = resign_thin_macho_file_streaming(
                binPath, ident,
                savedEnt ? (const uint8_t *)savedEnt.bytes : NULL,
                savedEnt ? savedEnt.length : 0u,
                savedDer ? (const uint8_t *)savedDer.bytes : NULL,
                savedDer ? savedDer.length : 0u);
            if (src == ZIZHAN_IPA_OK) {
                NSData *verifyData = [NSData dataWithContentsOfFile:binPath options:NSDataReadingMappedIfSafe error:nil];
                if (verifyData &&
                    zizhan_macho_inspect((const uint8_t *)verifyData.bytes, verifyData.length, &rep) == ZIZHAN_IPA_OK &&
                    rep.has_code_sig &&
                    zizhan_macho_code_sig_valid_sample((const uint8_t *)verifyData.bytes, verifyData.length, &rep)) {
                    signedOk = true;
                }
            }
        } else {
            if ((uint64_t)rep.slice_offset + (uint64_t)rep.slice_size > data.length || rep.slice_size < 64u) {
                if (errOut) {
                    *errOut = @"Universal 胖二进制 arm64 切片范围无效";
                }
                return ZIZHAN_IPA_ERR_TRUNCATED;
            }
            const uint8_t *slicePtr = (const uint8_t *)data.bytes + rep.slice_offset;
            const size_t sliceLen = rep.slice_size;
            size_t cap = sliceLen + zizhan_macho_adhoc_blob_bound_ex(sliceLen, ident, savedEnt.length, savedDer.length);
            NSMutableData *mut = [NSMutableData dataWithLength:cap];
            if (mut) {
                memcpy(mut.mutableBytes, slicePtr, sliceLen);
                size_t newLen = 0;
                int src = zizhan_macho_sign_adhoc_4k_with_entitlements_der(
                    (uint8_t *)mut.mutableBytes, sliceLen, cap, ident,
                    savedEnt ? (const uint8_t *)savedEnt.bytes : NULL,
                    savedEnt ? savedEnt.length : 0u,
                    savedDer ? (const uint8_t *)savedDer.bytes : NULL,
                    savedDer ? savedDer.length : 0u,
                    &newLen);
                if (src == ZIZHAN_IPA_OK) {
                    mut.length = newLen;
                    if ([mut writeToFile:binPath atomically:YES]) {
                        (void)chmod([binPath fileSystemRepresentation], 0755);
                        if (zizhan_macho_inspect((const uint8_t *)mut.bytes, mut.length, &rep) == ZIZHAN_IPA_OK &&
                            rep.has_code_sig &&
                            zizhan_macho_code_sig_valid_sample((const uint8_t *)mut.bytes, mut.length, &rep)) {
                            signedOk = true;
                        }
                    }
                }
            }
        }
        if (!signedOk) {
            if (errOut) {
                *errOut = @"脱壳 Mach-O 自动补签 4K Ad-hoc 签名失败（Mach-O header 空隙不足或磁盘已满）";
            }
            return ZIZHAN_IPA_ERR_NO_HEADER_SPACE;
        }
    }
    (void)chmod([binPath fileSystemRepresentation], 0755);
    if (repOut) {
        *repOut = rep;
    }
    return ZIZHAN_IPA_OK;
}

static BOOL sign_nested_bundles_recursive(NSString *bundleDir, NSString *fallbackBid,
                                          unsigned depth, NSString **errOut) {
    if (!bundleDir.length) {
        return YES;
    }
    if (depth > 6u) {
        if (errOut) {
            *errOut = @"IPA 嵌套 Bundle 目录层级过深";
        }
        return NO;
    }
    NSFileManager *fm = [NSFileManager defaultManager];
    NSArray<NSString *> *containers = @[@"Frameworks", @"PlugIns", @"Extensions", @"XPCServices"];
    for (NSString *cname in containers) {
        NSString *dir = [bundleDir stringByAppendingPathComponent:cname];
        struct stat dirSt;
        if (lstat([dir fileSystemRepresentation], &dirSt) != 0 || !S_ISDIR(dirSt.st_mode)) {
            continue;
        }
        for (NSString *sub in [fm contentsOfDirectoryAtPath:dir error:nil]) {
            NSString *p = [dir stringByAppendingPathComponent:sub];
            struct stat st;
            if (lstat([p fileSystemRepresentation], &st) != 0 || S_ISLNK(st.st_mode)) {
                continue;
            }
            if ([sub hasSuffix:@".dylib"] && S_ISREG(st.st_mode)) {
                NSString *subErr = nil;
                int rc = inspect_or_sign_macho_file(p, fallbackBid, NO, NULL, &subErr);
                if (rc != ZIZHAN_IPA_OK) {
                    if (errOut) {
                        *errOut = [NSString stringWithFormat:@"嵌套动态库 %@ 校验失败：%@",
                                   sub, subErr ?: @"无效或受保护的 Mach-O"];
                    }
                    return NO;
                }
            } else if (S_ISDIR(st.st_mode) &&
                       ([sub hasSuffix:@".framework"] || [sub hasSuffix:@".appex"] ||
                        [sub hasSuffix:@".bundle"] || [sub hasSuffix:@".xpc"])) {
                const BOOL isResourceBundle = [sub hasSuffix:@".bundle"];
                NSString *fplistPath = [p stringByAppendingPathComponent:@"Info.plist"];
                NSDictionary *finfo = [NSDictionary dictionaryWithContentsOfFile:fplistPath];
                NSString *rawFbid = [finfo[@"CFBundleIdentifier"] isKindOfClass:[NSString class]] ? finfo[@"CFBundleIdentifier"] : nil;
                /* DU-338 / DU-355: Some real-world .tipa frameworks ship unexpanded Xcode macros like
                 * "$(PRODUCT_BUNDLE_IDENTIFIER)" or "${EXECUTABLE_NAME}" in Info.plist; rewrite staged
                 * Info.plist to valid deterministic identifiers so installd & CodeDirectory match cleanly. */
                NSString *declExeRaw = [finfo[@"CFBundleExecutable"] isKindOfClass:[NSString class]] ? finfo[@"CFBundleExecutable"] : nil;
                const BOOL bidHasMacro = (rawFbid.length > 0) &&
                                         ([rawFbid containsString:@"$("] || [rawFbid containsString:@"${"]);
                const BOOL exeHasMacro = (declExeRaw.length > 0) &&
                                         ([declExeRaw containsString:@"$("] || [declExeRaw containsString:@"${"]);
                if (!isResourceBundle && finfo && (bidHasMacro || exeHasMacro)) {
                    NSString *stem = [sub stringByDeletingPathExtension];
                    NSMutableDictionary *mutInfo = [finfo mutableCopy];
                    if (bidHasMacro) {
                        NSMutableString *cleanStem = [NSMutableString stringWithCapacity:stem.length];
                        for (NSUInteger ci = 0; ci < stem.length; ++ci) {
                            unichar ch = [stem characterAtIndex:ci];
                            if ((ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') ||
                                (ch >= '0' && ch <= '9') || ch == '-' || ch == '.') {
                                [cleanStem appendFormat:@"%C", ch];
                            }
                        }
                        if (!cleanStem.length) {
                            [cleanStem appendString:@"framework"];
                        }
                        NSString *parentId = (fallbackBid.length && ![fallbackBid containsString:@"$("] && ![fallbackBid containsString:@"${"])
                                                 ? fallbackBid
                                                 : @"com.zizhan.app";
                        NSString *fixedBid = [NSString stringWithFormat:@"%@.%@", parentId, cleanStem];
                        mutInfo[@"CFBundleIdentifier"] = fixedBid;
                        rawFbid = fixedBid;
                    }
                    if (exeHasMacro && stem.length) {
                        mutInfo[@"CFBundleExecutable"] = stem;
                        declExeRaw = stem;
                    }
                    NSData *bplist = [NSPropertyListSerialization dataWithPropertyList:mutInfo
                                                                                format:NSPropertyListBinaryFormat_v1_0
                                                                               options:0
                                                                                 error:nil];
                    if (bplist && [bplist writeToFile:fplistPath atomically:YES]) {
                        finfo = mutInfo;
                    }
                }
                NSString *fbid = rawFbid.length ? rawFbid : fallbackBid;
                NSString *declExe = declExeRaw;
                NSString *fexe = declExe.length ? declExe : [sub stringByDeletingPathExtension];
                /* Recurse into nested PlugIns/<ext>.appex/Frameworks/<lib> BEFORE signing outer bundle */
                if (!sign_nested_bundles_recursive(p, fbid, depth + 1u, errOut)) {
                    return NO;
                }
                if ([fexe containsString:@"/"] || [fexe containsString:@"\\"] || [fexe isEqualToString:@".."]) {
                    if (errOut) {
                        *errOut = [NSString stringWithFormat:@"嵌套组件 %@ 的 CFBundleExecutable 非法", sub];
                    }
                    return NO;
                }
                if (fexe.length) {
                    NSString *fp = [p stringByAppendingPathComponent:fexe];
                    struct stat exeSt;
                    if (lstat([fp fileSystemRepresentation], &exeSt) == 0) {
                        if (!S_ISREG(exeSt.st_mode)) {
                            if (!isResourceBundle) {
                                if (errOut) {
                                    *errOut = [NSString stringWithFormat:@"嵌套组件 %@ 的可执行体不是常规文件", sub];
                                }
                                return NO;
                            }
                            continue;
                        }
                        NSString *subErr = nil;
                        /* installd strictly verifies cd_ident == CFBundleIdentifier for nested .framework,
                         * .appex, and .xpc bundles (caught live on Streamer/Asspp/AppStorePlus/TrollDecrypt). */
                        const BOOL reqExtId = ([sub hasSuffix:@".framework"] || [sub hasSuffix:@".appex"] || [sub hasSuffix:@".xpc"]) &&
                            [finfo[@"CFBundleIdentifier"] isKindOfClass:[NSString class]] &&
                            ((NSString *)finfo[@"CFBundleIdentifier"]).length > 0;
                        int rc = inspect_or_sign_macho_file(fp, fbid, reqExtId, NULL, &subErr);
                        if (isResourceBundle && rc == ZIZHAN_IPA_ERR_NOT_MACHO) {
                            /* Pure resource .bundle with non-Mach-O payload file: skip without chmod 0755 */
                            continue;
                        }
                        if (rc != ZIZHAN_IPA_OK) {
                            if (errOut) {
                                *errOut = [NSString stringWithFormat:@"嵌套组件 %@ 校验失败：%@",
                                           sub, subErr ?: @"无效或受保护的 Mach-O"];
                            }
                            return NO;
                        }
                    } else if (!isResourceBundle && ([sub hasSuffix:@".appex"] || [sub hasSuffix:@".xpc"])) {
                        if (errOut) {
                            *errOut = [NSString stringWithFormat:@"嵌套扩展 %@ 缺少可执行文件 %@", sub, fexe];
                        }
                        return NO;
                    }
                }
            }
        }
    }
    return YES;
}

static BOOL sign_nested_bundles_in_app(NSString *appDir, NSString *fallbackBid, NSString **errOut) {
    return sign_nested_bundles_recursive(appDir, fallbackBid, 0u, errOut);
}

@interface ZizhanIpaItem : NSObject
@property (nonatomic, copy) NSString *path;
@property (nonatomic, copy) NSString *fileName;
@property (nonatomic, assign) uint64_t fileBytes;
@end
@implementation ZizhanIpaItem
@end

@interface ZizhanInstallerController : UITableViewController
@property (nonatomic, strong) NSMutableArray<ZizhanIpaItem *> *ipas;
@property (nonatomic, strong) NSMutableArray<NSDictionary *> *installedApps;
@property (nonatomic, copy) NSString *statusMessage;
@property (nonatomic, assign) BOOL opBusy;
- (void)reloadAll;
- (BOOL)installIpaAtPath:(NSString *)ipaPath installedBundleOut:(NSString **)bundleOut errorMessage:(NSString **)errOut;
- (BOOL)uninstallBundleID:(NSString *)bid;
@end

static ZizhanInstallerController *gMainController;
static pthread_mutex_t gInstallerOpMutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t gHttpInstallLock = PTHREAD_MUTEX_INITIALIZER;

static void send_http_all(int cfd, const char *buf, size_t len) {
    size_t off = 0u;
    while (off < len) {
        ssize_t w = send(cfd, buf + off, len - off, 0);
        if (w < 0 && errno == EINTR) {
            continue;
        }
        if (w <= 0) {
            break;
        }
        off += (size_t)w;
    }
}

static void send_http_text(int cfd, int status, const char *reason, const char *msg) {
    const size_t bodyLen = msg ? strlen(msg) : 0u;
    char hdr[256];
    int hn = snprintf(hdr, sizeof(hdr),
                      "HTTP/1.1 %d %s\r\n"
                      "Content-Type: text/plain; charset=utf-8\r\n"
                      "Content-Length: %zu\r\n"
                      "Connection: close\r\n\r\n",
                      status, reason, bodyLen);
    if (hn > 0) {
        send_http_all(cfd, hdr, (size_t)hn < sizeof(hdr) ? (size_t)hn : (sizeof(hdr) - 1u));
    }
    if (bodyLen > 0u) {
        send_http_all(cfd, msg, bodyLen);
    }
}

static void send_http_json_err(int cfd, int status, const char *reason, const char *msg) {
    const char *code = zizhan_ipa_http_err_code(status);
    NSDictionary *obj = @{
        @"ok": @NO,
        @"status": @(status),
        @"code": [NSString stringWithUTF8String:code],
        @"error": msg ? [NSString stringWithUTF8String:msg] : @"unknown"
    };
    NSData *jd = [NSJSONSerialization dataWithJSONObject:obj options:0 error:nil];
    const char *body = jd ? (const char *)jd.bytes : "{\"ok\":false,\"code\":\"ERR_INSTALL_FAILED\"}";
    const size_t bodyLen = jd ? jd.length : strlen(body);
    char hdr[256];
    int hn = snprintf(hdr, sizeof(hdr),
                      "HTTP/1.1 %d %s\r\n"
                      "Content-Type: application/json; charset=utf-8\r\n"
                      "Content-Length: %zu\r\n"
                      "Connection: close\r\n\r\n",
                      status, reason, bodyLen);
    if (hn > 0) {
        send_http_all(cfd, hdr, (size_t)hn < sizeof(hdr) ? (size_t)hn : (sizeof(hdr) - 1u));
    }
    if (bodyLen > 0u) {
        send_http_all(cfd, body, bodyLen);
    }
}

static uint64_t installer_free_disk_bytes(NSString *dirPath) {
    struct statvfs st;
    const char *p = dirPath.length ? [dirPath fileSystemRepresentation] : "/private/var/mobile/Documents";
    if (statvfs(p, &st) != 0) {
        if (statvfs("/private/var/mobile", &st) != 0) {
            return UINT64_MAX;
        }
    }
    return (uint64_t)st.f_bavail * (uint64_t)st.f_frsize;
}

/* --- LAN HTTP Streaming IPA Upload Server v2 (port 8088, up to 12 GiB) --- */
static pthread_mutex_t gActiveJobLock = PTHREAD_MUTEX_INITIALIZER;
static char gActiveJobName[160];

static void set_active_job_name(const char *name) {
    pthread_mutex_lock(&gActiveJobLock);
    if (name && name[0] != '\0') {
        snprintf(gActiveJobName, sizeof(gActiveJobName), "%s", name);
    } else {
        gActiveJobName[0] = '\0';
    }
    pthread_mutex_unlock(&gActiveJobLock);
}

static NSString *copy_active_job_name(void) {
    char buf[160];
    pthread_mutex_lock(&gActiveJobLock);
    memcpy(buf, gActiveJobName, sizeof(buf));
    pthread_mutex_unlock(&gActiveJobLock);
    buf[sizeof(buf) - 1u] = '\0';
    return [NSString stringWithUTF8String:buf] ?: @"";
}

static void cleanup_stale_upload_parts(void) {
    NSString *dir = @"/private/var/mobile/Documents/IPAs";
    NSFileManager *fm = [NSFileManager defaultManager];
    for (NSString *name in [fm contentsOfDirectoryAtPath:dir error:nil]) {
        if ([name hasPrefix:@"."] && [name containsString:@".part."]) {
            NSString *p = [dir stringByAppendingPathComponent:name];
            struct stat st;
            if (lstat([p fileSystemRepresentation], &st) == 0 && S_ISREG(st.st_mode)) {
                (void)unlink([p fileSystemRepresentation]);
            }
        }
    }
}

static void handle_http_client(int cfd) {
    int flags = fcntl(cfd, F_GETFD);
    if (flags >= 0) {
        (void)fcntl(cfd, F_SETFD, flags | FD_CLOEXEC);
    }
#ifdef SO_NOSIGPIPE
    int one = 1;
    (void)setsockopt(cfd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof(one));
#endif
    /* Use a short 3s initial header timeout (5s wall-clock cap) so browser preconnect
     * sockets cannot stall the single-threaded accept loop for 30s. */
    struct timeval tvHdr = { .tv_sec = 3, .tv_usec = 0 };
    struct timeval tvSnd = { .tv_sec = 30, .tv_usec = 0 };
    (void)setsockopt(cfd, SOL_SOCKET, SO_RCVTIMEO, &tvHdr, sizeof(tvHdr));
    (void)setsockopt(cfd, SOL_SOCKET, SO_SNDTIMEO, &tvSnd, sizeof(tvSnd));

    struct timespec ts0 = {0, 0};
    (void)clock_gettime(CLOCK_MONOTONIC, &ts0);
    const uint64_t hdrDeadlineMs = (uint64_t)ts0.tv_sec * 1000ull + (uint64_t)(ts0.tv_nsec / 1000000L) + 5000ull;

    char hdr[4096];
    size_t used = 0u;
    char *hdrEnd = NULL;
    while (used + 1u < sizeof(hdr)) {
        struct timespec tsNow = {0, 0};
        (void)clock_gettime(CLOCK_MONOTONIC, &tsNow);
        const uint64_t nowMs = (uint64_t)tsNow.tv_sec * 1000ull + (uint64_t)(tsNow.tv_nsec / 1000000L);
        if (nowMs >= hdrDeadlineMs) {
            break;
        }
        ssize_t n = recv(cfd, hdr + used, sizeof(hdr) - 1u - used, 0);
        if (n < 0 && errno == EINTR) {
            continue;
        }
        if (n <= 0) {
            break;
        }
        used += (size_t)n;
        hdr[used] = '\0';
        /* Scan raw bytes so embedded NUL cannot hide header termination */
        for (size_t i = 0u; i + 4u <= used; ++i) {
            if (hdr[i] == '\r' && hdr[i + 1u] == '\n' && hdr[i + 2u] == '\r' && hdr[i + 3u] == '\n') {
                hdrEnd = hdr + i;
                break;
            }
        }
        if (hdrEnd) {
            break;
        }
    }
    if (used == 0u) {
        close(cfd);
        return;
    }
    if (!hdrEnd) {
        if (used + 1u >= sizeof(hdr)) {
            send_http_json_err(cfd, 431, "Request Header Fields Too Large", "请求头过长（上限 4 KiB）");
        } else {
            send_http_json_err(cfd, 400, "Bad Request", "请求头格式无效或超时");
        }
        close(cfd);
        return;
    }
    if (memchr(hdr, '\0', (size_t)(hdrEnd - hdr)) != NULL) {
        send_http_json_err(cfd, 400, "Bad Request", "请求头包含非法空字节");
        close(cfd);
        return;
    }

    if (strncmp(hdr, "GET /status", 11) == 0 && (hdr[11] == ' ' || hdr[11] == '?')) {
        NSString *dir = @"/private/var/mobile/Documents/IPAs";
        NSArray<NSString *> *items = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:dir error:nil] ?: @[];
        NSMutableArray<NSString *> *ipas = [NSMutableArray array];
        NSMutableDictionary<NSString *, NSNumber *> *sizes = [NSMutableDictionary dictionary];
        NSFileManager *fm = [NSFileManager defaultManager];
        for (NSString *it in items) {
            NSString *low = it.lowercaseString;
            if (([low hasSuffix:@".ipa"] || [low hasSuffix:@".tipa"]) && ![it hasPrefix:@"."]) {
                [ipas addObject:it];
                NSDictionary *attrs = [fm attributesOfItemAtPath:[dir stringByAppendingPathComponent:it] error:nil];
                unsigned long long fsz = [attrs fileSize];
                sizes[it] = @(fsz);
            }
        }
        [ipas sortUsingSelector:@selector(localizedCaseInsensitiveCompare:)];
        BOOL busy = NO;
        if (pthread_mutex_trylock(&gHttpInstallLock) == 0) {
            pthread_mutex_unlock(&gHttpInstallLock);
        } else {
            busy = YES;
        }
        uint64_t freeBytes = installer_free_disk_bytes(dir);
        uint64_t safeFree = (freeBytes == UINT64_MAX) ? 0ull : freeBytes;
        NSDictionary *obj = @{
            @"ok": @YES,
            @"queued_ipas": ipas,
            @"queued_sizes": sizes,
            @"count": @(ipas.count),
            @"busy": @(busy),
            @"active_job": copy_active_job_name(),
            @"free_bytes": @(safeFree),
            @"free_mb": @(safeFree / (1024ull * 1024ull))
        };
        NSData *jd = [NSJSONSerialization dataWithJSONObject:obj options:0 error:nil];
        NSString *js = jd ? [[NSString alloc] initWithData:jd encoding:NSUTF8StringEncoding] : @"{\"ok\":true,\"queued_ipas\":[]}";
        send_http_text(cfd, 200, "OK", js.UTF8String);
        close(cfd);
        return;
    }

    if (strncmp(hdr, "GET ", 4) == 0) {
        const char *html =
            "HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nConnection: close\r\n\r\n"
            "<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>MIX Fold 2 · IPA 局域网安装器 v2</title>"
            "<style>body{font-family:-apple-system,sans-serif;background:#0f141e;color:#e8eef7;padding:28px;max-width:600px;margin:auto}"
            ".box{border:2px dashed #3b82f6;border-radius:16px;padding:32px;text-align:center;background:#161f30}"
            "button,input{margin-top:16px;font-size:16px;padding:10px 20px;border-radius:10px}"
            "progress{width:100%;height:18px;margin-top:16px;display:none}</style></head>"
            "<body><h2>Xiaomi MIX Fold 2 · 大体积脱壳 IPA 流式投递 (v2)</h2>"
            "<div class='box'><p>支持 >2 GB 至 12 GB 已脱壳 (cryptid=0) .ipa 流式直写手机 Data 分区：</p>"
            "<input id='f' type='file' accept='.ipa'><br><button onclick='up()'>流式上传至手机</button>"
            "<progress id='pg' max='100' value='0'></progress>"
            "<p id='st'></p></div>"
            "<script>function up(){const f=document.getElementById('f').files[0];if(!f)return;"
            "const pg=document.getElementById('pg'),st=document.getElementById('st');pg.style.display='block';pg.value=0;"
            "const t0=Date.now(),xhr=new XMLHttpRequest();"
            "xhr.open('PUT','/upload?name='+encodeURIComponent(f.name),true);"
            "xhr.upload.onprogress=function(e){if(e.lengthComputable){const pct=(e.loaded*100/e.total).toFixed(1);"
            "const mb=(e.loaded/1048576).toFixed(1),tot=(e.total/1048576).toFixed(1);"
            "const spd=(e.loaded/1048576/Math.max(0.1,(Date.now()-t0)/1000)).toFixed(1);"
            "pg.value=pct;st.textContent='上传中 '+pct+'% ('+mb+' / '+tot+' MB, '+spd+' MB/s)';}};"
            "xhr.onload=function(){st.textContent=xhr.responseText;};"
            "xhr.onerror=function(){st.textContent='网络上传中断';};"
            "xhr.send(f);}</script></body></html>";
        send_http_all(cfd, html, strlen(html));
        close(cfd);
        return;
    }

    if (strncmp(hdr, "PUT /upload", 11) == 0 &&
        (hdr[11] == ' ' || hdr[11] == '?')) {
        const long long kMaxUpload = (12LL << 30); /* 12 GiB streaming ceiling */
        int64_t contentLen = -1;
        int contentLenRc = 0;
        /* Temporarily NUL-terminate headers at hdrEnd+4 while preserving buffered body bytes */
        const char savedAfterHdr = hdrEnd[4];
        hdrEnd[4] = '\0';
        const char *cl = strcasestr(hdr, "\r\nContent-Length:");
        bool dupContentLen = false;
        if (cl) {
            if (strcasestr(cl + 17, "\r\nContent-Length:") != NULL) {
                dupContentLen = true;
            } else {
                contentLenRc = zizhan_ipa_parse_content_length(cl + 17, (int64_t)kMaxUpload, &contentLen);
            }
        }
        char fname[160];
        memcpy(fname, "uploaded.ipa", 13u);
        const char *reqEol = strstr(hdr, "\r\n");
        const char *qMark = (reqEol && hdr + 11 < reqEol && hdr[11] == '?') ? (hdr + 12) : NULL;
        if (qMark) {
            const char *reqSp = memchr(qMark, ' ', (size_t)(reqEol - qMark));
            const char *qEnd = reqSp ? reqSp : reqEol;
            const char *p = qMark;
            while (p < qEnd) {
                const char *amp = memchr(p, '&', (size_t)(qEnd - p));
                const char *segEnd = amp ? amp : qEnd;
                if ((size_t)(segEnd - p) >= 5u && memcmp(p, "name=", 5u) == 0) {
                    zizhan_ipa_sanitize_upload_name(p + 5, (size_t)(segEnd - (p + 5)), fname, sizeof(fname));
                    break;
                }
                if (!amp) {
                    break;
                }
                p = amp + 1;
            }
        }
        hdrEnd[4] = savedAfterHdr;

        if (dupContentLen) {
            send_http_json_err(cfd, 400, "Bad Request", "上传失败：检测到重复的 Content-Length 请求头");
            close(cfd);
            return;
        }
        if (contentLenRc < 0 || contentLen > kMaxUpload) {
            send_http_json_err(cfd, 413, "Payload Too Large", "上传失败：文件超过 12 GiB 上限");
            close(cfd);
            return;
        }
        if (contentLenRc == 0 || contentLen <= 0) {
            send_http_json_err(cfd, 411, "Length Required", "上传失败：缺少有效的 Content-Length");
            close(cfd);
            return;
        }
        if (!zizhan_ipa_upload_name_safe(fname)) {
            memcpy(fname, "uploaded.ipa", 13u);
        }
        struct timeval tvBody = { .tv_sec = 30, .tv_usec = 0 };
        (void)setsockopt(cfd, SOL_SOCKET, SO_RCVTIMEO, &tvBody, sizeof(tvBody));

        NSString *dir = @"/private/var/mobile/Documents/IPAs";
        [[NSFileManager defaultManager] createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil];
        uint64_t freeBytes = installer_free_disk_bytes(dir);
        if (!zizhan_ipa_disk_headroom_ok(freeBytes, (uint64_t)contentLen)) {
            send_http_json_err(cfd, 507, "Insufficient Storage", "上传失败：设备磁盘可用空间不足（需预留 >=256 MiB）");
            close(cfd);
            return;
        }
        NSString *safeName = [NSString stringWithUTF8String:fname];
        if (!safeName.length) {
            safeName = @"uploaded.ipa";
        }
        NSString *dst = [dir stringByAppendingPathComponent:safeName];
        NSString *part = [dir stringByAppendingPathComponent:
                          [NSString stringWithFormat:@".%@.part.%@", safeName, [[NSUUID UUID] UUIDString]]];
        int fd = open([part fileSystemRepresentation], O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0644);
        if (fd < 0) {
            send_http_json_err(cfd, 500, "Internal Server Error", "上传失败：无法创建临时文件（请检查磁盘空间）");
            close(cfd);
            return;
        }

        long long written = 0;
        bool ioOk = true;
        const size_t hdrBytes = (size_t)((hdrEnd + 4) - hdr);
        size_t bodyInHdr = used > hdrBytes ? (used - hdrBytes) : 0u;
        if ((long long)bodyInHdr > contentLen) {
            bodyInHdr = (size_t)contentLen;
        }
        if (bodyInHdr > 0u) {
            size_t off = 0u;
            while (off < bodyInHdr) {
                ssize_t w = write(fd, hdrEnd + 4 + off, bodyInHdr - off);
                if (w < 0 && errno == EINTR) {
                    continue;
                }
                if (w <= 0) {
                    ioOk = false;
                    break;
                }
                off += (size_t)w;
            }
            if (ioOk) {
                written += (long long)bodyInHdr;
            }
        }

        const size_t kChunk = 262144;
        char *buf = ioOk ? malloc(kChunk) : NULL;
        if (ioOk && !buf) {
            ioOk = false;
        }
        while (ioOk && written < contentLen) {
            const long long rem = contentLen - written;
            const size_t want = rem < (long long)kChunk ? (size_t)rem : kChunk;
            ssize_t r = recv(cfd, buf, want, 0);
            if (r < 0 && errno == EINTR) {
                continue;
            }
            if (r <= 0) {
                ioOk = false;
                break;
            }
            ssize_t woff = 0;
            while (woff < r) {
                ssize_t w = write(fd, buf + woff, (size_t)(r - woff));
                if (w < 0 && errno == EINTR) {
                    continue;
                }
                if (w <= 0) {
                    ioOk = false;
                    break;
                }
                woff += w;
            }
            if (ioOk) {
                written += r;
            }
        }
        free(buf);
        if (ioOk && written == contentLen && fsync(fd) == 0 && close(fd) == 0) {
            if (rename([part fileSystemRepresentation], [dst fileSystemRepresentation]) == 0) {
                char resp[320];
                snprintf(resp, sizeof(resp),
                         "上传完成 (%s, %.1f MB)！请在手机「IPA 安装器」点击对应条目一键安装。",
                         fname, written / 1048576.0);
                send_http_text(cfd, 200, "OK", resp);
                close(cfd);
                dispatch_async(dispatch_get_main_queue(), ^{
                    [gMainController reloadAll];
                });
                return;
            }
        } else {
            (void)close(fd);
        }
        (void)unlink([part fileSystemRepresentation]);
        send_http_json_err(cfd, 400, "Bad Request", "上传未完成或写入中断，已清理临时分片");
        close(cfd);
        return;
    }

    if (strncmp(hdr, "POST /install", 13) == 0 && (hdr[13] == ' ' || hdr[13] == '?')) {
        char fname[160];
        fname[0] = '\0';
        const char savedAfterHdr = hdrEnd[4];
        hdrEnd[4] = '\0';
        const char *reqEol = strstr(hdr, "\r\n");
        const char *qMark = (reqEol && hdr + 13 < reqEol && hdr[13] == '?') ? (hdr + 14) : NULL;
        if (qMark) {
            const char *reqSp = memchr(qMark, ' ', (size_t)(reqEol - qMark));
            const char *qEnd = reqSp ? reqSp : reqEol;
            const char *p = qMark;
            while (p < qEnd) {
                const char *amp = memchr(p, '&', (size_t)(qEnd - p));
                const char *segEnd = amp ? amp : qEnd;
                if ((size_t)(segEnd - p) >= 5u && memcmp(p, "name=", 5u) == 0) {
                    zizhan_ipa_sanitize_upload_name(p + 5, (size_t)(segEnd - (p + 5)), fname, sizeof(fname));
                    break;
                }
                if (!amp) {
                    break;
                }
                p = amp + 1;
            }
        }
        hdrEnd[4] = savedAfterHdr;

        NSString *safeName = (fname[0] != '\0' && zizhan_ipa_upload_name_safe(fname))
            ? [NSString stringWithUTF8String:fname] : nil;
        if (!safeName.length || !gMainController) {
            send_http_json_err(cfd, 400, "Bad Request", "缺少有效 name 参数或控制器未就绪");
            close(cfd);
            return;
        }
        NSString *dir = @"/private/var/mobile/Documents/IPAs";
        NSString *ipaPath = [dir stringByAppendingPathComponent:safeName];
        if (![[NSFileManager defaultManager] isReadableFileAtPath:ipaPath]) {
            send_http_json_err(cfd, 404, "Not Found", "待安装 IPA 不存在");
            close(cfd);
            return;
        }
        struct stat ipaSt;
        uint64_t ipaSize = (stat([ipaPath fileSystemRepresentation], &ipaSt) == 0 && ipaSt.st_size > 0)
            ? (uint64_t)ipaSt.st_size : 0ull;
        if (!zizhan_ipa_check_free_space(installer_free_disk_bytes(dir), ipaSize, NULL)) {
            send_http_json_err(cfd, 507, "Insufficient Storage", "安装取消：磁盘可用空间不足以解压安装");
            close(cfd);
            return;
        }
        if (pthread_mutex_trylock(&gHttpInstallLock) != 0) {
            send_http_json_err(cfd, 409, "Conflict", "安装器正忙：已有并发安装/卸载任务执行中");
            close(cfd);
            return;
        }
        set_active_job_name(fname);
        NSString *bid = nil;
        NSString *err = nil;
        BOOL ok = NO;
        @autoreleasepool {
            ok = [gMainController installIpaAtPath:ipaPath installedBundleOut:&bid errorMessage:&err];
        }
        set_active_job_name("");
        pthread_mutex_unlock(&gHttpInstallLock);
        dispatch_async(dispatch_get_main_queue(), ^{
            [gMainController reloadAll];
        });
        if (ok) {
            NSString *msg = [NSString stringWithFormat:@"INSTALLED:%@", bid ?: @"unknown"];
            send_http_text(cfd, 200, "OK", msg.UTF8String);
        } else {
            send_http_json_err(cfd, 500, "Internal Server Error", err ? err.UTF8String : "install failed");
        }
        close(cfd);
        if (ok && [bid isEqualToString:@"com.zizhan.installer"]) {
            /* DU-458: Exit cleanly after HTTP 200 so launchd/SpringBoard starts the newly
             * installed ZizhanInstaller binary on next open instead of keeping the old image
             * bound to :8088 inside the same boot. */
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(500 * NSEC_PER_MSEC)),
                           dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
                _exit(0);
            });
        }
        return;
    }

    if (strncmp(hdr, "POST /uninstall", 15) == 0 && (hdr[15] == ' ' || hdr[15] == '?')) {
        char bidBuf[160];
        bidBuf[0] = '\0';
        const char savedAfterHdr = hdrEnd[4];
        hdrEnd[4] = '\0';
        const char *reqEol = strstr(hdr, "\r\n");
        const char *qMark = (reqEol && hdr + 15 < reqEol && hdr[15] == '?') ? (hdr + 16) : NULL;
        if (qMark) {
            const char *reqSp = memchr(qMark, ' ', (size_t)(reqEol - qMark));
            const char *qEnd = reqSp ? reqSp : reqEol;
            const char *p = qMark;
            while (p < qEnd) {
                const char *amp = memchr(p, '&', (size_t)(qEnd - p));
                const char *segEnd = amp ? amp : qEnd;
                if ((size_t)(segEnd - p) >= 7u && memcmp(p, "bundle=", 7u) == 0) {
                    size_t blen = (size_t)(segEnd - (p + 7));
                    if (blen >= sizeof(bidBuf)) {
                        blen = sizeof(bidBuf) - 1u;
                    }
                    memcpy(bidBuf, p + 7, blen);
                    bidBuf[blen] = '\0';
                    break;
                }
                if (!amp) {
                    break;
                }
                p = amp + 1;
            }
        }
        hdrEnd[4] = savedAfterHdr;

        if (!zizhan_ipa_uninstall_bundle_allowed(bidBuf) || !gMainController) {
            send_http_json_err(cfd, 400, "Bad Request", "拒绝卸载无效或受保护的 Bundle ID");
            close(cfd);
            return;
        }
        NSString *bidStr = [NSString stringWithUTF8String:bidBuf];
        if (pthread_mutex_trylock(&gHttpInstallLock) != 0) {
            send_http_json_err(cfd, 409, "Conflict", "安装器正忙：已有并发安装/卸载任务执行中");
            close(cfd);
            return;
        }
        set_active_job_name(bidBuf);
        BOOL uninstOk = [gMainController uninstallBundleID:bidStr];
        set_active_job_name("");
        pthread_mutex_unlock(&gHttpInstallLock);
        if (uninstOk) {
            NSString *msg = [NSString stringWithFormat:@"UNINSTALLED:%@", bidStr];
            send_http_text(cfd, 200, "OK", msg.UTF8String);
        } else {
            send_http_json_err(cfd, 500, "Internal Server Error", "卸载失败：MobileInstallation/LaunchServices 未确认完成");
        }
        close(cfd);
        return;
    }

    send_http_json_err(cfd, 405, "Method Not Allowed", "Unsupported HTTP endpoint");
    close(cfd);
}

static void *http_server_thread(void *unused) {
    (void)unused;
    /* Re-bind loop: iOS runningboardd background suspension defuncts open listening sockets
     * (necp/so_defunct -> accept() fails with EBADF/EINVAL/ENOTCONN). Re-creating the socket
     * after foreground resume keeps :8088 reachable across app switches. */
    for (;;) {
        int sfd = socket(AF_INET, SOCK_STREAM, 0);
        if (sfd < 0) {
            usleep(500000);
            continue;
        }
        int flags = fcntl(sfd, F_GETFD);
        if (flags >= 0) {
            (void)fcntl(sfd, F_SETFD, flags | FD_CLOEXEC);
        }
        int yes = 1;
        setsockopt(sfd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));
        struct sockaddr_in addr = {0};
        addr.sin_family = AF_INET;
        addr.sin_port = htons(8088);
        addr.sin_addr.s_addr = htonl(INADDR_ANY);
        if (bind(sfd, (struct sockaddr *)&addr, sizeof(addr)) != 0 || listen(sfd, 8) != 0) {
            close(sfd);
            usleep(1000000);
            continue;
        }
        fprintf(stderr, "ZIZHAN_IPA_INSTALLER: v2 HTTP streaming upload server listening on 0.0.0.0:8088 (max=12GiB)\n");
        fflush(stderr);
        for (;;) {
            int cfd = accept(sfd, NULL, NULL);
            if (cfd >= 0) {
                @autoreleasepool {
                    handle_http_client(cfd);
                }
            } else {
                int err = errno;
                if (err == EINTR) {
                    continue;
                }
                close(sfd);
                usleep(500000);
                break;
            }
        }
    }
}

@implementation ZizhanInstallerController

- (void)viewDidLoad {
    [super viewDidLoad];
    gMainController = self;
    self.title = @"MIX Fold 2 · IPA 安装器 v2";
    self.ipas = [NSMutableArray array];
    self.installedApps = [NSMutableArray array];

    self.navigationItem.rightBarButtonItem = [[UIBarButtonItem alloc]
        initWithTitle:@"刷新" style:UIBarButtonItemStylePlain target:self action:@selector(reloadAll)];

    [[NSFileManager defaultManager] createDirectoryAtPath:@"/private/var/mobile/Documents/IPAs"
                              withIntermediateDirectories:YES attributes:nil error:nil];
    static dispatch_once_t sHttpOnce;
    dispatch_once(&sHttpOnce, ^{
        cleanup_stale_upload_parts();
        pthread_t th;
        if (pthread_create(&th, NULL, http_server_thread, NULL) == 0) {
            pthread_detach(th);
        }
    });

    [self reloadAll];
    double totGib = 0.0, freeGib = data_free_gib(&totGib);
    fprintf(stderr, "ZIZHAN_IPA_INSTALLER: UI_READY v2 ipas=%lu installed_user=%lu data_free_gib=%.2f data_total_gib=%.2f\n",
            (unsigned long)self.ipas.count, (unsigned long)self.installedApps.count, freeGib, totGib);
    fflush(stderr);

    if (installer_boot_option("zizhan_ipa_autotest=3")) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
            [self runBootstrapAllDesktopApps];
        });
    } else if (installer_boot_option("zizhan_ipa_autotest=2")) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
            [self runAutoTestWithTarget:@"/pong/ipas/ZizhanCompatSuite-16k.ipa"];
        });
    } else if (installer_boot_option("zizhan_ipa_autotest=1")) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
            [self runAutoTestWithTarget:@"/pong/ipas/ZizhanDemoApp-16k.ipa"];
        });
    }
}

- (void)reloadAll {
    [self.ipas removeAllObjects];
    NSFileManager *fm = [NSFileManager defaultManager];
    NSArray<NSString *> *dirs = @[
        @"/private/var/mobile/Documents/IPAs",
        @"/private/var/mobile/Documents",
        @"/pong/ipas"
    ];
    NSMutableSet<NSString *> *seen = [NSMutableSet set];
    for (NSString *dir in dirs) {
        NSArray<NSString *> *names = [fm contentsOfDirectoryAtPath:dir error:nil];
        for (NSString *n in names) {
            if ([n hasPrefix:@"."]) {
                continue;
            }
            NSString *low = [n lowercaseString];
            if (![low hasSuffix:@".ipa"] && ![low hasSuffix:@".tipa"]) {
                continue;
            }
            NSString *full = [[dir stringByAppendingPathComponent:n] stringByStandardizingPath];
            if ([seen containsObject:full]) continue;
            [seen addObject:full];
            NSDictionary *attr = [fm attributesOfItemAtPath:full error:nil];
            ZizhanIpaItem *item = [[ZizhanIpaItem alloc] init];
            item.path = full;
            item.fileName = n;
            item.fileBytes = [attr fileSize];
            [self.ipas addObject:item];
        }
    }

    [self.installedApps removeAllObjects];
    Class wsCls = objc_lookUpClass("LSApplicationWorkspace");
    id ws = wsCls ? ((id(*)(Class, SEL))objc_msgSend)(wsCls, sel_registerName("defaultWorkspace")) : nil;
    SEL sEnum = sel_registerName("enumerateApplicationsOfType:block:");
    if (ws && [ws respondsToSelector:sEnum]) {
        NSMutableSet<NSString *> *seenBids = [NSMutableSet set];
        for (NSUInteger t = 0; t <= 1; ++t) {
            ((void(*)(id, SEL, NSUInteger, void (^)(id)))objc_msgSend)(ws, sEnum, t, ^(id proxy) {
                SEL sType = sel_registerName("applicationType");
                SEL sBid  = sel_registerName("applicationIdentifier");
                SEL sName = sel_registerName("localizedName");
                SEL sUrl  = sel_registerName("bundleURL");
                SEL sData = sel_registerName("dataContainerURL");
                NSString *atype = [proxy respondsToSelector:sType] ? ((id(*)(id, SEL))objc_msgSend)(proxy, sType) : nil;
                NSString *bid   = [proxy respondsToSelector:sBid]  ? ((id(*)(id, SEL))objc_msgSend)(proxy, sBid)  : nil;
                NSString *lname = [proxy respondsToSelector:sName] ? ((id(*)(id, SEL))objc_msgSend)(proxy, sName) : bid;
                NSURL *burl     = [proxy respondsToSelector:sUrl]  ? ((id(*)(id, SEL))objc_msgSend)(proxy, sUrl)  : nil;
                NSURL *durl     = [proxy respondsToSelector:sData] ? ((id(*)(id, SEL))objc_msgSend)(proxy, sData) : nil;
                if ([atype isEqualToString:@"User"] && bid.length > 0 && ![seenBids containsObject:bid]) {
                    [seenBids addObject:bid];
                    [self.installedApps addObject:@{
                        @"bundleID": bid,
                        @"name": lname ?: bid,
                        @"bundlePath": burl.path ?: @"",
                        @"dataPath": durl.path ?: @""
                    }];
                }
            });
        }
    }
    if (!self.opBusy) {
        double totGib = 0.0, freeGib = data_free_gib(&totGib);
        self.statusMessage = [NSString stringWithFormat:@"网页投递: http://%@:8088 (<=12GB) | Data 可用 %.1f/%.1f GiB | %lu 个 IPA, 已装 %lu 个",
                              current_lan_ip(), freeGib, totGib, (unsigned long)self.ipas.count, (unsigned long)self.installedApps.count];
    }
    [self.tableView reloadData];
}

static BOOL launch_bundle_id(NSString *bid) {
    if (!bid.length) return NO;
    Class wsCls = objc_lookUpClass("LSApplicationWorkspace");
    id ws = wsCls ? ((id(*)(Class, SEL))objc_msgSend)(wsCls, sel_registerName("defaultWorkspace")) : nil;
    SEL sOpen = sel_registerName("openApplicationWithBundleID:");
    BOOL ok = (ws && [ws respondsToSelector:sOpen]) ? ((BOOL(*)(id, SEL, id))objc_msgSend)(ws, sOpen, bid) : NO;
    if (!ok) {
        (void)dlopen("/System/Library/PrivateFrameworks/FrontBoardServices.framework/FrontBoardServices", RTLD_LAZY);
        Class fbsCls = objc_lookUpClass("FBSSystemService");
        id fbs = fbsCls ? ((id(*)(Class, SEL))objc_msgSend)(fbsCls, sel_registerName("sharedService")) : nil;
        SEL sFbsOpen = sel_registerName("openApplication:options:withResult:");
        if (fbs && [fbs respondsToSelector:sFbsOpen]) {
            ((void(*)(id, SEL, id, id, void (^)(NSError *)))objc_msgSend)(fbs, sFbsOpen, bid, nil, ^(NSError *e) {
                fprintf(stderr, "ZIZHAN_IPA_INSTALLER: FBSSystemService open %s err=%s\n",
                        [bid UTF8String], e ? [[e localizedDescription] UTF8String] : "none");
                fflush(stderr);
            });
            ok = YES;
        }
    }
    return ok;
}

- (BOOL)uninstallBundleID:(NSString *)bid {
    if (!bid.length) {
        return NO;
    }
    pthread_mutex_lock(&gInstallerOpMutex);
    BOOL miDone = NO;
    BOOL lsDone = NO;
    (void)dlopen("/System/Library/PrivateFrameworks/InstalledContentLibrary.framework/InstalledContentLibrary", RTLD_LAZY);
    (void)dlopen("/System/Library/PrivateFrameworks/MobileInstallation.framework/MobileInstallation", RTLD_LAZY);
    Class miClientCls = objc_lookUpClass("MIInstallerClient");
    Class miIdentCls  = objc_lookUpClass("MIAppIdentity");
    SEL sMakeClient = sel_registerName("installerWithProgressBlock:");
    SEL sInitBid    = sel_registerName("initWithBundleID:");
    SEL sUninstId   = sel_registerName("uninstallIdentity:withOptions:completion:");
    if (miClientCls && miIdentCls && [miClientCls respondsToSelector:sMakeClient]) {
        id client = ((id(*)(Class, SEL, id))objc_msgSend)(miClientCls, sMakeClient, nil);
        id ident = [miIdentCls instancesRespondToSelector:sInitBid]
                   ? ((id(*)(id, SEL, id))objc_msgSend)([miIdentCls alloc], sInitBid, bid) : nil;
        if (client && ident && [client respondsToSelector:sUninstId]) {
            dispatch_semaphore_t sem = dispatch_semaphore_create(0);
            NSObject *resLock = [[NSObject alloc] init];
            __block BOOL uok = NO;
            ((void(*)(id, SEL, id, id, void (^)(NSError *)))objc_msgSend)(
                client, sUninstId, ident, @{}, ^(NSError *err) {
                    @synchronized(resLock) {
                        uok = (err == nil);
                    }
                    dispatch_semaphore_signal(sem);
                });
            if (dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, 10 * NSEC_PER_SEC)) == 0) {
                @synchronized(resLock) {
                    miDone = uok;
                }
            }
        }
    }
    Class wsCls = objc_lookUpClass("LSApplicationWorkspace");
    id ws = wsCls ? ((id(*)(Class, SEL))objc_msgSend)(wsCls, sel_registerName("defaultWorkspace")) : nil;
    if (!miDone && ws) {
        SEL sUninst = sel_registerName("uninstallApplication:withOptions:");
        if ([ws respondsToSelector:sUninst]) {
            lsDone = ((BOOL(*)(id, SEL, id, id))objc_msgSend)(ws, sUninst, bid, nil);
        }
    }
    if (zizhan_ipa_uninstall_needs_ls_rebuild(miDone ? 1 : 0, ws != nil ? 1 : 0)) {
        SEL sRebuild = sel_registerName("_LSPrivateRebuildApplicationDatabasesForSystemApps:internal:user:");
        if ([ws respondsToSelector:sRebuild]) {
            ((BOOL(*)(id, SEL, BOOL, BOOL, BOOL))objc_msgSend)(ws, sRebuild, NO, NO, YES);
        }
    }
    pthread_mutex_unlock(&gInstallerOpMutex);
    dispatch_async(dispatch_get_main_queue(), ^{
        [self reloadAll];
    });
    return miDone || lsDone;
}

- (BOOL)installIpaAtPath:(NSString *)ipaPath installedBundleOut:(NSString **)bundleOut errorMessage:(NSString **)errOut {
    pthread_mutex_lock(&gInstallerOpMutex);
    NSFileManager *fm = [NSFileManager defaultManager];

    /* UAT-58: Pre-extract archive stat, ZIP/ZIP64 EOCD validation, and 2.5x+128MiB disk-space
     * preflight BEFORE creating any staging directory so failures leave zero dirty leftovers. */
    struct stat ipaSt;
    if (!ipaPath.length || lstat([ipaPath fileSystemRepresentation], &ipaSt) != 0 ||
        !S_ISREG(ipaSt.st_mode) || ipaSt.st_size < 22) {
        pthread_mutex_unlock(&gInstallerOpMutex);
        if (errOut) {
            *errOut = @"IPA 文件缺失、非常规文件或体积异常";
        }
        return NO;
    }
    const uint64_t ipaBytes = (uint64_t)ipaSt.st_size;
    const uint64_t freeBytes = installer_free_disk_bytes(@"/private/var/tmp");
    uint64_t reqBytes = 0ull;
    if (freeBytes != UINT64_MAX && zizhan_ipa_check_free_space(freeBytes, ipaBytes, &reqBytes) == 0) {
        pthread_mutex_unlock(&gInstallerOpMutex);
        if (errOut) {
            *errOut = [NSString stringWithFormat:@"磁盘剩余空间不足（可用 %llu MiB，需要至少 %llu MiB）",
                       (unsigned long long)(freeBytes / (1024ull * 1024ull)),
                       (unsigned long long)(reqBytes / (1024ull * 1024ull))];
        }
        return NO;
    }
    {
        const size_t tailWant = (ipaBytes > 65557ull) ? 65557u : (size_t)ipaBytes;
        uint8_t *tailBuf = (uint8_t *)malloc(tailWant);
        int zfd = open([ipaPath fileSystemRepresentation], O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
        int eocdOk = 0;
        if (tailBuf != NULL && zfd >= 0) {
            size_t got = 0u;
            const uint64_t startOff = ipaBytes - (uint64_t)tailWant;
            while (got < tailWant) {
                ssize_t r = pread(zfd, tailBuf + got, tailWant - got, (off_t)(startOff + (uint64_t)got));
                if (r < 0 && errno == EINTR) {
                    continue;
                }
                if (r <= 0) {
                    break;
                }
                got += (size_t)r;
            }
            if (got == tailWant) {
                eocdOk = zizhan_ipa_validate_zip_eocd(tailBuf, tailWant, ipaBytes);
            }
        }
        if (zfd >= 0) {
            close(zfd);
        }
        free(tailBuf);
        if (eocdOk == 0) {
            pthread_mutex_unlock(&gInstallerOpMutex);
            if (errOut) {
                *errOut = @"IPA 归档尾部 EOCD/ZIP64 结构损坏或被截断，已拒绝解压";
            }
            return NO;
        }
    }

    NSString *stageRoot = [@"/private/var/tmp" stringByAppendingPathComponent:
                           [NSString stringWithFormat:@"zizhan-ipa-%@", [[NSUUID UUID] UUIDString]]];
    if (![fm createDirectoryAtPath:stageRoot withIntermediateDirectories:NO
                        attributes:@{NSFilePosixPermissions: @(0755)} error:nil]) {
        pthread_mutex_unlock(&gInstallerOpMutex);
        if (errOut) {
            *errOut = @"无法在 /private/var/tmp 创建独立安装暂存目录";
        }
        return NO;
    }
    (void)chmod([stageRoot fileSystemRepresentation], 0755);

    NSString *errMsg = nil;
    if (!extract_zip_to_dir(ipaPath, stageRoot, &errMsg)) {
        [fm removeItemAtPath:stageRoot error:nil];
        pthread_mutex_unlock(&gInstallerOpMutex);
        if (errOut) {
            *errOut = errMsg;
        }
        return NO;
    }

    NSString *payloadDir = [stageRoot stringByAppendingPathComponent:@"Payload"];
    (void)chmod([payloadDir fileSystemRepresentation], 0755);
    NSString *appDir = nil;
    for (NSString *searchDir in @[payloadDir, stageRoot]) {
        for (NSString *e in [fm contentsOfDirectoryAtPath:searchDir error:nil]) {
            if ([e hasSuffix:@".app"]) {
                NSString *cand = [searchDir stringByAppendingPathComponent:e];
                struct stat appSt;
                if (lstat([cand fileSystemRepresentation], &appSt) == 0 && S_ISDIR(appSt.st_mode)) {
                    appDir = cand;
                    (void)chmod([searchDir fileSystemRepresentation], 0755);
                    break;
                }
            }
        }
        if (appDir) {
            break;
        }
    }
    if (!appDir) {
        [fm removeItemAtPath:stageRoot error:nil];
        pthread_mutex_unlock(&gInstallerOpMutex);
        if (errOut) {
            *errOut = @"IPA 内未找到 Payload/*.app 目录";
        }
        return NO;
    }
    (void)chmod([appDir fileSystemRepresentation], 0755);
    /* UAT-58: Remove any incompatible WatchOS companion stub directory inside staged .app. */
    {
        NSString *watchDir = [appDir stringByAppendingPathComponent:@"Watch"];
        struct stat wSt;
        if (lstat([watchDir fileSystemRepresentation], &wSt) == 0) {
            (void)[fm removeItemAtPath:watchDir error:nil];
        }
    }

    NSDictionary *info = [NSDictionary dictionaryWithContentsOfFile:[appDir stringByAppendingPathComponent:@"Info.plist"]];
    NSString *bundleID = [info[@"CFBundleIdentifier"] isKindOfClass:[NSString class]] ? info[@"CFBundleIdentifier"] : nil;
    NSString *execName = [info[@"CFBundleExecutable"] isKindOfClass:[NSString class]] ? info[@"CFBundleExecutable"] : nil;
    if (!bundleID.length || !execName.length ||
        [execName containsString:@"/"] || [execName containsString:@"\\"] || [execName isEqualToString:@".."]) {
        [fm removeItemAtPath:stageRoot error:nil];
        pthread_mutex_unlock(&gInstallerOpMutex);
        if (errOut) {
            *errOut = @"Info.plist 缺少合法的 CFBundleIdentifier 或 CFBundleExecutable";
        }
        return NO;
    }

    NSString *execPath = [appDir stringByAppendingPathComponent:execName];
    ZizhanMachoReport rep;
    memset(&rep, 0, sizeof(rep));
    int mrc = inspect_or_sign_macho_file(execPath, bundleID, YES, &rep, &errMsg);
    if (mrc != ZIZHAN_IPA_OK) {
        fprintf(stderr, "ZIZHAN_IPA_INSTALLER: REJECT ipa=%s bundle=%s rc=%d cryptid=%u reason=%s\n",
                [ipaPath UTF8String], [bundleID UTF8String], mrc, rep.cryptid,
                errMsg ? [errMsg UTF8String] : "invalid");
        fflush(stderr);
        [fm removeItemAtPath:stageRoot error:nil];
        pthread_mutex_unlock(&gInstallerOpMutex);
        if (errOut) {
            *errOut = errMsg;
        }
        return NO;
    }

    if (!sign_nested_bundles_in_app(appDir, bundleID, &errMsg)) {
        fprintf(stderr, "ZIZHAN_IPA_INSTALLER: REJECT_NESTED ipa=%s bundle=%s reason=%s\n",
                [ipaPath UTF8String], [bundleID UTF8String],
                errMsg ? [errMsg UTF8String] : "nested_bundle_invalid");
        fflush(stderr);
        [fm removeItemAtPath:stageRoot error:nil];
        pthread_mutex_unlock(&gInstallerOpMutex);
        if (errOut) {
            *errOut = errMsg;
        }
        return NO;
    }

    Class wsCls = objc_lookUpClass("LSApplicationWorkspace");
    id ws = wsCls ? ((id(*)(Class, SEL))objc_msgSend)(wsCls, sel_registerName("defaultWorkspace")) : nil;
    /* DU-60: Detect existing installation & snapshot Data container (APFS clone) before
     * overwrite install so Documents/Library survive even if installd allocates a fresh UUID. */
    BOOL alreadyInstalled = NO;
    NSString *oldDataPath = nil;
    NSString *upgradeBakDir = nil;
    Class proxyCls = objc_lookUpClass("LSApplicationProxy");
    SEL sProxyForId = sel_registerName("applicationProxyForIdentifier:");
    SEL sIsInst = sel_registerName("isInstalled");
    SEL sDataUrl = sel_registerName("dataContainerURL");
    if (proxyCls && [proxyCls respondsToSelector:sProxyForId]) {
        id proxy = ((id(*)(Class, SEL, id))objc_msgSend)(proxyCls, sProxyForId, bundleID);
        if (proxy && [proxy respondsToSelector:sIsInst] &&
            ((BOOL(*)(id, SEL))objc_msgSend)(proxy, sIsInst)) {
            alreadyInstalled = YES;
            if ([proxy respondsToSelector:sDataUrl]) {
                NSURL *durl = ((id(*)(id, SEL))objc_msgSend)(proxy, sDataUrl);
                if ([durl isKindOfClass:[NSURL class]] && durl.path.length) {
                    oldDataPath = durl.path;
                }
            }
        }
    }
    if (alreadyInstalled && oldDataPath.length) {
        NSString *oldDocs = [oldDataPath stringByAppendingPathComponent:@"Documents"];
        NSString *oldLib = [oldDataPath stringByAppendingPathComponent:@"Library"];
        BOOL isDir = NO;
        if ([fm fileExistsAtPath:oldDocs isDirectory:&isDir] && isDir) {
            upgradeBakDir = [NSString stringWithFormat:@"/private/var/mobile/Documents/IPAs/.upgrade-bak-%@",
                             [[NSUUID UUID] UUIDString]];
            if ([fm createDirectoryAtPath:upgradeBakDir withIntermediateDirectories:YES attributes:nil error:nil]) {
                (void)[fm copyItemAtPath:oldDocs
                                  toPath:[upgradeBakDir stringByAppendingPathComponent:@"Documents"]
                                   error:nil];
                if ([fm fileExistsAtPath:oldLib isDirectory:&isDir] && isDir) {
                    (void)[fm copyItemAtPath:oldLib
                                      toPath:[upgradeBakDir stringByAppendingPathComponent:@"Library"]
                                       error:nil];
                }
            } else {
                upgradeBakDir = nil;
            }
        }
    }
    NSURL *appURL = [NSURL fileURLWithPath:appDir isDirectory:YES];
    NSError *instErr = nil;
    NSDictionary *resInfo = nil;
    BOOL ok = NO;
    BOOL usedMiClient = NO;
    const uint32_t lsInstallType = zizhan_ipa_ls_install_type(alreadyInstalled ? 1 : 0);

    (void)dlopen("/System/Library/PrivateFrameworks/InstalledContentLibrary.framework/InstalledContentLibrary", RTLD_LAZY);
    (void)dlopen("/System/Library/PrivateFrameworks/MobileInstallation.framework/MobileInstallation", RTLD_LAZY);
    Class miClientCls = objc_lookUpClass("MIInstallerClient");
    Class miIdentCls  = objc_lookUpClass("MIAppIdentity");
    Class miOptsCls   = objc_lookUpClass("MIInstallOptions");
    SEL sMakeClient = sel_registerName("installerWithProgressBlock:");
    SEL sInitBid    = sel_registerName("initWithBundleID:");
    SEL sSecCode    = sel_registerName("supportsSecureCoding");
    SEL sInstUrl    = sel_registerName("installURL:identity:targetingDomain:withOptions:returningResultInfo:completion:");
    if (miClientCls && miIdentCls && miOptsCls &&
        [miClientCls respondsToSelector:sMakeClient] &&
        [miIdentCls respondsToSelector:sSecCode]) {
        id client = ((id(*)(Class, SEL, id))objc_msgSend)(miClientCls, sMakeClient, nil);
        id ident = [miIdentCls instancesRespondToSelector:sInitBid]
                   ? ((id(*)(id, SEL, id))objc_msgSend)([miIdentCls alloc], sInitBid, bundleID) : nil;
        id miOpts = [[miOptsCls alloc] init];
        SEL sTgt = sel_registerName("setInstallTargetType:");
        SEL sLs  = sel_registerName("setLsInstallType:");
        SEL sBid = sel_registerName("setBundleIdentifier:");
        SEL sUsr = sel_registerName("setUserInitiated:");
        SEL sLoc = sel_registerName("setAllowLocalProvisioned:");
        SEL sCln = sel_registerName("setPerformAPFSClone:");
        if ([miOpts respondsToSelector:sTgt]) { ((void(*)(id, SEL, NSUInteger))objc_msgSend)(miOpts, sTgt, 1u); }
        if ([miOpts respondsToSelector:sLs])  { ((void(*)(id, SEL, NSUInteger))objc_msgSend)(miOpts, sLs, (NSUInteger)lsInstallType); }
        if ([miOpts respondsToSelector:sBid]) { ((void(*)(id, SEL, id))objc_msgSend)(miOpts, sBid, bundleID); }
        if ([miOpts respondsToSelector:sUsr]) { ((void(*)(id, SEL, BOOL))objc_msgSend)(miOpts, sUsr, YES); }
        if ([miOpts respondsToSelector:sLoc]) { ((void(*)(id, SEL, BOOL))objc_msgSend)(miOpts, sLoc, YES); }
        if ([miOpts respondsToSelector:sCln]) { ((void(*)(id, SEL, BOOL))objc_msgSend)(miOpts, sCln, NO); }
        if (client && ident && [client respondsToSelector:sInstUrl]) {
            NSObject *resLock = [[NSObject alloc] init];
            __block BOOL miOk = NO;
            __block NSError *miErr = nil;
            __block id miRecs = nil;
            dispatch_semaphore_t sem = dispatch_semaphore_create(0);
            void (^comp)(BOOL, id, id, NSError *) = ^(BOOL success, id recs, id rinfo, NSError *err) {
                (void)rinfo;
                @synchronized(resLock) {
                    miOk = success;
                    miRecs = recs;
                    miErr = err;
                }
                dispatch_semaphore_signal(sem);
            };
            ((void(*)(id, SEL, id, id, NSUInteger, id, BOOL, id))objc_msgSend)(
                client, sInstUrl, appURL, ident, 2u, miOpts, NO, comp);
            if (dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, 45 * NSEC_PER_SEC)) == 0) {
                @synchronized(resLock) {
                    ok = miOk;
                    if (miOk) {
                        usedMiClient = YES;
                    }
                    instErr = miErr;
                    if ([miRecs isKindOfClass:[NSDictionary class]]) {
                        resInfo = miRecs;
                    }
                }
            } else {
                instErr = [NSError errorWithDomain:@"ZizhanInstaller"
                                              code:ETIMEDOUT
                                          userInfo:@{NSLocalizedDescriptionKey: @"MIInstallerClient timed out (45s)"}];
            }
            fprintf(stderr, "ZIZHAN_IPA_INSTALLER: MIInstallerClient bundle=%s ok=%d err=%s\n",
                    [bundleID UTF8String], (int)ok, instErr ? [[instErr localizedDescription] UTF8String] : "none");
            fflush(stderr);
        }
    }

    if (!ok && ws) {
        NSDictionary *opts = @{
            @"CFBundleIdentifier": bundleID,
            @"PackageType": @"Customer",
            @"AllowInstallLocalProvisioned": @YES
        };
        SEL sInst = sel_registerName("installApplication:withOptions:error:");
        if ([ws respondsToSelector:sInst]) {
            instErr = nil;
            ok = ((BOOL(*)(id, SEL, id, id, NSError **))objc_msgSend)(ws, sInst, appURL, opts, &instErr);
        }
    }

    if (ok && ws) {
        if (resInfo) {
            NSArray *arr = resInfo[@"InstalledAppInfoArray"];
            NSDictionary *first = ([arr isKindOfClass:[NSArray class]] && arr.count > 0) ? arr[0] : nil;
            NSURL *burl = [first isKindOfClass:[NSDictionary class]] ? first[@"BundleURL"] : nil;
            NSString *bpath = [first isKindOfClass:[NSDictionary class]] ? first[@"Path"] : nil;
            if (!burl && [bpath isKindOfClass:[NSString class]]) burl = [NSURL fileURLWithPath:bpath isDirectory:YES];
            SEL sRegApp = sel_registerName("registerApplication:");
            if (burl && [ws respondsToSelector:sRegApp]) {
                BOOL rok = ((BOOL(*)(id, SEL, id))objc_msgSend)(ws, sRegApp, burl);
                fprintf(stderr, "ZIZHAN_IPA_INSTALLER: LS registerApplication %s ok=%d\n", [[burl path] UTF8String], (int)rok);
            }
        }
        /* MIInstallerClient already registers the bundle with lsd & SpringBoard; only rebuild user DB on legacy fallback. */
        if (!usedMiClient) {
            SEL sRebuild = sel_registerName("_LSPrivateRebuildApplicationDatabasesForSystemApps:internal:user:");
            if ([ws respondsToSelector:sRebuild]) {
                BOOL rb = ((BOOL(*)(id, SEL, BOOL, BOOL, BOOL))objc_msgSend)(ws, sRebuild, NO, NO, YES);
                fprintf(stderr, "ZIZHAN_IPA_INSTALLER: LS rebuild user database ok=%d\n", (int)rb);
            }
        }
        fflush(stderr);
    }

    if (upgradeBakDir.length) {
        if (ok && proxyCls && [proxyCls respondsToSelector:sProxyForId]) {
            NSString *newDataPath = nil;
            id proxy2 = ((id(*)(Class, SEL, id))objc_msgSend)(proxyCls, sProxyForId, bundleID);
            if (proxy2 && [proxy2 respondsToSelector:sDataUrl]) {
                NSURL *durl2 = ((id(*)(id, SEL))objc_msgSend)(proxy2, sDataUrl);
                if ([durl2 isKindOfClass:[NSURL class]] && durl2.path.length) {
                    newDataPath = durl2.path;
                }
            }
            BOOL restored = NO;
            if (newDataPath.length) {
                NSString *bakDocs = [upgradeBakDir stringByAppendingPathComponent:@"Documents"];
                NSString *dstDocs = [newDataPath stringByAppendingPathComponent:@"Documents"];
                NSArray *bakItems = [fm contentsOfDirectoryAtPath:bakDocs error:nil];
                NSArray *dstItems = [fm contentsOfDirectoryAtPath:dstDocs error:nil];
                const int needByPath = zizhan_ipa_needs_data_restore(oldDataPath.UTF8String, newDataPath.UTF8String);
                const BOOL needByEmpty = (bakItems.count > 0 && dstItems.count == 0);
                if (needByPath || needByEmpty) {
                    [fm createDirectoryAtPath:dstDocs withIntermediateDirectories:YES attributes:nil error:nil];
                    for (NSString *entry in bakItems) {
                        NSString *srcItem = [bakDocs stringByAppendingPathComponent:entry];
                        NSString *dstItem = [dstDocs stringByAppendingPathComponent:entry];
                        if (![fm fileExistsAtPath:dstItem]) {
                            (void)[fm copyItemAtPath:srcItem toPath:dstItem error:nil];
                        }
                    }
                    NSString *bakPrefs = [[upgradeBakDir stringByAppendingPathComponent:@"Library"] stringByAppendingPathComponent:@"Preferences"];
                    NSString *dstPrefs = [[newDataPath stringByAppendingPathComponent:@"Library"] stringByAppendingPathComponent:@"Preferences"];
                    NSArray *prefItems = [fm contentsOfDirectoryAtPath:bakPrefs error:nil];
                    if (prefItems.count > 0) {
                        [fm createDirectoryAtPath:dstPrefs withIntermediateDirectories:YES attributes:nil error:nil];
                        for (NSString *entry in prefItems) {
                            NSString *srcItem = [bakPrefs stringByAppendingPathComponent:entry];
                            NSString *dstItem = [dstPrefs stringByAppendingPathComponent:entry];
                            if (![fm fileExistsAtPath:dstItem]) {
                                (void)[fm copyItemAtPath:srcItem toPath:dstItem error:nil];
                            }
                        }
                    }
                    restored = YES;
                }
            }
            fprintf(stderr, "ZIZHAN_IPA_INSTALLER: UPGRADE_DATA bundle=%s ls_type=%u old=%s new=%s restored=%d\n",
                    [bundleID UTF8String], lsInstallType,
                    oldDataPath ? [oldDataPath UTF8String] : "none",
                    newDataPath ? [newDataPath UTF8String] : "none",
                    (int)restored);
            fflush(stderr);
        }
        [fm removeItemAtPath:upgradeBakDir error:nil];
    }

    fprintf(stderr, "ZIZHAN_IPA_INSTALLER: INSTALL ipa=%s bundle=%s page_bytes=%u ok=%d err=%s\n",
            [ipaPath UTF8String], [bundleID UTF8String], rep.cd_page_bytes, (int)ok,
            instErr ? [[instErr localizedDescription] UTF8String] : "none");
    fflush(stderr);
    [fm removeItemAtPath:stageRoot error:nil];
    pthread_mutex_unlock(&gInstallerOpMutex);

    if (ok && bundleOut) {
        *bundleOut = bundleID;
    }
    if (!ok && errOut) {
        *errOut = instErr ? [instErr localizedDescription] : @"MobileInstallation 安装返回失败";
    }
    return ok;
}

static pid_t find_process_pid_by_name(const char *proc_name) {
    int (*p_listpids)(void *, int) = (int (*)(void *, int))dlsym(RTLD_DEFAULT, "proc_listallpids");
    int (*p_procname)(int, void *, uint32_t) = (int (*)(int, void *, uint32_t))dlsym(RTLD_DEFAULT, "proc_name");
    if (!p_listpids || !p_procname) return -1;
    pid_t pids[2048];
    int bytes = p_listpids(pids, (int)sizeof(pids));
    if (bytes <= 0) return -1;
    int count = bytes / (int)sizeof(pid_t);
    if (count > 2048) count = 2048;
    for (int i = 0; i < count; ++i) {
        if (pids[i] <= 1) continue;
        char name[64] = {0};
        if (p_procname(pids[i], name, sizeof(name)) > 0 && strcmp(name, proc_name) == 0) {
            return pids[i];
        }
    }
    return -1;
}

static void fsync_file_and_parent_dir(NSString *path) {
    if (!path || path.length == 0) {
        return;
    }
    int ffd = open([path fileSystemRepresentation], O_RDONLY | O_CLOEXEC);
    if (ffd >= 0) {
        (void)fsync(ffd);
        close(ffd);
    }
    NSString *dir = [path stringByDeletingLastPathComponent];
    if (dir && dir.length > 0) {
        int dfd = open([dir fileSystemRepresentation], O_RDONLY | O_DIRECTORY | O_CLOEXEC);
        if (dfd >= 0) {
            (void)fsync(dfd);
            close(dfd);
        }
    }
}

static BOOL rewrite_springboard_icon_state_paths(
    NSArray<NSString *> *plistPaths,
    NSArray<NSString *> *targets,
    BOOL applyMobileOwner)
{
    NSFileManager *fm = [NSFileManager defaultManager];
    BOOL updatedAny = NO;
    BOOL sawCandidate = NO;
    for (NSString *path in plistPaths) {
        if (![fm fileExistsAtPath:path]) {
            continue;
        }
        sawCandidate = YES;
        NSDictionary *orig = [NSDictionary dictionaryWithContentsOfFile:path];
        if (![orig isKindOfClass:[NSDictionary class]]) {
            continue;
        }
        NSMutableDictionary *root = [orig mutableCopy];
        NSArray *lists = root[@"iconLists"];
        if (![lists isKindOfClass:[NSArray class]] || lists.count == 0) {
            continue;
        }

        NSMutableArray *newLists = [NSMutableArray arrayWithCapacity:lists.count];
        for (id pg in lists) {
            if ([pg isKindOfClass:[NSArray class]]) {
                NSMutableArray *mpg = [pg mutableCopy];
                [mpg removeObjectsInArray:targets];
                [newLists addObject:mpg];
            } else {
                [newLists addObject:pg];
            }
        }
        if (![newLists[0] isKindOfClass:[NSMutableArray class]]) {
            continue;
        }
        NSMutableArray *page0 = newLists[0];
        /* Insert right after widgets on Page 1 so all 3 icons appear immediately on unlock */
        NSUInteger insIdx = 0;
        while (insIdx < page0.count && [page0[insIdx] isKindOfClass:[NSDictionary class]]) {
            ++insIdx;
        }
        for (NSInteger i = (NSInteger)targets.count - 1; i >= 0; --i) {
            [page0 insertObject:targets[(NSUInteger)i] atIndex:insIdx];
        }
        /* Move any overflow string icons beyond Page 1 capacity (17 items incl. 5 widgets) onto Page 2 */
        if (newLists.count < 2 || ![newLists[1] isKindOfClass:[NSMutableArray class]]) {
            [newLists insertObject:[NSMutableArray array] atIndex:1];
        }
        NSMutableArray *page1 = newLists[1];
        while (page0.count > 17 && [page0.lastObject isKindOfClass:[NSString class]]) {
            id moved = page0.lastObject;
            [page0 removeLastObject];
            [page1 insertObject:moved atIndex:0];
        }
        root[@"iconLists"] = newLists;
        NSData *bplist = [NSPropertyListSerialization dataWithPropertyList:root
                                                                    format:NSPropertyListBinaryFormat_v1_0
                                                                   options:0
                                                                     error:nil];
        if (bplist && [bplist writeToFile:path atomically:YES]) {
            if (applyMobileOwner) {
                (void)chown([path fileSystemRepresentation], 501, 501);
            }
            (void)chmod([path fileSystemRepresentation], 0644);
            fsync_file_and_parent_dir(path);
            updatedAny = YES;
        }
    }
    if (!sawCandidate) {
        fprintf(stderr, "ZIZHAN_IPA_INSTALLER: PIN_PAGE1 SKIP IconState.plist not generated yet\n");
    }
    return updatedAny;
}

static void restart_springboard_gracefully(pid_t sbPid) {
    if (sbPid <= 1) {
        return;
    }
    const unsigned kMaxTermSteps = 20u; /* 20 * 100 ms = 2.0 s graceful SIGTERM window */
    for (unsigned step = 0u; step <= kMaxTermSteps; ++step) {
        int sig = zizhan_ipa_sb_restart_signal_for_step(step, kMaxTermSteps);
        if (sig == ZIZHAN_IPA_SB_RESTART_SIGTERM) {
            if (kill(sbPid, SIGTERM) != 0) {
                return;
            }
        } else if (sig == ZIZHAN_IPA_SB_RESTART_SIGKILL) {
            (void)kill(sbPid, SIGKILL);
            return;
        } else {
            if (kill(sbPid, 0) != 0) {
                return;
            }
        }
        usleep(100000);
    }
}

static void pin_zizhan_apps_to_springboard_page1(void) {
    NSArray<NSString *> *targets = @[@"com.zizhan.installer", @"com.zizhan.demoapp", @"com.zizhan.compatsuite"];
    NSArray<NSString *> *plistPaths = @[
        @"/private/var/mobile/Library/SpringBoard/IconState.plist",
        @"/private/var/mobile/Library/SpringBoard/DesiredIconState.plist"
    ];
    BOOL updatedAny = rewrite_springboard_icon_state_paths(plistPaths, targets, YES);
    fprintf(stderr, "ZIZHAN_IPA_INSTALLER: PIN_PAGE1 updated=%d\n", (int)updatedAny);
    fflush(stderr);
    if (updatedAny) {
        pid_t sbPid = find_process_pid_by_name("SpringBoard");
        fprintf(stderr, "ZIZHAN_IPA_INSTALLER: restarting SpringBoard pid=%d (graceful SIGTERM->SIGKILL) to reload Page 1 icons\n", (int)sbPid);
        fflush(stderr);
        restart_springboard_gracefully(sbPid);
    }
}

static long current_boot_epoch_sec(void) {
    struct timeval bt = {0, 0};
    size_t sz = sizeof(bt);
    if (sysctlbyname("kern.boottime", &bt, &sz, NULL, 0) == 0 && bt.tv_sec > 0) return (long)bt.tv_sec;
    return 1;
}

- (void)runBootstrapAllDesktopApps {
    const char *bootGuard = "/private/var/tmp/.zizhan_bootstrap_boottime";
    const long bootSec = current_boot_epoch_sec();
    NSString *prev = [NSString stringWithContentsOfFile:[NSString stringWithUTF8String:bootGuard]
                                               encoding:NSUTF8StringEncoding error:nil];
    if (prev && [prev longLongValue] == (long long)bootSec) {
        fprintf(stderr, "ZIZHAN_IPA_INSTALLER: BOOTSTRAP_SKIP already completed this boot (%ld)\n", bootSec);
        fflush(stderr);
        return;
    }
    [[NSString stringWithFormat:@"%ld\n", bootSec] writeToFile:[NSString stringWithUTF8String:bootGuard]
                                                    atomically:YES encoding:NSUTF8StringEncoding error:nil];

    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        NSArray<NSString *> *suiteIpas = @[
            @"/pong/ipas/ZizhanInstaller-16k.ipa",
            @"/pong/ipas/ZizhanDemoApp-16k.ipa",
            @"/pong/ipas/ZizhanCompatSuite-16k.ipa"
        ];
        unsigned okCount = 0;
        for (NSString *ipa in suiteIpas) {
            NSString *bid = nil, *err = nil;
            BOOL ok = [self installIpaAtPath:ipa installedBundleOut:&bid errorMessage:&err];
            if (ok) ++okCount;
            fprintf(stderr, "ZIZHAN_IPA_INSTALLER: BOOTSTRAP_ITEM ipa=%s ok=%d bundle=%s err=%s\n",
                    [ipa UTF8String], (int)ok, bid ? [bid UTF8String] : "nil", err ? [err UTF8String] : "none");
            fflush(stderr);
        }
        fprintf(stderr, "ZIZHAN_IPA_INSTALLER: BOOTSTRAP_ALL ok=%u/%lu\n", okCount, (unsigned long)suiteIpas.count);
        fflush(stderr);
        sleep(2);
        pin_zizhan_apps_to_springboard_page1();
    });
}

- (void)runAutoTestWithTarget:(NSString *)targetIpa {
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        NSString *encIpa = @"/pong/ipas/FairPlayEncryptedSample.ipa";
        if ([[NSFileManager defaultManager] fileExistsAtPath:encIpa]) {
            NSString *rejErr = nil;
            BOOL encOk = [self installIpaAtPath:encIpa installedBundleOut:NULL errorMessage:&rejErr];
            fprintf(stderr, "ZIZHAN_IPA_INSTALLER: AUTOTEST_ENCRYPTED_GUARD ok=%d expected_reject=%d msg=%s\n",
                    (int)encOk, (int)(!encOk), rejErr ? [rejErr UTF8String] : "none");
            fflush(stderr);
        }
        NSString *bid = nil, *err = nil;
        BOOL ok = [self installIpaAtPath:targetIpa installedBundleOut:&bid errorMessage:&err];
        fprintf(stderr, "ZIZHAN_IPA_INSTALLER: AUTOTEST_RESULT ok=%d bundle=%s err=%s\n",
                (int)ok, bid ? [bid UTF8String] : "nil", err ? [err UTF8String] : "none");
        fflush(stderr);

        dispatch_async(dispatch_get_main_queue(), ^{
            [self reloadAll];
            self.statusMessage = ok
                ? [NSString stringWithFormat:@"自动验证成功：已安装 %@ (16K 页签名脱壳 IPA)，即将启动...", bid]
                : [NSString stringWithFormat:@"自动验证失败：%@", err];
            [self.tableView reloadData];

            if (ok && bid.length) {
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
                    BOOL launched = launch_bundle_id(bid);
                    fprintf(stderr, "ZIZHAN_IPA_INSTALLER: AUTOTEST_LAUNCH bundle=%s launched=%d\n",
                            [bid UTF8String], (int)launched);
                    fflush(stderr);
                });
            }
        });
    });
}

- (NSInteger)numberOfSectionsInTableView:(UITableView *)tableView {
    (void)tableView;
    return 2;
}

- (NSString *)tableView:(UITableView *)tableView titleForHeaderInSection:(NSInteger)section {
    (void)tableView;
    return section == 0
        ? [NSString stringWithFormat:@"待安装 IPA 包 — %@", self.statusMessage]
        : @"已安装第三方应用 (点击管理：打开 / 查看沙盒信息 / 卸载)";
}

- (NSInteger)tableView:(UITableView *)tableView numberOfRowsInSection:(NSInteger)section {
    (void)tableView;
    if (section == 0) return MAX(1, (NSInteger)self.ipas.count);
    return MAX(1, (NSInteger)self.installedApps.count);
}

- (UITableViewCell *)tableView:(UITableView *)tableView cellForRowAtIndexPath:(NSIndexPath *)indexPath {
    UITableViewCell *cell = [tableView dequeueReusableCellWithIdentifier:@"c"];
    if (!cell) cell = [[UITableViewCell alloc] initWithStyle:UITableViewCellStyleSubtitle reuseIdentifier:@"c"];
    if (indexPath.section == 0) {
        if (self.ipas.count == 0) {
            cell.textLabel.text = @"暂无 .ipa 文件";
            cell.detailTextLabel.text = @"请通过浏览器访问上方 http://<IP>:8088 流式投递脱壳 .ipa，或放入 /var/mobile/Documents/IPAs";
            cell.accessoryType = UITableViewCellAccessoryNone;
        } else {
            ZizhanIpaItem *it = self.ipas[(NSUInteger)indexPath.row];
            cell.textLabel.text = it.fileName;
            double mb = it.fileBytes / 1048576.0;
            cell.detailTextLabel.text = (mb >= 1.0)
                ? [NSString stringWithFormat:@"%@ (%.2f MB) — 点击一键校验并安装", it.path, mb]
                : [NSString stringWithFormat:@"%@ (%.1f KB) — 点击一键校验并安装", it.path, it.fileBytes / 1024.0];
            cell.accessoryType = UITableViewCellAccessoryDisclosureIndicator;
        }
    } else {
        if (self.installedApps.count == 0) {
            cell.textLabel.text = @"尚未安装第三方应用";
            cell.detailTextLabel.text = @"安装成功后将显示在此处";
            cell.accessoryType = UITableViewCellAccessoryNone;
        } else {
            NSDictionary *app = self.installedApps[(NSUInteger)indexPath.row];
            cell.textLabel.text = app[@"name"];
            cell.detailTextLabel.text = [NSString stringWithFormat:@"%@  |  %@", app[@"bundleID"], app[@"bundlePath"] ?: @""];
            cell.accessoryType = UITableViewCellAccessoryDisclosureIndicator;
        }
    }
    return cell;
}

- (void)tableView:(UITableView *)tableView didSelectRowAtIndexPath:(NSIndexPath *)indexPath {
    [tableView deselectRowAtIndexPath:indexPath animated:YES];
    if (self.opBusy) {
        return;
    }
    if (indexPath.section == 0 && indexPath.row < (NSInteger)self.ipas.count) {
        ZizhanIpaItem *it = self.ipas[(NSUInteger)indexPath.row];
        NSString *ipaPath = [it.path copy];
        NSString *ipaName = [it.fileName copy];
        self.opBusy = YES;
        self.statusMessage = [NSString stringWithFormat:@"正在校验并安装 %@...", ipaName];
        [self.tableView reloadData];
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            NSString *bid = nil, *err = nil;
            BOOL ok = [self installIpaAtPath:ipaPath installedBundleOut:&bid errorMessage:&err];
            dispatch_async(dispatch_get_main_queue(), ^{
                self.opBusy = NO;
                [self reloadAll];
                UIAlertController *ac = [UIAlertController
                    alertControllerWithTitle:(ok ? @"安装成功" : @"无法安装")
                                     message:(ok ? [NSString stringWithFormat:@"已安装 %@", bid] : err)
                              preferredStyle:UIAlertControllerStyleAlert];
                if (ok && bid.length) {
                    [ac addAction:[UIAlertAction actionWithTitle:@"立即打开" style:UIAlertActionStyleDefault handler:^(UIAlertAction *a) {
                        (void)a;
                        (void)launch_bundle_id(bid);
                    }]];
                }
                [ac addAction:[UIAlertAction actionWithTitle:@"好" style:UIAlertActionStyleCancel handler:nil]];
                [self presentViewController:ac animated:YES completion:nil];
            });
        });
    } else if (indexPath.section == 1 && indexPath.row < (NSInteger)self.installedApps.count) {
        NSDictionary *app = self.installedApps[(NSUInteger)indexPath.row];
        NSString *bid = app[@"bundleID"];
        BOOL isSelf = [bid isEqualToString:@"com.zizhan.installer"];
        UIAlertController *ac = [UIAlertController
            alertControllerWithTitle:app[@"name"]
                             message:[NSString stringWithFormat:@"Bundle ID: %@\nBundle: %@\nData: %@",
                                      bid, app[@"bundlePath"] ?: @"-", app[@"dataPath"] ?: @"-"]
                      preferredStyle:UIAlertControllerStyleAlert];
        if (!isSelf) {
            [ac addAction:[UIAlertAction actionWithTitle:@"立即打开" style:UIAlertActionStyleDefault handler:^(UIAlertAction *a) {
                (void)a;
                (void)launch_bundle_id(bid);
            }]];
            [ac addAction:[UIAlertAction actionWithTitle:@"卸载应用" style:UIAlertActionStyleDestructive handler:^(UIAlertAction *a) {
                (void)a;
                if (self.opBusy) {
                    return;
                }
                self.opBusy = YES;
                self.statusMessage = [NSString stringWithFormat:@"正在卸载 %@...", bid];
                [self.tableView reloadData];
                dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
                    [self uninstallBundleID:bid];
                    dispatch_async(dispatch_get_main_queue(), ^{
                        self.opBusy = NO;
                        [self reloadAll];
                    });
                });
            }]];
        }
        [ac addAction:[UIAlertAction actionWithTitle:(isSelf ? @"好 (内置安装器受保护)" : @"取消") style:UIAlertActionStyleCancel handler:nil]];
        [self presentViewController:ac animated:YES completion:nil];
    }
}

- (BOOL)tableView:(UITableView *)tableView canEditRowAtIndexPath:(NSIndexPath *)indexPath {
    (void)tableView;
    if (self.opBusy || indexPath.section != 1 || indexPath.row >= (NSInteger)self.installedApps.count) {
        return NO;
    }
    NSString *bid = self.installedApps[(NSUInteger)indexPath.row][@"bundleID"];
    return ![bid isEqualToString:@"com.zizhan.installer"];
}

- (void)tableView:(UITableView *)tableView commitEditingStyle:(UITableViewCellEditingStyle)editingStyle forRowAtIndexPath:(NSIndexPath *)indexPath {
    (void)tableView;
    if (self.opBusy) {
        return;
    }
    if (editingStyle == UITableViewCellEditingStyleDelete && indexPath.section == 1 && indexPath.row < (NSInteger)self.installedApps.count) {
        NSString *bid = [self.installedApps[(NSUInteger)indexPath.row][@"bundleID"] copy];
        self.opBusy = YES;
        self.statusMessage = [NSString stringWithFormat:@"正在卸载 %@...", bid];
        [self.tableView reloadData];
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            [self uninstallBundleID:bid];
            dispatch_async(dispatch_get_main_queue(), ^{
                self.opBusy = NO;
                [self reloadAll];
            });
        });
    }
}

@end

@interface ZizhanInstallerAppDelegate : UIResponder <UIApplicationDelegate>
@property (nonatomic, strong) UIWindow *window;
@end

@implementation ZizhanInstallerAppDelegate
- (BOOL)application:(UIApplication *)application didFinishLaunchingWithOptions:(NSDictionary *)launchOptions {
    (void)launchOptions;
    /* Keep screen awake while ZizhanInstaller serves :8088 for multi-hundred-MB / GB IPA uploads. */
    application.idleTimerDisabled = YES;
    self.window = [[UIWindow alloc] initWithFrame:[[UIScreen mainScreen] bounds]];
    UINavigationController *nav = [[UINavigationController alloc]
        initWithRootViewController:[[ZizhanInstallerController alloc] initWithStyle:UITableViewStyleInsetGrouped]];
    self.window.rootViewController = nav;
    [self.window makeKeyAndVisible];
    return YES;
}
@end

int main(int argc, char *argv[]) {
    /* Ignore SIGPIPE so closed :8088 HTTP client sockets can never terminate the installer. */
    signal(SIGPIPE, SIG_IGN);
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil, NSStringFromClass([ZizhanInstallerAppDelegate class]));
    }
}
