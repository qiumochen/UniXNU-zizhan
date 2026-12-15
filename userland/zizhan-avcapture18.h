/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Track 3B (CAM-02): System-level iPadOS 18 (22H374) AVCaptureSession runtime bridge.
 * Connects AVCaptureDevice / AVCaptureDeviceDiscoverySession / AVCaptureDeviceInput /
 * AVCaptureSession / AVCaptureVideoPreviewLayer / AVCaptureVideoDataOutput /
 * AVCapturePhotoOutput / AVCapturePhotoSettings / AVCaptureMetadataOutput (QR barcode scanning
 * via CIDetectorTypeQRCode) directly to the kernel camera frame/lease sysctls
 * (kern.zizhan_cam_ctrl & kern.zizhan_cam_frame).
 *
 * Every bridged AVFCapture object uses clean NSObject / CALayer init+dealloc implementations so
 * uninitialized AVFCapture _internal pointers and absent cameracaptured/FigCapture XPC endpoints
 * are never dereferenced. Works across system apps (Camera, FaceTime, MobileSafari) and
 * containerized 4K/16K third-party .ipa apps. Opt-out via zizhan_avcapture=0. */
#ifndef ZIZHAN_AVCAPTURE18_H
#define ZIZHAN_AVCAPTURE18_H

#include <CoreFoundation/CoreFoundation.h>
#include <CoreGraphics/CoreGraphics.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <time.h>
#include "zizhan-cam-proto.h"
#include "zizhan-cam-metal-isp.h"
#include "zizhan-cam-metal-isp-lib.h"

#if !__has_feature(objc_arc)
OBJC_EXPORT id objc_loadWeakRetained(id *location);
OBJC_EXPORT void objc_destroyWeak(id *location);
OBJC_EXPORT void *objc_autoreleasePoolPush(void);
OBJC_EXPORT void objc_autoreleasePoolPop(void *pool);
#endif

/* Lazy dynamic bindings for ImageIO / CoreVideo / CoreMedia so system daemons loading
 * libpong-ui18.dylib (installd, lsd, pkd, usermanagerd) incur zero extra dylib links. */
typedef struct __CVBuffer *ZCamCVPixelBufferRef;
typedef const struct opaqueCMFormatDescription *ZCamCMVideoFormatDescRef;
typedef struct opaqueCMSampleBuffer *ZCamCMSampleBufferRef;
typedef struct { int64_t value; int32_t timescale; uint32_t flags; int64_t epoch; } ZCamCMTime;
typedef struct { ZCamCMTime duration; ZCamCMTime presentationTimeStamp; ZCamCMTime decodeTimeStamp; } ZCamCMSampleTimingInfo;

static CFTypeRef (*p_CGImageDestinationCreateWithData)(CFMutableDataRef, CFStringRef, size_t, CFDictionaryRef);
static void (*p_CGImageDestinationAddImage)(CFTypeRef, CGImageRef, CFDictionaryRef);
static bool (*p_CGImageDestinationFinalize)(CFTypeRef);
static int (*p_CVPixelBufferCreate)(CFAllocatorRef, size_t, size_t, uint32_t, CFDictionaryRef, ZCamCVPixelBufferRef *);
static int (*p_CVPixelBufferLockBaseAddress)(ZCamCVPixelBufferRef, uint64_t);
static int (*p_CVPixelBufferUnlockBaseAddress)(ZCamCVPixelBufferRef, uint64_t);
static void *(*p_CVPixelBufferGetBaseAddress)(ZCamCVPixelBufferRef);
static size_t (*p_CVPixelBufferGetBytesPerRow)(ZCamCVPixelBufferRef);
static int (*p_CMVideoFormatDescriptionCreateForImageBuffer)(CFAllocatorRef, ZCamCVPixelBufferRef, ZCamCMVideoFormatDescRef *);
static int (*p_CMSampleBufferCreateReadyWithImageBuffer)(CFAllocatorRef, ZCamCVPixelBufferRef, ZCamCMVideoFormatDescRef, const ZCamCMSampleTimingInfo *, ZCamCMSampleBufferRef *);

static void zcam_resolve_media_syms(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        void *iio = dlopen("/System/Library/Frameworks/ImageIO.framework/ImageIO", RTLD_LAZY);
        if (iio) {
            p_CGImageDestinationCreateWithData = dlsym(iio, "CGImageDestinationCreateWithData");
            p_CGImageDestinationAddImage       = dlsym(iio, "CGImageDestinationAddImage");
            p_CGImageDestinationFinalize       = dlsym(iio, "CGImageDestinationFinalize");
        }
        void *cv = dlopen("/System/Library/Frameworks/CoreVideo.framework/CoreVideo", RTLD_LAZY);
        if (cv) {
            p_CVPixelBufferCreate            = dlsym(cv, "CVPixelBufferCreate");
            p_CVPixelBufferLockBaseAddress   = dlsym(cv, "CVPixelBufferLockBaseAddress");
            p_CVPixelBufferUnlockBaseAddress = dlsym(cv, "CVPixelBufferUnlockBaseAddress");
            p_CVPixelBufferGetBaseAddress    = dlsym(cv, "CVPixelBufferGetBaseAddress");
            p_CVPixelBufferGetBytesPerRow    = dlsym(cv, "CVPixelBufferGetBytesPerRow");
        }
        void *cm = dlopen("/System/Library/Frameworks/CoreMedia.framework/CoreMedia", RTLD_LAZY);
        if (cm) {
            p_CMVideoFormatDescriptionCreateForImageBuffer = dlsym(cm, "CMVideoFormatDescriptionCreateForImageBuffer");
            p_CMSampleBufferCreateReadyWithImageBuffer     = dlsym(cm, "CMSampleBufferCreateReadyWithImageBuffer");
        }
    });
}

static bool avcap_policy_installed;
static bool ci_sw_policy_installed;
static Class gZizhanCamDeviceCls;
static Class gZizhanCamInputCls;
static Class gZizhanCamPhotoCls;
static Class gZizhanCamPhotoSettingsCls;
static Class gZizhanCamQrMetaCls;
static Class gZizhanPreviewLayerCls;
static Class gOrigPrevCls;
static id gBackDeviceSingleton;
static id gUltraDeviceSingleton;
static id gFrontDeviceSingleton;
static IMP gOrigCiInitOpts;
static int (*p_CIMetalDeviceIsSupported)(void);
static void (*p_CIObjectUnref)(void *);

static char kKeyDevPos;
static char kKeyInputDev;
static char kKeySessionState;
static char kKeyPreviewSession;
static char kKeyPreviewGravity;
static char kKeyPreviewRotState;
static char kKeyVoutState;
static char kKeyVoutSettings;
static char kKeyMoutState;
static char kKeyPhotoJpeg;
static char kKeyPhotoCgImg;
static char kKeyQrString;
static char kKeyQrBounds;

#define ZIZHAN_CAM_MAX_PREVIEW_LAYERS 16u

typedef struct {
    int running;
    int position; /* 1 = back, 2 = front, 4 = ultrawide */
    uint32_t last_seq;
    uint32_t frames_delivered;
    uint64_t last_lease_ns;
    CGImageRef last_preview_cgimg;
    int last_preview_pos;
    uint64_t last_preview_ns;
    pthread_mutex_t state_lock;
    dispatch_queue_t queue;
    dispatch_source_t timer;
    CFMutableArrayRef inputs;
    CFMutableArrayRef outputs;
    id preview_layers[ZIZHAN_CAM_MAX_PREVIEW_LAYERS]; /* zeroing weak slots via objc_storeWeak */
    uint8_t preview_layer_used[ZIZHAN_CAM_MAX_PREVIEW_LAYERS];
    uint8_t *frame_buf;
    id ci_context;
    id qr_detector;
} ZizhanSessionCtx;

static pthread_mutex_t gAvCapSwizzleLock = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t gAvCapDevLock = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t gWeakAssocLock = PTHREAD_MUTEX_INITIALIZER;
static Class gZizhanWeakBoxCls;
static ptrdiff_t gZizhanWeakBoxTargetOff;

static IMP gNsObjectInitImp;
static IMP gNsObjectDeallocImp;
static IMP gNsObjectDescImp;
static IMP gNsObjectIsKindImp;
static IMP gCaLayerInitImp;
static IMP gCaLayerDeallocImp;
static IMP gCaLayerSetFrameImp;
static IMP gCaLayerSetAffineImp;

typedef struct {
    CGRect client_rect;
    int has_client_rect;
    int geom_applied;
    int last_turns;
    int in_internal;
} ZCamPreviewGeom;

static IMP gOrigAuthStatus;
static IMP gOrigReqAccess;
static IMP gOrigDefaultDev3;
static IMP gOrigDefaultDev1;
static IMP gOrigDevicesMedia;
static IMP gOrigDevicesAll;
static IMP gOrigDevWithUid;
static IMP gOrigDiscDevices;
static IMP gOrigInputClsCreate;
static IMP gOrigInputInit;

static void zizhan_ci_sw_policy(void);

static id zcam_create_sw_cicontext(id self_alloc, id opts) {
    Class ciCls = objc_lookUpClass("CIContext");
    Class nsoCls = objc_lookUpClass("NSObject");
    IMP initImp = gNsObjectInitImp ? gNsObjectInitImp
                  : (nsoCls ? class_getMethodImplementation(nsoCls, sel_registerName("init")) : NULL);
    if (!ciCls || !initImp) return nil;
    id obj = self_alloc ? self_alloc : ((id(*)(Class, SEL))objc_msgSend)(ciCls, sel_registerName("alloc"));
    obj = ((id(*)(id, SEL))initImp)(obj, sel_registerName("init"));
    if (!obj) return nil;
    void *rep = ((void *(*)(Class, SEL, id))objc_msgSend)(
        ciCls, sel_registerName("internalSWContextWithOptions:"), opts);
    if (!rep) {
        ((void(*)(id, SEL))objc_msgSend)(obj, sel_registerName("release"));
        return nil;
    }
    obj = ((id(*)(id, SEL, void *))objc_msgSend)(
        obj, sel_registerName("_initWithInternalRepresentation:"), rep);
    if (p_CIObjectUnref) p_CIObjectUnref(rep);
    return obj;
}

static id zcam_cicontext_init_opts(id self, SEL _cmd, id opts) {
    if (p_CIMetalDeviceIsSupported && p_CIMetalDeviceIsSupported()) {
        return gOrigCiInitOpts ? ((id(*)(id, SEL, id))gOrigCiInitOpts)(self, _cmd, opts) : nil;
    }
    return zcam_create_sw_cicontext(self, opts);
}

static void zizhan_ci_sw_policy(void) {
    pthread_mutex_lock(&gAvCapSwizzleLock);
    if (ci_sw_policy_installed || boot_option("zizhan_avcapture=0")) {
        pthread_mutex_unlock(&gAvCapSwizzleLock);
        return;
    }
    Class ciCls = objc_lookUpClass("CIContext");
    if (!ciCls) {
        pthread_mutex_unlock(&gAvCapSwizzleLock);
        return;
    }
    void *ciHdl = dlopen("/System/Library/Frameworks/CoreImage.framework/CoreImage", RTLD_LAZY | RTLD_NOLOAD);
    if (!ciHdl) {
        ciHdl = dlopen("/System/Library/Frameworks/CoreImage.framework/CoreImage", RTLD_LAZY);
    }
    if (ciHdl) {
        p_CIMetalDeviceIsSupported = (int(*)(void))dlsym(ciHdl, "_CIMetalDeviceIsSupported");
        p_CIObjectUnref = (void(*)(void *))dlsym(ciHdl, "_ZNK2CI6Object5unrefEv");
    }
    Method m = class_getInstanceMethod(ciCls, sel_registerName("initWithOptions:"));
    if (m) {
        gOrigCiInitOpts = method_setImplementation(m, (IMP)zcam_cicontext_init_opts);
        ci_sw_policy_installed = true;
    }
    pthread_mutex_unlock(&gAvCapSwizzleLock);
}

static id zizhan_nsstr(const char *s) {
    Class cls = objc_lookUpClass("NSString");
    return (cls && s) ? ((id(*)(Class, SEL, const char *))objc_msgSend)(
        cls, sel_registerName("stringWithUTF8String:"), s) : nil;
}

static bool zizhan_is_video_media(id mediaType) {
    if (!mediaType) return true;
    const char *u = ((const char *(*)(id, SEL))objc_msgSend)(mediaType, sel_registerName("UTF8String"));
    return u && (!strcmp(u, "vide") || !strcmp(u, "muxx"));
}

static int zizhan_cam_ctl_write(int cmd) {
    return sysctlbyname("kern.zizhan_cam_ctrl", NULL, NULL, &cmd, sizeof(cmd));
}

static int zizhan_cam_ctl_query(void) {
    int out = 0;
    size_t out_sz = sizeof(out);
    if (sysctlbyname("kern.zizhan_cam_ctrl", &out, &out_sz, NULL, 0) == 0) {
        return out;
    }
    return 0;
}

static id zcam_nsobj_init(id self, SEL _cmd) {
    return gNsObjectInitImp ? ((id(*)(id, SEL))gNsObjectInitImp)(self, _cmd) : self;
}

static void zcam_nsobj_dealloc(id self, SEL _cmd) {
    if (gNsObjectDeallocImp) ((void(*)(id, SEL))gNsObjectDeallocImp)(self, _cmd);
}

/* --- Virtual AVCaptureDevice subclass --- */
static id zcam_dev_unique_id(id self, SEL _cmd) {
    (void)_cmd;
    long pos = (long)(intptr_t)objc_getAssociatedObject(self, &kKeyDevPos);
    if (pos == 2) return zizhan_nsstr("com.zizhan.camera.front");
    if (pos == 4) return zizhan_nsstr("com.zizhan.camera.ultrawide");
    return zizhan_nsstr("com.zizhan.camera.back");
}
static id zcam_dev_model_id(id self, SEL _cmd) { (void)self; (void)_cmd; return zizhan_nsstr("Xiaomi MIX Fold 2 Camera"); }
static id zcam_dev_manufacturer(id self, SEL _cmd) { (void)self; (void)_cmd; return zizhan_nsstr("Xiaomi / UniXNU"); }
static id zcam_dev_localized_name(id self, SEL _cmd) {
    (void)_cmd;
    long pos = (long)(intptr_t)objc_getAssociatedObject(self, &kKeyDevPos);
    if (pos == 2) return zizhan_nsstr("Front Camera (IMX596)");
    if (pos == 4) return zizhan_nsstr("Back Ultra-Wide 0.6x (OV13B10)");
    return zizhan_nsstr("Back Camera 1x (IMX766 50MP)");
}
static long zcam_dev_position(id self, SEL _cmd) {
    (void)_cmd;
    long pos = (long)(intptr_t)objc_getAssociatedObject(self, &kKeyDevPos);
    return pos == 2 ? 2 : 1;
}
static id zcam_dev_type(id self, SEL _cmd) {
    (void)_cmd;
    long pos = (long)(intptr_t)objc_getAssociatedObject(self, &kKeyDevPos);
    if (pos == 4) return zizhan_nsstr("AVCaptureDeviceTypeBuiltInUltraWideCamera");
    return zizhan_nsstr("AVCaptureDeviceTypeBuiltInWideAngleCamera");
}
static BOOL zcam_dev_yes(id self, SEL _cmd) { (void)self; (void)_cmd; return YES; }
static BOOL zcam_dev_no(id self, SEL _cmd) { (void)self; (void)_cmd; return NO; }
static BOOL zcam_dev_no_arg(id self, SEL _cmd, long mode) { (void)self; (void)_cmd; (void)mode; return NO; }
static BOOL zcam_dev_focus_sup(id self, SEL _cmd, long mode) {
    (void)_cmd;
    long pos = (long)(intptr_t)objc_getAssociatedObject(self, &kKeyDevPos);
    return (pos == 1 && mode >= 0 && mode <= 2) ? YES : (mode == 0 ? YES : NO);
}
static BOOL zcam_dev_focus_poi_sup(id self, SEL _cmd) {
    (void)_cmd;
    long pos = (long)(intptr_t)objc_getAssociatedObject(self, &kKeyDevPos);
    return pos == 1 ? YES : NO;
}
static long zcam_dev_focus_mode(id self, SEL _cmd) {
    (void)_cmd;
    long pos = (long)(intptr_t)objc_getAssociatedObject(self, &kKeyDevPos);
    return pos == 1 ? 2 : 0;
}
static void zcam_dev_set_focus_mode(id self, SEL _cmd, long mode) {
    (void)_cmd;
    long pos = (long)(intptr_t)objc_getAssociatedObject(self, &kKeyDevPos);
    if (pos == 1 && mode != 0) (void)zizhan_cam_ctl_write(ZIZHAN_CAM_CMD_AF);
}
static void zcam_dev_set_focus_poi(id self, SEL _cmd, CGPoint pt) {
    (void)_cmd; (void)pt;
    long pos = (long)(intptr_t)objc_getAssociatedObject(self, &kKeyDevPos);
    if (pos == 1) (void)zizhan_cam_ctl_write(ZIZHAN_CAM_CMD_AF);
}
static BOOL zcam_dev_has_media(id self, SEL _cmd, id media) { (void)self; (void)_cmd; return zizhan_is_video_media(media); }
static BOOL zcam_dev_lock_cfg(id self, SEL _cmd, id *err) { (void)self; (void)_cmd; if (err) *err = nil; return YES; }
static void zcam_dev_noop(id self, SEL _cmd) { (void)self; (void)_cmd; }
static void zcam_dev_noop_long(id self, SEL _cmd, long v) { (void)self; (void)_cmd; (void)v; }
static void zcam_dev_noop_bool(id self, SEL _cmd, BOOL b) { (void)self; (void)_cmd; (void)b; }
static id zcam_dev_empty_array(id self, SEL _cmd) {
    (void)self; (void)_cmd;
    Class a = objc_lookUpClass("NSArray");
    return a ? ((id(*)(Class, SEL))objc_msgSend)(a, sel_registerName("array")) : nil;
}
static double zcam_dev_zoom_one(id self, SEL _cmd) { (void)self; (void)_cmd; return 1.0; }

static void zizhan_ensure_devices(void) {
    pthread_mutex_lock(&gAvCapDevLock);
    if (!gZizhanCamDeviceCls || !gNsObjectInitImp) {
        pthread_mutex_unlock(&gAvCapDevLock);
        return;
    }
    if (!gBackDeviceSingleton) {
        id b = ((id(*)(Class, SEL))objc_msgSend)(gZizhanCamDeviceCls, sel_registerName("alloc"));
        b = ((id(*)(id, SEL))gNsObjectInitImp)(b, sel_registerName("init"));
        objc_setAssociatedObject(b, &kKeyDevPos, (id)(intptr_t)1, OBJC_ASSOCIATION_ASSIGN);
        gBackDeviceSingleton = b;
    }
    if (!gUltraDeviceSingleton) {
        id u = ((id(*)(Class, SEL))objc_msgSend)(gZizhanCamDeviceCls, sel_registerName("alloc"));
        u = ((id(*)(id, SEL))gNsObjectInitImp)(u, sel_registerName("init"));
        objc_setAssociatedObject(u, &kKeyDevPos, (id)(intptr_t)4, OBJC_ASSOCIATION_ASSIGN);
        gUltraDeviceSingleton = u;
    }
    if (!gFrontDeviceSingleton) {
        id f = ((id(*)(Class, SEL))objc_msgSend)(gZizhanCamDeviceCls, sel_registerName("alloc"));
        f = ((id(*)(id, SEL))gNsObjectInitImp)(f, sel_registerName("init"));
        objc_setAssociatedObject(f, &kKeyDevPos, (id)(intptr_t)2, OBJC_ASSOCIATION_ASSIGN);
        gFrontDeviceSingleton = f;
    }
    pthread_mutex_unlock(&gAvCapDevLock);
}

static long zcam_cls_auth_status(id cls, SEL _cmd, id media) {
    if (zizhan_is_video_media(media)) return 3; /* AVAuthorizationStatusAuthorized */
    return gOrigAuthStatus ? ((long(*)(id, SEL, id))gOrigAuthStatus)(cls, _cmd, media) : 3;
}

static void zcam_cls_req_access(id cls, SEL _cmd, id media, void (^handler)(BOOL)) {
    if (zizhan_is_video_media(media)) {
        if (handler) handler(YES);
        return;
    }
    if (gOrigReqAccess) ((void(*)(id, SEL, id, void (^)(BOOL)))gOrigReqAccess)(cls, _cmd, media, handler);
    else if (handler) handler(YES);
}

static id zcam_cls_default_dev3(id cls, SEL _cmd, id dtype, id media, long pos) {
    if (zizhan_is_video_media(media)) {
        zizhan_ensure_devices();
        const char *dt = dtype ? ((const char *(*)(id, SEL))objc_msgSend)(dtype, sel_registerName("UTF8String")) : NULL;
        if (dt && strstr(dt, "UltraWide")) return gUltraDeviceSingleton;
        return (pos == 2) ? gFrontDeviceSingleton : gBackDeviceSingleton;
    }
    return gOrigDefaultDev3 ? ((id(*)(id, SEL, id, id, long))gOrigDefaultDev3)(cls, _cmd, dtype, media, pos) : nil;
}

static id zcam_cls_default_dev1(id cls, SEL _cmd, id media) {
    if (zizhan_is_video_media(media)) {
        zizhan_ensure_devices();
        return gBackDeviceSingleton;
    }
    return gOrigDefaultDev1 ? ((id(*)(id, SEL, id))gOrigDefaultDev1)(cls, _cmd, media) : nil;
}

static id zcam_cls_devices_media(id cls, SEL _cmd, id media) {
    if (zizhan_is_video_media(media)) {
        zizhan_ensure_devices();
        Class arr = objc_lookUpClass("NSArray");
        const id objs[3] = {gBackDeviceSingleton, gUltraDeviceSingleton, gFrontDeviceSingleton};
        return arr ? ((id(*)(Class, SEL, const id *, unsigned long))objc_msgSend)(
            arr, sel_registerName("arrayWithObjects:count:"), objs, 3ul) : nil;
    }
    return gOrigDevicesMedia ? ((id(*)(id, SEL, id))gOrigDevicesMedia)(cls, _cmd, media) : nil;
}

static id zcam_cls_devices_all(id cls, SEL _cmd) {
    (void)cls; (void)_cmd;
    zizhan_ensure_devices();
    Class arr = objc_lookUpClass("NSArray");
    const id objs[3] = {gBackDeviceSingleton, gUltraDeviceSingleton, gFrontDeviceSingleton};
    return arr ? ((id(*)(Class, SEL, const id *, unsigned long))objc_msgSend)(
        arr, sel_registerName("arrayWithObjects:count:"), objs, 3ul) : nil;
}

static id zcam_cls_dev_with_uid(id cls, SEL _cmd, id uid) {
    if (uid) {
        const char *u = ((const char *(*)(id, SEL))objc_msgSend)(uid, sel_registerName("UTF8String"));
        if (u && !strcmp(u, "com.zizhan.camera.front"))     { zizhan_ensure_devices(); return gFrontDeviceSingleton; }
        if (u && !strcmp(u, "com.zizhan.camera.ultrawide")) { zizhan_ensure_devices(); return gUltraDeviceSingleton; }
        if (u && !strcmp(u, "com.zizhan.camera.back"))      { zizhan_ensure_devices(); return gBackDeviceSingleton; }
    }
    return gOrigDevWithUid ? ((id(*)(id, SEL, id))gOrigDevWithUid)(cls, _cmd, uid) : nil;
}

static id zcam_disc_devices(id self, SEL _cmd) {
    id orig = gOrigDiscDevices ? ((id(*)(id, SEL))gOrigDiscDevices)(self, _cmd) : nil;
    if (orig && ((unsigned long(*)(id, SEL))objc_msgSend)(orig, sel_registerName("count")) > 0) return orig;
    zizhan_ensure_devices();
    Class arr = objc_lookUpClass("NSArray");
    const id objs[3] = {gBackDeviceSingleton, gUltraDeviceSingleton, gFrontDeviceSingleton};
    return arr ? ((id(*)(Class, SEL, const id *, unsigned long))objc_msgSend)(
        arr, sel_registerName("arrayWithObjects:count:"), objs, 3ul) : orig;
}

/* --- Virtual AVCaptureDeviceInput subclass --- */
static id zcam_input_device(id self, SEL _cmd) { (void)_cmd; return objc_getAssociatedObject(self, &kKeyInputDev); }
static id zcam_input_nil(id self, SEL _cmd) { (void)self; (void)_cmd; return nil; }

static id zcam_make_input(id dev) {
    if (!gZizhanCamInputCls || !gNsObjectInitImp) return nil;
    id inp = ((id(*)(Class, SEL))objc_msgSend)(gZizhanCamInputCls, sel_registerName("alloc"));
    inp = ((id(*)(id, SEL))gNsObjectInitImp)(inp, sel_registerName("init"));
    objc_setAssociatedObject(inp, &kKeyInputDev, dev, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    return inp;
}

static id zcam_input_cls_create(id cls, SEL _cmd, id dev, id *err) {
    if (dev && object_getClass(dev) == gZizhanCamDeviceCls) {
        if (err) *err = nil;
        id inp = zcam_make_input(dev);
        return inp ? ((id(*)(id, SEL))objc_msgSend)(inp, sel_registerName("autorelease")) : nil;
    }
    return gOrigInputClsCreate ? ((id(*)(id, SEL, id, id *))gOrigInputClsCreate)(cls, _cmd, dev, err) : nil;
}

static id zcam_input_init(id self, SEL _cmd, id dev, id *err) {
    if (dev && object_getClass(dev) == gZizhanCamDeviceCls && gZizhanCamInputCls && gNsObjectInitImp) {
        if (err) *err = nil;
        object_setClass(self, gZizhanCamInputCls);
        self = ((id(*)(id, SEL))gNsObjectInitImp)(self, sel_registerName("init"));
        objc_setAssociatedObject(self, &kKeyInputDev, dev, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
        return self;
    }
    return gOrigInputInit ? ((id(*)(id, SEL, id, id *))gOrigInputInit)(self, _cmd, dev, err) : nil;
}

/* --- Virtual AVCapturePhoto, AVCapturePhotoSettings & AVMetadataMachineReadableCodeObject --- */
static id zcam_photo_file_data(id self, SEL _cmd) { (void)_cmd; return objc_getAssociatedObject(self, &kKeyPhotoJpeg); }
static CGImageRef zcam_photo_cgimage(id self, SEL _cmd) {
    (void)_cmd;
    return (CGImageRef)objc_getAssociatedObject(self, &kKeyPhotoCgImg);
}

static id zcam_ps_make(id cls, SEL _cmd) {
    (void)cls; (void)_cmd;
    if (!gZizhanCamPhotoSettingsCls || !gNsObjectInitImp) return nil;
    id s = ((id(*)(Class, SEL))objc_msgSend)(gZizhanCamPhotoSettingsCls, sel_registerName("alloc"));
    s = ((id(*)(id, SEL))gNsObjectInitImp)(s, sel_registerName("init"));
    return s ? ((id(*)(id, SEL))objc_msgSend)(s, sel_registerName("autorelease")) : nil;
}
static id zcam_ps_make_arg(id cls, SEL _cmd, id fmt) { (void)fmt; return zcam_ps_make(cls, _cmd); }
static long long zcam_ps_uid(id self, SEL _cmd) {
    (void)self; (void)_cmd;
    static volatile int64_t gUid = 100;
    return __atomic_add_fetch(&gUid, 1, __ATOMIC_RELAXED);
}

static id zcam_qr_type(id self, SEL _cmd) { (void)self; (void)_cmd; return zizhan_nsstr("org.iso.QRCode"); }
static id zcam_qr_string(id self, SEL _cmd) { (void)_cmd; return objc_getAssociatedObject(self, &kKeyQrString); }
static id zcam_box_cgrect(CGRect r) {
    Class dataCls = objc_lookUpClass("NSData");
    if (!dataCls) {
        return nil;
    }
    return ((id(*)(Class, SEL, const void *, unsigned long))objc_msgSend)(
        dataCls, sel_registerName("dataWithBytes:length:"), &r, (unsigned long)sizeof(CGRect));
}

static inline CGRect zcam_sanitize_rect(CGRect r) {
    /* DU-477: Guard both normalized [0,1] and transformed layer-point CGRects against
     * NaN / negative extents without clobbering pixel-space preview-layer coordinates. */
    double x = (r.origin.x == r.origin.x) ? r.origin.x : 0.0;
    double y = (r.origin.y == r.origin.y) ? r.origin.y : 0.0;
    double w = (r.size.width == r.size.width && r.size.width >= 0.0) ? r.size.width : 0.0;
    double h = (r.size.height == r.size.height && r.size.height >= 0.0) ? r.size.height : 0.0;
    return CGRectMake(x, y, w, h);
}

static inline CGRect zcam_clamp_norm_rect(CGRect r) {
    /* DU-477: Clamp QR/metadata normalized bounding box strictly into [0, 1] x [0, 1]
     * and reject NaN/Inf/degenerate extents under 4-way rotation or front-camera mirror. */
    CGRect s = zcam_sanitize_rect(r);
    double x = s.origin.x;
    double y = s.origin.y;
    double w = s.size.width;
    double h = s.size.height;
    if (x < 0.0) { x = 0.0; }
    if (x > 1.0) { x = 1.0; }
    if (y < 0.0) { y = 0.0; }
    if (y > 1.0) { y = 1.0; }
    if (x + w > 1.0) { w = 1.0 - x; }
    if (y + h > 1.0) { h = 1.0 - y; }
    return CGRectMake(x, y, w, h);
}

static CGRect zcam_qr_bounds(id self, SEL _cmd) {
    (void)_cmd;
    id val = objc_getAssociatedObject(self, &kKeyQrBounds);
    if (val) {
        SEL sBytes = sel_registerName("bytes");
        SEL sLen = sel_registerName("length");
        if (((BOOL(*)(id, SEL, SEL))objc_msgSend)(val, sel_registerName("respondsToSelector:"), sBytes) &&
            ((BOOL(*)(id, SEL, SEL))objc_msgSend)(val, sel_registerName("respondsToSelector:"), sLen) &&
            ((unsigned long(*)(id, SEL))objc_msgSend)(val, sLen) == sizeof(CGRect)) {
            const void *p = ((const void *(*)(id, SEL))objc_msgSend)(val, sBytes);
            if (p) {
                CGRect r;
                memcpy(&r, p, sizeof(CGRect));
                return zcam_sanitize_rect(r);
            }
        }
        SEL sRectVal = sel_registerName("CGRectValue");
        if (((BOOL(*)(id, SEL, SEL))objc_msgSend)(val, sel_registerName("respondsToSelector:"), sRectVal)) {
            return zcam_sanitize_rect(((CGRect(*)(id, SEL))objc_msgSend)(val, sRectVal));
        }
    }
    return CGRectMake(0.65, 0.60, 0.30, 0.35);
}

/* --- Session Context & 20 fps Frame Pump --- */
static ZizhanSessionCtx *zcam_get_sess_ctx(id session, bool create) {
    pthread_mutex_lock(&gAvCapSwizzleLock);
    id box = objc_getAssociatedObject(session, &kKeySessionState);
    if (box) {
        ZizhanSessionCtx *existing = (ZizhanSessionCtx *)((void *(*)(id, SEL))objc_msgSend)(box, sel_registerName("pointerValue"));
        pthread_mutex_unlock(&gAvCapSwizzleLock);
        return existing;
    }
    if (!create) {
        pthread_mutex_unlock(&gAvCapSwizzleLock);
        return NULL;
    }
    ZizhanSessionCtx *ctx = (ZizhanSessionCtx *)calloc(1, sizeof(ZizhanSessionCtx));
    if (!ctx) {
        pthread_mutex_unlock(&gAvCapSwizzleLock);
        return NULL;
    }
    pthread_mutex_init(&ctx->state_lock, NULL);
    ctx->position = 1;
    dispatch_queue_attr_t qattr = dispatch_queue_attr_make_with_autorelease_frequency(
        DISPATCH_QUEUE_SERIAL, DISPATCH_AUTORELEASE_FREQUENCY_WORK_ITEM);
    ctx->queue = dispatch_queue_create("com.zizhan.avcapture.pump", qattr);
    ctx->inputs = CFArrayCreateMutable(NULL, 0, &kCFTypeArrayCallBacks);
    ctx->outputs = CFArrayCreateMutable(NULL, 0, &kCFTypeArrayCallBacks);
    ctx->frame_buf = (uint8_t *)malloc(ZIZHAN_CAM_TOTAL_XL_BYTES);
    Class valCls = objc_lookUpClass("NSValue");
    id nsv = valCls ? ((id(*)(Class, SEL, const void *))objc_msgSend)(
        valCls, sel_registerName("valueWithPointer:"), ctx) : nil;
    if (!nsv) {
        if (ctx->outputs) {
            CFRelease(ctx->outputs);
        }
        if (ctx->inputs) {
            CFRelease(ctx->inputs);
        }
        if (ctx->queue) {
            dispatch_release(ctx->queue);
        }
        free(ctx->frame_buf);
        pthread_mutex_destroy(&ctx->state_lock);
        free(ctx);
        pthread_mutex_unlock(&gAvCapSwizzleLock);
        return NULL;
    }
    objc_setAssociatedObject(session, &kKeySessionState, nsv, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    pthread_mutex_unlock(&gAvCapSwizzleLock);
    return ctx;
}

static void zcam_weak_box_dealloc(id self, SEL _cmd) {
    if (gZizhanWeakBoxTargetOff > 0) {
        id *slot = (id *)((uint8_t *)self + gZizhanWeakBoxTargetOff);
        objc_destroyWeak(slot);
        *slot = nil;
    }
    Class nsoCls = objc_lookUpClass("NSObject");
    IMP deallocImp = gNsObjectDeallocImp ? gNsObjectDeallocImp
                     : (nsoCls ? class_getMethodImplementation(nsoCls, sel_registerName("dealloc")) : NULL);
    if (deallocImp) {
        ((void(*)(id, SEL))deallocImp)(self, _cmd);
    }
}

static Class zcam_ensure_weak_box_cls(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        Class nsoCls = objc_lookUpClass("NSObject");
        if (!nsoCls) {
            return;
        }
        Class c = objc_lookUpClass("PongZizhanWeakBox18");
        if (!c) {
            c = objc_allocateClassPair(nsoCls, "PongZizhanWeakBox18", 0);
            if (c) {
                (void)class_addIvar(c, "_weakTarget", sizeof(id),
                                    (uint8_t)__builtin_ctz(sizeof(id)), "@");
                class_addMethod(c, sel_registerName("dealloc"), (IMP)zcam_weak_box_dealloc, "v@:");
                objc_registerClassPair(c);
            }
        }
        if (c) {
            Ivar iv = class_getInstanceVariable(c, "_weakTarget");
            if (iv) {
                gZizhanWeakBoxTargetOff = ivar_getOffset(iv);
                gZizhanWeakBoxCls = c;
            }
        }
    });
    return gZizhanWeakBoxCls;
}

static void zcam_set_weak_assoc(id host, const void *key, id target) {
    if (!host) {
        return;
    }
    id newBox = nil;
    if (target) {
        Class boxCls = zcam_ensure_weak_box_cls();
        Class nsoCls = objc_lookUpClass("NSObject");
        IMP initImp = gNsObjectInitImp ? gNsObjectInitImp
                      : (nsoCls ? class_getMethodImplementation(nsoCls, sel_registerName("init")) : NULL);
        if (!boxCls || !initImp || gZizhanWeakBoxTargetOff <= 0) {
            return;
        }
        newBox = ((id(*)(Class, SEL))objc_msgSend)(boxCls, sel_registerName("alloc"));
        newBox = newBox ? ((id(*)(id, SEL))initImp)(newBox, sel_registerName("init")) : nil;
        if (!newBox) {
            return;
        }
        id *slot = (id *)((uint8_t *)newBox + gZizhanWeakBoxTargetOff);
        (void)objc_storeWeak(slot, target);
    }
    pthread_mutex_lock(&gWeakAssocLock);
    id oldBox = objc_getAssociatedObject(host, key);
    if (oldBox) {
        ((id(*)(id, SEL))objc_msgSend)(oldBox, sel_registerName("retain"));
    }
    objc_setAssociatedObject(host, key, newBox, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    pthread_mutex_unlock(&gWeakAssocLock);
    if (newBox) {
        ((void(*)(id, SEL))objc_msgSend)(newBox, sel_registerName("release"));
    }
    if (oldBox) {
        ((void(*)(id, SEL))objc_msgSend)(oldBox, sel_registerName("release"));
    }
}

static id zcam_load_weak_assoc_retained(id host, const void *key) {
    if (!host) {
        return nil;
    }
    pthread_mutex_lock(&gWeakAssocLock);
    id box = objc_getAssociatedObject(host, key);
    id target = nil;
    if (box && gZizhanWeakBoxCls && object_getClass(box) == gZizhanWeakBoxCls &&
        gZizhanWeakBoxTargetOff > 0) {
        id *slot = (id *)((uint8_t *)box + gZizhanWeakBoxTargetOff);
        target = objc_loadWeakRetained(slot);
    }
    pthread_mutex_unlock(&gWeakAssocLock);
    return target;
}

typedef struct {
    pthread_mutex_t lock;
    id delegate; /* zeroing weak slot via objc_storeWeak / objc_loadWeakRetained / objc_destroyWeak */
    dispatch_queue_t queue;
} ZizhanOutDelegate;

static ZizhanOutDelegate *zcam_out_del(id outObj, const void *key, bool create) {
    pthread_mutex_lock(&gAvCapSwizzleLock);
    id md = objc_getAssociatedObject(outObj, key);
    if (md) {
        ZizhanOutDelegate *existing = (ZizhanOutDelegate *)((void *(*)(id, SEL))objc_msgSend)(md, sel_registerName("mutableBytes"));
        pthread_mutex_unlock(&gAvCapSwizzleLock);
        return existing;
    }
    if (!create) {
        pthread_mutex_unlock(&gAvCapSwizzleLock);
        return NULL;
    }
    Class mdCls = objc_lookUpClass("NSMutableData");
    id nmd = mdCls ? ((id(*)(Class, SEL, unsigned long))objc_msgSend)(
        mdCls, sel_registerName("dataWithLength:"), (unsigned long)sizeof(ZizhanOutDelegate)) : nil;
    if (!nmd) {
        pthread_mutex_unlock(&gAvCapSwizzleLock);
        return NULL;
    }
    ZizhanOutDelegate *d = (ZizhanOutDelegate *)((void *(*)(id, SEL))objc_msgSend)(nmd, sel_registerName("mutableBytes"));
    if (d) {
        pthread_mutex_init(&d->lock, NULL);
    }
    objc_setAssociatedObject(outObj, key, nmd, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    pthread_mutex_unlock(&gAvCapSwizzleLock);
    return d;
}

static void zcam_out_del_update(id outObj, const void *key, id del, dispatch_queue_t q) {
    ZizhanOutDelegate *d = zcam_out_del(outObj, key, del != nil || q != NULL);
    if (!d) {
        return;
    }
    pthread_mutex_lock(&d->lock);
    if (q) {
        dispatch_retain(q);
    }
    if (d->queue) {
        dispatch_release(d->queue);
    }
    (void)objc_storeWeak(&d->delegate, del);
    d->queue = q;
    pthread_mutex_unlock(&d->lock);
}

static void zcam_out_del_snapshot(ZizhanOutDelegate *d, id *delOut, dispatch_queue_t *qOut) {
    *delOut = nil;
    *qOut = NULL;
    if (!d) {
        return;
    }
    pthread_mutex_lock(&d->lock);
    id del = objc_loadWeakRetained(&d->delegate);
    dispatch_queue_t q = d->queue;
    if (q) {
        dispatch_retain(q);
    }
    pthread_mutex_unlock(&d->lock);
    *delOut = del;
    *qOut = q;
}

static void zcam_out_del_teardown(id outObj, const void *key) {
    ZizhanOutDelegate *d = zcam_out_del(outObj, key, false);
    if (!d) {
        return;
    }
    pthread_mutex_lock(&d->lock);
    dispatch_queue_t q = d->queue;
    objc_destroyWeak(&d->delegate);
    d->delegate = nil;
    d->queue = NULL;
    pthread_mutex_unlock(&d->lock);
    if (q) {
        dispatch_release(q);
    }
    pthread_mutex_destroy(&d->lock);
    pthread_mutex_lock(&gAvCapSwizzleLock);
    objc_setAssociatedObject(outObj, key, nil, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    pthread_mutex_unlock(&gAvCapSwizzleLock);
}

static void zcam_out_dealloc(id self, SEL _cmd) {
    zcam_out_del_teardown(self, &kKeyVoutState);
    zcam_out_del_teardown(self, &kKeyMoutState);
    if (gNsObjectDeallocImp) {
        ((void(*)(id, SEL))gNsObjectDeallocImp)(self, _cmd);
    }
}

static CGImageRef zcam_make_cgimage_from_bgra(const uint8_t *bgra, uint16_t w, uint16_t h, uint32_t stride) {
    const size_t bytes = (size_t)stride * (size_t)h;
    CFDataRef data = CFDataCreate(NULL, bgra, (CFIndex)bytes);
    if (!data) return NULL;
    CGDataProviderRef prov = CGDataProviderCreateWithCFData(data);
    CFRelease(data);
    if (!prov) return NULL;
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
    CGImageRef img = CGImageCreate(
        w, h, 8, 32, stride, cs,
        (CGBitmapInfo)kCGBitmapByteOrder32Little | (CGBitmapInfo)kCGImageAlphaPremultipliedFirst,
        prov, NULL, false, kCGRenderingIntentDefault);
    CGColorSpaceRelease(cs);
    CGDataProviderRelease(prov);
    return img;
}

/* Track A2 / DU-12: Runtime Metal Compute SoftISP (Adreno 730 Turnip Metal via dlopen,
 * zero extra LC_LOAD_DYLIB) with automatic seamless CPU SoftISP v2 fallback. */
typedef struct { unsigned long width, height, depth; } ZCamMTLSize;
typedef struct { unsigned long x, y, z; } ZCamMTLOrigin;
typedef struct { ZCamMTLOrigin origin; ZCamMTLSize size; } ZCamMTLRegion;

typedef struct {
    pthread_mutex_t lock;
    int init_state;    /* 0=uninit, 1=ready, -1=failed (CPU fallback) */
    int pipeline_mode; /* 3=fused (1-pass TG+buf), 2=buf2 (2-pass linear buf), 1=tex2 (legacy tex) */
    id dev;
    id pso;            /* primary Pass 1 (fused / buf / tex) */
    id pso_post;       /* Pass 2 (buf / tex; nil in fused mode) */
    id queue;
    id raw_buf;
    id param_buf;
    id stage_buf;      /* buf2 intermediate linear BGRA buffer */
    id out_buf;        /* fused/buf2 linear BGRA output buffer (eliminates MTLTexture getBytes:) */
    id stage_tex;      /* legacy tex2 intermediate BGRA8Unorm texture */
    id out_tex;        /* legacy tex2 output texture */
    void *raw_ptr;     /* cached raw_buf.contents */
    void *param_ptr;   /* cached param_buf.contents */
    void *out_ptr;     /* cached out_buf.contents */
    uint32_t metal_frames;
    uint32_t fallback_frames;
    ZizhanCamMetalSmoothState smooth;
} ZCamMetalIspState;

static ZCamMetalIspState gZCamMetalIsp = {
    PTHREAD_MUTEX_INITIALIZER, 0, 0, nil, nil, nil, nil, nil, nil, nil, nil, nil, nil, NULL, NULL, NULL, 0u, 0u,
    {0u, 0u, 0u, 1.0f, 1.0f, 1.0f, 256.0f}
};

static bool zcam_hdr_payload_valid(const ZizhanCamFrameHeader *hdr, size_t got) {
    return zizhan_cam_validate_frame_header(hdr, got, 0) != 0;
}

static void zcam_negotiate_raw10_mode(void) {
    const int allow = (boot_option("zizhan_cam_metal_isp=1") ||
                       (!boot_option("zizhan_cam_raw10=0") && !boot_option("zizhan_cam_metal_isp=0") &&
                        !boot_option("zizhan_daily=0"))) ? 1 : 0;
    if (!allow) {
        return;
    }
    const int xl_rc = zizhan_cam_ctl_write(ZIZHAN_CAM_CMD_RAW10_XL);
    const int on_rc = (xl_rc == 0) ? 0 : zizhan_cam_ctl_write(ZIZHAN_CAM_CMD_RAW10_ON);
    (void)zizhan_cam_raw10_negotiation_mode(allow, xl_rc, on_rc);
}

static void zcam_mtl_release(id *obj) {
    if (obj && *obj) {
        ((void(*)(id, SEL))objc_msgSend)(*obj, sel_registerName("release"));
        *obj = nil;
    }
}

/* Execute a minimal 4x4 -> 1x1 warmup dispatch during init to pre-compile Turnip NIR/IR3
 * shaders (eliminating the ~1.08 s frame#1 stall) and verify pipeline execution health. */
static bool zcam_metal_isp_warmup_mode(
    id queue, int mode, id pso1, id pso2,
    id rawBuf, void *rawPtr, id paramBuf, void *paramPtr,
    id stageBuf, id outBuf, id stageTex, id outTex, uint64_t *outWarmupUs)
{
    if (!queue || !pso1 || !rawBuf || !rawPtr || !paramBuf || !paramPtr) {
        return false;
    }
    if (mode == 3 && !outBuf) {
        return false;
    }
    if (mode == 2 && (!pso2 || !stageBuf || !outBuf)) {
        return false;
    }
    if (mode == 1 && !outTex) {
        return false;
    }
    memset(rawPtr, 0x40, 20u);
    ZizhanCamMetalIspParams wp;
    memset(&wp, 0, sizeof(wp));
    wp.src_w = 4u;
    wp.src_h = 4u;
    wp.src_stride = 5u;
    wp.dst_w = 1u;
    wp.dst_h = 1u;
    wp.bayer_order = 1u;
    wp.black_level = 64.0f / 1023.0f;
    wp.awb_r = 1.0f;
    wp.awb_b = 1.0f;
    wp.dgain = 1.0f;
    wp.ccm[0] = 1.0f;
    wp.ccm[4] = 1.0f;
    wp.ccm[8] = 1.0f;
    wp.chroma_blend = 0.5f;
    memcpy(paramPtr, &wp, sizeof(wp));

    void *pool = objc_autoreleasePoolPush();
    const uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    bool ok = false;
    id cb = ((id(*)(id, SEL))objc_msgSend)(queue, sel_registerName("commandBuffer"));
    id enc = cb ? ((id(*)(id, SEL))objc_msgSend)(cb, sel_registerName("computeCommandEncoder")) : nil;
    if (enc) {
        ZCamMTLSize tg = {16ul, 16ul, 1ul};
        ZCamMTLSize grid = {1ul, 1ul, 1ul};
        ((void(*)(id, SEL, id))objc_msgSend)(enc, sel_registerName("setComputePipelineState:"), pso1);
        ((void(*)(id, SEL, id, unsigned long, unsigned long))objc_msgSend)(
            enc, sel_registerName("setBuffer:offset:atIndex:"), rawBuf, 0ul, 0ul);
        ((void(*)(id, SEL, id, unsigned long, unsigned long))objc_msgSend)(
            enc, sel_registerName("setBuffer:offset:atIndex:"), paramBuf, 0ul, 1ul);
        if (mode == 3) {
            ((void(*)(id, SEL, id, unsigned long, unsigned long))objc_msgSend)(
                enc, sel_registerName("setBuffer:offset:atIndex:"), outBuf, 0ul, 2ul);
        } else if (mode == 2) {
            ((void(*)(id, SEL, id, unsigned long, unsigned long))objc_msgSend)(
                enc, sel_registerName("setBuffer:offset:atIndex:"), stageBuf, 0ul, 2ul);
        } else {
            ((void(*)(id, SEL, id, unsigned long))objc_msgSend)(
                enc, sel_registerName("setTexture:atIndex:"),
                (pso2 && stageTex) ? stageTex : outTex, 0ul);
        }
        ((void(*)(id, SEL, ZCamMTLSize, ZCamMTLSize))objc_msgSend)(
            enc, sel_registerName("dispatchThreadgroups:threadsPerThreadgroup:"), grid, tg);
        ((void(*)(id, SEL))objc_msgSend)(enc, sel_registerName("endEncoding"));

        bool enc2Ok = true;
        if (mode == 2) {
            id enc2 = ((id(*)(id, SEL))objc_msgSend)(cb, sel_registerName("computeCommandEncoder"));
            if (enc2) {
                ((void(*)(id, SEL, id))objc_msgSend)(enc2, sel_registerName("setComputePipelineState:"), pso2);
                ((void(*)(id, SEL, id, unsigned long, unsigned long))objc_msgSend)(
                    enc2, sel_registerName("setBuffer:offset:atIndex:"), stageBuf, 0ul, 0ul);
                ((void(*)(id, SEL, id, unsigned long, unsigned long))objc_msgSend)(
                    enc2, sel_registerName("setBuffer:offset:atIndex:"), outBuf, 0ul, 1ul);
                ((void(*)(id, SEL, id, unsigned long, unsigned long))objc_msgSend)(
                    enc2, sel_registerName("setBuffer:offset:atIndex:"), paramBuf, 0ul, 2ul);
                ((void(*)(id, SEL, ZCamMTLSize, ZCamMTLSize))objc_msgSend)(
                    enc2, sel_registerName("dispatchThreadgroups:threadsPerThreadgroup:"), grid, tg);
                ((void(*)(id, SEL))objc_msgSend)(enc2, sel_registerName("endEncoding"));
            } else {
                enc2Ok = false;
            }
        } else if (mode == 1 && pso2 && stageTex) {
            id enc2 = ((id(*)(id, SEL))objc_msgSend)(cb, sel_registerName("computeCommandEncoder"));
            if (enc2) {
                ((void(*)(id, SEL, id))objc_msgSend)(enc2, sel_registerName("setComputePipelineState:"), pso2);
                ((void(*)(id, SEL, id, unsigned long))objc_msgSend)(
                    enc2, sel_registerName("setTexture:atIndex:"), stageTex, 0ul);
                ((void(*)(id, SEL, id, unsigned long))objc_msgSend)(
                    enc2, sel_registerName("setTexture:atIndex:"), outTex, 1ul);
                ((void(*)(id, SEL, id, unsigned long, unsigned long))objc_msgSend)(
                    enc2, sel_registerName("setBuffer:offset:atIndex:"), paramBuf, 0ul, 0ul);
                ((void(*)(id, SEL, ZCamMTLSize, ZCamMTLSize))objc_msgSend)(
                    enc2, sel_registerName("dispatchThreadgroups:threadsPerThreadgroup:"), grid, tg);
                ((void(*)(id, SEL))objc_msgSend)(enc2, sel_registerName("endEncoding"));
            } else {
                enc2Ok = false;
            }
        }
        if (enc2Ok) {
            ((void(*)(id, SEL))objc_msgSend)(cb, sel_registerName("commit"));
            ((void(*)(id, SEL))objc_msgSend)(cb, sel_registerName("waitUntilCompleted"));
            unsigned long st = ((unsigned long(*)(id, SEL))objc_msgSend)(cb, sel_registerName("status"));
            ok = (st == 4ul);
        }
    }
    if (outWarmupUs) {
        *outWarmupUs = (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1000ull;
    }
    objc_autoreleasePoolPop(pool);
    return ok;
}

static id zcam_metal_make_pso(id dev, Class nsStr, id lib, const char *fnNameC) {
    id err = nil;
    id fnName = ((id(*)(Class, SEL, const char *))objc_msgSend)(
        nsStr, sel_registerName("stringWithUTF8String:"), fnNameC);
    id fn = fnName ? ((id(*)(id, SEL, id))objc_msgSend)(lib, sel_registerName("newFunctionWithName:"), fnName) : nil;
    id pso = fn ? ((id(*)(id, SEL, id, id *))objc_msgSend)(
        dev, sel_registerName("newComputePipelineStateWithFunction:error:"), fn, &err) : nil;
    if (fn) {
        ((void(*)(id, SEL))objc_msgSend)(fn, sel_registerName("release"));
    }
    return pso;
}

static void zcam_metal_isp_teardown_locked(void) {
    zcam_mtl_release(&gZCamMetalIsp.out_tex);
    zcam_mtl_release(&gZCamMetalIsp.stage_tex);
    zcam_mtl_release(&gZCamMetalIsp.out_buf);
    zcam_mtl_release(&gZCamMetalIsp.stage_buf);
    zcam_mtl_release(&gZCamMetalIsp.param_buf);
    zcam_mtl_release(&gZCamMetalIsp.raw_buf);
    zcam_mtl_release(&gZCamMetalIsp.pso_post);
    zcam_mtl_release(&gZCamMetalIsp.pso);
    zcam_mtl_release(&gZCamMetalIsp.queue);
    zcam_mtl_release(&gZCamMetalIsp.dev);
    gZCamMetalIsp.raw_ptr = NULL;
    gZCamMetalIsp.param_ptr = NULL;
    gZCamMetalIsp.out_ptr = NULL;
    gZCamMetalIsp.pipeline_mode = 0;
}

static void zcam_metal_isp_init_locked(void) {
    if (gZCamMetalIsp.init_state != 0) {
        return;
    }
    if (boot_option("zizhan_cam_metal_isp=0") || boot_option("zizhan_daily=0")) {
        gZCamMetalIsp.init_state = -1;
        fprintf(stderr, "Zizhan avcap18: METAL_ISP disabled by boot-arg -> CPU fallback\n");
        fflush(stderr);
        return;
    }
    void *initPool = objc_autoreleasePoolPush();
    void *hMetal = dlopen("/System/Library/Frameworks/Metal.framework/Metal", RTLD_LAZY | RTLD_LOCAL);
    typedef id (*MtlCreateDevFn)(void);
    MtlCreateDevFn createDev = hMetal ? (MtlCreateDevFn)dlsym(hMetal, "MTLCreateSystemDefaultDevice") : NULL;
    if (!createDev) {
        gZCamMetalIsp.init_state = -1;
        fprintf(stderr, "Zizhan avcap18: METAL_ISP dlopen/symbol unavailable -> CPU fallback\n");
        fflush(stderr);
        objc_autoreleasePoolPop(initPool);
        return;
    }
    id dev = createDev();
    if (!dev) {
        gZCamMetalIsp.init_state = -1;
        fprintf(stderr, "Zizhan avcap18: METAL_ISP MTLCreateSystemDefaultDevice nil -> CPU fallback\n");
        fflush(stderr);
        objc_autoreleasePoolPop(initPool);
        return;
    }
    Class nsStr = objc_lookUpClass("NSString");
    Class tdCls = objc_lookUpClass("MTLTextureDescriptor");
    if (!nsStr || !tdCls) {
        zcam_mtl_release(&dev);
        gZCamMetalIsp.init_state = -1;
        objc_autoreleasePoolPop(initPool);
        return;
    }
    id err = nil;
    id lib = nil;
    /* Primary path on Turnip/metal2vulkan: load precompiled AIR metallib via newLibraryWithData:error: */
    dispatch_data_t ddata = dispatch_data_create(
        kZizhanCamMetalIspMetallib, sizeof(kZizhanCamMetalIspMetallib), NULL, DISPATCH_DATA_DESTRUCTOR_DEFAULT);
    if (ddata) {
        lib = ((id(*)(id, SEL, dispatch_data_t, id *))objc_msgSend)(
            dev, sel_registerName("newLibraryWithData:error:"), ddata, &err);
        dispatch_release(ddata);
    }
    if (!lib) {
        id srcStr = ((id(*)(Class, SEL, const char *))objc_msgSend)(
            nsStr, sel_registerName("stringWithUTF8String:"), kZizhanCamMetalIspMsl);
        lib = srcStr ? ((id(*)(id, SEL, id, id, id *))objc_msgSend)(
            dev, sel_registerName("newLibraryWithSource:options:error:"), srcStr, nil, &err) : nil;
    }
    if (!lib) {
        const char *es = "?";
        if (err) {
            id desc = ((id(*)(id, SEL))objc_msgSend)(err, sel_registerName("localizedDescription"));
            if (desc) {
                es = ((const char *(*)(id, SEL))objc_msgSend)(desc, sel_registerName("UTF8String"));
            }
        }
        zcam_mtl_release(&dev);
        gZCamMetalIsp.init_state = -1;
        fprintf(stderr, "Zizhan avcap18: METAL_ISP library load failed (%s) -> CPU fallback\n", es ? es : "?");
        fflush(stderr);
        objc_autoreleasePoolPop(initPool);
        return;
    }

    id queue = ((id(*)(id, SEL))objc_msgSend)(dev, sel_registerName("newCommandQueue"));
    id rawBuf = queue ? ((id(*)(id, SEL, unsigned long, unsigned long))objc_msgSend)(
        dev, sel_registerName("newBufferWithLength:options:"), (unsigned long)ZIZHAN_CAM_RAW10_XL_BYTES, 0ul) : nil;
    id paramBuf = rawBuf ? ((id(*)(id, SEL, unsigned long, unsigned long))objc_msgSend)(
        dev, sel_registerName("newBufferWithLength:options:"), (unsigned long)sizeof(ZizhanCamMetalIspParams), 0ul) : nil;
    void *rawPtr = rawBuf ? ((void *(*)(id, SEL))objc_msgSend)(rawBuf, sel_registerName("contents")) : NULL;
    void *paramPtr = paramBuf ? ((void *(*)(id, SEL))objc_msgSend)(paramBuf, sel_registerName("contents")) : NULL;

    int chosenMode = 0;
    id chosenPso1 = nil;
    id chosenPso2 = nil;
    id stageBuf = nil;
    id outBuf = nil;
    id stageTex = nil;
    id outTex = nil;
    void *outPtr = NULL;
    uint64_t warmupUs = 0ull;

    if (queue && rawBuf && paramBuf && rawPtr && paramPtr) {
        const bool tryFusedFirst = boot_option("zizhan_cam_metal_fused=1") != 0;
        const bool forceLegacyTex = boot_option("zizhan_cam_metal_tex=1") != 0;

        /* Path A (optional opt-in): Single-pass threadgroup-fused linear BGRA buffer */
        if (!forceLegacyTex && tryFusedFirst && chosenMode == 0) {
            id pFused = zcam_metal_make_pso(dev, nsStr, lib, "zizhan_raw10_to_bgra_fused_metal");
            id oBuf = pFused ? ((id(*)(id, SEL, unsigned long, unsigned long))objc_msgSend)(
                dev, sel_registerName("newBufferWithLength:options:"), (unsigned long)ZIZHAN_CAM_OUT_BYTES, 0ul) : nil;
            void *oPtr = oBuf ? ((void *(*)(id, SEL))objc_msgSend)(oBuf, sel_registerName("contents")) : NULL;
            if (pFused && oBuf && oPtr &&
                zcam_metal_isp_warmup_mode(queue, 3, pFused, nil, rawBuf, rawPtr, paramBuf, paramPtr,
                                           nil, oBuf, nil, nil, &warmupUs)) {
                chosenMode = 3;
                chosenPso1 = pFused;
                outBuf = oBuf;
                outPtr = oPtr;
            } else {
                zcam_mtl_release(&oBuf);
                zcam_mtl_release(&pFused);
            }
        }

        /* Path B (OBS-11 Default Fast Path): Zero-threadgroup 2-pass linear BGRA MTLBuffer.
         * Eliminates MTLTexture getBytes: Vulkan staging copy and uses 3x3 Bayer downsampling. */
        if (!forceLegacyTex && chosenMode == 0) {
            id pBuf1 = zcam_metal_make_pso(dev, nsStr, lib, "zizhan_raw10_to_bgra_buf_metal");
            id pBuf2 = pBuf1 ? zcam_metal_make_pso(dev, nsStr, lib, "zizhan_postprocess_ycbcr_buf_metal") : nil;
            id sBuf = pBuf2 ? ((id(*)(id, SEL, unsigned long, unsigned long))objc_msgSend)(
                dev, sel_registerName("newBufferWithLength:options:"), (unsigned long)ZIZHAN_CAM_OUT_BYTES, 0ul) : nil;
            id oBuf = sBuf ? ((id(*)(id, SEL, unsigned long, unsigned long))objc_msgSend)(
                dev, sel_registerName("newBufferWithLength:options:"), (unsigned long)ZIZHAN_CAM_OUT_BYTES, 0ul) : nil;
            void *oPtr = oBuf ? ((void *(*)(id, SEL))objc_msgSend)(oBuf, sel_registerName("contents")) : NULL;
            if (pBuf1 && pBuf2 && sBuf && oBuf && oPtr &&
                zcam_metal_isp_warmup_mode(queue, 2, pBuf1, pBuf2, rawBuf, rawPtr, paramBuf, paramPtr,
                                           sBuf, oBuf, nil, nil, &warmupUs)) {
                chosenMode = 2;
                chosenPso1 = pBuf1;
                chosenPso2 = pBuf2;
                stageBuf = sBuf;
                outBuf = oBuf;
                outPtr = oPtr;
            } else {
                zcam_mtl_release(&oBuf);
                zcam_mtl_release(&sBuf);
                zcam_mtl_release(&pBuf2);
                zcam_mtl_release(&pBuf1);
            }
        }

        /* Path C (Legacy Safe Fallback): 2-pass BGRA8Unorm MTLTexture + getBytes: */
        if (chosenMode == 0) {
            id pTex1 = zcam_metal_make_pso(dev, nsStr, lib, "zizhan_raw10_to_bgra_metal");
            id pTex2 = pTex1 ? zcam_metal_make_pso(dev, nsStr, lib, "zizhan_postprocess_ycbcr_metal") : nil;
            id tdesc = pTex1 ? ((id(*)(Class, SEL, unsigned long, unsigned long, unsigned long, BOOL))objc_msgSend)(
                tdCls, sel_registerName("texture2DDescriptorWithPixelFormat:width:height:mipmapped:"),
                80ul, (unsigned long)ZIZHAN_CAM_OUT_W, (unsigned long)ZIZHAN_CAM_OUT_H, NO) : nil;
            id sTex = nil;
            id oTex = nil;
            if (tdesc) {
                ((void(*)(id, SEL, unsigned long))objc_msgSend)(tdesc, sel_registerName("setUsage:"), 3ul);
                ((void(*)(id, SEL, unsigned long))objc_msgSend)(tdesc, sel_registerName("setStorageMode:"), 0ul);
                sTex = ((id(*)(id, SEL, id))objc_msgSend)(dev, sel_registerName("newTextureWithDescriptor:"), tdesc);
                ((void(*)(id, SEL, unsigned long))objc_msgSend)(tdesc, sel_registerName("setUsage:"), 2ul);
                oTex = ((id(*)(id, SEL, id))objc_msgSend)(dev, sel_registerName("newTextureWithDescriptor:"), tdesc);
            }
            if (!(pTex2 && sTex)) {
                zcam_mtl_release(&pTex2);
                zcam_mtl_release(&sTex);
            }
            if (pTex1 && oTex &&
                zcam_metal_isp_warmup_mode(queue, 1, pTex1, pTex2, rawBuf, rawPtr, paramBuf, paramPtr,
                                           nil, nil, sTex, oTex, &warmupUs)) {
                chosenMode = 1;
                chosenPso1 = pTex1;
                chosenPso2 = pTex2;
                stageTex = sTex;
                outTex = oTex;
            } else {
                zcam_mtl_release(&oTex);
                zcam_mtl_release(&sTex);
                zcam_mtl_release(&pTex2);
                zcam_mtl_release(&pTex1);
            }
        }
    }

    zcam_mtl_release(&lib);
    if (chosenMode == 0) {
        zcam_mtl_release(&paramBuf);
        zcam_mtl_release(&rawBuf);
        zcam_mtl_release(&queue);
        zcam_mtl_release(&dev);
        gZCamMetalIsp.init_state = -1;
        fprintf(stderr, "Zizhan avcap18: METAL_ISP pipeline/resource alloc failed -> CPU fallback\n");
        fflush(stderr);
        objc_autoreleasePoolPop(initPool);
        return;
    }

    gZCamMetalIsp.dev = dev;
    gZCamMetalIsp.pipeline_mode = chosenMode;
    gZCamMetalIsp.pso = chosenPso1;
    gZCamMetalIsp.pso_post = chosenPso2;
    gZCamMetalIsp.queue = queue;
    gZCamMetalIsp.raw_buf = rawBuf;
    gZCamMetalIsp.param_buf = paramBuf;
    gZCamMetalIsp.stage_buf = stageBuf;
    gZCamMetalIsp.out_buf = outBuf;
    gZCamMetalIsp.stage_tex = stageTex;
    gZCamMetalIsp.out_tex = outTex;
    gZCamMetalIsp.raw_ptr = rawPtr;
    gZCamMetalIsp.param_ptr = paramPtr;
    gZCamMetalIsp.out_ptr = outPtr;
    gZCamMetalIsp.init_state = 1;
    id dname = ((id(*)(id, SEL))objc_msgSend)(dev, sel_registerName("name"));
    const char *dn = dname ? ((const char *(*)(id, SEL))objc_msgSend)(dname, sel_registerName("UTF8String")) : "?";
    const char *modeStr = (chosenMode == 3) ? "fused" : ((chosenMode == 2) ? "buf2" : "tex2");
    const unsigned postFlag = (chosenMode >= 2 || gZCamMetalIsp.pso_post != nil) ? 1u : 0u;
    fprintf(stderr, "Zizhan avcap18: METAL_ISP READY dev=%s out=%ux%u post=%u mode=%s warmup_us=%llu\n",
            dn ? dn : "?", (unsigned)ZIZHAN_CAM_OUT_W, (unsigned)ZIZHAN_CAM_OUT_H,
            postFlag, modeStr, (unsigned long long)warmupUs);
    fflush(stderr);
    objc_autoreleasePoolPop(initPool);
}

static CGImageRef zcam_make_cgimage_for_frame(const ZizhanCamFrameHeader *hdr, const uint8_t *bgra);

/* Convert RAW10 payload into 960x720 BGRA via Adreno 730 Metal Compute SoftISP, with automatic CPU fallback.
 * Writes converted 960x720 BGRA8888 pixels into outBgra (must hold ZIZHAN_CAM_OUT_BYTES) and updates *ioHdr. */
static bool zcam_convert_raw10_to_bgra(ZizhanCamFrameHeader *ioHdr, const uint8_t *raw10, uint8_t *outBgra) {
    if (!ioHdr || !raw10 || !outBgra) {
        return false;
    }
    const ZizhanCamRaw10Meta meta = zizhan_cam_hdr_unpack_raw10_meta(ioHdr);
    const size_t rawBytes = (size_t)ioHdr->stride * ioHdr->height;
    if (rawBytes == 0u || rawBytes > ZIZHAN_CAM_RAW10_XL_BYTES) {
        return false;
    }
    ZizhanCamMetalIspParams mp;
    memset(&mp, 0, sizeof(mp));
    mp.src_w = ioHdr->width;
    mp.src_h = ioHdr->height;
    mp.src_stride = ioHdr->stride;
    mp.dst_w = ZIZHAN_CAM_OUT_W;
    mp.dst_h = ZIZHAN_CAM_OUT_H;
    mp.bayer_order = meta.bayer_order;
    mp.rot_cw_deg = meta.rot_cw_deg;
    mp.mirror_x = meta.mirror_x;
    mp.black_level = (float)meta.black_level / 1023.0f;
    float rawDgain = (float)meta.dgain_q8 * (1023.0f / (65025.0f * 256.0f));
    if (rawDgain < 0.5f) { rawDgain = 0.5f; }
    if (rawDgain > 24.0f) { rawDgain = 24.0f; }
    mp.lsc_k = (meta.hw_pos == 4u) ? 0.28f : 0.19f;

    pthread_mutex_lock(&gZCamMetalIsp.lock);
    uint16_t effAwbRQ8 = ioHdr->awb_r_q8 ? ioHdr->awb_r_q8 : 256u;
    uint16_t effAwbBQ8 = ioHdr->awb_b_q8 ? ioHdr->awb_b_q8 : 256u;
    uint32_t effGainQ8 = ioHdr->analog_gain_q8;
    const bool useSmooth = !boot_option("zizhan_cam_no_smooth=1");
    if (useSmooth) {
        (void)zizhan_cam_metal_isp_smooth_step(
            &gZCamMetalIsp.smooth, (uint8_t)meta.hw_pos, ioHdr->seq, ioHdr->mean_luma8,
            ioHdr->awb_r_q8, ioHdr->awb_b_q8, rawDgain, ioHdr->analog_gain_q8,
            &effAwbRQ8, &effAwbBQ8, &mp.awb_r, &mp.awb_b, &mp.dgain, &effGainQ8);
    } else {
        mp.awb_r = (float)effAwbRQ8 / 256.0f;
        mp.awb_b = (float)effAwbBQ8 / 256.0f;
        mp.dgain = rawDgain;
    }
    int32_t ccm_q8[9];
    zizhan_cam_sensor_ccm_q8(meta.hw_pos, effAwbRQ8, effAwbBQ8, ccm_q8);
    zizhan_cam_metal_isp_fill_iso_params(
        effGainQ8, &mp.chroma_blend, &mp.sharp_k, &mp.luma_coring);
    for (int i = 0; i < 9; ++i) {
        mp.ccm[i] = (float)ccm_q8[i] / 256.0f;
    }

    zcam_metal_isp_init_locked();
    bool metalOk = false;
    uint64_t metalUs = 0ull;

    if (gZCamMetalIsp.init_state == 1) {
        void *mtlPool = objc_autoreleasePoolPush();
        const uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        void *rawPtr = gZCamMetalIsp.raw_ptr;
        void *prmPtr = gZCamMetalIsp.param_ptr;
        if (rawPtr && prmPtr) {
            memcpy(rawPtr, raw10, rawBytes);
            memcpy(prmPtr, &mp, sizeof(mp));
            const int mode = gZCamMetalIsp.pipeline_mode;
            const bool hasPost = (mode >= 2 || (gZCamMetalIsp.pso_post != nil && gZCamMetalIsp.stage_tex != nil));
            id cb = ((id(*)(id, SEL))objc_msgSend)(gZCamMetalIsp.queue, sel_registerName("commandBuffer"));
            id enc = cb ? ((id(*)(id, SEL))objc_msgSend)(cb, sel_registerName("computeCommandEncoder")) : nil;
            if (enc) {
                ZCamMTLSize tg = {16ul, 16ul, 1ul};
                ZCamMTLSize grid = {(ZIZHAN_CAM_OUT_W + 15ul) / 16ul, (ZIZHAN_CAM_OUT_H + 15ul) / 16ul, 1ul};
                ((void(*)(id, SEL, id))objc_msgSend)(enc, sel_registerName("setComputePipelineState:"), gZCamMetalIsp.pso);
                ((void(*)(id, SEL, id, unsigned long, unsigned long))objc_msgSend)(
                    enc, sel_registerName("setBuffer:offset:atIndex:"), gZCamMetalIsp.raw_buf, 0ul, 0ul);
                ((void(*)(id, SEL, id, unsigned long, unsigned long))objc_msgSend)(
                    enc, sel_registerName("setBuffer:offset:atIndex:"), gZCamMetalIsp.param_buf, 0ul, 1ul);
                if (mode == 3) {
                    ((void(*)(id, SEL, id, unsigned long, unsigned long))objc_msgSend)(
                        enc, sel_registerName("setBuffer:offset:atIndex:"), gZCamMetalIsp.out_buf, 0ul, 2ul);
                } else if (mode == 2) {
                    ((void(*)(id, SEL, id, unsigned long, unsigned long))objc_msgSend)(
                        enc, sel_registerName("setBuffer:offset:atIndex:"), gZCamMetalIsp.stage_buf, 0ul, 2ul);
                } else {
                    ((void(*)(id, SEL, id, unsigned long))objc_msgSend)(
                        enc, sel_registerName("setTexture:atIndex:"),
                        hasPost ? gZCamMetalIsp.stage_tex : gZCamMetalIsp.out_tex, 0ul);
                }
                ((void(*)(id, SEL, ZCamMTLSize, ZCamMTLSize))objc_msgSend)(
                    enc, sel_registerName("dispatchThreadgroups:threadsPerThreadgroup:"), grid, tg);
                ((void(*)(id, SEL))objc_msgSend)(enc, sel_registerName("endEncoding"));

                bool enc2Ok = true;
                if (mode == 2 && gZCamMetalIsp.pso_post) {
                    id enc2 = ((id(*)(id, SEL))objc_msgSend)(cb, sel_registerName("computeCommandEncoder"));
                    if (enc2) {
                        ((void(*)(id, SEL, id))objc_msgSend)(enc2, sel_registerName("setComputePipelineState:"), gZCamMetalIsp.pso_post);
                        ((void(*)(id, SEL, id, unsigned long, unsigned long))objc_msgSend)(
                            enc2, sel_registerName("setBuffer:offset:atIndex:"), gZCamMetalIsp.stage_buf, 0ul, 0ul);
                        ((void(*)(id, SEL, id, unsigned long, unsigned long))objc_msgSend)(
                            enc2, sel_registerName("setBuffer:offset:atIndex:"), gZCamMetalIsp.out_buf, 0ul, 1ul);
                        ((void(*)(id, SEL, id, unsigned long, unsigned long))objc_msgSend)(
                            enc2, sel_registerName("setBuffer:offset:atIndex:"), gZCamMetalIsp.param_buf, 0ul, 2ul);
                        ((void(*)(id, SEL, ZCamMTLSize, ZCamMTLSize))objc_msgSend)(
                            enc2, sel_registerName("dispatchThreadgroups:threadsPerThreadgroup:"), grid, tg);
                        ((void(*)(id, SEL))objc_msgSend)(enc2, sel_registerName("endEncoding"));
                    } else {
                        enc2Ok = false;
                    }
                } else if (mode == 1 && hasPost) {
                    id enc2 = ((id(*)(id, SEL))objc_msgSend)(cb, sel_registerName("computeCommandEncoder"));
                    if (enc2) {
                        ((void(*)(id, SEL, id))objc_msgSend)(enc2, sel_registerName("setComputePipelineState:"), gZCamMetalIsp.pso_post);
                        ((void(*)(id, SEL, id, unsigned long))objc_msgSend)(
                            enc2, sel_registerName("setTexture:atIndex:"), gZCamMetalIsp.stage_tex, 0ul);
                        ((void(*)(id, SEL, id, unsigned long))objc_msgSend)(
                            enc2, sel_registerName("setTexture:atIndex:"), gZCamMetalIsp.out_tex, 1ul);
                        ((void(*)(id, SEL, id, unsigned long, unsigned long))objc_msgSend)(
                            enc2, sel_registerName("setBuffer:offset:atIndex:"), gZCamMetalIsp.param_buf, 0ul, 0ul);
                        ((void(*)(id, SEL, ZCamMTLSize, ZCamMTLSize))objc_msgSend)(
                            enc2, sel_registerName("dispatchThreadgroups:threadsPerThreadgroup:"), grid, tg);
                        ((void(*)(id, SEL))objc_msgSend)(enc2, sel_registerName("endEncoding"));
                    } else {
                        enc2Ok = false;
                    }
                }
                unsigned long st = 0ul;
                if (enc2Ok) {
                    ((void(*)(id, SEL))objc_msgSend)(cb, sel_registerName("commit"));
                    ((void(*)(id, SEL))objc_msgSend)(cb, sel_registerName("waitUntilCompleted"));
                    st = ((unsigned long(*)(id, SEL))objc_msgSend)(cb, sel_registerName("status"));
                }
                if (enc2Ok && st == 4ul) { /* MTLCommandBufferStatusCompleted */
                    if (mode >= 2 && gZCamMetalIsp.out_ptr) {
                        memcpy(outBgra, gZCamMetalIsp.out_ptr, ZIZHAN_CAM_OUT_BYTES);
                    } else {
                        ZCamMTLRegion reg = {{0ul, 0ul, 0ul}, {ZIZHAN_CAM_OUT_W, ZIZHAN_CAM_OUT_H, 1ul}};
                        ((void(*)(id, SEL, void *, unsigned long, ZCamMTLRegion, unsigned long))objc_msgSend)(
                            gZCamMetalIsp.out_tex,
                            sel_registerName("getBytes:bytesPerRow:fromRegion:mipmapLevel:"),
                            outBgra, (unsigned long)ZIZHAN_CAM_OUT_STRIDE, reg, 0ul);
                    }
                    metalOk = true;
                    metalUs = (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1000ull;
                    ++gZCamMetalIsp.metal_frames;
                    if (gZCamMetalIsp.metal_frames == 1u || (gZCamMetalIsp.metal_frames % 30u) == 0u) {
                        fprintf(stderr, "Zizhan avcap18: METAL_ISP frame#%u metal_us=%llu post=%u cb=%.2f sharp=%.2f dgain=%.2f awb=%.2f/%.2f\n",
                                gZCamMetalIsp.metal_frames, (unsigned long long)metalUs,
                                hasPost ? 1u : 0u, mp.chroma_blend, mp.sharp_k, mp.dgain, mp.awb_r, mp.awb_b);
                        fflush(stderr);
                    }
                } else {
                    gZCamMetalIsp.init_state = -1;
                    zcam_metal_isp_teardown_locked();
                    fprintf(stderr, "Zizhan avcap18: METAL_ISP cb status=%lu -> CPU fallback\n", st);
                    fflush(stderr);
                }
            }
        }
        objc_autoreleasePoolPop(mtlPool);
    }

    if (!metalOk) {
        uint32_t dgainLocal = meta.dgain_q8;
        (void)zizhan_cam_isp_raw10_to_bgra_calibrated(
            raw10, ioHdr->width, ioHdr->height, (uint16_t)ioHdr->stride,
            meta.hw_pos, meta.bayer_order, meta.rot_cw_deg, meta.mirror_x, 0,
            meta.black_level, ioHdr->awb_r_q8, ioHdr->awb_b_q8, ioHdr->analog_gain_q8, 1, &dgainLocal,
            outBgra, ZIZHAN_CAM_OUT_W, ZIZHAN_CAM_OUT_H, NULL, NULL, NULL, NULL);
        ++gZCamMetalIsp.fallback_frames;
        if (gZCamMetalIsp.fallback_frames == 1u) {
            fprintf(stderr, "Zizhan avcap18: METAL_ISP CPU fallback rendered frame#1\n");
            fflush(stderr);
        }
    }
    pthread_mutex_unlock(&gZCamMetalIsp.lock);

    ioHdr->width = ZIZHAN_CAM_OUT_W;
    ioHdr->height = ZIZHAN_CAM_OUT_H;
    ioHdr->stride = ZIZHAN_CAM_OUT_STRIDE;
    ioHdr->flags = (uint16_t)(ioHdr->flags & ~ZIZHAN_CAM_FLAG_RAW10);
    return true;
}

/* OBS-11: Center 1.25x mild crop (768x576 -> 960x720) with mild edge sharpening when 1x main mode
 * falls back to ultra-wide OV13B10 (1364x768). Preserves 64% more sensor pixels than the previous
 * 1.6x (600x450) bilinear stretch so small text remains substantially clearer while keeping 1x vs 0.6x distinct. */
static CGImageRef zcam_make_cgimage_for_frame(const ZizhanCamFrameHeader *hdr, const uint8_t *bgra) {
    if (hdr && hdr->sensor_pos == 1u &&
        (hdr->flags & ZIZHAN_CAM_FLAG_FALLBACK) &&
        !(hdr->flags & ZIZHAN_CAM_FLAG_QR_STAMP) &&
        hdr->width == 960u && hdr->height == 720u && hdr->stride >= 960u * 4u) {
        const uint16_t cw = 768u, ch = 576u;
        const uint16_t x0 = (hdr->width - cw) / 2u;
        const uint16_t y0 = (hdr->height - ch) / 2u;
        const uint32_t outStride = 960u * 4u;
        uint8_t *scaled = (uint8_t *)malloc((size_t)outStride * 720u);
        if (scaled) {
            for (uint32_t dy = 0; dy < 720u; ++dy) {
                const uint32_t sy_q8 = ((uint32_t)y0 << 8) + (dy * ((uint32_t)(ch - 1u) << 8)) / 719u;
                const uint32_t sy = sy_q8 >> 8;
                const uint32_t wy = sy_q8 & 0xffu;
                const uint8_t *r0 = bgra + (size_t)sy * hdr->stride;
                const uint8_t *r1 = bgra + (size_t)(sy + 1u < hdr->height ? sy + 1u : sy) * hdr->stride;
                uint8_t *dst = scaled + (size_t)dy * outStride;
                for (uint32_t dx = 0; dx < 960u; ++dx) {
                    const uint32_t sx_q8 = ((uint32_t)x0 << 8) + (dx * ((uint32_t)(cw - 1u) << 8)) / 959u;
                    const uint32_t sx = sx_q8 >> 8;
                    const uint32_t wx = sx_q8 & 0xffu;
                    const uint32_t sx1 = (sx + 1u < hdr->width) ? (sx + 1u) : sx;
                    const uint8_t *p00 = r0 + sx * 4u, *p01 = r0 + sx1 * 4u;
                    const uint8_t *p10 = r1 + sx * 4u, *p11 = r1 + sx1 * 4u;
                    const uint32_t w00 = (256u - wx) * (256u - wy);
                    const uint32_t w01 = wx * (256u - wy);
                    const uint32_t w10 = (256u - wx) * wy;
                    const uint32_t w11 = wx * wy;
                    dst[dx * 4u + 0u] = (uint8_t)((p00[0] * w00 + p01[0] * w01 + p10[0] * w10 + p11[0] * w11 + 32768u) >> 16);
                    dst[dx * 4u + 1u] = (uint8_t)((p00[1] * w00 + p01[1] * w01 + p10[1] * w10 + p11[1] * w11 + 32768u) >> 16);
                    dst[dx * 4u + 2u] = (uint8_t)((p00[2] * w00 + p01[2] * w01 + p10[2] * w10 + p11[2] * w11 + 32768u) >> 16);
                    dst[dx * 4u + 3u] = 255u;
                }
            }
            /* Mild 1-pass horizontal+vertical luminance unsharp boost (+37.5%) on interior pixels
             * with coring threshold (|detail| >= 4) so text edges crisp up without amplifying flat noise. */
            uint8_t *sharp = (uint8_t *)malloc((size_t)outStride * 720u);
            if (sharp) {
                memcpy(sharp, scaled, (size_t)outStride * 720u);
                for (uint32_t dy = 1; dy < 719u; ++dy) {
                    const uint8_t *ru = scaled + (size_t)(dy - 1u) * outStride;
                    const uint8_t *rc = scaled + (size_t)dy * outStride;
                    const uint8_t *rd = scaled + (size_t)(dy + 1u) * outStride;
                    uint8_t *ro = sharp + (size_t)dy * outStride;
                    for (uint32_t dx = 1; dx < 959u; ++dx) {
                        const uint32_t o = dx * 4u;
                        const int yc = ((int)rc[o + 2u] * 77 + (int)rc[o + 1u] * 150 + (int)rc[o + 0u] * 29) >> 8;
                        const int yl = ((int)rc[o - 2u] * 77 + (int)rc[o - 3u] * 150 + (int)rc[o - 4u] * 29) >> 8;
                        const int yr = ((int)rc[o + 6u] * 77 + (int)rc[o + 5u] * 150 + (int)rc[o + 4u] * 29) >> 8;
                        const int yu = ((int)ru[o + 2u] * 77 + (int)ru[o + 1u] * 150 + (int)ru[o + 0u] * 29) >> 8;
                        const int yd = ((int)rd[o + 2u] * 77 + (int)rd[o + 1u] * 150 + (int)rd[o + 0u] * 29) >> 8;
                        const int avg = (yl + yr + yu + yd) >> 2;
                        const int diff = yc - avg;
                        if (diff > 3 || diff < -3) {
                            const int boost = (diff * 3) >> 3;
                            for (uint32_t c = 0; c < 3u; ++c) {
                                int v = (int)rc[o + c] + boost;
                                if (v < 0) {
                                    v = 0;
                                } else if (v > 255) {
                                    v = 255;
                                }
                                ro[o + c] = (uint8_t)v;
                            }
                        }
                    }
                }
                free(scaled);
                CGImageRef img = zcam_make_cgimage_from_bgra(sharp, 960u, 720u, outStride);
                free(sharp);
                return img;
            }
            CGImageRef img = zcam_make_cgimage_from_bgra(scaled, 960u, 720u, outStride);
            free(scaled);
            return img;
        }
    }
    return zcam_make_cgimage_from_bgra(bgra, hdr->width, hdr->height, hdr->stride);
}

/* Phase 57: Thread-safe cached UIInterfaceOrientation updated on main thread so shutter capture
 * and video recording always encode matching EXIF / tkhd orientation without calling UIKit off-main. */
static long gZCamLastWinOri = 4l;

static long zcam_current_win_ori_safe(void) {
    if (pthread_main_np() != 0) {
        Class appCls = objc_lookUpClass("UIApplication");
        SEL sShared = sel_registerName("sharedApplication");
        SEL sActive = sel_registerName("activeInterfaceOrientation");
        id app = appCls ? ((id(*)(Class, SEL))objc_msgSend)(appCls, sShared) : nil;
        if (app && ((BOOL(*)(id, SEL, SEL))objc_msgSend)(app, sel_registerName("respondsToSelector:"), sActive)) {
            long ao = ((long(*)(id, SEL))objc_msgSend)(app, sActive);
            if (ao >= 1l && ao <= 4l) {
                __atomic_store_n(&gZCamLastWinOri, ao, __ATOMIC_RELAXED);
                return ao;
            }
        }
    }
    long cached = __atomic_load_n(&gZCamLastWinOri, __ATOMIC_RELAXED);
    return (cached >= 1l && cached <= 4l) ? cached : 4l;
}

static void zcam_metal_isp_reset_smooth(void) {
    pthread_mutex_lock(&gZCamMetalIsp.lock);
    zizhan_cam_metal_isp_smooth_reset(&gZCamMetalIsp.smooth);
    pthread_mutex_unlock(&gZCamMetalIsp.lock);
}

static id zcam_encode_jpeg_from_cgimage(CGImageRef img, int exifOrientation) {
    zcam_resolve_media_syms();
    if (!img || !p_CGImageDestinationCreateWithData || !p_CGImageDestinationAddImage || !p_CGImageDestinationFinalize) {
        return nil;
    }
    CFMutableDataRef mdata = CFDataCreateMutable(NULL, 0);
    if (!mdata) {
        return nil;
    }
    CFTypeRef dest = p_CGImageDestinationCreateWithData(mdata, CFSTR("public.jpeg"), 1, NULL);
    if (!dest) {
        CFRelease(mdata);
        return nil;
    }
    /* OBS-11 + Phase 57: Explicit 0.92 JPEG quality + TIFF/EXIF Orientation (1..8) matching
     * viewfinder rotation so portrait/landscape/front photos save upright in Photos.app. */
    CFDictionaryRef opts = NULL;
    double quality = 0.92;
    CFNumberRef qnum = CFNumberCreate(kCFAllocatorDefault, kCFNumberDoubleType, &quality);
    const bool writeExif = (exifOrientation >= 1 && exifOrientation <= 8 && !boot_option("zizhan_cam_no_photo_exif=1"));
    CFNumberRef onum = writeExif ? CFNumberCreate(kCFAllocatorDefault, kCFNumberIntType, &exifOrientation) : NULL;
    if (qnum) {
        const void *keys[2];
        const void *vals[2];
        CFIndex nOpts = 0;
        keys[nOpts] = CFSTR("kCGImageDestinationLossyCompressionQuality");
        vals[nOpts] = qnum;
        nOpts++;
        if (onum) {
            keys[nOpts] = CFSTR("Orientation");
            vals[nOpts] = onum;
            nOpts++;
        }
        opts = CFDictionaryCreate(kCFAllocatorDefault, keys, vals, nOpts,
                                  &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
        CFRelease(qnum);
    }
    if (onum) {
        CFRelease(onum);
    }
    p_CGImageDestinationAddImage(dest, img, opts);
    if (opts) {
        CFRelease(opts);
    }
    const bool ok = p_CGImageDestinationFinalize(dest);
    CFRelease(dest);
    if (!ok) {
        CFRelease(mdata);
        return nil;
    }
    return ((id(*)(id, SEL))objc_msgSend)((id)mdata, sel_registerName("autorelease"));
}

static int zcam_pos_to_cmd(int pos) {
    if (pos == 2) return ZIZHAN_CAM_CMD_FRONT;
    if (pos == 4) return ZIZHAN_CAM_CMD_ULTRA;
    return boot_option("zizhan_cam_qr_overlay=1") ? ZIZHAN_CAM_CMD_BACK_QR : ZIZHAN_CAM_CMD_BACK;
}

static ZCamPreviewGeom *zcam_prev_geom(id layer, bool create) {
    if (!layer) { return NULL; }
    id data = objc_getAssociatedObject(layer, &kKeyPreviewRotState);
    if (data) {
        return (ZCamPreviewGeom *)((void *(*)(id, SEL))objc_msgSend)(data, sel_registerName("mutableBytes"));
    }
    if (!create) { return NULL; }
    Class mdCls = objc_lookUpClass("NSMutableData");
    if (!mdCls) { return NULL; }
    id md = ((id(*)(Class, SEL, unsigned long))objc_msgSend)(
        mdCls, sel_registerName("dataWithLength:"), (unsigned long)sizeof(ZCamPreviewGeom));
    if (!md) { return NULL; }
    objc_setAssociatedObject(layer, &kKeyPreviewRotState, md, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    return (ZCamPreviewGeom *)((void *(*)(id, SEL))objc_msgSend)(md, sel_registerName("mutableBytes"));
}

static void zcam_apply_preview_geom(id layer, ZCamPreviewGeom *g, CGRect rect, int turns) {
    if (!layer || !g || g->in_internal || rect.size.width <= 1.0 || rect.size.height <= 1.0) {
        return;
    }
    g->in_internal = 1;
    SEL sBegin = sel_registerName("begin");
    SEL sDis = sel_registerName("setDisableActions:");
    SEL sCommit = sel_registerName("commit");
    SEL sSetAf = sel_registerName("setAffineTransform:");
    SEL sSetFr = sel_registerName("setFrame:");
    SEL sSetPos = sel_registerName("setPosition:");
    SEL sSetBds = sel_registerName("setBounds:");
    Class trCls = objc_lookUpClass("CATransaction");
    if (trCls) {
        ((void(*)(Class, SEL))objc_msgSend)(trCls, sBegin);
        ((void(*)(Class, SEL, BOOL))objc_msgSend)(trCls, sDis, YES);
    }
    if (gCaLayerSetAffineImp) {
        ((void(*)(id, SEL, CGAffineTransform))gCaLayerSetAffineImp)(layer, sSetAf, CGAffineTransformIdentity);
    } else {
        ((void(*)(id, SEL, CGAffineTransform))objc_msgSend)(layer, sSetAf, CGAffineTransformIdentity);
    }
    if (turns == 0) {
        if (gCaLayerSetFrameImp) {
            ((void(*)(id, SEL, CGRect))gCaLayerSetFrameImp)(layer, sSetFr, rect);
        }
    } else {
        const CGPoint center = CGPointMake(rect.origin.x + rect.size.width * 0.5,
                                           rect.origin.y + rect.size.height * 0.5);
        const CGRect bds = (turns & 1)
            ? CGRectMake(0.0, 0.0, rect.size.height, rect.size.width)
            : CGRectMake(0.0, 0.0, rect.size.width, rect.size.height);
        const double ang = (turns == 1) ? 1.5707963267948966
                         : (turns == 2 ? 3.1415926535897932 : -1.5707963267948966);
        ((void(*)(id, SEL, CGPoint))objc_msgSend)(layer, sSetPos, center);
        ((void(*)(id, SEL, CGRect))objc_msgSend)(layer, sSetBds, bds);
        const CGAffineTransform xf = CGAffineTransformMakeRotation(ang);
        if (gCaLayerSetAffineImp) {
            ((void(*)(id, SEL, CGAffineTransform))gCaLayerSetAffineImp)(layer, sSetAf, xf);
        } else {
            ((void(*)(id, SEL, CGAffineTransform))objc_msgSend)(layer, sSetAf, xf);
        }
    }
    if (trCls) {
        ((void(*)(Class, SEL))objc_msgSend)(trCls, sCommit);
    }
    g->last_turns = turns;
    g->geom_applied = 1;
    g->in_internal = 0;
}

static void zcam_prev_set_frame(id self, SEL _cmd, CGRect rect) {
    ZCamPreviewGeom *g = zcam_prev_geom(self, true);
    if (!g || g->in_internal) {
        if (gCaLayerSetFrameImp) {
            ((void(*)(id, SEL, CGRect))gCaLayerSetFrameImp)(self, _cmd, rect);
        }
        return;
    }
    g->client_rect = rect;
    g->has_client_rect = (rect.size.width > 1.0 && rect.size.height > 1.0) ? 1 : 0;
    if (g->has_client_rect) {
        zcam_apply_preview_geom(self, g, rect, g->last_turns);
    } else if (gCaLayerSetFrameImp) {
        ((void(*)(id, SEL, CGRect))gCaLayerSetFrameImp)(self, _cmd, rect);
    }
}

static void zcam_pump_tick(ZizhanSessionCtx *ctx) {
    if (!ctx) {
        return;
    }
    pthread_mutex_lock(&ctx->state_lock);
    const int isRunning = ctx->running;
    const int curPos = ctx->position;
    const uint64_t now_ns = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    const bool needLease = isRunning && (now_ns - ctx->last_lease_ns >= 900000000ull);
    if (needLease) {
        ctx->last_lease_ns = now_ns;
    }
    pthread_mutex_unlock(&ctx->state_lock);

    if (!isRunning || !ctx->frame_buf) {
        return;
    }
    if (needLease) {
        (void)zizhan_cam_ctl_write(zcam_pos_to_cmd(curPos));
    }

    size_t got = ZIZHAN_CAM_TOTAL_XL_BYTES;
    if (sysctlbyname("kern.zizhan_cam_frame", ctx->frame_buf, &got, NULL, 0) != 0 ||
        got < sizeof(ZizhanCamFrameHeader) + 64u) {
        return;
    }
    const ZizhanCamFrameHeader *rawHdr = (const ZizhanCamFrameHeader *)ctx->frame_buf;
    if (!zcam_hdr_payload_valid(rawHdr, got) || rawHdr->seq == ctx->last_seq ||
        rawHdr->sensor_pos != (uint16_t)curPos) {
        return;
    }

    /* Re-verify session is still running on the same lens and snapshot layers/outputs under lock */
    id layersSnap[ZIZHAN_CAM_MAX_PREVIEW_LAYERS];
    id outsSnap[16];
    CFIndex nPrev = 0, nOut = 0;
    pthread_mutex_lock(&ctx->state_lock);
    if (!ctx->running || ctx->position != curPos) {
        pthread_mutex_unlock(&ctx->state_lock);
        return;
    }
    for (unsigned i = 0u; i < ZIZHAN_CAM_MAX_PREVIEW_LAYERS; ++i) {
        if (!ctx->preview_layer_used[i]) {
            continue;
        }
        id layer = objc_loadWeakRetained(&ctx->preview_layers[i]);
        if (layer) {
            layersSnap[nPrev++] = layer;
        } else {
            objc_destroyWeak(&ctx->preview_layers[i]);
            ctx->preview_layers[i] = nil;
            ctx->preview_layer_used[i] = 0u;
        }
    }
    if (ctx->outputs) {
        const CFIndex totalOut = CFArrayGetCount(ctx->outputs);
        for (CFIndex i = 0; i < totalOut && nOut < 16; ++i) {
            id outObj = (id)CFArrayGetValueAtIndex(ctx->outputs, i);
            if (outObj) {
                ((id(*)(id, SEL))objc_msgSend)(outObj, sel_registerName("retain"));
                outsSnap[nOut++] = outObj;
            }
        }
    }
    pthread_mutex_unlock(&ctx->state_lock);

    ctx->last_seq = rawHdr->seq;
    ++ctx->frames_delivered;

    ZizhanCamFrameHeader effHdr = *rawHdr;
    const ZizhanCamFrameHeader *hdr = &effHdr;
    const uint8_t *bgra = ctx->frame_buf + sizeof(ZizhanCamFrameHeader);
    uint8_t *metalBgra = NULL;
    if (rawHdr->flags & ZIZHAN_CAM_FLAG_RAW10) {
        metalBgra = (uint8_t *)malloc(ZIZHAN_CAM_OUT_BYTES);
        if (!metalBgra || !zcam_convert_raw10_to_bgra(&effHdr, bgra, metalBgra)) {
            free(metalBgra);
            for (CFIndex i = 0; i < nPrev; ++i) {
                ((void(*)(id, SEL))objc_msgSend)(layersSnap[i], sel_registerName("release"));
            }
            for (CFIndex i = 0; i < nOut; ++i) {
                ((void(*)(id, SEL))objc_msgSend)(outsSnap[i], sel_registerName("release"));
            }
            return;
        }
        bgra = metalBgra;
    }
    CGImageRef cgImg = zcam_make_cgimage_for_frame(hdr, bgra);
    if (!cgImg) {
        free(metalBgra);
        for (CFIndex i = 0; i < nPrev; ++i) {
            ((void(*)(id, SEL))objc_msgSend)(layersSnap[i], sel_registerName("release"));
        }
        for (CFIndex i = 0; i < nOut; ++i) {
            ((void(*)(id, SEL))objc_msgSend)(outsSnap[i], sel_registerName("release"));
        }
        return;
    }

    /* Keep the latest verified preview CGImage per active lens so shutter capture
     * remains 100% consistent with viewfinder even across transient kernel EBUSY/switch windows. */
    {
        CGImageRef oldCached = NULL;
        const uint64_t cacheNowNs = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        pthread_mutex_lock(&ctx->state_lock);
        if (ctx->running && ctx->position == curPos) {
            oldCached = ctx->last_preview_cgimg;
            CGImageRetain(cgImg);
            ctx->last_preview_cgimg = cgImg;
            ctx->last_preview_pos = curPos;
            ctx->last_preview_ns = cacheNowNs;
        }
        pthread_mutex_unlock(&ctx->state_lock);
        if (oldCached) {
            CGImageRelease(oldCached);
        }
    }

    if (ctx->frames_delivered == 1 || (ctx->frames_delivered % 40u) == 0u) {
        fprintf(stderr, "Zizhan avcap18: frame#%u seq=%u pos=%u %ux%u luma=%u exp=%u gain_q8=%u af_dac=%u flags=0x%x\n",
                ctx->frames_delivered, hdr->seq, hdr->sensor_pos, hdr->width, hdr->height,
                hdr->mean_luma8, hdr->exposure_lines, hdr->analog_gain_q8, hdr->af_dac, hdr->flags);
        fflush(stderr);
    }

    /* 1. Push CGImage to all attached AVCaptureVideoPreviewLayers on main queue.
     * DU-686: Bound in-flight main-queue preview frames to avoid queuing multiple 2.76 MiB
     * CGImages when the main thread is busy (prevents 64 MiB GPU window OutOfMemory bursts). */
    static uint32_t gZCamPreviewInflight = 0u;
    const uint32_t maxInflight = (nPrev > 0) ? (uint32_t)nPrev : 1u;
    const int qCtrl = zizhan_cam_ctl_query();
    const int lidClosed = (int)(((uint32_t)qCtrl >> 6) & 1u);
    const bool allowLayerRot = !boot_option("zizhan_cam_layer_rot=0");
    for (CFIndex i = 0; i < nPrev; ++i) {
        id layer = layersSnap[i]; /* ownership of snapshot retain */
        if (!zizhan_cam_preview_inflight_try_acquire(&gZCamPreviewInflight, maxInflight)) {
            ((void(*)(id, SEL))objc_msgSend)(layer, sel_registerName("release"));
            continue;
        }
        CGImageRetain(cgImg);
        dispatch_async(dispatch_get_main_queue(), ^{
            if (allowLayerRot) {
                const long winOri = zcam_current_win_ori_safe();
                const int turns = zizhan_cam_preview_quarter_turns_cw(lidClosed, winOri);
                ZCamPreviewGeom *g = zcam_prev_geom(layer, true);
                if (g && (!g->geom_applied || turns != g->last_turns)) {
                    CGRect target = g->has_client_rect ? g->client_rect : CGRectZero;
                    if (!g->has_client_rect) {
                        id sup = ((id(*)(id, SEL))objc_msgSend)(layer, sel_registerName("superlayer"));
                        if (sup) {
                            target = ((CGRect(*)(id, SEL))objc_msgSend)(sup, sel_registerName("bounds"));
                        }
                    }
                    if (target.size.width > 1.0 && target.size.height > 1.0) {
                        zcam_apply_preview_geom(layer, g, target, turns);
                    }
                }
            }
            ((void(*)(id, SEL, id))objc_msgSend)(layer, sel_registerName("setContents:"), (id)cgImg);
            CGImageRelease(cgImg);
            ((void(*)(id, SEL))objc_msgSend)(layer, sel_registerName("release"));
            (void)zizhan_cam_preview_inflight_release(&gZCamPreviewInflight);
        });
    }

    /* 2. Deliver to attached outputs (VideoDataOutput, MetadataOutput QR) */
    Class voutCls = objc_lookUpClass("AVCaptureVideoDataOutput");
    Class moutCls = objc_lookUpClass("AVCaptureMetadataOutput");

    for (CFIndex i = 0; i < nOut; ++i) {
        id outObj = outsSnap[i];

        /* 2a. AVCaptureVideoDataOutput -> CMSampleBufferRef */
        if (voutCls && ((BOOL(*)(id, SEL, Class))objc_msgSend)(outObj, sel_registerName("isKindOfClass:"), voutCls)) {
            zcam_resolve_media_syms();
            ZizhanOutDelegate *vd = zcam_out_del(outObj, &kKeyVoutState, false);
            id del = nil;
            dispatch_queue_t dq = NULL;
            zcam_out_del_snapshot(vd, &del, &dq);
            SEL sCb = sel_registerName("captureOutput:didOutputSampleBuffer:fromConnection:");
            bool dispatched = false;
            if (del && p_CVPixelBufferCreate && p_CMVideoFormatDescriptionCreateForImageBuffer &&
                p_CMSampleBufferCreateReadyWithImageBuffer &&
                ((BOOL(*)(id, SEL, SEL))objc_msgSend)(del, sel_registerName("respondsToSelector:"), sCb)) {
                ZCamCVPixelBufferRef pxBuf = NULL;
                if (p_CVPixelBufferCreate(NULL, hdr->width, hdr->height, 0x42475241u, NULL, &pxBuf) == 0 && pxBuf) {
                    p_CVPixelBufferLockBaseAddress(pxBuf, 0);
                    uint8_t *dst = (uint8_t *)p_CVPixelBufferGetBaseAddress(pxBuf);
                    const size_t dstStride = p_CVPixelBufferGetBytesPerRow(pxBuf);
                    const size_t rowBytes = (size_t)hdr->width * 4u;
                    if (dst && dstStride >= rowBytes) {
                        for (uint32_t y = 0; y < hdr->height; ++y) {
                            memcpy(dst + (size_t)y * dstStride, bgra + (size_t)y * hdr->stride, rowBytes);
                        }
                    }
                    p_CVPixelBufferUnlockBaseAddress(pxBuf, 0);
                    ZCamCMVideoFormatDescRef fmt = NULL;
                    if (dst && dstStride >= rowBytes &&
                        p_CMVideoFormatDescriptionCreateForImageBuffer(NULL, pxBuf, &fmt) == 0 && fmt) {
                        ZCamCMSampleTimingInfo timing = {
                            .duration = {1, 20, 1u, 0},
                            .presentationTimeStamp = {(int64_t)hdr->timestamp_ns, 1000000000, 1u, 0},
                            .decodeTimeStamp = {0, 0, 0u, 0}
                        };
                        ZCamCMSampleBufferRef sbuf = NULL;
                        if (p_CMSampleBufferCreateReadyWithImageBuffer(NULL, pxBuf, fmt, &timing, &sbuf) == 0 && sbuf) {
                            dispatch_queue_t q = dq ? dq : dispatch_get_main_queue();
                            ((id(*)(id, SEL))objc_msgSend)(outObj, sel_registerName("retain"));
                            dispatched = true;
                            dispatch_async(q, ^{
                                void *delPool = objc_autoreleasePoolPush();
                                ((void(*)(id, SEL, id, ZCamCMSampleBufferRef, id))objc_msgSend)(del, sCb, outObj, sbuf, nil);
                                CFRelease((CFTypeRef)sbuf);
                                ((void(*)(id, SEL))objc_msgSend)(outObj, sel_registerName("release"));
                                ((void(*)(id, SEL))objc_msgSend)(del, sel_registerName("release"));
                                objc_autoreleasePoolPop(delPool);
                            });
                        }
                        CFRelease((CFTypeRef)fmt);
                    }
                    CFRelease((CFTypeRef)pxBuf);
                }
            }
            if (!dispatched && del) {
                ((void(*)(id, SEL))objc_msgSend)(del, sel_registerName("release"));
            }
            if (dq) {
                dispatch_release(dq);
            }
        }

        /* 2b. AVCaptureMetadataOutput -> fast ISO-18004 C QR scan (~0.2 ms) + CoreImage fallback at ~5 Hz */
        if (moutCls && (ctx->frames_delivered % 4u) == 1u &&
            ((BOOL(*)(id, SEL, Class))objc_msgSend)(outObj, sel_registerName("isKindOfClass:"), moutCls)) {
            ZizhanOutDelegate *md = zcam_out_del(outObj, &kKeyMoutState, false);
            id del = nil;
            dispatch_queue_t dq = NULL;
            zcam_out_del_snapshot(md, &del, &dq);
            SEL sMetaCb = sel_registerName("captureOutput:didOutputMetadataObjects:fromConnection:");
            bool dispatched = false;
            if (del && ((BOOL(*)(id, SEL, SEL))objc_msgSend)(del, sel_registerName("respondsToSelector:"), sMetaCb)) {
                Class mutArrCls = objc_lookUpClass("NSMutableArray");
                id metaArr = (mutArrCls && gZizhanCamQrMetaCls)
                             ? ((id(*)(Class, SEL))objc_msgSend)(mutArrCls, sel_registerName("array")) : nil;

                /* Fast path (< 0.3 ms, never stalls the 20 fps preview queue): ISO-18004 V1..V6 scanner */
                if (metaArr) {
                    char qr_str[256] = {0};
                    uint16_t qr_box[4] = {0};
                    if (zizhan_qr_scan_bgra(bgra, hdr->width, hdr->height, hdr->stride,
                                            qr_str, sizeof(qr_str), qr_box)) {
                        id msg = zizhan_nsstr(qr_str);
                        if (msg) {
                            id qrObj = ((id(*)(Class, SEL))objc_msgSend)(gZizhanCamQrMetaCls, sel_registerName("alloc"));
                            qrObj = ((id(*)(id, SEL))gNsObjectInitImp)(qrObj, sel_registerName("init"));
                            objc_setAssociatedObject(qrObj, &kKeyQrString, msg, OBJC_ASSOCIATION_COPY_NONATOMIC);
                            if (hdr->width && hdr->height) {
                                CGRect norm = CGRectMake((double)qr_box[0] / hdr->width,
                                                         (double)qr_box[1] / hdr->height,
                                                         (double)qr_box[2] / hdr->width,
                                                         (double)qr_box[3] / hdr->height);
                                id rv = zcam_box_cgrect(norm);
                                if (rv) {
                                    objc_setAssociatedObject(qrObj, &kKeyQrBounds, rv, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
                                }
                            }
                            ((void(*)(id, SEL, id))objc_msgSend)(metaArr, sel_registerName("addObject:"), qrObj);
                            ((void(*)(id, SEL))objc_msgSend)(qrObj, sel_registerName("release"));
                        }
                    }
                }

                /* CoreImage CIDetectorTypeQRCode fallback (Phase 73: bounded to every 60th frame,
                 * kCIContextCacheIntermediates=false + clearCaches after each call so CoreImage
                 * never pins 128 MiB of Metal intermediates in Camera's GPU window). */
                if (metaArr && ((unsigned long(*)(id, SEL))objc_msgSend)(metaArr, sel_registerName("count")) == 0ul &&
                    zizhan_cam_should_run_ci_qr(ctx->frames_delivered, boot_option("zizhan_cam_ci_qr=0") ? 1 : 0)) {
                    if (!ctx->qr_detector) {
                        void *ciHdl = dlopen("/System/Library/Frameworks/CoreImage.framework/CoreImage", RTLD_LAZY);
                        zizhan_ci_sw_policy();
                        const CFStringRef *kSwKey = ciHdl ? (const CFStringRef *)dlsym(ciHdl, "kCIContextUseSoftwareRenderer") : NULL;
                        const CFStringRef *kCacheKey = ciHdl ? (const CFStringRef *)dlsym(ciHdl, "kCIContextCacheIntermediates") : NULL;
                        CFStringRef swKey = (kSwKey && *kSwKey) ? *kSwKey : CFSTR("use_software_renderer");
                        CFStringRef cacheKey = (kCacheKey && *kCacheKey) ? *kCacheKey : CFSTR("cache_intermediates");
                        const void *keys[2] = { swKey, cacheKey };
                        const void *vals[2] = { kCFBooleanTrue, kCFBooleanFalse };
                        CFDictionaryRef swOpts = CFDictionaryCreate(NULL, keys, vals, 2,
                            &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
                        Class ciCtxCls = objc_lookUpClass("CIContext");
                        Class ciDetCls = objc_lookUpClass("CIDetector");
                        if (ciCtxCls && ciDetCls && swOpts) {
                            if (ctx->ci_context) {
                                ((void(*)(id, SEL))objc_msgSend)(ctx->ci_context, sel_registerName("release"));
                                ctx->ci_context = nil;
                            }
                            ctx->ci_context = zcam_create_sw_cicontext(nil, (id)swOpts);
                            ctx->qr_detector = ctx->ci_context ? ((id(*)(Class, SEL, id, id, id))objc_msgSend)(
                                ciDetCls, sel_registerName("detectorOfType:context:options:"),
                                zizhan_nsstr("CIDetectorTypeQRCode"), ctx->ci_context, (id)swOpts) : nil;
                            if (ctx->qr_detector) {
                                ((id(*)(id, SEL))objc_msgSend)(ctx->qr_detector, sel_registerName("retain"));
                            } else if (ctx->ci_context) {
                                ((void(*)(id, SEL))objc_msgSend)(ctx->ci_context, sel_registerName("release"));
                                ctx->ci_context = nil;
                            }
                        }
                        if (swOpts) {
                            CFRelease(swOpts);
                        }
                    }
                    Class ciImgCls = objc_lookUpClass("CIImage");
                    if (ctx->qr_detector && ciImgCls) {
                        id ciImg = ((id(*)(Class, SEL, CGImageRef))objc_msgSend)(ciImgCls, sel_registerName("imageWithCGImage:"), cgImg);
                        id feats = ciImg ? ((id(*)(id, SEL, id))objc_msgSend)(ctx->qr_detector, sel_registerName("featuresInImage:"), ciImg) : nil;
                        unsigned long fcnt = feats ? ((unsigned long(*)(id, SEL))objc_msgSend)(feats, sel_registerName("count")) : 0ul;
                        const uint32_t ciW = (uint32_t)CGImageGetWidth(cgImg);
                        const uint32_t ciH = (uint32_t)CGImageGetHeight(cgImg);
                        SEL sFeatBds = sel_registerName("bounds");
                        for (unsigned long k = 0; k < fcnt; ++k) {
                            id feat = ((id(*)(id, SEL, unsigned long))objc_msgSend)(feats, sel_registerName("objectAtIndex:"), k);
                            SEL sMsg = sel_registerName("messageString");
                            id msg = (feat && ((BOOL(*)(id, SEL, SEL))objc_msgSend)(feat, sel_registerName("respondsToSelector:"), sMsg))
                                     ? ((id(*)(id, SEL))objc_msgSend)(feat, sMsg) : nil;
                            if (!msg) {
                                continue;
                            }
                            id qrObj = ((id(*)(Class, SEL))objc_msgSend)(gZizhanCamQrMetaCls, sel_registerName("alloc"));
                            qrObj = ((id(*)(id, SEL))gNsObjectInitImp)(qrObj, sel_registerName("init"));
                            objc_setAssociatedObject(qrObj, &kKeyQrString, msg, OBJC_ASSOCIATION_COPY_NONATOMIC);
                            if (((BOOL(*)(id, SEL, SEL))objc_msgSend)(feat, sel_registerName("respondsToSelector:"), sFeatBds)) {
                                CGRect fb = ((CGRect(*)(id, SEL))objc_msgSend)(feat, sFeatBds);
                                double norm4[4] = {0.0, 0.0, 0.0, 0.0};
                                if (zizhan_cam_norm_qr_from_ci_bounds(fb.origin.x, fb.origin.y,
                                                                      fb.size.width, fb.size.height,
                                                                      ciW, ciH, norm4)) {
                                    id rv = zcam_box_cgrect(CGRectMake(norm4[0], norm4[1], norm4[2], norm4[3]));
                                    if (rv) {
                                        objc_setAssociatedObject(qrObj, &kKeyQrBounds, rv, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
                                    }
                                }
                            }
                            ((void(*)(id, SEL, id))objc_msgSend)(metaArr, sel_registerName("addObject:"), qrObj);
                            ((void(*)(id, SEL))objc_msgSend)(qrObj, sel_registerName("release"));
                        }
                        if (ctx->ci_context &&
                            ((BOOL(*)(id, SEL, SEL))objc_msgSend)(ctx->ci_context, sel_registerName("respondsToSelector:"), sel_registerName("clearCaches"))) {
                            ((void(*)(id, SEL))objc_msgSend)(ctx->ci_context, sel_registerName("clearCaches"));
                        }
                    }
                }
                if (metaArr && ((unsigned long(*)(id, SEL))objc_msgSend)(metaArr, sel_registerName("count")) > 0ul) {
                    ((id(*)(id, SEL))objc_msgSend)(metaArr, sel_registerName("retain"));
                    ((id(*)(id, SEL))objc_msgSend)(outObj, sel_registerName("retain"));
                    dispatch_queue_t q = dq ? dq : dispatch_get_main_queue();
                    dispatched = true;
                    dispatch_async(q, ^{
                        ((void(*)(id, SEL, id, id, id))objc_msgSend)(del, sMetaCb, outObj, metaArr, nil);
                        ((void(*)(id, SEL))objc_msgSend)(metaArr, sel_registerName("release"));
                        ((void(*)(id, SEL))objc_msgSend)(outObj, sel_registerName("release"));
                        ((void(*)(id, SEL))objc_msgSend)(del, sel_registerName("release"));
                    });
                }
            }
            if (!dispatched && del) {
                ((void(*)(id, SEL))objc_msgSend)(del, sel_registerName("release"));
            }
            if (dq) {
                dispatch_release(dq);
            }
        }
        ((void(*)(id, SEL))objc_msgSend)(outObj, sel_registerName("release"));
    }

    CGImageRelease(cgImg);
    free(metalBgra);
}

/* --- AVCaptureSession method hooks --- */
static void zcam_sess_stop(id self, SEL _cmd);

static void zcam_sess_dealloc(id self, SEL _cmd) {
    ZizhanSessionCtx *ctx = zcam_get_sess_ctx(self, false);
    if (ctx) {
        zcam_sess_stop(self, sel_registerName("stopRunning"));
        CFMutableArrayRef oldInputs = NULL;
        CFMutableArrayRef oldOutputs = NULL;
        id layersToClear[ZIZHAN_CAM_MAX_PREVIEW_LAYERS];
        unsigned nLayersToClear = 0u;

        pthread_mutex_lock(&ctx->state_lock);
        ctx->running = 0;
        CGImageRef oldCached = ctx->last_preview_cgimg;
        ctx->last_preview_cgimg = NULL;
        ctx->last_preview_pos = 0;
        ctx->last_preview_ns = 0ull;
        oldOutputs = ctx->outputs;
        ctx->outputs = NULL;
        oldInputs = ctx->inputs;
        ctx->inputs = NULL;
        for (unsigned i = 0u; i < ZIZHAN_CAM_MAX_PREVIEW_LAYERS; ++i) {
            if (ctx->preview_layer_used[i]) {
                id layer = objc_loadWeakRetained(&ctx->preview_layers[i]);
                if (layer) {
                    layersToClear[nLayersToClear++] = layer;
                }
                objc_destroyWeak(&ctx->preview_layers[i]);
                ctx->preview_layers[i] = nil;
                ctx->preview_layer_used[i] = 0u;
            }
        }
        dispatch_queue_t q = ctx->queue;
        ctx->queue = NULL;
        pthread_mutex_unlock(&ctx->state_lock);
        if (oldCached) {
            CGImageRelease(oldCached);
        }

        /* Release CF collections and clear weak boxes AFTER unlocking ctx->state_lock
         * so re-entrant output/input deallocations can never deadlock on state_lock. */
        if (oldOutputs) {
            const CFIndex nOut = CFArrayGetCount(oldOutputs);
            for (CFIndex i = 0; i < nOut; ++i) {
                id outObj = (id)CFArrayGetValueAtIndex(oldOutputs, i);
                if (outObj) {
                    zcam_set_weak_assoc(outObj, &kKeyPreviewSession, nil);
                }
            }
            CFRelease(oldOutputs);
        }
        for (unsigned i = 0u; i < nLayersToClear; ++i) {
            zcam_set_weak_assoc(layersToClear[i], &kKeyPreviewSession, nil);
            ((void(*)(id, SEL))objc_msgSend)(layersToClear[i], sel_registerName("release"));
        }
        if (oldInputs) {
            CFRelease(oldInputs);
        }

        pthread_mutex_lock(&gAvCapSwizzleLock);
        objc_setAssociatedObject(self, &kKeySessionState, nil, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
        pthread_mutex_unlock(&gAvCapSwizzleLock);

        /* Free pump buffers asynchronously on serial pump queue after any in-flight tick/stop blocks */
        if (q) {
            dispatch_async(q, ^{
                if (ctx->qr_detector) {
                    ((void(*)(id, SEL))objc_msgSend)(ctx->qr_detector, sel_registerName("release"));
                }
                if (ctx->ci_context) {
                    ((void(*)(id, SEL))objc_msgSend)(ctx->ci_context, sel_registerName("release"));
                }
                free(ctx->frame_buf);
                pthread_mutex_destroy(&ctx->state_lock);
                free(ctx);
            });
            dispatch_release(q);
        } else {
            if (ctx->qr_detector) {
                ((void(*)(id, SEL))objc_msgSend)(ctx->qr_detector, sel_registerName("release"));
            }
            if (ctx->ci_context) {
                ((void(*)(id, SEL))objc_msgSend)(ctx->ci_context, sel_registerName("release"));
            }
            free(ctx->frame_buf);
            pthread_mutex_destroy(&ctx->state_lock);
            free(ctx);
        }
    }
    if (gNsObjectDeallocImp) {
        ((void(*)(id, SEL))gNsObjectDeallocImp)(self, _cmd);
    }
}

static BOOL zcam_sess_can_add_in(id self, SEL _cmd, id inp) {
    (void)self; (void)_cmd;
    return inp != nil ? YES : NO;
}

static void zcam_sess_add_in(id self, SEL _cmd, id inp) {
    (void)_cmd;
    if (!inp) {
        return;
    }
    ZizhanSessionCtx *ctx = zcam_get_sess_ctx(self, true);
    if (ctx) {
        id dev = objc_getAssociatedObject(inp, &kKeyInputDev);
        long pos = dev ? (long)(intptr_t)objc_getAssociatedObject(dev, &kKeyDevPos) : 1;
        const int newPos = (pos == 2) ? 2 : (pos == 4 ? 4 : 1);
        id prevIn[8];
        unsigned nPrevIn = 0u;
        pthread_mutex_lock(&ctx->state_lock);
        if (ctx->inputs) {
            const CFIndex n = CFArrayGetCount(ctx->inputs);
            for (CFIndex i = 0; i < n && nPrevIn < 8u; ++i) {
                id old = (id)CFArrayGetValueAtIndex(ctx->inputs, i);
                if (old) {
                    ((id(*)(id, SEL))objc_msgSend)(old, sel_registerName("retain"));
                    prevIn[nPrevIn++] = old;
                }
            }
            CFArrayRemoveAllValues(ctx->inputs);
            CFArrayAppendValue(ctx->inputs, (const void *)inp);
        }
        const int prevPos = ctx->position;
        CGImageRef oldCached = NULL;
        if (prevPos != newPos) {
            ctx->last_seq = 0u;
            oldCached = ctx->last_preview_cgimg;
            ctx->last_preview_cgimg = NULL;
            ctx->last_preview_pos = 0;
            ctx->last_preview_ns = 0ull;
        }
        ctx->position = newPos;
        const int wasRunning = ctx->running;
        if (wasRunning) {
            ctx->last_lease_ns = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        }
        pthread_mutex_unlock(&ctx->state_lock);
        if (oldCached) {
            CGImageRelease(oldCached);
        }
        if (prevPos != newPos) {
            zcam_metal_isp_reset_smooth();
        }
        for (unsigned i = 0u; i < nPrevIn; ++i) {
            ((void(*)(id, SEL))objc_msgSend)(prevIn[i], sel_registerName("release"));
        }
        if (wasRunning) {
            zcam_negotiate_raw10_mode();
            (void)zizhan_cam_ctl_write(zcam_pos_to_cmd(newPos));
        }
    }
}

static void zcam_sess_rem_in(id self, SEL _cmd, id inp) {
    (void)_cmd; (void)inp;
    ZizhanSessionCtx *ctx = zcam_get_sess_ctx(self, false);
    if (ctx) {
        id prevIn[8];
        unsigned nPrevIn = 0u;
        pthread_mutex_lock(&ctx->state_lock);
        if (ctx->inputs) {
            const CFIndex n = CFArrayGetCount(ctx->inputs);
            for (CFIndex i = 0; i < n && nPrevIn < 8u; ++i) {
                id old = (id)CFArrayGetValueAtIndex(ctx->inputs, i);
                if (old) {
                    ((id(*)(id, SEL))objc_msgSend)(old, sel_registerName("retain"));
                    prevIn[nPrevIn++] = old;
                }
            }
            CFArrayRemoveAllValues(ctx->inputs);
        }
        pthread_mutex_unlock(&ctx->state_lock);
        for (unsigned i = 0u; i < nPrevIn; ++i) {
            ((void(*)(id, SEL))objc_msgSend)(prevIn[i], sel_registerName("release"));
        }
    }
}

static id zcam_sess_inputs(id self, SEL _cmd) {
    (void)_cmd;
    ZizhanSessionCtx *ctx = zcam_get_sess_ctx(self, true);
    Class arrCls = objc_lookUpClass("NSArray");
    if (!ctx || !arrCls) {
        return zcam_dev_empty_array(self, _cmd);
    }
    id items[8];
    unsigned long cnt = 0ul;
    pthread_mutex_lock(&ctx->state_lock);
    if (ctx->inputs) {
        const CFIndex n = CFArrayGetCount(ctx->inputs);
        for (CFIndex i = 0; i < n && cnt < 8ul; ++i) {
            items[cnt++] = (id)CFArrayGetValueAtIndex(ctx->inputs, i);
        }
    }
    pthread_mutex_unlock(&ctx->state_lock);
    return ((id(*)(Class, SEL, const id *, unsigned long))objc_msgSend)(
        arrCls, sel_registerName("arrayWithObjects:count:"), items, cnt);
}

static BOOL zcam_sess_can_add_out(id self, SEL _cmd, id outObj) {
    (void)_cmd; (void)self;
    return outObj != nil ? YES : NO;
}

static void zcam_sess_add_out(id self, SEL _cmd, id outObj) {
    (void)_cmd;
    ZizhanSessionCtx *ctx = zcam_get_sess_ctx(self, true);
    if (ctx && outObj) {
        zcam_set_weak_assoc(outObj, &kKeyPreviewSession, self);
        pthread_mutex_lock(&ctx->state_lock);
        if (ctx->outputs) {
            bool dup = false;
            const CFIndex n = CFArrayGetCount(ctx->outputs);
            for (CFIndex i = 0; i < n; ++i) {
                if (CFArrayGetValueAtIndex(ctx->outputs, i) == (const void *)outObj) {
                    dup = true;
                    break;
                }
            }
            if (!dup) {
                CFArrayAppendValue(ctx->outputs, (const void *)outObj);
            }
        }
        pthread_mutex_unlock(&ctx->state_lock);
    }
}

static void zcam_sess_rem_out(id self, SEL _cmd, id outObj) {
    (void)_cmd;
    ZizhanSessionCtx *ctx = zcam_get_sess_ctx(self, false);
    if (!ctx || !outObj) {
        return;
    }
    zcam_set_weak_assoc(outObj, &kKeyPreviewSession, nil);
    id removed[16];
    unsigned nRemoved = 0u;
    pthread_mutex_lock(&ctx->state_lock);
    if (ctx->outputs) {
        for (CFIndex i = CFArrayGetCount(ctx->outputs) - 1; i >= 0; --i) {
            if (CFArrayGetValueAtIndex(ctx->outputs, i) == (const void *)outObj) {
                if (nRemoved < 16u) {
                    ((id(*)(id, SEL))objc_msgSend)(outObj, sel_registerName("retain"));
                    removed[nRemoved++] = outObj;
                }
                CFArrayRemoveValueAtIndex(ctx->outputs, i);
            }
        }
    }
    pthread_mutex_unlock(&ctx->state_lock);
    for (unsigned i = 0u; i < nRemoved; ++i) {
        ((void(*)(id, SEL))objc_msgSend)(removed[i], sel_registerName("release"));
    }
}

static id zcam_sess_outputs(id self, SEL _cmd) {
    (void)_cmd;
    ZizhanSessionCtx *ctx = zcam_get_sess_ctx(self, true);
    Class arrCls = objc_lookUpClass("NSArray");
    if (!ctx || !arrCls) {
        return zcam_dev_empty_array(self, _cmd);
    }
    id items[16];
    unsigned long cnt = 0ul;
    pthread_mutex_lock(&ctx->state_lock);
    if (ctx->outputs) {
        const CFIndex n = CFArrayGetCount(ctx->outputs);
        for (CFIndex i = 0; i < n && cnt < 16ul; ++i) {
            items[cnt++] = (id)CFArrayGetValueAtIndex(ctx->outputs, i);
        }
    }
    pthread_mutex_unlock(&ctx->state_lock);
    return ((id(*)(Class, SEL, const id *, unsigned long))objc_msgSend)(
        arrCls, sel_registerName("arrayWithObjects:count:"), items, cnt);
}

static BOOL zcam_sess_can_preset(id self, SEL _cmd, id preset) { (void)self; (void)_cmd; (void)preset; return YES; }
static void zcam_sess_set_preset(id self, SEL _cmd, id preset) { (void)self; (void)_cmd; (void)preset; }
static id zcam_sess_get_preset(id self, SEL _cmd) { (void)self; (void)_cmd; return zizhan_nsstr("AVCaptureSessionPresetHigh"); }
static void zcam_sess_cfg_noop(id self, SEL _cmd) { (void)self; (void)_cmd; }

static BOOL zcam_sess_is_running(id self, SEL _cmd) {
    (void)_cmd;
    ZizhanSessionCtx *ctx = zcam_get_sess_ctx(self, false);
    if (!ctx) {
        return NO;
    }
    pthread_mutex_lock(&ctx->state_lock);
    const int r = ctx->running;
    pthread_mutex_unlock(&ctx->state_lock);
    return r ? YES : NO;
}

static void zcam_sess_start(id self, SEL _cmd) {
    (void)_cmd;
    ZizhanSessionCtx *ctx = zcam_get_sess_ctx(self, true);
    if (!ctx) {
        return;
    }
    pthread_mutex_lock(&ctx->state_lock);
    if (ctx->running || !ctx->queue) {
        pthread_mutex_unlock(&ctx->state_lock);
        return;
    }
    dispatch_source_t t = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, ctx->queue);
    if (!t) {
        pthread_mutex_unlock(&ctx->state_lock);
        return;
    }
    ctx->running = 1;
    ctx->last_lease_ns = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    const int pos = ctx->position;
    dispatch_source_set_timer(t, dispatch_time(DISPATCH_TIME_NOW, 40 * NSEC_PER_MSEC),
                              50 * NSEC_PER_MSEC, 5 * NSEC_PER_MSEC);
    dispatch_source_set_event_handler(t, ^{
        void *tickPool = objc_autoreleasePoolPush();
        zcam_pump_tick(ctx);
        objc_autoreleasePoolPop(tickPool);
    });
    ctx->timer = t;
    /* Phase 80: Resume timer while holding state_lock so a concurrent stopRunning can never
     * cancel+release a suspended dispatch_source_t (SIGILL) or race dispatch_resume() (UAF). */
    dispatch_resume(t);
    pthread_mutex_unlock(&ctx->state_lock);

    zcam_negotiate_raw10_mode();
    const int cmd = zcam_pos_to_cmd(pos);
    int rc = zizhan_cam_ctl_write(cmd);
    fprintf(stderr, "Zizhan avcap18: startRunning (%s) pos=%d cmd=%d ctl_rc=%d\n",
            getprogname() ? getprogname() : "?", pos, cmd, rc);
    fflush(stderr);
}

static void zcam_sess_stop(id self, SEL _cmd) {
    (void)_cmd;
    ZizhanSessionCtx *ctx = zcam_get_sess_ctx(self, false);
    if (!ctx) {
        return;
    }
    id layersToClear[ZIZHAN_CAM_MAX_PREVIEW_LAYERS];
    unsigned nLayersToClear = 0u;
    pthread_mutex_lock(&ctx->state_lock);
    if (!ctx->running) {
        pthread_mutex_unlock(&ctx->state_lock);
        return;
    }
    ctx->running = 0;
    ctx->last_seq = 0u;
    CGImageRef oldCached = ctx->last_preview_cgimg;
    ctx->last_preview_cgimg = NULL;
    ctx->last_preview_pos = 0;
    ctx->last_preview_ns = 0ull;
    dispatch_source_t t = ctx->timer;
    ctx->timer = NULL;
    dispatch_queue_t q = ctx->queue;
    if (q) {
        dispatch_retain(q);
    }
    for (unsigned i = 0u; i < ZIZHAN_CAM_MAX_PREVIEW_LAYERS; ++i) {
        if (ctx->preview_layer_used[i]) {
            id lyr = objc_loadWeakRetained(&ctx->preview_layers[i]);
            if (lyr) {
                layersToClear[nLayersToClear++] = lyr;
            }
        }
    }
    pthread_mutex_unlock(&ctx->state_lock);
    if (oldCached) {
        CGImageRelease(oldCached);
    }
    zcam_metal_isp_reset_smooth();

    if (t) {
        dispatch_source_cancel(t);
        dispatch_release(t);
    }
    /* DU-686: Drop the retained preview CGImage on stopRunning so QuartzCore immediately
     * releases its 960x720 GPU backing texture inside 64 MiB KindLight client windows. */
    for (unsigned i = 0u; i < nLayersToClear; ++i) {
        id layer = layersToClear[i];
        dispatch_async(dispatch_get_main_queue(), ^{
            ((void(*)(id, SEL, id))objc_msgSend)(layer, sel_registerName("setContents:"), nil);
            ((void(*)(id, SEL))objc_msgSend)(layer, sel_registerName("release"));
        });
    }
    (void)zizhan_cam_ctl_write(ZIZHAN_CAM_CMD_OFF);
    if (q) {
        /* Serialize final OFF + CoreImage cache purge after any in-flight zcam_pump_tick */
        dispatch_async(q, ^{
            pthread_mutex_lock(&ctx->state_lock);
            const int stillOff = !ctx->running;
            pthread_mutex_unlock(&ctx->state_lock);
            if (stillOff) {
                if (ctx->ci_context &&
                    ((BOOL(*)(id, SEL, SEL))objc_msgSend)(ctx->ci_context, sel_registerName("respondsToSelector:"), sel_registerName("clearCaches"))) {
                    ((void(*)(id, SEL))objc_msgSend)(ctx->ci_context, sel_registerName("clearCaches"));
                }
                (void)zizhan_cam_ctl_write(ZIZHAN_CAM_CMD_OFF);
            }
        });
        dispatch_release(q);
    }
    fprintf(stderr, "Zizhan avcap18: stopRunning (%s) delivered=%u\n",
            getprogname() ? getprogname() : "?", ctx->frames_delivered);
    fflush(stderr);
}

/* --- Preview Layer (PongZizhanPreviewLayer18 : AVCaptureVideoPreviewLayer with CALayer init/dealloc) --- */
static void zcam_detach_preview_from_sess(id layer, id oldSess) {
    if (!layer || !oldSess) {
        return;
    }
    ZizhanSessionCtx *oldCtx = zcam_get_sess_ctx(oldSess, false);
    if (!oldCtx) {
        return;
    }
    id keepAlive[ZIZHAN_CAM_MAX_PREVIEW_LAYERS];
    unsigned nKeep = 0u;
    pthread_mutex_lock(&oldCtx->state_lock);
    for (unsigned i = 0u; i < ZIZHAN_CAM_MAX_PREVIEW_LAYERS; ++i) {
        if (!oldCtx->preview_layer_used[i]) {
            continue;
        }
        id loaded = objc_loadWeakRetained(&oldCtx->preview_layers[i]);
        if (loaded) {
            keepAlive[nKeep++] = loaded;
        }
        if (!loaded || loaded == layer) {
            objc_destroyWeak(&oldCtx->preview_layers[i]);
            oldCtx->preview_layers[i] = nil;
            oldCtx->preview_layer_used[i] = 0u;
        }
    }
    pthread_mutex_unlock(&oldCtx->state_lock);
    for (unsigned i = 0u; i < nKeep; ++i) {
        ((void(*)(id, SEL))objc_msgSend)(keepAlive[i], sel_registerName("release"));
    }
}

static void zcam_attach_preview(id layer, id session) {
    if (!layer) {
        return;
    }
    id oldSess = zcam_load_weak_assoc_retained(layer, &kKeyPreviewSession);
    if (oldSess && oldSess != session) {
        zcam_detach_preview_from_sess(layer, oldSess);
    }
    zcam_set_weak_assoc(layer, &kKeyPreviewSession, session);
    if (oldSess) {
        ((void(*)(id, SEL))objc_msgSend)(oldSess, sel_registerName("release"));
    }
    ((void(*)(id, SEL, id))objc_msgSend)(layer, sel_registerName("setContentsGravity:"), zizhan_nsstr("resizeAspectFill"));
    if (session) {
        ZizhanSessionCtx *ctx = zcam_get_sess_ctx(session, true);
        if (ctx) {
            id keepAlive[ZIZHAN_CAM_MAX_PREVIEW_LAYERS];
            unsigned nKeep = 0u;
            int freeIdx = -1;
            bool dup = false;
            pthread_mutex_lock(&ctx->state_lock);
            for (unsigned i = 0u; i < ZIZHAN_CAM_MAX_PREVIEW_LAYERS; ++i) {
                if (!ctx->preview_layer_used[i]) {
                    if (freeIdx < 0) {
                        freeIdx = (int)i;
                    }
                    continue;
                }
                id loaded = objc_loadWeakRetained(&ctx->preview_layers[i]);
                if (!loaded) {
                    objc_destroyWeak(&ctx->preview_layers[i]);
                    ctx->preview_layers[i] = nil;
                    ctx->preview_layer_used[i] = 0u;
                    if (freeIdx < 0) {
                        freeIdx = (int)i;
                    }
                    continue;
                }
                keepAlive[nKeep++] = loaded;
                if (loaded == layer) {
                    dup = true;
                }
            }
            if (!dup && freeIdx >= 0) {
                (void)objc_storeWeak(&ctx->preview_layers[freeIdx], layer);
                ctx->preview_layer_used[freeIdx] = 1u;
            }
            pthread_mutex_unlock(&ctx->state_lock);
            for (unsigned i = 0u; i < nKeep; ++i) {
                ((void(*)(id, SEL))objc_msgSend)(keepAlive[i], sel_registerName("release"));
            }
        }
    }
}

static void zcam_prev_dealloc(id self, SEL _cmd) {
    id oldSess = zcam_load_weak_assoc_retained(self, &kKeyPreviewSession);
    if (oldSess) {
        zcam_detach_preview_from_sess(self, oldSess);
    }
    zcam_set_weak_assoc(self, &kKeyPreviewSession, nil);
    if (oldSess) {
        ((void(*)(id, SEL))objc_msgSend)(oldSess, sel_registerName("release"));
    }
    if (gCaLayerDeallocImp) {
        ((void(*)(id, SEL))gCaLayerDeallocImp)(self, _cmd);
    }
}

static void zcam_prev_set_gravity(id self, SEL _cmd, id grav) {
    (void)_cmd;
    objc_setAssociatedObject(self, &kKeyPreviewGravity, grav, OBJC_ASSOCIATION_COPY_NONATOMIC);
    const char *g = grav ? ((const char *(*)(id, SEL))objc_msgSend)(grav, sel_registerName("UTF8String")) : NULL;
    const char *caGrav = "resizeAspectFill";
    if (g && strstr(g, "ResizeAspect") && !strstr(g, "Fill")) {
        caGrav = "resizeAspect";
    } else if (g && !strcmp(g, "AVLayerVideoGravityResize")) {
        caGrav = "resize";
    }
    ((void(*)(id, SEL, id))objc_msgSend)(self, sel_registerName("setContentsGravity:"), zizhan_nsstr(caGrav));
}

static id zcam_prev_get_gravity(id self, SEL _cmd) {
    (void)_cmd;
    id g = objc_getAssociatedObject(self, &kKeyPreviewGravity);
    return g ? g : zizhan_nsstr("AVLayerVideoGravityResizeAspectFill");
}

static id zcam_prev_transform_meta(id self, SEL _cmd, id metaObj) {
    (void)_cmd;
    if (!self || !metaObj) {
        return nil;
    }
    if (!gZizhanCamQrMetaCls || !gNsObjectInitImp || object_getClass(metaObj) != gZizhanCamQrMetaCls) {
        return metaObj;
    }
    const CGRect lb = ((CGRect(*)(id, SEL))objc_msgSend)(self, sel_registerName("bounds"));
    const CGRect norm = zcam_qr_bounds(metaObj, sel_registerName("bounds"));
    id gravObj = zcam_prev_get_gravity(self, sel_registerName("videoGravity"));
    const char *gs = gravObj ? ((const char *(*)(id, SEL))objc_msgSend)(gravObj, sel_registerName("UTF8String")) : NULL;
    int gmode = 0; /* ResizeAspectFill */
    if (gs && strstr(gs, "ResizeAspect") && !strstr(gs, "Fill")) {
        gmode = 1;
    } else if (gs && strcmp(gs, "AVLayerVideoGravityResize") == 0) {
        gmode = 2;
    }
    const double norm4[4] = { norm.origin.x, norm.origin.y, norm.size.width, norm.size.height };
    double mapped4[4] = { 0.0, 0.0, 0.0, 0.0 };
    if (!zizhan_cam_map_norm_rect_to_layer(norm4, (double)ZIZHAN_CAM_OUT_W, (double)ZIZHAN_CAM_OUT_H,
                                           lb.origin.x, lb.origin.y, lb.size.width, lb.size.height,
                                           gmode, mapped4)) {
        return metaObj;
    }
    id rv = zcam_box_cgrect(CGRectMake(mapped4[0], mapped4[1], mapped4[2], mapped4[3]));
    if (!rv) {
        return metaObj;
    }
    id cloned = ((id(*)(Class, SEL))objc_msgSend)(gZizhanCamQrMetaCls, sel_registerName("alloc"));
    cloned = cloned ? ((id(*)(id, SEL))gNsObjectInitImp)(cloned, sel_registerName("init")) : nil;
    if (!cloned) {
        return metaObj;
    }
    id msg = objc_getAssociatedObject(metaObj, &kKeyQrString);
    if (msg) {
        objc_setAssociatedObject(cloned, &kKeyQrString, msg, OBJC_ASSOCIATION_COPY_NONATOMIC);
    }
    objc_setAssociatedObject(cloned, &kKeyQrBounds, rv, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    return ((id(*)(id, SEL))objc_msgSend)(cloned, sel_registerName("autorelease"));
}

static CGPoint zcam_prev_pt(id self, SEL _cmd, CGPoint pt) {
    (void)self; (void)_cmd;
    return pt;
}

static BOOL zcam_prev_is_kind(id self, SEL _cmd, Class cls) {
    if (cls && cls == gOrigPrevCls) return YES;
    return gNsObjectIsKindImp ? ((BOOL(*)(id, SEL, Class))gNsObjectIsKindImp)(self, _cmd, cls) : NO;
}

static id zcam_prev_alloc(id cls, SEL _cmd) {
    (void)cls;
    return gZizhanPreviewLayerCls
        ? ((id(*)(Class, SEL))objc_msgSend)(gZizhanPreviewLayerCls, _cmd)
        : nil;
}

static id zcam_prev_alloc_zone(id cls, SEL _cmd, void *zone) {
    (void)cls;
    return gZizhanPreviewLayerCls
        ? ((id(*)(Class, SEL, void *))objc_msgSend)(gZizhanPreviewLayerCls, _cmd, zone)
        : nil;
}

static id zcam_prev_layer_with_sess(id cls, SEL _cmd, id session) {
    (void)cls; (void)_cmd;
    if (!gZizhanPreviewLayerCls || !gCaLayerInitImp) return nil;
    id layer = ((id(*)(Class, SEL))objc_msgSend)(gZizhanPreviewLayerCls, sel_registerName("alloc"));
    layer = ((id(*)(id, SEL))gCaLayerInitImp)(layer, sel_registerName("init"));
    zcam_attach_preview(layer, session);
    return layer ? ((id(*)(id, SEL))objc_msgSend)(layer, sel_registerName("autorelease")) : nil;
}

static id zcam_prev_init_with_sess(id self, SEL _cmd, id session) {
    (void)_cmd;
    id obj = gCaLayerInitImp ? ((id(*)(id, SEL))gCaLayerInitImp)(self, sel_registerName("init")) : self;
    zcam_attach_preview(obj, session);
    return obj;
}

static void zcam_prev_set_session(id self, SEL _cmd, id session) {
    (void)_cmd;
    zcam_attach_preview(self, session);
}

static id zcam_prev_session(id self, SEL _cmd) {
    (void)_cmd;
    id sess = zcam_load_weak_assoc_retained(self, &kKeyPreviewSession);
    return sess ? ((id(*)(id, SEL))objc_msgSend)(sess, sel_registerName("autorelease")) : nil;
}

/* --- Output hooks (VideoDataOutput, MetadataOutput, PhotoOutput) --- */
static void zcam_vout_set_del(id self, SEL _cmd, id del, dispatch_queue_t q) {
    (void)_cmd;
    zcam_out_del_update(self, &kKeyVoutState, del, q);
}

static void zcam_vout_set_settings(id self, SEL _cmd, id dict) {
    (void)_cmd;
    objc_setAssociatedObject(self, &kKeyVoutSettings, dict, OBJC_ASSOCIATION_COPY_NONATOMIC);
}

static id zcam_vout_get_settings(id self, SEL _cmd) {
    (void)_cmd;
    return objc_getAssociatedObject(self, &kKeyVoutSettings);
}

static void zcam_mout_set_del(id self, SEL _cmd, id del, dispatch_queue_t q) {
    (void)_cmd;
    zcam_out_del_update(self, &kKeyMoutState, del, q);
}

static id zcam_mout_avail_types(id self, SEL _cmd) {
    (void)self; (void)_cmd;
    Class arr = objc_lookUpClass("NSArray");
    id qr = zizhan_nsstr("org.iso.QRCode");
    return (arr && qr) ? ((id(*)(Class, SEL, id))objc_msgSend)(arr, sel_registerName("arrayWithObject:"), qr) : nil;
}

static void zcam_mout_set_types(id self, SEL _cmd, id types) { (void)self; (void)_cmd; (void)types; }

static void zcam_pout_capture(id self, SEL _cmd, id settings, id delegate) {
    (void)_cmd;
    if (!delegate || !gZizhanCamPhotoCls || !gNsObjectInitImp) {
        return;
    }
    id sess = zcam_load_weak_assoc_retained(self, &kKeyPreviewSession);
    ZizhanSessionCtx *ctx = sess ? zcam_get_sess_ctx(sess, false) : NULL;
    int expectedPos = 0;
    CGImageRef cachedFallback = NULL;
    if (ctx) {
        const uint64_t nowNs = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        pthread_mutex_lock(&ctx->state_lock);
        expectedPos = ctx->position;
        if (ctx->last_preview_cgimg &&
            zizhan_cam_photo_cache_is_fresh(ctx->last_preview_pos, expectedPos,
                                            ctx->last_preview_ns, nowNs,
                                            1500000000ull)) {
            CGImageRetain(ctx->last_preview_cgimg);
            cachedFallback = ctx->last_preview_cgimg;
        }
        pthread_mutex_unlock(&ctx->state_lock);
    }
    if (sess) {
        ((void(*)(id, SEL))objc_msgSend)(sess, sel_registerName("release"));
    }
    uint8_t *buf = (uint8_t *)malloc(ZIZHAN_CAM_TOTAL_XL_BYTES);
    size_t got = ZIZHAN_CAM_TOTAL_XL_BYTES;
    CGImageRef cgImg = NULL;
    if (buf && sysctlbyname("kern.zizhan_cam_frame", buf, &got, NULL, 0) == 0 &&
        got >= sizeof(ZizhanCamFrameHeader) + 64u) {
        const ZizhanCamFrameHeader *rawHdr = (const ZizhanCamFrameHeader *)buf;
        if (zizhan_cam_validate_frame_header(rawHdr, got, expectedPos)) {
            if (rawHdr->flags & ZIZHAN_CAM_FLAG_RAW10) {
                ZizhanCamFrameHeader effHdr = *rawHdr;
                uint8_t *tmpBgra = (uint8_t *)malloc(ZIZHAN_CAM_OUT_BYTES);
                if (tmpBgra && zcam_convert_raw10_to_bgra(&effHdr, buf + sizeof(ZizhanCamFrameHeader), tmpBgra)) {
                    cgImg = zcam_make_cgimage_for_frame(&effHdr, tmpBgra);
                }
                free(tmpBgra);
            } else {
                cgImg = zcam_make_cgimage_for_frame(rawHdr, buf + sizeof(ZizhanCamFrameHeader));
            }
        }
    }
    free(buf);
    if (!cgImg && cachedFallback) {
        cgImg = cachedFallback;
        cachedFallback = NULL;
    } else if (cachedFallback) {
        CGImageRelease(cachedFallback);
    }
    SEL sPhotoCb = sel_registerName("captureOutput:didFinishProcessingPhoto:error:");
    if (!cgImg) {
        /* Session might still be warming up first frame (~150 ms); retry once after 450 ms */
        if (settings) {
            ((id(*)(id, SEL))objc_msgSend)(self, sel_registerName("retain"));
            ((id(*)(id, SEL))objc_msgSend)(delegate, sel_registerName("retain"));
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 450 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
                zcam_pout_capture(self, sel_registerName("capturePhotoWithSettings:delegate:"), nil, delegate);
                ((void(*)(id, SEL))objc_msgSend)(delegate, sel_registerName("release"));
                ((void(*)(id, SEL))objc_msgSend)(self, sel_registerName("release"));
            });
        } else {
            /* Deliver an explicit NSError on retry failure so delegate state machines never hang */
            Class errCls = objc_lookUpClass("NSError");
            id err = errCls ? ((id(*)(Class, SEL, id, long, id))objc_msgSend)(
                errCls, sel_registerName("errorWithDomain:code:userInfo:"),
                zizhan_nsstr("AVFoundationErrorDomain"), -11800L, nil) : nil;
            ((id(*)(id, SEL))objc_msgSend)(self, sel_registerName("retain"));
            ((id(*)(id, SEL))objc_msgSend)(delegate, sel_registerName("retain"));
            if (err) {
                ((id(*)(id, SEL))objc_msgSend)(err, sel_registerName("retain"));
            }
            dispatch_async(dispatch_get_main_queue(), ^{
                if (((BOOL(*)(id, SEL, SEL))objc_msgSend)(delegate, sel_registerName("respondsToSelector:"), sPhotoCb)) {
                    ((void(*)(id, SEL, id, id, id))objc_msgSend)(delegate, sPhotoCb, self, nil, err);
                }
                if (err) {
                    ((void(*)(id, SEL))objc_msgSend)(err, sel_registerName("release"));
                }
                ((void(*)(id, SEL))objc_msgSend)(delegate, sel_registerName("release"));
                ((void(*)(id, SEL))objc_msgSend)(self, sel_registerName("release"));
            });
        }
        return;
    }
    const int lidClosed = (int)(((uint32_t)zizhan_cam_ctl_query() >> 6) & 1u);
    const long winOri = zcam_current_win_ori_safe();
    const int unmirrorFront = boot_option("zizhan_cam_front_unmirror=1") ? 1 : 0;
    const int exifOri = zizhan_cam_photo_exif_orientation(lidClosed, winOri, expectedPos, unmirrorFront);
    id jpeg = zcam_encode_jpeg_from_cgimage(cgImg, exifOri);
    if (jpeg) {
        const unsigned long jlen = ((unsigned long(*)(id, SEL))objc_msgSend)(jpeg, sel_registerName("length"));
        fprintf(stderr, "Zizhan avcap18: PHOTO_EXIF ori=%d pos=%d lid=%d win_ori=%ld bytes=%lu\n",
                exifOri, expectedPos, lidClosed, winOri, jlen);
        fflush(stderr);
    }
    id photo = ((id(*)(Class, SEL))objc_msgSend)(gZizhanCamPhotoCls, sel_registerName("alloc"));
    photo = ((id(*)(id, SEL))gNsObjectInitImp)(photo, sel_registerName("init"));
    if (jpeg) {
        objc_setAssociatedObject(photo, &kKeyPhotoJpeg, jpeg, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    }
    objc_setAssociatedObject(photo, &kKeyPhotoCgImg, (id)cgImg, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    CGImageRelease(cgImg);

    ((id(*)(id, SEL))objc_msgSend)(self, sel_registerName("retain"));
    ((id(*)(id, SEL))objc_msgSend)(delegate, sel_registerName("retain"));
    dispatch_async(dispatch_get_main_queue(), ^{
        if (((BOOL(*)(id, SEL, SEL))objc_msgSend)(delegate, sel_registerName("respondsToSelector:"), sPhotoCb)) {
            ((void(*)(id, SEL, id, id, id))objc_msgSend)(delegate, sPhotoCb, self, photo, nil);
        }
        ((void(*)(id, SEL))objc_msgSend)(photo, sel_registerName("release"));
        ((void(*)(id, SEL))objc_msgSend)(delegate, sel_registerName("release"));
        ((void(*)(id, SEL))objc_msgSend)(self, sel_registerName("release"));
    });
}

static void zcam_replace_inst(Class cls, const char *selName, IMP imp, const char *types) {
    if (!cls) return;
    SEL s = sel_registerName(selName);
    Method m = class_getInstanceMethod(cls, s);
    if (m && class_getInstanceMethod(class_getSuperclass(cls), s) != m) {
        (void)method_setImplementation(m, imp);
    } else {
        (void)class_addMethod(cls, s, imp, types);
    }
}

static void zizhan_avcapture_policy(void) {
    pthread_mutex_lock(&gAvCapSwizzleLock);
    if (avcap_policy_installed || boot_option("zizhan_avcapture=0")) {
        pthread_mutex_unlock(&gAvCapSwizzleLock);
        return;
    }
    Class devCls  = objc_lookUpClass("AVCaptureDevice");
    Class discCls = objc_lookUpClass("AVCaptureDeviceDiscoverySession");
    Class inpCls  = objc_lookUpClass("AVCaptureDeviceInput");
    Class sessCls = objc_lookUpClass("AVCaptureSession");
    Class prevCls = objc_lookUpClass("AVCaptureVideoPreviewLayer");
    Class voutCls = objc_lookUpClass("AVCaptureVideoDataOutput");
    Class moutCls = objc_lookUpClass("AVCaptureMetadataOutput");
    Class poutCls = objc_lookUpClass("AVCapturePhotoOutput");
    Class psetCls = objc_lookUpClass("AVCapturePhotoSettings");
    Class phoCls  = objc_lookUpClass("AVCapturePhoto");
    Class qrCls   = objc_lookUpClass("AVMetadataMachineReadableCodeObject");
    Class caCls   = objc_lookUpClass("CALayer");
    Class nsoCls  = objc_lookUpClass("NSObject");
    if (!devCls || !inpCls || !sessCls || !prevCls || !caCls || !nsoCls) {
        pthread_mutex_unlock(&gAvCapSwizzleLock);
        return;
    }

    gOrigPrevCls        = prevCls;
    gNsObjectInitImp    = class_getMethodImplementation(nsoCls, sel_registerName("init"));
    gNsObjectDeallocImp = class_getMethodImplementation(nsoCls, sel_registerName("dealloc"));
    gNsObjectDescImp    = class_getMethodImplementation(nsoCls, sel_registerName("description"));
    gNsObjectIsKindImp  = class_getMethodImplementation(nsoCls, sel_registerName("isKindOfClass:"));
    gCaLayerInitImp     = class_getMethodImplementation(caCls, sel_registerName("init"));
    gCaLayerDeallocImp  = class_getMethodImplementation(caCls, sel_registerName("dealloc"));
    gCaLayerSetFrameImp = class_getMethodImplementation(caCls, sel_registerName("setFrame:"));
    gCaLayerSetAffineImp = class_getMethodImplementation(caCls, sel_registerName("setAffineTransform:"));
    if (!gNsObjectInitImp || !gNsObjectDeallocImp || !gCaLayerInitImp || !gCaLayerDeallocImp) {
        pthread_mutex_unlock(&gAvCapSwizzleLock);
        return;
    }

    /* 1. Allocate safe subclasses with NSObject/CALayer dealloc so _internal == NULL never faults */
    if (!gZizhanCamDeviceCls) {
        Class c = objc_allocateClassPair(devCls, "PongZizhanCaptureDevice18", 0);
        if (c) {
            class_addMethod(c, sel_registerName("dealloc"), gNsObjectDeallocImp, "v@:");
            if (gNsObjectDescImp) class_addMethod(c, sel_registerName("description"), gNsObjectDescImp, "@@:");
            class_addMethod(c, sel_registerName("uniqueID"), (IMP)zcam_dev_unique_id, "@@:");
            class_addMethod(c, sel_registerName("modelID"), (IMP)zcam_dev_model_id, "@@:");
            class_addMethod(c, sel_registerName("manufacturer"), (IMP)zcam_dev_manufacturer, "@@:");
            class_addMethod(c, sel_registerName("localizedName"), (IMP)zcam_dev_localized_name, "@@:");
            class_addMethod(c, sel_registerName("position"), (IMP)zcam_dev_position, "q@:");
            class_addMethod(c, sel_registerName("deviceType"), (IMP)zcam_dev_type, "@@:");
            class_addMethod(c, sel_registerName("isConnected"), (IMP)zcam_dev_yes, "B@:");
            class_addMethod(c, sel_registerName("isSuspended"), (IMP)zcam_dev_no, "B@:");
            class_addMethod(c, sel_registerName("hasMediaType:"), (IMP)zcam_dev_has_media, "B@:@");
            class_addMethod(c, sel_registerName("lockForConfiguration:"), (IMP)zcam_dev_lock_cfg, "B@:^@");
            class_addMethod(c, sel_registerName("unlockForConfiguration"), (IMP)zcam_dev_noop, "v@:");
            class_addMethod(c, sel_registerName("formats"), (IMP)zcam_dev_empty_array, "@@:");
            class_addMethod(c, sel_registerName("activeFormat"), (IMP)zcam_input_nil, "@@:");
            class_addMethod(c, sel_registerName("videoZoomFactor"), (IMP)zcam_dev_zoom_one, "d@:");
            class_addMethod(c, sel_registerName("isFocusModeSupported:"), (IMP)zcam_dev_focus_sup, "B@:q");
            class_addMethod(c, sel_registerName("isFocusPointOfInterestSupported"), (IMP)zcam_dev_focus_poi_sup, "B@:");
            class_addMethod(c, sel_registerName("focusMode"), (IMP)zcam_dev_focus_mode, "q@:");
            class_addMethod(c, sel_registerName("setFocusMode:"), (IMP)zcam_dev_set_focus_mode, "v@:q");
            class_addMethod(c, sel_registerName("setFocusPointOfInterest:"), (IMP)zcam_dev_set_focus_poi, "v@:{CGPoint=dd}");
            class_addMethod(c, sel_registerName("isAdjustingFocus"), (IMP)zcam_dev_no, "B@:");
            class_addMethod(c, sel_registerName("isExposureModeSupported:"), (IMP)zcam_dev_no_arg, "B@:q");
            class_addMethod(c, sel_registerName("isWhiteBalanceModeSupported:"), (IMP)zcam_dev_no_arg, "B@:q");
            class_addMethod(c, sel_registerName("isTorchModeSupported:"), (IMP)zcam_dev_no_arg, "B@:q");
            class_addMethod(c, sel_registerName("isFlashModeSupported:"), (IMP)zcam_dev_no_arg, "B@:q");
            class_addMethod(c, sel_registerName("hasTorch"), (IMP)zcam_dev_no, "B@:");
            class_addMethod(c, sel_registerName("hasFlash"), (IMP)zcam_dev_no, "B@:");
            objc_registerClassPair(c);
            gZizhanCamDeviceCls = c;
        }
    }
    if (!gZizhanCamInputCls) {
        Class c = objc_allocateClassPair(inpCls, "PongZizhanCaptureDeviceInput18", 0);
        if (c) {
            class_addMethod(c, sel_registerName("dealloc"), gNsObjectDeallocImp, "v@:");
            if (gNsObjectDescImp) class_addMethod(c, sel_registerName("description"), gNsObjectDescImp, "@@:");
            class_addMethod(c, sel_registerName("device"), (IMP)zcam_input_device, "@@:");
            class_addMethod(c, sel_registerName("ports"), (IMP)zcam_dev_empty_array, "@@:");
            class_addMethod(c, sel_registerName("notReadyError"), (IMP)zcam_input_nil, "@@:");
            objc_registerClassPair(c);
            gZizhanCamInputCls = c;
        }
    }
    if (!gZizhanCamPhotoCls && phoCls) {
        Class c = objc_allocateClassPair(phoCls, "PongZizhanCapturePhoto18", 0);
        if (c) {
            class_addMethod(c, sel_registerName("dealloc"), gNsObjectDeallocImp, "v@:");
            if (gNsObjectDescImp) class_addMethod(c, sel_registerName("description"), gNsObjectDescImp, "@@:");
            class_addMethod(c, sel_registerName("fileDataRepresentation"), (IMP)zcam_photo_file_data, "@@:");
            class_addMethod(c, sel_registerName("cgImageRepresentation"), (IMP)zcam_photo_cgimage, "^{CGImage=}@:");
            objc_registerClassPair(c);
            gZizhanCamPhotoCls = c;
        }
    }
    if (!gZizhanCamPhotoSettingsCls && psetCls) {
        Class c = objc_allocateClassPair(psetCls, "PongZizhanPhotoSettings18", 0);
        if (c) {
            class_addMethod(c, sel_registerName("init"), gNsObjectInitImp, "@@:");
            class_addMethod(c, sel_registerName("dealloc"), gNsObjectDeallocImp, "v@:");
            if (gNsObjectDescImp) class_addMethod(c, sel_registerName("description"), gNsObjectDescImp, "@@:");
            class_addMethod(c, sel_registerName("uniqueID"), (IMP)zcam_ps_uid, "q@:");
            objc_registerClassPair(c);
            gZizhanCamPhotoSettingsCls = c;
        }
    }
    if (!gZizhanCamQrMetaCls && qrCls) {
        Class c = objc_allocateClassPair(qrCls, "PongZizhanQRMetadata18", 0);
        if (c) {
            class_addMethod(c, sel_registerName("dealloc"), gNsObjectDeallocImp, "v@:");
            if (gNsObjectDescImp) class_addMethod(c, sel_registerName("description"), gNsObjectDescImp, "@@:");
            class_addMethod(c, sel_registerName("type"), (IMP)zcam_qr_type, "@@:");
            class_addMethod(c, sel_registerName("stringValue"), (IMP)zcam_qr_string, "@@:");
            class_addMethod(c, sel_registerName("bounds"), (IMP)zcam_qr_bounds, "{CGRect={CGPoint=dd}{CGSize=dd}}@:");
            class_addMethod(c, sel_registerName("corners"), (IMP)zcam_dev_empty_array, "@@:");
            objc_registerClassPair(c);
            gZizhanCamQrMetaCls = c;
        }
    }
    /* Subclass CALayer directly so NO AVCaptureVideoPreviewLayer override (setBounds:, actionForKey:,
     * layerDidBecomeVisible:, sublayers, observeValueForKeyPath:) ever touches _internal == NULL! */
    if (!gZizhanPreviewLayerCls) {
        Class c = objc_allocateClassPair(caCls, "PongZizhanPreviewLayer18", 0);
        if (c) {
            class_addMethod(c, sel_registerName("dealloc"), (IMP)zcam_prev_dealloc, "v@:");
            class_addMethod(c, sel_registerName("isKindOfClass:"), (IMP)zcam_prev_is_kind, "B@:#");
            class_addMethod(c, sel_registerName("setFrame:"), (IMP)zcam_prev_set_frame, "v@:{CGRect={CGPoint=dd}{CGSize=dd}}");
            class_addMethod(c, sel_registerName("initWithSession:"), (IMP)zcam_prev_init_with_sess, "@@:@");
            class_addMethod(c, sel_registerName("initWithSessionWithNoConnection:"), (IMP)zcam_prev_init_with_sess, "@@:@");
            class_addMethod(c, sel_registerName("session"), (IMP)zcam_prev_session, "@@:");
            class_addMethod(c, sel_registerName("setSession:"), (IMP)zcam_prev_set_session, "v@:@");
            class_addMethod(c, sel_registerName("setSessionWithNoConnection:"), (IMP)zcam_prev_set_session, "v@:@");
            class_addMethod(c, sel_registerName("videoGravity"), (IMP)zcam_prev_get_gravity, "@@:");
            class_addMethod(c, sel_registerName("setVideoGravity:"), (IMP)zcam_prev_set_gravity, "v@:@");
            class_addMethod(c, sel_registerName("connection"), (IMP)zcam_input_nil, "@@:");
            class_addMethod(c, sel_registerName("isPreviewing"), (IMP)zcam_dev_yes, "B@:");
            class_addMethod(c, sel_registerName("transformedMetadataObjectForMetadataObject:"), (IMP)zcam_prev_transform_meta, "@@:@");
            class_addMethod(c, sel_registerName("captureDevicePointOfInterestForPoint:"), (IMP)zcam_prev_pt, "{CGPoint=dd}@:{CGPoint=dd}");
            class_addMethod(c, sel_registerName("pointForCaptureDevicePointOfInterest:"), (IMP)zcam_prev_pt, "{CGPoint=dd}@:{CGPoint=dd}");
            objc_registerClassPair(c);
            gZizhanPreviewLayerCls = c;
        }
    }

    /* 2. Swizzle AVCaptureDevice discovery & authorization */
    Method m;
    if ((m = class_getClassMethod(devCls, sel_registerName("authorizationStatusForMediaType:"))))
        gOrigAuthStatus = method_setImplementation(m, (IMP)zcam_cls_auth_status);
    if ((m = class_getClassMethod(devCls, sel_registerName("requestAccessForMediaType:completionHandler:"))))
        gOrigReqAccess = method_setImplementation(m, (IMP)zcam_cls_req_access);
    if ((m = class_getClassMethod(devCls, sel_registerName("defaultDeviceWithDeviceType:mediaType:position:"))))
        gOrigDefaultDev3 = method_setImplementation(m, (IMP)zcam_cls_default_dev3);
    if ((m = class_getClassMethod(devCls, sel_registerName("defaultDeviceWithMediaType:"))))
        gOrigDefaultDev1 = method_setImplementation(m, (IMP)zcam_cls_default_dev1);
    if ((m = class_getClassMethod(devCls, sel_registerName("devicesWithMediaType:"))))
        gOrigDevicesMedia = method_setImplementation(m, (IMP)zcam_cls_devices_media);
    if ((m = class_getClassMethod(devCls, sel_registerName("devices"))))
        gOrigDevicesAll = method_setImplementation(m, (IMP)zcam_cls_devices_all);
    if ((m = class_getClassMethod(devCls, sel_registerName("deviceWithUniqueID:"))))
        gOrigDevWithUid = method_setImplementation(m, (IMP)zcam_cls_dev_with_uid);
    if (discCls && (m = class_getInstanceMethod(discCls, sel_registerName("devices"))))
        gOrigDiscDevices = method_setImplementation(m, (IMP)zcam_disc_devices);

    /* 3. Swizzle AVCaptureDeviceInput */
    if ((m = class_getClassMethod(inpCls, sel_registerName("deviceInputWithDevice:error:"))))
        gOrigInputClsCreate = method_setImplementation(m, (IMP)zcam_input_cls_create);
    if ((m = class_getInstanceMethod(inpCls, sel_registerName("initWithDevice:error:"))))
        gOrigInputInit = method_setImplementation(m, (IMP)zcam_input_init);

    /* 4. Replace AVCaptureSession init/dealloc & session lifecycle (zero FigCapture XPC dependency) */
    zcam_replace_inst(sessCls, "init", (IMP)zcam_nsobj_init, "@@:");
    zcam_replace_inst(sessCls, "dealloc", (IMP)zcam_sess_dealloc, "v@:");
    if (gNsObjectDescImp) zcam_replace_inst(sessCls, "description", gNsObjectDescImp, "@@:");
    zcam_replace_inst(sessCls, "canAddInput:", (IMP)zcam_sess_can_add_in, "B@:@");
    zcam_replace_inst(sessCls, "addInput:", (IMP)zcam_sess_add_in, "v@:@");
    zcam_replace_inst(sessCls, "removeInput:", (IMP)zcam_sess_rem_in, "v@:@");
    zcam_replace_inst(sessCls, "inputs", (IMP)zcam_sess_inputs, "@@:");
    zcam_replace_inst(sessCls, "canAddOutput:", (IMP)zcam_sess_can_add_out, "B@:@");
    zcam_replace_inst(sessCls, "addOutput:", (IMP)zcam_sess_add_out, "v@:@");
    zcam_replace_inst(sessCls, "removeOutput:", (IMP)zcam_sess_rem_out, "v@:@");
    zcam_replace_inst(sessCls, "outputs", (IMP)zcam_sess_outputs, "@@:");
    zcam_replace_inst(sessCls, "canSetSessionPreset:", (IMP)zcam_sess_can_preset, "B@:@");
    zcam_replace_inst(sessCls, "setSessionPreset:", (IMP)zcam_sess_set_preset, "v@:@");
    zcam_replace_inst(sessCls, "sessionPreset", (IMP)zcam_sess_get_preset, "@@:");
    zcam_replace_inst(sessCls, "beginConfiguration", (IMP)zcam_sess_cfg_noop, "v@:");
    zcam_replace_inst(sessCls, "commitConfiguration", (IMP)zcam_sess_cfg_noop, "v@:");
    zcam_replace_inst(sessCls, "isRunning", (IMP)zcam_sess_is_running, "B@:");
    zcam_replace_inst(sessCls, "isInterrupted", (IMP)zcam_dev_no, "B@:");
    zcam_replace_inst(sessCls, "startRunning", (IMP)zcam_sess_start, "v@:");
    zcam_replace_inst(sessCls, "stopRunning", (IMP)zcam_sess_stop, "v@:");

    /* 5. Redirect AVCaptureVideoPreviewLayer alloc/allocWithZone: & factories to PongZizhanPreviewLayer18 (: CALayer) */
    Class prevMeta = object_getClass((id)prevCls);
    if (prevMeta) {
        zcam_replace_inst(prevMeta, "alloc", (IMP)zcam_prev_alloc, "@@:");
        zcam_replace_inst(prevMeta, "allocWithZone:", (IMP)zcam_prev_alloc_zone, "@@:^{_NSZone=}");
    }
    if ((m = class_getClassMethod(prevCls, sel_registerName("layerWithSession:"))))
        (void)method_setImplementation(m, (IMP)zcam_prev_layer_with_sess);
    if ((m = class_getClassMethod(prevCls, sel_registerName("layerWithSessionWithNoConnection:"))))
        (void)method_setImplementation(m, (IMP)zcam_prev_layer_with_sess);

    /* 6. Replace Outputs & PhotoSettings with clean NSObject init/dealloc/description + delegate hooks */
    if (voutCls) {
        zcam_replace_inst(voutCls, "init", (IMP)zcam_nsobj_init, "@@:");
        zcam_replace_inst(voutCls, "dealloc", (IMP)zcam_out_dealloc, "v@:");
        if (gNsObjectDescImp) {
            zcam_replace_inst(voutCls, "description", gNsObjectDescImp, "@@:");
        }
        zcam_replace_inst(voutCls, "setSampleBufferDelegate:queue:", (IMP)zcam_vout_set_del, "v@:@@");
        zcam_replace_inst(voutCls, "setVideoSettings:", (IMP)zcam_vout_set_settings, "v@:@");
        zcam_replace_inst(voutCls, "videoSettings", (IMP)zcam_vout_get_settings, "@@:");
        zcam_replace_inst(voutCls, "setAlwaysDiscardsLateVideoFrames:", (IMP)zcam_dev_noop_bool, "v@:B");
        zcam_replace_inst(voutCls, "connections", (IMP)zcam_dev_empty_array, "@@:");
        zcam_replace_inst(voutCls, "connectionWithMediaType:", (IMP)zcam_input_nil, "@@:@");
    }
    if (moutCls) {
        zcam_replace_inst(moutCls, "init", (IMP)zcam_nsobj_init, "@@:");
        zcam_replace_inst(moutCls, "dealloc", (IMP)zcam_out_dealloc, "v@:");
        if (gNsObjectDescImp) {
            zcam_replace_inst(moutCls, "description", gNsObjectDescImp, "@@:");
        }
        zcam_replace_inst(moutCls, "setMetadataObjectsDelegate:queue:", (IMP)zcam_mout_set_del, "v@:@@");
        zcam_replace_inst(moutCls, "availableMetadataObjectTypes", (IMP)zcam_mout_avail_types, "@@:");
        zcam_replace_inst(moutCls, "metadataObjectTypes", (IMP)zcam_mout_avail_types, "@@:");
        zcam_replace_inst(moutCls, "setMetadataObjectTypes:", (IMP)zcam_mout_set_types, "v@:@");
        zcam_replace_inst(moutCls, "connections", (IMP)zcam_dev_empty_array, "@@:");
        zcam_replace_inst(moutCls, "connectionWithMediaType:", (IMP)zcam_input_nil, "@@:@");
    }
    if (poutCls) {
        zcam_replace_inst(poutCls, "init", (IMP)zcam_nsobj_init, "@@:");
        zcam_replace_inst(poutCls, "dealloc", (IMP)zcam_nsobj_dealloc, "v@:");
        if (gNsObjectDescImp) {
            zcam_replace_inst(poutCls, "description", gNsObjectDescImp, "@@:");
        }
        zcam_replace_inst(poutCls, "capturePhotoWithSettings:delegate:", (IMP)zcam_pout_capture, "v@:@@");
        zcam_replace_inst(poutCls, "setHighResolutionCaptureEnabled:", (IMP)zcam_dev_noop_bool, "v@:B");
        zcam_replace_inst(poutCls, "setMaxPhotoQualityPrioritization:", (IMP)zcam_dev_noop_long, "v@:q");
        zcam_replace_inst(poutCls, "connections", (IMP)zcam_dev_empty_array, "@@:");
        zcam_replace_inst(poutCls, "connectionWithMediaType:", (IMP)zcam_input_nil, "@@:@");
    }
    if (psetCls && gZizhanCamPhotoSettingsCls) {
        if ((m = class_getClassMethod(psetCls, sel_registerName("photoSettings")))) {
            (void)method_setImplementation(m, (IMP)zcam_ps_make);
        }
        if ((m = class_getClassMethod(psetCls, sel_registerName("photoSettingsWithFormat:")))) {
            (void)method_setImplementation(m, (IMP)zcam_ps_make_arg);
        }
    }

    avcap_policy_installed = true;
    pthread_mutex_unlock(&gAvCapSwizzleLock);
    fprintf(stderr, "Zizhan avcap18: AVCaptureSession bridge installed (%s)\n",
            getprogname() ? getprogname() : "?");
    fflush(stderr);
}

/* --- Stock Camera.app (/Applications/Camera.app) Live 960x720 3-Camera Viewfinder Overlay --- */
static bool gCamAppUiInstalled;
static id gCamAppOverlayView;
static id gCamAppSession;
static id gCamAppPhotoOut;
static id gCamAppHudLabel;
static id gCamAppDelegateObj;
static int gCamAppCurPos = 1;
static unsigned gCamAppShotSeq = 0;

static void zcam_app_update_hud(const char *extra) {
    if (!gCamAppHudLabel) return;
    const char *lens = (gCamAppCurPos == 2) ? "前置 IMX596" : (gCamAppCurPos == 4 ? "0.6x 超广角 OV13B10" : "1x 主摄 IMX766 50MP");
    char msg[256];
    snprintf(msg, sizeof(msg), "MIX Fold 2 · %s · %ux%u%s%s",
             lens, ZIZHAN_CAM_OUT_W, ZIZHAN_CAM_OUT_H,
             (extra && extra[0]) ? " | " : "", (extra && extra[0]) ? extra : "");
    ((void(*)(id, SEL, id))objc_msgSend)(gCamAppHudLabel, sel_registerName("setText:"), zizhan_nsstr(msg));
}

static void zcam_app_switch_pos(int newPos) {
    if (!gCamAppSession) return;
    zizhan_ensure_devices();
    id dev = (newPos == 2) ? gFrontDeviceSingleton : (newPos == 4 ? gUltraDeviceSingleton : gBackDeviceSingleton);
    if (!dev) return;
    gCamAppCurPos = newPos;
    id err = nil;
    id inp = zcam_make_input(dev);
    if (inp) {
        ((void(*)(id, SEL, id))objc_msgSend)(gCamAppSession, sel_registerName("addInput:"), inp);
        ((void(*)(id, SEL))objc_msgSend)(inp, sel_registerName("release"));
    }
    (void)err;
    (void)zizhan_cam_ctl_write(0x104); /* subtle selection haptic (dry-safe) */
    zcam_app_update_hud("切换镜头");
}

static void zcam_app_act_1x(id self, SEL _cmd) { (void)self; (void)_cmd; zcam_app_switch_pos(1); }
static void zcam_app_act_ultra(id self, SEL _cmd) { (void)self; (void)_cmd; zcam_app_switch_pos(4); }
static void zcam_app_act_front(id self, SEL _cmd) { (void)self; (void)_cmd; zcam_app_switch_pos(2); }
static void zcam_app_act_af(id self, SEL _cmd) {
    (void)self; (void)_cmd;
    (void)zizhan_cam_ctl_write(ZIZHAN_CAM_CMD_AF);
    (void)zizhan_cam_ctl_write(0x104);
    zcam_app_update_hud("DW9800V 自动对焦完成");
}
static void zcam_app_act_shutter(id self, SEL _cmd) {
    (void)self; (void)_cmd;
    if (!gCamAppPhotoOut || !gCamAppDelegateObj) return;
    (void)zizhan_cam_ctl_write(0x102);
    Class psetCls = objc_lookUpClass("AVCapturePhotoSettings");
    id set = psetCls ? ((id(*)(Class, SEL))objc_msgSend)(psetCls, sel_registerName("photoSettings")) : nil;
    ((void(*)(id, SEL, id, id))objc_msgSend)(
        gCamAppPhotoOut, sel_registerName("capturePhotoWithSettings:delegate:"), set, gCamAppDelegateObj);
}

static void zcam_app_did_finish_photo(id self, SEL _cmd, id outObj, id photo, id err) {
    (void)self; (void)_cmd; (void)outObj; (void)err;
    if (!photo) return;
    id jpeg = ((id(*)(id, SEL))objc_msgSend)(photo, sel_registerName("fileDataRepresentation"));
    unsigned long len = jpeg ? ((unsigned long(*)(id, SEL))objc_msgSend)(jpeg, sel_registerName("length")) : 0ul;
    if (!jpeg || len == 0) return;

    (void)mkdir("/private/var/mobile/Media", 0755);
    (void)mkdir("/private/var/mobile/Media/DCIM", 0755);
    (void)mkdir("/private/var/mobile/Media/DCIM/100APPLE", 0755);
    char path[160];
    snprintf(path, sizeof(path), "/private/var/mobile/Media/DCIM/100APPLE/IMG_%04u.JPG", ++gCamAppShotSeq);
    BOOL wrote = ((BOOL(*)(id, SEL, id, BOOL))objc_msgSend)(
        jpeg, sel_registerName("writeToFile:atomically:"), zizhan_nsstr(path), YES);

    Class imgCls = objc_lookUpClass("UIImage");
    void (*savePhotos)(id, id, SEL, void *) = (void (*)(id, id, SEL, void *))dlsym(RTLD_DEFAULT, "UIImageWriteToSavedPhotosAlbum");
    if (imgCls && savePhotos) {
        id uiImg = ((id(*)(Class, SEL, id))objc_msgSend)(imgCls, sel_registerName("imageWithData:"), jpeg);
        if (uiImg) savePhotos(uiImg, nil, NULL, NULL);
    }
    fprintf(stderr, "ZIZHAN_CAMERA_APP: SHUTTER_SAVED path=%s bytes=%lu dcim_ok=%d\n", path, len, (int)wrote);
    fflush(stderr);
    char note[96];
    snprintf(note, sizeof(note), "已保存照片 (%lu KB)", len / 1024ul);
    zcam_app_update_hud(note);
}

static void zcam_app_did_meta(id self, SEL _cmd, id outObj, id objs, id conn) {
    (void)self; (void)_cmd; (void)outObj; (void)conn;
    unsigned long n = objs ? ((unsigned long(*)(id, SEL))objc_msgSend)(objs, sel_registerName("count")) : 0ul;
    if (!n) return;
    id first = ((id(*)(id, SEL, unsigned long))objc_msgSend)(objs, sel_registerName("objectAtIndex:"), 0ul);
    id sv = first ? ((id(*)(id, SEL))objc_msgSend)(first, sel_registerName("stringValue")) : nil;
    const char *s = sv ? ((const char *(*)(id, SEL))objc_msgSend)(sv, sel_registerName("UTF8String")) : NULL;
    if (s && s[0]) {
        char buf[128];
        snprintf(buf, sizeof(buf), "QR: %.80s", s);
        zcam_app_update_hud(buf);
    }
}

static id zcam_app_make_btn(Class btnCls, Class colCls, id target, SEL action, const char *title, CGRect frame, double alpha) {
    id b = ((id(*)(Class, SEL, long))objc_msgSend)(btnCls, sel_registerName("buttonWithType:"), 1l);
    if (!b) return nil;
    ((void(*)(id, SEL, CGRect))objc_msgSend)(b, sel_registerName("setFrame:"), frame);
    ((void(*)(id, SEL, id, unsigned long))objc_msgSend)(b, sel_registerName("setTitle:forState:"), zizhan_nsstr(title), 0ul);
    id white = ((id(*)(Class, SEL))objc_msgSend)(colCls, sel_registerName("whiteColor"));
    id bg = ((id(*)(Class, SEL, double, double))objc_msgSend)(colCls, sel_registerName("colorWithWhite:alpha:"), 0.12, alpha);
    ((void(*)(id, SEL, id, unsigned long))objc_msgSend)(b, sel_registerName("setTitleColor:forState:"), white, 0ul);
    ((void(*)(id, SEL, id))objc_msgSend)(b, sel_registerName("setBackgroundColor:"), bg);
    id layer = ((id(*)(id, SEL))objc_msgSend)(b, sel_registerName("layer"));
    if (layer) ((void(*)(id, SEL, double))objc_msgSend)(layer, sel_registerName("setCornerRadius:"), frame.size.height * 0.5);
    ((void(*)(id, SEL, id, SEL, unsigned long))objc_msgSend)(b, sel_registerName("addTarget:action:forControlEvents:"), target, action, 1ul << 6);
    return b;
}

static void zcam_app_try_attach_window(void *unused) {
    (void)unused;
    if (gCamAppOverlayView) return;
    Class appCls = objc_lookUpClass("UIApplication");
    Class winCls = objc_lookUpClass("UIWindow");
    Class viewCls = objc_lookUpClass("UIView");
    Class lblCls = objc_lookUpClass("UILabel");
    Class btnCls = objc_lookUpClass("UIButton");
    Class colCls = objc_lookUpClass("UIColor");
    if (!appCls || !winCls || !viewCls || !lblCls || !btnCls || !colCls) return;

    id app = ((id(*)(Class, SEL))objc_msgSend)(appCls, sel_registerName("sharedApplication"));
    SEL sAllW = sel_registerName("allWindowsIncludingInternalWindows:onlyVisibleWindows:");
    id wins = (app && ((BOOL(*)(Class, SEL, SEL))objc_msgSend)(winCls, sel_registerName("respondsToSelector:"), sAllW))
              ? ((id(*)(Class, SEL, BOOL, BOOL))objc_msgSend)(winCls, sAllW, NO, YES)
              : (app ? ((id(*)(id, SEL))objc_msgSend)(app, sel_registerName("windows")) : nil);
    unsigned long nw = wins ? ((unsigned long(*)(id, SEL))objc_msgSend)(wins, sel_registerName("count")) : 0ul;
    id targetWin = nil;
    for (unsigned long i = 0; i < nw; ++i) {
        id w = ((id(*)(id, SEL, unsigned long))objc_msgSend)(wins, sel_registerName("objectAtIndex:"), i);
        CGRect b = ((CGRect(*)(id, SEL))objc_msgSend)(w, sel_registerName("bounds"));
        if (b.size.width >= 320.0 && b.size.height >= 320.0) { targetWin = w; break; }
    }
    if (!targetWin) {
        static unsigned retries;
        if (++retries < 16) {
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW, 800 * NSEC_PER_MSEC),
                             dispatch_get_main_queue(), NULL, zcam_app_try_attach_window);
        }
        return;
    }

    if (!gCamAppDelegateObj) {
        Class dcls = objc_allocateClassPair(objc_lookUpClass("NSObject"), "PongZizhanCameraAppHandler18", 0);
        if (dcls) {
            class_addMethod(dcls, sel_registerName("act1x"), (IMP)zcam_app_act_1x, "v@:");
            class_addMethod(dcls, sel_registerName("actUltra"), (IMP)zcam_app_act_ultra, "v@:");
            class_addMethod(dcls, sel_registerName("actFront"), (IMP)zcam_app_act_front, "v@:");
            class_addMethod(dcls, sel_registerName("actAf"), (IMP)zcam_app_act_af, "v@:");
            class_addMethod(dcls, sel_registerName("actShutter"), (IMP)zcam_app_act_shutter, "v@:");
            class_addMethod(dcls, sel_registerName("captureOutput:didFinishProcessingPhoto:error:"), (IMP)zcam_app_did_finish_photo, "v@:@@@");
            class_addMethod(dcls, sel_registerName("captureOutput:didOutputMetadataObjects:fromConnection:"), (IMP)zcam_app_did_meta, "v@:@@@");
            objc_registerClassPair(dcls);
            gCamAppDelegateObj = ((id(*)(Class, SEL))objc_msgSend)(dcls, sel_registerName("new"));
        }
    }
    if (!gCamAppDelegateObj) return;

    CGRect wb = ((CGRect(*)(id, SEL))objc_msgSend)(targetWin, sel_registerName("bounds"));
    id root = ((id(*)(id, SEL, CGRect))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(viewCls, sel_registerName("alloc")),
        sel_registerName("initWithFrame:"), wb);
    ((void(*)(id, SEL, unsigned long))objc_msgSend)(root, sel_registerName("setAutoresizingMask:"), 18ul); /* W | H */
    id black = ((id(*)(Class, SEL))objc_msgSend)(colCls, sel_registerName("blackColor"));
    ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("setBackgroundColor:"), black);

    /* Build AVCaptureSession + 1x IMX766 input + PhotoOutput + MetadataOutput + PreviewLayer */
    zizhan_ensure_devices();
    Class sessCls = objc_lookUpClass("AVCaptureSession");
    Class poutCls = objc_lookUpClass("AVCapturePhotoOutput");
    Class moutCls = objc_lookUpClass("AVCaptureMetadataOutput");
    Class prevCls = objc_lookUpClass("AVCaptureVideoPreviewLayer");
    gCamAppSession = ((id(*)(Class, SEL))objc_msgSend)(sessCls, sel_registerName("new"));
    id inp = zcam_make_input(gBackDeviceSingleton);
    if (inp) {
        ((void(*)(id, SEL, id))objc_msgSend)(gCamAppSession, sel_registerName("addInput:"), inp);
        ((void(*)(id, SEL))objc_msgSend)(inp, sel_registerName("release"));
    }
    gCamAppPhotoOut = poutCls ? ((id(*)(Class, SEL))objc_msgSend)(poutCls, sel_registerName("new")) : nil;
    if (gCamAppPhotoOut) ((void(*)(id, SEL, id))objc_msgSend)(gCamAppSession, sel_registerName("addOutput:"), gCamAppPhotoOut);
    id mout = moutCls ? ((id(*)(Class, SEL))objc_msgSend)(moutCls, sel_registerName("new")) : nil;
    if (mout) {
        ((void(*)(id, SEL, id, dispatch_queue_t))objc_msgSend)(
            mout, sel_registerName("setMetadataObjectsDelegate:queue:"), gCamAppDelegateObj, dispatch_get_main_queue());
        ((void(*)(id, SEL, id))objc_msgSend)(gCamAppSession, sel_registerName("addOutput:"), mout);
    }

    id prevLayer = ((id(*)(Class, SEL, id))objc_msgSend)(prevCls, sel_registerName("layerWithSession:"), gCamAppSession);
    if (prevLayer) {
        CGRect pf = CGRectMake(20.0, 68.0, wb.size.width - 40.0, wb.size.height - 196.0);
        ((void(*)(id, SEL, CGRect))objc_msgSend)(prevLayer, sel_registerName("setFrame:"), pf);
        ((void(*)(id, SEL, id))objc_msgSend)(prevLayer, sel_registerName("setContentsGravity:"), zizhan_nsstr("resizeAspect"));
        id rlayer = ((id(*)(id, SEL))objc_msgSend)(root, sel_registerName("layer"));
        ((void(*)(id, SEL, id))objc_msgSend)(rlayer, sel_registerName("addSublayer:"), prevLayer);
    }

    gCamAppHudLabel = ((id(*)(id, SEL, CGRect))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(lblCls, sel_registerName("alloc")),
        sel_registerName("initWithFrame:"), CGRectMake(24.0, 26.0, wb.size.width - 48.0, 34.0));
    id white = ((id(*)(Class, SEL))objc_msgSend)(colCls, sel_registerName("whiteColor"));
    ((void(*)(id, SEL, id))objc_msgSend)(gCamAppHudLabel, sel_registerName("setTextColor:"), white);
    ((void(*)(id, SEL, long))objc_msgSend)(gCamAppHudLabel, sel_registerName("setTextAlignment:"), 1l);
    zcam_app_update_hud("实时光学预览就绪");
    ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), gCamAppHudLabel);

    const double cy = wb.size.height - 110.0;
    const double mid = wb.size.width * 0.5;
    id b06 = zcam_app_make_btn(btnCls, colCls, gCamAppDelegateObj, sel_registerName("actUltra"), "0.6x 超广角", CGRectMake(mid - 230.0, cy, 104.0, 38.0), 0.78);
    id b1x = zcam_app_make_btn(btnCls, colCls, gCamAppDelegateObj, sel_registerName("act1x"), "1x 主摄", CGRectMake(mid - 116.0, cy, 96.0, 38.0), 0.88);
    id bfr = zcam_app_make_btn(btnCls, colCls, gCamAppDelegateObj, sel_registerName("actFront"), "前置", CGRectMake(mid - 10.0, cy, 88.0, 38.0), 0.78);
    id baf = zcam_app_make_btn(btnCls, colCls, gCamAppDelegateObj, sel_registerName("actAf"), "AF 对焦", CGRectMake(mid + 88.0, cy, 108.0, 38.0), 0.78);
    id bsh = zcam_app_make_btn(btnCls, colCls, gCamAppDelegateObj, sel_registerName("actShutter"), "拍照保存", CGRectMake(mid - 72.0, wb.size.height - 62.0, 144.0, 48.0), 0.92);
    if (b06) ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), b06);
    if (b1x) ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), b1x);
    if (bfr) ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), bfr);
    if (baf) ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), baf);
    if (bsh) ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), bsh);

    ((void(*)(id, SEL, id))objc_msgSend)(targetWin, sel_registerName("addSubview:"), root);
    gCamAppOverlayView = root;
    ((void(*)(id, SEL))objc_msgSend)(gCamAppSession, sel_registerName("startRunning"));
    fprintf(stderr, "ZIZHAN_CAMERA_APP: READY %ux%u lenses=3 window=%.0fx%.0f\n",
            ZIZHAN_CAM_OUT_W, ZIZHAN_CAM_OUT_H, wb.size.width, wb.size.height);
    fflush(stderr);

    if (boot_option("zizhan_cam_autoshutter=1")) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 3500 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
            zcam_app_act_af(nil, NULL);
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 900 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
                zcam_app_act_shutter(nil, NULL);
            });
        });
    }
}

static void zizhan_camera_app_bridge_init(void) {
    if (gCamAppUiInstalled || boot_option("zizhan_camera_app_ui=0") || !boot_option("zizhan_stock_camera=1")) {
        return;
    }
    const char *prog = getprogname();
    if (!prog || strcmp(prog, "Camera") != 0) {
        return;
    }
    gCamAppUiInstalled = true;
    dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW, 1200 * NSEC_PER_MSEC),
                     dispatch_get_main_queue(), NULL, zcam_app_try_attach_window);
}

static void zizhan_avcapture_image(const struct mach_header *header, intptr_t slide) {
    (void)header; (void)slide;
    zizhan_ci_sw_policy();
    zizhan_avcapture_policy();
    zizhan_camera_app_bridge_init();
}

#endif /* ZIZHAN_AVCAPTURE18_H */
