/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Stock Camera.app (com.apple.camera) lightweight UIKit viewfinder takeover for MIX Fold 2 (zizhan).
 *
 * Stock 22H374 CameraUI crashes at ~267 ms because CAMCaptureEngine bypasses public
 * AVCaptureSession configuration and dereferences FigCapture / AVCaptureDeviceInternal NULLs
 * (docs/research/2026-11-29-cam-ife0-and-camera-app.md). When running inside Camera.app
 * (opt-out: zizhan_stock_camera=1), neutralize CAMCaptureEngine preheating and mount a clean
 * native UIKit viewfinder directly on top of the verified zizhan AVCaptureSession pipeline
 * (1x Main IMX766, 0.6x Ultra-Wide OV13B10, Front IMX596, AF, JPEG save to Photos, live QR). */
#ifndef ZIZHAN_STOCK_CAMERA18_H
#define ZIZHAN_STOCK_CAMERA18_H

#include <CoreGraphics/CoreGraphics.h>
#include <dlfcn.h>
#include <dispatch/dispatch.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef struct {
    bool installed;
    bool running_desired;
    int active_tag; /* 1 = 1x back, 4 = 0.6x ultra-wide, 2 = front */
    unsigned saved_count;
    unsigned qr_count;
    id window;
    id vc;
    id preview_host;
    id preview_layer;
    id flash_overlay;
    id status_label;
    id qr_label;
    id dock_view;
    id btn_06;
    id btn_1x;
    id btn_front;
    id btn_shutter_ring;
    id btn_shutter;
    id btn_af;
    id thumb_view;
    id session;
    id photo_out;
    id meta_out;
    id active_dev;
} ZizhanStockCamState;

static ZizhanStockCamState g_zscam;

static inline id zscam_nsstr(const char *s) {
    Class c = objc_lookUpClass("NSString");
    if (!c || !s) {
        return nil;
    }
    return ((id(*)(Class, SEL, const char *))objc_msgSend)(
        c, sel_registerName("stringWithUTF8String:"), s);
}

static inline id zscam_color(double r, double g, double b, double a) {
    Class c = objc_lookUpClass("UIColor");
    if (!c) {
        return nil;
    }
    return ((id(*)(Class, SEL, CGFloat, CGFloat, CGFloat, CGFloat))objc_msgSend)(
        c, sel_registerName("colorWithRed:green:blue:alpha:"),
        (CGFloat)r, (CGFloat)g, (CGFloat)b, (CGFloat)a);
}

static inline id zscam_font_bold(double sz) {
    Class c = objc_lookUpClass("UIFont");
    if (!c) {
        return nil;
    }
    return ((id(*)(Class, SEL, CGFloat))objc_msgSend)(
        c, sel_registerName("boldSystemFontOfSize:"), (CGFloat)sz);
}

static inline id zscam_str_const(const char *sym) {
    void *p = dlsym(RTLD_DEFAULT, sym);
    return p ? *(id *)p : nil;
}

static void zscam_update_ui(void) {
    if (!g_zscam.vc) {
        return;
    }
    const char *lname = (g_zscam.active_tag == 4) ? "0.6x 超广角" :
                        (g_zscam.active_tag == 2) ? "前置自拍" : "1x 主摄";
    char buf[128];
    snprintf(buf, sizeof(buf), "MIX Fold 2 · %s · 已拍 %u 张", lname, g_zscam.saved_count);
    if (g_zscam.status_label) {
        ((void(*)(id, SEL, id))objc_msgSend)(
            g_zscam.status_label, sel_registerName("setText:"), zscam_nsstr(buf));
    }
    id active_bg = zscam_color(0.98, 0.80, 0.08, 1.0);
    id idle_bg   = zscam_color(0.14, 0.16, 0.20, 0.82);
    id dark_txt  = zscam_color(0.05, 0.05, 0.06, 1.0);
    id light_txt = zscam_color(0.96, 0.97, 0.99, 1.0);
    id btns[3] = {g_zscam.btn_06, g_zscam.btn_1x, g_zscam.btn_front};
    int tags[3] = {4, 1, 2};
    for (int i = 0; i < 3; ++i) {
        if (!btns[i]) {
            continue;
        }
        bool sel = (tags[i] == g_zscam.active_tag);
        ((void(*)(id, SEL, id))objc_msgSend)(
            btns[i], sel_registerName("setBackgroundColor:"), sel ? active_bg : idle_bg);
        ((void(*)(id, SEL, id, unsigned long))objc_msgSend)(
            btns[i], sel_registerName("setTitleColor:forState:"),
            sel ? dark_txt : light_txt, 0ul);
    }
}

static id zscam_find_device(int tag) {
    Class disc_cls = objc_lookUpClass("AVCaptureDeviceDiscoverySession");
    Class arr_cls  = objc_lookUpClass("NSArray");
    if (!disc_cls || !arr_cls) {
        return nil;
    }
    id wide  = zscam_str_const("AVCaptureDeviceTypeBuiltInWideAngleCamera");
    id ultra = zscam_str_const("AVCaptureDeviceTypeBuiltInUltraWideCamera");
    id media = zscam_str_const("AVMediaTypeVideo");
    if (!wide || !media) {
        return nil;
    }
    id types = ultra
        ? ((id(*)(Class, SEL, id *, unsigned long))objc_msgSend)(
              arr_cls, sel_registerName("arrayWithObjects:count:"), (id[]){wide, ultra}, 2ul)
        : ((id(*)(Class, SEL, id))objc_msgSend)(
              arr_cls, sel_registerName("arrayWithObject:"), wide);
    id disc = ((id(*)(Class, SEL, id, id, long))objc_msgSend)(
        disc_cls,
        sel_registerName("discoverySessionWithDeviceTypes:mediaType:position:"),
        types, media, 0l);
    if (!disc) {
        return nil;
    }
    id devs = ((id(*)(id, SEL))objc_msgSend)(disc, sel_registerName("devices"));
    unsigned long cnt = devs ? ((unsigned long(*)(id, SEL))objc_msgSend)(devs, sel_registerName("count")) : 0ul;
    id want_type = (tag == 4 && ultra) ? ultra : wide;
    long want_pos = (tag == 2) ? 2l : 1l; /* AVCaptureDevicePositionFront=2, Back=1 */
    id fallback = nil;
    for (unsigned long i = 0; i < cnt; ++i) {
        id d = ((id(*)(id, SEL, unsigned long))objc_msgSend)(devs, sel_registerName("objectAtIndex:"), i);
        if (!d) {
            continue;
        }
        if (!fallback) {
            fallback = d;
        }
        long pos = ((long(*)(id, SEL))objc_msgSend)(d, sel_registerName("position"));
        id dt = ((id(*)(id, SEL))objc_msgSend)(d, sel_registerName("deviceType"));
        bool type_ok = (dt == want_type) ||
                       (dt && want_type &&
                        ((BOOL(*)(id, SEL, id))objc_msgSend)(dt, sel_registerName("isEqualToString:"), want_type));
        if (pos == want_pos && type_ok) {
            return d;
        }
    }
    return fallback;
}

static void zscam_switch_lens(int tag) {
    if (!g_zscam.session) {
        return;
    }
    id dev = zscam_find_device(tag);
    if (!dev) {
        return;
    }
    Class in_cls = objc_lookUpClass("AVCaptureDeviceInput");
    if (!in_cls) {
        return;
    }
    id err = nil;
    id input = ((id(*)(Class, SEL, id, id *))objc_msgSend)(
        in_cls, sel_registerName("deviceInputWithDevice:error:"), dev, &err);
    if (!input) {
        return;
    }
    ((void(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("beginConfiguration"));
    id old_inputs = ((id(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("inputs"));
    unsigned long ic = old_inputs ? ((unsigned long(*)(id, SEL))objc_msgSend)(old_inputs, sel_registerName("count")) : 0ul;
    for (unsigned long i = 0; i < ic; ++i) {
        id oi = ((id(*)(id, SEL, unsigned long))objc_msgSend)(old_inputs, sel_registerName("objectAtIndex:"), i);
        ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.session, sel_registerName("removeInput:"), oi);
    }
    if (((BOOL(*)(id, SEL, id))objc_msgSend)(g_zscam.session, sel_registerName("canAddInput:"), input)) {
        ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.session, sel_registerName("addInput:"), input);
    }
    ((void(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("commitConfiguration"));
    g_zscam.active_tag = tag;
    g_zscam.active_dev = dev;
    zscam_update_ui();
    if (g_zscam.running_desired &&
        !((BOOL(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("isRunning"))) {
        ((void(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("startRunning"));
    }
    fprintf(stderr, "ZIZHAN_STOCK_CAMERA: READY lens=%d running=%d\n",
            tag, (int)((BOOL(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("isRunning")));
    fflush(stderr);
}

static void zscam_setup_session(void) {
    if (g_zscam.session) {
        return;
    }
    Class sess_cls  = objc_lookUpClass("AVCaptureSession");
    Class photo_cls = objc_lookUpClass("AVCapturePhotoOutput");
    Class meta_cls  = objc_lookUpClass("AVCaptureMetadataOutput");
    Class prev_cls  = objc_lookUpClass("AVCaptureVideoPreviewLayer");
    if (!sess_cls || !photo_cls || !prev_cls) {
        return;
    }
    g_zscam.session = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(sess_cls, sel_registerName("alloc")),
        sel_registerName("init"));
    g_zscam.photo_out = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(photo_cls, sel_registerName("alloc")),
        sel_registerName("init"));
    if (((BOOL(*)(id, SEL, id))objc_msgSend)(g_zscam.session, sel_registerName("canAddOutput:"), g_zscam.photo_out)) {
        ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.session, sel_registerName("addOutput:"), g_zscam.photo_out);
    }
    if (meta_cls) {
        g_zscam.meta_out = ((id(*)(id, SEL))objc_msgSend)(
            ((id(*)(Class, SEL))objc_msgSend)(meta_cls, sel_registerName("alloc")),
            sel_registerName("init"));
        if (((BOOL(*)(id, SEL, id))objc_msgSend)(g_zscam.session, sel_registerName("canAddOutput:"), g_zscam.meta_out)) {
            ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.session, sel_registerName("addOutput:"), g_zscam.meta_out);
            ((void(*)(id, SEL, id, dispatch_queue_t))objc_msgSend)(
                g_zscam.meta_out, sel_registerName("setMetadataObjectsDelegate:queue:"),
                g_zscam.vc, dispatch_get_main_queue());
            id qr_type = zscam_str_const("AVMetadataObjectTypeQRCode");
            Class arr_cls = objc_lookUpClass("NSArray");
            if (qr_type && arr_cls) {
                id arr = ((id(*)(Class, SEL, id))objc_msgSend)(
                    arr_cls, sel_registerName("arrayWithObject:"), qr_type);
                ((void(*)(id, SEL, id))objc_msgSend)(
                    g_zscam.meta_out, sel_registerName("setMetadataObjectTypes:"), arr);
            }
        }
    }
    g_zscam.preview_layer = ((id(*)(Class, SEL, id))objc_msgSend)(
        prev_cls, sel_registerName("layerWithSession:"), g_zscam.session);
    if (g_zscam.preview_layer) {
        ((id(*)(id, SEL))objc_msgSend)(g_zscam.preview_layer, sel_registerName("retain"));
        id grav = zscam_str_const("AVLayerVideoGravityResizeAspectFill");
        if (grav) {
            ((void(*)(id, SEL, id))objc_msgSend)(
                g_zscam.preview_layer, sel_registerName("setVideoGravity:"), grav);
        }
        id host_layer = ((id(*)(id, SEL))objc_msgSend)(g_zscam.preview_host, sel_registerName("layer"));
        ((void(*)(id, SEL, id))objc_msgSend)(
            host_layer, sel_registerName("addSublayer:"), g_zscam.preview_layer);
    }
    g_zscam.running_desired = true;
    zscam_switch_lens(1);
}

static id zscam_make_btn(const char *title, id target, SEL action, long tag, double font_sz) {
    Class bcls = objc_lookUpClass("UIButton");
    if (!bcls) {
        return nil;
    }
    id b = ((id(*)(Class, SEL, long))objc_msgSend)(
        bcls, sel_registerName("buttonWithType:"), 1l); /* UIButtonTypeSystem */
    ((void(*)(id, SEL, id, unsigned long))objc_msgSend)(
        b, sel_registerName("setTitle:forState:"), zscam_nsstr(title), 0ul);
    ((void(*)(id, SEL, id, unsigned long))objc_msgSend)(
        b, sel_registerName("setTitleColor:forState:"), zscam_color(1.0, 1.0, 1.0, 1.0), 0ul);
    id tl = ((id(*)(id, SEL))objc_msgSend)(b, sel_registerName("titleLabel"));
    if (tl) {
        ((void(*)(id, SEL, id))objc_msgSend)(tl, sel_registerName("setFont:"), zscam_font_bold(font_sz));
    }
    ((void(*)(id, SEL, long))objc_msgSend)(b, sel_registerName("setTag:"), tag);
    ((void(*)(id, SEL, id, SEL, unsigned long))objc_msgSend)(
        b, sel_registerName("addTarget:action:forControlEvents:"), target, action, 1ul << 6); /* TouchUpInside */
    ((id(*)(id, SEL))objc_msgSend)(b, sel_registerName("retain"));
    return b;
}

static void zscam_vc_viewDidLoad(id self, SEL _cmd) {
    (void)_cmd;
    struct objc_super sup = {self, objc_lookUpClass("UIViewController")};
    ((void(*)(struct objc_super *, SEL))objc_msgSendSuper)(&sup, sel_registerName("viewDidLoad"));

    id root = ((id(*)(id, SEL))objc_msgSend)(self, sel_registerName("view"));
    ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("setBackgroundColor:"), zscam_color(0.0, 0.0, 0.0, 1.0));

    Class vcls = objc_lookUpClass("UIView");
    Class lcls = objc_lookUpClass("UILabel");
    if (!vcls || !lcls) {
        return;
    }
    g_zscam.preview_host = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(vcls, sel_registerName("alloc")), sel_registerName("init"));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.preview_host, sel_registerName("setBackgroundColor:"), zscam_color(0.02, 0.02, 0.03, 1.0));
    ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.preview_host, sel_registerName("setClipsToBounds:"), YES);
    ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), g_zscam.preview_host);

    g_zscam.flash_overlay = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(vcls, sel_registerName("alloc")), sel_registerName("init"));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.flash_overlay, sel_registerName("setBackgroundColor:"), zscam_color(1.0, 1.0, 1.0, 1.0));
    ((void(*)(id, SEL, CGFloat))objc_msgSend)(g_zscam.flash_overlay, sel_registerName("setAlpha:"), (CGFloat)0.0);
    ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.flash_overlay, sel_registerName("setUserInteractionEnabled:"), NO);
    ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), g_zscam.flash_overlay);

    g_zscam.status_label = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(lcls, sel_registerName("alloc")), sel_registerName("init"));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.status_label, sel_registerName("setBackgroundColor:"), zscam_color(0.06, 0.07, 0.10, 0.72));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.status_label, sel_registerName("setTextColor:"), zscam_color(0.96, 0.97, 0.99, 1.0));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.status_label, sel_registerName("setFont:"), zscam_font_bold(14.0));
    ((void(*)(id, SEL, long))objc_msgSend)(g_zscam.status_label, sel_registerName("setTextAlignment:"), 1l);
    ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.status_label, sel_registerName("setClipsToBounds:"), YES);
    id sl = ((id(*)(id, SEL))objc_msgSend)(g_zscam.status_label, sel_registerName("layer"));
    ((void(*)(id, SEL, CGFloat))objc_msgSend)(sl, sel_registerName("setCornerRadius:"), (CGFloat)14.0);
    ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), g_zscam.status_label);

    g_zscam.qr_label = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(lcls, sel_registerName("alloc")), sel_registerName("init"));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.qr_label, sel_registerName("setBackgroundColor:"), zscam_color(0.98, 0.80, 0.08, 0.92));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.qr_label, sel_registerName("setTextColor:"), zscam_color(0.06, 0.06, 0.08, 1.0));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.qr_label, sel_registerName("setFont:"), zscam_font_bold(13.0));
    ((void(*)(id, SEL, long))objc_msgSend)(g_zscam.qr_label, sel_registerName("setTextAlignment:"), 1l);
    ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.qr_label, sel_registerName("setHidden:"), YES);
    ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.qr_label, sel_registerName("setClipsToBounds:"), YES);
    id ql = ((id(*)(id, SEL))objc_msgSend)(g_zscam.qr_label, sel_registerName("layer"));
    ((void(*)(id, SEL, CGFloat))objc_msgSend)(ql, sel_registerName("setCornerRadius:"), (CGFloat)12.0);
    ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), g_zscam.qr_label);

    g_zscam.dock_view = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(vcls, sel_registerName("alloc")), sel_registerName("init"));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.dock_view, sel_registerName("setBackgroundColor:"), zscam_color(0.04, 0.05, 0.07, 0.78));
    ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), g_zscam.dock_view);

    g_zscam.btn_06    = zscam_make_btn("0.6x", self, sel_registerName("zscamOnLens:"), 4l, 15.0);
    g_zscam.btn_1x    = zscam_make_btn("1x",   self, sel_registerName("zscamOnLens:"), 1l, 15.0);
    g_zscam.btn_front = zscam_make_btn("前置", self, sel_registerName("zscamOnLens:"), 2l, 15.0);
    g_zscam.btn_af    = zscam_make_btn("AF",   self, sel_registerName("zscamOnAf"),   10l, 15.0);
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.btn_af, sel_registerName("setBackgroundColor:"), zscam_color(0.18, 0.22, 0.30, 0.88));

    id pill_btns[4] = {g_zscam.btn_06, g_zscam.btn_1x, g_zscam.btn_front, g_zscam.btn_af};
    for (int i = 0; i < 4; ++i) {
        if (!pill_btns[i]) {
            continue;
        }
        id lyr = ((id(*)(id, SEL))objc_msgSend)(pill_btns[i], sel_registerName("layer"));
        ((void(*)(id, SEL, CGFloat))objc_msgSend)(lyr, sel_registerName("setCornerRadius:"), (CGFloat)18.0);
        ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.dock_view, sel_registerName("addSubview:"), pill_btns[i]);
    }

    g_zscam.btn_shutter_ring = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(vcls, sel_registerName("alloc")), sel_registerName("init"));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.btn_shutter_ring, sel_registerName("setBackgroundColor:"), zscam_color(0.0, 0.0, 0.0, 0.0));
    id rlyr = ((id(*)(id, SEL))objc_msgSend)(g_zscam.btn_shutter_ring, sel_registerName("layer"));
    ((void(*)(id, SEL, CGFloat))objc_msgSend)(rlyr, sel_registerName("setCornerRadius:"), (CGFloat)38.0);
    ((void(*)(id, SEL, CGFloat))objc_msgSend)(rlyr, sel_registerName("setBorderWidth:"), (CGFloat)4.0);
    CGColorRef wcg = ((CGColorRef(*)(id, SEL))objc_msgSend)(zscam_color(1.0, 1.0, 1.0, 0.95), sel_registerName("CGColor"));
    ((void(*)(id, SEL, CGColorRef))objc_msgSend)(rlyr, sel_registerName("setBorderColor:"), wcg);
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.dock_view, sel_registerName("addSubview:"), g_zscam.btn_shutter_ring);

    g_zscam.btn_shutter = zscam_make_btn("", self, sel_registerName("zscamOnShutter"), 20l, 15.0);
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.btn_shutter, sel_registerName("setBackgroundColor:"), zscam_color(1.0, 1.0, 1.0, 0.96));
    id slyr = ((id(*)(id, SEL))objc_msgSend)(g_zscam.btn_shutter, sel_registerName("layer"));
    ((void(*)(id, SEL, CGFloat))objc_msgSend)(slyr, sel_registerName("setCornerRadius:"), (CGFloat)30.0);
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.dock_view, sel_registerName("addSubview:"), g_zscam.btn_shutter);

    Class ivcls = objc_lookUpClass("UIImageView");
    if (ivcls) {
        g_zscam.thumb_view = ((id(*)(id, SEL))objc_msgSend)(
            ((id(*)(Class, SEL))objc_msgSend)(ivcls, sel_registerName("alloc")), sel_registerName("init"));
        if (g_zscam.thumb_view) {
            ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.thumb_view, sel_registerName("setBackgroundColor:"), zscam_color(0.14, 0.16, 0.20, 0.85));
            ((void(*)(id, SEL, long))objc_msgSend)(g_zscam.thumb_view, sel_registerName("setContentMode:"), 2l); /* ScaleAspectFill */
            ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.thumb_view, sel_registerName("setClipsToBounds:"), YES);
            id tlyr = ((id(*)(id, SEL))objc_msgSend)(g_zscam.thumb_view, sel_registerName("layer"));
            ((void(*)(id, SEL, CGFloat))objc_msgSend)(tlyr, sel_registerName("setCornerRadius:"), (CGFloat)10.0);
            ((void(*)(id, SEL, CGFloat))objc_msgSend)(tlyr, sel_registerName("setBorderWidth:"), (CGFloat)1.5);
            ((void(*)(id, SEL, CGColorRef))objc_msgSend)(tlyr, sel_registerName("setBorderColor:"), wcg);
            ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.dock_view, sel_registerName("addSubview:"), g_zscam.thumb_view);
        }
    }

    Class tap_cls = objc_lookUpClass("UITapGestureRecognizer");
    if (tap_cls) {
        id tap = ((id(*)(id, SEL, id, SEL))objc_msgSend)(
            ((id(*)(Class, SEL))objc_msgSend)(tap_cls, sel_registerName("alloc")),
            sel_registerName("initWithTarget:action:"), self, sel_registerName("zscamOnAf"));
        ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.preview_host, sel_registerName("addGestureRecognizer:"), tap);
        ((void(*)(id, SEL))objc_msgSend)(tap, sel_registerName("release"));
    }

    zscam_setup_session();
    zscam_update_ui();
}

static void zscam_vc_layout(id self, SEL _cmd) {
    (void)_cmd;
    struct objc_super sup = {self, objc_lookUpClass("UIViewController")};
    ((void(*)(struct objc_super *, SEL))objc_msgSendSuper)(&sup, sel_registerName("viewDidLayoutSubviews"));

    id root = ((id(*)(id, SEL))objc_msgSend)(self, sel_registerName("view"));
    CGRect b = ((CGRect(*)(id, SEL))objc_msgSend)(root, sel_registerName("bounds"));
    CGFloat w = b.size.width;
    CGFloat h = b.size.height;
    CGFloat dock_h = 152.0;
    CGFloat prev_h = (h > dock_h + 60.0) ? (h - dock_h) : h;

    if (g_zscam.preview_host) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.preview_host, sel_registerName("setFrame:"), CGRectMake(0.0, 0.0, w, prev_h));
    }
    if (g_zscam.preview_layer) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.preview_layer, sel_registerName("setFrame:"), CGRectMake(0.0, 0.0, w, prev_h));
    }
    if (g_zscam.flash_overlay) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.flash_overlay, sel_registerName("setFrame:"), CGRectMake(0.0, 0.0, w, prev_h));
    }
    CGFloat st_w = (w > 300.0) ? 280.0 : (w - 24.0);
    if (g_zscam.status_label) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.status_label, sel_registerName("setFrame:"),
            CGRectMake((w - st_w) * 0.5, 42.0, st_w, 32.0));
    }
    if (g_zscam.qr_label) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.qr_label, sel_registerName("setFrame:"),
            CGRectMake(20.0, 84.0, w - 40.0, 30.0));
    }
    if (g_zscam.dock_view) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.dock_view, sel_registerName("setFrame:"), CGRectMake(0.0, h - dock_h, w, dock_h));
    }
    CGFloat cx = w * 0.5;
    CGFloat pill_y = 12.0;
    CGFloat pill_w = 68.0, pill_h = 36.0, gap = 12.0;
    if (g_zscam.btn_06) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.btn_06, sel_registerName("setFrame:"),
            CGRectMake(cx - pill_w * 1.5 - gap, pill_y, pill_w, pill_h));
    }
    if (g_zscam.btn_1x) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.btn_1x, sel_registerName("setFrame:"),
            CGRectMake(cx - pill_w * 0.5, pill_y, pill_w, pill_h));
    }
    if (g_zscam.btn_front) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.btn_front, sel_registerName("setFrame:"),
            CGRectMake(cx + pill_w * 0.5 + gap, pill_y, pill_w, pill_h));
    }
    CGFloat sh_y = 60.0;
    if (g_zscam.btn_shutter_ring) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.btn_shutter_ring, sel_registerName("setFrame:"),
            CGRectMake(cx - 38.0, sh_y, 76.0, 76.0));
    }
    if (g_zscam.btn_shutter) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.btn_shutter, sel_registerName("setFrame:"),
            CGRectMake(cx - 30.0, sh_y + 8.0, 60.0, 60.0));
    }
    if (g_zscam.btn_af) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.btn_af, sel_registerName("setFrame:"),
            CGRectMake(cx + 68.0, sh_y + 20.0, 62.0, 36.0));
    }
    if (g_zscam.thumb_view) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.thumb_view, sel_registerName("setFrame:"),
            CGRectMake(cx - 126.0, sh_y + 11.0, 54.0, 54.0));
    }
}

static void zscam_on_lens(id self, SEL _cmd, id sender) {
    (void)self;
    (void)_cmd;
    if (!sender) {
        return;
    }
    int tag = (int)((long(*)(id, SEL))objc_msgSend)(sender, sel_registerName("tag"));
    if (tag == 1 || tag == 2 || tag == 4) {
        zscam_switch_lens(tag);
    }
}

static void zscam_on_af(id self, SEL _cmd) {
    (void)self;
    (void)_cmd;
    if (!g_zscam.active_dev) {
        return;
    }
    if (((BOOL(*)(id, SEL, long))objc_msgSend)(
            g_zscam.active_dev, sel_registerName("isFocusModeSupported:"), 1l)) {
        id err = nil;
        if (((BOOL(*)(id, SEL, id *))objc_msgSend)(
                g_zscam.active_dev, sel_registerName("lockForConfiguration:"), &err)) {
            ((void(*)(id, SEL, long))objc_msgSend)(
                g_zscam.active_dev, sel_registerName("setFocusMode:"), 1l);
            ((void(*)(id, SEL))objc_msgSend)(
                g_zscam.active_dev, sel_registerName("unlockForConfiguration"));
        }
    }
}

static void zscam_on_shutter(id self, SEL _cmd) {
    (void)_cmd;
    if (!g_zscam.photo_out) {
        return;
    }
    if (g_zscam.flash_overlay) {
        ((void(*)(id, SEL, CGFloat))objc_msgSend)(
            g_zscam.flash_overlay, sel_registerName("setAlpha:"), (CGFloat)0.75);
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 140 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
            if (g_zscam.flash_overlay) {
                ((void(*)(id, SEL, CGFloat))objc_msgSend)(
                    g_zscam.flash_overlay, sel_registerName("setAlpha:"), (CGFloat)0.0);
            }
        });
    }
    Class set_cls = objc_lookUpClass("AVCapturePhotoSettings");
    if (!set_cls) {
        return;
    }
    id settings = ((id(*)(Class, SEL))objc_msgSend)(set_cls, sel_registerName("photoSettings"));
    ((void(*)(id, SEL, id, id))objc_msgSend)(
        g_zscam.photo_out, sel_registerName("capturePhotoWithSettings:delegate:"), settings, self);
}

static void zscam_photo_done(id self, SEL _cmd, id output, id photo, id err) {
    (void)self; (void)_cmd; (void)output; (void)err;
    if (!photo) {
        return;
    }
    id data = ((id(*)(id, SEL))objc_msgSend)(photo, sel_registerName("fileDataRepresentation"));
    unsigned long len = data ? ((unsigned long(*)(id, SEL))objc_msgSend)(data, sel_registerName("length")) : 0ul;
    if (len > 1024ul) {
        Class im_cls = objc_lookUpClass("UIImage");
        id img = im_cls ? ((id(*)(Class, SEL, id))objc_msgSend)(im_cls, sel_registerName("imageWithData:"), data) : nil;
        typedef void (*SaveFn)(id, id, SEL, void *);
        SaveFn save_fn = (SaveFn)dlsym(RTLD_DEFAULT, "UIImageWriteToSavedPhotosAlbum");
        if (img && g_zscam.thumb_view) {
            ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.thumb_view, sel_registerName("setImage:"), img);
        }
        if (img && save_fn) {
            save_fn(img, nil, NULL, NULL);
        }
        g_zscam.saved_count++;
        zscam_update_ui();
        fprintf(stderr, "ZIZHAN_STOCK_CAMERA: PHOTO saved=%luB lens=%d count=%u\n",
                len, g_zscam.active_tag, g_zscam.saved_count);
        fflush(stderr);
    }
}

static void zscam_meta_done(id self, SEL _cmd, id output, id objs, id conn) {
    (void)self; (void)_cmd; (void)output; (void)conn;
    if (!objs || !g_zscam.qr_label) {
        return;
    }
    unsigned long cnt = ((unsigned long(*)(id, SEL))objc_msgSend)(objs, sel_registerName("count"));
    if (cnt == 0ul) {
        return;
    }
    id first = ((id(*)(id, SEL, unsigned long))objc_msgSend)(objs, sel_registerName("objectAtIndex:"), 0ul);
    if (!first || !((BOOL(*)(id, SEL, SEL))objc_msgSend)(
            first, sel_registerName("respondsToSelector:"), sel_registerName("stringValue"))) {
        return;
    }
    id val = ((id(*)(id, SEL))objc_msgSend)(first, sel_registerName("stringValue"));
    if (!val) {
        return;
    }
    const char *utf8 = ((const char *(*)(id, SEL))objc_msgSend)(val, sel_registerName("UTF8String"));
    if (utf8 && utf8[0]) {
        char buf[160];
        snprintf(buf, sizeof(buf), "二维码: %.120s", utf8);
        ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.qr_label, sel_registerName("setText:"), zscam_nsstr(buf));
        ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.qr_label, sel_registerName("setHidden:"), NO);
        g_zscam.qr_count++;
    }
}

static Class zscam_register_vc_class(void) {
    Class existing = objc_lookUpClass("ZizhanStockCameraViewController");
    if (existing) {
        return existing;
    }
    Class super_cls = objc_lookUpClass("UIViewController");
    if (!super_cls) {
        return Nil;
    }
    Class cls = objc_allocateClassPair(super_cls, "ZizhanStockCameraViewController", 0);
    if (!cls) {
        return Nil;
    }
    class_addMethod(cls, sel_registerName("viewDidLoad"), (IMP)zscam_vc_viewDidLoad, "v@:");
    class_addMethod(cls, sel_registerName("viewDidLayoutSubviews"), (IMP)zscam_vc_layout, "v@:");
    class_addMethod(cls, sel_registerName("zscamOnLens:"), (IMP)zscam_on_lens, "v@:@");
    class_addMethod(cls, sel_registerName("zscamOnAf"), (IMP)zscam_on_af, "v@:");
    class_addMethod(cls, sel_registerName("zscamOnShutter"), (IMP)zscam_on_shutter, "v@:");
    class_addMethod(cls, sel_registerName("captureOutput:didFinishProcessingPhoto:error:"),
                    (IMP)zscam_photo_done, "v@:@@@");
    class_addMethod(cls, sel_registerName("captureOutput:didOutputMetadataObjects:fromConnection:"),
                    (IMP)zscam_meta_done, "v@:@@@");
    objc_registerClassPair(cls);
    return cls;
}

static void zscam_noop_preheat(id self, SEL _cmd) {
    (void)self;
    (void)_cmd;
}

static BOOL zscam_app_will_finish(id self, SEL _cmd, id app, id opts) {
    (void)self; (void)_cmd; (void)app; (void)opts;
    return YES;
}

static BOOL zscam_app_did_finish(id self, SEL _cmd, id app, id opts) {
    (void)_cmd; (void)app; (void)opts;
    Class win_cls = objc_lookUpClass("UIWindow");
    Class scr_cls = objc_lookUpClass("UIScreen");
    Class vc_cls  = zscam_register_vc_class();
    if (!win_cls || !scr_cls || !vc_cls) {
        return YES;
    }
    id scr = ((id(*)(Class, SEL))objc_msgSend)(scr_cls, sel_registerName("mainScreen"));
    CGRect bounds = ((CGRect(*)(id, SEL))objc_msgSend)(scr, sel_registerName("bounds"));
    g_zscam.window = ((id(*)(id, SEL, CGRect))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(win_cls, sel_registerName("alloc")),
        sel_registerName("initWithFrame:"), bounds);
    g_zscam.vc = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(vc_cls, sel_registerName("alloc")),
        sel_registerName("init"));
    ((void(*)(id, SEL, id))objc_msgSend)(
        g_zscam.window, sel_registerName("setRootViewController:"), g_zscam.vc);
    Ivar win_ivar = class_getInstanceVariable(object_getClass(self), "_window");
    if (win_ivar) {
        object_setIvar(self, win_ivar, g_zscam.window);
    }
    ((void(*)(id, SEL))objc_msgSend)(g_zscam.window, sel_registerName("makeKeyAndVisible"));
    fprintf(stderr, "ZIZHAN_STOCK_CAMERA: mounted UIKit viewfinder %.0fx%.0f\n",
            (double)bounds.size.width, (double)bounds.size.height);
    fflush(stderr);
    return YES;
}

static id zscam_app_window(id self, SEL _cmd) {
    (void)self;
    (void)_cmd;
    return g_zscam.window;
}

static void zscam_app_active(id self, SEL _cmd, id app) {
    (void)self; (void)_cmd; (void)app;
    g_zscam.running_desired = true;
    if (g_zscam.session && !((BOOL(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("isRunning"))) {
        ((void(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("startRunning"));
    }
}

static void zscam_app_background(id self, SEL _cmd, id app) {
    (void)self; (void)_cmd; (void)app;
    g_zscam.running_desired = false;
    if (g_zscam.session && ((BOOL(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("isRunning"))) {
        ((void(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("stopRunning"));
    }
}

static void zscam_app_noop(id self, SEL _cmd, id app) {
    (void)self; (void)_cmd; (void)app;
}

static unsigned long zscam_app_orientations(id self, SEL _cmd, id app, id win) {
    (void)self; (void)_cmd; (void)app; (void)win;
    return 30ul; /* UIInterfaceOrientationMaskAll */
}

static void zizhan_stock_camera_install(const char *progname, bool disabled) {
    if (g_zscam.installed || disabled || !progname || strcmp(progname, "Camera") != 0) {
        return;
    }
    Class eng = objc_lookUpClass("CAMCaptureEngine");
    Class del = objc_lookUpClass("CAMApplicationDelegate");
    if (!del) {
        return;
    }
    if (eng) {
        Class eng_meta = object_getClass((id)eng);
        if (eng_meta) {
            class_replaceMethod(eng_meta, sel_registerName("preheatCaptureResources"),
                                (IMP)zscam_noop_preheat, "v@:");
        }
    }
    class_replaceMethod(del, sel_registerName("application:willFinishLaunchingWithOptions:"),
                        (IMP)zscam_app_will_finish, "B@:@@");
    class_replaceMethod(del, sel_registerName("application:didFinishLaunchingWithOptions:"),
                        (IMP)zscam_app_did_finish, "B@:@@");
    class_replaceMethod(del, sel_registerName("applicationDidBecomeActive:"),
                        (IMP)zscam_app_active, "v@:@");
    class_replaceMethod(del, sel_registerName("applicationWillEnterForeground:"),
                        (IMP)zscam_app_active, "v@:@");
    class_replaceMethod(del, sel_registerName("applicationDidEnterBackground:"),
                        (IMP)zscam_app_background, "v@:@");
    class_replaceMethod(del, sel_registerName("applicationWillTerminate:"),
                        (IMP)zscam_app_background, "v@:@");
    class_replaceMethod(del, sel_registerName("applicationWillResignActive:"),
                        (IMP)zscam_app_noop, "v@:@");
    class_replaceMethod(del, sel_registerName("window"),
                        (IMP)zscam_app_window, "@@:");
    class_replaceMethod(del, sel_registerName("application:supportedInterfaceOrientationsForWindow:"),
                        (IMP)zscam_app_orientations, "Q@:@@");
    g_zscam.installed = true;
    fprintf(stderr, "Pong UI18: 22H374 stock Camera.app UIKit viewfinder takeover installed\n");
    fflush(stderr);
}

static bool g_zscam_disabled;
static const char *g_zscam_progname;

static void zizhan_stock_camera_image(const struct mach_header *header, intptr_t slide) {
    (void)header;
    (void)slide;
    if (!g_zscam.installed && !g_zscam_disabled && g_zscam_progname) {
        zizhan_stock_camera_install(g_zscam_progname, false);
    }
}

#endif /* ZIZHAN_STOCK_CAMERA18_H */
