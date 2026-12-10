/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host unit tests for stock Camera.app zero-VPU sw-mjpeg-passthrough helpers (DU-141). */
#define ZIZHAN_STOCK_CAMERA_HOST_TEST 1
#include "../../../userland/zizhan-stock-camera18.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

int main(void) {
    /* Mode / lens switching blocked while actively recording */
    assert(zscam_mode_toggle_allowed(0) == 1);
    assert(zscam_mode_toggle_allowed(1) == 0);

    /* Frame pacing & max-frame cap */
    assert(zscam_rec_should_accept_frame(0, 0u, 1000000ull, 0ull) == 0);
    assert(zscam_rec_should_accept_frame(1, 0u, 1000000ull, 0ull) == 1);
    assert(zscam_rec_should_accept_frame(1, 1u, 1030000ull, 1000000ull) == 0); /* 30 ms < 62 ms */
    assert(zscam_rec_should_accept_frame(1, 1u, 1061999ull, 1000000ull) == 0);
    assert(zscam_rec_should_accept_frame(1, 1u, 1062000ull, 1000000ull) == 1); /* >= 62 ms accepted */
    assert(zscam_rec_should_accept_frame(1, 5u, 900000ull, 1000000ull) == 0);  /* clock wrap guard */
    assert(zscam_rec_should_accept_frame(1, ZSCAM_REC_MAX_FRAMES, 99999999ull, 1000000ull) == 0);

    /* Strictly monotonic microsecond PTS calculation */
    assert(zscam_rec_pts_us(1000000ull, 1000000ull, 0ull, 0u) == 0ull);
    assert(zscam_rec_pts_us(1066667ull, 1000000ull, 0ull, 1u) == 66667ull);
    assert(zscam_rec_pts_us(1050000ull, 1000000ull, 66667ull, 2u) == 67667ull); /* monotonic clamp */
    assert(zscam_rec_pts_us(1200000ull, 1000000ull, 67667ull, 3u) == 200000ull);

    /* Status label formatting across Photo, Video idle, and Video recording */
    char buf[128];
    zscam_status_format(buf, sizeof(buf), 1, ZSCAM_MODE_PHOTO, 0, 3u, 1u, 0u, 0ull);
    assert(strstr(buf, "1x 主摄") != NULL && strstr(buf, "已拍 3 张") != NULL);

    zscam_status_format(buf, sizeof(buf), 4, ZSCAM_MODE_VIDEO, 0, 3u, 2u, 0u, 0ull);
    assert(strstr(buf, "0.6x 超广角") != NULL && strstr(buf, "录像 2 段") != NULL);

    zscam_status_format(buf, sizeof(buf), 2, ZSCAM_MODE_VIDEO, 1, 3u, 2u, 37u, 2450ull);
    assert(strstr(buf, "REC 2.4s") != NULL && strstr(buf, "前置自拍") != NULL && strstr(buf, "37帧") != NULL);

    /* Truncation / null safety */
    zscam_status_format(NULL, 16u, 1, ZSCAM_MODE_PHOTO, 0, 0u, 0u, 0u, 0ull);
    zscam_status_format(buf, 0u, 1, ZSCAM_MODE_PHOTO, 0, 0u, 0u, 0u, 0ull);

    /* Sandbox-safe temporary path builder (DU-161) */
    char pbuf[256];
    assert(zscam_build_rec_path("/private/var/mobile/Containers/Data/Application/UUID/tmp/", 3u, pbuf, sizeof(pbuf)) == 1);
    assert(strcmp(pbuf, "/private/var/mobile/Containers/Data/Application/UUID/tmp/zizhan_cam_rec_3.mov") == 0);
    assert(zscam_build_rec_path("/var/tmp///", 1u, pbuf, sizeof(pbuf)) == 1);
    assert(strcmp(pbuf, "/var/tmp/zizhan_cam_rec_1.mov") == 0);
    assert(zscam_build_rec_path(NULL, 2u, pbuf, sizeof(pbuf)) == 1);
    assert(strcmp(pbuf, "/tmp/zizhan_cam_rec_2.mov") == 0);
    assert(zscam_build_rec_path("relative/path", 4u, pbuf, sizeof(pbuf)) == 1);
    assert(strcmp(pbuf, "/tmp/zizhan_cam_rec_4.mov") == 0);
    assert(zscam_build_rec_path("/var/../etc", 5u, pbuf, sizeof(pbuf)) == 1);
    assert(strcmp(pbuf, "/tmp/zizhan_cam_rec_5.mov") == 0);
    assert(zscam_build_rec_path("/tmp", 6u, pbuf, 16u) == 0); /* undersized buffer rejected */
    assert(zscam_build_rec_path("/tmp", 6u, NULL, sizeof(pbuf)) == 0);

    printf("PASS stock-camera18 host tests\n");
    return 0;
}
