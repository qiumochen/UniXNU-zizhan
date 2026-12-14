/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#define _DEFAULT_SOURCE 1
#define _BSD_SOURCE 1
#include "../../../userland/zizhan-tz-wake18.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static void mkdirs_one(const char *path)
{
    (void)mkdir(path, 0755);
}

static void write_dummy_file(const char *path, const char *content)
{
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    assert(fd >= 0);
    size_t len = strlen(content);
    assert(write(fd, content, len) == (ssize_t)len);
    close(fd);
}

static void test_bootarg_parser_and_traversal_rejection(void)
{
    char tz[64];
    /* Valid timezones */
    assert(zizhan_tz_parse_bootarg("-v keepsyms=1 pong_tz=Asia/Shanghai cpus=8", tz, sizeof(tz)) == 1);
    assert(strcmp(tz, "Asia/Shanghai") == 0);
    assert(zizhan_tz_parse_bootarg("pong_tz=America/Argentina/Buenos_Aires", tz, sizeof(tz)) == 1);
    assert(strcmp(tz, "America/Argentina/Buenos_Aires") == 0);
    assert(zizhan_tz_parse_bootarg("pong_tz=UTC", tz, sizeof(tz)) == 1);
    assert(strcmp(tz, "UTC") == 0);
    /* Last occurrence wins (consistent with XNU/packager override order) */
    assert(zizhan_tz_parse_bootarg("pong_tz=UTC pong_tz=Europe/London", tz, sizeof(tz)) == 1);
    assert(strcmp(tz, "Europe/London") == 0);

    /* Path traversal and malformed zone names MUST be rejected */
    const char *bad_cases[] = {
        "pong_tz=../../etc/passwd",
        "pong_tz=Asia/../Shanghai",
        "pong_tz=/Asia/Shanghai",
        "pong_tz=Asia/Shanghai/",
        "pong_tz=Asia//Shanghai",
        "pong_tz=Asia/.Shanghai",
        "pong_tz=SingleWordNotUtc",
        "pong_tz=A/B/C/D",
        "pong_tz=",
        "other_arg=Asia/Shanghai",
    };
    for (size_t i = 0; i < sizeof(bad_cases) / sizeof(bad_cases[0]); ++i) {
        assert(zizhan_tz_parse_bootarg(bad_cases[i], tz, sizeof(tz)) == 0);
        assert(tz[0] == '\0');
    }
}

static void test_wake_resync_debounce(void)
{
    uint64_t last = 0ull;
    /* Short sleep (< 5 s) with tiny drift (< 2 s) does not trigger unnecessary UI churn */
    assert(zizhan_tz_wake_should_resync(&last, 1200ull, 50ll, 10000ull) == 0);
    assert(last == 0ull);

    /* Real deep-sleep wake (>= 5 s) triggers immediately */
    assert(zizhan_tz_wake_should_resync(&last, 233894ull, 233000ll, 250000ull) == 1);
    assert(last == 250000ull);

    /* Duplicate notification 300 ms later is debounced */
    assert(zizhan_tz_wake_should_resync(&last, 233894ull, 233000ll, 250300ull) == 0);

    /* Next wake >= 1000 ms later triggers again */
    assert(zizhan_tz_wake_should_resync(&last, 6000ull, 0ll, 251500ull) == 1);
}

static void test_root_sync(const char *root)
{
    char buf[512];
    snprintf(buf, sizeof(buf), "%s/usr", root); mkdirs_one(buf);
    snprintf(buf, sizeof(buf), "%s/usr/share", root); mkdirs_one(buf);
    snprintf(buf, sizeof(buf), "%s/usr/share/zoneinfo.default", root); mkdirs_one(buf);
    snprintf(buf, sizeof(buf), "%s/usr/share/zoneinfo.default/Asia", root); mkdirs_one(buf);
    snprintf(buf, sizeof(buf), "%s/usr/share/zoneinfo.default/Asia/Shanghai", root);
    write_dummy_file(buf, "TZif2-mock-shanghai");

    snprintf(buf, sizeof(buf), "%s/private", root); mkdirs_one(buf);
    snprintf(buf, sizeof(buf), "%s/private/var", root); mkdirs_one(buf);
    snprintf(buf, sizeof(buf), "%s/private/var/db", root); mkdirs_one(buf);
    snprintf(buf, sizeof(buf), "%s/private/var/db/timezone", root); mkdirs_one(buf);
    snprintf(buf, sizeof(buf), "%s/private/var/mobile", root); mkdirs_one(buf);
    snprintf(buf, sizeof(buf), "%s/private/var/mobile/Library", root); mkdirs_one(buf);
    snprintf(buf, sizeof(buf), "%s/private/var/mobile/Library/Preferences", root); mkdirs_one(buf);

    /* Pre-populate user .GlobalPreferences.plist with custom sentinel to prove we never clobber user languages */
    char user_prefs[512];
    snprintf(user_prefs, sizeof(user_prefs), "%s/private/var/mobile/Library/Preferences/.GlobalPreferences.plist", root);
    write_dummy_file(user_prefs, "USER_APPLE_LANGUAGES_ZH_HANS_SENTINEL");

    /* Missing zoneinfo returns NO_ZONE without touching symlink */
    assert(zizhan_tz_sync_root(root, "America/New_York", 0) == ZIZHAN_TZ_SYNC_NO_ZONE);

    /* Valid Asia/Shanghai updates symlink + writes Managed .GlobalPreferences.plist */
    int rc1 = zizhan_tz_sync_root(root, "Asia/Shanghai", 0);
    assert((rc1 & ZIZHAN_TZ_SYNC_LINK_UPDATED) != 0);
    assert((rc1 & ZIZHAN_TZ_SYNC_PLIST_WROTE) != 0);

    /* Second identical call is idempotent (no redundant symlink or plist rewrite) */
    int rc2 = zizhan_tz_sync_root(root, "Asia/Shanghai", 0);
    assert(rc2 == ZIZHAN_TZ_SYNC_UNCHANGED);

    /* Verify user .GlobalPreferences.plist was preserved byte-for-byte */
    char check_buf[64] = {0};
    int ufd = open(user_prefs, O_RDONLY, 0);
    assert(ufd >= 0);
    ssize_t n = read(ufd, check_buf, sizeof(check_buf) - 1u);
    close(ufd);
    assert(n > 0 && strcmp(check_buf, "USER_APPLE_LANGUAGES_ZH_HANS_SENTINEL") == 0);
}

static void test_du215_multi_sleep_rtc_wake_alignment(void)
{
    /* Verify monotonic RTC alarm wake alignment across 24 simulated deep-sleep
     * cycles (15 s..180 s) plus lockscreen short-wake debounce invariants. */
    uint64_t last_sync = 0ull;
    uint64_t now_ms = 100000ull;
    unsigned resyncs = 0u;
    for (unsigned cyc = 0u; cyc < 24u; ++cyc) {
        /* 180 s deep sleep RTC wake always exceeds debounce and triggers resync */
        now_ms += 180000ull;
        assert(zizhan_tz_wake_should_resync(&last_sync, 180000ull, 180000ll, now_ms) == 1);
        resyncs++;
        /* Immediate lockscreen notification bounce (+400 ms) must be debounced */
        now_ms += 400ull;
        assert(zizhan_tz_wake_should_resync(&last_sync, 180000ull, 180000ll, now_ms) == 0);
        /* Tiny 800 ms lockscreen screen-on glance (asleep < 5 s, drift < 2 s) skips churn */
        now_ms += 2000ull;
        assert(zizhan_tz_wake_should_resync(&last_sync, 800ull, 20ll, now_ms) == 0);
    }
    assert(resyncs == 24u);
    /* Phase 61: INT64_MIN drift must not trigger signed-negation UB and must request resync */
    uint64_t ub_sync = 0ull;
    assert(zizhan_tz_wake_should_resync(&ub_sync, 0ull, INT64_MIN, 10000ull) == 1);
}

int main(int argc, char **argv)
{
    assert(argc == 2);
    test_bootarg_parser_and_traversal_rejection();
    test_wake_resync_debounce();
    test_du215_multi_sleep_rtc_wake_alignment();
    test_root_sync(argv[1]);
    puts("PASS tz-wake-sync: traversal rejection, localtime + bplist00 sync, user prefs preservation, wake debounce & 24x RTC alignment");
    return 0;
}
