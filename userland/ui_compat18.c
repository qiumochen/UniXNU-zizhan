/* SPDX-License-Identifier: MIT
 * iPadOS 18 runtime adapter. No 20G81 QuartzCore/Settings addresses or vtables.
 * Device input reuses the actual Pong kernel event queue and runtime HID APIs.
 */
#include <CoreFoundation/CoreFoundation.h>
#include <CoreGraphics/CoreGraphics.h>
#include <AudioToolbox/AudioQueue.h>
#include <dispatch/dispatch.h>
#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <libkern/OSCacheControl.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <mach-o/nlist.h>
#include <math.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/mount.h>
#include <sys/sysctl.h>
#include <sys/ucontext.h>
#include <unistd.h>
#include <notify.h>
#include "touch.h"
#include "zizhan-bringup18.h"
#include "zizhan-assistant-prefs18.h"
#include "zizhan-app-diagnostic18.h"
#include "zizhan-network-observer18.h"
#include "zizhan-weather-observer18.h"
#include "zizhan-statusbar18.h"
#include "zizhan-scene-orient18.h"
#include "zizhan-cc-fix18.h"
#include "zizhan-outer-fit18.h"
#include "zizhan-cllocation18.h"
#include "zizhan-ipa-install18.h"
#include "zizhan-debugd18.h"
#include "zizhan-cb-cm-guard18.h"
#include "zizhan-photos-mtl-limits18.h"
#define ZIZHAN_TZ_WAKE_UI18 1
#include "zizhan-ui-proc-policy18.h"
#include "zizhan-gestalt-cam18.h"
#include "zizhan-tz-wake18.h"
#include "zizhan-outer-native18.h"
#include "zizhan-safari-sync-uaf18.h"

static bool software_composition;
static bool scanout_format;
static bool renderer_installed;
static bool format_installed;
static bool personas_installed;
static bool springboard_process;
static bool phone_ui_process;
static bool photos_process;
/* Processes whose MobileGestalt answers this file adjusts: the phone UI processes and the render server (backboardd). */
static bool gestalt_process;
static bool skip_setup;
static IMP setup_reason_original;
static bool activation_installed;
static ptrdiff_t activation_offset;
static bool launchservices_process, launchservices_installed;
static bool installd_process, installd_directory_installed;
static bool pluginkit_process, pluginkit_directory_attempted;
static CFURLRef ls_base, ls_system, ls_user, ls_shared;
static CFURLRef installd_library;
static CFURLRef pluginkit_container;
static IMP battery_original;
static struct {Class cls;IMP original;} statusbar_factories[5];
static unsigned statusbar_factory_count;
static Class statusbar_provider,zizhan_pad_provider;
static bool statusbar_fallback_bridge_installed;
static bool statusbar_diagnostic_item_removed;
static char statusbar_delegate_key;
static char statusbar_rebuild_key;
static IMP statusbar_fallback_get,statusbar_fallback_set,statusbar_fallback_responds,statusbar_fallback_setup_original;
static Class (*phone_selector_original)(id,id);
static bool phone_selector_installed;
static IMP phone_prepare_original;
static Ivar phone_provider_ivar;
static IMP phone_layout_original;
static bool (*phone_gestalt_bool_original)(CFStringRef);
static CFTypeRef (*phone_gestalt_copy_original)(CFStringRef,uint32_t *);
static CFMutableDictionaryRef (*service_matching)(const char *);
static uint32_t (*matching_service)(uint32_t,CFDictionaryRef);
static int (*release_service)(uint32_t);
static CFURLRef container_root, container_library;
static void launchservices_directories(void);
static void installd_directory(void);
static void installd_codesign_policy(void);
static void pluginkit_directory(void);
static void phone_selector_image(const struct mach_header *,intptr_t);
static void phone_gestalt_image(const struct mach_header *,intptr_t);
static void phone_repair_actual_bar(void *);
static void stui_repair_bar(id);
static bool boot_option(const char *option);
static bool own_directory(const char *path);
void pong_boot_snapshot_start(const char *name);
void pong_settings18_start(void);

static char abi_type_kind(const char *type)
{
    /* Objective-C qualifiers describe ownership/direction, not the register
     * ABI. Darwin24 declares NSError ** as o^@; checking its first byte
     * against '^' silently disabled the PosterBoard storage adapter. */
    if(!type)return 0;
    while(*type && strchr("rnNoORV",*type))type++;
    return *type;
}
static bool method_abi(Method method,const char *result,unsigned argc,const char *arguments)
{
    if(!method || method_getNumberOfArguments(method)!=argc+2)return false;
    char *type=method_copyReturnType(method);
    char kind=abi_type_kind(type);
    bool valid=kind && strchr(result,kind);
    free(type);
    for(unsigned i=0;valid && i<argc;i++) {
        type=method_copyArgumentType(method,i+2);
        valid=abi_type_kind(type)==arguments[i];
        free(type);
    }
    return valid;
}

/* The adapted launch cache has one canonical LaunchDaemons directory. That
 * loses launchd's Angel classification for PosterBoard: RunningBoard chose
 * the SystemXPCService 6 MiB defaults instead of its stock Angel policy.
 * Use an identity view ONLY for this synchronous policy lookup. The original
 * identity, bundle, PID, entitlements and service registration stay native.
 * RunningBoard still constructs its own limits from the matching board plist.
 */
static IMP poster_jetsam_original;
static Class poster_jetsam_identity;
static char poster_jetsam_source_key;
static id poster_jetsam_source(id self)
{ return objc_getAssociatedObject(self,&poster_jetsam_source_key); }
static unsigned char poster_jetsam_service_type(id self,SEL selector)
{ (void)self;(void)selector;return 3; /* native osServiceType: Angel */ }
static BOOL poster_jetsam_is_application(id self,SEL selector)
{ (void)self;(void)selector;return NO; }
static id poster_jetsam_label(id self,SEL selector)
{ return ((id(*)(id,SEL))objc_msgSend)(poster_jetsam_source(self),selector); }
static id poster_jetsam_forward(id self,SEL selector,SEL query)
{ (void)selector;(void)query;return poster_jetsam_source(self); }
static BOOL poster_jetsam_responds(id self,SEL selector,SEL query)
{ (void)selector;return ((BOOL(*)(id,SEL,SEL))objc_msgSend)(poster_jetsam_source(self),sel_registerName("respondsToSelector:"),query); }
static id poster_jetsam_properties(id self,SEL selector,int pid,id identity,id bundle,BOOL platform)
{
    SEL label_query=sel_registerName("consistentLaunchdJobLabel");
    Method label=identity?class_getInstanceMethod(object_getClass(identity),label_query):NULL;
    if(method_abi(label,"@",0,"")) {
        id value=((id(*)(id,SEL))objc_msgSend)(identity,label_query);
        if(value && CFEqual((CFTypeRef)value,CFSTR("com.apple.PosterBoard"))) {
            id view=((id(*)(id,SEL))objc_msgSend)((id)poster_jetsam_identity,sel_registerName("new"));
            if(view) {
                objc_setAssociatedObject(view,&poster_jetsam_source_key,identity,OBJC_ASSOCIATION_RETAIN_NONATOMIC);
                id result=((id(*)(id,SEL,int,id,id,BOOL))poster_jetsam_original)(self,selector,pid,view,bundle,platform);
                ((void(*)(id,SEL))objc_msgSend)(view,sel_registerName("release"));
                static unsigned reported;
                if(__atomic_fetch_add(&reported,1,__ATOMIC_RELAXED)<3)
                    fprintf(stderr,"Pong Poster18: native Angel memory policy selected for PosterBoard\n");
                return result;
            }
        }
    }
    return ((id(*)(id,SEL,int,id,id,BOOL))poster_jetsam_original)(self,selector,pid,identity,bundle,platform);
}
static void poster_jetsam_image(const struct mach_header *header,intptr_t slide)
{
    (void)header;(void)slide;
    if(poster_jetsam_original)return;
    Class manager=objc_lookUpClass("RBJetsamPropertyManager");
    Class identity=objc_lookUpClass("RBSProcessIdentity");
    SEL query=sel_registerName("jetsamPropertiesForProcess:identity:bundleProperties:isPlatformBinary:");
    Method method=manager?class_getInstanceMethod(manager,query):NULL;
    Method type=identity?class_getInstanceMethod(identity,sel_registerName("osServiceType")):NULL;
    if(!method_abi(method,"@",4,"i@@B") || !method_abi(type,"C",0,""))return;
    Class view=objc_allocateClassPair(objc_lookUpClass("NSObject"),"PongPosterJetsamIdentity18",0);
    if(!view)return;
    if(!class_addMethod(view,sel_registerName("osServiceType"),(IMP)poster_jetsam_service_type,method_getTypeEncoding(type)) ||
       !class_addMethod(view,sel_registerName("isApplication"),(IMP)poster_jetsam_is_application,"B16@0:8") ||
       !class_addMethod(view,sel_registerName("consistentLaunchdJobLabel"),(IMP)poster_jetsam_label,"@16@0:8") ||
       !class_addMethod(view,sel_registerName("forwardingTargetForSelector:"),(IMP)poster_jetsam_forward,"@24@0:8:16") ||
       !class_addMethod(view,sel_registerName("respondsToSelector:"),(IMP)poster_jetsam_responds,"B24@0:8:16")) {
        objc_disposeClassPair(view);return;
    }
    objc_registerClassPair(view);poster_jetsam_identity=view;
    poster_jetsam_original=method_setImplementation(method,(IMP)poster_jetsam_properties);
}

/* Phone identity still uses Pong's real screen. The native provider factory
 * falls back to a diagnostic label for an unlisted width/height tuple. Reuse
 * its real 1080px phone layout only for this main display, with the factory's
 * normal initialization and the supplied 22H374 Objective-C signatures. */
static double phone_reference_scale(id self,SEL selector)
{
    (void)self;(void)selector;
    /* This class method also runs during UIKit's screen/provider discovery.
     * Reentering +mainScreen here can wait on that same initialization. Pong's
     * ADT and framebuffer use scale 3; no UIKit calls are needed to report it. */
    return 3.0;
}
/* 22H374 can retain a diagnostic provider selected before +load completes.
 * Give that provider a real, separately allocated phone layout. Its 24-byte
 * instance cannot be changed into a 240-byte DynamicSplit object in place.
 * All regions, placements, clocks and battery views still come from UIKit;
 * none are drawn by this adapter and no hardware values are synthesized. */
static id phone_fallback_delegate(id self)
{
    id delegate=objc_getAssociatedObject(self,&statusbar_delegate_key);
    if(delegate || !statusbar_provider)return delegate;
    delegate=((id(*)(id,SEL))objc_msgSend)((id)statusbar_provider,sel_registerName("new"));
    if(!delegate)return nil;
    id bar=((id(*)(id,SEL))statusbar_fallback_get)(self,sel_registerName("statusBar"));
    ((void(*)(id,SEL,id))objc_msgSend)(delegate,sel_registerName("setStatusBar:"),bar);
    objc_setAssociatedObject(self,&statusbar_delegate_key,delegate,OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    ((void(*)(id,SEL))objc_msgSend)(delegate,sel_registerName("release"));
    // This weak statusBar link also finds server-owned bars absent from
    // UIApplication.windows. Rebuild once after the current native update
    // unwinds; swapping an in-use provider synchronously is unsafe.
    if(bar && !objc_getAssociatedObject(bar,&statusbar_rebuild_key)) {
        objc_setAssociatedObject(bar,&statusbar_rebuild_key,(id)kCFBooleanTrue,OBJC_ASSOCIATION_RETAIN_NONATOMIC);
        id retained=((id(*)(id,SEL))objc_msgSend)(bar,sel_registerName("retain"));
        dispatch_async_f(dispatch_get_main_queue(),retained,phone_repair_actual_bar);
    }
    return objc_getAssociatedObject(self,&statusbar_delegate_key);
}
static void phone_fallback_set_bar(id self,SEL selector,id bar)
{
    ((void(*)(id,SEL,id))statusbar_fallback_set)(self,selector,bar);
    id delegate=phone_fallback_delegate(self);
    if(delegate)((void(*)(id,SEL,id))objc_msgSend)(delegate,selector,bar);
}
static id phone_fallback_setup(id self,SEL selector,id container)
{
    id delegate=phone_fallback_delegate(self);
    if(!delegate)return ((id(*)(id,SEL,id))statusbar_fallback_setup_original)(self,selector,container);
    id regions=((id(*)(id,SEL,id))objc_msgSend)(delegate,selector,container);
    static unsigned reported;
    if(__atomic_fetch_add(&reported,1,__ATOMIC_RELAXED)<3)
        fprintf(stderr,"Pong UI18: diagnostic provider replaced by native phone regions\n");
    return regions;
}
static id phone_fallback_placements(id self,SEL selector,id region)
{ return ((id(*)(id,SEL,id))objc_msgSend)(phone_fallback_delegate(self),selector,region); }
static id phone_fallback_style(id self,SEL selector,long long style)
{ return ((id(*)(id,SEL,long long))objc_msgSend)(phone_fallback_delegate(self),selector,style); }
static id phone_fallback_clock(id self,SEL selector)
{ return ((id(*)(id,SEL))objc_msgSend)(phone_fallback_delegate(self),selector); }
static BOOL phone_fallback_responds(id self,SEL selector,SEL query)
{
    if(((BOOL(*)(id,SEL,SEL))statusbar_fallback_responds)(self,selector,query))return YES;
    return ((BOOL(*)(id,SEL,SEL))objc_msgSend)(phone_fallback_delegate(self),selector,query);
}
static id phone_fallback_forward(id self,SEL selector,SEL query)
{
    (void)selector;
    id delegate=phone_fallback_delegate(self);
    return delegate && ((BOOL(*)(id,SEL,SEL))objc_msgSend)(delegate,sel_registerName("respondsToSelector:"),query)?delegate:nil;
}
static BOOL phone_fallback_class_flag(id self,SEL selector)
{ (void)self;return ((BOOL(*)(id,SEL))objc_msgSend)((id)statusbar_provider,selector); }
static CGSize phone_fallback_class_size(id self,SEL selector,long long orientation)
{ (void)self;return ((CGSize(*)(id,SEL,long long))objc_msgSend)((id)statusbar_provider,selector,orientation); }
static void phone_fallback_policy(void)
{
    if(statusbar_fallback_bridge_installed || !statusbar_provider)return;
    Class fallback=objc_lookUpClass("_UIStatusBarVisualProvider_Fallback");
    const char *names[]={"statusBar","setStatusBar:","setupInContainerView:",
        "orderedDisplayItemPlacementsInRegionWithIdentifier:","styleAttributesForStyle:","clockFont"};
    const char *results[]={"@","v","@","@","@","@"};
    const unsigned counts[]={0,1,1,1,1,0};
    const char *args[]={"","@","@","@","q",""};
    Method methods[6];
    for(unsigned i=0;i<6;i++) {
        SEL sel=sel_registerName(names[i]);
        methods[i]=fallback?class_getInstanceMethod(fallback,sel):NULL;
        if(!method_abi(methods[i],results[i],counts[i],args[i]) ||
           !method_abi(class_getInstanceMethod(statusbar_provider,sel),results[i],counts[i],args[i]))return;
    }
    SEL responds=sel_registerName("respondsToSelector:"),forward=sel_registerName("forwardingTargetForSelector:");
    Method rm=class_getInstanceMethod(fallback,responds),fm=class_getInstanceMethod(fallback,forward);
    if(!method_abi(rm,"Bc",1,":") || !method_abi(fm,"@",1,":"))return;
    Class meta=object_getClass((id)fallback);
    const char *flags[]={"scalesWithScreenNativeScale","requiresIterativeOverflowLayout"};
    for(unsigned i=0;i<2;i++)if(!method_abi(class_getClassMethod(fallback,sel_registerName(flags[i])),"Bc",0,"") ||
        !method_abi(class_getClassMethod(statusbar_provider,sel_registerName(flags[i])),"Bc",0,""))return;
    SEL size=sel_registerName("intrinsicContentSizeForOrientation:");
    Method sm=class_getClassMethod(fallback,size),ps=class_getClassMethod(statusbar_provider,size);
    if(!method_abi(sm,"{",1,"q") || !method_abi(ps,"{",1,"q"))return;
    statusbar_fallback_get=method_getImplementation(methods[0]);
    statusbar_fallback_set=method_setImplementation(methods[1],(IMP)phone_fallback_set_bar);
    statusbar_fallback_setup_original=method_setImplementation(methods[2],(IMP)phone_fallback_setup);
    method_setImplementation(methods[3],(IMP)phone_fallback_placements);
    method_setImplementation(methods[4],(IMP)phone_fallback_style);
    method_setImplementation(methods[5],(IMP)phone_fallback_clock);
    statusbar_fallback_responds=method_getImplementation(rm);
    class_addMethod(fallback,responds,(IMP)phone_fallback_responds,method_getTypeEncoding(rm));
    class_addMethod(fallback,forward,(IMP)phone_fallback_forward,method_getTypeEncoding(fm));
    for(unsigned i=0;i<2;i++)method_setImplementation(class_getClassMethod(fallback,sel_registerName(flags[i])),(IMP)phone_fallback_class_flag);
    method_setImplementation(sm,(IMP)phone_fallback_class_size);
    class_addMethod(meta,sel_registerName("referenceScreenScale"),(IMP)phone_reference_scale,"d16@0:8");
    statusbar_fallback_bridge_installed=true;
    fprintf(stderr,"Pong UI18: rdar diagnostic layout removed; native clock/battery layout connected\n");
}
static BOOL phone_diagnostic_item_enabled(id self,SEL selector,id item,id data)
{ (void)self;(void)selector;(void)item;(void)data;return NO; }
static void phone_remove_diagnostic_item(void)
{
    if(statusbar_diagnostic_item_removed)return;
    Class cls=objc_lookUpClass("_UIStatusBarFallbackItem");
    Method method=cls?class_getInstanceMethod(cls,sel_registerName("canEnableDisplayItem:fromData:")):NULL;
    if(!method_abi(method,"Bc",2,"@@"))return;
    method_setImplementation(method,(IMP)phone_diagnostic_item_enabled);
    statusbar_diagnostic_item_removed=true;
}
/* zizhan has an unfolded2160x1916 panel atscale2. A nil-screen selector
 * call previously inherited Pong's phone/defaultscale3 candidate. Select
 * the OS's full-width Pad provider instead of moving battery subviews or
 * substituting battery values. Actualpanel gate and explicit=0 rollback;
 * non-zizhan screens keep their original factory/provider result. */
static bool zizhan_statusbar_enabled(void)
{ return !boot_option("zizhan_statusbar=0"); }
static bool zizhan_statusbar_screen(id screen)
{
    if(!zizhan_statusbar_enabled())return false;
    static bool board;
    if(!board) {
        CFMutableDictionaryRef (*matching)(const char *)=dlsym(RTLD_DEFAULT,"IOServiceMatching");
        uint32_t (*get)(uint32_t,CFDictionaryRef)=dlsym(RTLD_DEFAULT,"IOServiceGetMatchingService");
        int (*release)(uint32_t)=dlsym(RTLD_DEFAULT,"IOObjectRelease");
        if(!matching||!get||!release)return false;
        CFMutableDictionaryRef dict=matching("IOService");
        const void *keys[]={CFSTR("PongPanel"),CFSTR("backlight-control")};
        const void *values[]={CFSTR("zizhan L18 primary / SM8475 DSI0"),kCFBooleanTrue};
        CFDictionaryRef properties=CFDictionaryCreate(NULL,keys,values,2,&kCFTypeDictionaryKeyCallBacks,&kCFTypeDictionaryValueCallBacks);
        if(!dict||!properties){if(dict)CFRelease(dict);if(properties)CFRelease(properties);return false;}
        CFDictionarySetValue(dict,CFSTR("IOPropertyMatch"),properties);CFRelease(properties);
        uint32_t service=get(0,dict);if(!service)return false;release(service);board=true;
    }
    CGRect bounds=CGRectZero;double scale=0;
    if(screen) {
        bounds=((CGRect(*)(id,SEL))objc_msgSend)(screen,sel_registerName("nativeBounds"));
        scale=((double(*)(id,SEL))objc_msgSend)(screen,sel_registerName("nativeScale"));
    }
    return zizhan_statusbar_native_pad(1,board,screen!=nil,bounds.size.width,bounds.size.height,scale);
}
static double zizhan_statusbar_scale(id self,SEL selector)
{ (void)self;(void)selector;return 2.0; }
static Class zizhan_statusbar_provider(const char *base_name,const char *name)
{
    if(!zizhan_statusbar_enabled())return Nil;
    Class base=objc_lookUpClass(base_name);if(!base)return Nil;
    const char *names[]={"init","setupInContainerView:","sizeUpdatedFromSize:"};
    if(!method_abi(class_getInstanceMethod(base,sel_registerName(names[0])),"@",0,"") ||
       !method_abi(class_getInstanceMethod(base,sel_registerName(names[1])),"@",1,"@"))return Nil;
    Class result=objc_allocateClassPair(base,name,0);if(!result)return Nil;
    if(!class_addMethod(object_getClass((id)result),sel_registerName("referenceScreenScale"),(IMP)zizhan_statusbar_scale,"d16@0:8")) {
        objc_disposeClassPair(result);return Nil;
    }
    objc_registerClassPair(result);return result;
}
static void zizhan_statusbar_geometry(id view,unsigned depth,unsigned *remaining)
{
    if(!view||!depth||!*remaining)return;--*remaining;
    const char *name=object_getClassName(view);
    if(name&&(strstr(name,"StatusBar")||strstr(name,"Battery"))) {
        Method frame=class_getInstanceMethod(object_getClass(view),sel_registerName("frame"));
        Method bounds=class_getInstanceMethod(object_getClass(view),sel_registerName("bounds"));
        if(method_abi(frame,"{",0,"")&&method_abi(bounds,"{",0,"")) {
            CGRect f=((CGRect(*)(id,SEL))objc_msgSend)(view,sel_registerName("frame"));
            CGRect b=((CGRect(*)(id,SEL))objc_msgSend)(view,sel_registerName("bounds"));
            fprintf(stderr,"Zizhan statusbar18: class=%s frame=%.2f/%.2f/%.2f/%.2f bounds=%.2f/%.2f/%.2f/%.2f\n",name,f.origin.x,f.origin.y,f.size.width,f.size.height,b.origin.x,b.origin.y,b.size.width,b.size.height);
        }
    }
    id children=((id(*)(id,SEL))objc_msgSend)(view,sel_registerName("subviews"));
    if(!children)return;CFIndex count=CFArrayGetCount((CFArrayRef)children);
    for(CFIndex i=0;i<count&&*remaining;++i)zizhan_statusbar_geometry((id)CFArrayGetValueAtIndex((CFArrayRef)children,i),depth-1,remaining);
}
static void zizhan_statusbar_late_geometry(void *context)
{
    id view=(id)context;unsigned budget=256;
    fprintf(stderr,"Zizhan statusbar18: late_geometry begin budget=256 readonly=1\n");
    zizhan_statusbar_geometry(view,16,&budget);
    fprintf(stderr,"Zizhan statusbar18: late_geometry end visited=%u\n",256-budget);
    ((void(*)(id,SEL))objc_msgSend)(view,sel_registerName("release"));
}
static Class phone_statusbar(unsigned index,id self,SEL selector,id screen,id info)
{
    if(zizhan_pad_provider&&zizhan_statusbar_screen(screen))return zizhan_pad_provider;
    /* Resolve the known Pong screen before entering the native candidate
     * enumerator, matching the order used before services42. */
    // UIKit uses nil for its default display during screen construction.
    // This adapter is already restricted to Pong; do not reenter mainScreen.
    if(!screen && statusbar_provider)return statusbar_provider;
    if(screen && statusbar_provider) {
        CGRect bounds=((CGRect(*)(id,SEL))objc_msgSend)(screen,sel_registerName("nativeBounds"));
        double scale=((double(*)(id,SEL))objc_msgSend)(screen,sel_registerName("nativeScale"));
        if(((bounds.size.width==1080 && bounds.size.height==2412) ||
            (bounds.size.height==1080 && bounds.size.width==2412)) && scale>0 && scale<=4) {
            static unsigned reported;
            if(__atomic_fetch_add(&reported,1,__ATOMIC_RELAXED)<3)
                fprintf(stderr,"Pong UI18: actual 1080x2412 phone status bar selected\n");
            return statusbar_provider;
        }
    }
    return ((Class(*)(id,SEL,id,id))statusbar_factories[index].original)(self,selector,screen,info);
}
/* Darwin24 compares a candidate's IMP with its parent's IMP. Each factory
 * must have a distinct wrapper, even though the Pong screen policy is shared. */
#define PHONE_FACTORY(N) static Class phone_factory##N(id s,SEL c,id screen,id info) \
    { return phone_statusbar(N,s,c,screen,info); }
PHONE_FACTORY(0)
PHONE_FACTORY(1)
PHONE_FACTORY(2)
PHONE_FACTORY(3)
#undef PHONE_FACTORY
static void phone_presentation(void)
{
    if(!phone_ui_process || statusbar_factory_count) {
        return;
    }
    char product[64]={0};size_t size=sizeof(product)-1;
    if(sysctlbyname("hw.product",product,&size,NULL,0) || strcmp(product,"iPhone17,1")) {
        return;
    }
    phone_remove_diagnostic_item();
    zizhan_pad_provider=zizhan_statusbar_provider("_UIStatusBarVisualProvider_Pad","ZizhanStatusBar18InnerPad");
    Class base=objc_lookUpClass("_UIStatusBarVisualProvider_DynamicSplitMedium");
    if(!base)base=objc_lookUpClass("_UIStatusBarVisualProvider_Split1080");
    if(!base)return;
    // DynamicSplitMedium does not declare referenceScreenScale in 22H374.
    // It is an optional class query, which this concrete Pong subclass adds.
    // Requiring it on the base silently skipped the entire provider adapter.
    Class provider=objc_allocateClassPair(base,"PongStatusBar18Phone1080",0);
    if(!provider)return;
    if(!class_addMethod(object_getClass((id)provider),sel_registerName("referenceScreenScale"),(IMP)phone_reference_scale,"d16@0:8")) {
        objc_disposeClassPair(provider);return;
    }
    objc_registerClassPair(provider);statusbar_provider=provider;
    phone_fallback_policy();
    // Keep _prepareVisualProviderIfNeeded's native class selection branch:
    // it initializes scale/reference/overflow flags before provider init.
    // Darwin24's C selector compares each subclass IMP with its parent.
    // Hooking every class to the same IMP makes it discard all candidates.
    // Keep the root implementation intact and use distinct child IMPs.
    const char *names[]={"_UIStatusBarVisualProvider_iOS","_UIStatusBarVisualProvider_Phone",
        "_UIStatusBarVisualProvider_Split","_UIStatusBarVisualProvider_DynamicSplit"};
    const IMP replacements[]={(IMP)phone_factory0,(IMP)phone_factory1,(IMP)phone_factory2,(IMP)phone_factory3};
    SEL selector=sel_registerName("visualProviderSubclassForScreen:visualProviderInfo:");
    /* services43 rendered with only the iOS factory adapted. The broader
     * services44 overrides ran before any scanout and never completed the
     * main-queue wake. Keep child factory discovery native during boot;
     * the extended candidate policy remains an explicit development option. */
    unsigned count=boot_option("pong_statusbar_factories=1")?4:1;
    for(unsigned i=0;i<count;i++) {
        Class factory=objc_lookUpClass(names[i]);
        Method method=factory?class_getClassMethod(factory,selector):NULL;
        if(!method_abi(method,"#",2,"@@"))continue;
        // Do not mutate an inherited method through a child class handle.
        unsigned n=0;Method *own=class_copyMethodList(object_getClass((id)factory),&n);
        bool declared=false;
        for(unsigned j=0;j<n;j++)if(method_getName(own[j])==selector)declared=true;
        free(own);if(!declared)continue;
        statusbar_factories[i].cls=factory;
        statusbar_factories[i].original=method_setImplementation(method,replacements[i]);
        statusbar_factory_count++;
    }
    fprintf(stderr,"Pong UI18: native phone status bar factories installed=%u\n",
        statusbar_factory_count);
}

/* This restore supplies iPad artwork. Use 22H374 WallpaperKit's own
 * compatibility selectors for its real catalogs on Pong, rather than clone
 * collection UUIDs or change the user's selected iPhone identity. */
static bool wallpaper_process,wallpaper_paths_process,wallpaper_policy_installed;
static BOOL (*wallpaper_original_collection)(id,SEL,id);
static BOOL wallpaper_collection_path(id self,SEL selector,id url)
{
    if(!wallpaper_original_collection(self,selector,url))return NO;
    if(!url || CFGetTypeID((CFTypeRef)url)!=CFURLGetTypeID())return YES;
    CFStringRef path=CFURLCopyFileSystemPath((CFURLRef)url,kCFURLPOSIXPathStyle);
    char original[PATH_MAX],phone[PATH_MAX];
    bool usable=path && CFStringGetCString(path,original,sizeof original,kCFStringEncodingUTF8);
    if(path)CFRelease(path);
    if(!usable)return YES;
    const char *prefix="/Library/Wallpaper/Collections/";
    if(strncmp(original,prefix,strlen(prefix)))return YES;
    char *suffix=strstr(original,"~ipad.wallpaperCollection");
    if(!suffix || strcmp(suffix,"~ipad.wallpaperCollection"))return YES;
    // _loadSystemWallpaperCollections keys by UUID. An iPad directory
    // scanned after its phone wrapper overwrote the adapted screen variant.
    // Only exclude the duplicate when the matching real wrapper is present.
    int n=snprintf(phone,sizeof phone,"%.*s~iphone.wallpaperCollection/WallpaperCollection.plist",
        (int)(suffix-original),original);
    return n>0 && (size_t)n<sizeof phone && access(phone,R_OK)==0?NO:YES;
}
static BOOL wallpaper_resource_compat(id self,SEL selector)
{ (void)self;(void)selector;return YES; }
static void wallpaper_resource_policy(void)
{
    if(wallpaper_paths_process && !wallpaper_original_collection) {
        Class cls=objc_lookUpClass("WKWallpaperRepresentingCollection");
        Method method=cls?class_getClassMethod(cls,sel_registerName("shouldLoadWallpaperCollectionAtURL:")):NULL;
        if(method_abi(method,"Bc",1,"@")) {
            wallpaper_original_collection=(BOOL (*)(id,SEL,id))method_setImplementation(method,(IMP)wallpaper_collection_path);
            fprintf(stderr,"Pong UI18: native wallpaper scan prefers installed phone path per UUID\n");
        }
    }
    if(!wallpaper_process || wallpaper_policy_installed)return;
    Class cls=objc_lookUpClass("NSUserDefaults");
    Method product=cls?class_getInstanceMethod(cls,sel_registerName("wk_ignoreProductTypesForWallpaperBundle")):NULL;
    Method screen=cls?class_getInstanceMethod(cls,sel_registerName("wk_ignoreLogicalScreenClassForWallpaperBundle")):NULL;
    if(!method_abi(product,"Bc",0,"") || !method_abi(screen,"Bc",0,""))return;
    method_setImplementation(product,(IMP)wallpaper_resource_compat);
    method_setImplementation(screen,(IMP)wallpaper_resource_compat);
    wallpaper_policy_installed=true;
    fprintf(stderr,"Pong UI18: original 22H374 wallpaper catalogs enabled for Pong screen\n");
}

/* Same single-user container policy as the working iOS16 port. Native
 * UID containers remain in use. Do not disable launchd's Darwin24 proxy
 * personas, which are separate from per-user MCM persona containers. */
static BOOL no_container_personas(id self,SEL selector)
{ (void)self;(void)selector;return NO; }

/* 22H374 SBLockdownManager still stores its local UI state as an int.
 * Its original method maps Activated/FactoryActivated to 2. Discover the
 * ivar at runtime, rather than copying the old OS's +8 offset. This is a
 * development SpringBoard setup policy, not a mobileactivationd/SEP reply. */
static void setup_activation(id self,SEL selector)
{
    (void)selector;
    const int state=2;
    memcpy((char *)self+activation_offset,&state,sizeof(state));
    static unsigned reported;
    if(__atomic_fetch_add(&reported,1,__ATOMIC_RELAXED)==0)
        fprintf(stderr,"Pong UI18: development SpringBoard activation UI selected\n");
}

/* The supplied 22H374 method is B24@0:8Q16, as on 20G81. Keep its actual
 * transition/notification implementation and return value, passing the
 * no-assistant reason requested by the Pong bring-up boot option. */
static BOOL setup_reason(id self,SEL selector,unsigned long long reason)
{
    static unsigned reported;
    if(reason && __atomic_fetch_add(&reported,1,__ATOMIC_RELAXED)<3)
        fprintf(stderr,"Pong UI18: development setup reason %llu skipped\n",reason);
    return ((BOOL(*)(id,SEL,unsigned long long))setup_reason_original)(self,selector,0);
}

static void springboard_setup_policy(void)
{
    if(!springboard_process || !skip_setup)return;
    if(!activation_installed) {
        Class cls=objc_lookUpClass("SBLockdownManager");
        Method method=cls?class_getInstanceMethod(cls,sel_registerName("_setupActivationState")):NULL;
        Ivar ivar=cls?class_getInstanceVariable(cls,"_state"):NULL;
        const char *type=ivar?ivar_getTypeEncoding(ivar):NULL;
        ptrdiff_t offset=ivar?ivar_getOffset(ivar):-1;
        if(method_abi(method,"v",0,"") && type && type[0] && strchr("iI",type[0]) &&
           offset>=(ptrdiff_t)sizeof(void *) &&
           (size_t)offset+sizeof(int)<=class_getInstanceSize(cls)) {
            activation_offset=offset;
            method_setImplementation(method,(IMP)setup_activation);
            activation_installed=true;
            fprintf(stderr,"Pong UI18: 22H374 activation UI policy installed\n");
        }
    }
    if(!setup_reason_original) {
        Class cls=objc_lookUpClass("SBSetupManager");
        Method method=cls?class_getInstanceMethod(cls,sel_registerName("_setSetupRequiredReason:")):NULL;
        if(method_abi(method,"B",1,"Q")) {
            setup_reason_original=method_setImplementation(method,(IMP)setup_reason);
            fprintf(stderr,"Pong UI18: 22H374 Setup Assistant UI policy installed\n");
        }
    }
}

/* Reuse the working iOS16 policy, with 22H374's actual method ABI.
 * The method normally queries connectedDevices before returning nil when
 * there is no internal battery. Avoid its powerd wait only while this port
 * has no published physical power source. Keep the original path whenever
 * an IOPMPowerSource is present; never invent charge/health values. */
static id internal_battery(id self,SEL selector)
{
    CFMutableDictionaryRef match=service_matching("IOPMPowerSource");
    if(!match)return ((id(*)(id,SEL))battery_original)(self,selector);
    uint32_t source=matching_service(0,match); /* consumes match */
    if(source) {
        release_service(source);
        return ((id(*)(id,SEL))battery_original)(self,selector);
    }
    static unsigned reported;
    if(__atomic_fetch_add(&reported,1,__ATOMIC_RELAXED)==0)
        fprintf(stderr,"Pong UI18: no physical power source; omit unavailable battery status\n");
    return nil;
}

static void springboard_platform_policy(void)
{
    if(!springboard_process || battery_original)return;
    Class cls=objc_lookUpClass("BCBatteryDeviceController");
    Method method=cls?class_getInstanceMethod(cls,sel_registerName("sb_deviceInternalBattery")):NULL;
    if(!method_abi(method,"@",0,""))return;
    service_matching=(__typeof__(service_matching))dlsym(RTLD_DEFAULT,"IOServiceMatching");
    matching_service=(__typeof__(matching_service))dlsym(RTLD_DEFAULT,"IOServiceGetMatchingService");
    release_service=(__typeof__(release_service))dlsym(RTLD_DEFAULT,"IOObjectRelease");
    if(!service_matching || !matching_service || !release_service)return;
    battery_original=method_setImplementation(method,(IMP)internal_battery);
}

static void container_persona_policy(void)
{
    if(personas_installed)return;
    Class cls=objc_lookUpClass("MCMUserIdentityCache");
    Method method=cls?class_getClassMethod(cls,sel_registerName("personasAreSupported")):NULL;
    if(!method_abi(method,"Bc",0,""))return;
    method_setImplementation(method,(IMP)no_container_personas);
    personas_installed=true;
    fprintf(stderr,"Pong UI18: native single-user container paths selected\n");
}

/* A new unencrypted Data has no persona.kb. In 22H374 --init can finish
 * without creating it, but the daemon's disk loader then aborts on ENOENT.
 * Let the matching executable's own platform class create and serialize
 * its empty initial registry. No plist schema, users, key material or
 * persona IDs are fabricated; existing registries are never replaced. */
static void initialize_persona_manifest(void)
{
    const char *path="/private/var/keybags/persona.kb";
    struct stat st;
    if(geteuid()!=0 || lstat(path,&st)==0 || errno!=ENOENT)return;
    if(lstat("/private/var/keybags",&st)!=0 || !S_ISDIR(st.st_mode) ||
       st.st_uid!=0 || (st.st_mode&0077))return;
    Class cls=objc_lookUpClass("UMDPersonaManifest");
    SEL make=sel_registerName("manifest"),encode=sel_registerName("dataValue");
    if(!method_abi(cls?class_getClassMethod(cls,make):NULL,"@",0,""))return;
    id manifest=((id(*)(id,SEL))objc_msgSend)((id)cls,make);
    if(!manifest || !method_abi(class_getInstanceMethod(object_getClass(manifest),encode),"@",0,""))return;
    id data=((id(*)(id,SEL))objc_msgSend)(manifest,encode);
    if(!data || CFGetTypeID((CFTypeRef)data)!=CFDataGetTypeID())return;
    CFIndex length=CFDataGetLength((CFDataRef)data);
    if(length<=0 || length>4*1024*1024)return;
    /* Publish only a complete registry. A crash during the old direct
     * O_EXCL write left a truncated persona.kb that all later boots kept. */
    char temporary[]="/private/var/keybags/.persona.kb.pong.XXXXXX";
    int fd=mkstemp(temporary);
    if(fd<0)return;
    (void)fcntl(fd,F_SETFD,FD_CLOEXEC);
    const UInt8 *bytes=CFDataGetBytePtr((CFDataRef)data);
    size_t written=0;
    while(written<(size_t)length) {
        ssize_t n=write(fd,bytes+written,(size_t)length-written);
        if(n<0 && errno==EINTR)continue;
        if(n<=0)break;
        written+=(size_t)n;
    }
    int saved=0;
    if(written!=(size_t)length || fsync(fd)!=0)saved=errno?errno:EIO;
    if(close(fd)!=0 && !saved)saved=errno;
    bool published=false;
    if(!saved) {
        if(link(temporary,path)==0)published=true;
        else if(errno!=EEXIST)saved=errno;
    }
    (void)unlink(temporary);
    if(saved) {
        fprintf(stderr,"Pong UI18: native persona registry write failed errno=%d\n",saved);
    } else if(published) {
        int directory=open("/private/var/keybags",O_RDONLY|O_DIRECTORY|O_NOFOLLOW|O_CLOEXEC);
        if(directory>=0) {
            if(fsync(directory)!=0)
                fprintf(stderr,"Pong UI18: persona registry published; directory sync errno=%d\n",errno);
            (void)close(directory);
        }
        fprintf(stderr,"Pong UI18: 22H374 serialized initial persona registry (%ld bytes)\n",(long)length);
    }
}

static bool executable_image_range(const struct mach_header_64 *header,intptr_t slide,
                                   uintptr_t target,size_t bytes)
{
    if(!bytes || (uintptr_t)(header+1)>UINTPTR_MAX-header->sizeofcmds)return false;
    const struct load_command *lc=(const void *)(header+1);
    const char *end=(const char *)lc+header->sizeofcmds;
    for(uint32_t i=0;i<header->ncmds;i++) {
        if((const char *)lc+sizeof(*lc)>end || lc->cmdsize<sizeof(*lc) ||
           lc->cmdsize>(size_t)(end-(const char *)lc))return false;
        if(lc->cmd==LC_SEGMENT_64 && lc->cmdsize>=sizeof(struct segment_command_64)) {
            const struct segment_command_64 *segment=(const void *)lc;
            const vm_prot_t needed=VM_PROT_READ|VM_PROT_EXECUTE;
            uintptr_t start;
            if((segment->initprot&needed)==needed) {
                if(slide>=0) {
                    if(segment->vmaddr>UINTPTR_MAX-(uintptr_t)slide)return false;
                    start=(uintptr_t)segment->vmaddr+(uintptr_t)slide;
                } else {
                    uintptr_t amount=0-(uintptr_t)slide;
                    if(segment->vmaddr<amount)return false;
                    start=(uintptr_t)segment->vmaddr-amount;
                }
                if(segment->vmsize<=UINTPTR_MAX-start && target>=start &&
                   target-start<=segment->vmsize && bytes<=segment->vmsize-(target-start))return true;
            }
        }
        lc=(const void *)((const char *)lc+lc->cmdsize);
    }
    return false;
}

static bool install_compositor_code(const struct mach_header *header,intptr_t slide,uintptr_t offset,
    const uint32_t *expected,const uint32_t *replacement,size_t bytes,const char *label)
{
    if(offset>UINTPTR_MAX-(uintptr_t)header || !bytes || bytes>vm_page_size)return false;
    uintptr_t target=(uintptr_t)header+offset;
    if(!executable_image_range((const void *)header,slide,target,bytes)) {
        fprintf(stderr,"Pong UI18: %s outside executable image range; SKIP\n",label);return false;
    }
    if(memcmp((const void *)target,expected,bytes)) {
        fprintf(stderr,"Pong UI18: 22H374 %s entry differs; SKIP\n",label);return false;
    }
    const vm_address_t page=target&~((vm_address_t)vm_page_size-1);
    if(target-page>vm_page_size-bytes)return false;
    kern_return_t kr=vm_protect(mach_task_self(),page,vm_page_size,FALSE,
                               VM_PROT_READ|VM_PROT_WRITE|VM_PROT_COPY);
    if(kr!=KERN_SUCCESS) {
        fprintf(stderr,"Pong UI18: %s protection failed %d\n",label,kr);return false;
    }
    memcpy((void *)target,replacement,bytes);
    sys_icache_invalidate((void *)target,bytes);
    kr=vm_protect(mach_task_self(),page,vm_page_size,FALSE,VM_PROT_READ|VM_PROT_EXECUTE);
    if(kr!=KERN_SUCCESS) {
        memcpy((void *)target,expected,bytes);
        sys_icache_invalidate((void *)target,bytes);
        (void)vm_protect(mach_task_self(),page,vm_page_size,FALSE,VM_PROT_READ|VM_PROT_EXECUTE);
        fprintf(stderr,"Pong UI18: %s RX restore failed %d; original restored\n",label,kr);
        return false;
    }
    fprintf(stderr,"Pong UI18: 22H374 %s selected\n",label);return true;
}

/* 22H374 CoreBrightness calls slider conversion before allocating its own
 * uncalibrated fallback curve. g355 captures the same null-map fault as Pong
 * services84. Use ONLY this exact image's built-in software defaults while
 * its mapping is null; existing mappings call the original function.
 * These defaults are not measured L18 panel photometry. Adapted from
 * UniXNU-pong e0ee6df109b4b5dc706cac660d4f8210dc911dac, services85.
 * The service gate below uses verified zizhan hardware, not Pong identity. */
static float (*brightness18_slider_original)(void *,float);
static float brightness18_defaults[3];
static float brightness18_slider(void *display,float slider)
{
    uintptr_t curve=0;
    if(display)memcpy(&curve,(const char *)display+0x48,sizeof(curve));
    if(display && !curve) {
        if(!(slider>=0.0f))slider=0.0f;
        if(slider>1.0f)slider=1.0f;
        const float position=slider*2.0f;
        const unsigned lower=position>=1.0f?1:0;
        static unsigned reported;
        if(__atomic_fetch_add(&reported,1,__ATOMIC_RELAXED)==0)
            fprintf(stderr,"Pong brightness18: native software curve used before mapping initialization\n");
        return brightness18_defaults[lower]+(position-(float)lower)*
            (brightness18_defaults[lower+1]-brightness18_defaults[lower]);
    }
    return brightness18_slider_original(display,slider);
}
static void brightness18_image(const struct mach_header *header,intptr_t slide)
{
    if(brightness18_slider_original || strcmp(getprogname(),"backboardd") || header->magic!=MH_MAGIC_64)return;
    static const uint8_t uuid[16]={0x0a,0x02,0x14,0x08,0xa8,0xf4,0x37,0x2c,
                                 0xb5,0xd5,0x5f,0xdf,0xcc,0x83,0xc3,0x4a};
    const struct mach_header_64 *h=(const void *)header;
    const struct load_command *lc=(const void *)(h+1);
    const char *end=(const char *)lc+h->sizeofcmds;bool matched=false;
    for(uint32_t i=0;i<h->ncmds;i++) {
        if((const char *)lc+sizeof(*lc)>end || lc->cmdsize<sizeof(*lc) ||
           lc->cmdsize>(size_t)(end-(const char *)lc))return;
        if(lc->cmd==LC_UUID && lc->cmdsize==sizeof(struct uuid_command) &&
           !memcmp(((const struct uuid_command *)lc)->uuid,uuid,sizeof(uuid)))matched=true;
        lc=(const void *)((const char *)lc+lc->cmdsize);
    }
    if(!matched)return;
    // Require this board's actual DCS service, published only after hardware readback.
    CFMutableDictionaryRef (*matching)(const char *)=dlsym(RTLD_DEFAULT,"IOServiceMatching");
    uint32_t (*get)(uint32_t,CFDictionaryRef)=dlsym(RTLD_DEFAULT,"IOServiceGetMatchingService");
    int (*release)(uint32_t)=dlsym(RTLD_DEFAULT,"IOObjectRelease");
    if(!matching||!get||!release)return;
    CFMutableDictionaryRef dict=matching("IOService");
    const void *keys[]={CFSTR("PongPanel"),CFSTR("backlight-control")};
    const void *values[]={CFSTR("zizhan L18 primary / SM8475 DSI0"),kCFBooleanTrue};
    CFDictionaryRef properties=CFDictionaryCreate(NULL,keys,values,2,&kCFTypeDictionaryKeyCallBacks,&kCFTypeDictionaryValueCallBacks);
    if(!dict || !properties){if(dict)CFRelease(dict);if(properties)CFRelease(properties);return;}
    CFDictionarySetValue(dict,CFSTR("IOPropertyMatch"),properties);CFRelease(properties);
    uint32_t service=get(0,dict);if(!service)return;release(service);
    const uintptr_t offset=0x144f5c,entry=(uintptr_t)header+offset;
    const uintptr_t defaults=(uintptr_t)header+0x1bead4;
    static const uint32_t expected[]={0xd10103ff,0xa9037bfd,0x9100c3fd,0xf81f83a0};
    if(!executable_image_range(h,slide,entry,sizeof(expected)) ||
       !executable_image_range(h,slide,defaults,sizeof(brightness18_defaults)) ||
       memcmp((const void *)entry,expected,sizeof(expected)))return;
    memcpy(brightness18_defaults,(const void *)defaults,sizeof(brightness18_defaults));
    if(!(brightness18_defaults[0]>0.0f && brightness18_defaults[0]<brightness18_defaults[1] &&
         brightness18_defaults[1]<brightness18_defaults[2] && brightness18_defaults[2]<100000.0f))return;
    vm_address_t trampoline=0;
    if(vm_allocate(mach_task_self(),&trampoline,vm_page_size,VM_FLAGS_ANYWHERE)!=KERN_SUCCESS)return;
    uint32_t back[]={0x58000050,0xd61f0200,(uint32_t)(entry+16),(uint32_t)((entry+16)>>32)};
    memcpy((void *)trampoline,expected,sizeof(expected));memcpy((void *)(trampoline+16),back,sizeof(back));
    sys_icache_invalidate((void *)trampoline,32);
    if(vm_protect(mach_task_self(),trampoline,vm_page_size,FALSE,VM_PROT_READ|VM_PROT_EXECUTE)!=KERN_SUCCESS) {
        (void)vm_deallocate(mach_task_self(),trampoline,vm_page_size);return;
    }
    const uintptr_t replacement=(uintptr_t)brightness18_slider;
    const uint32_t jump[]={0x58000050,0xd61f0200,(uint32_t)replacement,(uint32_t)(replacement>>32)};
    brightness18_slider_original=(float(*)(void *,float))trampoline;
    if(!install_compositor_code(header,slide,offset,expected,jump,sizeof(expected),"CoreBrightness fallback mapping initialization")) {
        brightness18_slider_original=NULL;(void)vm_deallocate(mach_task_self(),trampoline,vm_page_size);
    }
}

/* 22H374 CoreBrightness CBSliderCommitTelemetry crash guard (zizhan-cb-cm-guard18.h).
 * Opt-out: zizhan_cb_telemetry_guard=0. */
static atomic_bool cb_telemetry_installed;
static _Atomic(ptrdiff_t) cb_telemetry_container_ivar_off = -1;
static _Atomic(IMP) cb_telemetry_add_original;
static _Atomic(IMP) cb_telemetry_fill_original;

static bool cb_telemetry_props_unsafe(id self)
{
    const ptrdiff_t ivar_off = atomic_load_explicit(&cb_telemetry_container_ivar_off, memory_order_acquire);
    if (!self || ivar_off < 0) {
        return false;
    }
    id container = nil;
    memcpy(&container, (const char *)self + ivar_off, sizeof(container));
    if (!container) {
        return false;
    }
    SEL copy_sel = sel_registerName("copyPropertyForKey:");
    if (!class_respondsToSelector(object_getClass(container), copy_sel)) {
        return false;
    }
    Class dict_cls = objc_lookUpClass("NSDictionary");
    SEL is_kind = sel_registerName("isKindOfClass:");
    SEL release_sel = sel_registerName("release");
    if (!dict_cls) {
        return false;
    }
    id brt = ((id(*)(id, SEL, id))objc_msgSend)(container, copy_sel, (id)CFSTR("DisplayBrightness"));
    const bool has_brt = (brt != nil);
    const bool brt_dict = has_brt &&
        ((BOOL(*)(id, SEL, Class))objc_msgSend)(brt, is_kind, dict_cls);
    if (brt) {
        ((void(*)(id, SEL))objc_msgSend)(brt, release_sel);
    }
    id rlux = ((id(*)(id, SEL, id))objc_msgSend)(container, copy_sel, (id)CFSTR("RLuxStats"));
    const bool has_rlux = (rlux != nil);
    const bool rlux_dict = has_rlux &&
        ((BOOL(*)(id, SEL, Class))objc_msgSend)(rlux, is_kind, dict_cls);
    if (rlux) {
        ((void(*)(id, SEL))objc_msgSend)(rlux, release_sel);
    }
    const bool skip = zizhan_cb_telemetry_should_skip(false, has_brt, brt_dict, has_rlux, rlux_dict);
    if (skip) {
        static unsigned reported;
        if (__atomic_fetch_add(&reported, 1u, __ATOMIC_RELAXED) < 4u) {
            fprintf(stderr,
                    "ZIZHAN_CB_TELEMETRY: skipped non-dict property (DisplayBrightness=%d/%d RLuxStats=%d/%d)\n",
                    has_brt ? 1 : 0, brt_dict ? 1 : 0, has_rlux ? 1 : 0, rlux_dict ? 1 : 0);
        }
    }
    return skip;
}

static void cb_telemetry_add_guarded(
    id self, SEL _cmd, int64_t ts, float slider, float apce, struct zizhan_cb_tracked_state state)
{
    if (cb_telemetry_props_unsafe(self)) {
        return;
    }
    IMP orig = atomic_load_explicit(&cb_telemetry_add_original, memory_order_acquire);
    if (orig) {
        ((void(*)(id, SEL, int64_t, float, float, struct zizhan_cb_tracked_state))orig)(
            self, _cmd, ts, slider, apce, state);
    }
}

static void cb_telemetry_fill_guarded(
    id self, SEL _cmd, void *entry, int64_t ts, float slider, float apce, struct zizhan_cb_tracked_state state)
{
    if (cb_telemetry_props_unsafe(self)) {
        return;
    }
    IMP orig = atomic_load_explicit(&cb_telemetry_fill_original, memory_order_acquire);
    if (orig) {
        ((void(*)(id, SEL, void *, int64_t, float, float, struct zizhan_cb_tracked_state))orig)(
            self, _cmd, entry, ts, slider, apce, state);
    }
}

static void cb_slider_telemetry_policy(void)
{
    if (atomic_load_explicit(&cb_telemetry_installed, memory_order_acquire)) {
        return;
    }
    if (strcmp(getprogname(), "backboardd") || boot_option("zizhan_cb_telemetry_guard=0")) {
        return;
    }
    Class cls = objc_lookUpClass("CBSliderCommitTelemetry");
    if (!cls) {
        return;
    }
    Ivar iv = class_getInstanceVariable(cls, "_displayContainer");
    Method add_m = class_getInstanceMethod(
        cls, sel_registerName("addOrUpdateEntryWithTimestamp:slider:apce:andTrackedState:"));
    Method fill_m = class_getInstanceMethod(
        cls, sel_registerName("fillEntry:withTimestamp:slider:apce:andTrackedState:"));
    if (!iv || (!add_m && !fill_m)) {
        return;
    }
    if (atomic_exchange_explicit(&cb_telemetry_installed, true, memory_order_acq_rel)) {
        return;
    }
    const ptrdiff_t ivar_off = ivar_getOffset(iv);
    atomic_store_explicit(&cb_telemetry_container_ivar_off, ivar_off, memory_order_release);
    if (add_m) {
        IMP prev = method_getImplementation(add_m);
        if (prev && prev != (IMP)cb_telemetry_add_guarded) {
            atomic_store_explicit(&cb_telemetry_add_original, prev, memory_order_release);
            (void)method_setImplementation(add_m, (IMP)cb_telemetry_add_guarded);
        }
    }
    if (fill_m) {
        IMP prev = method_getImplementation(fill_m);
        if (prev && prev != (IMP)cb_telemetry_fill_guarded) {
            atomic_store_explicit(&cb_telemetry_fill_original, prev, memory_order_release);
            (void)method_setImplementation(fill_m, (IMP)cb_telemetry_fill_guarded);
        }
    }
    fprintf(stderr, "ZIZHAN_CB_TELEMETRY: installed guard on CBSliderCommitTelemetry (ivar_off=%td add=%d fill=%d)\n",
            ivar_off, add_m ? 1 : 0, fill_m ? 1 : 0);
}

/* 22H374 CoreMotion & locationd CLOrientationNotifier::sendConfiguration() null-device guard
 * (zizhan-cb-cm-guard18.h). locationd statically links its own copy of CLOrientationNotifier,
 * so both CoreMotion.framework and /usr/libexec/locationd are patched independently.
 * Opt-out: zizhan_coremotion_guard=0. */
typedef void (*zizhan_cm_send_config_fn)(void *);
static _Atomic(zizhan_cm_send_config_fn) coremotion18_send_config_original;
static atomic_bool coremotion18_installed;
static _Atomic(zizhan_cm_send_config_fn) locationd18_send_config_original;
static atomic_bool locationd18_installed;

static void coremotion18_send_config_common(void *notifier, void (*orig)(void *), const char *tag)
{
    uintptr_t dev = 0;
    if (notifier) {
        memcpy(&dev, (const char *)notifier + ZIZHAN_CM_22H374_DEV_FIELD_OFF, sizeof(dev));
    }
    if (zizhan_coremotion_should_skip_send_config(false, (uintptr_t)notifier, dev)) {
        static unsigned skipped;
        if (__atomic_fetch_add(&skipped, 1u, __ATOMIC_RELAXED) < 12u) {
            fprintf(stderr,
                    "ZIZHAN_COREMOTION: skipped sendConfiguration with null orientation device (proc=%s src=%s)\n",
                    getprogname() ? getprogname() : "?", tag ? tag : "cm");
        }
        return;
    }
    if (orig) {
        orig(notifier);
    }
}

static void coremotion18_send_config(void *notifier)
{
    coremotion18_send_config_common(
        notifier, atomic_load_explicit(&coremotion18_send_config_original, memory_order_acquire), "CoreMotion");
}

static void locationd18_send_config(void *notifier)
{
    coremotion18_send_config_common(
        notifier, atomic_load_explicit(&locationd18_send_config_original, memory_order_acquire), "locationd");
}

static void coremotion18_patch_target(
    const struct mach_header *header, intptr_t slide,
    uintptr_t offset, uintptr_t deref_rel,
    const uint32_t expected[4],
    bool (*matcher)(const uint32_t *, const uint32_t *),
    atomic_bool *installed_flag,
    _Atomic(zizhan_cm_send_config_fn) *orig_slot,
    void (*replacement_fn)(void *),
    const char *label)
{
    const struct mach_header_64 *h = (const void *)header;
    const uintptr_t entry = (uintptr_t)header + offset;
    const uintptr_t deref_site = entry + deref_rel;
    if (!executable_image_range(h, slide, entry, sizeof(uint32_t) * 4u) ||
        !executable_image_range(h, slide, deref_site, sizeof(ZIZHAN_CM_22H374_DEREF_EXPECTED)) ||
        !matcher((const uint32_t *)entry, (const uint32_t *)deref_site)) {
        return;
    }
    if (atomic_exchange_explicit(installed_flag, true, memory_order_acq_rel)) {
        return;
    }
    vm_address_t trampoline = 0;
    if (vm_allocate(mach_task_self(), &trampoline, vm_page_size, VM_FLAGS_ANYWHERE) != KERN_SUCCESS) {
        atomic_store_explicit(installed_flag, false, memory_order_release);
        return;
    }
    uint32_t back[] = {0x58000050, 0xd61f0200, (uint32_t)(entry + 16), (uint32_t)((entry + 16) >> 32)};
    memcpy((void *)trampoline, expected, sizeof(uint32_t) * 4u);
    memcpy((void *)(trampoline + 16), back, sizeof(back));
    sys_icache_invalidate((void *)trampoline, 32);
    if (vm_protect(mach_task_self(), trampoline, vm_page_size, FALSE, VM_PROT_READ | VM_PROT_EXECUTE) != KERN_SUCCESS) {
        (void)vm_deallocate(mach_task_self(), trampoline, vm_page_size);
        atomic_store_explicit(installed_flag, false, memory_order_release);
        return;
    }
    const uintptr_t replacement = (uintptr_t)replacement_fn;
    const uint32_t jump[] = {0x58000050, 0xd61f0200, (uint32_t)replacement, (uint32_t)(replacement >> 32)};
    atomic_store_explicit(orig_slot, (zizhan_cm_send_config_fn)trampoline, memory_order_release);
    if (!install_compositor_code(header, slide, offset, expected,
                                 jump, sizeof(uint32_t) * 4u, label)) {
        atomic_store_explicit(orig_slot, NULL, memory_order_release);
        (void)vm_deallocate(mach_task_self(), trampoline, vm_page_size);
        atomic_store_explicit(installed_flag, false, memory_order_release);
    }
}

static void coremotion18_image(const struct mach_header *header, intptr_t slide)
{
    if (header->magic != MH_MAGIC_64 || boot_option("zizhan_coremotion_guard=0")) {
        return;
    }
    const bool cm_done = atomic_load_explicit(&coremotion18_installed, memory_order_acquire);
    const bool loc_done = atomic_load_explicit(&locationd18_installed, memory_order_acquire);
    if (cm_done && loc_done) {
        return;
    }
    const struct mach_header_64 *h = (const void *)header;
    const struct load_command *lc = (const void *)(h + 1);
    const char *end = (const char *)lc + h->sizeofcmds;
    bool matched_cm = false;
    bool matched_loc = false;
    for (uint32_t i = 0; i < h->ncmds; i++) {
        if ((const char *)lc + sizeof(*lc) > end || lc->cmdsize < sizeof(*lc) ||
            lc->cmdsize > (size_t)(end - (const char *)lc)) {
            return;
        }
        if (lc->cmd == LC_UUID && lc->cmdsize == sizeof(struct uuid_command)) {
            const uint8_t *u = ((const struct uuid_command *)lc)->uuid;
            if (!cm_done && !memcmp(u, ZIZHAN_CM_22H374_UUID, sizeof(ZIZHAN_CM_22H374_UUID))) {
                matched_cm = true;
            }
            if (!loc_done && !memcmp(u, ZIZHAN_LOC_22H374_UUID, sizeof(ZIZHAN_LOC_22H374_UUID))) {
                matched_loc = true;
            }
        }
        lc = (const void *)((const char *)lc + lc->cmdsize);
    }
    if (matched_cm) {
        coremotion18_patch_target(header, slide,
            (uintptr_t)ZIZHAN_CM_22H374_SEND_CONFIG_OFF,
            (uintptr_t)ZIZHAN_CM_22H374_DEREF_REL_OFF,
            ZIZHAN_CM_22H374_SEND_CONFIG_EXPECTED,
            zizhan_coremotion_code_matches,
            &coremotion18_installed,
            &coremotion18_send_config_original,
            coremotion18_send_config,
            "CoreMotion sendConfiguration null-device guard");
    }
    if (matched_loc) {
        coremotion18_patch_target(header, slide,
            (uintptr_t)ZIZHAN_LOC_22H374_SEND_CONFIG_OFF,
            (uintptr_t)ZIZHAN_LOC_22H374_DEREF_REL_OFF,
            ZIZHAN_LOC_22H374_SEND_CONFIG_EXPECTED,
            zizhan_locationd_code_matches,
            &locationd18_installed,
            &locationd18_send_config_original,
            locationd18_send_config,
            "locationd sendConfiguration null-device guard");
    }
}

/* CAMetalLayer & Metal descriptor extended-range pixelFormat clamp for AegirPoster on SDR iPad7,12
 * (zizhan-cb-cm-guard18.h). Clamps CAMetalLayer (including RGBA16Float) and Metal pipeline/texture
 * descriptors (BGRA10_XR/BGR10_XR *_sRGB -> BGRA8Unorm[_sRGB]) so NUNICalliopeResourceManager builds
 * valid Vulkan-backed render pipelines instead of failing with pipelineState == nil.
 * Opt-out: zizhan_cametal_xr_guard=0. */
static atomic_bool cametal_xr_layer_installed;
static atomic_bool cametal_xr_rp_installed;
static atomic_bool cametal_xr_tex_installed;
static atomic_bool cametal_xr_tile_installed;
static _Atomic(IMP) cametal_xr_set_pf_original;
static _Atomic(IMP) cametal_xr_rp_set_pf_original;
static _Atomic(IMP) cametal_xr_tex_set_pf_original;
static _Atomic(IMP) cametal_xr_tile_set_pf_original;

static void cametal_xr_log_clamp(const char *kind, uint64_t pf, uint64_t mapped)
{
    static unsigned clamped;
    if (__atomic_fetch_add(&clamped, 1u, __ATOMIC_RELAXED) < 8u) {
        fprintf(stderr, "ZIZHAN_CAMETAL_XR: clamped %s pixelFormat %llu -> %llu (proc=%s)\n",
                kind, (unsigned long long)pf, (unsigned long long)mapped,
                getprogname() ? getprogname() : "?");
    }
}

static void cametal_xr_set_pixel_format(id self, SEL _cmd, uint64_t pf)
{
    const uint64_t mapped = zizhan_cametal_xr_fallback_format(false, pf);
    if (mapped != pf) {
        cametal_xr_log_clamp("layer", pf, mapped);
    }
    IMP orig = atomic_load_explicit(&cametal_xr_set_pf_original, memory_order_acquire);
    if (orig) {
        ((void(*)(id, SEL, uint64_t))orig)(self, _cmd, mapped);
    }
}

static void cametal_xr_rp_set_pixel_format(id self, SEL _cmd, uint64_t pf)
{
    const uint64_t mapped = zizhan_mtl_xr_fallback_format(false, pf);
    if (mapped != pf) {
        cametal_xr_log_clamp("rp", pf, mapped);
    }
    IMP orig = atomic_load_explicit(&cametal_xr_rp_set_pf_original, memory_order_acquire);
    if (orig) {
        ((void(*)(id, SEL, uint64_t))orig)(self, _cmd, mapped);
    }
}

static void cametal_xr_tex_set_pixel_format(id self, SEL _cmd, uint64_t pf)
{
    const uint64_t mapped = zizhan_mtl_xr_fallback_format(false, pf);
    if (mapped != pf) {
        cametal_xr_log_clamp("tex", pf, mapped);
    }
    IMP orig = atomic_load_explicit(&cametal_xr_tex_set_pf_original, memory_order_acquire);
    if (orig) {
        ((void(*)(id, SEL, uint64_t))orig)(self, _cmd, mapped);
    }
}

static void cametal_xr_tile_set_pixel_format(id self, SEL _cmd, uint64_t pf)
{
    const uint64_t mapped = zizhan_mtl_xr_fallback_format(false, pf);
    if (mapped != pf) {
        cametal_xr_log_clamp("tile", pf, mapped);
    }
    IMP orig = atomic_load_explicit(&cametal_xr_tile_set_pf_original, memory_order_acquire);
    if (orig) {
        ((void(*)(id, SEL, uint64_t))orig)(self, _cmd, mapped);
    }
}

static void cametal_xr_swizzle_one(const char *cls_name, SEL sel, IMP repl,
                                   atomic_bool *flag, _Atomic(IMP) *orig_out)
{
    if (atomic_load_explicit(flag, memory_order_acquire)) {
        return;
    }
    Class cls = objc_lookUpClass(cls_name);
    if (!cls) {
        return;
    }
    Method m = class_getInstanceMethod(cls, sel);
    if (!m) {
        return;
    }
    if (atomic_exchange_explicit(flag, true, memory_order_acq_rel)) {
        return;
    }
    IMP prev = method_getImplementation(m);
    if (prev && prev != repl) {
        atomic_store_explicit(orig_out, prev, memory_order_release);
        (void)method_setImplementation(m, repl);
    }
}

static void cametal_xr_policy(void)
{
    if (boot_option("zizhan_cametal_xr_guard=0")) {
        return;
    }
    SEL sel = sel_registerName("setPixelFormat:");
    cametal_xr_swizzle_one("CAMetalLayer", sel, (IMP)cametal_xr_set_pixel_format,
                           &cametal_xr_layer_installed, &cametal_xr_set_pf_original);
    cametal_xr_swizzle_one("MTLRenderPipelineColorAttachmentDescriptorInternal", sel,
                           (IMP)cametal_xr_rp_set_pixel_format,
                           &cametal_xr_rp_installed, &cametal_xr_rp_set_pf_original);
    cametal_xr_swizzle_one("MTLTextureDescriptorInternal", sel,
                           (IMP)cametal_xr_tex_set_pixel_format,
                           &cametal_xr_tex_installed, &cametal_xr_tex_set_pf_original);
    cametal_xr_swizzle_one("MTLTileRenderPipelineColorAttachmentDescriptorInternal", sel,
                           (IMP)cametal_xr_tile_set_pixel_format,
                           &cametal_xr_tile_installed, &cametal_xr_tile_set_pf_original);
}

static void cametal_xr_image(const struct mach_header *header, intptr_t slide)
{
    (void)header;
    (void)slide;
    cametal_xr_policy();
}

/* This build's generated deviceSupportsDynamicIsland getter calls
 * MGGetBoolAnswer with this exact key. Keep every other answer native: in
 * particular this does not advertise Face ID, telephony or camera hardware.
 * Identity/artwork/home gestures are provided by the ADT, not by this hook.
 */
/* zizhan (docs/progress/2026-11-01-120hz-and-cadence.md section 12): MobileGestalt answers DeviceSupportsASTC (hashed
 * ji56BO1mUeT7Qg9RO7Er9w) false for this identity, so QuartzCore's CADeviceSupportsASTC is false: CompressedImage refuses ASTC
 * texture data and every CA::Render::Texture is flagged for CPU decoding, and SpringBoard decoded ASTC icons and snapshots on its
 * main thread through ImageIO's ATXReadPlugin during app-open zooms. The GPU (Adreno 730, Turnip) samples ASTC LDR natively and
 * metal2vulkan maps the ASTC pixel formats. BUT with the answer true in SpringBoard and backboardd every app drew black (user v4,
 * screenshots g193/g194: Weather's sky with the native answer, black with it true), so it is opt-in: boot-arg pong_astc=1 answers
 * true in the UI processes and the render server, pong_astc=2 in SpringBoard/Preferences only (experiment); default native. */
/* 1 = iPhone17,1, 2 = iPad7,12 (set by phone_gestalt_image). UX-06 (ux-s2, 2026-11-23): the hook used to install for
 * iPhone17,1 only, so after the iPad7,12 identity became the default pong_astc=1 silently did nothing and SpringBoard was back to
 * decoding ASTC icons and snapshots on its main thread during every app-open zoom (~140 ms CPU-bound, 200 ms without a frame).
 * On the iPad identity only the ASTC and battery answers apply; the Dynamic Island one stays iPhone-only. */
static int gestalt_identity;
static bool phone_gestalt_bool(CFStringRef key)
{
    if(phone_ui_process && gestalt_identity==1 && key && (CFEqual(key,CFSTR("YlEtTtHlNesRBMal1CqRaA")) ||
               CFEqual(key,CFSTR("DeviceSupportsDynamicIsland"))))return true;
    /* Battery authentication (hashed D6/BMDrlb8V3WSiqL8gL+w; BatteryUsageUI +[BatteryUIResourceClass genuineBatteryStatus] asks it
     * first): this cell has no Apple authentication chip, so no AppleAuthCPRelay ever answers isTrustedForUI and Settings > Battery
     * Health spun forever (11-01 g229, status -1). false = authentication not applicable (status 0), the truth for this battery. */
    if(phone_ui_process && key && CFEqual(key,CFSTR("D6/BMDrlb8V3WSiqL8gL+w")))return false;
    if(key && (CFEqual(key,CFSTR("ji56BO1mUeT7Qg9RO7Er9w")) || CFEqual(key,CFSTR("DeviceSupportsASTC"))) &&
       (boot_option("pong_astc=1") || (phone_ui_process && boot_option("pong_astc=2"))))return true;
    /* OBS-08: Expose camera MobileGestalt capabilities to SpringBoard/lsd/Preferences when zizhan
     * cameras are enabled so stock /Applications/Camera.app (SBAppTags: still-camera) is visible
     * on the Home Screen and App Library. Opt-out: zizhan_gestalt_camera=0 or zizhan_cam_stream=0. */
    if(key && !boot_option("zizhan_gestalt_camera=0") && !boot_option("zizhan_cam_stream=0") &&
       (!boot_option("zizhan_daily=0") || boot_option("zizhan_gestalt_camera=1") || boot_option("zizhan_cam_stream=1"))) {
        char kbuf[64];
        if(CFStringGetCString(key,kbuf,(CFIndex)sizeof(kbuf),kCFStringEncodingUTF8) &&
           zizhan_gestalt_is_camera_cap_key(kbuf)) {
            static unsigned cam_cap_logged;
            if(__atomic_fetch_add(&cam_cap_logged,1u,__ATOMIC_RELAXED)<4u) {
                fprintf(stderr,"Pong UI18: MobileGestalt camera capability %s -> true\n",kbuf);
            }
            return true;
        }
    }
    return phone_gestalt_bool_original(key);
}
/* OBS-08: SBApplicationRestrictionController checks SBAppTags (still-camera /
 * front-facing-camera) via MGCopyMultipleAnswers -> internal sub_19ceec2ac
 * (offset 0x12ac in 22H374 libMobileGestalt.dylib), bypassing MGGetBoolAnswer.
 * Hooking sub_19ceec2ac covers MGCopyMultipleAnswers, MGCopyAnswer,
 * MGCopyAnswerWithError, and MGGetBoolAnswer through one single bottleneck. */
static CFTypeRef phone_gestalt_copy(CFStringRef key,uint32_t *out_type)
{
    if(key && !boot_option("zizhan_gestalt_camera=0") && !boot_option("zizhan_cam_stream=0") &&
       (!boot_option("zizhan_daily=0") || boot_option("zizhan_gestalt_camera=1") || boot_option("zizhan_cam_stream=1"))) {
        char kbuf[64];
        if(CFStringGetCString(key,kbuf,(CFIndex)sizeof(kbuf),kCFStringEncodingUTF8) &&
           zizhan_gestalt_is_camera_cap_key(kbuf)) {
            if(out_type) {
                *out_type=0xb; /* kMGTypeBoolean */
            }
            static unsigned cam_copy_logged;
            if(__atomic_fetch_add(&cam_copy_logged,1u,__ATOMIC_RELAXED)<6u) {
                fprintf(stderr,"Pong UI18: MobileGestalt copy camera capability %s -> true\n",kbuf);
            }
            return kCFBooleanTrue;
        }
    }
    return phone_gestalt_copy_original(key,out_type);
}
static void phone_gestalt_image(const struct mach_header *header,intptr_t slide)
{
    if(!gestalt_process || (phone_gestalt_bool_original && phone_gestalt_copy_original) ||
       header->magic!=MH_MAGIC_64) {
        return;
    }
    static const uint8_t uuid[16]={0xbe,0xed,0x77,0xde,0x98,0x7a,0x34,0x7e,
                                 0xad,0xa9,0x88,0x63,0x4a,0x6b,0xe5,0x6a};
    const struct mach_header_64 *h=(const void *)header;
    const struct load_command *lc=(const void *)(h+1);
    const char *end=(const char *)lc+h->sizeofcmds;bool matched=false;
    for(uint32_t i=0;i<h->ncmds;i++) {
        if((const char *)lc+sizeof(*lc)>end || lc->cmdsize<sizeof(*lc) ||
           lc->cmdsize>(size_t)(end-(const char *)lc))return;
        if(lc->cmd==LC_UUID && lc->cmdsize==sizeof(struct uuid_command) &&
           !memcmp(((const struct uuid_command *)lc)->uuid,uuid,16))matched=true;
        lc=(const void *)((const char *)lc+lc->cmdsize);
    }
    if(!matched)return;
    char product[64]={0};size_t size=sizeof(product)-1;
    if(sysctlbyname("hw.product",product,&size,NULL,0)) {
        return;
    }
    gestalt_identity=!strcmp(product,"iPhone17,1")?1:(!strcmp(product,"iPad7,12")?2:0);
    if(!gestalt_identity)return;
    if(!phone_gestalt_bool_original) {
        const uintptr_t offset=0xf00,entry=(uintptr_t)header+offset;
        // Four position-independent prologue instructions from MGGetBoolAnswer.
        static const uint32_t expected[]={0xd100c3ff,0xa9014ff4,0xa9027bfd,0x910083fd};
        if(executable_image_range((const void *)header,slide,entry,sizeof(expected)) &&
           !memcmp((const void *)entry,expected,sizeof(expected))) {
            vm_address_t trampoline=0;
            if(vm_allocate(mach_task_self(),&trampoline,vm_page_size,VM_FLAGS_ANYWHERE)==KERN_SUCCESS) {
                uint32_t back[]={0x58000050,0xd61f0200,(uint32_t)(entry+16),(uint32_t)((entry+16)>>32)};
                memcpy((void *)trampoline,expected,16);memcpy((void *)(trampoline+16),back,16);
                sys_icache_invalidate((void *)trampoline,32);
                if(vm_protect(mach_task_self(),trampoline,vm_page_size,FALSE,VM_PROT_READ|VM_PROT_EXECUTE)==KERN_SUCCESS) {
                    const uintptr_t replacement=(uintptr_t)phone_gestalt_bool;
                    uint32_t jump[]={0x58000050,0xd61f0200,(uint32_t)replacement,(uint32_t)(replacement>>32)};
                    phone_gestalt_bool_original=(bool(*)(CFStringRef))trampoline;
                    if(!install_compositor_code(header,slide,offset,expected,jump,sizeof(expected),"MobileGestalt Dynamic Island")) {
                        phone_gestalt_bool_original=NULL;(void)vm_deallocate(mach_task_self(),trampoline,vm_page_size);
                    }
                } else {
                    (void)vm_deallocate(mach_task_self(),trampoline,vm_page_size);
                }
            }
        }
    }
    if(!phone_gestalt_copy_original) {
        const uintptr_t offset=0x12ac,entry=(uintptr_t)header+offset;
        // Four position-independent prologue instructions from internal _MGCopyAnswer helper (sub_19ceec2ac).
        static const uint32_t expected[]={0xd101c3ff,0xa9035ff8,0xa90457f6,0xa9054ff4};
        if(executable_image_range((const void *)header,slide,entry,sizeof(expected)) &&
           !memcmp((const void *)entry,expected,sizeof(expected))) {
            vm_address_t trampoline=0;
            if(vm_allocate(mach_task_self(),&trampoline,vm_page_size,VM_FLAGS_ANYWHERE)==KERN_SUCCESS) {
                uint32_t back[]={0x58000050,0xd61f0200,(uint32_t)(entry+16),(uint32_t)((entry+16)>>32)};
                memcpy((void *)trampoline,expected,16);memcpy((void *)(trampoline+16),back,16);
                sys_icache_invalidate((void *)trampoline,32);
                if(vm_protect(mach_task_self(),trampoline,vm_page_size,FALSE,VM_PROT_READ|VM_PROT_EXECUTE)==KERN_SUCCESS) {
                    const uintptr_t replacement=(uintptr_t)phone_gestalt_copy;
                    uint32_t jump[]={0x58000050,0xd61f0200,(uint32_t)replacement,(uint32_t)(replacement>>32)};
                    phone_gestalt_copy_original=(CFTypeRef(*)(CFStringRef,uint32_t *))trampoline;
                    if(!install_compositor_code(header,slide,offset,expected,jump,sizeof(expected),"MobileGestalt Copy Camera")) {
                        phone_gestalt_copy_original=NULL;(void)vm_deallocate(mach_task_self(),trampoline,vm_page_size);
                    }
                } else {
                    (void)vm_deallocate(mach_task_self(),trampoline,vm_page_size);
                }
            }
        }
    }
}

/* 22H374 _prepareVisualProviderIfNeeded directly calls this C selector,
 * bypassing the iOS class factory used by 20G81. Adapt that selection point
 * before UIKit computes provider flags/scale, preserving the native result
 * for supported layouts and every screen other than Pong's real panel. */
static Class phone_selected_class(id screen,id info)
{
    if(zizhan_pad_provider&&zizhan_statusbar_screen(screen)) {
        static unsigned reported;if(__atomic_fetch_add(&reported,1,__ATOMIC_RELAXED)<3)
            fprintf(stderr,"Zizhan statusbar18: UIKit native Pad selected scale=2 default_screen=%u\n",screen?0u:1u);
        return zizhan_pad_provider;
    }
    Class selected=phone_selector_original(screen,info);
    Class fallback=objc_lookUpClass("_UIStatusBarVisualProvider_Fallback");
    static unsigned decisions;
    if(__atomic_fetch_add(&decisions,1,__ATOMIC_RELAXED)<2)
        fprintf(stderr,"Pong UI18: native provider decision=%s screen=%s\n",
            selected?class_getName(selected):"nil",screen?object_getClassName(screen):"default");
    if((selected && selected!=fallback) || !statusbar_provider)return selected;
    /* UIKit also asks for its default display with nil while UIScreen is
     * being initialized. Calling mainScreen here would recurse into that
     * initialization; use the same Pong-only default as the class factory. */
    if(screen) {
        CGRect bounds=((CGRect(*)(id,SEL))objc_msgSend)(screen,sel_registerName("nativeBounds"));
        double scale=((double(*)(id,SEL))objc_msgSend)(screen,sel_registerName("nativeScale"));
        if(!((bounds.size.width==1080 && bounds.size.height==2412) ||
             (bounds.size.width==2412 && bounds.size.height==1080)) || scale!=3.0)return selected;
    }
    static unsigned reported;
    if(__atomic_fetch_add(&reported,1,__ATOMIC_RELAXED)<3)
        fprintf(stderr,"Pong UI18: Darwin24 selector chose native 1080 phone provider\n");
    return statusbar_provider;
}
static void phone_prepare_provider(id self,SEL selector)
{
    /* A class assigned before the selector was adapted skips the selector
     * entirely in Darwin24. Re-run native discovery only for an unbuilt
     * diagnostic provider; do not replace a live provider or pre-set its
     * scale/overflow flags. Both accessors and the ivar are from this OS's
     * runtime metadata, not a 20G81 offset. */
    Class assigned=((Class(*)(id,SEL))objc_msgSend)(self,sel_registerName("_visualProviderClass"));
    Class fallback=objc_lookUpClass("_UIStatusBarVisualProvider_Fallback");
    id current=object_getIvar(self,phone_provider_ivar);
    if(current && (object_getClass(current)==fallback || (object_getClass(current)==statusbar_provider && zizhan_pad_provider && zizhan_statusbar_screen(nil)))) {
        // Native callers inside UIKit can invoke this entry directly. Tear
        // down an already built diagnostic region before native discovery
        // recomputes scale/overflow flags and constructs the phone provider.
        ((void(*)(id,SEL))objc_msgSend)(self,sel_registerName("resetVisualProvider"));
        object_setIvarWithStrongDefault(self,phone_provider_ivar,nil);
        ((void(*)(id,SEL,Class))objc_msgSend)(self,sel_registerName("_setVisualProviderClass:"),Nil);
    }
    if(assigned==fallback && !object_getIvar(self,phone_provider_ivar)) {
        ((void(*)(id,SEL,Class))objc_msgSend)(self,sel_registerName("_setVisualProviderClass:"),Nil);
    }
    ((void(*)(id,SEL))phone_prepare_original)(self,selector);
}
static void phone_repair_actual_bar(void *context)
{
    id bar=(id)context;
    Class cls=objc_lookUpClass("_UIStatusBar");
    if(phone_prepare_original && phone_provider_ivar && cls &&
       ((BOOL(*)(id,SEL,Class))objc_msgSend)(bar,sel_registerName("isKindOfClass:"),cls)) {
        id current=object_getIvar(bar,phone_provider_ivar);
        if(current && (object_getClass(current)==objc_lookUpClass("_UIStatusBarVisualProvider_Fallback") || (object_getClass(current)==statusbar_provider && zizhan_pad_provider && zizhan_statusbar_screen(nil)))) {
            phone_prepare_provider(bar,sel_registerName("_prepareVisualProviderIfNeeded"));
            ((void(*)(id,SEL))objc_msgSend)(bar,sel_registerName("setNeedsLayout"));
            current=object_getIvar(bar,phone_provider_ivar);
            fprintf(stderr,"Pong UI18: actual status bar rebuilt provider=%s\n",current?object_getClassName(current):"nil");
        }
    }
    ((void(*)(id,SEL))objc_msgSend)(bar,sel_registerName("release"));
}
static void phone_layout_provider(id self,SEL selector)
{
    // A status-bar server window need not belong to UIApplication.windows.
    // Rebuild an early fallback at its first layout, on the actual view,
    // using native teardown and preparation rather than changing its class.
    id current=object_getIvar(self,phone_provider_ivar);
    Class fallback=objc_lookUpClass("_UIStatusBarVisualProvider_Fallback");
    if(current && (object_getClass(current)==fallback || (object_getClass(current)==statusbar_provider && zizhan_pad_provider && zizhan_statusbar_screen(nil)))) {
        SEL reset=sel_registerName("resetVisualProvider");
        ((void(*)(id,SEL))objc_msgSend)(self,reset);
        object_setIvarWithStrongDefault(self,phone_provider_ivar,nil);
        ((void(*)(id,SEL,Class))objc_msgSend)(self,sel_registerName("_setVisualProviderClass:"),Nil);
        ((void(*)(id,SEL))phone_prepare_original)(self,sel_registerName("_prepareVisualProviderIfNeeded"));
        current=object_getIvar(self,phone_provider_ivar);
        fprintf(stderr,"Pong UI18: status layout rebuilt provider=%s\n",current?object_getClassName(current):"nil");
    }
    ((void(*)(id,SEL))phone_layout_original)(self,selector);
}
static void phone_prepare_policy(const struct mach_header *header,intptr_t slide)
{
    if(phone_prepare_original || !phone_selector_installed)return;
    Class cls=objc_lookUpClass("_UIStatusBar");
    Method prepare=cls?class_getInstanceMethod(cls,sel_registerName("_prepareVisualProviderIfNeeded")):NULL;
    Method get=cls?class_getInstanceMethod(cls,sel_registerName("_visualProviderClass")):NULL;
    Method set=cls?class_getInstanceMethod(cls,sel_registerName("_setVisualProviderClass:")):NULL;
    Ivar ivar=cls?class_getInstanceVariable(cls,"_visualProvider"):NULL;
    const char *type=ivar?ivar_getTypeEncoding(ivar):NULL;
    if(!method_abi(prepare,"v",0,"") || !method_abi(get,"#",0,"") ||
       !method_abi(set,"v",1,"#") || !type || type[0]!='@')return;
    // In 22H374 UIKit's own status paths also call the native IMP directly;
    // a method-table replacement alone leaves those cached callers intact.
    // This exact four-instruction prologue contains no PC-relative operand.
    const uintptr_t offset=0x1860f2fa0ULL-0x184f96000ULL;
    const uintptr_t entry=(uintptr_t)header+offset;
    static const uint32_t expected[]={0xd102c3ff,0x6d0623e9,0xa9075ff8,0xa90857f6};
    if(!executable_image_range((const void *)header,slide,entry,sizeof(expected)) ||
       memcmp((const void *)entry,expected,sizeof(expected)))return;
    vm_address_t trampoline=0;
    if(vm_allocate(mach_task_self(),&trampoline,vm_page_size,VM_FLAGS_ANYWHERE)!=KERN_SUCCESS)return;
    uint32_t back[]={0x58000050,0xd61f0200,(uint32_t)(entry+16),(uint32_t)((entry+16)>>32)};
    memcpy((void *)trampoline,expected,16);memcpy((void *)(trampoline+16),back,16);
    sys_icache_invalidate((void *)trampoline,32);
    if(vm_protect(mach_task_self(),trampoline,vm_page_size,FALSE,VM_PROT_READ|VM_PROT_EXECUTE)!=KERN_SUCCESS) {
        (void)vm_deallocate(mach_task_self(),trampoline,vm_page_size);return;
    }
    const uintptr_t replacement=(uintptr_t)phone_prepare_provider;
    uint32_t jump[]={0x58000050,0xd61f0200,(uint32_t)replacement,(uint32_t)(replacement>>32)};
    phone_provider_ivar=ivar;
    phone_prepare_original=(IMP)trampoline;
    if(!install_compositor_code(header,slide,offset,expected,jump,sizeof(expected),"phone provider prepare entry")) {
        phone_prepare_original=NULL;(void)vm_deallocate(mach_task_self(),trampoline,vm_page_size);return;
    }
    method_setImplementation(prepare,(IMP)phone_prepare_provider);
    SEL layout=sel_registerName("layoutSubviews"),reset=sel_registerName("resetVisualProvider");
    Method lm=class_getInstanceMethod(cls,layout),rm=class_getInstanceMethod(cls,reset);
    if(method_abi(lm,"v",0,"") && method_abi(rm,"v",0,"")) {
        phone_layout_original=method_getImplementation(lm);
        if(!class_addMethod(cls,layout,(IMP)phone_layout_provider,method_getTypeEncoding(lm)))
            method_setImplementation(lm,(IMP)phone_layout_provider);
    }
}

/* A status view may be built by UIKit/SpringBoard +load before the injected
 * runtime's constructor. Factory hooks cannot change that existing object.
 * On the main queue, rebuild only a real fallback provider using 22H374's
 * native region teardown, strong ivar ownership and initialization path.
 * Native scale/reference/overflow flags are computed by UIKit again.
 */
static void phone_repair_view(id view,unsigned depth,unsigned *remaining)
{
    if(!view || !depth || !*remaining)return;
    --*remaining;
    stui_repair_bar(view);
    Class bar=objc_lookUpClass("_UIStatusBar");
    if(bar && ((BOOL(*)(id,SEL,Class))objc_msgSend)(view,sel_registerName("isKindOfClass:"),bar) &&
       phone_prepare_original && phone_provider_ivar) {
        id current=object_getIvar(view,phone_provider_ivar);
        Class fallback=objc_lookUpClass("_UIStatusBarVisualProvider_Fallback");
        if(current && (object_getClass(current)==fallback || (object_getClass(current)==statusbar_provider && zizhan_pad_provider && zizhan_statusbar_screen(nil)))) {
            SEL reset=sel_registerName("resetVisualProvider"),prepare=sel_registerName("_prepareVisualProviderIfNeeded");
            Method teardown=class_getInstanceMethod(bar,reset);
            if(method_abi(teardown,"v",0,"")) {
                ((void(*)(id,SEL))objc_msgSend)(view,reset);
                object_setIvarWithStrongDefault(view,phone_provider_ivar,nil);
                ((void(*)(id,SEL,Class))objc_msgSend)(view,sel_registerName("_setVisualProviderClass:"),Nil);
                ((void(*)(id,SEL))phone_prepare_original)(view,prepare);
                ((void(*)(id,SEL))objc_msgSend)(view,sel_registerName("setNeedsLayout"));
                id installed=object_getIvar(view,phone_provider_ivar);
                fprintf(stderr,"Pong UI18: existing status provider rebuilt %s -> %s\n",
                    class_getName(fallback),installed?object_getClassName(installed):"nil");
            }
        }
    }
    id children=((id(*)(id,SEL))objc_msgSend)(view,sel_registerName("subviews"));
    if(!children)return;
    CFIndex count=CFArrayGetCount((CFArrayRef)children);
    for(CFIndex i=0;i<count && *remaining;i++)
        phone_repair_view((id)CFArrayGetValueAtIndex((CFArrayRef)children,i),depth-1,remaining);
}
static void phone_repair_existing(void *unused)
{
    (void)unused;
    if(!phone_ui_process || !phone_selector_installed)return;
    Class cls=objc_lookUpClass("UIApplication");
    id app=cls?((id(*)(id,SEL))objc_msgSend)((id)cls,sel_registerName("sharedApplication")):nil;
    id windows=app?((id(*)(id,SEL))objc_msgSend)(app,sel_registerName("windows")):nil;
    if(!windows)return;
    unsigned remaining=2048;CFIndex count=CFArrayGetCount((CFArrayRef)windows);
    for(CFIndex i=0;i<count && remaining;i++)
        phone_repair_view((id)CFArrayGetValueAtIndex((CFArrayRef)windows,i),16,&remaining);
    if(boot_option("zizhan_statusbar_diag=1")) {
        unsigned budget=256;
        for(CFIndex i=0;i<count&&budget;++i)zizhan_statusbar_geometry((id)CFArrayGetValueAtIndex((CFArrayRef)windows,i),16,&budget);
    }
}
static void phone_selector_image(const struct mach_header *header,intptr_t slide)
{
    static const struct mach_header *uikit;
    static intptr_t uikit_slide;
    static bool attempted;
    if(!phone_ui_process || phone_selector_installed || attempted || header->magic!=MH_MAGIC_64)return;
    static const uint8_t uuid[16]={0x15,0x0b,0x91,0xd9,0xf3,0x7e,0x35,0x9f,
                                 0xad,0x9d,0x95,0x26,0xa4,0x3b,0x81,0xaa};
    const struct mach_header_64 *h=(const void *)header;
    const struct load_command *lc=(const void *)(h+1);
    const char *end=(const char *)lc+h->sizeofcmds;
    for(uint32_t i=0;i<h->ncmds;i++) {
        if((const char *)lc+sizeof(*lc)>end || lc->cmdsize<sizeof(*lc) ||
           lc->cmdsize>(size_t)(end-(const char *)lc))return;
        if(lc->cmd==LC_UUID && lc->cmdsize==sizeof(struct uuid_command) &&
           !memcmp(((const struct uuid_command *)lc)->uuid,uuid,16)){uikit=header;uikit_slide=slide;}
        lc=(const void *)((const char *)lc+lc->cmdsize);
    }
    if(!uikit || !statusbar_provider)return;
    attempted=true;
    const uintptr_t offset=0x1860cbb90ULL-0x184f96000ULL;
    const uintptr_t entry=(uintptr_t)uikit+offset;
    // These four instructions only adjust SP/save registers; no PC-relative
    // operand is relocated. The rest of the original selector runs unchanged.
    static const uint32_t expected[]={0xd10443ff,0x6d0a23e9,0xa90b6ffc,0xa90c67fa};
    if(!executable_image_range((const void *)uikit,uikit_slide,entry,sizeof(expected)) ||
       memcmp((const void *)entry,expected,sizeof(expected)))return;
    vm_address_t trampoline=0;
    if(vm_allocate(mach_task_self(),&trampoline,vm_page_size,VM_FLAGS_ANYWHERE)!=KERN_SUCCESS)return;
    uint32_t back[]={0x58000050,0xd61f0200,(uint32_t)(entry+16),(uint32_t)((entry+16)>>32)};
    memcpy((void *)trampoline,expected,16);memcpy((void *)(trampoline+16),back,16);
    sys_icache_invalidate((void *)trampoline,32);
    if(vm_protect(mach_task_self(),trampoline,vm_page_size,FALSE,VM_PROT_READ|VM_PROT_EXECUTE)!=KERN_SUCCESS){
        (void)vm_deallocate(mach_task_self(),trampoline,vm_page_size);return;
    }
    const uintptr_t replacement=(uintptr_t)phone_selected_class;
    uint32_t jump[]={0x58000050,0xd61f0200,(uint32_t)replacement,(uint32_t)(replacement>>32)};
    phone_selector_original=(Class(*)(id,id))trampoline;
    phone_selector_installed=install_compositor_code(uikit,uikit_slide,offset,
        expected,jump,sizeof(expected),"phone provider selector");
    if(!phone_selector_installed){phone_selector_original=NULL;(void)vm_deallocate(mach_task_self(),trampoline,vm_page_size);}
    else phone_prepare_policy(uikit,uikit_slide);
}

/* Darwin24's system status bar moved out of UIKitCore. It has distinct
 * STUI classes and a 368-byte DynamicSplit provider, not the 240-byte UIKit
 * one. Select and initialize that native implementation; never mix objects,
 * copy a 20G81 offset or replace a small fallback object's isa. */
static Class stui_provider,zizhan_stui_pad_provider;
static Ivar stui_provider_ivar;
static IMP stui_select_original,stui_prepare_original,stui_layout_original;
static Class stui_selected_class(id screen,id info)
{
    if(zizhan_stui_pad_provider&&zizhan_statusbar_screen(screen)) {
        static unsigned reported;if(__atomic_fetch_add(&reported,1,__ATOMIC_RELAXED)<3)
            fprintf(stderr,"Zizhan statusbar18: SystemStatusUI native Pad selected scale=2 default_screen=%u\n",screen?0u:1u);
        return zizhan_stui_pad_provider;
    }
    if(stui_provider) {
        bool pong=!screen;
        if(screen) {
            CGRect bounds=((CGRect(*)(id,SEL))objc_msgSend)(screen,sel_registerName("nativeBounds"));
            double scale=((double(*)(id,SEL))objc_msgSend)(screen,sel_registerName("nativeScale"));
            pong=((bounds.size.width==1080 && bounds.size.height==2412) ||
                  (bounds.size.width==2412 && bounds.size.height==1080)) && scale==3.0;
        }
        if(pong) {
            static unsigned reported;
            if(__atomic_fetch_add(&reported,1,__ATOMIC_RELAXED)<3)
                fprintf(stderr,"Pong UI18: SystemStatusUI selected native Pong clock/battery layout\n");
            return stui_provider;
        }
    }
    return ((Class(*)(id,id))stui_select_original)(screen,info);
}
static void stui_prepare_provider(id self,SEL selector)
{
    Class fallback=objc_lookUpClass("STUIStatusBarVisualProvider_Fallback");
    id current=object_getIvar(self,stui_provider_ivar);
    Class assigned=((Class(*)(id,SEL))objc_msgSend)(self,sel_registerName("_visualProviderClass"));
    if(current && (object_getClass(current)==fallback || (object_getClass(current)==stui_provider && zizhan_stui_pad_provider && zizhan_statusbar_screen(nil)))) {
        ((void(*)(id,SEL))objc_msgSend)(self,sel_registerName("resetVisualProvider"));
        object_setIvarWithStrongDefault(self,stui_provider_ivar,nil);
        ((void(*)(id,SEL,Class))objc_msgSend)(self,sel_registerName("_setVisualProviderClass:"),Nil);
    } else if(!current && assigned==fallback) {
        ((void(*)(id,SEL,Class))objc_msgSend)(self,sel_registerName("_setVisualProviderClass:"),Nil);
    }
    ((void(*)(id,SEL))stui_prepare_original)(self,selector);
}
static void stui_repair_bar(id bar)
{
    if(!stui_prepare_original || !stui_provider_ivar)return;
    Class cls=objc_lookUpClass("STUIStatusBar");
    if(!cls || !((BOOL(*)(id,SEL,Class))objc_msgSend)(bar,sel_registerName("isKindOfClass:"),cls))return;
    id current=object_getIvar(bar,stui_provider_ivar);
    if(current && (object_getClass(current)==objc_lookUpClass("STUIStatusBarVisualProvider_Fallback") || (object_getClass(current)==stui_provider && zizhan_stui_pad_provider && zizhan_statusbar_screen(nil)))) {
        stui_prepare_provider(bar,sel_registerName("_prepareVisualProviderIfNeeded"));
        ((void(*)(id,SEL))objc_msgSend)(bar,sel_registerName("setNeedsLayout"));
    }
}
static void stui_layout_provider(id self,SEL selector)
{
    stui_repair_bar(self);
    ((void(*)(id,SEL))stui_layout_original)(self,selector);
    if(boot_option("zizhan_statusbar_diag=1")) {
        static unsigned captured;
        if(__atomic_fetch_add(&captured,1,__ATOMIC_RELAXED)<2) {
            unsigned budget=128;zizhan_statusbar_geometry(self,12,&budget);
        }
        static char late_key;static unsigned scheduled;
        if(!objc_getAssociatedObject(self,&late_key)&&__atomic_load_n(&scheduled,__ATOMIC_RELAXED)<2) {
            objc_setAssociatedObject(self,&late_key,(id)kCFBooleanTrue,OBJC_ASSOCIATION_RETAIN_NONATOMIC);
            __atomic_fetch_add(&scheduled,1,__ATOMIC_RELAXED);
            id retained=((id(*)(id,SEL))objc_msgSend)(self,sel_registerName("retain"));
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,20*NSEC_PER_SEC),dispatch_get_main_queue(),retained,zizhan_statusbar_late_geometry);
        }
    }
}
static bool stui_install_entry(const struct mach_header *h,intptr_t slide,uintptr_t offset,
    const uint32_t expected[4],IMP replacement,IMP *saved,const char *name)
{
    const uintptr_t entry=(uintptr_t)h+offset;
    if(!executable_image_range((const void *)h,slide,entry,16) || memcmp((const void *)entry,expected,16))return false;
    vm_address_t code=0;
    if(vm_allocate(mach_task_self(),&code,vm_page_size,VM_FLAGS_ANYWHERE)!=KERN_SUCCESS)return false;
    uint32_t back[]={0x58000050,0xd61f0200,(uint32_t)(entry+16),(uint32_t)((entry+16)>>32)};
    memcpy((void *)code,expected,16);memcpy((void *)(code+16),back,16);
    sys_icache_invalidate((void *)code,32);
    if(vm_protect(mach_task_self(),code,vm_page_size,FALSE,VM_PROT_READ|VM_PROT_EXECUTE)!=KERN_SUCCESS) {
        (void)vm_deallocate(mach_task_self(),code,vm_page_size);return false;
    }
    const uintptr_t target=(uintptr_t)replacement;
    uint32_t jump[]={0x58000050,0xd61f0200,(uint32_t)target,(uint32_t)(target>>32)};
    *saved=(IMP)code;
    if(install_compositor_code(h,slide,offset,expected,jump,16,name))return true;
    *saved=NULL;(void)vm_deallocate(mach_task_self(),code,vm_page_size);return false;
}
static void stui_phone_image(const struct mach_header *header,intptr_t slide)
{
    if(!phone_ui_process || stui_select_original || header->magic!=MH_MAGIC_64)return;
    static const uint8_t uuid[]={0x0e,0x5c,0x36,0xcc,0x88,0x46,0x36,0x1c,
                                0x85,0x8b,0xba,0x51,0x0f,0xf8,0xdc,0x0d};
    const struct mach_header_64 *h=(const void *)header;
    const struct load_command *lc=(const void *)(h+1);
    const char *end=(const char *)lc+h->sizeofcmds;bool matched=false;
    for(uint32_t i=0;i<h->ncmds;i++) {
        if((const char *)lc+sizeof(*lc)>end || lc->cmdsize<sizeof(*lc) || lc->cmdsize>(size_t)(end-(const char *)lc))return;
        if(lc->cmd==LC_UUID && lc->cmdsize==sizeof(struct uuid_command))
            matched=!memcmp(((const struct uuid_command *)lc)->uuid,uuid,16);
        lc=(const void *)((const char *)lc+lc->cmdsize);
    }
    if(!matched)return;
    zizhan_stui_pad_provider=zizhan_statusbar_provider("STUIStatusBarVisualProvider_Pad","ZizhanSystemStatus18InnerPad");
    Class cls=objc_lookUpClass("STUIStatusBar"),base=objc_lookUpClass("STUIStatusBarVisualProvider_DynamicSplitMedium");
    Method prepare=cls?class_getInstanceMethod(cls,sel_registerName("_prepareVisualProviderIfNeeded")):NULL;
    Method reset=cls?class_getInstanceMethod(cls,sel_registerName("resetVisualProvider")):NULL;
    Method set=cls?class_getInstanceMethod(cls,sel_registerName("_setVisualProviderClass:")):NULL;
    Ivar ivar=cls?class_getInstanceVariable(cls,"_visualProvider"):NULL;
    if(!base || !method_abi(prepare,"v",0,"") || !method_abi(reset,"v",0,"") ||
       !method_abi(set,"v",1,"#") || !ivar || ivar_getTypeEncoding(ivar)[0]!='@')return;
    Class provider=objc_allocateClassPair(base,"PongSystemStatus18Phone1080",0);
    if(!provider)return;
    if(!class_addMethod(object_getClass((id)provider),sel_registerName("referenceScreenScale"),(IMP)phone_reference_scale,"d16@0:8")) {
        objc_disposeClassPair(provider);return;
    }
    objc_registerClassPair(provider);stui_provider=provider;stui_provider_ivar=ivar;
    // The matched four-instruction prologues only save SP/registers.
    static const uint32_t select_code[]={0xd102c3ff,0x6d0523e9,0xa90667fa,0xa9075ff8};
    if(!stui_install_entry(header,slide,0x1d1d5ef68ULL-0x1d1d5d000ULL,select_code,
        (IMP)stui_selected_class,&stui_select_original,"SystemStatusUI provider selector"))return;
    static const uint32_t prepare_code[]={0xd102c3ff,0x6d0623e9,0xa9075ff8,0xa90857f6};
    if(stui_install_entry(header,slide,0x1d1d61eb8ULL-0x1d1d5d000ULL,prepare_code,
        (IMP)stui_prepare_provider,&stui_prepare_original,"SystemStatusUI provider prepare")) {
        method_setImplementation(prepare,(IMP)stui_prepare_provider);
        SEL layout=sel_registerName("layoutSubviews");Method lm=class_getInstanceMethod(cls,layout);
        if(method_abi(lm,"v",0,"")) {
            stui_layout_original=method_getImplementation(lm);
            if(!class_addMethod(cls,layout,(IMP)stui_layout_provider,method_getTypeEncoding(lm)))
                method_setImplementation(lm,(IMP)stui_layout_provider);
        }
    }
    Class fallback=objc_lookUpClass("STUIStatusBarFallbackItem");
    Method diagnostic=fallback?class_getInstanceMethod(fallback,sel_registerName("canEnableDisplayItem:fromData:")):NULL;
    if(method_abi(diagnostic,"Bc",2,"@@"))method_setImplementation(diagnostic,(IMP)phone_diagnostic_item_enabled);
}

/* UX-06 (ux-p1, 2026-11-23): the boot-args are fixed for the life of the process, but boot_option() asked the kernel for them
 * (sysctlbyname, a name lookup plus a copy) on every call, and hooks on hot paths call it: zizhan_statusbar_screen() on every
 * status bar size or provider lookup. SpringBoard's main thread spent ~19 ms of each app-open tap in __sysctl. Read them once. */
static char cached_boot_args[2048];
static bool cached_boot_args_ok;
static void read_boot_args(void *unused)
{
    (void)unused;
    /* kern.zizhan_bootargs (XNU patch 0035) adds the /chosen zizhan-boot-args a round could not fit on the command line */
    size_t size=sizeof(cached_boot_args)-1;
    if(sysctlbyname("kern.zizhan_bootargs",cached_boot_args,&size,NULL,0) &&
       (size=sizeof(cached_boot_args)-1,sysctlbyname("kern.bootargs",cached_boot_args,&size,NULL,0))) {
        cached_boot_args[0]='\0';
        return;
    }
    cached_boot_args[size<sizeof(cached_boot_args)?size:sizeof(cached_boot_args)-1]='\0';
    cached_boot_args_ok=true;
}
static const char *boot_args(void)
{
    static dispatch_once_t once;
    dispatch_once_f(&once,NULL,read_boot_args);
    return cached_boot_args_ok?cached_boot_args:NULL;
}
static bool boot_option(const char *key)
{
    const char *args=boot_args();
    if(!args)return false;
    const size_t length=strlen(key);
    for(const char *p=args;(p=strstr(p,key));p+=length) {
        if((p==args || p[-1]==' ' || p[-1]=='\t') &&
           (p[length]=='\0' || p[length]==' ' || p[length]=='\t'))return true;
    }
    return false;
}

typedef CGContextRef (*PhotosContextFn)(CGSize,BOOL,uintptr_t,BOOL);
typedef CGContextRef (*PhotosAutomaticFormatFn)(CGSize,BOOL,uintptr_t);
static void *photos_context_original;
static void *photos_automatic_format_original;
static bool photos_context_installed,photos_automatic_format_installed;
static unsigned photos_zero_size_reports;

static CGSize photos_context_size(CGSize size,const char *name,const void *return_address)
{
    const double width=round(size.width),height=round(size.height);
    if(width>=1 && height>=1)return size;
    const CGSize original=size;
    if(!(width>=1))size.width=1;
    if(!(height>=1))size.height=1;
    if(__atomic_fetch_add(&photos_zero_size_reports,1,__ATOMIC_RELAXED)<8) {
        Dl_info caller={};
        const char *image=dladdr(return_address,&caller) && caller.dli_fname?caller.dli_fname:"unknown";
        fprintf(stderr,"Pong UI18: Photos %s size=%.3fx%.3f clamped to %.3fx%.3f caller=%p %s\n",
            name,original.width,original.height,size.width,size.height,return_address,image);
    }
    return size;
}

static void photos_patch_mtl_limits_if_needed(void);

static CGContextRef photos_create_context(CGSize size,BOOL opaque,uintptr_t color_space,BOOL extended)
{
    photos_patch_mtl_limits_if_needed();
    void *orig=__atomic_load_n(&photos_context_original,__ATOMIC_ACQUIRE);
    if(!orig) {
        return NULL;
    }
    return ((PhotosContextFn)orig)(
        photos_context_size(size,"PXCreateContext",__builtin_return_address(0)),opaque,color_space,extended);
}

static CGContextRef photos_create_context_automatic(CGSize size,BOOL opaque,uintptr_t format_range)
{
    photos_patch_mtl_limits_if_needed();
    void *orig=__atomic_load_n(&photos_automatic_format_original,__ATOMIC_ACQUIRE);
    if(!orig) {
        return NULL;
    }
    return ((PhotosAutomaticFormatFn)orig)(
        photos_context_size(size,"PXCreateContextWithAutomaticFormat",__builtin_return_address(0)),opaque,format_range);
}

static bool photos_context_entry(const struct mach_header *header,intptr_t slide,const char *symbol,
    IMP replacement,void **original,const uint32_t expected[4],const char *label)
{
    void *entry=dlsym(RTLD_DEFAULT,symbol);
    Dl_info caller={};
    if(!entry || !dladdr(entry,&caller) || caller.dli_fbase!=header)return false;
    if(original && __atomic_load_n(original,__ATOMIC_ACQUIRE))return true;
    if(!executable_image_range((const void *)header,slide,(uintptr_t)entry,16) ||
       memcmp(entry,expected,16)) {
        fprintf(stderr,"Pong UI18: Photos %s entry differs; keep native code\n",label);
        return false;
    }
    vm_address_t trampoline=0;
    if(vm_allocate(mach_task_self(),&trampoline,vm_page_size,VM_FLAGS_ANYWHERE)!=KERN_SUCCESS)return false;
    uint32_t back[]={0x58000050,0xd61f0200,(uint32_t)((uintptr_t)entry+16),(uint32_t)(((uintptr_t)entry+16)>>32)};
    memcpy((void *)trampoline,expected,16);
    memcpy((void *)(trampoline+16),back,sizeof(back));
    sys_icache_invalidate((void *)trampoline,32);
    if(vm_protect(mach_task_self(),trampoline,vm_page_size,FALSE,VM_PROT_READ|VM_PROT_EXECUTE)!=KERN_SUCCESS) {
        (void)vm_deallocate(mach_task_self(),trampoline,vm_page_size);
        return false;
    }
    /* Phase 64: Publish trampoline with release ordering BEFORE patching entry bytes so concurrent
     * callers jumping into the replacement never observe a NULL original function pointer. */
    if(original) {
        __atomic_store_n(original,(void *)trampoline,__ATOMIC_RELEASE);
    }
    const uintptr_t patch=(uintptr_t)replacement;
    uint32_t jump[]={0x58000050,0xd61f0200,(uint32_t)patch,(uint32_t)(patch>>32)};
    if(!install_compositor_code(header,slide,(uintptr_t)entry-(uintptr_t)header,
        expected,jump,sizeof(jump),label)) {
        if(original) {
            __atomic_store_n(original,NULL,__ATOMIC_RELEASE);
        }
        (void)vm_deallocate(mach_task_self(),trampoline,vm_page_size);
        return false;
    }
    return true;
}

typedef float __attribute__((ext_vector_type(4))) zizhan_float4;
typedef id (*PhotosCreateTexFn)(id,SEL,CGImageRef,zizhan_float4,float,uint64_t,id *);
typedef id (*PhotosTransparentTexFn)(id,SEL);
static PhotosCreateTexFn photos_metal_create_tex_original;
static PhotosTransparentTexFn photos_metal_transparent_tex_original;
static bool photos_metal_tex_guard_installed;
static pthread_mutex_t photos_metal_tex_guard_lock = PTHREAD_MUTEX_INITIALIZER;
static uint32_t nb_render_encoder_depth_clip_patched;
static pthread_mutex_t nb_render_encoder_patch_lock = PTHREAD_MUTEX_INITIALIZER;
static unsigned photos_metal_tex_fallback_reports;

static void photos_patch_mtl_limits_if_needed(void)
{
    zizhan_photos_patch_mtl_limits_default(true);
    if (!boot_option("zizhan_mtl_arch_guard=0")) {
        zizhan_mtl_patch_architecture_default(false);
        zizhan_mtl_patch_workset_default(false);
        zizhan_mtl_patch_max_buffer_and_uma_default(false);
    }
    if (!boot_option("zizhan_photos_vk_guard=0")) {
        (void)zizhan_photos_patch_vk_mps_guard_default(true);
        if (!boot_option("zizhan_mps_guard=0")) {
            (void)zizhan_mps_patch_kernel_init_guard(true);
        }
    }
}

static const void *photos_mtl_device_limits(id self,SEL _cmd)
{
    return zizhan_photos_mtl_device_limits_imp(self,_cmd);
}

static void nb_render_encoder_set_depth_clip_mode_noop(id self,SEL _cmd,uint64_t mode)
{
    (void)self;
    (void)_cmd;
    (void)mode;
}

static void nb_render_encoder_patch_if_needed(void)
{
    if(photos_process) {
        photos_patch_mtl_limits_if_needed();
    } else if (!boot_option("zizhan_mtl_arch_guard=0")) {
        /* DU-458: Install global _MTLDevice architecture/workingSet/maxBufferLength/UMA guards
         * across ALL injected processes (not only Photos) as soon as Metal.framework loads. */
        zizhan_mtl_patch_architecture_default(false);
        zizhan_mtl_patch_workset_default(false);
        zizhan_mtl_patch_max_buffer_and_uma_default(false);
        if (!boot_option("zizhan_mps_guard=0")) {
            (void)zizhan_mps_patch_kernel_init_guard(false);
        }
    }
    if(__atomic_load_n(&nb_render_encoder_depth_clip_patched,__ATOMIC_ACQUIRE)!=0u) {
        return;
    }
    pthread_mutex_lock(&nb_render_encoder_patch_lock);
    if(__atomic_load_n(&nb_render_encoder_depth_clip_patched,__ATOMIC_RELAXED)==0u) {
        Class cls=objc_lookUpClass("NBRenderEncoder");
        if(cls) {
            SEL sel=sel_registerName("setDepthClipMode:");
            if(!class_respondsToSelector(cls,sel)) {
                if(class_addMethod(cls,sel,(IMP)nb_render_encoder_set_depth_clip_mode_noop,"v24@0:8Q16")) {
                    fprintf(stderr,"Pong UI18: NBRenderEncoder setDepthClipMode: no-op stub installed\n");
                }
            }
            __atomic_store_n(&nb_render_encoder_depth_clip_patched,1u,__ATOMIC_RELEASE);
        }
    }
    pthread_mutex_unlock(&nb_render_encoder_patch_lock);
}

static void nb_render_encoder_image(const struct mach_header *header,intptr_t slide)
{
    (void)header;
    (void)slide;
    nb_render_encoder_patch_if_needed();
}

static BOOL photos_metal_has_extended_color_target(id self,SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return NO;
}

static CGImageRef photos_make_srgb_bgra8_cgimage(CGImageRef src)
{
    size_t w=src?CGImageGetWidth(src):0;
    size_t h=src?CGImageGetHeight(src):0;
    if(w==0 || h==0) {
        w=1;
        h=1;
        src=NULL;
    }
    if(w>4096) {
        w=4096;
    }
    if(h>4096) {
        h=4096;
    }
    CGColorSpaceRef cs=CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    if(!cs) {
        cs=CGColorSpaceCreateDeviceRGB();
    }
    if(!cs) {
        return NULL;
    }
    CGContextRef ctx=CGBitmapContextCreate(NULL,w,h,8,0,cs,
        (uint32_t)kCGImageAlphaPremultipliedFirst | (uint32_t)kCGBitmapByteOrder32Little);
    CGColorSpaceRelease(cs);
    if(!ctx) {
        return NULL;
    }
    if(src) {
        CGContextDrawImage(ctx,CGRectMake(0.0,0.0,(CGFloat)w,(CGFloat)h),src);
    }
    CGImageRef out=CGBitmapContextCreateImage(ctx);
    CGContextRelease(ctx);
    return out;
}

static _Thread_local bool photos_in_transparent_recovery;

static id photos_metal_transparent_texture(id self,SEL _cmd)
{
    photos_patch_mtl_limits_if_needed();
    PhotosTransparentTexFn orig=__atomic_load_n(&photos_metal_transparent_tex_original,__ATOMIC_ACQUIRE);
    if(!orig) {
        return nil;
    }
    id tex=orig(self,_cmd);
    if(!tex && self && !photos_in_transparent_recovery) {
        SEL sInitTrans=sel_registerName("_createTransparentTexture");
        if(class_respondsToSelector(object_getClass(self),sInitTrans)) {
            photos_in_transparent_recovery=true;
            id rebuilt=((id(*)(id,SEL))objc_msgSend)(self,sInitTrans);
            photos_in_transparent_recovery=false;
            tex=orig(self,_cmd);
            if(!tex && rebuilt) {
                tex=rebuilt;
            }
        }
    }
    return tex;
}

static id photos_metal_create_texture_from_cgimage(id self,SEL _cmd,CGImageRef image,
    zizhan_float4 transform,float alpha,uint64_t options,id *error)
{
    (void)photos_mtl_device_limits;
    photos_patch_mtl_limits_if_needed();
    PhotosCreateTexFn orig=__atomic_load_n(&photos_metal_create_tex_original,__ATOMIC_ACQUIRE);
    if(!orig) {
        return nil;
    }
    id tex=orig(self,_cmd,image,transform,alpha,options,error);
    if(tex) {
        return tex;
    }
    if(__atomic_fetch_add(&photos_metal_tex_fallback_reports,1,__ATOMIC_RELAXED)<8) {
        size_t w=image?CGImageGetWidth(image):0;
        size_t h=image?CGImageGetHeight(image):0;
        size_t bpc=image?CGImageGetBitsPerComponent(image):0;
        uint32_t info=image?(uint32_t)CGImageGetBitmapInfo(image):0;
        fprintf(stderr,"Pong UI18: Photos PXGMetalTextureConverter nil (%zux%zu bpc=%zu info=0x%x); retry sRGB BGRA8\n",
            w,h,bpc,info);
    }
    CGImageRef norm=photos_make_srgb_bgra8_cgimage(image);
    if(norm) {
        if(error) {
            *error=nil;
        }
        tex=orig(self,_cmd,norm,transform,alpha,options,error);
        CGImageRelease(norm);
    }
    if(!tex && image!=NULL) {
        CGImageRef tiny=photos_make_srgb_bgra8_cgimage(NULL);
        if(tiny) {
            if(error) {
                *error=nil;
            }
            tex=orig(self,_cmd,tiny,transform,alpha,options,error);
            CGImageRelease(tiny);
        }
    }
    if(!tex && self && !photos_in_transparent_recovery) {
        SEL sTrans=sel_registerName("transparentTexture");
        if(class_respondsToSelector(object_getClass(self),sTrans)) {
            tex=((id(*)(id,SEL))objc_msgSend)(self,sTrans);
        }
    }
    return tex;
}

static void photos_metal_texture_guard_install(void)
{
    photos_patch_mtl_limits_if_needed();
    if(__atomic_load_n(&photos_metal_tex_guard_installed,__ATOMIC_ACQUIRE)) {
        return;
    }
    pthread_mutex_lock(&photos_metal_tex_guard_lock);
    if(!__atomic_load_n(&photos_metal_tex_guard_installed,__ATOMIC_RELAXED)) {
        Class cls=objc_getClass("PXGMetalTextureConverter");
        if(cls) {
            Method mExt=class_getInstanceMethod(cls,sel_registerName("hasExtendedColorTarget"));
            if(mExt) {
                (void)method_setImplementation(mExt,(IMP)photos_metal_has_extended_color_target);
            }
            SEL sTrans=sel_registerName("transparentTexture");
            Method mTrans=class_getInstanceMethod(cls,sTrans);
            if(mTrans) {
                IMP prev=method_getImplementation(mTrans);
                if(prev && prev!=(IMP)photos_metal_transparent_texture) {
                    __atomic_store_n(&photos_metal_transparent_tex_original,(PhotosTransparentTexFn)prev,__ATOMIC_RELEASE);
                    (void)method_setImplementation(mTrans,(IMP)photos_metal_transparent_texture);
                }
            }
            SEL sCreate=sel_registerName("createTextureFromCGImage:transform:alpha:options:error:");
            Method mCreate=class_getInstanceMethod(cls,sCreate);
            if(mCreate) {
                IMP prev=method_getImplementation(mCreate);
                if(prev && prev!=(IMP)photos_metal_create_texture_from_cgimage) {
                    __atomic_store_n(&photos_metal_create_tex_original,(PhotosCreateTexFn)prev,__ATOMIC_RELEASE);
                    (void)method_setImplementation(mCreate,(IMP)photos_metal_create_texture_from_cgimage);
                    __atomic_store_n(&photos_metal_tex_guard_installed,true,__ATOMIC_RELEASE);
                    fprintf(stderr,"Pong UI18: Photos PXGMetalTextureConverter guard installed (hasExtendedColorTarget=NO + sRGB BGRA8 + transparentTexture recovery)\n");
                }
            }
        }
    }
    pthread_mutex_unlock(&photos_metal_tex_guard_lock);
}

static void photos_context_image(const struct mach_header *header,intptr_t slide)
{
    static const uint32_t automatic_expected[]={0xd10283ff,0x6d0523e9,0xa9065ff8,0xa90757f6};
    static const uint32_t context_expected[]={0xd10183ff,0x6d0123e9,0xa9025ff8,0xa90357f6};
    if(!photos_automatic_format_installed) {
        photos_automatic_format_installed=photos_context_entry(header,slide,
            "PXCreateContextWithAutomaticFormat",(IMP)photos_create_context_automatic,
            &photos_automatic_format_original,automatic_expected,"Photos automatic context size");
    }
    if(!photos_context_installed) {
        photos_context_installed=photos_context_entry(header,slide,
            "PXCreateContext",(IMP)photos_create_context,
            &photos_context_original,context_expected,"Photos context size");
    }
    photos_metal_texture_guard_install();
}

/* 22H374 QuartzCore, UUID FAF7D7EA-18F0-3C2D-816C-AC56D16C40A3.
 * Its AccelServer::render_update calls renderer(), and on nullptr branches
 * to Server::render_update -> sw_renderer() -> the original SWContext.
 * Replace the method body before the constructor's direct call, as on iOS16.
 * This selects a real software backend; no Metal device is fabricated.
 * Match this image's UUID and entry instructions, never a 20G81 address.
 */
static void springboard_scene_orientation_policy(void);
static void springboard_cc_first_pull_policy(void);
static void zizhan_cllocation_policy(void);
static void compositor_image(const struct mach_header *header,intptr_t slide)
{
    brightness18_image(header,slide);
    cb_slider_telemetry_policy();
    coremotion18_image(header,slide);
    phone_gestalt_image(header,slide);
    phone_presentation();
    phone_selector_image(header,slide);
    stui_phone_image(header,slide);
    wallpaper_resource_policy();
    container_persona_policy();
    springboard_platform_policy();
    springboard_setup_policy();
    springboard_scene_orientation_policy();
    springboard_cc_first_pull_policy();
    zizhan_cllocation_policy();
    launchservices_directories();
    installd_directory();
    installd_codesign_policy();
    pluginkit_directory();
    if((!software_composition && !scanout_format) || ((!software_composition || renderer_installed) && format_installed) || header->magic!=MH_MAGIC_64)return;
    const struct mach_header_64 *h=(const struct mach_header_64 *)header;
    static const unsigned char expected_uuid[16]={
        0xfa,0xf7,0xd7,0xea,0x18,0xf0,0x3c,0x2d,0x81,0x6c,0xac,0x56,0xd1,0x6c,0x40,0xa3};
    const struct load_command *lc=(const void *)(h+1);
    const char *end=(const char *)lc+h->sizeofcmds;
    bool matched=false;
    for(uint32_t i=0;i<h->ncmds;i++) {
        if((const char *)lc+sizeof(*lc)>end || lc->cmdsize<sizeof(*lc) ||
           lc->cmdsize>(size_t)(end-(const char *)lc))return;
        if(lc->cmd==LC_UUID && lc->cmdsize==sizeof(struct uuid_command))
            matched=memcmp(((const struct uuid_command *)lc)->uuid,expected_uuid,16)==0;
        lc=(const void *)((const char *)lc+lc->cmdsize);
    }
    if(!matched)return;
    static const uint32_t expected[]={0xa9be4ff4,0xa9017bfd};
    static const uint32_t cpu_renderer[]={0xd2800000,0xd65f03c0}; /* return nullptr */
    if(software_composition && !renderer_installed)renderer_installed=install_compositor_code(header,slide,
        0x184393468ULL-0x184339000ULL,expected,cpu_renderer,sizeof(expected),"stock CPU compositor");
    /* The 18.x IOMFBDisplay format method branches to this implementation.
     * Match its own prologue, not the four-byte thunk or 20G81 vtable.
     * MiniIOMFB's CPU backend consumes uncompressed eight-bit BGRA only. */
    static const uint32_t format_expected[]={0xa9bd57f6,0xa9014ff4,0xa9027bfd};
    static const uint32_t bgra_format[]={0x528a4820,0x72a848e0,0xd65f03c0};
    if(!format_installed)format_installed=install_compositor_code(header,slide,
        0x184396060ULL-0x184339000ULL,format_expected,bgra_format,sizeof(format_expected),"software scanout BGRA");
    /* MiniIOMobileFramebuffer only scans out a single linear BGRA layer 0 and skips
     * 2-plane 420v surfaces on overlay layers 1..3 (causing black web video + bzero(fBase)
     * glitching on Bilibili/Safari). Force QuartzCore to composite video via PongMetal
     * onto layer 0 unless explicitly opted back in with zizhan_ca_detach=1. */
    static bool detach_iomfb_installed;
    static bool detach_apple_installed;
    if(!boot_option("zizhan_ca_detach=1")) {
        static const uint32_t ret0[]={0x52800000,0xd65f03c0}; /* mov w0, #0; ret */
        static const uint32_t iomfb_detach_expected[]={0x52800020,0xd65f03c0};
        static const uint32_t apple_detach_expected[]={0xd10603ff,0x6d0f33ed};
        if(!detach_iomfb_installed)detach_iomfb_installed=install_compositor_code(header,slide,
            0x184613280ULL-0x184339000ULL,iomfb_detach_expected,ret0,sizeof(ret0),"disable IOMFBDisplay detach");
        if(!detach_apple_installed)detach_apple_installed=install_compositor_code(header,slide,
            0x1844a8000ULL-0x184339000ULL,apple_detach_expected,ret0,sizeof(ret0),"disable AppleDisplay detach");
    }
}

static id singleton(const char *name)
{
    Class cls=objc_lookUpClass(name);SEL selector=sel_registerName("sharedInstance");
    return method_abi(cls?class_getClassMethod(cls,selector):NULL,"@",0,"")?
        ((id(*)(id,SEL))objc_msgSend)((id)cls,selector):nil;
}

/* Use the already-created controller. The 22H374 volumeControl getter is an
 * ivar load; preserve that ownership rather than creating a controller from a
 * boot timer. Resolve the object ivar afresh on the main queue, without
 * constructing it. */
static id volume18_control(void)
{
    Class cls=objc_lookUpClass("SpringBoard");
    SEL shared=sel_registerName("sharedApplication");
    if(!method_abi(cls?class_getClassMethod(cls,shared):NULL,"@",0,""))return nil;
    id app=((id(*)(id,SEL))objc_msgSend)((id)cls,shared);
    Class application=app?object_getClass(app):Nil;
    Ivar ivar=application?class_getInstanceVariable(application,"_volumeControl"):NULL;
    const char *type=ivar?ivar_getTypeEncoding(ivar):NULL;
    ptrdiff_t offset=ivar?ivar_getOffset(ivar):-1;
    if(!type || type[0]!='@' || offset<0 ||
       (size_t)offset+sizeof(id)>class_getInstanceSize(application))return nil;
    id control=object_getIvar(app,ivar);
    Class expected=objc_lookUpClass("SBVolumeControl");
    for(Class actual=control?object_getClass(control):Nil;actual;actual=class_getSuperclass(actual))
        if(actual==expected)return control;
    return nil;
}

static struct { uint64_t presses; bool held; } volume18_keys[2];
static bool volume18_ready;
static bool volume18_has_cancel;
static int volume18_ready_token=-1;
static const char *volume18_names[]={"dev.unixnu.pong.volume18.increase","dev.unixnu.pong.volume18.decrease"};
static void volume18_cancel(void)
{
    id control=volume18_control();
    SEL cancel=sel_registerName("cancelVolumeEvent");
    if(!control || !method_abi(class_getInstanceMethod(object_getClass(control),cancel),"v",0,""))return;
    ((void(*)(id,SEL))objc_msgSend)(control,cancel);
}
static bool volume18_step(unsigned index)
{
    id control=volume18_control();
    SEL action=sel_registerName(index?"decreaseVolume":"increaseVolume");
    if(!control || !method_abi(class_getInstanceMethod(object_getClass(control),action),"v",0,""))return false;
    ((void(*)(id,SEL))objc_msgSend)(control,action);
    if(volume18_has_cancel)volume18_cancel();
    return true;
}
static void volume18_repeat(void *context)
{
    uintptr_t value=(uintptr_t)context;unsigned index=value&1;
    if(!volume18_keys[index].held || volume18_keys[index].presses!=(value>>1))return;
    if(volume18_step(index))dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,100*NSEC_PER_MSEC),
        dispatch_get_main_queue(),context,volume18_repeat);
}
static void volume18_prepare(void *context)
{
    if(volume18_ready)return;
    unsigned attempt=(unsigned)(uintptr_t)context;
    id control=volume18_control();
    Class cls=control?object_getClass(control):Nil;
    if(!cls ||
       !method_abi(class_getInstanceMethod(cls,sel_registerName("increaseVolume")),"v",0,"") ||
       !method_abi(class_getInstanceMethod(cls,sel_registerName("decreaseVolume")),"v",0,"")) {
        if(attempt<30)dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,NSEC_PER_SEC),
            dispatch_get_main_queue(),(void *)(uintptr_t)(attempt+1),volume18_prepare);
        else fprintf(stderr,"Pong volume18: matching SBVolumeControl ABI unavailable; keep consumer HID\n");
        return;
    }
    volume18_has_cancel=method_abi(class_getInstanceMethod(cls,sel_registerName("cancelVolumeEvent")),"v",0,"");
    for(unsigned i=0;i<2;i++) {
        int token=-1;
        if(notify_register_dispatch(volume18_names[i],&token,dispatch_get_main_queue(),^(int changed){
            uint64_t state=0;if(notify_get_state(changed,&state))return;
            uint64_t count=state>>1,old=volume18_keys[i].presses;
            bool was_held=volume18_keys[i].held;
            volume18_keys[i].held=(state&1)!=0;volume18_keys[i].presses=count;
            // A restarted backboardd begins a new counter. Consume the new
            // click, never replay an old queue or synthesize a device report.
            // 22H374 SBVolumeControl increaseVolume/decreaseVolume arm an
            // NSRunLoop performSelector repeat until cancelVolumeEvent runs.
            uint64_t steps=count>=old?count-old:count;
            if(steps>8)steps=8;
            if(steps && volume18_has_cancel && !volume18_keys[1u-i].held)volume18_cancel();
            for(uint64_t n=0;n<steps;n++)(void)volume18_step(i);
            if(!volume18_keys[i].held && (steps || was_held) && !volume18_keys[1u-i].held)
                volume18_cancel();
            if(steps && volume18_keys[i].held)dispatch_after_f(
                dispatch_time(DISPATCH_TIME_NOW,400*NSEC_PER_MSEC),dispatch_get_main_queue(),
                (void *)(uintptr_t)((count<<1)|i),volume18_repeat);
            fprintf(stderr,"Pong volume18: native %s presses=%llu held=%u\n",i?"decrease":"increase",
                (unsigned long long)steps,volume18_keys[i].held);
        })!=NOTIFY_STATUS_OK)return;
    }
    if(notify_register_check("dev.unixnu.pong.volume18.ready",&volume18_ready_token)!=NOTIFY_STATUS_OK)return;
    volume18_ready=true;(void)notify_set_state(volume18_ready_token,1);
    fprintf(stderr,"Pong volume18: physical volume keys routed to 22H374 SBVolumeControl; power uses HID\n");
}

struct audio18_aq_ctx {
    OSStatus (*enqueue)(AudioQueueRef, AudioQueueBufferRef, UInt32, const AudioStreamPacketDescription *);
    double phase;
    double step;
    unsigned callbacks;
    unsigned max_callbacks;
};

static void audio18_aq_fill(struct audio18_aq_ctx *ctx, AudioQueueBufferRef buf)
{
    const unsigned frames = 4800u;
    float *dst = (float *)buf->mAudioData;
    for (unsigned i = 0; i < frames; ++i) {
        float s = 0.5f * sinf((float)ctx->phase);
        dst[2 * i] = s;
        dst[2 * i + 1] = s;
        ctx->phase += ctx->step;
        if (ctx->phase > 6.283185307179586) ctx->phase -= 6.283185307179586;
    }
    buf->mAudioDataByteSize = frames * 2u * (UInt32)sizeof(float);
}

static void audio18_aq_cb(void *user, AudioQueueRef q, AudioQueueBufferRef buf)
{
    struct audio18_aq_ctx *ctx = (struct audio18_aq_ctx *)user;
    if (!ctx || ctx->callbacks >= ctx->max_callbacks) return;
    ctx->callbacks++;
    audio18_aq_fill(ctx, buf);
    (void)ctx->enqueue(q, buf, 0, NULL);
}

static void audio18_test_session(void *context)
{
    unsigned session = (unsigned)(uintptr_t)context;
    void *atb = dlopen("/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox", RTLD_LAZY);
    typedef OSStatus (*aq_new_fn)(const AudioStreamBasicDescription *, AudioQueueOutputCallback, void *, CFRunLoopRef, CFStringRef, UInt32, AudioQueueRef *);
    typedef OSStatus (*aq_alloc_fn)(AudioQueueRef, UInt32, AudioQueueBufferRef *);
    typedef OSStatus (*aq_enq_fn)(AudioQueueRef, AudioQueueBufferRef, UInt32, const AudioStreamPacketDescription *);
    typedef OSStatus (*aq_start_fn)(AudioQueueRef, const AudioTimeStamp *);
    typedef OSStatus (*aq_stop_fn)(AudioQueueRef, Boolean);
    typedef OSStatus (*aq_disp_fn)(AudioQueueRef, Boolean);
    aq_new_fn fn_new = atb ? (aq_new_fn)dlsym(atb, "AudioQueueNewOutput") : NULL;
    aq_alloc_fn fn_alloc = atb ? (aq_alloc_fn)dlsym(atb, "AudioQueueAllocateBuffer") : NULL;
    aq_enq_fn fn_enq = atb ? (aq_enq_fn)dlsym(atb, "AudioQueueEnqueueBuffer") : NULL;
    aq_start_fn fn_start = atb ? (aq_start_fn)dlsym(atb, "AudioQueueStart") : NULL;
    aq_stop_fn fn_stop = atb ? (aq_stop_fn)dlsym(atb, "AudioQueueStop") : NULL;
    aq_disp_fn fn_disp = atb ? (aq_disp_fn)dlsym(atb, "AudioQueueDispose") : NULL;
    if (!fn_new || !fn_alloc || !fn_enq || !fn_start || !fn_stop || !fn_disp) {
        fprintf(stderr, "Pong audio18: session=%u AudioToolbox symbols unavailable\n", session);
        return;
    }
    const double hz = (session == 1u) ? 440.0 : 660.0;
    AudioStreamBasicDescription fmt = {0};
    fmt.mSampleRate = 48000.0;
    fmt.mFormatID = kAudioFormatLinearPCM;
    fmt.mFormatFlags = kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked;
    fmt.mBytesPerPacket = 8;
    fmt.mFramesPerPacket = 1;
    fmt.mBytesPerFrame = 8;
    fmt.mChannelsPerFrame = 2;
    fmt.mBitsPerChannel = 32;
    struct audio18_aq_ctx ctx = { .enqueue = fn_enq, .phase = 0.0, .step = 6.283185307179586 * hz / 48000.0, .callbacks = 0, .max_callbacks = 16 };
    AudioQueueRef q = NULL;
    OSStatus st_new = fn_new(&fmt, audio18_aq_cb, &ctx, NULL, NULL, 0, &q);
    OSStatus st_start = -1, st_stop = -1;
    if (st_new == 0 && q) {
        for (unsigned i = 0; i < 3; ++i) {
            AudioQueueBufferRef b = NULL;
            if (fn_alloc(q, 4800u * 8u, &b) == 0 && b) {
                audio18_aq_fill(&ctx, b);
                (void)fn_enq(q, b, 0, NULL);
            }
        }
        st_start = fn_start(q, NULL);
        usleep(1500000);
        ctx.max_callbacks = 0;
        st_stop = fn_stop(q, true);
        (void)fn_disp(q, true);
    }
    fprintf(stderr, "Pong audio18: test session=%u hz=%.0f new=%d start=%d callbacks=%u stop=%d\n",
            session, hz, (int)st_new, (int)st_start, ctx.callbacks, (int)st_stop);
}

struct audio18_cap_ctx {
    OSStatus (*enqueue)(AudioQueueRef, AudioQueueBufferRef, UInt32, const AudioStreamPacketDescription *);
    unsigned callbacks;
    unsigned max_callbacks;
    unsigned total_frames;
    float max_abs;
};

typedef void (*AudioQueueInputCbFn)(void *, AudioQueueRef, AudioQueueBufferRef, const AudioTimeStamp *, UInt32, const AudioStreamPacketDescription *);

static void audio18_cap_cb(void *user, AudioQueueRef q, AudioQueueBufferRef buf,
                           const AudioTimeStamp *start_time, UInt32 num_packets,
                           const AudioStreamPacketDescription *pkt_desc)
{
    (void)start_time; (void)num_packets; (void)pkt_desc;
    struct audio18_cap_ctx *ctx = (struct audio18_cap_ctx *)user;
    if (!ctx || !buf || ctx->callbacks >= ctx->max_callbacks) return;
    ctx->callbacks++;
    const unsigned frames = buf->mAudioDataByteSize / (UInt32)sizeof(float);
    const float *samples = (const float *)buf->mAudioData;
    ctx->total_frames += frames;
    for (unsigned i = 0; i < frames; ++i) {
        float a = fabsf(samples[i]);
        if (a > ctx->max_abs) ctx->max_abs = a;
    }
    (void)ctx->enqueue(q, buf, 0, NULL);
}

static void audio18_cap_test_session(void *context)
{
    unsigned session = (unsigned)(uintptr_t)context;
    void *atb = dlopen("/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox", RTLD_LAZY);
    typedef OSStatus (*aq_new_in_fn)(const AudioStreamBasicDescription *, AudioQueueInputCbFn, void *, CFRunLoopRef, CFStringRef, UInt32, AudioQueueRef *);
    typedef OSStatus (*aq_alloc_fn)(AudioQueueRef, UInt32, AudioQueueBufferRef *);
    typedef OSStatus (*aq_enq_fn)(AudioQueueRef, AudioQueueBufferRef, UInt32, const AudioStreamPacketDescription *);
    typedef OSStatus (*aq_start_fn)(AudioQueueRef, const AudioTimeStamp *);
    typedef OSStatus (*aq_stop_fn)(AudioQueueRef, Boolean);
    typedef OSStatus (*aq_disp_fn)(AudioQueueRef, Boolean);
    aq_new_in_fn fn_new = atb ? (aq_new_in_fn)dlsym(atb, "AudioQueueNewInput") : NULL;
    aq_alloc_fn fn_alloc = atb ? (aq_alloc_fn)dlsym(atb, "AudioQueueAllocateBuffer") : NULL;
    aq_enq_fn fn_enq = atb ? (aq_enq_fn)dlsym(atb, "AudioQueueEnqueueBuffer") : NULL;
    aq_start_fn fn_start = atb ? (aq_start_fn)dlsym(atb, "AudioQueueStart") : NULL;
    aq_stop_fn fn_stop = atb ? (aq_stop_fn)dlsym(atb, "AudioQueueStop") : NULL;
    aq_disp_fn fn_disp = atb ? (aq_disp_fn)dlsym(atb, "AudioQueueDispose") : NULL;
    if (!fn_new || !fn_alloc || !fn_enq || !fn_start || !fn_stop || !fn_disp) {
        fprintf(stderr, "Pong audio18: capture session=%u AudioToolbox symbols unavailable\n", session);
        return;
    }
    AudioStreamBasicDescription fmt = {0};
    fmt.mSampleRate = 48000.0;
    fmt.mFormatID = kAudioFormatLinearPCM;
    fmt.mFormatFlags = kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked;
    fmt.mBytesPerPacket = 4;
    fmt.mFramesPerPacket = 1;
    fmt.mBytesPerFrame = 4;
    fmt.mChannelsPerFrame = 1;
    fmt.mBitsPerChannel = 32;
    struct audio18_cap_ctx ctx = { .enqueue = fn_enq, .callbacks = 0, .max_callbacks = 32, .total_frames = 0, .max_abs = 0.0f };
    AudioQueueRef q = NULL;
    OSStatus st_new = fn_new(&fmt, audio18_cap_cb, &ctx, NULL, NULL, 0, &q);
    OSStatus st_start = -1, st_stop = -1;
    if (st_new == 0 && q) {
        for (unsigned i = 0; i < 3; ++i) {
            AudioQueueBufferRef b = NULL;
            if (fn_alloc(q, 4800u * 4u, &b) == 0 && b) {
                (void)fn_enq(q, b, 0, NULL);
            }
        }
        st_start = fn_start(q, NULL);
        usleep(1600000);
        ctx.max_callbacks = 0;
        st_stop = fn_stop(q, true);
        (void)fn_disp(q, true);
    }
    fprintf(stderr, "Pong audio18: capture session=%u new=%d start=%d callbacks=%u frames=%u max_abs=%.5f stop=%d\n",
            session, (int)st_new, (int)st_start, ctx.callbacks, ctx.total_frames, (double)ctx.max_abs, (int)st_stop);
}

static bool zizhan_bringup_preferences(void)
{
    const bool bringup=boot_option("zizhan_bringup=1");
    const bool legacy=boot_option("zizhan_autodim_restore=1");
    CFTypeRef current=CFPreferencesCopyAppValue(ZIZHAN_AUTODIM_KEY,kCFPreferencesCurrentApplication);
    CFTypeRef marker=CFPreferencesCopyAppValue(ZIZHAN_AUTODIM_OWNER_KEY,kCFPreferencesCurrentApplication);
    ZizhanBringupPlan plan=zizhan_bringup_plan(bringup,legacy,current,marker);
    bool synchronized=true;
    if(plan.write_marker)CFPreferencesSetAppValue(
        ZIZHAN_AUTODIM_OWNER_KEY,plan.marker,kCFPreferencesCurrentApplication);
    if(plan.write_value)CFPreferencesSetAppValue(
        ZIZHAN_AUTODIM_KEY,plan.value,kCFPreferencesCurrentApplication);
    if((plan.write_marker || plan.write_value) &&
       !CFPreferencesAppSynchronize(kCFPreferencesCurrentApplication)) {
        /* Retain both original values on failed persistence; do not claim a
         * completed migration or schedule UI actions from a failed plan. */
        synchronized=false;
        CFPreferencesSetAppValue(ZIZHAN_AUTODIM_KEY,current,kCFPreferencesCurrentApplication);
        CFPreferencesSetAppValue(ZIZHAN_AUTODIM_OWNER_KEY,marker,kCFPreferencesCurrentApplication);
        (void)CFPreferencesAppSynchronize(kCFPreferencesCurrentApplication);
    }
    fprintf(stderr,"Zizhan bringup18: %s reason=%s bringup=%u legacy=%u wake=%u\n",
        synchronized?plan.status:"FAIL",synchronized?plan.reason:"preference-sync",
        bringup,legacy,(unsigned)(plan.request_wake && synchronized));
    const bool wake=plan.request_wake && synchronized;
    zizhan_bringup_plan_release(&plan);
    if(marker)CFRelease(marker);
    if(current)CFRelease(current);
    return wake;
}

static void zizhan_assistant_defaults(void)
{
    const bool opt_out = boot_option("zizhan_assistant_defaults=0");
    const CFStringRef support = CFSTR(ZIZHAN_ASSISTANT_SUPPORT_DOMAIN);
    const CFStringRef backedup = CFSTR(ZIZHAN_ASSISTANT_BACKEDUP_DOMAIN);
    CFTypeRef v_asst = opt_out ? NULL : CFPreferencesCopyValue(
        CFSTR(ZIZHAN_ASSISTANT_ENABLED_KEY), support, kCFPreferencesCurrentUser, kCFPreferencesAnyHost);
    CFTypeRef v_dict = opt_out ? NULL : CFPreferencesCopyValue(
        CFSTR(ZIZHAN_DICTATION_ENABLED_KEY), support, kCFPreferencesCurrentUser, kCFPreferencesAnyHost);
    CFTypeRef v_lang = opt_out ? NULL : CFPreferencesCopyValue(
        CFSTR(ZIZHAN_ASSISTANT_SESSION_LANG_KEY), backedup, kCFPreferencesCurrentUser, kCFPreferencesAnyHost);

    const ZizhanAssistantPrefsPlan plan = zizhan_assistant_prefs_plan(
        opt_out, v_asst != NULL, v_dict != NULL, v_lang != NULL);

    if (v_asst) {
        CFRelease(v_asst);
    }
    if (v_dict) {
        CFRelease(v_dict);
    }
    if (v_lang) {
        CFRelease(v_lang);
    }

    if (plan.write_assistant_false) {
        CFPreferencesSetValue(CFSTR(ZIZHAN_ASSISTANT_ENABLED_KEY), kCFBooleanFalse,
            support, kCFPreferencesCurrentUser, kCFPreferencesAnyHost);
    }
    if (plan.write_dictation_false) {
        CFPreferencesSetValue(CFSTR(ZIZHAN_DICTATION_ENABLED_KEY), kCFBooleanFalse,
            support, kCFPreferencesCurrentUser, kCFPreferencesAnyHost);
    }
    if (plan.sync_support) {
        Boolean saved = CFPreferencesSynchronize(support, kCFPreferencesCurrentUser, kCFPreferencesAnyHost);
        fprintf(stderr, "Zizhan keyboard18: assistant/dictation defaults saved=%u\n", (unsigned)saved);
    }
    if (plan.write_session_language) {
        CFPreferencesSetValue(CFSTR(ZIZHAN_ASSISTANT_SESSION_LANG_KEY), CFSTR(ZIZHAN_ASSISTANT_DEFAULT_LANG),
            backedup, kCFPreferencesCurrentUser, kCFPreferencesAnyHost);
    }
    if (plan.sync_backedup) {
        Boolean saved = CFPreferencesSynchronize(backedup, kCFPreferencesCurrentUser, kCFPreferencesAnyHost);
        fprintf(stderr, "Zizhan keyboard18: assistant session language default saved=%u\n", (unsigned)saved);
    }
}

static void wake_home(void *unused)
{
    (void)unused;
    id screen=((id(*)(id,SEL))objc_msgSend)((id)objc_lookUpClass("UIScreen"),sel_registerName("mainScreen"));
    if(screen) {
        CGRect native=((CGRect(*)(id,SEL))objc_msgSend)(screen,sel_registerName("nativeBounds"));
        CGRect logical=((CGRect(*)(id,SEL))objc_msgSend)(screen,sel_registerName("bounds"));
        double scale=((double(*)(id,SEL))objc_msgSend)(screen,sel_registerName("scale"));
        double nativeScale=((double(*)(id,SEL))objc_msgSend)(screen,sel_registerName("nativeScale"));
        fprintf(stderr,"Pong UI18: screen native=%.0fx%.0f logical=%.2fx%.2f scale=%.2f nativeScale=%.2f\n",
            native.size.width,native.size.height,logical.size.width,logical.size.height,scale,nativeScale);
    }
    id backlight=singleton("SBBacklightController"),lock=singleton("SBLockScreenManager");
    SEL hold=sel_registerName("preventIdleSleepForNumberOfSeconds:");
    if(backlight && method_abi(class_getInstanceMethod(object_getClass(backlight),hold),"v",1,"f"))
        ((void(*)(id,SEL,float))objc_msgSend)(backlight,hold,300.0f);
    SEL wake=sel_registerName("turnOnScreenFullyWithBacklightSource:");
    if(backlight && method_abi(class_getInstanceMethod(object_getClass(backlight),wake),"v",1,"q"))
        ((void(*)(id,SEL,long long))objc_msgSend)(backlight,wake,0);
    SEL locked=sel_registerName("isUILocked"),unlock=sel_registerName("unlockUIFromSource:withOptions:");
    if(lock && method_abi(class_getInstanceMethod(object_getClass(lock),locked),"Bc",0,"") &&
       ((BOOL(*)(id,SEL))objc_msgSend)(lock,locked) &&
       method_abi(class_getInstanceMethod(object_getClass(lock),unlock),"Bc",2,"i@")) {
        BOOL accepted=((BOOL(*)(id,SEL,int,id))objc_msgSend)(lock,unlock,24,nil);
        fprintf(stderr,"Pong UI18: native home request accepted=%d\n",accepted);
    }
    fprintf(stderr,"Pong UI18: main queue wake completed backlight=%d lockscreen=%d\n",backlight!=nil,lock!=nil);
}

/* Value of boot-arg KEY=<value> (KEY includes the '='), copied into out; false when absent. */
static bool boot_value(const char *key,char *out,size_t size)
{
    const char *args=boot_args();
    if(!args)return false;
    for(const char *p=args;(p=strstr(p,key));p++) {
        if(p!=args && p[-1]!=' ' && p[-1]!='\t')continue;
        p+=strlen(key);size_t n=strcspn(p," \t");
        if(n>=size)n=size-1;
        memcpy(out,p,n);out[n]='\0';return true;
    }
    return false;
}

/* Boot-arg pong_url=<s>: <s> seconds after SpringBoard starts, open Settings at pane pong_pane (default BATTERY_USAGE) without a
 * finger, so an unattended round can sample the pane (11-01 v6: Settings > Battery hangs its main thread). The open goes
 * through lsd/FrontBoard back to SpringBoard, so it is sent from a global queue, never SpringBoard's main queue. */
static void open_pane(void *unused)
{
    (void)unused;
    char pane[64]="BATTERY_USAGE",url[96];
    (void)boot_value("pong_pane=",pane,sizeof(pane));
    // One-letter aliases: the kernel command line has a few bytes left (11-01 v10: Battery Health kept spinning).
    if(!strcmp(pane,"H"))snprintf(pane,sizeof(pane),"BATTERY_USAGE&path=BATTERY_HEALTH");
    snprintf(url,sizeof(url),"prefs:root=%s",pane);
    Class workspace=objc_lookUpClass("LSApplicationWorkspace");
    SEL open=sel_registerName("openSensitiveURL:withOptions:");
    id ws=workspace?((id(*)(id,SEL))objc_msgSend)((id)workspace,sel_registerName("defaultWorkspace")):nil;
    CFURLRef target=CFURLCreateWithBytes(NULL,(const UInt8 *)url,strlen(url),kCFStringEncodingUTF8,NULL);
    BOOL accepted=NO;
    if(ws && target && ((BOOL(*)(id,SEL,SEL))objc_msgSend)(ws,sel_registerName("respondsToSelector:"),open))
        accepted=((BOOL(*)(id,SEL,id,id))objc_msgSend)(ws,open,(id)target,nil);
    fprintf(stderr,"Pong UI18: open %s accepted=%d (workspace %d)\n",url,accepted,ws!=nil);
    if(target)CFRelease(target);
}

/* Boot-arg pong_open=<url>: open that URL after SpringBoard starts. An https
 * URL opens Safari, so an unattended round can load a real page without
 * tapping a home-screen icon whose position it would otherwise have to guess.
 * The value cannot contain spaces (boot arguments are space separated). */
static char pending_open_url[256];
static unsigned pending_bundle_retries;
/* LaunchServices URL opening goes through lsd -> FrontBoard -> back to
 * SpringBoard's main run loop. Calling LSApplicationWorkspace synchronously on
 * SpringBoard's main queue self-deadlocks until XPC times out (~10 s, ok=0).
 * Run the LSApplicationWorkspace calls on a global queue (matching open_pane),
 * and only fall back to async UIApplication openURL:options:completionHandler:
 * on the main queue if LaunchServices rejects the URL. */
static void open_url_bg(void *ctx)
{
    char *url=(char *)ctx;
    if(!url || !url[0]) {
        free(url);
        return;
    }
    /* DU-474/DU-476: Strip optional "url:" wrapper before an explicit URI scheme
     * so callers passing either "scheme://..." or "url:scheme://..." succeed cleanly. */
    const char *eff_url = url;
    if (!strncmp(url, "url:", 4u) && strstr(url + 4, "://") != NULL) {
        eff_url = url + 4;
    }
    Class workspace=objc_lookUpClass("LSApplicationWorkspace");
    id ws=workspace?((id(*)(id,SEL))objc_msgSend)((id)workspace,sel_registerName("defaultWorkspace")):nil;
    CFURLRef target=CFURLCreateWithBytes(NULL,(const UInt8 *)eff_url,(CFIndex)strlen(eff_url),kCFStringEncodingUTF8,NULL);
    BOOL accepted=NO;
    SEL open=sel_registerName("openSensitiveURL:withOptions:");
    Method openMethod=ws?class_getInstanceMethod(object_getClass(ws),open):NULL;
    fprintf(stderr,"Pong UI18: URL workspace ABI %s\n",openMethod?method_getTypeEncoding(openMethod):"unavailable");
    if(ws && target && ((BOOL(*)(id,SEL,SEL))objc_msgSend)(ws,sel_registerName("respondsToSelector:"),open)) {
        accepted=((BOOL(*)(id,SEL,id,id))objc_msgSend)(ws,open,(id)target,nil);
    }
    fprintf(stderr,"Pong UI18: open-sensitive %s ok=%d (workspace %d bg=1)\n",url,accepted,ws!=nil);
    if(!accepted && ws && target) {
        SEL plain=sel_registerName("openURL:withOptions:");
        if(((BOOL(*)(id,SEL,SEL))objc_msgSend)(ws,sel_registerName("respondsToSelector:"),plain)) {
            accepted=((BOOL(*)(id,SEL,id,id))objc_msgSend)(ws,plain,(id)target,nil);
        }
        fprintf(stderr,"Pong UI18: open-plain %s ok=%d (bg=1)\n",url,accepted);
    }
    if(!accepted && target) {
        CFRetain(target);
        char *url_main=strdup(url);
        dispatch_async(dispatch_get_main_queue(),^{
            Class uiAppCls=objc_lookUpClass("UIApplication");
            id sb=uiAppCls?((id(*)(Class,SEL))objc_msgSend)(uiAppCls,sel_registerName("sharedApplication")):nil;
            SEL sOpen=sel_registerName("openURL:options:completionHandler:");
            SEL sAppOpen=sel_registerName("applicationOpenURL:");
            Class dictCls=objc_lookUpClass("NSDictionary");
            id emptyOpts=dictCls?((id(*)(Class,SEL))objc_msgSend)(dictCls,sel_registerName("dictionary")):nil;
            if(sb && ((BOOL(*)(id,SEL,SEL))objc_msgSend)(sb,sel_registerName("respondsToSelector:"),sAppOpen)) {
                ((void(*)(id,SEL,id))objc_msgSend)(sb,sAppOpen,(id)target);
                fprintf(stderr,"Pong UI18: open-sb-app %s dispatched\n",url_main?url_main:"");
            } else if(sb && emptyOpts && ((BOOL(*)(id,SEL,SEL))objc_msgSend)(sb,sel_registerName("respondsToSelector:"),sOpen)) {
                char *cb_url=url_main?strdup(url_main):NULL;
                void (^cb)(BOOL)=^(BOOL ok){
                    fprintf(stderr,"Pong UI18: open-uiapp %s ok=%d\n",cb_url?cb_url:"",(int)ok);
                    free(cb_url);
                };
                ((void(*)(id,SEL,id,id,id))objc_msgSend)(sb,sOpen,(id)target,emptyOpts,(id)cb);
            }
            CFRelease(target);
            free(url_main);
        });
    }
    if(target) {
        CFRelease(target);
    }
    free(url);
}

static void open_url_on_main(void *unused)
{
    (void)unused;
    if(!pending_open_url[0]) {
        return;
    }
    if(!strncmp(pending_open_url,"bundle:",7) && pending_open_url[7]) {
        CFStringRef identifier=CFStringCreateWithCString(NULL,pending_open_url+7,kCFStringEncodingUTF8);
        BOOL ok=NO;
        if(identifier) {
            Class uiAppCls=objc_lookUpClass("UIApplication");
            id sb=uiAppCls?((id(*)(Class,SEL))objc_msgSend)(uiAppCls,sel_registerName("sharedApplication")):nil;
            SEL sLaunch=sel_registerName("launchApplicationWithIdentifier:suspended:");
            if(sb && ((BOOL(*)(id,SEL,SEL))objc_msgSend)(sb,sel_registerName("respondsToSelector:"),sLaunch)) {
                ok=((BOOL(*)(id,SEL,id,BOOL))objc_msgSend)(sb,sLaunch,(id)identifier,NO);
            }
        }
        if(!ok && pending_bundle_retries<2) {
            pending_bundle_retries++;
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,6*NSEC_PER_SEC),dispatch_get_main_queue(),NULL,open_url_on_main);
        }
        fprintf(stderr,"Pong UI18: open-bundle %s returned=%d retry=%u (direct=1)\n",
            pending_open_url+7,(int)ok,pending_bundle_retries);
        if(identifier) {
            CFRelease(identifier);
        }
        return;
    }
    char *copy=strdup(pending_open_url);
    if(copy) {
        dispatch_async_f(dispatch_get_global_queue(QOS_CLASS_DEFAULT,0),copy,open_url_bg);
    }
}
static void open_pending_url(void *unused)
{
    (void)unused;
    pending_bundle_retries=0;
    dispatch_async_f(dispatch_get_main_queue(),NULL,open_url_on_main);
}

static bool zizhan_boot_uint_nonzero(const char *key_eq)
{
    char vbuf[24]={0};
    if(!boot_value(key_eq,vbuf,sizeof(vbuf)) || !vbuf[0]) {
        return false;
    }
    char *end=NULL;
    unsigned long long v=strtoull(vbuf,&end,0);
    return end!=vbuf && *end=='\0' && v!=0ull;
}

static void zizhan_log_orient_status(const char *tag);
static void zizhan_log_cc_status(const char *tag);
static void zizhan_debugd_sb_handle_cmd(void)
{
    int dfd=open(ZIZHAN_DBG_CMD_DIR,O_RDONLY|O_DIRECTORY|O_NOFOLLOW);
    if(dfd<0) {
        return;
    }
    int fd=openat(dfd,ZIZHAN_DBG_CMD_NAME,O_RDONLY|O_NOFOLLOW);
    if(fd<0) {
        close(dfd);
        return;
    }
    char cmd[240]={0};
    ssize_t n=read(fd,cmd,sizeof(cmd)-1);
    close(fd);
    (void)unlinkat(dfd,ZIZHAN_DBG_CMD_NAME,0);
    close(dfd);
    if(n<=0) {
        return;
    }
    while(n>0 && (cmd[n-1]=='\n' || cmd[n-1]=='\r' || cmd[n-1]==' ')) {
        cmd[--n]='\0';
    }
    if(!cmd[0]) {
        return;
    }
    if(!strcmp(cmd,"wake") || !strcmp(cmd,"unlock")) {
        wake_home(NULL);
        return;
    }
    if(!strcmp(cmd,"orient-status")) {
        zizhan_log_orient_status("orient-status");
        return;
    }
    if(!strcmp(cmd,"cc-status")) {
        zizhan_log_cc_status("cc-status");
        return;
    }
    pending_bundle_retries=0;
    if(!strncmp(cmd,"pane:",5) && cmd[5]) {
        snprintf(pending_open_url,sizeof(pending_open_url),"prefs:root=%s",cmd+5);
    } else {
        snprintf(pending_open_url,sizeof(pending_open_url),"%s",cmd);
    }
    open_url_on_main(NULL);
}

static bool own_directory(const char *path)
{
    if(mkdir(path,0700) && errno!=EEXIST)return false;
    struct stat st;
    return lstat(path,&st)==0 && S_ISDIR(st.st_mode) && st.st_uid==geteuid();
}

static id installation_library(id self,SEL selector)
{ (void)self;(void)selector;return (id)installd_library; }

static id plugin_state_container(id self,SEL selector)
{ (void)self;(void)selector;return (id)pluginkit_container; }

/* The services20 exception stack ends at 22H374's
 * -[PKDAnnotationStore containerURL] + 0xd8: its class-10 com.apple.pkd
 * query fails with error 52. Give this daemon's annotation store a real
 * directory on Data. Keep the stock database filename, serialization,
 * extension discovery and app container/security providers unchanged.
 * A system or mobile instance uses its own UID-owned home, never another
 * user's container. An unavailable directory retains the native failure.
 */
static void pluginkit_directory(void)
{
    if(!pluginkit_process || pluginkit_directory_attempted)return;
    const uid_t uid=geteuid();
    if(uid!=0 && uid!=501)return;
    Class cls=objc_lookUpClass("PKDAnnotationStore");
    Method method=cls?class_getInstanceMethod(cls,sel_registerName("containerURL")):NULL;
    if(!method_abi(method,"@",0,""))return;
    pluginkit_directory_attempted=true;
    const char *home=uid==0?"/private/var/root/Library":"/private/var/mobile/Library";
    char parent[128],path[160];
    snprintf(parent,sizeof(parent),"%s/Pong",home);
    snprintf(path,sizeof(path),"%s/PlugInKit",parent);
    if(!own_directory(home) || !own_directory(parent) || !own_directory(path)) {
        fprintf(stderr,"Pong PK18: annotation directory unavailable uid=%u errno=%d\n",uid,errno);
        return;
    }
    pluginkit_container=CFURLCreateFromFileSystemRepresentation(NULL,
        (const UInt8 *)path,strlen(path),true);
    if(!pluginkit_container)return;
    method_setImplementation(method,(IMP)plugin_state_container);
    fprintf(stderr,"Pong PK18: native annotations use %s uid=%u\n",path,uid);
}

/* 22H374 InstalledContentLibrary's daemonUserDataLibraryDirectory queries
 * class-10 com.apple.installd with a persona, and fatally terminates when
 * the query fails. Use the actual _installd home from this build's passwd
 * on our single-user Data. Its original currentUserDataDirectory and
 * currentUserCachesDirectory append MobileInstallation and Caches to this
 * NSURL. Keep all installation, signature and app-container operations.
 * Resolve the Objective-C method at runtime; never write private ivars or
 * reuse the iOS16 framework's addresses.
 */
static void installd_directory(void)
{
    if(!installd_process || installd_directory_installed || geteuid()!=33)return;
    Class cls=objc_lookUpClass("MIDaemonConfiguration");
    Method method=cls?class_getInstanceMethod(cls,
        sel_registerName("daemonUserDataLibraryDirectory")):NULL;
    if(!method_abi(method,"@",0,""))return;
    const char *dirs[]={"/private/var/installd","/private/var/installd/Library",
        "/private/var/installd/Library/MobileInstallation",
        "/private/var/installd/Library/Caches"};
    for(unsigned i=0;i<sizeof(dirs)/sizeof(dirs[0]);i++) {
        if(!own_directory(dirs[i])) {
            fprintf(stderr,"Pong MI18: daemon directory unavailable %s errno=%d\n",dirs[i],errno);
            return;
        }
    }
    installd_library=CFURLCreateFromFileSystemRepresentation(NULL,
        (const UInt8 *)dirs[1],strlen(dirs[1]),true);
    if(!installd_library)return;
    method_setImplementation(method,(IMP)installation_library);
    installd_directory_installed=true;
    fprintf(stderr,"Pong MI18: native installd uses writable _installd Library\n");
}

/* Track 2 (APP-02): Allow decrypted (cryptid == 0) Ad-hoc / self-signed 4K & 16K third-party IPAs
 * through installd's MICodeSigningVerifier while preserving clean rejection of FairPlay-encrypted
 * (cryptid != 0) App Store binaries. Opt-out via boot-arg zizhan_ipa_install=0. */
static bool installd_codesign_installed;
static IMP mi_perform_val_original;
static IMP mi_validate_copy_original;

static int zizhan_mi_inspect_url(id url, ZizhanMachoReport *rep, id *ent_dict_out)
{
    if(!url)return ZIZHAN_IPA_ERR_ARGS;
    UInt8 pbuf[1024]={0};
    if(!CFURLGetFileSystemRepresentation((CFURLRef)url,true,pbuf,sizeof(pbuf)-1))return ZIZHAN_IPA_ERR_ARGS;
    struct stat st;
    if(lstat((const char *)pbuf,&st)!=0)return ZIZHAN_IPA_ERR_ARGS;
    char exec_path[1024]={0};
    if(S_ISDIR(st.st_mode)) {
        /* Bundle directory: read Info.plist CFBundleExecutable */
        char plist_path[1024];
        snprintf(plist_path,sizeof(plist_path),"%s/Info.plist",(const char *)pbuf);
        Class dict_cls=objc_lookUpClass("NSDictionary"),str_cls=objc_lookUpClass("NSString");
        id pstr=str_cls?((id(*)(Class,SEL,const char *))objc_msgSend)(str_cls,sel_registerName("stringWithUTF8String:"),plist_path):nil;
        id info=(dict_cls && pstr)?((id(*)(Class,SEL,id))objc_msgSend)(dict_cls,sel_registerName("dictionaryWithContentsOfFile:"),pstr):nil;
        id exe=info?((id(*)(id,SEL,id))objc_msgSend)(info,sel_registerName("objectForKey:"),(id)CFSTR("CFBundleExecutable")):nil;
        const char *ename=exe?((const char *(*)(id,SEL))objc_msgSend)(exe,sel_registerName("UTF8String")):NULL;
        if(!ename || !ename[0])return ZIZHAN_IPA_ERR_NOT_MACHO;
        snprintf(exec_path,sizeof(exec_path),"%s/%s",(const char *)pbuf,ename);
    } else {
        snprintf(exec_path,sizeof(exec_path),"%s",(const char *)pbuf);
    }
    int fd=open(exec_path,O_RDONLY);
    if(fd<0)return ZIZHAN_IPA_ERR_ARGS;
    struct stat est;
    if(fstat(fd,&est)!=0 || est.st_size<64 || est.st_size>(512LL<<20)){close(fd);return ZIZHAN_IPA_ERR_TRUNCATED;}
    size_t sz=(size_t)est.st_size;
    uint8_t *buf=(uint8_t *)malloc(sz);
    if(!buf){close(fd);return ZIZHAN_IPA_ERR_ARGS;}
    size_t off=0;
    while(off<sz) {
        ssize_t r=read(fd,buf+off,sz-off);
        if(r<=0)break;
        off+=(size_t)r;
    }
    close(fd);
    if(off!=sz){free(buf);return ZIZHAN_IPA_ERR_TRUNCATED;}
    int rc=zizhan_macho_inspect(buf,sz,rep);
    if(rc==ZIZHAN_IPA_OK && ent_dict_out && rep->entitlements_len>0 &&
       (uint64_t)rep->entitlements_off+rep->entitlements_len<=sz) {
        CFDataRef edata=CFDataCreate(NULL,buf+rep->entitlements_off,(CFIndex)rep->entitlements_len);
        if(edata) {
            CFPropertyListRef plist=CFPropertyListCreateWithData(NULL,edata,kCFPropertyListImmutable,NULL,NULL);
            if(plist) {
                if(CFGetTypeID(plist)==CFDictionaryGetTypeID())
                    *ent_dict_out=((id(*)(id,SEL))objc_msgSend)((id)plist,sel_registerName("autorelease"));
                else
                    CFRelease(plist);
            }
            CFRelease(edata);
        }
    }
    free(buf);
    return rc;
}

static BOOL zizhan_mi_perform_validation(id self,SEL selector,id *error)
{
    SEL s_bundle=sel_registerName("bundle"),s_exe=sel_registerName("executableURL");
    id bundle=((BOOL(*)(id,SEL,SEL))objc_msgSend)(self,sel_registerName("respondsToSelector:"),s_bundle)?
        ((id(*)(id,SEL))objc_msgSend)(self,s_bundle):nil;
    id exe_url=(bundle && ((BOOL(*)(id,SEL,SEL))objc_msgSend)(bundle,sel_registerName("respondsToSelector:"),s_exe))?
        ((id(*)(id,SEL))objc_msgSend)(bundle,s_exe):nil;
    ZizhanMachoReport rep;
    int rc=zizhan_mi_inspect_url(exe_url,&rep,NULL);
    if(rc==ZIZHAN_IPA_ERR_FAIRPLAY_ENCRYPTED) {
        fprintf(stderr,"Zizhan MI18: REJECT FairPlay encrypted Mach-O cryptid=%u\n",rep.cryptid);
        return ((BOOL(*)(id,SEL,id *))mi_perform_val_original)(self,selector,error);
    }
    if(rc==ZIZHAN_IPA_OK) {
        const char *yes_sels[]={"setAllowAdhocSigning:","setSkipProfileIDValidation:"};
        const char *no_sels[]={"setPerformOnlineAuthorization:","setVerifyTrustCachePresence:","setValidateResources:"};
        for(unsigned i=0;i<2;i++) {
            SEL s=sel_registerName(yes_sels[i]);
            if(((BOOL(*)(id,SEL,SEL))objc_msgSend)(self,sel_registerName("respondsToSelector:"),s))
                ((void(*)(id,SEL,BOOL))objc_msgSend)(self,s,YES);
        }
        for(unsigned i=0;i<3;i++) {
            SEL s=sel_registerName(no_sels[i]);
            if(((BOOL(*)(id,SEL,SEL))objc_msgSend)(self,sel_registerName("respondsToSelector:"),s))
                ((void(*)(id,SEL,BOOL))objc_msgSend)(self,s,NO);
        }
    }
    return ((BOOL(*)(id,SEL,id *))mi_perform_val_original)(self,selector,error);
}

static id zizhan_mi_validate_and_copy(id cls,SEL selector,id url,id options,id *error)
{
    ZizhanMachoReport rep;
    id ent_dict=nil;
    int rc=zizhan_mi_inspect_url(url,&rep,&ent_dict);
    if(rc==ZIZHAN_IPA_ERR_FAIRPLAY_ENCRYPTED) {
        return ((id(*)(id,SEL,id,id,id *))mi_validate_copy_original)(cls,selector,url,options,error);
    }
    id res=((id(*)(id,SEL,id,id,id *))mi_validate_copy_original)(cls,selector,url,options,error);
    if(rc!=ZIZHAN_IPA_OK)return res;

    const CFStringRef *k_cdhash=dlsym(RTLD_DEFAULT,"kMISValidationInfoCdHash");
    const CFStringRef *k_sigid=dlsym(RTLD_DEFAULT,"kMISValidationInfoSigningID");
    const CFStringRef *k_stype=dlsym(RTLD_DEFAULT,"kMISValidationInfoSignerType");
    const CFStringRef *k_ents=dlsym(RTLD_DEFAULT,"kMISValidationInfoEntitlements");
    const CFStringRef *k_native=dlsym(RTLD_DEFAULT,"kMISValidationInfoIsNativeForPlatform");

    CFMutableDictionaryRef info=res?
        CFDictionaryCreateMutableCopy(NULL,0,(CFDictionaryRef)res):
        CFDictionaryCreateMutable(NULL,8,&kCFTypeDictionaryKeyCallBacks,&kCFTypeDictionaryValueCallBacks);
    if(!info)return res;

    const char *sid=rep.signing_id[0]?rep.signing_id:"com.zizhan.adhoc";
    if(!res) {
        CFDataRef cdh=CFDataCreate(NULL,rep.cdhash,20);
        if(cdh && k_cdhash && *k_cdhash)CFDictionarySetValue(info,*k_cdhash,cdh);
        if(cdh)CFRelease(cdh);

        CFStringRef sref=CFStringCreateWithCString(NULL,sid,kCFStringEncodingUTF8);
        if(sref && k_sigid && *k_sigid)CFDictionarySetValue(info,*k_sigid,sref);
        if(sref)CFRelease(sref);

        /* 22H374 libmis: 1 -> MICodeSignerTypeAdHoc(1); 6 maps to LocalSigningKey(5) which requires app-management-domain. */
        int stype=1;
        CFNumberRef ntype=CFNumberCreate(NULL,kCFNumberIntType,&stype);
        if(ntype && k_stype && *k_stype)CFDictionarySetValue(info,*k_stype,ntype);
        if(ntype)CFRelease(ntype);

        if(k_native && *k_native)CFDictionarySetValue(info,*k_native,kCFBooleanTrue);
    }

    /* Ensure every decrypted Ad-hoc bundle carries application-identifier so installd accepts bare codesign -s - IPAs */
    if(k_ents && *k_ents) {
        CFDictionaryRef cur_ents=(CFDictionaryRef)CFDictionaryGetValue(info,*k_ents);
        if(!cur_ents && ent_dict)cur_ents=(CFDictionaryRef)ent_dict;
        CFMutableDictionaryRef ments=cur_ents?
            CFDictionaryCreateMutableCopy(NULL,0,cur_ents):
            CFDictionaryCreateMutable(NULL,4,&kCFTypeDictionaryKeyCallBacks,&kCFTypeDictionaryValueCallBacks);
        if(ments) {
            if(!CFDictionaryGetValue(ments,CFSTR("application-identifier"))) {
                char appid[320];
                snprintf(appid,sizeof(appid),"ZIZHAN0000.%s",sid);
                CFStringRef aref=CFStringCreateWithCString(NULL,appid,kCFStringEncodingUTF8);
                if(aref){CFDictionarySetValue(ments,CFSTR("application-identifier"),aref);CFRelease(aref);}
            }
            if(!CFDictionaryGetValue(ments,CFSTR("keychain-access-groups"))) {
                const void *kag[2]={CFSTR("ZIZHAN0000.*"),CFSTR("*")};
                CFArrayRef arr=CFArrayCreate(NULL,kag,2,&kCFTypeArrayCallBacks);
                if(arr){CFDictionarySetValue(ments,CFSTR("keychain-access-groups"),arr);CFRelease(arr);}
            }
            if(!CFDictionaryGetValue(ments,CFSTR("com.apple.security.application-groups"))) {
                const void *ag[1]={CFSTR("group.com.zizhan.shared")};
                CFArrayRef arr=CFArrayCreate(NULL,ag,1,&kCFTypeArrayCallBacks);
                if(arr){CFDictionarySetValue(ments,CFSTR("com.apple.security.application-groups"),arr);CFRelease(arr);}
            }
            CFDictionarySetValue(info,*k_ents,ments);
            CFRelease(ments);
        }
    }

    if(!res && error)*error=nil;
    fprintf(stderr,"Zizhan MI18: validated decrypted Mach-O id=%s page_bytes=%u orig_ok=%d\n",sid,rep.cd_page_bytes,res!=nil);
    return ((id(*)(id,SEL))objc_msgSend)((id)info,sel_registerName("autorelease"));
}

static void installd_codesign_policy(void)
{
    if(!installd_process || installd_codesign_installed || boot_option("zizhan_ipa_install=0"))return;
    Class cls=objc_lookUpClass("MICodeSigningVerifier");
    if(!cls)return;
    Method m_perf=class_getInstanceMethod(cls,sel_registerName("performValidationWithError:"));
    Method m_copy=class_getClassMethod(cls,sel_registerName("_validateSignatureAndCopyInfoForURL:withOptions:error:"));
    if(!m_perf || !m_copy)return;
    mi_perform_val_original=method_setImplementation(m_perf,(IMP)zizhan_mi_perform_validation);
    mi_validate_copy_original=method_setImplementation(m_copy,(IMP)zizhan_mi_validate_and_copy);
    installd_codesign_installed=mi_perform_val_original!=NULL && mi_validate_copy_original!=NULL;
    fprintf(stderr,"Zizhan MI18: decrypted 4K/16K IPA MICodeSigningVerifier hook=%d\n",(int)installd_codesign_installed);
}

static id ls_directory(id self,SEL selector)
{
    (void)self;
    if(selector==sel_registerName("systemContainerBaseURL"))return (id)ls_base;
    if(selector==sel_registerName("systemContainerURL"))return (id)ls_system;
    if(selector==sel_registerName("systemGroupContainerURL"))return (id)ls_shared;
    return (id)ls_user;
}

/* 22H374 databaseContainerURL selects userContainerURL for an ordinary lsd.
 * LS_DATABASE_DIR covers only __LSDefaultsBaseSystemContainerURL, so it
 * cannot avoid userContainerURL's class-10 persona query -> abort path.
 * Apply the port's single-user storage policy to this server's own state,
 * preserving the original database/schema, app containers and XPC methods.
 * These are real directories, not successful replies from a fake MCM daemon.
 */
static void zizhan_purge_csstore_tree(const char *root, unsigned depth)
{
    if(depth>4)return;
    DIR *d=opendir(root);
    if(!d)return;
    struct dirent *de;
    while((de=readdir(d))!=NULL) {
        if(!strcmp(de->d_name,".") || !strcmp(de->d_name,".."))continue;
        char sub[512];
        snprintf(sub,sizeof(sub),"%s/%s",root,de->d_name);
        struct stat st;
        if(lstat(sub,&st)!=0)continue;
        if(S_ISDIR(st.st_mode)) {
            zizhan_purge_csstore_tree(sub,depth+1);
        } else if(strstr(de->d_name,".csstore") || strstr(de->d_name,"com.apple.LaunchServices")) {
            (void)unlink(sub);
        }
    }
    closedir(d);
}

static void launchservices_directories(void)
{
    if(!launchservices_process || launchservices_installed || geteuid()!=501)return;
    Class cls=objc_lookUpClass("_LSDefaults");
    const char *names[]={"systemContainerBaseURL","systemContainerURL",
        "userContainerURL","systemGroupContainerURL"};
    Method methods[4];
    for(unsigned i=0;i<4;i++) {
        methods[i]=cls?class_getInstanceMethod(cls,sel_registerName(names[i])):NULL;
        if(!method_abi(methods[i],"@",0,""))return;
    }
    const char *dirs[]={
        "/private/var/mobile/Library/Pong",
        "/private/var/mobile/Library/Pong/LaunchServices",
        "/private/var/mobile/Library/Pong/LaunchServices/Library",
        "/private/var/mobile/Library/Pong/LaunchServices/Library/Caches",
        "/private/var/mobile/Library/Pong/LaunchServices/User",
        "/private/var/mobile/Library/Pong/LaunchServices/User/Library",
        "/private/var/mobile/Library/Pong/LaunchServices/User/Library/Caches",
        "/private/var/mobile/Library/Pong/LaunchServices/Shared",
        "/private/var/mobile/Library/Pong/LaunchServices/Shared/Library",
        "/private/var/mobile/Library/Pong/LaunchServices/Shared/Library/Caches"
    };
    for(unsigned i=0;i<sizeof(dirs)/sizeof(dirs[0]);i++) {
        if(!own_directory(dirs[i])) {
            fprintf(stderr,"Pong LS18: writable directory unavailable %s errno=%d\n",dirs[i],errno);
            return;
        }
    }
    /* One-shot LaunchServices cache refresh when ZizhanBootstrap.app v4 replaces ZizhanInstaller.app in /Applications */
    struct stat ist,mst;
    const char *stamp="/private/var/mobile/Library/Pong/LaunchServices/.zizhan_installer_v4";
    if(stat("/Applications/ZizhanBootstrap.app/Info.plist",&ist)==0 && stat(stamp,&mst)!=0) {
        zizhan_purge_csstore_tree("/private/var/mobile/Library/Pong/LaunchServices",0);
        int sfd=open(stamp,O_CREAT|O_WRONLY|O_TRUNC,0600);
        if(sfd>=0){(void)write(sfd,"1\n",2);close(sfd);}
        fprintf(stderr,"Pong LS18: purged stale csstore to index ZizhanBootstrap.app and Customer IPA apps\n");
    }
    const char *paths[]={dirs[1],dirs[3],dirs[6],dirs[9]};
    CFURLRef urls[4]={0};
    for(unsigned i=0;i<4;i++) {
        urls[i]=CFURLCreateFromFileSystemRepresentation(NULL,(const UInt8 *)paths[i],strlen(paths[i]),true);
        if(!urls[i]) {
            for(unsigned j=0;j<i;j++)CFRelease(urls[j]);
            return;
        }
    }
    ls_base=urls[0];ls_system=urls[1];ls_user=urls[2];ls_shared=urls[3];
    for(unsigned i=0;i<4;i++)method_setImplementation(methods[i],(IMP)ls_directory);
    launchservices_installed=true;
    fprintf(stderr,"Pong LS18: native lsd database uses writable single-user paths\n");
}

/* Keep the real fatal signal. Retain bounded frames because ReportCrash's
 * osanalytics backend is absent in this port; never resume after SIGABRT. */
static void lsd_abort(int number,siginfo_t *info,void *saved)
{
    (void)info;
    ucontext_t *context=saved;
    char line[160];uint64_t fp=0;
    if(context && context->uc_mcontext) {
        int n=snprintf(line,sizeof(line),"Pong LS18: fatal signal=%d pc=%llx lr=%llx\n",
            number,(unsigned long long)context->uc_mcontext->__ss.__pc,
            (unsigned long long)context->uc_mcontext->__ss.__lr);
        if(n>0)(void)write(2,line,(size_t)n<sizeof(line)?(size_t)n:sizeof(line)-1);
        fp=context->uc_mcontext->__ss.__fp;
    }
    for(unsigned i=0;i<12 && fp>=0x100000000ULL && !(fp&15);i++) {
        uint64_t frame[2];vm_size_t size=0;
        if(vm_read_overwrite(mach_task_self(),(vm_address_t)fp,sizeof(frame),
            (vm_address_t)frame,&size)!=KERN_SUCCESS || size!=sizeof(frame))break;
        int n=snprintf(line,sizeof(line),"Pong LS18: fatal frame[%u]=%llx\n",i,(unsigned long long)frame[1]);
        if(n>0)(void)write(2,line,(size_t)n<sizeof(line)?(size_t)n:sizeof(line)-1);
        if(frame[0]<=fp || frame[0]-fp>0x100000)break;
        fp=frame[0];
    }
    signal(number,SIG_DFL);raise(number);
}
static void backboard_fatal(int number,siginfo_t *info,void *saved)
{
    (void)info;
    ucontext_t *context=saved;
    char line[180];uint64_t fp=0;
    if(context && context->uc_mcontext) {
        int n=snprintf(line,sizeof line,"Pong BB18: fatal signal=%d pc=%llx lr=%llx\n",number,
            (unsigned long long)context->uc_mcontext->__ss.__pc,(unsigned long long)context->uc_mcontext->__ss.__lr);
        if(n>0)(void)write(2,line,(size_t)n<sizeof line?(size_t)n:sizeof line-1);
        fp=context->uc_mcontext->__ss.__fp;
    }
    for(unsigned i=0;i<12 && fp>=0x100000000ULL && !(fp&15);i++) {
        uint64_t frame[2];vm_size_t size=0;
        if(vm_read_overwrite(mach_task_self(),(vm_address_t)fp,sizeof frame,(vm_address_t)frame,&size)!=KERN_SUCCESS || size!=sizeof frame)break;
        int n=snprintf(line,sizeof line,"Pong BB18: fatal frame[%u]=%llx\n",i,(unsigned long long)frame[1]);
        if(n>0)(void)write(2,line,(size_t)n<sizeof line?(size_t)n:sizeof line-1);
        if(frame[0]<=fp || frame[0]-fp>0x100000)break;
        fp=frame[0];
    }
    signal(number,SIG_DFL);raise(number);
}


/* Preserve the actual PosterBoard fatal signal and a small persistent stack.
 * The restored catalog and eligibility policy are the functional changes;
 * this retains a usable cause if the native 22H374 renderer still rejects it.
 */
static int poster_log=-1;
static bool poster_directory_installed;
static CFURLRef poster_data_root,poster_legacy_root;
static IMP poster_base_original,poster_store_original;
static IMP poster_database_original;
static IMP poster_resource_original,poster_resource_tree_original,poster_resource_update_original;

/* The Pong Data volume is ordinary unencrypted APFS. Its real inode class
 * is 0 and it does not advertise MNT_CPROTECT. It cannot persist a class-D
 * encryption policy. Adapt PosterBoard's expected attributes to that volume
 * capability instead of claiming a successful protection class transition.
 * Reachability, POSIX access, directory checks and SQLite validation still
 * run in the original 22H374 methods. Encrypted volumes are untouched. */
static bool poster_unprotected_data(id url)
{
    UInt8 path[1024];
    if(!url || !CFURLGetFileSystemRepresentation((CFURLRef)url,true,path,sizeof(path)))return false;
    const char *p=(const char *)path;
    const char *roots[]={"/private/var/mobile/Library/Application Support/PRBPosterExtensionDataStore",
        "/var/mobile/Library/Application Support/PRBPosterExtensionDataStore",
        "/private/var/mobile/Library/Pong/PosterBoard", "/var/mobile/Library/Pong/PosterBoard"};
    bool scoped=false;
    for(unsigned i=0;i<sizeof(roots)/sizeof(roots[0]);i++) {
        size_t n=strlen(roots[i]);
        if(!strncmp(p,roots[i],n) && (!p[n] || p[n]=='/'))scoped=true;
    }
    struct stat st;struct statfs fs;
    if(!scoped || lstat(p,&st) || S_ISLNK(st.st_mode) || st.st_uid!=geteuid() ||
       statfs(p,&fs) || strcmp(fs.f_fstypename,"apfs") ||
       (strcmp(fs.f_mntonname,"/private/var") && strcmp(fs.f_mntonname,"/var")))return false;
    // Darwin24 bsd/sys/mount.h: MNT_CPROTECT = 0x00000080.
    return !(fs.f_flags&0x00000080u);
}
static CFMutableDictionaryRef poster_volume_resources(id url,id resources)
{
    const CFStringRef *key=dlsym(RTLD_DEFAULT,"NSURLFileProtectionKey");
    if(!resources || CFGetTypeID((CFTypeRef)resources)!=CFDictionaryGetTypeID() ||
       !key || !*key || !CFDictionaryContainsKey((CFDictionaryRef)resources,*key) ||
       !poster_unprotected_data(url))return NULL;
    CFMutableDictionaryRef actual=CFDictionaryCreateMutableCopy(NULL,0,(CFDictionaryRef)resources);
    if(actual)CFDictionaryRemoveValue(actual,*key);
    static unsigned reported;
    if(actual && __atomic_fetch_add(&reported,1,__ATOMIC_RELAXED)<3)
        fprintf(stderr,"Pong Poster18: native resource validation uses unencrypted Data capabilities\n");
    return actual;
}
static BOOL poster_resource_values(id self,SEL selector,id values,id *error)
{
    CFMutableDictionaryRef actual=poster_volume_resources(self,values);
    BOOL result=((BOOL(*)(id,SEL,id,id *))poster_resource_original)(self,selector,actual?(id)actual:values,error);
    if(actual)CFRelease(actual);
    return result;
}
static BOOL poster_resource_tree(id self,SEL selector,id values,id *nonconforming,id *error)
{
    CFMutableDictionaryRef actual=poster_volume_resources(self,values);
    BOOL result=((BOOL(*)(id,SEL,id,id *,id *))poster_resource_tree_original)(self,selector,actual?(id)actual:values,nonconforming,error);
    if(actual)CFRelease(actual);
    return result;
}
static BOOL poster_resource_update(id self,SEL selector,id values,id *error)
{
    CFMutableDictionaryRef actual=poster_volume_resources(self,values);
    BOOL result=((BOOL(*)(id,SEL,id,id *))poster_resource_update_original)(self,selector,actual?(id)actual:values,error);
    if(actual)CFRelease(actual);
    return result;
}
static void poster_volume_policy(void)
{
    if(poster_resource_original)return;
    Class cls=objc_lookUpClass("NSURL");
    Method single=cls?class_getInstanceMethod(cls,sel_registerName("pbf_URLIsReachableAndConformToResourceValues:error:")):NULL;
    Method tree=cls?class_getInstanceMethod(cls,sel_registerName("pbf_recursivelyValidateContentsAreReachableAndConformToResourceValues:URLsNotConformingToAttributes:error:")):NULL;
    Method update=cls?class_getInstanceMethod(cls,sel_registerName("pbf_recursivelyUpdateResourceValues:error:")):NULL;
    if(!method_abi(single,"Bc",2,"@^") || !method_abi(tree,"Bc",3,"@^^") || !method_abi(update,"Bc",2,"@^"))return;
    poster_resource_original=method_setImplementation(single,(IMP)poster_resource_values);
    poster_resource_tree_original=method_setImplementation(tree,(IMP)poster_resource_tree);
    poster_resource_update_original=method_setImplementation(update,(IMP)poster_resource_update);
}

/* The restore can leave a current-version directory without its database.
 * 22H374's option 1 validates/opens an existing database and does not create
 * it. Its native option 8 path opens SQLite read/write/create and runs the
 * matching schema setup. Use that path only for an absent Poster database
 * below a real mobile-owned Data directory; preserve every existing store.
 */
static id poster_database(id self,SEL selector,id url,unsigned long long options,id *error)
{
    UInt8 path[1024];
    if(options==1 && url && CFURLGetFileSystemRepresentation((CFURLRef)url,true,path,sizeof(path))) {
        const char *p=(const char *)path;
        const char *native="/private/var/mobile/Library/Application Support/PRBPosterExtensionDataStore/";
        const char *port="/private/var/mobile/Library/Pong/PosterBoard/";
        const char *native_alias="/var/mobile/Library/Application Support/PRBPosterExtensionDataStore/";
        const char *port_alias="/var/mobile/Library/Pong/PosterBoard/";
        bool own_path=!strncmp(p,native,strlen(native)) || !strncmp(p,port,strlen(port)) ||
            !strncmp(p,native_alias,strlen(native_alias)) || !strncmp(p,port_alias,strlen(port_alias));
        struct stat st;
        if(own_path && lstat(p,&st)!=0 && errno==ENOENT) {
            char parent[sizeof(path)];strlcpy(parent,p,sizeof(parent));
            char *slash=strrchr(parent,'/');if(slash)*slash=0;
            if(slash && lstat(parent,&st)==0 && S_ISDIR(st.st_mode) && st.st_uid==geteuid()) {
                options|=8;
                fprintf(stderr,"Pong Poster18: initialize absent database with native schema %s\n",p);
            }
        }
    }
    id result=((id(*)(id,SEL,id,unsigned long long,id *))poster_database_original)(self,selector,url,options,error);
    if(!result) {
        id text=error && *error?((id(*)(id,SEL))objc_msgSend)(*error,sel_registerName("description")):nil;
        char detail[768]={0};if(text)CFStringGetCString((CFStringRef)text,detail,sizeof(detail),kCFStringEncodingUTF8);
        fprintf(stderr,"Pong Poster18: native database initialization failed: %s errno=%d\n",detail,errno);
    }
    return result;
}

/* The 22H374 scene constructor requires the real PBF data store. Its
 * _baseDataStoreURL: can resolve an unavailable shared/container home on
 * this single-user port. Use a UID-owned directory on the mounted Data,
 * keeping PBF's database, migration, role configuration and renderer intact. */
static void poster_directory_protection(id url)
{
    if(poster_unprotected_data(url))return;
    UInt8 path[1024];
    if(!url || !CFURLGetFileSystemRepresentation((CFURLRef)url,true,path,sizeof(path)))return;
    const char *p=(const char *)path;
    const char *roots[]={"/private/var/mobile/Library/Application Support/PRBPosterExtensionDataStore",
        "/var/mobile/Library/Application Support/PRBPosterExtensionDataStore",
        "/private/var/mobile/Library/Pong/PosterBoard/", "/var/mobile/Library/Pong/PosterBoard/"};
    bool owned=false;for(unsigned i=0;i<sizeof(roots)/sizeof(roots[0]);i++) {
        size_t n=strlen(roots[i]);
        if(!strncmp(p,roots[i],n) && (roots[i][n-1]=='/' || !p[n] || p[n]=='/'))owned=true;
    }
    if(!owned)return;
    const CFStringRef *key=dlsym(RTLD_DEFAULT,"NSURLFileProtectionKey");
    const CFStringRef *value=dlsym(RTLD_DEFAULT,"NSURLFileProtectionNone");
    if(!key || !value || !*key || !*value)return;
    // PFPosterPathURLResourceValues requires IsReadable=YES and protection
    // None. A writable directory with inherited class C still fails this
    // native check. Set the actual filesystem attribute; do not bypass it.
    // 22H374's minimum version is 59 but its current version is 61.
    // Resolve both from the loaded framework. Never create or rename a
    // version directory here: the real migrator owns that transition.
    Class store=objc_lookUpClass("PBFPosterExtensionDataStore");
    SEL minimum=sel_registerName("minimumDataStoreVersion"),current=sel_registerName("dataStoreVersion");
    if(!method_abi(store?class_getClassMethod(store,minimum):NULL,"Qq",0,"") ||
       !method_abi(class_getClassMethod(store,current),"Qq",0,""))return;
    unsigned long long first=((unsigned long long(*)(id,SEL))objc_msgSend)((id)store,minimum);
    unsigned long long last=((unsigned long long(*)(id,SEL))objc_msgSend)((id)store,current);
    if(first>last || last-first>16)return;
    const char *suffixes[]={"","/Extensions","/GalleryCache"};
    unsigned count=1+(unsigned)(last-first+1)*3;
    for(unsigned i=0;i<count;i++) {
        char target[1200];
        if(!i)strlcpy(target,p,sizeof(target));
        else snprintf(target,sizeof(target),"%s/%llu%s",p,first+(i-1)/3,suffixes[(i-1)%3]);
        struct stat st;if(lstat(target,&st) || !S_ISDIR(st.st_mode) || st.st_uid!=geteuid())continue;
        CFURLRef directory=CFURLCreateFromFileSystemRepresentation(NULL,(const UInt8 *)target,strlen(target),true);
        if(!directory)continue;
        SEL get=sel_registerName("getResourceValue:forKey:error:"),set=sel_registerName("setResourceValue:forKey:error:");
        Class cls=object_getClass((id)directory);
        Method gm=class_getInstanceMethod(cls,get),sm=class_getInstanceMethod(cls,set);
        if(method_abi(gm,"Bc",3,"^@^") && method_abi(sm,"Bc",3,"@@^")) {
            id current=nil,error=nil;
            BOOL readable=((BOOL(*)(id,SEL,id *,id,id *))objc_msgSend)((id)directory,get,&current,(id)*key,&error);
            if(!readable || !current || !CFEqual((CFTypeRef)current,*value)) {
                error=nil;
                BOOL applied=((BOOL(*)(id,SEL,id,id,id *))objc_msgSend)((id)directory,set,(id)*value,(id)*key,&error);
                char detail[512]={0};id text=error?((id(*)(id,SEL))objc_msgSend)(error,sel_registerName("description")):nil;
                if(text)CFStringGetCString((CFStringRef)text,detail,sizeof(detail),kCFStringEncodingUTF8);
                static unsigned reported;
                if(!applied || __atomic_fetch_add(&reported,1,__ATOMIC_RELAXED)<8)
                    fprintf(stderr,"Pong Poster18: native directory protection %s %s %s\n",applied?"set":"failed",target,detail);
            }
        }
        CFRelease(directory);
    }
}
static void poster_base_directory_protection(id base)
{
    // PBF's base is Application Support (or the distinct shared/legacy
    // fallback), not PRBPosterExtensionDataStore itself. Derive the same
    // store root as its native NSURL category before touching attributes.
    UInt8 path[1024];
    if(!base || !CFURLGetFileSystemRepresentation((CFURLRef)base,true,path,sizeof(path)))return;
    const char *p=(const char *)path;
    const char *allowed[]={"/private/var/mobile/Library/Application Support",
        "/var/mobile/Library/Application Support",
        "/private/var/mobile/Library/Pong/PosterBoard/Shared",
        "/private/var/mobile/Library/Pong/PosterBoard/Legacy",
        "/var/mobile/Library/Pong/PosterBoard/Shared",
        "/var/mobile/Library/Pong/PosterBoard/Legacy"};
    bool owned=false;
    for(unsigned i=0;i<sizeof(allowed)/sizeof(allowed[0]);i++)
        if(!strcmp(p,allowed[i]))owned=true;
    if(!owned)return;
    struct stat st;
    if(lstat(p,&st) || !S_ISDIR(st.st_mode) || st.st_uid!=geteuid() || access(p,W_OK|X_OK))return;
    CFURLRef root=CFURLCreateCopyAppendingPathComponent(NULL,(CFURLRef)base,
        CFSTR("PRBPosterExtensionDataStore"),true);
    if(root){poster_directory_protection((id)root);CFRelease(root);}
}
static id poster_base_url(id self,SEL selector,BOOL use_shared)
{
    id original=((id(*)(id,SEL,BOOL))poster_base_original)(self,selector,use_shared);
    UInt8 path[1024];
    if(original && CFURLGetFileSystemRepresentation((CFURLRef)original,true,path,sizeof(path)) &&
       access((const char *)path,W_OK|X_OK)==0) {
        poster_base_directory_protection(original);return original;
    }
    id selected=(id)(use_shared?poster_data_root:poster_legacy_root);
    poster_base_directory_protection(selected);return selected;
}
static id poster_store(id self,SEL selector)
{
    (void)selector;id error=nil;
    /* The stock dataStore accessor is a tail call to this exact method with
     * a null error pointer. Preserve the operation and retain its real error. */
    id store=((id(*)(id,SEL,id *))objc_msgSend)(self,sel_registerName("_dataStoreWithError:"),&error);
    if(!store) {
        id description=error?((id(*)(id,SEL))objc_msgSend)(error,sel_registerName("description")):nil;
        char detail[768]={0};
        if(description)CFStringGetCString((CFStringRef)description,detail,sizeof(detail),kCFStringEncodingUTF8);
        fprintf(stderr,"Pong Poster18: native DataStore unavailable: %s\n",detail);
        if(poster_log>=0){(void)write(poster_log,detail,strlen(detail));(void)write(poster_log,"\n",1);}
    }
    return store;
}
static void poster_image(const struct mach_header *header,intptr_t slide)
{
    (void)header;(void)slide;
    wallpaper_resource_policy();
    // MCM may arrive after PosterFoundation. Keep applying its real
    // single-user policy on later image loads, even once PBF is adapted.
    container_persona_policy();
    poster_volume_policy();
    if(poster_directory_installed)return;
    if(geteuid()!=501)return;
    Class cls=objc_lookUpClass("PBFPosterExtensionDataStoreXPCServiceGlue");
    Method base=cls?class_getInstanceMethod(cls,sel_registerName("_baseDataStoreURL:")):NULL;
    Method store=cls?class_getInstanceMethod(cls,sel_registerName("dataStore")):NULL;
    Method error=cls?class_getInstanceMethod(cls,sel_registerName("_dataStoreWithError:")):NULL;
    if(!method_abi(base,"@",1,"B") || !method_abi(store,"@",0,"") ||
       !method_abi(error,"@",1,"^"))return;
    const char *parent="/private/var/mobile/Library/Pong";
    const char *path="/private/var/mobile/Library/Pong/PosterBoard";
    const char *shared="/private/var/mobile/Library/Pong/PosterBoard/Shared";
    const char *legacy="/private/var/mobile/Library/Pong/PosterBoard/Legacy";
    if(!own_directory(parent) || !own_directory(path) ||
       !own_directory(shared) || !own_directory(legacy))return;
    // Native migration compares the old per-user and new shared locations;
    // do not alias those two distinct roots to the same directory.
    poster_data_root=CFURLCreateFromFileSystemRepresentation(NULL,(const UInt8 *)shared,strlen(shared),true);
    poster_legacy_root=CFURLCreateFromFileSystemRepresentation(NULL,(const UInt8 *)legacy,strlen(legacy),true);
    if(!poster_data_root || !poster_legacy_root)return;
    poster_base_original=method_setImplementation(base,(IMP)poster_base_url);
    poster_store_original=method_setImplementation(store,(IMP)poster_store);
    Class database=objc_lookUpClass("PBFPosterExtensionDataStoreSQLiteDatabase");
    Method initializer=database?class_getInstanceMethod(database,sel_registerName("initWithURL:options:error:")):NULL;
    if(method_abi(initializer,"@",3,"@Q^")) {
        poster_database_original=method_setImplementation(initializer,(IMP)poster_database);
    }
    poster_directory_installed=true;
    container_persona_policy();
    fprintf(stderr,"Pong Poster18: native DataStore fallback uses writable %s\n",path);
}
static void poster_fatal(int number,siginfo_t *info,void *saved)
{
    (void)info;ucontext_t *context=saved;
    char line[176];uint64_t fp=0;
    if(context && context->uc_mcontext) {
        int n=snprintf(line,sizeof(line),"Pong Poster18: fatal=%d pc=%llx lr=%llx\n",number,
            (unsigned long long)context->uc_mcontext->__ss.__pc,
            (unsigned long long)context->uc_mcontext->__ss.__lr);
        if(n>0 && n<(int)sizeof(line)){(void)write(2,line,(size_t)n);if(poster_log>=0)(void)write(poster_log,line,(size_t)n);}
        fp=context->uc_mcontext->__ss.__fp;
    }
    for(unsigned i=0;i<12 && fp>=0x100000000ULL && !(fp&15);i++) {
        uint64_t frame[2];vm_size_t bytes=0;
        if(vm_read_overwrite(mach_task_self(),(vm_address_t)fp,sizeof(frame),(vm_address_t)frame,&bytes)!=KERN_SUCCESS || bytes!=sizeof(frame))break;
        int n=snprintf(line,sizeof(line),"Pong Poster18: frame[%u]=%llx\n",i,(unsigned long long)frame[1]);
        if(n>0 && n<(int)sizeof(line)){(void)write(2,line,(size_t)n);if(poster_log>=0)(void)write(poster_log,line,(size_t)n);}
        if(frame[0]<=fp || frame[0]-fp>0x100000)break;
        fp=frame[0];
    }
    if(poster_log>=0)(void)fsync(poster_log);
    signal(number,SIG_DFL);raise(number);
}
static void poster_fatal_capture(void)
{
    poster_log=open("/private/var/mobile/Library/Logs/Pong-Poster18.log",O_WRONLY|O_CREAT|O_APPEND,0644);
    Dl_info image={0};
    if(dladdr((const void *)objc_msgSend,&image)) {
        char line[192];int n=snprintf(line,sizeof(line),"Pong Poster18: pid=%d libobjc base=%p\n",getpid(),image.dli_fbase);
        if(n>0 && n<(int)sizeof(line) && poster_log>=0)(void)write(poster_log,line,(size_t)n);
    }
    struct sigaction action={0};action.sa_sigaction=poster_fatal;
    action.sa_flags=SA_SIGINFO|SA_RESETHAND;sigemptyset(&action.sa_mask);
    (void)sigaction(SIGTRAP,&action,NULL);(void)sigaction(SIGABRT,&action,NULL);
}

static id process_root(id self,SEL selector)
{ (void)self;(void)selector;return (id)container_root; }
static id process_library(id self,SEL selector)
{ (void)self;(void)selector;return (id)container_library; }

/* The 22H374 backboardd trace enters this provider with a nil system
 * container Library string. Supply the port's actual, process-owned Data
 * directories. Its original cachesPath appends Caches to libraryPath.
 * This is confined to backboardd, with no global NSURL/exception overrides
 * and no changes to launchd's native system-proxy personas.
 */
static void backboard_container(void)
{
    Class cls=objc_lookUpClass("BSSystemContainerForCurrentProcessPathProvider");
    SEL root_sel=sel_registerName("defaultPath"),lib_sel=sel_registerName("libraryPath");
    Method root=cls?class_getInstanceMethod(cls,root_sel):NULL;
    Method lib=cls?class_getInstanceMethod(cls,lib_sel):NULL;
    if(!root || !lib || method_getNumberOfArguments(root)!=2 || method_getNumberOfArguments(lib)!=2)return;
    char *root_type=method_copyReturnType(root),*lib_type=method_copyReturnType(lib);
    bool valid=root_type && lib_type && root_type[0]=='@' && lib_type[0]=='@';
    free(root_type);free(lib_type);
    if(!valid)return;
    const char *base="/private/var/mobile/Library/Pong";
    const char *path="/private/var/mobile/Library/Pong/backboardd";
    const char *library="/private/var/mobile/Library/Pong/backboardd/Library";
    if(!own_directory(base) || !own_directory(path) || !own_directory(library) ||
       !own_directory("/private/var/mobile/Library/Pong/backboardd/Library/Caches")) {
        fprintf(stderr,"Pong UI18: backboardd Data directories unavailable errno=%d\n",errno);return;
    }
    container_root=CFURLCreateFromFileSystemRepresentation(NULL,(const UInt8 *)path,strlen(path),true);
    container_library=CFURLCreateFromFileSystemRepresentation(NULL,(const UInt8 *)library,strlen(library),true);
    if(!container_root || !container_library)return;
    class_replaceMethod(cls,root_sel,(IMP)process_root,method_getTypeEncoding(root));
    class_replaceMethod(cls,lib_sel,(IMP)process_library,method_getTypeEncoding(lib));
    fprintf(stderr,"Pong UI18: backboardd container uses writable %s\n",path);
}

static uint64_t input_trace_us(uint64_t ticks)
{
    static mach_timebase_info_data_t clock;
    if(!clock.denom && mach_timebase_info(&clock)!=KERN_SUCCESS)return 0;
    return clock.denom?(uint64_t)((__uint128_t)ticks*clock.numer/clock.denom/1000):0;
}
static id input_gesture_observer;
static char input_observed_key, input_moved_key;
static void input_gesture(id self,SEL selector,id gesture)
{
    (void)self;(void)selector;
    static unsigned count;
    const long state=((long(*)(id,SEL))objc_msgSend)(gesture,sel_registerName("state"));
    id view=((id(*)(id,SEL))objc_msgSend)(gesture,sel_registerName("view"));
    bool report=state==1 || state==3 || state==4;
    if(state==1)objc_setAssociatedObject(gesture,&input_moved_key,nil,OBJC_ASSOCIATION_ASSIGN);
    if(state==2 && !objc_getAssociatedObject(gesture,&input_moved_key)) {
        report=true;objc_setAssociatedObject(gesture,&input_moved_key,(id)kCFBooleanTrue,OBJC_ASSOCIATION_ASSIGN);
    }
    if(report && count++<160) {
        fprintf(stderr,"tl: g class %s state %ld at %llu\n",view?object_getClassName(view):"nil",state,input_trace_us(mach_absolute_time()));
    }
}
static unsigned input_observe_view(id view,unsigned depth,unsigned *visited)
{
    if(!view || depth>32 || ++*visited>2048)return 0;
    unsigned found=0;
    if(((bool(*)(id,SEL,Class))objc_msgSend)(view,sel_registerName("isKindOfClass:"),objc_getClass("UIScrollView")) &&
        (!springboard_process || strstr(object_getClassName(view),"IconScrollView"))) {
        id pan=((id(*)(id,SEL))objc_msgSend)(view,sel_registerName("panGestureRecognizer"));
        if(pan && !objc_getAssociatedObject(pan,&input_observed_key)) {
            ((void(*)(id,SEL,id,SEL))objc_msgSend)(pan,sel_registerName("addTarget:action:"),input_gesture_observer,sel_registerName("observeGesture:"));
            objc_setAssociatedObject(pan,&input_observed_key,(id)kCFBooleanTrue,OBJC_ASSOCIATION_ASSIGN);
            fprintf(stderr,"Pong input trace: native pan observer view=%s\n",object_getClassName(view));found++;
            const CGPoint offset=((CGPoint(*)(id,SEL))objc_msgSend)(view,sel_registerName("contentOffset"));
            const CGSize content=((CGSize(*)(id,SEL))objc_msgSend)(view,sel_registerName("contentSize"));
            const CGRect bounds=((CGRect(*)(id,SEL))objc_msgSend)(view,sel_registerName("bounds"));
            fprintf(stderr,"Pong input trace: scroll extent offset=%.2f,%.2f content=%.2f,%.2f viewport=%.2f,%.2f\n",
                offset.x,offset.y,content.width,content.height,bounds.size.width,bounds.size.height);
        }
    }
    id children=((id(*)(id,SEL))objc_msgSend)(view,sel_registerName("subviews"));
    unsigned long n=((unsigned long(*)(id,SEL))objc_msgSend)(children,sel_registerName("count"));
    for(unsigned long i=0;i<n && *visited<2048;i++)
        found+=input_observe_view(((id(*)(id,SEL,unsigned long))objc_msgSend)(children,sel_registerName("objectAtIndex:"),i),depth+1,visited);
    return found;
}
static void input_event_trace(void *unused)
{
    (void)unused;
    if(!input_gesture_observer) {
        Class cls=objc_allocateClassPair(objc_getClass("NSObject"),"PongInputGestureObserver",0);
        if(!cls){fprintf(stderr,"Pong input trace: SKIP observer class unavailable\n");return;}
        class_addMethod(cls,sel_registerName("observeGesture:"),(IMP)input_gesture,"v@:@");
        objc_registerClassPair(cls);input_gesture_observer=((id(*)(id,SEL))objc_msgSend)((id)cls,sel_registerName("new"));
    }
    id app=((id(*)(id,SEL))objc_msgSend)((id)objc_getClass("UIApplication"),sel_registerName("sharedApplication"));
    id windows=((id(*)(id,SEL))objc_msgSend)(app,sel_registerName("windows"));
    unsigned long n=((unsigned long(*)(id,SEL))objc_msgSend)(windows,sel_registerName("count"));
    unsigned found=0,visited=0;
    for(unsigned long i=0;i<n && visited<2048;i++)
        found+=input_observe_view(((id(*)(id,SEL,unsigned long))objc_msgSend)(windows,sel_registerName("objectAtIndex:"),i),0,&visited);
    fprintf(stderr,"Pong input trace: added=%u visited=%u native pan observers\n",found,visited);
}

static id brightness_test_slider;
static float brightness_test_original;
static unsigned brightness_test_step, brightness_test_tries;
static bool brightness_test_restore_only;
static bool brightness_visible(id view,CGRect *rectangle)
{
    id window=((id(*)(id,SEL))objc_msgSend)(view,sel_registerName("window"));
    if(!window)return false;
    for(id current=view;current;current=((id(*)(id,SEL))objc_msgSend)(current,sel_registerName("superview"))) {
        if(((bool(*)(id,SEL))objc_msgSend)(current,sel_registerName("isHidden")) ||
           ((CGFloat(*)(id,SEL))objc_msgSend)(current,sel_registerName("alpha"))<.01)return false;
    }
    CGRect bounds=((CGRect(*)(id,SEL))objc_msgSend)(view,sel_registerName("bounds"));
    CGRect frame=((CGRect(*)(id,SEL,CGRect,id))objc_msgSend)(view,sel_registerName("convertRect:toView:"),bounds,window);
    CGRect screen=((CGRect(*)(id,SEL))objc_msgSend)(window,sel_registerName("bounds"));
    if(rectangle)*rectangle=frame;
    return !CGRectIsEmpty(CGRectIntersection(frame,screen));
}
static void brightness_find_slider(id view,unsigned depth,unsigned *visited,id *result,unsigned *matches)
{
    if(!view || depth>32 || ++*visited>2048)return;
    if(((bool(*)(id,SEL,Class))objc_msgSend)(view,sel_registerName("isKindOfClass:"),objc_getClass("UISlider"))) {
        float lo=((float(*)(id,SEL))objc_msgSend)(view,sel_registerName("minimumValue"));
        float hi=((float(*)(id,SEL))objc_msgSend)(view,sel_registerName("maximumValue"));
        bool enabled=((bool(*)(id,SEL))objc_msgSend)(view,sel_registerName("isEnabled"));
        if(enabled && fabsf(lo)<.0001f && fabsf(hi-1.f)<.0001f) {
            CGRect frame=CGRectZero;bool visible=brightness_visible(view,&frame);
            if(brightness_test_tries<2)
                fprintf(stderr,"Pong brightness UI: candidate class=%s visible=%d frame=%.1f,%.1f,%.1f,%.1f\n",
                    object_getClassName(view),visible,frame.origin.x,frame.origin.y,frame.size.width,frame.size.height);
            if(visible){*result=view;(*matches)++;}
        }
    }
    id children=((id(*)(id,SEL))objc_msgSend)(view,sel_registerName("subviews"));
    unsigned long n=((unsigned long(*)(id,SEL))objc_msgSend)(children,sel_registerName("count"));
    for(unsigned long i=0;i<n && *visited<2048;i++)
        brightness_find_slider(((id(*)(id,SEL,unsigned long))objc_msgSend)(children,sel_registerName("objectAtIndex:"),i),depth+1,visited,result,matches);
}
static void brightness_ui_test(void *unused)
{
    (void)unused;
    if(!brightness_test_slider) {
        id app=((id(*)(id,SEL))objc_msgSend)((id)objc_getClass("UIApplication"),sel_registerName("sharedApplication"));
        id windows=((id(*)(id,SEL))objc_msgSend)(app,sel_registerName("windows"));
        unsigned long n=((unsigned long(*)(id,SEL))objc_msgSend)(windows,sel_registerName("count"));
        id slider=nil;unsigned visited=0,matches=0;
        for(unsigned long i=0;i<n && visited<2048;i++)
            brightness_find_slider(((id(*)(id,SEL,unsigned long))objc_msgSend)(windows,sel_registerName("objectAtIndex:"),i),0,&visited,&slider,&matches);
        if(matches!=1) {
            if(++brightness_test_tries<10)dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,NSEC_PER_SEC),dispatch_get_main_queue(),NULL,brightness_ui_test);
            else fprintf(stderr,"Pong brightness UI: SKIP expected one enabled 0..1 slider, found=%u\n",matches);
            return;
        }
        brightness_test_original=((float(*)(id,SEL))objc_msgSend)(slider,sel_registerName("value"));
        const float initial=brightness_test_original;
        char restoration[32];
        if(boot_value("pong_brightness_restore=",restoration,sizeof restoration)) {
            char *end=NULL;double value=strtod(restoration,&end);
            if(end==restoration || *end || !isfinite(value) || value<.05 || value>.95) {
                fprintf(stderr,"Pong brightness UI: SKIP invalid restoration value\n");return;
            }
            brightness_test_original=(float)value;
        }
        if(!isfinite(brightness_test_original) || brightness_test_original<.05f || brightness_test_original>.95f) {
            fprintf(stderr,"Pong brightness UI: SKIP original value outside safe test interval\n");return;
        }
        brightness_test_slider=((id(*)(id,SEL))objc_msgSend)(slider,sel_registerName("retain"));
        fprintf(stderr,"Pong brightness UI: native initial=%.6f restoration=%.6f\n",initial,brightness_test_original);
        if(brightness_test_restore_only)brightness_test_step=2;
    }
    float value=brightness_test_step==0?(fabsf(brightness_test_original-.25f)<.01f?.35f:.25f):
        brightness_test_step==1?(fabsf(brightness_test_original-.65f)<.01f?.55f:.65f):brightness_test_original;
    ((void(*)(id,SEL,float,bool))objc_msgSend)(brightness_test_slider,sel_registerName("setValue:animated:"),value,false);
    ((void(*)(id,SEL,unsigned long))objc_msgSend)(brightness_test_slider,sel_registerName("sendActionsForControlEvents:"),(1ul<<12)|(1ul<<6));
    fprintf(stderr,"Pong brightness UI: RUNNING native slider step=%u value=%.4f original=%.4f; verify hardware independently\n",
        ++brightness_test_step,value,brightness_test_original);
    if(brightness_test_step<3)
        dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,15*NSEC_PER_SEC),dispatch_get_main_queue(),NULL,brightness_ui_test);
    else {
        ((void(*)(id,SEL))objc_msgSend)(brightness_test_slider,sel_registerName("release"));
        brightness_test_slider=nil;
    }
}

/* Explicit regression probe: create/release real panel-sized IOSurfaces in
 * backboardd after normal startup. API allocation alone is not a panel-pool
 * PASS; correlate with the kernel's slot/mapping evidence. No pixels drawn. */
static void late_surface_probe(void *unused)
{
    (void)unused;
    static void *image;
    static unsigned index;
    if(!image)image=dlopen("/System/Library/Frameworks/IOSurface.framework/IOSurface",RTLD_NOW|RTLD_LOCAL);
    CFTypeRef (*create)(CFDictionaryRef)=image?(CFTypeRef(*)(CFDictionaryRef))dlsym(image,"IOSurfaceCreate"):NULL;
    void *(*address)(CFTypeRef)=image?(void *(*)(CFTypeRef))dlsym(image,"IOSurfaceGetBaseAddress"):NULL;
    size_t (*size)(CFTypeRef)=image?(size_t(*)(CFTypeRef))dlsym(image,"IOSurfaceGetAllocSize"):NULL;
    if(!create || !address || !size){fprintf(stderr,"Pong surface probe: SKIP native API unavailable\n");return;}
    const void *keys[]={CFSTR("IOSurfaceWidth"),CFSTR("IOSurfaceHeight"),CFSTR("IOSurfaceBytesPerRow"),
        CFSTR("IOSurfaceAllocSize"),CFSTR("IOSurfaceBytesPerElement"),CFSTR("IOSurfacePixelFormat")};
    int32_t values[]={2160,1916,8704,0xfe8000,4,0x42475241};
    CFNumberRef numbers[6]={};bool ready=true;
    for(unsigned i=0;i<6;i++){numbers[i]=CFNumberCreate(NULL,kCFNumberSInt32Type,&values[i]);ready&=numbers[i]!=NULL;}
    CFDictionaryRef properties=ready?CFDictionaryCreate(NULL,keys,(const void **)numbers,6,
        &kCFTypeDictionaryKeyCallBacks,&kCFTypeDictionaryValueCallBacks):NULL;
    CFTypeRef surface=properties?create(properties):NULL;
    const bool mapped=surface && address(surface)!=NULL;
    fprintf(stderr,"Pong surface probe: %s native allocation %u at %llu created=%d mapped=%d bytes=%lu; verify panel-slot reuse independently\n",
        mapped?"PASS":"FAIL",++index,input_trace_us(mach_absolute_time()),surface!=NULL,mapped,
        (unsigned long)(surface?size(surface):0));
    if(surface)CFRelease(surface);
    if(properties)CFRelease(properties);
    for(unsigned i=0;i<6;i++)if(numbers[i])CFRelease(numbers[i]);
}

/* zizhan: pong_dl_full=0 preserves requested rates. g296 observed the
 * current runtime target UIKit.InProcessAnimationManager; retain the older
 * Objective-C class spelling for restores that still use it.
 * SpringBoard's own animations at the panel's rate. UIKit's UIViewInProcessAnimationManager (the animations an app runs in its own
 * process, a home-screen page settling among them) asks its CADisplayLink for 20..30 a second: the frames after a swipe came 33.3 ms
 * apart (g136-g143 gap p90 33.2 ms). On a ProMotion iPhone the low rate saves power; this panel refreshes at 120 whatever is drawn. The
 * rates asked of that display link are dropped, other display links keep theirs (the clock's, the motion effects'): run at 120 they woke
 * SpringBoard for nothing. Ported from hakios 7caa457 (right swipe 78 -> 115 fps there). pong_dl_full=0 keeps every rate; touch_lat=1
 * prints each display link made and each rate asked. */
typedef struct {float minimum,maximum,preferred;} frame_rate_range;
static id (*original_link_with)(id,SEL,id,SEL);
static void (*original_link_fps)(id,SEL,long);
static void (*original_link_range)(id,SEL,frame_rate_range);
static bool link_say,link_full;
static unsigned link_said;
static char link_full_key;
static bool link_at_full_rate(id link) {return link_full && objc_getAssociatedObject(link,&link_full_key)!=nil;}
static const char *link_caller(const void *address,char *out,size_t size)
{
    Dl_info info;
    if(!dladdr(address,&info) || !info.dli_fname) {snprintf(out,size,"%p",address);return out;}
    const char *image=strrchr(info.dli_fname,'/')?strrchr(info.dli_fname,'/')+1:info.dli_fname;
    snprintf(out,size,"%s+%#lx",image,(unsigned long)((uintptr_t)address-(uintptr_t)info.dli_fbase));
    return out;
}
static id link_with(id self,SEL selector,id target,SEL action)
{
    id link=original_link_with(self,selector,target,action);
    char who[160];
    if(link && target) {
        const char *name=object_getClassName(target);
        if(!strcmp(name,"UIViewInProcessAnimationManager") || !strcmp(name,"UIKit.InProcessAnimationManager"))
            objc_setAssociatedObject(link,&link_full_key,(id)kCFBooleanTrue,OBJC_ASSOCIATION_ASSIGN);
    }
    if(link_say && link_said++<300)
        fprintf(stderr,"Pong UI18: display link %p made for -[%s %s] by %s\n",(void *)link,target?object_getClassName(target):"nil",
            action?sel_getName(action):"",link_caller(__builtin_return_address(0),who,sizeof(who)));
    return link;
}
static void link_fps(id self,SEL selector,long fps)
{
    char who[160];
    if(link_say && link_said++<300)
        fprintf(stderr,"Pong UI18: display link %p asked for %ld a second%s by %s\n",(void *)self,fps,link_at_full_rate(self)?" (dropped)":"",
            link_caller(__builtin_return_address(0),who,sizeof(who)));
    original_link_fps(self,selector,link_at_full_rate(self)?0:fps);
}
static void link_range(id self,SEL selector,frame_rate_range range)
{
    char who[160];
    if(link_say && link_said++<300)
        fprintf(stderr,"Pong UI18: display link %p asked for %.0f..%.0f, %.0f a second%s by %s\n",(void *)self,range.minimum,range.maximum,
            range.preferred,link_at_full_rate(self)?" (dropped)":"",link_caller(__builtin_return_address(0),who,sizeof(who)));
    if(link_at_full_rate(self))range=(frame_rate_range){0,0,0};
    original_link_range(self,selector,range);
}
static void display_link_rates(void)
{
    link_say=boot_option("touch_lat=1");link_full=!boot_option("pong_dl_full=0");
    Class link=objc_getClass("CADisplayLink");
    if(!link || (!link_say && !link_full))return;
    Method made=class_getClassMethod(link,sel_registerName("displayLinkWithTarget:selector:"));
    Method fps=class_getInstanceMethod(link,sel_registerName("setPreferredFramesPerSecond:"));
    Method range=class_getInstanceMethod(link,sel_registerName("setPreferredFrameRateRange:"));
    if(made)original_link_with=(id(*)(id,SEL,id,SEL))method_setImplementation(made,(IMP)link_with);
    if(fps)original_link_fps=(void(*)(id,SEL,long))method_setImplementation(fps,(IMP)link_fps);
    if(range)original_link_range=(void(*)(id,SEL,frame_rate_range))method_setImplementation(range,(IMP)link_range);
    fprintf(stderr,"Pong UI18: display links: made %d fps %d range %d, in-process animations at the panel's rate %d\n",
        made!=NULL,fps!=NULL,range!=NULL,link_full);
}

/* Lock screen date/time overlap (2026-11-21 user check; sbar-2: the date line touches the clock).
 * The zizhan panel is 1080x958 points, wider than tall, while SpringBoard runs portrait. Log the
 * SBFLockScreenDateView geometry (first layouts only) and the landscape-time-font requests; boot-arg
 * zizhan_lock_time=1 forces the portrait time font, =2 the landscape one. */
static void (*lockdate_layout_original)(id,SEL);
static void (*lockdate_landscape_original)(id,SEL,BOOL);
static unsigned lockdate_layout_logs,lockdate_landscape_logs;
static int lockdate_mode;
static void lockdate_rect(const char *what,id view,unsigned level)
{
    Method frame=class_getInstanceMethod(object_getClass(view),sel_registerName("frame"));
    if(!method_abi(frame,"{",0,"")) {
        return;
    }
    CGRect f=((CGRect(*)(id,SEL))objc_msgSend)(view,sel_registerName("frame"));
    fprintf(stderr,"Zizhan lockdate: %s L%u %s frame=%.1f/%.1f/%.1f/%.1f\n",what,level,object_getClassName(view),
            f.origin.x,f.origin.y,f.size.width,f.size.height);
}
static void lockdate_tree(id view,unsigned level,unsigned *budget)
{
    if(!view || !*budget || level>4) {
        return;
    }
    --*budget;
    lockdate_rect("view",view,level);
    id children=((id(*)(id,SEL))objc_msgSend)(view,sel_registerName("subviews"));
    if(!children) {
        return;
    }
    CFIndex count=CFArrayGetCount((CFArrayRef)children);
    for(CFIndex i=0;i<count && *budget;++i) {
        lockdate_tree((id)CFArrayGetValueAtIndex((CFArrayRef)children,i),level+1,budget);
    }
}
static id lockdate_last;
static void lockdate_report(id self,const char *when)
{
    int landscape=-1;
    Method getter=class_getInstanceMethod(object_getClass(self),sel_registerName("useLandscapeTimeFontSize"));
    if(method_abi(getter,"Bc",0,"")) {
        landscape=((BOOL(*)(id,SEL))objc_msgSend)(self,sel_registerName("useLandscapeTimeFontSize"));
    }
    fprintf(stderr,"Zizhan lockdate: %s landscapeFont=%d mode=%d layouts=%u\n",when,landscape,lockdate_mode,lockdate_layout_logs);
    unsigned budget=24;
    lockdate_tree(self,0,&budget);
}
/* The console ring wraps during boot: report again at about 60/120/180 s after SpringBoard started. */
static void lockdate_late(void *context)
{
    (void)context;
    fprintf(stderr,"Zizhan lockdate: late hooks layout=%d landscape=%d view=%d\n",lockdate_layout_original!=NULL,
            lockdate_landscape_original!=NULL,lockdate_last!=nil);
    if(lockdate_last) {
        lockdate_report(lockdate_last,"late");
    }
}
static void lockdate_layout(id self,SEL selector)
{
    if(lockdate_layout_original) {
        lockdate_layout_original(self,selector);
    }
    if(lockdate_last!=self) {
        ((id(*)(id,SEL))objc_msgSend)(self,sel_registerName("retain"));
        if(lockdate_last) {
            ((void(*)(id,SEL))objc_msgSend)(lockdate_last,sel_registerName("release"));
        }
        lockdate_last=self;
    }
    if(lockdate_layout_logs>=6) {
        ++lockdate_layout_logs;
        return;
    }
    ++lockdate_layout_logs;
    int landscape=-1;
    Method getter=class_getInstanceMethod(object_getClass(self),sel_registerName("useLandscapeTimeFontSize"));
    if(method_abi(getter,"Bc",0,"")) {
        landscape=((BOOL(*)(id,SEL))objc_msgSend)(self,sel_registerName("useLandscapeTimeFontSize"));
    }
    fprintf(stderr,"Zizhan lockdate: layout #%u landscapeFont=%d mode=%d\n",lockdate_layout_logs,landscape,lockdate_mode);
    unsigned budget=24;
    lockdate_tree(self,0,&budget);
}
static void lockdate_set_landscape(id self,SEL selector,BOOL value)
{
    BOOL forced=lockdate_mode==1?NO:(lockdate_mode==2?YES:value);
    if(lockdate_landscape_logs<16) {
        ++lockdate_landscape_logs;
        fprintf(stderr,"Zizhan lockdate: setUseLandscapeTimeFontSize %d -> %d\n",(int)value,(int)forced);
    }
    lockdate_landscape_original(self,selector,forced);
}

/* lock-2 (2026-11-23): CSProminentDisplayView placed the date container at y=79 (subtitle 36 pt tall,
 * bottom 115) and the time container at y=84 (594x100) on the 1080x958-point panel: the clock overlaps
 * the date line. After its layout, move a time container that overlaps the date down so the digits
 * (their top is about 21% into the time frame) start 8 pt below the date. zizhan_lock_fix=0 disables. */
static void (*lockfix_layout_original)(id,SEL);
static bool lockfix_enabled;
static unsigned lockfix_logs;
static bool lockfix_contains(id view,const char *class_name,unsigned depth,CGRect *found,CGRect offset)
{
    if(!view || !depth) {
        return false;
    }
    id children=((id(*)(id,SEL))objc_msgSend)(view,sel_registerName("subviews"));
    if(!children) {
        return false;
    }
    CFIndex count=CFArrayGetCount((CFArrayRef)children);
    for(CFIndex i=0;i<count;++i) {
        id child=(id)CFArrayGetValueAtIndex((CFArrayRef)children,i);
        CGRect f=((CGRect(*)(id,SEL))objc_msgSend)(child,sel_registerName("frame"));
        f.origin.x+=offset.origin.x;
        f.origin.y+=offset.origin.y;
        const char *name=object_getClassName(child);
        if(name && !strcmp(name,class_name)) {
            *found=f;
            return true;
        }
        if(lockfix_contains(child,class_name,depth-1,found,f)) {
            return true;
        }
    }
    return false;
}
static void lockfix_layout(id self,SEL selector)
{
    if(lockfix_layout_original) {
        lockfix_layout_original(self,selector);
    }
    if(!lockfix_enabled) {
        return;
    }
    id children=((id(*)(id,SEL))objc_msgSend)(self,sel_registerName("subviews"));
    if(!children) {
        return;
    }
    id time_container=nil;
    CGRect time_frame=CGRectZero,date=CGRectZero,inner=CGRectZero;
    bool have_date=false;
    CFIndex count=CFArrayGetCount((CFArrayRef)children);
    for(CFIndex i=0;i<count;++i) {
        id child=(id)CFArrayGetValueAtIndex((CFArrayRef)children,i);
        CGRect f=((CGRect(*)(id,SEL))objc_msgSend)(child,sel_registerName("frame"));
        if(!time_container && lockfix_contains(child,"CSProminentTimeView",3,&inner,f)) {
            time_container=child;
            time_frame=f;
        } else if(!have_date && lockfix_contains(child,"CSProminentSubtitleDateView",3,&date,f)) {
            have_date=true;
        }
    }
    if(!time_container || !have_date || time_frame.size.height<=0 || date.size.height<=0) {
        return;
    }
    double date_bottom=date.origin.y+date.size.height;
    double digits_top=time_frame.origin.y+0.21*time_frame.size.height;
    if(digits_top>=date_bottom+4) {
        return;
    }
    double target=date_bottom+8-0.21*time_frame.size.height;
    if(lockfix_logs<8) {
        ++lockfix_logs;
        fprintf(stderr,"Zizhan lockfix: date %.1f..%.1f time y %.1f h %.1f -> y %.1f\n",date.origin.y,date_bottom,
                time_frame.origin.y,time_frame.size.height,target);
    }
    time_frame.origin.y=target;
    ((void(*)(id,SEL,CGRect))objc_msgSend)(time_container,sel_registerName("setFrame:"),time_frame);
}
static void lockfix_install(void)
{
    Class cls=objc_lookUpClass("CSProminentDisplayView");
    if(!cls) {
        fprintf(stderr,"Zizhan lockfix: CSProminentDisplayView absent\n");
        return;
    }
    SEL layout=sel_registerName("layoutSubviews");
    Method own=class_getInstanceMethod(cls,layout);
    Method inherited=class_getInstanceMethod(class_getSuperclass(cls),layout);
    if(own && own!=inherited && method_abi(own,"v",0,"")) {
        lockfix_layout_original=(void(*)(id,SEL))method_setImplementation(own,(IMP)lockfix_layout);
    } else if(inherited && method_abi(inherited,"v",0,"")) {
        lockfix_layout_original=(void(*)(id,SEL))method_getImplementation(inherited);
        if(!class_addMethod(cls,layout,(IMP)lockfix_layout,"v16@0:8")) {
            lockfix_layout_original=NULL;
        }
    }
    fprintf(stderr,"Zizhan lockfix: hook=%d enabled=%d\n",lockfix_layout_original!=NULL,lockfix_enabled);
}

static void lockdate_install(void *context)
{
    (void)context;
    lockfix_install();
    Class cls=objc_lookUpClass("SBFLockScreenDateView");
    if(!cls) {
        fprintf(stderr,"Zizhan lockdate: SBFLockScreenDateView absent\n");
        return;
    }
    SEL layout=sel_registerName("layoutSubviews");
    Method own=class_getInstanceMethod(cls,layout);
    Method inherited=class_getInstanceMethod(class_getSuperclass(cls),layout);
    if(own && own!=inherited && method_abi(own,"v",0,"")) {
        lockdate_layout_original=(void(*)(id,SEL))method_setImplementation(own,(IMP)lockdate_layout);
    } else if(inherited && method_abi(inherited,"v",0,"")) {
        /* Not overridden: add an override on this class only, calling the superclass implementation. */
        lockdate_layout_original=(void(*)(id,SEL))method_getImplementation(inherited);
        if(!class_addMethod(cls,layout,(IMP)lockdate_layout,"v16@0:8")) {
            lockdate_layout_original=NULL;
        }
    }
    SEL set=sel_registerName("setUseLandscapeTimeFontSize:");
    Method landscape=class_getInstanceMethod(cls,set);
    if(landscape && landscape!=class_getInstanceMethod(class_getSuperclass(cls),set) && (method_abi(landscape,"v",1,"B") || method_abi(landscape,"v",1,"c"))) {
        lockdate_landscape_original=(void(*)(id,SEL,BOOL))method_setImplementation(landscape,(IMP)lockdate_set_landscape);
    }
    fprintf(stderr,"Zizhan lockdate: hooks layout=%d landscape=%d mode=%d\n",lockdate_layout_original!=NULL,
            lockdate_landscape_original!=NULL,lockdate_mode);
    for(int64_t seconds=50;seconds<=170;seconds+=60) {
        dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,seconds*(int64_t)NSEC_PER_SEC),dispatch_get_main_queue(),NULL,lockdate_late);
    }
}
/* zizhan SENS-03 diagnostic (boot-arg zizhan_accel_test): every 2 s on the main queue, for five minutes. */
static void
orientation_log_window(const char *proc_name, id win)
{
    if(!win)return;
    Class wcls=object_getClass(win);
    SEL s_hidden=sel_registerName("isHidden"),s_bounds=sel_registerName("bounds");
    SEL s_wori=sel_registerName("_windowInterfaceOrientation"),s_layer=sel_registerName("layer");
    SEL s_ctx=sel_registerName("_contextId");
    int hidden=method_abi(class_getInstanceMethod(wcls,s_hidden),"Bc",0,"")?
        (int)((BOOL(*)(id,SEL))objc_msgSend)(win,s_hidden):-1;
    long wori=method_abi(class_getInstanceMethod(wcls,s_wori),"qQ",0,"")?
        ((long(*)(id,SEL))objc_msgSend)(win,s_wori):-1;
    unsigned ctx=method_abi(class_getInstanceMethod(wcls,s_ctx),"I",0,"")?
        ((unsigned(*)(id,SEL))objc_msgSend)(win,s_ctx):0;
    CGRect b=method_abi(class_getInstanceMethod(wcls,s_bounds),"{",0,"")?
        ((CGRect(*)(id,SEL))objc_msgSend)(win,s_bounds):CGRectZero;
    CGAffineTransform af=CGAffineTransformIdentity,saf=CGAffineTransformIdentity,ssaf=CGAffineTransformIdentity;
    SEL s_af=sel_registerName("affineTransform"),s_sup=sel_registerName("superlayer");
    id layer=method_abi(class_getInstanceMethod(wcls,s_layer),"@",0,"")?
        ((id(*)(id,SEL))objc_msgSend)(win,s_layer):nil;
    if(layer && method_abi(class_getInstanceMethod(object_getClass(layer),s_af),"{",0,"")) {
        af=((CGAffineTransform(*)(id,SEL))objc_msgSend)(layer,s_af);
    }
    id sup=(layer && method_abi(class_getInstanceMethod(object_getClass(layer),s_sup),"@",0,""))?
        ((id(*)(id,SEL))objc_msgSend)(layer,s_sup):nil;
    if(sup && method_abi(class_getInstanceMethod(object_getClass(sup),s_af),"{",0,"")) {
        saf=((CGAffineTransform(*)(id,SEL))objc_msgSend)(sup,s_af);
    }
    id ssup=(sup && method_abi(class_getInstanceMethod(object_getClass(sup),s_sup),"@",0,""))?
        ((id(*)(id,SEL))objc_msgSend)(sup,s_sup):nil;
    if(ssup && method_abi(class_getInstanceMethod(object_getClass(ssup),s_af),"{",0,"")) {
        ssaf=((CGAffineTransform(*)(id,SEL))objc_msgSend)(ssup,s_af);
    }
    fprintf(stderr,"Zizhan orientation win[%s]: %s ctx=0x%x hidden=%d wori=%ld bounds=%.0fx%.0f af=[%.2f %.2f %.2f %.2f] saf=[%.2f %.2f %.2f %.2f] ssaf=[%.2f %.2f %.2f %.2f]\n",
        proc_name,object_getClassName(win),ctx,hidden,wori,b.size.width,b.size.height,
        af.a,af.b,af.c,af.d,saf.a,saf.b,saf.c,saf.d,ssaf.a,ssaf.b,ssaf.c,ssaf.d);
}
static void
orientation_watch(void *unused)
{
    static int last_device=-2,last_interface=-2;static unsigned rounds;
    (void)unused;
    const char *proc_name=getprogname();if(!proc_name)proc_name="?";
    Class device_class=objc_getClass("UIDevice"),app_class=objc_getClass("UIApplication"),win_class=objc_getClass("UIWindow"),scr_class=objc_getClass("UIScreen");
    id device=device_class?((id(*)(Class,SEL))objc_msgSend)(device_class,sel_registerName("currentDevice")):NULL;
    id app=app_class?((id(*)(Class,SEL))objc_msgSend)(app_class,sel_registerName("sharedApplication")):NULL;
    if(!rounds && device)((void(*)(id,SEL))objc_msgSend)(device,sel_registerName("beginGeneratingDeviceOrientationNotifications"));
    int now_device=device?(int)((long(*)(id,SEL))objc_msgSend)(device,sel_registerName("orientation")):-1;
    SEL active=sel_registerName("activeInterfaceOrientation");
    int now_interface=app && class_respondsToSelector(object_getClass(app),active)?(int)((long(*)(id,SEL))objc_msgSend)(app,active):-1;
    if(now_device!=last_device || now_interface!=last_interface) {
        int tl_rot=-1;double scr_rot=-99.0;
        SEL s_tlr=sel_registerName("_transformLayerRotationsAreEnabled"),s_main=sel_registerName("mainScreen"),s_srot=sel_registerName("_rotation");
        if(win_class && method_abi(class_getClassMethod(win_class,s_tlr),"Bc",0,"")) {
            tl_rot=(int)((BOOL(*)(Class,SEL))objc_msgSend)(win_class,s_tlr);
        }
        id scr=(scr_class && method_abi(class_getClassMethod(scr_class,s_main),"@",0,""))?
            ((id(*)(Class,SEL))objc_msgSend)(scr_class,s_main):nil;
        if(scr && method_abi(class_getInstanceMethod(object_getClass(scr),s_srot),"d",0,"")) {
            scr_rot=((double(*)(id,SEL))objc_msgSend)(scr,s_srot);
        }
        fprintf(stderr,"Zizhan orientation: %s device %d interface %d tl_rot=%d scr_rot=%.2f\n",proc_name,now_device,now_interface,tl_rot,scr_rot);
        SEL s_allw=sel_registerName("allWindowsIncludingInternalWindows:onlyVisibleWindows:");
        id wins=(win_class && method_abi(class_getClassMethod(win_class,s_allw),"@",2,"BB") )?
            ((id(*)(Class,SEL,BOOL,BOOL))objc_msgSend)(win_class,s_allw,YES,NO):nil;
        if(!wins && win_class && method_abi(class_getClassMethod(win_class,s_allw),"@",2,"cc")) {
            wins=((id(*)(Class,SEL,BOOL,BOOL))objc_msgSend)(win_class,s_allw,YES,NO);
        }
        CFIndex nw=wins?CFArrayGetCount((CFArrayRef)wins):0;
        for(CFIndex wi=0;wi<nw && wi<24;++wi) {
            orientation_log_window(proc_name,(id)CFArrayGetValueAtIndex((CFArrayRef)wins,wi));
        }
        last_device=now_device;last_interface=now_interface;
    }
    if(++rounds<150)dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,2*NSEC_PER_SEC),dispatch_get_main_queue(),NULL,orientation_watch);
}

/* Stage 4: Seed cold-launched SBDeviceApplicationSceneHandle initial settings with the locked or active
 * SpringBoard interface orientation when [self sceneIfExists] == nil (before SBTraitsSceneParticipantManager
 * registers the new scene's participant), preventing a 1-frame portrait (1080x958 sideways) flash.
 * Disable with boot-arg zizhan_scene_orient=0. */
static void (*scene_orient_original)(id,SEL,id,id,id);
static unsigned long (*scene_supp_mask_original)(id,SEL);
static long (*scene_default_orient_original)(id,SEL);
static long (*scene_launching_orient_original)(id,SEL,long);
static bool scene_orient_installed;
static unsigned scene_orient_logs;
static char scene_pad_mask_key;
static unsigned long parse_orient_array_mask(CFTypeRef arr)
{
    if(!arr || CFGetTypeID(arr)!=CFArrayGetTypeID())return 0;
    unsigned long mask=0;
    CFIndex n=CFArrayGetCount((CFArrayRef)arr);
    for(CFIndex i=0;i<n && i<8;i++) {
        CFTypeRef item=CFArrayGetValueAtIndex((CFArrayRef)arr,i);
        if(!item || CFGetTypeID(item)!=CFStringGetTypeID())continue;
        char buf[64]={0};
        if(CFStringGetCString((CFStringRef)item,buf,sizeof(buf),kCFStringEncodingUTF8))
            mask|=zizhan_orient_mask_from_name(buf);
    }
    return mask;
}
struct zizhan_scene_orient_abi {
    Class dev_cls;
    SEL s_cur_dev;
    SEL s_idiom;
    int has_cur_dev;
    Class sb_handle_cls;
    SEL s_exists;
    SEL s_uics;
    SEL s_supp;
    SEL s_app;
    SEL s_cur_ori;
    SEL s_supports;
    SEL s_resp;
    SEL s_get_ori;
    SEL s_set_ori;
    int handle_abi_ok;
    Class ui_app_cls;
    SEL s_shared_app;
    SEL s_active_ori;
    int has_shared_app;
};

static const struct zizhan_scene_orient_abi *zizhan_get_scene_orient_abi(void)
{
    static struct zizhan_scene_orient_abi c;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        c.dev_cls = objc_lookUpClass("UIDevice");
        c.s_cur_dev = sel_registerName("currentDevice");
        c.s_idiom = sel_registerName("userInterfaceIdiom");
        c.has_cur_dev = (c.dev_cls && method_abi(class_getClassMethod(c.dev_cls, c.s_cur_dev), "@", 0, "")) ? 1 : 0;

        c.sb_handle_cls = objc_lookUpClass("SBDeviceApplicationSceneHandle");
        c.s_exists = sel_registerName("sceneIfExists");
        c.s_uics = sel_registerName("uiClientSettings");
        c.s_supp = sel_registerName("supportedInterfaceOrientations");
        c.s_app = sel_registerName("application");
        c.s_cur_ori = sel_registerName("currentInterfaceOrientation");
        c.s_supports = sel_registerName("_mainSceneSupportsInterfaceOrientation:");
        c.s_resp = sel_registerName("respondsToSelector:");
        c.s_get_ori = sel_registerName("interfaceOrientation");
        c.s_set_ori = sel_registerName("setInterfaceOrientation:");
        c.handle_abi_ok = (c.sb_handle_cls &&
            method_abi(class_getInstanceMethod(c.sb_handle_cls, c.s_exists), "@", 0, "") &&
            method_abi(class_getInstanceMethod(c.sb_handle_cls, c.s_app), "@", 0, "") &&
            method_abi(class_getInstanceMethod(c.sb_handle_cls, c.s_cur_ori), "qQ", 0, "") &&
            method_abi(class_getInstanceMethod(c.sb_handle_cls, c.s_supports), "Bc", 1, "q")) ? 1 : 0;

        c.ui_app_cls = objc_lookUpClass("UIApplication");
        c.s_shared_app = sel_registerName("sharedApplication");
        c.s_active_ori = sel_registerName("activeInterfaceOrientation");
        c.has_shared_app = (c.ui_app_cls &&
            method_abi(class_getClassMethod(c.ui_app_cls, c.s_shared_app), "@", 0, "")) ? 1 : 0;
    });
    return &c;
}

static void zizhan_query_lock_manager(int *locked_out, long *lock_ori_out)
{
    static Class cached_lcls;
    static SEL s_locked, s_lori;
    static int has_locked, has_lori;
    int locked = 0;
    long lock_ori = 0;
    id lm = singleton("SBOrientationLockManager");
    if (lm) {
        Class lcls = object_getClass(lm);
        if (lcls != cached_lcls) {
            s_locked = sel_registerName("isUserLocked");
            s_lori = sel_registerName("userLockOrientation");
            has_locked = method_abi(class_getInstanceMethod(lcls, s_locked), "Bc", 0, "") ? 1 : 0;
            has_lori = method_abi(class_getInstanceMethod(lcls, s_lori), "qQ", 0, "") ? 1 : 0;
            cached_lcls = lcls;
        }
        if (has_locked) {
            locked = (int)((BOOL(*)(id, SEL))objc_msgSend)(lm, s_locked);
        }
        if (has_lori) {
            lock_ori = ((long(*)(id, SEL))objc_msgSend)(lm, s_lori);
        }
    }
    if (locked_out) {
        *locked_out = locked;
    }
    if (lock_ori_out) {
        *lock_ori_out = lock_ori;
    }
}

static unsigned long zizhan_main_scene_supported_orientations(id self,SEL selector)
{
    unsigned long (*orig_fn)(id,SEL)=__atomic_load_n(&scene_supp_mask_original,__ATOMIC_ACQUIRE);
    unsigned long orig=orig_fn?orig_fn(self,selector):0;
    if((orig&0x1eUL)==0x1eUL) {
        return orig;
    }
    const struct zizhan_scene_orient_abi *abi = zizhan_get_scene_orient_abi();
    static Class cached_dev_inst_cls;
    static int has_dev_idiom;
    id dev = abi->has_cur_dev ? ((id(*)(Class,SEL))objc_msgSend)(abi->dev_cls, abi->s_cur_dev) : nil;
    long idiom = 0;
    if (dev) {
        Class dcls = object_getClass(dev);
        if (dcls != cached_dev_inst_cls) {
            has_dev_idiom = method_abi(class_getInstanceMethod(dcls, abi->s_idiom), "qQ", 0, "") ? 1 : 0;
            cached_dev_inst_cls = dcls;
        }
        if (has_dev_idiom) {
            idiom = ((long(*)(id,SEL))objc_msgSend)(dev, abi->s_idiom);
        }
    }
    if(idiom!=1) {
        return orig;
    }
    Class hcls=object_getClass(self);
    const int fast_h = (abi->handle_abi_ok && hcls == abi->sb_handle_cls) ? 1 : 0;
    id scene=(fast_h || (hcls && method_abi(class_getInstanceMethod(hcls,abi->s_exists),"@",0,"")))?
        ((id(*)(id,SEL))objc_msgSend)(self,abi->s_exists):nil;
    int has_client=0;
    if(scene && ((BOOL(*)(id,SEL,SEL))objc_msgSend)(scene,abi->s_resp,abi->s_uics)) {
        id uics=((id(*)(id,SEL))objc_msgSend)(scene,abi->s_uics);
        if(uics && ((BOOL(*)(id,SEL,SEL))objc_msgSend)(uics,abi->s_resp,abi->s_supp)) {
            unsigned long cm=((unsigned long(*)(id,SEL))objc_msgSend)(uics,abi->s_supp);
            if(cm!=0) {
                has_client=1;
            }
        }
    }
    if(has_client) {
        /* Phase 101A / OBS-14: On unfolded inner panel, upright is wori=4 (0x10UL) and free 4-way
         * rotation is 0x1eUL. Only force Portrait 0x2UL for bili-universal when the user explicitly
         * locked orientation 1 in SpringBoard (or set zizhan_bili_legacy_wori1=1). Otherwise keep
         * all 4 orientations enabled so bili-universal matches wori=4 upright without 90-deg mismatch. */
        if ((orig & 0x1eUL) != 0x1eUL && !boot_option("zizhan_no_bili_compat=1")) {
            id capp = (fast_h || (hcls && method_abi(class_getInstanceMethod(hcls, abi->s_app), "@", 0, "")))
                          ? ((id(*)(id, SEL))objc_msgSend)(self, abi->s_app) : nil;
            if (capp) {
                SEL s_bid = sel_registerName("bundleIdentifier");
                id bid = method_abi(class_getInstanceMethod(object_getClass(capp), s_bid), "@", 0, "")
                             ? ((id(*)(id, SEL))objc_msgSend)(capp, s_bid) : nil;
                char bbuf[64] = "";
                if (bid && CFGetTypeID((CFTypeRef)bid) == CFStringGetTypeID() &&
                    CFStringGetCString((CFStringRef)bid, bbuf, sizeof(bbuf), kCFStringEncodingUTF8) &&
                    strcmp(bbuf, "tv.danmaku.bilianime") == 0) {
                    int sb_locked = 0;
                    long sb_lock_ori = 0;
                    zizhan_query_lock_manager(&sb_locked, &sb_lock_ori);
                    const int bili_legacy = boot_option("zizhan_bili_legacy_wori1=1") ? 1 : 0;
                    if (bili_legacy || (sb_locked && sb_lock_ori == 1L)) {
                        return 0x2UL;
                    }
                    return orig | 0x1eUL;
                }
            }
        }
        return orig;
    }
    id app=(fast_h || (hcls && method_abi(class_getInstanceMethod(hcls,abi->s_app),"@",0,"")))?
        ((id(*)(id,SEL))objc_msgSend)(self,abi->s_app):nil;
    if(!app) {
        return orig;
    }
    static Class cached_sbapp_cls;
    static SEL s_classic_sel;
    static int has_classic_abi;
    Class app_cls = object_getClass(app);
    if (app_cls != cached_sbapp_cls) {
        s_classic_sel = sel_registerName("isClassic");
        has_classic_abi = method_abi(class_getInstanceMethod(app_cls, s_classic_sel), "Bc", 0, "") ? 1 : 0;
        cached_sbapp_cls = app_cls;
    }
    int is_classic=has_classic_abi?
        (int)((BOOL(*)(id,SEL))objc_msgSend)(app,s_classic_sel):0;
    if(is_classic) {
        return orig;
    }
    unsigned long ipad_mask=0;int has_any=1;
    id cached=objc_getAssociatedObject(app,&scene_pad_mask_key);
    if(cached && CFGetTypeID((CFTypeRef)cached)==CFNumberGetTypeID()) {
        long long packed=0;
        if(CFNumberGetValue((CFNumberRef)cached,kCFNumberLongLongType,&packed)) {
            ipad_mask=(unsigned long)(packed&0xff);
            has_any=(int)((packed>>8)&1);
        }
    } else {
        SEL s_info=sel_registerName("info"),s_burl=sel_registerName("bundleURL");
        id info=method_abi(class_getInstanceMethod(object_getClass(app),s_info),"@",0,"")?
            ((id(*)(id,SEL))objc_msgSend)(app,s_info):nil;
        id burl=(info && method_abi(class_getInstanceMethod(object_getClass(info),s_burl),"@",0,""))?
            ((id(*)(id,SEL))objc_msgSend)(info,s_burl):nil;
        Class bcls=objc_lookUpClass("NSBundle");
        SEL s_bwith=sel_registerName("bundleWithURL:"),s_idict=sel_registerName("infoDictionary");
        id bundle=(burl && bcls && method_abi(class_getClassMethod(bcls,s_bwith),"@",1,"@"))?
            ((id(*)(Class,SEL,id))objc_msgSend)(bcls,s_bwith,burl):nil;
        CFDictionaryRef idict=(bundle && method_abi(class_getInstanceMethod(object_getClass(bundle),s_idict),"@",0,""))?
            (CFDictionaryRef)((id(*)(id,SEL))objc_msgSend)(bundle,s_idict):NULL;
        if(idict && CFGetTypeID((CFTypeRef)idict)==CFDictionaryGetTypeID()) {
            CFTypeRef pad_arr=CFDictionaryGetValue(idict,CFSTR("UISupportedInterfaceOrientations~ipad"));
            CFTypeRef base_arr=CFDictionaryGetValue(idict,CFSTR("UISupportedInterfaceOrientations"));
            CFTypeRef ph_arr=CFDictionaryGetValue(idict,CFSTR("UISupportedInterfaceOrientations~iphone"));
            ipad_mask=parse_orient_array_mask(pad_arr);
            has_any=(pad_arr!=NULL || base_arr!=NULL || ph_arr!=NULL)?1:0;
            long long packed=(long long)(ipad_mask&0xff)|((long long)has_any<<8);
            CFNumberRef num=CFNumberCreate(NULL,kCFNumberLongLongType,&packed);
            if(num){objc_setAssociatedObject(app,&scene_pad_mask_key,(id)num,OBJC_ASSOCIATION_RETAIN_NONATOMIC);CFRelease(num);}
        }
    }
    return zizhan_effective_pad_orient_mask(1,0,0,orig,ipad_mask,has_any);
}
static void query_sb_orient_state(id handle,long *live_out,int *locked_out,long *lock_ori_out,long *active_ori_out)
{
    const struct zizhan_scene_orient_abi *abi = zizhan_get_scene_orient_abi();
    long live=0,lock_ori=0,active_ori=0;
    int locked=0;
    if(handle) {
        Class hcls=object_getClass(handle);
        if((abi->handle_abi_ok && hcls==abi->sb_handle_cls) ||
           (hcls && method_abi(class_getInstanceMethod(hcls,abi->s_cur_ori),"qQ",0,""))) {
            live=((long(*)(id,SEL))objc_msgSend)(handle,abi->s_cur_ori);
        }
    }
    zizhan_query_lock_manager(&locked, &lock_ori);
    id app=abi->has_shared_app?
        ((id(*)(Class,SEL))objc_msgSend)(abi->ui_app_cls,abi->s_shared_app):nil;
    if(app) {
        static Class cached_app_inst_cls;
        static int has_active_ori;
        Class app_cls = object_getClass(app);
        if (app_cls != cached_app_inst_cls) {
            has_active_ori = method_abi(class_getInstanceMethod(app_cls, abi->s_active_ori), "qQ", 0, "") ? 1 : 0;
            cached_app_inst_cls = app_cls;
        }
        if(has_active_ori) {
            active_ori=((long(*)(id,SEL))objc_msgSend)(app,abi->s_active_ori);
        }
    }
    if(live_out) {
        *live_out=live;
    }
    if(locked_out) {
        *locked_out=locked;
    }
    if(lock_ori_out) {
        *lock_ori_out=lock_ori;
    }
    if(active_ori_out) {
        *active_ori_out=active_ori;
    }
}
static long zizhan_default_interface_orientation(id self,SEL selector)
{
    const struct zizhan_scene_orient_abi *abi = zizhan_get_scene_orient_abi();
    long (*orig_fn)(id,SEL)=__atomic_load_n(&scene_default_orient_original,__ATOMIC_ACQUIRE);
    long orig=orig_fn?orig_fn(self,selector):0;
    long live=0,lock_ori=0,active_ori=0;int locked=0,sup=0;
    query_sb_orient_state(self,&live,&locked,&lock_ori,&active_ori);
    long cand=zizhan_scene_orient_candidate(1,live!=0,locked,lock_ori,active_ori);
    Class hcls=object_getClass(self);
    if(cand>=1 && cand<=4 &&
       ((abi->handle_abi_ok && hcls==abi->sb_handle_cls) ||
        (hcls && method_abi(class_getInstanceMethod(hcls,abi->s_supports),"Bc",1,"q")))) {
        sup=(int)((BOOL(*)(id,SEL,long))objc_msgSend)(self,abi->s_supports,cand);
    }
    return zizhan_scene_launch_orient_override(1,live,orig,locked,lock_ori,active_ori,sup);
}
static long zizhan_launching_interface_orientation(id self,SEL selector,long req_ori)
{
    const struct zizhan_scene_orient_abi *abi = zizhan_get_scene_orient_abi();
    long (*orig_fn)(id,SEL,long)=__atomic_load_n(&scene_launching_orient_original,__ATOMIC_ACQUIRE);
    long orig=orig_fn?orig_fn(self,selector,req_ori):req_ori;
    long live=0,lock_ori=0,active_ori=0;int locked=0,sup=0;
    query_sb_orient_state(self,&live,&locked,&lock_ori,&active_ori);
    long cand=zizhan_scene_orient_candidate(1,live!=0,locked,lock_ori,active_ori);
    Class hcls=object_getClass(self);
    if(cand>=1 && cand<=4 &&
       ((abi->handle_abi_ok && hcls==abi->sb_handle_cls) ||
        (hcls && method_abi(class_getInstanceMethod(hcls,abi->s_supports),"Bc",1,"q")))) {
        sup=(int)((BOOL(*)(id,SEL,long))objc_msgSend)(self,abi->s_supports,cand);
    }
    long out=zizhan_scene_launch_orient_override(1,live,orig,locked,lock_ori,active_ori,sup);
    if(out!=orig && __atomic_fetch_add(&scene_orient_logs,1,__ATOMIC_RELAXED)<24) {
        fprintf(stderr,"Zizhan scene18: launch container orientation %ld -> %ld (req=%ld locked=%d lock_ori=%ld active=%ld)\n",
            orig,out,req_ori,locked,lock_ori,active_ori);
    }
    return out;
}
static void zizhan_modify_scene_settings(id self,SEL selector,id settings,id ctx,id entity)
{
    const struct zizhan_scene_orient_abi *abi = zizhan_get_scene_orient_abi();
    Class hcls=object_getClass(self);
    const int fast_h = (abi->handle_abi_ok && hcls == abi->sb_handle_cls) ? 1 : 0;
    int exists=1;
    if(fast_h || (hcls && method_abi(class_getInstanceMethod(hcls,abi->s_exists),"@",0,""))) {
        exists=((id(*)(id,SEL))objc_msgSend)(self,abi->s_exists)!=nil;
    }
    long chosen=0,before=-1,lock_ori=0,active_ori=0;
    int locked=0,sup=-1;
    if(!exists && settings &&
       ((BOOL(*)(id,SEL,SEL))objc_msgSend)(settings,abi->s_resp,abi->s_get_ori) &&
       ((BOOL(*)(id,SEL,SEL))objc_msgSend)(settings,abi->s_resp,abi->s_set_ori)) {
        before=((long(*)(id,SEL))objc_msgSend)(settings,abi->s_get_ori);
        query_sb_orient_state(NULL,&chosen,&locked,&lock_ori,&active_ori);
        chosen=0;
        long cand=zizhan_scene_orient_candidate(1,exists,locked,lock_ori,active_ori);
        sup=0;
        if(cand>=1 && cand<=4 &&
           (fast_h || method_abi(class_getInstanceMethod(hcls,abi->s_supports),"Bc",1,"q"))) {
            sup=(int)((BOOL(*)(id,SEL,long))objc_msgSend)(self,abi->s_supports,cand);
        }
        chosen=zizhan_scene_orient_apply(cand,before,sup);
        if(chosen) {
            ((void(*)(id,SEL,long))objc_msgSend)(settings,abi->s_set_ori,chosen);
        }
    }
    void (*orig_modify)(id,SEL,id,id,id)=__atomic_load_n(&scene_orient_original,__ATOMIC_ACQUIRE);
    if(orig_modify) {
        orig_modify(self,selector,settings,ctx,entity);
    }
    if (!exists && settings) {
        static atomic_uint sb_app_diag_logs = 0;
        id app = ((fast_h || (hcls && method_abi(class_getInstanceMethod(hcls, abi->s_app), "@", 0, "")))
                      ? ((id(*)(id, SEL))objc_msgSend)(self, abi->s_app) : nil);
        if (app && atomic_load(&sb_app_diag_logs) < 12u) {
            Class acls = object_getClass(app);
            SEL s_bid = sel_registerName("bundleIdentifier");
            SEL s_cls = sel_registerName("isClassic");
            SEL s_cm = sel_registerName("classicMode");
            SEL s_frm = sel_registerName("frame");
            id bid = (acls && method_abi(class_getInstanceMethod(acls, s_bid), "@", 0, ""))
                         ? ((id(*)(id, SEL))objc_msgSend)(app, s_bid) : nil;
            const char *bstr = (bid && CFGetTypeID((CFTypeRef)bid) == CFStringGetTypeID())
                                   ? CFStringGetCStringPtr((CFStringRef)bid, kCFStringEncodingUTF8) : NULL;
            char bbuf[96] = "";
            if (!bstr && bid && CFGetTypeID((CFTypeRef)bid) == CFStringGetTypeID()) {
                if (CFStringGetCString((CFStringRef)bid, bbuf, sizeof(bbuf), kCFStringEncodingUTF8)) {
                    bstr = bbuf;
                }
            }
            if (bstr && (strcmp(bstr, "tv.danmaku.bilianime") == 0 ||
                         strcmp(bstr, "com.zizhan.compatsuite") == 0 ||
                         strcmp(bstr, "com.apple.mobilesafari") == 0 ||
                         strcmp(bstr, "com.apple.camera") == 0)) {
                int is_cl = (acls && method_abi(class_getInstanceMethod(acls, s_cls), "Bc", 0, ""))
                                ? (int)((BOOL(*)(id, SEL))objc_msgSend)(app, s_cls) : -1;
                long cm = (acls && method_abi(class_getInstanceMethod(acls, s_cm), "qQ", 0, ""))
                              ? ((long(*)(id, SEL))objc_msgSend)(app, s_cm) : -1l;
                CGRect sf = CGRectZero;
                Class scls = object_getClass(settings);
                if (scls && ((BOOL(*)(id, SEL, SEL))objc_msgSend)(settings, abi->s_resp, s_frm)) {
                    sf = ((CGRect(*)(id, SEL))objc_msgSend)(settings, s_frm);
                }
                long aori = ((BOOL(*)(id, SEL, SEL))objc_msgSend)(settings, abi->s_resp, abi->s_get_ori)
                                ? ((long(*)(id, SEL))objc_msgSend)(settings, abi->s_get_ori) : -1l;
                atomic_fetch_add(&sb_app_diag_logs, 1u);
                fprintf(stderr, "ZIZHAN_SB_APP_DIAG: bid=%s isClassic=%d classicMode=%ld frame=%.0f,%.0f,%.0fx%.0f ori=%ld\n",
                        bstr, is_cl, cm, (double)sf.origin.x, (double)sf.origin.y,
                        (double)sf.size.width, (double)sf.size.height, aori);
            }
        }
    }
    if(chosen && settings) {
        long after=((long(*)(id,SEL))objc_msgSend)(settings,abi->s_get_ori);
        if(after!=chosen) {
            ((void(*)(id,SEL,long))objc_msgSend)(settings,abi->s_set_ori,chosen);
            after=((long(*)(id,SEL))objc_msgSend)(settings,abi->s_get_ori);
        }
        if(__atomic_fetch_add(&scene_orient_logs,1,__ATOMIC_RELAXED)<16) {
            fprintf(stderr,"Zizhan scene18: cold launch initial orientation %ld -> %ld (after=%ld locked=%d lock_ori=%ld active=%ld)\n",
                before,chosen,after,locked,lock_ori,active_ori);
        }
    } else if(!exists && __atomic_fetch_add(&scene_orient_logs,1,__ATOMIC_RELAXED)<8) {
        fprintf(stderr,"Zizhan scene18: cold launch kept orientation before=%ld locked=%d lock_ori=%ld active=%ld sup=%d\n",
            before,locked,lock_ori,active_ori,sup);
    }
}
static char zizhan_ipad_family_key;
static BOOL (*orig_sb_app_is_classic)(id, SEL) = NULL;
static long (*orig_sb_app_classic_mode)(id, SEL) = NULL;
static long (*orig_sb_app_def_classic_mode)(id, SEL) = NULL;
static int zizhan_sb_classic_installed = 0;

/* Returns 1 if an SBApplication declares UIDeviceFamily containing 2 (iPad-native/universal),
 * cached per SBApplication instance via associated object. */
static int zizhan_sb_app_supports_ipad(id app)
{
    if (!app) {
        return 0;
    }
    id cached = objc_getAssociatedObject(app, &zizhan_ipad_family_key);
    if (cached && CFGetTypeID((CFTypeRef)cached) == CFNumberGetTypeID()) {
        int val = 0;
        if (CFNumberGetValue((CFNumberRef)cached, kCFNumberIntType, &val)) {
            return val;
        }
    }
    int supports_ipad = 0;
    SEL s_info = sel_registerName("info");
    SEL s_burl = sel_registerName("bundleURL");
    id info = method_abi(class_getInstanceMethod(object_getClass(app), s_info), "@", 0, "")
                  ? ((id(*)(id, SEL))objc_msgSend)(app, s_info) : nil;
    id burl = (info && method_abi(class_getInstanceMethod(object_getClass(info), s_burl), "@", 0, ""))
                  ? ((id(*)(id, SEL))objc_msgSend)(info, s_burl) : nil;
    Class bcls = objc_lookUpClass("NSBundle");
    SEL s_bwith = sel_registerName("bundleWithURL:");
    SEL s_idict = sel_registerName("infoDictionary");
    id bundle = (burl && bcls && method_abi(class_getClassMethod(bcls, s_bwith), "@", 1, "@"))
                    ? ((id(*)(Class, SEL, id))objc_msgSend)(bcls, s_bwith, burl) : nil;
    CFDictionaryRef idict = (bundle && method_abi(class_getInstanceMethod(object_getClass(bundle), s_idict), "@", 0, ""))
                                ? (CFDictionaryRef)((id(*)(id, SEL))objc_msgSend)(bundle, s_idict) : NULL;
    if (idict && CFGetTypeID((CFTypeRef)idict) == CFDictionaryGetTypeID()) {
        CFTypeRef fam = CFDictionaryGetValue(idict, CFSTR("UIDeviceFamily"));
        if (fam && CFGetTypeID(fam) == CFArrayGetTypeID()) {
            const CFIndex n = CFArrayGetCount((CFArrayRef)fam);
            for (CFIndex i = 0; i < n; ++i) {
                CFTypeRef item = CFArrayGetValueAtIndex((CFArrayRef)fam, i);
                int fval = 0;
                if (item && CFGetTypeID(item) == CFNumberGetTypeID() &&
                    CFNumberGetValue((CFNumberRef)item, kCFNumberIntType, &fval) && fval == 2) {
                    supports_ipad = 1;
                    break;
                }
            }
        }
    }
    CFNumberRef num = CFNumberCreate(NULL, kCFNumberIntType, &supports_ipad);
    if (num) {
        objc_setAssociatedObject(app, &zizhan_ipad_family_key, (id)num, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
        CFRelease(num);
    }
    return supports_ipad;
}

static BOOL zizhan_sb_app_is_classic(id self, SEL selector)
{
    BOOL (*orig_fn)(id, SEL) = __atomic_load_n(&orig_sb_app_is_classic, __ATOMIC_ACQUIRE);
    const BOOL orig = orig_fn ? orig_fn(self, selector) : NO;
    if (!orig) {
        return NO;
    }
    if (zizhan_sb_app_supports_ipad(self)) {
        static atomic_uint fix_logs = 0;
        if (atomic_fetch_add(&fix_logs, 1u) < 12u) {
            SEL s_bid = sel_registerName("bundleIdentifier");
            id bid = method_abi(class_getInstanceMethod(object_getClass(self), s_bid), "@", 0, "")
                         ? ((id(*)(id, SEL))objc_msgSend)(self, s_bid) : nil;
            char bbuf[96] = "?";
            if (bid && CFGetTypeID((CFTypeRef)bid) == CFStringGetTypeID()) {
                (void)CFStringGetCString((CFStringRef)bid, bbuf, sizeof(bbuf), kCFStringEncodingUTF8);
            }
            fprintf(stderr, "ZIZHAN_SB_CLASSIC_FIX: bid=%s isClassic 1->0 (UIDeviceFamily=iPad)\n", bbuf);
        }
        return NO;
    }
    return orig;
}

static long zizhan_sb_app_classic_mode(id self, SEL selector)
{
    long (*orig_fn)(id, SEL) = __atomic_load_n(&orig_sb_app_classic_mode, __ATOMIC_ACQUIRE);
    const long orig = orig_fn ? orig_fn(self, selector) : 0l;
    if (orig != 0l && zizhan_sb_app_supports_ipad(self)) {
        return 0l;
    }
    return orig;
}

static long zizhan_sb_app_def_classic_mode(id self, SEL selector)
{
    long (*orig_fn)(id, SEL) = __atomic_load_n(&orig_sb_app_def_classic_mode, __ATOMIC_ACQUIRE);
    const long orig = orig_fn ? orig_fn(self, selector) : 0l;
    if (orig != 0l && zizhan_sb_app_supports_ipad(self)) {
        return 0l;
    }
    return orig;
}

static void zizhan_sb_classic_fix_policy(void)
{
    if (!springboard_process || __atomic_load_n(&zizhan_sb_classic_installed, __ATOMIC_ACQUIRE) ||
        boot_option("zizhan_no_classic_fix=1")) {
        return;
    }
    Class appCls = objc_lookUpClass("SBApplication");
    if (!appCls) {
        return;
    }
    int hooked_is = 0;
    int hooked_cm = 0;
    int hooked_dcm = 0;
    Method m_is = class_getInstanceMethod(appCls, sel_registerName("isClassic"));
    if (m_is && method_abi(m_is, "Bc", 0, "")) {
        IMP prev = method_getImplementation(m_is);
        if (prev && prev != (IMP)zizhan_sb_app_is_classic) {
            __atomic_store_n(&orig_sb_app_is_classic, (BOOL(*)(id, SEL))prev, __ATOMIC_RELEASE);
            (void)method_setImplementation(m_is, (IMP)zizhan_sb_app_is_classic);
            hooked_is = 1;
        }
    }
    Method m_cm = class_getInstanceMethod(appCls, sel_registerName("_classicMode"));
    if (m_cm && method_abi(m_cm, "qQ", 0, "")) {
        IMP prev = method_getImplementation(m_cm);
        if (prev && prev != (IMP)zizhan_sb_app_classic_mode) {
            __atomic_store_n(&orig_sb_app_classic_mode, (long(*)(id, SEL))prev, __ATOMIC_RELEASE);
            (void)method_setImplementation(m_cm, (IMP)zizhan_sb_app_classic_mode);
            hooked_cm = 1;
        }
    }
    Method m_dcm = class_getInstanceMethod(appCls, sel_registerName("_defaultClassicMode"));
    if (m_dcm && method_abi(m_dcm, "qQ", 0, "")) {
        IMP prev = method_getImplementation(m_dcm);
        if (prev && prev != (IMP)zizhan_sb_app_def_classic_mode) {
            __atomic_store_n(&orig_sb_app_def_classic_mode, (long(*)(id, SEL))prev, __ATOMIC_RELEASE);
            (void)method_setImplementation(m_dcm, (IMP)zizhan_sb_app_def_classic_mode);
            hooked_dcm = 1;
        }
    }
    __atomic_store_n(&zizhan_sb_classic_installed, (hooked_is || hooked_cm || hooked_dcm) ? 1 : 0, __ATOMIC_RELEASE);
    fprintf(stderr, "ZIZHAN_SB_CLASSIC_FIX: installed isClassic=%d _classicMode=%d _defaultClassicMode=%d\n",
            hooked_is, hooked_cm, hooked_dcm);
}

static void springboard_scene_orientation_policy(void)
{
    zizhan_sb_classic_fix_policy();
    if(!springboard_process || __atomic_load_n(&scene_orient_installed,__ATOMIC_ACQUIRE) ||
       boot_option("zizhan_scene_orient=0")) {
        return;
    }
    Class cls=objc_lookUpClass("SBDeviceApplicationSceneHandle");
    Class core=objc_lookUpClass("FBSSceneSettingsCore");
    if(!cls || !core)return;
    SEL sel=sel_registerName("_modifyApplicationSceneSettings:fromRequestContext:entity:");
    SEL sel_mask=sel_registerName("_mainSceneSupportedInterfaceOrientations");
    SEL sel_def=sel_registerName("defaultInterfaceOrientation");
    SEL sel_launch=sel_registerName("_launchingInterfaceOrientationForOrientation:");
    Method own=class_getInstanceMethod(cls,sel);
    Method sup=class_getInstanceMethod(class_getSuperclass(cls),sel);
    Method mask_own=class_getInstanceMethod(cls,sel_mask);
    Method mask_sup=class_getInstanceMethod(class_getSuperclass(cls),sel_mask);
    Method def_own=class_getInstanceMethod(cls,sel_def);
    Method launch_own=class_getInstanceMethod(cls,sel_launch);
    Method core_get=class_getInstanceMethod(core,sel_registerName("interfaceOrientation"));
    Method core_set=class_getInstanceMethod(core,sel_registerName("setInterfaceOrientation:"));
    if(!own || own==sup || !method_abi(own,"v",3,"@@@") ||
       !mask_own || mask_own==mask_sup || !method_abi(mask_own,"qQ",0,"") ||
       !def_own || !method_abi(def_own,"qQ",0,"") ||
       !launch_own || !(method_abi(launch_own,"qQ",1,"q") || method_abi(launch_own,"qQ",1,"Q")) ||
       !method_abi(core_get,"qQ",0,"") ||
       !(method_abi(core_set,"v",1,"q") || method_abi(core_set,"v",1,"Q")) ||
       !method_abi(class_getInstanceMethod(cls,sel_registerName("sceneIfExists")),"@",0,"") ||
       !method_abi(class_getInstanceMethod(cls,sel_registerName("_mainSceneSupportsInterfaceOrientation:")),"Bc",1,"q"))return;
    IMP p_mask=method_getImplementation(mask_own);
    IMP p_def=method_getImplementation(def_own);
    IMP p_launch=method_getImplementation(launch_own);
    IMP p_own=method_getImplementation(own);
    if(!p_mask || !p_def || !p_launch || !p_own) {
        return;
    }
    __atomic_store_n(&scene_supp_mask_original,(unsigned long(*)(id,SEL))p_mask,__ATOMIC_RELEASE);
    (void)method_setImplementation(mask_own,(IMP)zizhan_main_scene_supported_orientations);
    __atomic_store_n(&scene_default_orient_original,(long(*)(id,SEL))p_def,__ATOMIC_RELEASE);
    (void)method_setImplementation(def_own,(IMP)zizhan_default_interface_orientation);
    __atomic_store_n(&scene_launching_orient_original,(long(*)(id,SEL,long))p_launch,__ATOMIC_RELEASE);
    (void)method_setImplementation(launch_own,(IMP)zizhan_launching_interface_orientation);
    __atomic_store_n(&scene_orient_original,(void(*)(id,SEL,id,id,id))p_own,__ATOMIC_RELEASE);
    (void)method_setImplementation(own,(IMP)zizhan_modify_scene_settings);
    __atomic_store_n(&scene_orient_installed,true,__ATOMIC_RELEASE);
    fprintf(stderr,"Zizhan scene18: SBDeviceApplicationSceneHandle cold-launch orientation hook=%d\n",1);
}
static void apply_boot_orientation_lock(void *context)
{
    long target=(long)(intptr_t)context;
    id lm=singleton("SBOrientationLockManager");
    SEL s_lock=sel_registerName("lock:");
    if(!lm || target<1 || target>4 || !method_abi(class_getInstanceMethod(object_getClass(lm),s_lock),"v",1,"q")) {
        fprintf(stderr,"Zizhan scene18: boot orientation lock=%ld SKIP manager=%d\n",target,lm!=nil);
        return;
    }
    ((void(*)(id,SEL,long))objc_msgSend)(lm,s_lock,target);
    fprintf(stderr,"Zizhan scene18: applied boot orientation lock=%ld\n",target);
}

static int zizhan_cam_ctl_query(void);
static int zizhan_cam_ctl_query_fast(void)
{
    static int mib[4];
    static size_t mib_len = 0;
    static int mib_tried = 0;
    if (!mib_tried) {
        size_t n = 4;
        if (sysctlnametomib("kern.zizhan_cam_ctrl", mib, &n) == 0 && n > 0 && n <= 4) {
            mib_len = n;
        }
        mib_tried = 1;
    }
    if (mib_len > 0) {
        int out = 0;
        size_t out_sz = sizeof(out);
        if (sysctl(mib, (u_int)mib_len, &out, &out_sz, NULL, 0) == 0) {
            return out;
        }
    }
    return zizhan_cam_ctl_query();
}
static int zizhan_flag_exists(const char *path)
{
    struct stat st;
    return (path && lstat(path,&st)==0 && S_ISREG(st.st_mode))?1:0;
}
static void zizhan_flag_touch(const char *path)
{
    if(!path) {
        return;
    }
    int fd=open(path,O_WRONLY|O_CREAT|O_TRUNC|O_NOFOLLOW,0644);
    if(fd>=0) {
        (void)write(fd,"1\n",2);
        close(fd);
    }
}
static void zizhan_flag_unlink(const char *path)
{
    if(path) {
        (void)unlink(path);
    }
}
static id zizhan_cc_shared_controller(void)
{
    Class cls=objc_lookUpClass("SBControlCenterController");
    if(cls) {
        SEL s_if=sel_registerName("sharedInstanceIfExists");
        if(method_abi(class_getClassMethod(cls,s_if),"@",0,"")) {
            id ctrl=((id(*)(Class,SEL))objc_msgSend)(cls,s_if);
            if(ctrl) {
                return ctrl;
            }
        }
        SEL s_sh=sel_registerName("sharedInstance");
        if(method_abi(class_getClassMethod(cls,s_sh),"@",0,"")) {
            id ctrl=((id(*)(Class,SEL))objc_msgSend)(cls,s_sh);
            if(ctrl) {
                return ctrl;
            }
        }
    }
    /* 22H374 SpringBoard hosts SBControlCenterController per SBWindowScene rather than a class singleton. */
    Class app_cls=objc_lookUpClass("UIApplication");
    SEL s_shared=sel_registerName("sharedApplication");
    id app=(app_cls && method_abi(class_getClassMethod(app_cls,s_shared),"@",0,""))?
        ((id(*)(Class,SEL))objc_msgSend)(app_cls,s_shared):nil;
    if(!app) {
        return nil;
    }
    SEL s_ccc=sel_registerName("controlCenterController");
    SEL s_wsm=sel_registerName("windowSceneManager");
    if(method_abi(class_getInstanceMethod(object_getClass(app),s_wsm),"@",0,"")) {
        id wsm=((id(*)(id,SEL))objc_msgSend)(app,s_wsm);
        if(wsm) {
            SEL s_aws=sel_registerName("activeDisplayWindowScene");
            if(method_abi(class_getInstanceMethod(object_getClass(wsm),s_aws),"@",0,"")) {
                id ws=((id(*)(id,SEL))objc_msgSend)(wsm,s_aws);
                if(ws && method_abi(class_getInstanceMethod(object_getClass(ws),s_ccc),"@",0,"")) {
                    id ctrl=((id(*)(id,SEL))objc_msgSend)(ws,s_ccc);
                    if(ctrl) {
                        return ctrl;
                    }
                }
            }
        }
    }
    SEL s_scenes=sel_registerName("connectedScenes");
    if(method_abi(class_getInstanceMethod(object_getClass(app),s_scenes),"@",0,"")) {
        id scenes=((id(*)(id,SEL))objc_msgSend)(app,s_scenes);
        SEL s_all=sel_registerName("allObjects");
        if(scenes && method_abi(class_getInstanceMethod(object_getClass(scenes),s_all),"@",0,"")) {
            id arr=((id(*)(id,SEL))objc_msgSend)(scenes,s_all);
            CFIndex n=arr?CFArrayGetCount((CFArrayRef)arr):0;
            for(CFIndex i=0;i<n && i<16;++i) {
                id sc=(id)CFArrayGetValueAtIndex((CFArrayRef)arr,i);
                if(sc && method_abi(class_getInstanceMethod(object_getClass(sc),s_ccc),"@",0,"")) {
                    id ctrl=((id(*)(id,SEL))objc_msgSend)(sc,s_ccc);
                    if(ctrl) {
                        return ctrl;
                    }
                }
            }
        }
    }
    return nil;
}
static long zizhan_cc_current_presentation_state(void)
{
    id ctrl=zizhan_cc_shared_controller();
    if(!ctrl) {
        return -1L;
    }
    SEL s_vc=sel_registerName("viewController");
    if(!method_abi(class_getInstanceMethod(object_getClass(ctrl),s_vc),"@",0,"")) {
        return -1L;
    }
    id vc=((id(*)(id,SEL))objc_msgSend)(ctrl,s_vc);
    if(!vc) {
        return -1L;
    }
    SEL s_ps=sel_registerName("presentationState");
    if(!method_abi(class_getInstanceMethod(object_getClass(vc),s_ps),"qQ",0,"")) {
        return -1L;
    }
    return ((long(*)(id,SEL))objc_msgSend)(vc,s_ps);
}
static long zizhan_sb_active_orientation(void)
{
    Class app_cls=objc_lookUpClass("UIApplication");
    SEL s_shared=sel_registerName("sharedApplication");
    SEL s_active=sel_registerName("activeInterfaceOrientation");
    id app=(app_cls && method_abi(class_getClassMethod(app_cls,s_shared),"@",0,""))?
        ((id(*)(Class,SEL))objc_msgSend)(app_cls,s_shared):nil;
    if(app && method_abi(class_getInstanceMethod(object_getClass(app),s_active),"qQ",0,"")) {
        return ((long(*)(id,SEL))objc_msgSend)(app,s_active);
    }
    return -1L;
}
static long zizhan_sb_device_orientation(void)
{
    Class dev_cls=objc_lookUpClass("UIDevice");
    SEL s_cur=sel_registerName("currentDevice");
    SEL s_ori=sel_registerName("orientation");
    id dev=(dev_cls && method_abi(class_getClassMethod(dev_cls,s_cur),"@",0,""))?
        ((id(*)(Class,SEL))objc_msgSend)(dev_cls,s_cur):nil;
    if(dev && method_abi(class_getInstanceMethod(object_getClass(dev),s_ori),"qQ",0,"")) {
        return ((long(*)(id,SEL))objc_msgSend)(dev,s_ori);
    }
    return -1L;
}
static void zizhan_sb_window_tree_oris(long *home_ori_out, int *home_vis_out,
                                       long *sb_ori_out, long *cc_ori_out,
                                       int log_windows)
{
    long home_ori=-1L, sb_ori=-1L, cc_ori=-1L;
    int home_vis=0;
    Class win_cls=objc_lookUpClass("UIWindow");
    SEL s_allw=sel_registerName("allWindowsIncludingInternalWindows:onlyVisibleWindows:");
    id wins=nil;
    if(win_cls && method_abi(class_getClassMethod(win_cls,s_allw),"@",2,"BB")) {
        wins=((id(*)(Class,SEL,BOOL,BOOL))objc_msgSend)(win_cls,s_allw,YES,NO);
    } else if(win_cls && method_abi(class_getClassMethod(win_cls,s_allw),"@",2,"cc")) {
        wins=((id(*)(Class,SEL,BOOL,BOOL))objc_msgSend)(win_cls,s_allw,YES,NO);
    }
    SEL s_wori=sel_registerName("_windowInterfaceOrientation");
    SEL s_hidden=sel_registerName("isHidden");
    CFIndex nw=wins?CFArrayGetCount((CFArrayRef)wins):0;
    for(CFIndex wi=0;wi<nw && wi<32;++wi) {
        id w=(id)CFArrayGetValueAtIndex((CFArrayRef)wins,wi);
        if(!w) {
            continue;
        }
        const char *cname=object_getClassName(w);
        if(!cname) {
            continue;
        }
        const int is_home=(strcmp(cname,"SBHomeScreenWindow")==0);
        const int is_sb=(strcmp(cname,"SBStatusBarWindow")==0);
        const int is_cc=(strcmp(cname,"SBControlCenterWindow")==0);
        if(!is_home && !is_sb && !is_cc) {
            continue;
        }
        Class wcls=object_getClass(w);
        long wori=method_abi(class_getInstanceMethod(wcls,s_wori),"qQ",0,"")?
            ((long(*)(id,SEL))objc_msgSend)(w,s_wori):-1L;
        int hidden=method_abi(class_getInstanceMethod(wcls,s_hidden),"Bc",0,"")?
            (int)((BOOL(*)(id,SEL))objc_msgSend)(w,s_hidden):0;
        if(is_home) {
            home_ori=wori;
            home_vis=hidden?0:1;
        } else if(is_sb) {
            sb_ori=wori;
        } else if(is_cc) {
            cc_ori=wori;
        }
        if(log_windows) {
            orientation_log_window("SpringBoard",w);
        }
    }
    if(home_ori_out) {
        *home_ori_out=home_ori;
    }
    if(home_vis_out) {
        *home_vis_out=home_vis;
    }
    if(sb_ori_out) {
        *sb_ori_out=sb_ori;
    }
    if(cc_ori_out) {
        *cc_ori_out=cc_ori;
    }
}
static void zizhan_cc_sync_window_orientation(id main_vc);
static int g_sb_boot_seed_done=0;
static long g_cc_last_laid_out_ori=-1L;
static int g_hid_tilted_tok=-1;
static int g_sb_reassert_tok=-1;
static dispatch_once_t g_orient_notify_once;

static void zizhan_ensure_orient_notify_tokens(void)
{
    dispatch_once(&g_orient_notify_once,^{
        (void)notify_register_check(ZIZHAN_HID_LAST_TILTED_NOTIFY,&g_hid_tilted_tok);
        (void)notify_register_check(ZIZHAN_SB_REASSERT_ORIENT_NOTIFY,&g_sb_reassert_tok);
    });
}

static long zizhan_read_hid_last_tilted_ori(void)
{
    zizhan_ensure_orient_notify_tokens();
    uint64_t val=0ull;
    if(g_hid_tilted_tok!=-1 && notify_get_state(g_hid_tilted_tok,&val)==NOTIFY_STATUS_OK) {
        if(val>=1ull && val<=4ull) {
            return (long)val;
        }
    }
    return 0L;
}

static uint64_t zizhan_monotonic_ms_now(void)
{
    static mach_timebase_info_data_t tb = {0, 0};
    if (tb.denom == 0) {
        mach_timebase_info(&tb);
    }
    if (tb.denom == 0) {
        return 0ull;
    }
    return (mach_absolute_time() * tb.numer / tb.denom) / 1000000ull;
}

static void zizhan_log_orient_status(const char *tag)
{
    int locked=-1;
    long lock_ori=-1L;
    id lm=singleton("SBOrientationLockManager");
    if(lm) {
        Class lcls=object_getClass(lm);
        SEL s_locked=sel_registerName("isUserLocked");
        SEL s_lori=sel_registerName("userLockOrientation");
        if(method_abi(class_getInstanceMethod(lcls,s_locked),"Bc",0,"")) {
            locked=(int)((BOOL(*)(id,SEL))objc_msgSend)(lm,s_locked);
        }
        if(method_abi(class_getInstanceMethod(lcls,s_lori),"qQ",0,"")) {
            lock_ori=((long(*)(id,SEL))objc_msgSend)(lm,s_lori);
        }
    }
    long active_ori=zizhan_sb_active_orientation();
    long cc_state=zizhan_cc_current_presentation_state();
    long home_ori=-1L, sb_ori=-1L, cc_ori=-1L;
    int home_vis=0;
    zizhan_sb_window_tree_oris(&home_ori,&home_vis,&sb_ori,&cc_ori,1);
    fprintf(stderr,"Zizhan scene18: %s locked=%d lock_ori=%ld active_ori=%ld cc_state=%ld fold_flag=%d home_ori=%ld sb_ori=%ld cc_ori=%ld\n",
        tag?tag:"orient-status",locked,lock_ori,active_ori,cc_state,
        zizhan_flag_exists(ZIZHAN_FOLD_ORIENT_LOCK_FLAG),home_ori,sb_ori,cc_ori);
    fprintf(stderr,"Zizhan scene18: orient-detail dev_ori=%ld hid_tilted=%ld home_vis=%d cc_laid_ori=%ld seed_done=%d\n",
        zizhan_sb_device_orientation(),zizhan_read_hid_last_tilted_ori(),home_vis,
        g_cc_last_laid_out_ori,g_sb_boot_seed_done);
}

static void cover_orient_lock_watch(void *unused)
{
    (void)unused;
    static int was_closed=0;
    static int saved_state=0;
    static int boot_heal_done=0;
    static int boot_seed_done=0;
    static int unlock_fold_ori_enabled=-1;
    static int unfolded_seed_enabled=-1;
    static int orient_reassert_enabled=-1;
    static int fast_poll=-1;
    static unsigned sb_ready_posts=0u;
    static uint64_t last_sb_ready_ms=0ull;
    static long last_cc_synced_ori=-1L;
    static long last_mismatch_target=0L;
    static unsigned mismatch_streak=0u;
    static uint64_t last_reassert_ms=0ull;
    if(fast_poll<0) {
        fast_poll=boot_option("zizhan_cover_fast_poll=1")?1:0;
    }
    if(unlock_fold_ori_enabled<0) {
        unlock_fold_ori_enabled=boot_option("zizhan_unlock_fold_ori=0")?0:1;
    }
    if(unfolded_seed_enabled<0) {
        unfolded_seed_enabled=boot_option("zizhan_unfolded_seed_ori=0")?0:1;
    }
    if(orient_reassert_enabled<0) {
        orient_reassert_enabled=boot_option("zizhan_orient_reassert=0")?0:1;
    }
    const int q=zizhan_cam_ctl_query_fast();
    const int closed=(int)(((uint32_t)q>>6)&1u);
    id lm=singleton("SBOrientationLockManager");
    if(lm) {
        static Class cached_lcls;
        static SEL s_locked, s_lori, s_lock, s_unlock;
        static int has_locked, has_lori, has_lock, has_unlock;
        Class lcls=object_getClass(lm);
        if(lcls!=cached_lcls) {
            s_locked=sel_registerName("isUserLocked");
            s_lori=sel_registerName("userLockOrientation");
            s_lock=sel_registerName("lock:");
            s_unlock=sel_registerName("unlock");
            has_locked=method_abi(class_getInstanceMethod(lcls,s_locked),"Bc",0,"")?1:0;
            has_lori=method_abi(class_getInstanceMethod(lcls,s_lori),"qQ",0,"")?1:0;
            has_lock=method_abi(class_getInstanceMethod(lcls,s_lock),"v",1,"q")?1:0;
            has_unlock=method_abi(class_getInstanceMethod(lcls,s_unlock),"v",0,"")?1:0;
            cached_lcls=lcls;
        }
        int locked=0;
        long lock_ori=0;
        if(has_locked) {
            locked=(int)((BOOL(*)(id,SEL))objc_msgSend)(lm,s_locked);
        }
        if(has_lori) {
            lock_ori=((long(*)(id,SEL))objc_msgSend)(lm,s_lori);
        }
        if(!boot_heal_done && !closed) {
            const int has_fold_flag=zizhan_flag_exists(ZIZHAN_FOLD_ORIENT_LOCK_FLAG);
            const int has_cleaned_flag=zizhan_flag_exists(ZIZHAN_FOLD_LOCK1_CLEANED_FLAG);
            const int heal=zizhan_cover_orient_boot_heal_action(
                unlock_fold_ori_enabled,closed,locked,lock_ori,has_fold_flag,has_cleaned_flag);
            int healed=0;
            if(heal==-1 && has_unlock) {
                ((void(*)(id,SEL))objc_msgSend)(lm,s_unlock);
                zizhan_flag_unlink(ZIZHAN_FOLD_ORIENT_LOCK_FLAG);
                zizhan_flag_touch(ZIZHAN_FOLD_LOCK1_CLEANED_FLAG);
                healed=1;
                if(has_locked) {
                    locked=(int)((BOOL(*)(id,SEL))objc_msgSend)(lm,s_locked);
                }
                if(has_lori) {
                    lock_ori=((long(*)(id,SEL))objc_msgSend)(lm,s_lori);
                }
                fprintf(stderr,"Zizhan scene18: boot orient heal unlocked stale lock_ori=1 (fold_flag=%d cleaned=%d)\n",
                    has_fold_flag,has_cleaned_flag);
            } else if(heal==2) {
                zizhan_flag_unlink(ZIZHAN_FOLD_ORIENT_LOCK_FLAG);
                if(!has_cleaned_flag) {
                    zizhan_flag_touch(ZIZHAN_FOLD_LOCK1_CLEANED_FLAG);
                }
            } else if(heal==1) {
                zizhan_flag_touch(ZIZHAN_FOLD_LOCK1_CLEANED_FLAG);
            }
            boot_heal_done=1;
            fprintf(stderr,"Zizhan scene18: boot orient state locked=%d lock_ori=%ld active_ori=%ld healed=%d fold_flag=%d cleaned=%d\n",
                locked,lock_ori,zizhan_sb_active_orientation(),healed,has_fold_flag,has_cleaned_flag);
        }
        const int act=zizhan_cover_orient_lock_step(1,closed,&was_closed,&saved_state,locked,lock_ori);
        if(act==1 && has_lock) {
            ((void(*)(id,SEL,long))objc_msgSend)(lm,s_lock,1L);
            zizhan_flag_touch(ZIZHAN_FOLD_ORIENT_LOCK_FLAG);
            locked=1;
            lock_ori=1L;
            fprintf(stderr,"Zizhan scene18: cover folded -> locked portrait (wori=1, saved=%d)\n",saved_state);
        } else if(act==-1 && has_unlock) {
            ((void(*)(id,SEL))objc_msgSend)(lm,s_unlock);
            zizhan_flag_unlink(ZIZHAN_FOLD_ORIENT_LOCK_FLAG);
            locked=0;
            fprintf(stderr,"Zizhan scene18: cover unfolded -> restored free IMU orientation\n");
        } else if(act>=11 && act<=14 && has_lock) {
            ((void(*)(id,SEL,long))objc_msgSend)(lm,s_lock,(long)(act-10));
            zizhan_flag_unlink(ZIZHAN_FOLD_ORIENT_LOCK_FLAG);
            locked=1;
            lock_ori=(long)(act-10);
            fprintf(stderr,"Zizhan scene18: cover unfolded -> restored user lock=%d\n",act-10);
        }
        /* Phase 101C: Darwin notify handshake with backboardd sensors_thread so unfolded cold boot
         * resting flat on a desk receives a fresh 5 -> 4 HID orientation edge AFTER SpringBoard
         * has subscribed to CoreMotion. Never fires while folded or user-locked. */
        long active_ori=zizhan_sb_active_orientation();
        if(!closed && unfolded_seed_enabled && !boot_seed_done) {
            if(has_locked) {
                locked=(int)((BOOL(*)(id,SEL))objc_msgSend)(lm,s_locked);
            }
            if(locked) {
                boot_seed_done=1;
            } else if(active_ori==4L || (active_ori>=2L && active_ori<=4L)) {
                boot_seed_done=1;
            } else if(active_ori==1L) {
                const uint64_t now_ms=zizhan_monotonic_ms_now();
                if(sb_ready_posts<2u && (sb_ready_posts==0u || (now_ms>=last_sb_ready_ms && (now_ms-last_sb_ready_ms)>=3000ull))) {
                    sb_ready_posts++;
                    last_sb_ready_ms=now_ms;
                    (void)notify_post("dev.unixnu.zizhan.sb_orient_ready");
                    long home_ori=-1L, sb_ori=-1L, cc_ori=-1L;
                    int home_vis=0;
                    zizhan_sb_window_tree_oris(&home_ori,&home_vis,&sb_ori,&cc_ori,0);
                    fprintf(stderr,"Zizhan scene18: posted sb_orient_ready #%u (active_ori=%ld dev=%ld home=%ld sb=%ld)\n",
                        sb_ready_posts,active_ori,zizhan_sb_device_orientation(),home_ori,sb_ori);
                } else if(sb_ready_posts>=2u && now_ms>=last_sb_ready_ms && (now_ms-last_sb_ready_ms)>=3000ull) {
                    boot_seed_done=1;
                }
            }
        } else if(!unfolded_seed_enabled) {
            boot_seed_done=1;
        }
        g_sb_boot_seed_done=boot_seed_done;

        long home_ori=-1L, sb_ori=-1L, cc_ori=-1L;
        int home_vis=0;
        zizhan_sb_window_tree_oris(&home_ori,&home_vis,&sb_ori,&cc_ori,0);
        const long cc_state=zizhan_cc_current_presentation_state();
        if(active_ori>=1L && active_ori<=4L && cc_state<=0L &&
           (active_ori!=last_cc_synced_ori || (cc_ori>=1L && cc_ori!=active_ori) || g_cc_last_laid_out_ori!=active_ori)) {
            zizhan_cc_sync_window_orientation(nil);
            last_cc_synced_ori=active_ori;
        }

        /* Phase 102 (OBS-15): Reconcile dropped SBTraitsEmbeddedDisplayPipelineManager orientation
         * transitions (when active touch / Spotlight / CC deferred a 1..4 rotation right before FaceUp=5)
         * and any SBHomeScreenWindow / SBStatusBarWindow split-brain. */
        const long hid_tilted=zizhan_read_hid_last_tilted_ori();
        const long reassert_ori=zizhan_sb_reassert_target_orient(
            orient_reassert_enabled,closed,locked,cc_state,active_ori,
            home_ori,home_vis,sb_ori,hid_tilted,boot_seed_done);
        if(reassert_ori>=1L && reassert_ori<=4L) {
            if(reassert_ori==last_mismatch_target) {
                mismatch_streak++;
            } else {
                last_mismatch_target=reassert_ori;
                mismatch_streak=1u;
            }
            const uint64_t now_ms=zizhan_monotonic_ms_now();
            if(mismatch_streak>=2u && (last_reassert_ms==0ull || (now_ms>=last_reassert_ms && (now_ms-last_reassert_ms)>=3500ull))) {
                zizhan_ensure_orient_notify_tokens();
                if(g_sb_reassert_tok!=-1) {
                    (void)notify_set_state(g_sb_reassert_tok,(uint64_t)reassert_ori);
                    (void)notify_post(ZIZHAN_SB_REASSERT_ORIENT_NOTIFY);
                    last_reassert_ms=now_ms;
                    mismatch_streak=0u;
                    fprintf(stderr,"Zizhan scene18: reconciling orientation mismatch -> reassert=%ld (active=%ld home=%ld sb=%ld cc=%ld hid_tilted=%ld)\n",
                        reassert_ori,active_ori,home_ori,sb_ori,cc_ori,hid_tilted);
                }
            }
        } else {
            last_mismatch_target=0L;
            mismatch_streak=0u;
        }
    }
    const int64_t next_ns=((!boot_heal_done || (!closed && !boot_seed_done) || closed || fast_poll || mismatch_streak>0u)?450:1200)*(int64_t)NSEC_PER_MSEC;
    dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,next_ns),dispatch_get_main_queue(),NULL,cover_orient_lock_watch);
}

/* OBS-16: Control Center cold-boot prewarm + interactive pull-down layout sync + Page 1 module
 * container CAAnimation/visibility repair & premature paging continuation guard in SpringBoard
 * (ControlCenterUI, 22H374). Rollback switch: boot-arg zizhan_cc_first_pull_fix=0. */
struct zizhan_cc_layout_rect {
    unsigned long col;
    unsigned long row;
    unsigned long width;
    unsigned long height;
};
static ZizhanCcFirstPullState g_cc_first_pull_state;
static bool g_cc_hooks_installed;
static id (*cc_begin_pres_id_original)(id,SEL,BOOL,BOOL);
static void (*cc_begin_pres_void_original)(id,SEL,BOOL,BOOL);
static void (*cc_eval_cont_original)(id,SEL,CGPoint);
static void (*cc_update_pres_original)(id,SEL,id,id);
static void (*cc_end_pres_original)(id,SEL,id);
static void (*cc_set_pstate_original)(id,SEL,long);
static id (*cc_did_add_mod_id_original)(id,SEL,id);
static void (*cc_did_add_mod_void_original)(id,SEL,id);
static void (*sb_cc_will_present_original)(id,SEL);
static void (*sb_cc_pull_gesture_original)(id,SEL,id);

static void zizhan_cc_run_without_animation(void (^actions)(void))
{
    if(!actions) {
        return;
    }
    Class vcls=objc_lookUpClass("UIView");
    SEL s_noanim=sel_registerName("performWithoutAnimation:");
    if(vcls && method_abi(class_getClassMethod(vcls,s_noanim),"v",1,"@")) {
        ((void(*)(Class,SEL,void(^)(void)))objc_msgSend)(vcls,s_noanim,actions);
    } else {
        actions();
    }
}

static unsigned zizhan_cc_strip_view_layer_animations(id view)
{
    if(!view) {
        return 0u;
    }
    unsigned changed=0u;
    Class vcls=object_getClass(view);
    SEL s_layer=sel_registerName("layer");
    if(!method_abi(class_getInstanceMethod(vcls,s_layer),"@",0,"")) {
        return 0u;
    }
    id layer=((id(*)(id,SEL))objc_msgSend)(view,s_layer);
    if(!layer) {
        return 0u;
    }
    Class lcls=object_getClass(layer);
    SEL s_keys=sel_registerName("animationKeys");
    SEL s_rem=sel_registerName("removeAllAnimations");
    if(method_abi(class_getInstanceMethod(lcls,s_rem),"v",0,"")) {
        int has_keys=0;
        if(method_abi(class_getInstanceMethod(lcls,s_keys),"@",0,"")) {
            id keys=((id(*)(id,SEL))objc_msgSend)(layer,s_keys);
            if(keys && CFArrayGetCount((CFArrayRef)keys)>0) {
                has_keys=1;
            }
        }
        if(has_keys) {
            ((void(*)(id,SEL))objc_msgSend)(layer,s_rem);
            changed=1u;
        }
    }
    SEL s_lhid=sel_registerName("isHidden");
    SEL s_set_lhid=sel_registerName("setHidden:");
    if(method_abi(class_getInstanceMethod(lcls,s_lhid),"Bc",0,"") &&
       (method_abi(class_getInstanceMethod(lcls,s_set_lhid),"v",1,"B") ||
        method_abi(class_getInstanceMethod(lcls,s_set_lhid),"v",1,"c"))) {
        if(((BOOL(*)(id,SEL))objc_msgSend)(layer,s_lhid)) {
            ((void(*)(id,SEL,BOOL))objc_msgSend)(layer,s_set_lhid,NO);
            changed=1u;
        }
    }
    SEL s_op=sel_registerName("opacity");
    SEL s_set_op=sel_registerName("setOpacity:");
    if(method_abi(class_getInstanceMethod(lcls,s_op),"f",0,"") &&
       method_abi(class_getInstanceMethod(lcls,s_set_op),"v",1,"f")) {
        float op=((float(*)(id,SEL))objc_msgSend)(layer,s_op);
        if(isnan(op) || op<0.99f) {
            ((void(*)(id,SEL,float))objc_msgSend)(layer,s_set_op,1.0f);
            changed=1u;
        }
    }
    return changed;
}

static unsigned zizhan_cc_repair_one_container(id view, int force_strip_ca)
{
    if(!view) {
        return 0u;
    }
    unsigned changed=0u;
    Class vcls=object_getClass(view);
    SEL s_hid=sel_registerName("isHidden");
    SEL s_set_hid=sel_registerName("setHidden:");
    if(method_abi(class_getInstanceMethod(vcls,s_hid),"Bc",0,"") &&
       (method_abi(class_getInstanceMethod(vcls,s_set_hid),"v",1,"B") ||
        method_abi(class_getInstanceMethod(vcls,s_set_hid),"v",1,"c"))) {
        if(((BOOL(*)(id,SEL))objc_msgSend)(view,s_hid)) {
            ((void(*)(id,SEL,BOOL))objc_msgSend)(view,s_set_hid,NO);
            changed=1u;
        }
    }
    if(force_strip_ca) {
        if(zizhan_cc_strip_view_layer_animations(view)) {
            changed=1u;
        }
    }
    SEL s_alpha=sel_registerName("alpha");
    SEL s_set_alpha=sel_registerName("setAlpha:");
    SEL s_xform=sel_registerName("transform");
    SEL s_set_xform=sel_registerName("setTransform:");
    SEL s_needs=sel_registerName("setNeedsLayout");
    if(!method_abi(class_getInstanceMethod(vcls,s_alpha),"d",0,"") ||
       !method_abi(class_getInstanceMethod(vcls,s_set_alpha),"v",1,"d")) {
        return changed;
    }
    const double alpha=((double(*)(id,SEL))objc_msgSend)(view,s_alpha);
    CGAffineTransform tf=CGAffineTransformIdentity;
    const bool has_xf=method_abi(class_getInstanceMethod(vcls,s_xform),"{",0,"") &&
                      method_abi(class_getInstanceMethod(vcls,s_set_xform),"v",1,"{");
    if(has_xf) {
        tf=((CGAffineTransform(*)(id,SEL))objc_msgSend)(view,s_xform);
    }
    if(!changed && !zizhan_cc_needs_container_repair(alpha,tf.a,tf.b,tf.c,tf.d,tf.tx,tf.ty)) {
        return 0u;
    }
    ((void(*)(id,SEL,double))objc_msgSend)(view,s_set_alpha,1.0);
    if(has_xf) {
        ((void(*)(id,SEL,CGAffineTransform))objc_msgSend)(view,s_set_xform,CGAffineTransformIdentity);
    }
    if(method_abi(class_getInstanceMethod(vcls,s_needs),"v",0,"")) {
        ((void(*)(id,SEL))objc_msgSend)(view,s_needs);
    }
    return 1u;
}

static unsigned long zizhan_cc_expanded_module_count(id main_vc)
{
    if(!main_vc) {
        return 0UL;
    }
    SEL s_pvc=sel_registerName("pagingViewController");
    if(!method_abi(class_getInstanceMethod(object_getClass(main_vc),s_pvc),"@",0,"")) {
        return 0UL;
    }
    id pvc=((id(*)(id,SEL))objc_msgSend)(main_vc,s_pvc);
    if(!pvc) {
        return 0UL;
    }
    SEL s_exp=sel_registerName("expandedModuleCount");
    if(method_abi(class_getInstanceMethod(object_getClass(pvc),s_exp),"qQ",0,"")) {
        return ((unsigned long(*)(id,SEL))objc_msgSend)(pvc,s_exp);
    }
    return 0UL;
}

static unsigned zizhan_cc_repair_module_views(id main_vc, double snapped_progress, long pstate)
{
    if(!main_vc) {
        return 0u;
    }
    const unsigned long exp_cnt=zizhan_cc_expanded_module_count(main_vc);
    if(!zizhan_cc_should_repair_modules(1,snapped_progress,pstate,exp_cnt)) {
        return 0u;
    }
    const int strip_ca=zizhan_cc_should_strip_animations(1,snapped_progress,pstate,exp_cnt);
    zizhan_cc_sync_window_orientation(main_vc);
    Class vc_cls=object_getClass(main_vc);
    SEL s_enum=sel_registerName("enumerateOverlayModuleViewsWithBlock:");
    if(!method_abi(class_getInstanceMethod(vc_cls,s_enum),"v",1,"@")) {
        return 0u;
    }
    __block unsigned repaired=0u;
    __block unsigned visited=0u;
    zizhan_cc_run_without_animation(^{
        /* 1. Ensure top-level overlay & paging containers are visible, un-animated when settled,
         *    and laid out at current window bounds so module cells materialize immediately. */
        id root_view=nil, overlay_v=nil, paging_v=nil, pvc=nil;
        SEL s_view=sel_registerName("view");
        SEL s_ovc=sel_registerName("overlayContainerView");
        SEL s_pgv=sel_registerName("pagingView");
        SEL s_pvc=sel_registerName("pagingViewController");
        if(method_abi(class_getInstanceMethod(vc_cls,s_view),"@",0,"")) {
            root_view=((id(*)(id,SEL))objc_msgSend)(main_vc,s_view);
        }
        if(method_abi(class_getInstanceMethod(vc_cls,s_ovc),"@",0,"")) {
            overlay_v=((id(*)(id,SEL))objc_msgSend)(main_vc,s_ovc);
            repaired+=zizhan_cc_repair_one_container(overlay_v,strip_ca);
        }
        if(method_abi(class_getInstanceMethod(vc_cls,s_pgv),"@",0,"")) {
            paging_v=((id(*)(id,SEL))objc_msgSend)(main_vc,s_pgv);
            repaired+=zizhan_cc_repair_one_container(paging_v,strip_ca);
        }
        /* Restore overlayPageContentAlpha/Scale/Translation if interactivePagingCoordinator left Page 1 faded out. */
        SEL s_opca=sel_registerName("overlayPageContentAlpha");
        SEL s_set_opca=sel_registerName("setOverlayPageContentAlpha:");
        SEL s_set_opcs=sel_registerName("setOverlayPageContentScale:");
        SEL s_set_opct=sel_registerName("setOverlayPageContentTranslation:");
        if(method_abi(class_getInstanceMethod(vc_cls,s_opca),"d",0,"") &&
           method_abi(class_getInstanceMethod(vc_cls,s_set_opca),"v",1,"d")) {
            const double page_alpha=((double(*)(id,SEL))objc_msgSend)(main_vc,s_opca);
            if(isnan(page_alpha) || page_alpha<0.99) {
                ((void(*)(id,SEL,double))objc_msgSend)(main_vc,s_set_opca,1.0);
                if(method_abi(class_getInstanceMethod(vc_cls,s_set_opcs),"v",1,"d")) {
                    ((void(*)(id,SEL,double))objc_msgSend)(main_vc,s_set_opcs,1.0);
                }
                if(method_abi(class_getInstanceMethod(vc_cls,s_set_opct),"v",1,"{")) {
                    ((void(*)(id,SEL,CGPoint))objc_msgSend)(main_vc,s_set_opct,CGPointZero);
                }
                repaired++;
            }
        }
        if(method_abi(class_getInstanceMethod(vc_cls,s_pvc),"@",0,"")) {
            pvc=((id(*)(id,SEL))objc_msgSend)(main_vc,s_pvc);
            if(pvc && method_abi(class_getInstanceMethod(object_getClass(pvc),s_view),"@",0,"")) {
                id pv=((id(*)(id,SEL))objc_msgSend)(pvc,s_view);
                if(pv) {
                    repaired+=zizhan_cc_repair_one_container(pv,strip_ca);
                    SEL s_lay=sel_registerName("layoutIfNeeded");
                    if(method_abi(class_getInstanceMethod(object_getClass(pv),s_lay),"v",0,"")) {
                        ((void(*)(id,SEL))objc_msgSend)(pv,s_lay);
                    }
                }
            }
        }

        /* 2. Repair every module container view, intermediate page cell superview, and ca/c2 animation containers. */
        SEL s_ca=sel_registerName("caAnimationContainerView");
        SEL s_c2=sel_registerName("c2AnimationContainerView");
        SEL s_ccv=sel_registerName("contentContainerView");
        SEL s_sup=sel_registerName("superview");
        void (^blk)(id, struct zizhan_cc_layout_rect)=^(id mod_view, struct zizhan_cc_layout_rect rect) {
            (void)rect;
            if(!mod_view) {
                return;
            }
            visited++;
            repaired+=zizhan_cc_repair_one_container(mod_view,strip_ca);
            Class mcls=object_getClass(mod_view);
            if(method_abi(class_getInstanceMethod(mcls,s_ca),"@",0,"")) {
                id ca_v=((id(*)(id,SEL))objc_msgSend)(mod_view,s_ca);
                repaired+=zizhan_cc_repair_one_container(ca_v,strip_ca);
            }
            if(method_abi(class_getInstanceMethod(mcls,s_c2),"@",0,"")) {
                id c2_v=((id(*)(id,SEL))objc_msgSend)(mod_view,s_c2);
                repaired+=zizhan_cc_repair_one_container(c2_v,strip_ca);
            }
            if(method_abi(class_getInstanceMethod(mcls,s_ccv),"@",0,"")) {
                id cc_v=((id(*)(id,SEL))objc_msgSend)(mod_view,s_ccv);
                repaired+=zizhan_cc_repair_one_container(cc_v,strip_ca);
            }
            /* Walk up intermediate page cell views (stopping before pagingView / overlayContainerView / root_view;
             * never reset scroll-view bounds/transform on pagingView itself). */
            id cur=mod_view;
            for(unsigned depth=0u;depth<3u && cur;++depth) {
                Class ccls=object_getClass(cur);
                if(!method_abi(class_getInstanceMethod(ccls,s_sup),"@",0,"")) {
                    break;
                }
                id par=((id(*)(id,SEL))objc_msgSend)(cur,s_sup);
                if(!par || par==paging_v || par==overlay_v || par==root_view) {
                    break;
                }
                const char *pname=object_getClassName(par);
                if(pname && strstr(pname,"ScrollView")!=NULL) {
                    break;
                }
                repaired+=zizhan_cc_repair_one_container(par,strip_ca);
                cur=par;
            }
        };
        ((void(*)(id,SEL,void(^)(id,struct zizhan_cc_layout_rect)))objc_msgSend)(main_vc,s_enum,blk);
    });
    g_cc_first_pull_state.repair_passes++;
    g_cc_first_pull_state.repaired_containers+=repaired;
    if(repaired>0u) {
        fprintf(stderr,"Zizhan cc18: repaired %u/%u module containers (snapped=%.2f state=%ld strip=%d)\n",
            repaired,visited,snapped_progress,pstate,strip_ca);
    }
    return repaired;
}

static void zizhan_cc_schedule_settled_repairs(id main_vc)
{
    if(!main_vc) {
        return;
    }
    const int64_t delays_ms[2]={20,90};
    for(unsigned i=0u;i<2u;++i) {
        id retained_vc=((id(*)(id,SEL))objc_msgSend)(main_vc,sel_registerName("retain"));
        if(!retained_vc) {
            continue;
        }
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW,delays_ms[i]*(int64_t)NSEC_PER_MSEC),
            dispatch_get_main_queue(),^{
                long ps=0L;
                SEL s_ps=sel_registerName("presentationState");
                if(method_abi(class_getInstanceMethod(object_getClass(retained_vc),s_ps),"qQ",0,"")) {
                    ps=((long(*)(id,SEL))objc_msgSend)(retained_vc,s_ps);
                }
                if(ps==2L) {
                    (void)zizhan_cc_repair_module_views(retained_vc,1.0,2L);
                }
                ((void(*)(id,SEL))objc_msgSend)(retained_vc,sel_registerName("release"));
            });
    }
}

static void zizhan_cc_sync_window_orientation(id main_vc)
{
    long active_ori=zizhan_sb_active_orientation();
    if(active_ori<1L || active_ori>4L) {
        return;
    }
    id ctrl=zizhan_cc_shared_controller();
    if(ctrl) {
        SEL s_upd=sel_registerName("_updateWindowOrientation");
        if(method_abi(class_getInstanceMethod(object_getClass(ctrl),s_upd),"v",0,"")) {
            ((void(*)(id,SEL))objc_msgSend)(ctrl,s_upd);
        }
    }
    id vc=main_vc;
    if(!vc && ctrl) {
        SEL s_vc=sel_registerName("viewController");
        if(method_abi(class_getInstanceMethod(object_getClass(ctrl),s_vc),"@",0,"")) {
            vc=((id(*)(id,SEL))objc_msgSend)(ctrl,s_vc);
        }
    }
    id win=nil;
    if(ctrl) {
        SEL s_win=sel_registerName("window");
        if(method_abi(class_getInstanceMethod(object_getClass(ctrl),s_win),"@",0,"")) {
            win=((id(*)(id,SEL))objc_msgSend)(ctrl,s_win);
        }
    }
    int vc_loaded=0;
    id vc_view=nil;
    if(vc) {
        Class vc_cls=object_getClass(vc);
        SEL s_loaded=sel_registerName("isViewLoaded");
        SEL s_view=sel_registerName("view");
        if(method_abi(class_getInstanceMethod(vc_cls,s_loaded),"Bc",0,"")) {
            vc_loaded=(int)((BOOL(*)(id,SEL))objc_msgSend)(vc,s_loaded);
        } else {
            vc_loaded=1;
        }
        if(vc_loaded && method_abi(class_getInstanceMethod(vc_cls,s_view),"@",0,"")) {
            vc_view=((id(*)(id,SEL))objc_msgSend)(vc,s_view);
        }
    }
    if(!win && vc_view) {
        SEL s_win=sel_registerName("window");
        if(method_abi(class_getInstanceMethod(object_getClass(vc_view),s_win),"@",0,"")) {
            win=((id(*)(id,SEL))objc_msgSend)(vc_view,s_win);
        }
    }
    if(!win) {
        return;
    }
    Class wcls=object_getClass(win);
    SEL s_wori=sel_registerName("_windowInterfaceOrientation");
    SEL s_bounds=sel_registerName("bounds");
    if(!method_abi(class_getInstanceMethod(wcls,s_wori),"qQ",0,"")) {
        return;
    }
    long cur_ori=((long(*)(id,SEL))objc_msgSend)(win,s_wori);
    CGRect win_bounds=CGRectZero;
    if(method_abi(class_getInstanceMethod(wcls,s_bounds),"{",0,"")) {
        win_bounds=((CGRect(*)(id,SEL))objc_msgSend)(win,s_bounds);
    }
    CGRect vc_bounds=win_bounds;
    if(vc_view && method_abi(class_getInstanceMethod(object_getClass(vc_view),s_bounds),"{",0,"")) {
        vc_bounds=((CGRect(*)(id,SEL))objc_msgSend)(vc_view,s_bounds);
    }
    if(!zizhan_cc_layout_needs_sync(cur_ori,active_ori,g_cc_last_laid_out_ori,
        win_bounds.size.width,win_bounds.size.height,vc_view!=nil?1:0,
        vc_bounds.size.width,vc_bounds.size.height)) {
        return;
    }
    __block CGRect final_bounds=win_bounds;
    zizhan_cc_run_without_animation(^{
        SEL s_needs=sel_registerName("setNeedsLayout");
        SEL s_lay=sel_registerName("layoutIfNeeded");
        if(cur_ori!=active_ori) {
            SEL s_leg=sel_registerName("_legacySetRotatableViewOrientation:updateStatusBar:duration:force:");
            SEL s_rot=sel_registerName("_rotateWindowToOrientation:updateStatusBar:duration:skipCallbacks:");
            SEL s_set=sel_registerName("_setWindowInterfaceOrientation:");
            if(method_abi(class_getInstanceMethod(wcls,s_leg),"v",4,"qBdB") ||
               method_abi(class_getInstanceMethod(wcls,s_leg),"v",4,"qcdc")) {
                ((void(*)(id,SEL,long,BOOL,double,BOOL))objc_msgSend)(win,s_leg,active_ori,NO,0.0,YES);
            } else if(method_abi(class_getInstanceMethod(wcls,s_rot),"v",4,"qBdB") ||
                      method_abi(class_getInstanceMethod(wcls,s_rot),"v",4,"qcdc")) {
                ((void(*)(id,SEL,long,BOOL,double,BOOL))objc_msgSend)(win,s_rot,active_ori,NO,0.0,NO);
            } else if(method_abi(class_getInstanceMethod(wcls,s_set),"v",1,"q")) {
                ((void(*)(id,SEL,long))objc_msgSend)(win,s_set,active_ori);
            }
            if(method_abi(class_getInstanceMethod(wcls,s_needs),"v",0,"")) {
                ((void(*)(id,SEL))objc_msgSend)(win,s_needs);
            }
            if(method_abi(class_getInstanceMethod(wcls,s_lay),"v",0,"")) {
                ((void(*)(id,SEL))objc_msgSend)(win,s_lay);
            }
        }
        if(method_abi(class_getInstanceMethod(wcls,s_bounds),"{",0,"")) {
            final_bounds=((CGRect(*)(id,SEL))objc_msgSend)(win,s_bounds);
        }
        if(vc_view) {
            Class vv_cls=object_getClass(vc_view);
            SEL s_frame=sel_registerName("frame");
            SEL s_set_frame=sel_registerName("setFrame:");
            if(final_bounds.size.width>1.0 && final_bounds.size.height>1.0 &&
               method_abi(class_getInstanceMethod(vv_cls,s_frame),"{",0,"") &&
               method_abi(class_getInstanceMethod(vv_cls,s_set_frame),"v",1,"{")) {
                CGRect cur_f=((CGRect(*)(id,SEL))objc_msgSend)(vc_view,s_frame);
                if(fabs(cur_f.origin.x-final_bounds.origin.x)>0.5 ||
                   fabs(cur_f.origin.y-final_bounds.origin.y)>0.5 ||
                   fabs(cur_f.size.width-final_bounds.size.width)>0.5 ||
                   fabs(cur_f.size.height-final_bounds.size.height)>0.5) {
                    ((void(*)(id,SEL,CGRect))objc_msgSend)(vc_view,s_set_frame,final_bounds);
                }
            }
            if(method_abi(class_getInstanceMethod(vv_cls,s_needs),"v",0,"")) {
                ((void(*)(id,SEL))objc_msgSend)(vc_view,s_needs);
            }
            if(method_abi(class_getInstanceMethod(vv_cls,s_lay),"v",0,"")) {
                ((void(*)(id,SEL))objc_msgSend)(vc_view,s_lay);
            }
            if(vc) {
                SEL s_pvc=sel_registerName("pagingViewController");
                SEL s_view=sel_registerName("view");
                if(method_abi(class_getInstanceMethod(object_getClass(vc),s_pvc),"@",0,"")) {
                    id pvc=((id(*)(id,SEL))objc_msgSend)(vc,s_pvc);
                    if(pvc && method_abi(class_getInstanceMethod(object_getClass(pvc),s_view),"@",0,"")) {
                        id pv=((id(*)(id,SEL))objc_msgSend)(pvc,s_view);
                        if(pv) {
                            Class pv_cls=object_getClass(pv);
                            if(method_abi(class_getInstanceMethod(pv_cls,s_needs),"v",0,"")) {
                                ((void(*)(id,SEL))objc_msgSend)(pv,s_needs);
                            }
                            if(method_abi(class_getInstanceMethod(pv_cls,s_lay),"v",0,"")) {
                                ((void(*)(id,SEL))objc_msgSend)(pv,s_lay);
                            }
                        }
                    }
                }
            }
            g_cc_last_laid_out_ori=active_ori;
        }
    });
    long after_ori=((long(*)(id,SEL))objc_msgSend)(win,s_wori);
    if(cur_ori!=after_ori) {
        fprintf(stderr,"Zizhan cc18: synced CC window orientation %ld -> %ld (active=%ld bounds=%.0fx%.0f)\n",
            cur_ori,after_ori,active_ori,final_bounds.size.width,final_bounds.size.height);
    } else {
        fprintf(stderr,"Zizhan cc18: relaid out CC view hierarchy for active=%ld bounds=%.0fx%.0f\n",
            active_ori,final_bounds.size.width,final_bounds.size.height);
    }
}

static void zizhan_cc_after_begin_presentation(id self, int is_first)
{
    if(is_first && self) {
        SEL s_pvc=sel_registerName("pagingViewController");
        if(method_abi(class_getInstanceMethod(object_getClass(self),s_pvc),"@",0,"")) {
            id pvc=((id(*)(id,SEL))objc_msgSend)(self,s_pvc);
            SEL s_def=sel_registerName("scrollToDefaultPageAnimated:completion:");
            if(pvc && (method_abi(class_getInstanceMethod(object_getClass(pvc),s_def),"v",2,"B@") ||
                       method_abi(class_getInstanceMethod(object_getClass(pvc),s_def),"v",2,"c@"))) {
                ((void(*)(id,SEL,BOOL,id))objc_msgSend)(pvc,s_def,NO,nil);
                fprintf(stderr,"Zizhan cc18: first presentation -> scrollToDefaultPage\n");
            }
        }
    }
}

static id zizhan_cc_begin_presentation_id(id self, SEL selector, BOOL animated, BOOL interactive)
{
    zizhan_cc_sync_window_orientation(self);
    const int is_first=zizhan_cc_on_begin_presentation(&g_cc_first_pull_state,1);
    id (*orig)(id,SEL,BOOL,BOOL)=__atomic_load_n(&cc_begin_pres_id_original,__ATOMIC_ACQUIRE);
    id ret=orig?orig(self,selector,animated,interactive):nil;
    zizhan_cc_after_begin_presentation(self,is_first);
    return ret;
}

static void zizhan_cc_begin_presentation_void(id self, SEL selector, BOOL animated, BOOL interactive)
{
    zizhan_cc_sync_window_orientation(self);
    const int is_first=zizhan_cc_on_begin_presentation(&g_cc_first_pull_state,1);
    void (*orig)(id,SEL,BOOL,BOOL)=__atomic_load_n(&cc_begin_pres_void_original,__ATOMIC_ACQUIRE);
    if(orig) {
        orig(self,selector,animated,interactive);
    }
    zizhan_cc_after_begin_presentation(self,is_first);
}

static void zizhan_cc_eval_continuation(id self, SEL selector, CGPoint location)
{
    if(zizhan_cc_should_suppress_continuation(&g_cc_first_pull_state,1)) {
        if(g_cc_first_pull_state.suppress_continuation_count<=4u) {
            fprintf(stderr,"Zizhan cc18: suppressed premature paging continuation #%u on first pull\n",
                g_cc_first_pull_state.suppress_continuation_count);
        }
        return;
    }
    void (*orig)(id,SEL,CGPoint)=__atomic_load_n(&cc_eval_cont_original,__ATOMIC_ACQUIRE);
    if(orig) {
        orig(self,selector,location);
    }
}

static void zizhan_cc_update_presentation(id self, SEL selector, id state, id completion)
{
    void (*orig)(id,SEL,id,id)=__atomic_load_n(&cc_update_pres_original,__ATOMIC_ACQUIRE);
    if(orig) {
        orig(self,selector,state,completion);
    }
    if(!self) {
        return;
    }
    double snapped=0.0;
    if(state) {
        SEL s_snap=sel_registerName("snappedPresentationProgress");
        if(method_abi(class_getInstanceMethod(object_getClass(state),s_snap),"d",0,"")) {
            snapped=((double(*)(id,SEL))objc_msgSend)(state,s_snap);
        }
    }
    long pstate=0L;
    SEL s_ps=sel_registerName("presentationState");
    if(method_abi(class_getInstanceMethod(object_getClass(self),s_ps),"qQ",0,"")) {
        pstate=((long(*)(id,SEL))objc_msgSend)(self,s_ps);
    }
    if(zizhan_cc_should_repair_modules(1,snapped,pstate,zizhan_cc_expanded_module_count(self))) {
        (void)zizhan_cc_repair_module_views(self,snapped,pstate);
        id retained_vc=((id(*)(id,SEL))objc_msgSend)(self,sel_registerName("retain"));
        dispatch_async(dispatch_get_main_queue(),^{
            if(retained_vc) {
                long late_ps=0L;
                SEL s_lps=sel_registerName("presentationState");
                if(method_abi(class_getInstanceMethod(object_getClass(retained_vc),s_lps),"qQ",0,"")) {
                    late_ps=((long(*)(id,SEL))objc_msgSend)(retained_vc,s_lps);
                }
                if(late_ps==2L || late_ps==1L) {
                    (void)zizhan_cc_repair_module_views(retained_vc,snapped,late_ps);
                }
                ((void(*)(id,SEL))objc_msgSend)(retained_vc,sel_registerName("release"));
            }
        });
    }
}

static void zizhan_cc_end_presentation(id self, SEL selector, id uuid)
{
    void (*orig)(id,SEL,id)=__atomic_load_n(&cc_end_pres_original,__ATOMIC_ACQUIRE);
    if(orig) {
        orig(self,selector,uuid);
    }
    if(!self) {
        return;
    }
    long pstate=0L;
    SEL s_ps=sel_registerName("presentationState");
    if(method_abi(class_getInstanceMethod(object_getClass(self),s_ps),"qQ",0,"")) {
        pstate=((long(*)(id,SEL))objc_msgSend)(self,s_ps);
    }
    if(pstate==2L) {
        (void)zizhan_cc_repair_module_views(self,1.0,pstate);
        zizhan_cc_schedule_settled_repairs(self);
    }
    zizhan_cc_on_end_presentation(&g_cc_first_pull_state,pstate);
}

static void zizhan_cc_set_presentation_state(id self, SEL selector, long new_state)
{
    void (*orig)(id,SEL,long)=__atomic_load_n(&cc_set_pstate_original,__ATOMIC_ACQUIRE);
    if(orig) {
        orig(self,selector,new_state);
    }
    if(!self) {
        return;
    }
    if(new_state==2L) {
        (void)zizhan_cc_repair_module_views(self,1.0,2L);
        zizhan_cc_schedule_settled_repairs(self);
        zizhan_cc_on_end_presentation(&g_cc_first_pull_state,2L);
    }
}

static void zizhan_cc_after_did_add_module(id self)
{
    if(!self) {
        return;
    }
    long pstate=0L;
    SEL s_ps=sel_registerName("presentationState");
    if(method_abi(class_getInstanceMethod(object_getClass(self),s_ps),"qQ",0,"")) {
        pstate=((long(*)(id,SEL))objc_msgSend)(self,s_ps);
    }
    if(pstate==2L) {
        (void)zizhan_cc_repair_module_views(self,1.0,2L);
    } else if(pstate==1L) {
        id retained_vc=((id(*)(id,SEL))objc_msgSend)(self,sel_registerName("retain"));
        if(retained_vc) {
            dispatch_async(dispatch_get_main_queue(),^{
                long late_ps=0L;
                if(method_abi(class_getInstanceMethod(object_getClass(retained_vc),s_ps),"qQ",0,"")) {
                    late_ps=((long(*)(id,SEL))objc_msgSend)(retained_vc,s_ps);
                }
                if(late_ps==2L || late_ps==1L) {
                    (void)zizhan_cc_repair_module_views(retained_vc,1.0,late_ps);
                }
                ((void(*)(id,SEL))objc_msgSend)(retained_vc,sel_registerName("release"));
            });
        }
    }
}

static id zizhan_cc_did_add_module_id(id self, SEL selector, id pvc)
{
    id (*orig)(id,SEL,id)=__atomic_load_n(&cc_did_add_mod_id_original,__ATOMIC_ACQUIRE);
    id ret=orig?orig(self,selector,pvc):nil;
    zizhan_cc_after_did_add_module(self);
    return ret;
}

static void zizhan_cc_did_add_module_void(id self, SEL selector, id pvc)
{
    void (*orig)(id,SEL,id)=__atomic_load_n(&cc_did_add_mod_void_original,__ATOMIC_ACQUIRE);
    if(orig) {
        orig(self,selector,pvc);
    }
    zizhan_cc_after_did_add_module(self);
}

static void zizhan_sb_cc_will_present(id self, SEL selector)
{
    id vc=nil;
    if(self) {
        SEL s_vc=sel_registerName("viewController");
        if(method_abi(class_getInstanceMethod(object_getClass(self),s_vc),"@",0,"")) {
            vc=((id(*)(id,SEL))objc_msgSend)(self,s_vc);
        }
    }
    zizhan_cc_sync_window_orientation(vc);
    void (*orig)(id,SEL)=__atomic_load_n(&sb_cc_will_present_original,__ATOMIC_ACQUIRE);
    if(orig) {
        orig(self,selector);
    }
}

static void zizhan_sb_cc_handle_pull_gesture(id self, SEL selector, id gesture)
{
    long gstate=0L;
    if(gesture) {
        SEL s_gst=sel_registerName("state");
        if(method_abi(class_getInstanceMethod(object_getClass(gesture),s_gst),"qQ",0,"")) {
            gstate=((long(*)(id,SEL))objc_msgSend)(gesture,s_gst);
        }
    }
    id vc=nil;
    long pstate=0L;
    if(self) {
        SEL s_vc=sel_registerName("viewController");
        if(method_abi(class_getInstanceMethod(object_getClass(self),s_vc),"@",0,"")) {
            vc=((id(*)(id,SEL))objc_msgSend)(self,s_vc);
        }
    }
    if(vc) {
        SEL s_ps=sel_registerName("presentationState");
        if(method_abi(class_getInstanceMethod(object_getClass(vc),s_ps),"qQ",0,"")) {
            pstate=((long(*)(id,SEL))objc_msgSend)(vc,s_ps);
        }
    }
    if(zizhan_cc_should_presync_gesture(1,pstate,gstate)) {
        zizhan_cc_sync_window_orientation(vc);
    }
    void (*orig)(id,SEL,id)=__atomic_load_n(&sb_cc_pull_gesture_original,__ATOMIC_ACQUIRE);
    if(orig) {
        orig(self,selector,gesture);
    }
}

static void springboard_cc_first_pull_policy(void)
{
    if(!springboard_process || __atomic_load_n(&g_cc_hooks_installed,__ATOMIC_ACQUIRE) ||
       boot_option("zizhan_cc_first_pull_fix=0")) {
        return;
    }
    Class cls=objc_lookUpClass("CCUIMainViewController");
    if(!cls) {
        return;
    }
    Method m_begin=class_getInstanceMethod(cls,sel_registerName("_beginPresentationAnimated:interactive:"));
    Method m_eval=class_getInstanceMethod(cls,sel_registerName("_evaluatePresentationContinuationIntoPagingWithLocation:"));
    Method m_upd=class_getInstanceMethod(cls,sel_registerName("_updatePresentationForTransitionState:withCompletionHander:"));
    Method m_end=class_getInstanceMethod(cls,sel_registerName("_endPresentationWithUUID:"));
    int hooked=0;
    if(m_begin && (method_abi(m_begin,"@",2,"BB") || method_abi(m_begin,"@",2,"cc"))) {
        IMP p=method_getImplementation(m_begin);
        if(p) {
            __atomic_store_n(&cc_begin_pres_id_original,(id(*)(id,SEL,BOOL,BOOL))p,__ATOMIC_RELEASE);
            (void)method_setImplementation(m_begin,(IMP)zizhan_cc_begin_presentation_id);
            hooked++;
        }
    } else if(m_begin && (method_abi(m_begin,"v",2,"BB") || method_abi(m_begin,"v",2,"cc"))) {
        IMP p=method_getImplementation(m_begin);
        if(p) {
            __atomic_store_n(&cc_begin_pres_void_original,(void(*)(id,SEL,BOOL,BOOL))p,__ATOMIC_RELEASE);
            (void)method_setImplementation(m_begin,(IMP)zizhan_cc_begin_presentation_void);
            hooked++;
        }
    }
    if(m_eval && method_abi(m_eval,"v",1,"{")) {
        IMP p=method_getImplementation(m_eval);
        if(p) {
            __atomic_store_n(&cc_eval_cont_original,(void(*)(id,SEL,CGPoint))p,__ATOMIC_RELEASE);
            (void)method_setImplementation(m_eval,(IMP)zizhan_cc_eval_continuation);
            hooked++;
        }
    }
    if(m_upd && method_abi(m_upd,"v",2,"@@")) {
        IMP p=method_getImplementation(m_upd);
        if(p) {
            __atomic_store_n(&cc_update_pres_original,(void(*)(id,SEL,id,id))p,__ATOMIC_RELEASE);
            (void)method_setImplementation(m_upd,(IMP)zizhan_cc_update_presentation);
            hooked++;
        }
    }
    if(m_end && method_abi(m_end,"v",1,"@")) {
        IMP p=method_getImplementation(m_end);
        if(p) {
            __atomic_store_n(&cc_end_pres_original,(void(*)(id,SEL,id))p,__ATOMIC_RELEASE);
            (void)method_setImplementation(m_end,(IMP)zizhan_cc_end_presentation);
            hooked++;
        }
    }
    int extra_hooked=0;
    Method m_setps=class_getInstanceMethod(cls,sel_registerName("setPresentationState:"));
    if(m_setps && (method_abi(m_setps,"v",1,"q") || method_abi(m_setps,"v",1,"Q"))) {
        IMP p=method_getImplementation(m_setps);
        if(p) {
            __atomic_store_n(&cc_set_pstate_original,(void(*)(id,SEL,long))p,__ATOMIC_RELEASE);
            (void)method_setImplementation(m_setps,(IMP)zizhan_cc_set_presentation_state);
            extra_hooked++;
        }
    }
    Method m_addmod=class_getInstanceMethod(cls,sel_registerName("pagingViewControllerDidAddModuleView:"));
    if(m_addmod && method_abi(m_addmod,"@",1,"@")) {
        IMP p=method_getImplementation(m_addmod);
        if(p) {
            __atomic_store_n(&cc_did_add_mod_id_original,(id(*)(id,SEL,id))p,__ATOMIC_RELEASE);
            (void)method_setImplementation(m_addmod,(IMP)zizhan_cc_did_add_module_id);
            extra_hooked++;
        }
    } else if(m_addmod && method_abi(m_addmod,"v",1,"@")) {
        IMP p=method_getImplementation(m_addmod);
        if(p) {
            __atomic_store_n(&cc_did_add_mod_void_original,(void(*)(id,SEL,id))p,__ATOMIC_RELEASE);
            (void)method_setImplementation(m_addmod,(IMP)zizhan_cc_did_add_module_void);
            extra_hooked++;
        }
    }
    Class sbcc_cls=objc_lookUpClass("SBControlCenterController");
    if(sbcc_cls) {
        Method m_wp=class_getInstanceMethod(sbcc_cls,sel_registerName("_willPresent"));
        if(m_wp && method_abi(m_wp,"v",0,"")) {
            IMP p=method_getImplementation(m_wp);
            if(p) {
                __atomic_store_n(&sb_cc_will_present_original,(void(*)(id,SEL))p,__ATOMIC_RELEASE);
                (void)method_setImplementation(m_wp,(IMP)zizhan_sb_cc_will_present);
                extra_hooked++;
            }
        }
        Method m_pg=class_getInstanceMethod(sbcc_cls,sel_registerName("_handleStatusBarPullDownGesture:"));
        if(m_pg && method_abi(m_pg,"v",1,"@")) {
            IMP p=method_getImplementation(m_pg);
            if(p) {
                __atomic_store_n(&sb_cc_pull_gesture_original,(void(*)(id,SEL,id))p,__ATOMIC_RELEASE);
                (void)method_setImplementation(m_pg,(IMP)zizhan_sb_cc_handle_pull_gesture);
                extra_hooked++;
            }
        }
    }
    if(hooked>0) {
        __atomic_store_n(&g_cc_hooks_installed,true,__ATOMIC_RELEASE);
        fprintf(stderr,"Zizhan cc18: installed CCUIMainViewController first-pull hooks=%d/4\n",hooked);
        fprintf(stderr,"Zizhan cc18: installed interactive gesture/module hooks=%d/4\n",extra_hooked);
    }
}

static void zizhan_log_cc_status(const char *tag)
{
    id ctrl=zizhan_cc_shared_controller();
    id win=nil, vc=nil, pvc=nil;
    if(ctrl) {
        SEL s_win=sel_registerName("window");
        SEL s_vc=sel_registerName("viewController");
        if(method_abi(class_getInstanceMethod(object_getClass(ctrl),s_win),"@",0,"")) {
            win=((id(*)(id,SEL))objc_msgSend)(ctrl,s_win);
        }
        if(method_abi(class_getInstanceMethod(object_getClass(ctrl),s_vc),"@",0,"")) {
            vc=((id(*)(id,SEL))objc_msgSend)(ctrl,s_vc);
        }
    }
    long wori=-1L, pstate=-1L;
    CGRect wf=CGRectZero, vf=CGRectZero, of=CGRectZero, pf=CGRectZero;
    double va=-1.0, oa=-1.0, pa=-1.0, opca=-1.0;
    int wh=-1, oh=-1, ph=-1;
    SEL s_frame=sel_registerName("frame");
    SEL s_alpha=sel_registerName("alpha");
    SEL s_hid=sel_registerName("isHidden");
    if(win) {
        Class wcls=object_getClass(win);
        SEL s_wori=sel_registerName("_windowInterfaceOrientation");
        if(method_abi(class_getInstanceMethod(wcls,s_wori),"qQ",0,"")) {
            wori=((long(*)(id,SEL))objc_msgSend)(win,s_wori);
        }
        if(method_abi(class_getInstanceMethod(wcls,s_frame),"{",0,"")) {
            wf=((CGRect(*)(id,SEL))objc_msgSend)(win,s_frame);
        }
        if(method_abi(class_getInstanceMethod(wcls,s_hid),"Bc",0,"")) {
            wh=(int)((BOOL(*)(id,SEL))objc_msgSend)(win,s_hid);
        }
    }
    if(vc) {
        Class vc_cls=object_getClass(vc);
        SEL s_ps=sel_registerName("presentationState");
        SEL s_view=sel_registerName("view");
        SEL s_ovc=sel_registerName("overlayContainerView");
        SEL s_pgv=sel_registerName("pagingView");
        SEL s_pvc=sel_registerName("pagingViewController");
        SEL s_opca=sel_registerName("overlayPageContentAlpha");
        if(method_abi(class_getInstanceMethod(vc_cls,s_ps),"qQ",0,"")) {
            pstate=((long(*)(id,SEL))objc_msgSend)(vc,s_ps);
        }
        if(method_abi(class_getInstanceMethod(vc_cls,s_opca),"d",0,"")) {
            opca=((double(*)(id,SEL))objc_msgSend)(vc,s_opca);
        }
        if(method_abi(class_getInstanceMethod(vc_cls,s_view),"@",0,"")) {
            id v=((id(*)(id,SEL))objc_msgSend)(vc,s_view);
            if(v) {
                if(method_abi(class_getInstanceMethod(object_getClass(v),s_frame),"{",0,"")) {
                    vf=((CGRect(*)(id,SEL))objc_msgSend)(v,s_frame);
                }
                if(method_abi(class_getInstanceMethod(object_getClass(v),s_alpha),"d",0,"")) {
                    va=((double(*)(id,SEL))objc_msgSend)(v,s_alpha);
                }
            }
        }
        if(method_abi(class_getInstanceMethod(vc_cls,s_ovc),"@",0,"")) {
            id ov=((id(*)(id,SEL))objc_msgSend)(vc,s_ovc);
            if(ov) {
                if(method_abi(class_getInstanceMethod(object_getClass(ov),s_frame),"{",0,"")) {
                    of=((CGRect(*)(id,SEL))objc_msgSend)(ov,s_frame);
                }
                if(method_abi(class_getInstanceMethod(object_getClass(ov),s_alpha),"d",0,"")) {
                    oa=((double(*)(id,SEL))objc_msgSend)(ov,s_alpha);
                }
                if(method_abi(class_getInstanceMethod(object_getClass(ov),s_hid),"Bc",0,"")) {
                    oh=(int)((BOOL(*)(id,SEL))objc_msgSend)(ov,s_hid);
                }
            }
        }
        if(method_abi(class_getInstanceMethod(vc_cls,s_pgv),"@",0,"")) {
            id pg=((id(*)(id,SEL))objc_msgSend)(vc,s_pgv);
            if(pg) {
                if(method_abi(class_getInstanceMethod(object_getClass(pg),s_frame),"{",0,"")) {
                    pf=((CGRect(*)(id,SEL))objc_msgSend)(pg,s_frame);
                }
                if(method_abi(class_getInstanceMethod(object_getClass(pg),s_alpha),"d",0,"")) {
                    pa=((double(*)(id,SEL))objc_msgSend)(pg,s_alpha);
                }
                if(method_abi(class_getInstanceMethod(object_getClass(pg),s_hid),"Bc",0,"")) {
                    ph=(int)((BOOL(*)(id,SEL))objc_msgSend)(pg,s_hid);
                }
            }
        }
        if(method_abi(class_getInstanceMethod(vc_cls,s_pvc),"@",0,"")) {
            pvc=((id(*)(id,SEL))objc_msgSend)(vc,s_pvc);
        }
    }
    fprintf(stderr,"Zizhan cc18: %s wori=%ld active=%ld laid=%ld whid=%d wf=(%.0f,%.0f,%.0f,%.0f) pstate=%ld vf=(%.0f,%.0f,%.0f,%.0f) va=%.2f ov=(%.0f,%.0f,%.0f,%.0f a=%.2f h=%d) pg=(%.0f,%.0f,%.0f,%.0f a=%.2f h=%d) pageAlpha=%.2f pvc=%d\n",
        tag?tag:"cc-status",wori,zizhan_sb_active_orientation(),g_cc_last_laid_out_ori,wh,
        wf.origin.x,wf.origin.y,wf.size.width,wf.size.height,pstate,
        vf.origin.x,vf.origin.y,vf.size.width,vf.size.height,va,
        of.origin.x,of.origin.y,of.size.width,of.size.height,oa,oh,
        pf.origin.x,pf.origin.y,pf.size.width,pf.size.height,pa,ph,opca,pvc!=nil);
    if(vc) {
        SEL s_enum=sel_registerName("enumerateOverlayModuleViewsWithBlock:");
        if(method_abi(class_getInstanceMethod(object_getClass(vc),s_enum),"v",1,"@")) {
            __block unsigned idx=0u;
            SEL s_ca=sel_registerName("caAnimationContainerView");
            SEL s_c2=sel_registerName("c2AnimationContainerView");
            SEL s_layer=sel_registerName("layer");
            SEL s_pres=sel_registerName("presentationLayer");
            SEL s_op=sel_registerName("opacity");
            SEL s_keys=sel_registerName("animationKeys");
            void (^blk)(id, struct zizhan_cc_layout_rect)=^(id mod_view, struct zizhan_cc_layout_rect rect) {
                if(!mod_view || idx>=16u) {
                    return;
                }
                CGRect mf=CGRectZero;
                double ma=-1.0, ca_a=-1.0, c2_a=-1.0;
                float ca_pop=-1.0f;
                int mh=-1;
                long anims=0L;
                Class mcls=object_getClass(mod_view);
                if(method_abi(class_getInstanceMethod(mcls,s_frame),"{",0,"")) {
                    mf=((CGRect(*)(id,SEL))objc_msgSend)(mod_view,s_frame);
                }
                if(method_abi(class_getInstanceMethod(mcls,s_alpha),"d",0,"")) {
                    ma=((double(*)(id,SEL))objc_msgSend)(mod_view,s_alpha);
                }
                if(method_abi(class_getInstanceMethod(mcls,s_hid),"Bc",0,"")) {
                    mh=(int)((BOOL(*)(id,SEL))objc_msgSend)(mod_view,s_hid);
                }
                if(method_abi(class_getInstanceMethod(mcls,s_ca),"@",0,"")) {
                    id ca_v=((id(*)(id,SEL))objc_msgSend)(mod_view,s_ca);
                    if(ca_v) {
                        Class cac=object_getClass(ca_v);
                        if(method_abi(class_getInstanceMethod(cac,s_alpha),"d",0,"")) {
                            ca_a=((double(*)(id,SEL))objc_msgSend)(ca_v,s_alpha);
                        }
                        if(method_abi(class_getInstanceMethod(cac,s_layer),"@",0,"")) {
                            id lay=((id(*)(id,SEL))objc_msgSend)(ca_v,s_layer);
                            if(lay) {
                                Class lc=object_getClass(lay);
                                if(method_abi(class_getInstanceMethod(lc,s_keys),"@",0,"")) {
                                    id ks=((id(*)(id,SEL))objc_msgSend)(lay,s_keys);
                                    if(ks) {
                                        anims=(long)CFArrayGetCount((CFArrayRef)ks);
                                    }
                                }
                                id play=lay;
                                if(method_abi(class_getInstanceMethod(lc,s_pres),"@",0,"")) {
                                    id pl=((id(*)(id,SEL))objc_msgSend)(lay,s_pres);
                                    if(pl) {
                                        play=pl;
                                    }
                                }
                                if(method_abi(class_getInstanceMethod(object_getClass(play),s_op),"f",0,"")) {
                                    ca_pop=((float(*)(id,SEL))objc_msgSend)(play,s_op);
                                }
                            }
                        }
                    }
                }
                if(method_abi(class_getInstanceMethod(mcls,s_c2),"@",0,"")) {
                    id c2_v=((id(*)(id,SEL))objc_msgSend)(mod_view,s_c2);
                    if(c2_v && method_abi(class_getInstanceMethod(object_getClass(c2_v),s_alpha),"d",0,"")) {
                        c2_a=((double(*)(id,SEL))objc_msgSend)(c2_v,s_alpha);
                    }
                }
                fprintf(stderr,"Zizhan cc18: mod[%u] grid=(%lu,%lu %lux%lu) frame=(%.0f,%.0f,%.0f,%.0f) hid=%d ma=%.2f ca=%.2f pop=%.2f anims=%ld c2=%.2f\n",
                    idx,rect.col,rect.row,rect.width,rect.height,
                    mf.origin.x,mf.origin.y,mf.size.width,mf.size.height,
                    mh,ma,ca_a,(double)ca_pop,anims,c2_a);
                idx++;
            };
            ((void(*)(id,SEL,void(^)(id,struct zizhan_cc_layout_rect)))objc_msgSend)(vc,s_enum,blk);
        }
    }
}

static void zizhan_cc_prewarm_once(void *unused)
{
    (void)unused;
    static unsigned attempts=0u;
    if(g_cc_first_pull_state.prewarm_done || boot_option("zizhan_cc_first_pull_fix=0")) {
        return;
    }
    springboard_cc_first_pull_policy();
    id ctrl=zizhan_cc_shared_controller();
    id vc=nil,pvc=nil;
    if(ctrl) {
        SEL s_vc=sel_registerName("viewController");
        if(method_abi(class_getInstanceMethod(object_getClass(ctrl),s_vc),"@",0,"")) {
            vc=((id(*)(id,SEL))objc_msgSend)(ctrl,s_vc);
        }
    }
    if(vc) {
        SEL s_pvc=sel_registerName("pagingViewController");
        if(method_abi(class_getInstanceMethod(object_getClass(vc),s_pvc),"@",0,"")) {
            pvc=((id(*)(id,SEL))objc_msgSend)(vc,s_pvc);
        }
    }
    if(!vc || !pvc) {
        if(++attempts<10u) {
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,1200*(int64_t)NSEC_PER_MSEC),
                dispatch_get_main_queue(),NULL,zizhan_cc_prewarm_once);
        } else {
            fprintf(stderr,"Zizhan cc18: cold-boot prewarm skipped (ctrl=%d vc=%d pvc=%d)\n",
                ctrl!=nil,vc!=nil,pvc!=nil);
        }
        return;
    }
    const int q=zizhan_cam_ctl_query_fast();
    const int closed=(int)(((uint32_t)q>>6)&1u);
    const long active_ori=zizhan_sb_active_orientation();
    if(!zizhan_cc_prewarm_ready_for_orient(1,g_cc_first_pull_state.prewarm_done,closed,
        active_ori,g_sb_boot_seed_done,attempts,10u)) {
        attempts++;
        dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,1000*(int64_t)NSEC_PER_MSEC),
            dispatch_get_main_queue(),NULL,zizhan_cc_prewarm_once);
        return;
    }
    long pstate=-1L;
    SEL s_ps=sel_registerName("presentationState");
    if(method_abi(class_getInstanceMethod(object_getClass(vc),s_ps),"qQ",0,"")) {
        pstate=((long(*)(id,SEL))objc_msgSend)(vc,s_ps);
    }
    if(!zizhan_cc_should_prewarm(1,pstate,g_cc_first_pull_state.prewarm_done)) {
        g_cc_first_pull_state.prewarm_done=1;
        fprintf(stderr,"Zizhan cc18: cold-boot prewarm bypassed (state=%ld)\n",pstate);
        return;
    }
    __block int called_vc_load=0, called_pvc_load=0, called_pvc_act=0, called_pvc_res=0;
    zizhan_cc_run_without_animation(^{
        SEL s_load=sel_registerName("loadViewIfNeeded");
        SEL s_act=sel_registerName("willBecomeActive");
        SEL s_res=sel_registerName("willResignActive");
        SEL s_view=sel_registerName("view");
        SEL s_layout=sel_registerName("layoutIfNeeded");
        if(method_abi(class_getInstanceMethod(object_getClass(vc),s_load),"v",0,"")) {
            ((void(*)(id,SEL))objc_msgSend)(vc,s_load);
            called_vc_load=1;
        }
        if(method_abi(class_getInstanceMethod(object_getClass(pvc),s_load),"v",0,"")) {
            ((void(*)(id,SEL))objc_msgSend)(pvc,s_load);
            called_pvc_load=1;
        }
        /* Synchronize SBControlCenterWindow + vc.view bounds to active_ori (wori=4 958x1080)
         * BEFORE willBecomeActive / layoutIfNeeded so initial module positions match wori=4. */
        zizhan_cc_sync_window_orientation(vc);
        if(method_abi(class_getInstanceMethod(object_getClass(pvc),s_act),"v",0,"")) {
            ((void(*)(id,SEL))objc_msgSend)(pvc,s_act);
            called_pvc_act=1;
        }
        if(method_abi(class_getInstanceMethod(object_getClass(vc),s_view),"@",0,"")) {
            id v=((id(*)(id,SEL))objc_msgSend)(vc,s_view);
            if(v && method_abi(class_getInstanceMethod(object_getClass(v),s_layout),"v",0,"")) {
                ((void(*)(id,SEL))objc_msgSend)(v,s_layout);
            }
        }
        if(method_abi(class_getInstanceMethod(object_getClass(pvc),s_view),"@",0,"")) {
            id pv=((id(*)(id,SEL))objc_msgSend)(pvc,s_view);
            if(pv && method_abi(class_getInstanceMethod(object_getClass(pv),s_layout),"v",0,"")) {
                ((void(*)(id,SEL))objc_msgSend)(pv,s_layout);
            }
        }
        if(method_abi(class_getInstanceMethod(object_getClass(pvc),s_res),"v",0,"")) {
            ((void(*)(id,SEL))objc_msgSend)(pvc,s_res);
            called_pvc_res=1;
        }
    });
    g_cc_first_pull_state.prewarm_done=1;
    fprintf(stderr,"Zizhan cc18: cold-boot prewarm complete (vc=%s pvc=%s state=%ld active_ori=%ld attempt=%u calls=%d,%d,%d,%d)\n",
        object_getClassName(vc),object_getClassName(pvc),pstate,active_ori,attempts+1u,
        called_vc_load,called_pvc_load,called_pvc_act,called_pvc_res);
}

/* Stage 5: Read-only notifyd GNSS -> CoreLocation bridge. Avoids synchronous XPC hangs on
 * com.apple.locationd.synchronous in adapted LaunchDaemons mode; never logs raw coordinates. */
struct zizhan_cl_coord2d { double latitude; double longitude; };
static id (*cl_location_original)(id,SEL);
static void (*cl_start_original)(id,SEL);
static BOOL (*cl_enabled_original)(Class,SEL);
static int (*cl_auth_inst_original)(id,SEL);
static int (*cl_auth_cls_original)(Class,SEL);
static bool cl_policy_installed;
static id cl_active_manager;
static int cl_tok_sv=-1,cl_tok_ll=-1,cl_tok_aa=-1,cl_tok_vl=-1,cl_tok_upd=-1;
static dispatch_once_t cl_tok_once;

static int zizhan_read_gnss_snapshot(ZizhanGnssSnapshot *out)
{
    dispatch_once(&cl_tok_once,^{
        (void)notify_register_check(ZIZHAN_GNSS_NOTIFY_SV,&cl_tok_sv);
        (void)notify_register_check(ZIZHAN_GNSS_NOTIFY_LATLON,&cl_tok_ll);
        (void)notify_register_check(ZIZHAN_GNSS_NOTIFY_ACCALT,&cl_tok_aa);
        (void)notify_register_check(ZIZHAN_GNSS_NOTIFY_VEL,&cl_tok_vl);
    });
    uint64_t sv=0,ll=0,aa=0,vl=0;
    if(cl_tok_sv!=-1)(void)notify_get_state(cl_tok_sv,&sv);
    if(cl_tok_ll!=-1)(void)notify_get_state(cl_tok_ll,&ll);
    if(cl_tok_aa!=-1)(void)notify_get_state(cl_tok_aa,&aa);
    if(cl_tok_vl!=-1)(void)notify_get_state(cl_tok_vl,&vl);
    return zizhan_gnss_unpack(sv,ll,aa,vl,out);
}

static id zizhan_make_cllocation(const ZizhanGnssSnapshot *snap)
{
    Class loc_cls=objc_lookUpClass("CLLocation");
    Class date_cls=objc_lookUpClass("NSDate");
    SEL s_init=sel_registerName("initWithCoordinate:altitude:horizontalAccuracy:verticalAccuracy:course:speed:timestamp:");
    if(!loc_cls || !date_cls || !method_abi(class_getInstanceMethod(loc_cls,s_init),"@",7,"{ddddd@"))return nil;
    id now=((id(*)(Class,SEL))objc_msgSend)(date_cls,sel_registerName("date"));
    id raw=((id(*)(Class,SEL))objc_msgSend)(loc_cls,sel_registerName("alloc"));
    if(!raw || !now)return nil;
    struct zizhan_cl_coord2d coord={snap->lat_e7/1e7,snap->lon_e7/1e7};
    double alt=snap->alt_dm/10.0;
    double hacc=snap->hor_unc_dm>0?(snap->hor_unc_dm/10.0):50.0;
    double course=snap->heading_ddeg>=0?(snap->heading_ddeg/10.0):-1.0;
    double speed=snap->speed_cms>=0?(snap->speed_cms/100.0):-1.0;
    id obj=((id(*)(id,SEL,struct zizhan_cl_coord2d,double,double,double,double,double,id))objc_msgSend)(
        raw,s_init,coord,alt,hacc,25.0,course,speed,now);
    return obj?((id(*)(id,SEL))objc_msgSend)(obj,sel_registerName("autorelease")):nil;
}

static void zizhan_deliver_gnss_to_manager(id mgr)
{
    ZizhanGnssSnapshot snap;
    if(!mgr || !zizhan_read_gnss_snapshot(&snap))return;
    SEL s_del=sel_registerName("delegate");
    SEL s_upd=sel_registerName("locationManager:didUpdateLocations:");
    if(!method_abi(class_getInstanceMethod(object_getClass(mgr),s_del),"@",0,""))return;
    id del=((id(*)(id,SEL))objc_msgSend)(mgr,s_del);
    if(!del || !((BOOL(*)(id,SEL,SEL))objc_msgSend)(del,sel_registerName("respondsToSelector:"),s_upd))return;
    id loc=zizhan_make_cllocation(&snap);
    Class arr_cls=objc_lookUpClass("NSArray");
    if(!loc || !arr_cls)return;
    id arr=((id(*)(Class,SEL,id))objc_msgSend)(arr_cls,sel_registerName("arrayWithObject:"),loc);
    if(arr)((void(*)(id,SEL,id,id))objc_msgSend)(del,s_upd,mgr,arr);
}

static BOOL zizhan_cl_services_enabled(Class cls,SEL selector)
{
    (void)cls;(void)selector;
    return YES;
}

static int zizhan_cl_auth_inst(id self,SEL selector)
{
    (void)self;(void)selector;
    return 3; /* kCLAuthorizationStatusAuthorizedAlways */
}

static int zizhan_cl_auth_cls(Class cls,SEL selector)
{
    (void)cls;(void)selector;
    return 3; /* kCLAuthorizationStatusAuthorizedAlways */
}

static id zizhan_cl_location(id self,SEL selector)
{
    (void)self;(void)selector;
    ZizhanGnssSnapshot snap;
    if(zizhan_read_gnss_snapshot(&snap)) {
        id loc=zizhan_make_cllocation(&snap);
        if(loc)return loc;
    }
    if(boot_option("zizhan_cl_forward_daemon=1") && cl_location_original)
        return cl_location_original(self,selector);
    return nil;
}

static void zizhan_cl_start_updating(id self,SEL selector)
{
    cl_active_manager=self;
    if(cl_tok_upd==-1) {
        (void)notify_register_dispatch(ZIZHAN_GNSS_NOTIFY_UPDATED,&cl_tok_upd,dispatch_get_main_queue(),^(int t){
            (void)t;
            if(cl_active_manager)zizhan_deliver_gnss_to_manager(cl_active_manager);
        });
    }
    if(boot_option("zizhan_cl_forward_daemon=1") && cl_start_original)
        cl_start_original(self,selector);
    zizhan_deliver_gnss_to_manager(self);
}

static pthread_mutex_t gClPolicyLock = PTHREAD_MUTEX_INITIALIZER;
static void zizhan_cllocation_policy(void)
{
    if(cl_policy_installed || boot_option("zizhan_cllocation=0")) {
        return;
    }
    pthread_mutex_lock(&gClPolicyLock);
    if(cl_policy_installed) {
        pthread_mutex_unlock(&gClPolicyLock);
        return;
    }
    Class cls=objc_lookUpClass("CLLocationManager");
    Class loc_cls=objc_lookUpClass("CLLocation");
    if(!cls || !loc_cls) {
        pthread_mutex_unlock(&gClPolicyLock);
        return;
    }
    Method m_loc=class_getInstanceMethod(cls,sel_registerName("location"));
    Method m_start=class_getInstanceMethod(cls,sel_registerName("startUpdatingLocation"));
    SEL s_init=sel_registerName("initWithCoordinate:altitude:horizontalAccuracy:verticalAccuracy:course:speed:timestamp:");
    if(!method_abi(m_loc,"@",0,"") || !method_abi(m_start,"v",0,"") ||
       !method_abi(class_getInstanceMethod(loc_cls,s_init),"@",7,"{ddddd@")) {
        pthread_mutex_unlock(&gClPolicyLock);
        return;
    }
    cl_location_original=(id(*)(id,SEL))method_setImplementation(m_loc,(IMP)zizhan_cl_location);
    cl_start_original=(void(*)(id,SEL))method_setImplementation(m_start,(IMP)zizhan_cl_start_updating);
    Method m_en=class_getClassMethod(cls,sel_registerName("locationServicesEnabled"));
    if(method_abi(m_en,"Bc",0,"")) {
        cl_enabled_original=(BOOL(*)(Class,SEL))method_setImplementation(m_en,(IMP)zizhan_cl_services_enabled);
    }
    Method m_ai=class_getInstanceMethod(cls,sel_registerName("authorizationStatus"));
    if(method_abi(m_ai,"iI",0,"")) {
        cl_auth_inst_original=(int(*)(id,SEL))method_setImplementation(m_ai,(IMP)zizhan_cl_auth_inst);
    }
    Method m_ac=class_getClassMethod(cls,sel_registerName("authorizationStatus"));
    if(method_abi(m_ac,"iI",0,"")) {
        cl_auth_cls_original=(int(*)(Class,SEL))method_setImplementation(m_ac,(IMP)zizhan_cl_auth_cls);
    }
    cl_policy_installed=cl_location_original!=NULL && cl_start_original!=NULL;
    pthread_mutex_unlock(&gClPolicyLock);
    fprintf(stderr,"Zizhan loc18: CLLocationManager GNSS bridge installed=%d en_hook=%d auth_hook=%d (%s)\n",
        (int)cl_policy_installed,cl_enabled_original!=NULL,cl_auth_inst_original!=NULL,getprogname()?getprogname():"?");
}

static void zizhan_cllocation_image(const struct mach_header *header,intptr_t slide)
{
    (void)header;(void)slide;
    zizhan_cllocation_policy();
}

static unsigned loc_probe_tick_count;
static void zizhan_loc_probe_tick(void *unused)
{
    (void)unused;
    (void)dlopen("/System/Library/Frameworks/CoreLocation.framework/CoreLocation",RTLD_LAZY);
    zizhan_cllocation_policy();
    ZizhanGnssSnapshot snap;
    int gnss_valid=zizhan_read_gnss_snapshot(&snap);
    /* Verify CLLocation value-object construction & ABI readback without touching locationd XPC. */
    ZizhanGnssSnapshot synth=snap;
    if(!gnss_valid) {
        synth.fix_status=2;synth.lat_e7=373349000;synth.lon_e7=-1220090200;
        synth.hor_unc_dm=45;synth.alt_dm=523;synth.speed_cms=0;synth.heading_ddeg=-1;
    }
    id sample_loc=zizhan_make_cllocation(&synth);
    int cl_abi_ok=0;
    double hacc=-1.0;
    if(sample_loc && method_abi(class_getInstanceMethod(object_getClass(sample_loc),sel_registerName("horizontalAccuracy")),"d",0,"")) {
        hacc=((double(*)(id,SEL))objc_msgSend)(sample_loc,sel_registerName("horizontalAccuracy"));
        cl_abi_ok=(hacc>0.0);
    }
    Class cls=objc_lookUpClass("CLLocationManager");
    int enabled=-1;
    if(cls && method_abi(class_getClassMethod(cls,sel_registerName("locationServicesEnabled")),"Bc",0,""))
        enabled=(int)((BOOL(*)(Class,SEL))objc_msgSend)(cls,sel_registerName("locationServicesEnabled"));
    /* Privacy rule (AGENTS.md): log only sanitized status/accuracy/SV counts, NEVER raw coordinates. */
    fprintf(stderr,"Zizhan loc18 probe[%u]: services_enabled=%d cl_abi_ok=%d cl_hacc=%.1fm gnss_valid=%d seq=%u eng=%u fix=%u vis=%u trk=%u used=%u cn0=%.1f\n",
        ++loc_probe_tick_count,enabled,cl_abi_ok,hacc,gnss_valid,
        snap.seq,snap.engine_state,snap.fix_status,snap.sv_visible,snap.sv_tracking,snap.sv_used,snap.max_cn0_tenths/10.0);
    fflush(stderr);
    if(loc_probe_tick_count<5)
        dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,15*NSEC_PER_SEC),
            dispatch_get_global_queue(QOS_CLASS_UTILITY,0),NULL,zizhan_loc_probe_tick);
}

#include "zizhan-avcapture18.h"
#include "zizhan-stock-camera18.h"
#include "zizhan-audio-session18.h"

/* --- Tier 2.1 & 2.4 (APP-03 / PERIPH-01): Third-party container sandbox, Keychain -34018 fallback,
 * Shared AppGroup container, Haptics/Earpiece bridge, and Folded 9:16 window fit --- */
static bool gAppCompatObjcInstalled;
static IMP gOrigAppGroupUrl;
static IMP gOrigFeedbackPrepare;
static IMP gOrigImpactOccurred;
static IMP gOrigImpactIntensity;
static IMP gOrigSelectionChanged;
static IMP gOrigNotifOccurred;
static IMP gOrigAudioSetMode;
static IMP gOrigAudioOverridePort;
static IMP gOrigWinLayout;
/* This process's VoiceChat receiver ownership; written by any thread that sets a session mode. */
static _Atomic bool gVoiceChatModeActive;
/* F-03b / F-06 AVAudioSession policy (zizhan-audio-session18.h). */
static IMP gOrigAudioSetCategoryModeOptions;
static IMP gOrigAudioSetCategoryModePolicy;
static IMP gOrigAudioRoutePolicy;
static IMP gOrigAudioMode;
static IMP gOrigAudioSetCategory;
static IMP gOrigAudioSetCategoryOptions;
static IMP gOrigAudioSetActive;
static IMP gOrigAudioSetActiveOptions;
static _Atomic bool gAudioSessionVoiceHooks;
/* Phase 89 C2: track app-process active AVAudioSession for clean background handoff. */
static _Atomic bool gAudioAppProcess;
static _Atomic bool gAudioSessionActive;
static _Atomic bool gAudioBgObserverInstalled;
static _Atomic unsigned gAudioActivateLogs;
static id gAudioBgObserver;
/* Whether every hook this process planned (zizhan_audio_hook_plan) is in place. */
static _Atomic bool gAudioHooksComplete;
/* AVFAudio's convenience setters forward to the full setter: only the outermost hooked call decides. */
static __thread unsigned gAudioHookDepth;
/* Reentrancy guard across setActive:error: -> setActive:withOptions:error: internal forwarding. */
static __thread unsigned gAudioActivateDepth;
/* Last AVAudioSession each decision applied to (accessed with __atomic builtins). */
static void *gAudioRouteSession;
static uintptr_t gAudioRouteMemory;
static void *gAudioVoiceSession;
static bool gAudioVoiceMapped;

static OSStatus (*gOrigSecItemAdd)(CFDictionaryRef, CFTypeRef *);
static OSStatus (*gOrigSecItemCopyMatching)(CFDictionaryRef, CFTypeRef *);
static OSStatus (*gOrigSecItemUpdate)(CFDictionaryRef, CFDictionaryRef);
static OSStatus (*gOrigSecItemDelete)(CFDictionaryRef);
static void (*gOrigAudioPlaySys)(uint32_t);
static void (*gOrigAudioPlayAlert)(uint32_t);
static int32_t (*gOrigAudioQueueStart)(void *, const void *);
static int32_t (*gOrigAudioOutputUnitStart)(void *);

static pthread_mutex_t gKeychainFallbackLock = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t gPolicyInstallLock = PTHREAD_MUTEX_INITIALIZER;

static void zizhan_kc_plist_path(char *out, size_t cap) {
    const char *home = getenv("HOME");
    if (!home || !home[0]) {
        home = "/private/var/mobile";
    }
    char libDir[512];
    snprintf(libDir, sizeof(libDir), "%s/Library", home);
    (void)mkdir(libDir, 0700);
    snprintf(out, cap, "%s/Library/PongKeychain.plist", home);
}

static int zizhan_kc_lock_acquire(void) {
    pthread_mutex_lock(&gKeychainFallbackLock);
    char path[512], lockPath[528];
    zizhan_kc_plist_path(path, sizeof(path));
    snprintf(lockPath, sizeof(lockPath), "%s.lock", path);
    int lfd = open(lockPath, O_CREAT | O_RDWR | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (lfd >= 0) {
        while (flock(lfd, LOCK_EX) != 0 && errno == EINTR) {}
    }
    return lfd;
}

static void zizhan_kc_lock_release(int lfd) {
    if (lfd >= 0) {
        (void)flock(lfd, LOCK_UN);
        close(lfd);
    }
    pthread_mutex_unlock(&gKeychainFallbackLock);
}

static CFMutableDictionaryRef zizhan_kc_load_locked(bool *readErrOut) {
    if (readErrOut) {
        *readErrOut = false;
    }
    char path[512];
    zizhan_kc_plist_path(path, sizeof(path));
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd >= 0) {
        struct stat st;
        if (fstat(fd, &st) == 0 && st.st_size > 0) {
            if (st.st_size >= (4 << 20)) {
                close(fd);
                if (readErrOut) {
                    *readErrOut = true;
                }
                return CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
            }
            uint8_t *buf = (uint8_t *)malloc((size_t)st.st_size);
            if (!buf) {
                close(fd);
                if (readErrOut) {
                    *readErrOut = true;
                }
                return CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
            }
            size_t off = 0u;
            const size_t want = (size_t)st.st_size;
            while (off < want) {
                ssize_t r = read(fd, buf + off, want - off);
                if (r < 0 && errno == EINTR) {
                    continue;
                }
                if (r <= 0) {
                    break;
                }
                off += (size_t)r;
            }
            close(fd);
            if (off == want) {
                CFDataRef d = CFDataCreate(NULL, buf, (CFIndex)off);
                free(buf);
                if (d) {
                    CFPropertyListRef pl = CFPropertyListCreateWithData(NULL, d, kCFPropertyListMutableContainersAndLeaves, NULL, NULL);
                    CFRelease(d);
                    if (pl && CFGetTypeID(pl) == CFDictionaryGetTypeID()) {
                        return (CFMutableDictionaryRef)pl;
                    }
                    if (pl) {
                        CFRelease(pl);
                    }
                    /* Preserve corrupt file once before starting clean recovery dictionary */
                    char bak[528];
                    snprintf(bak, sizeof(bak), "%s.corrupt", path);
                    (void)rename(path, bak);
                    fprintf(stderr, "Zizhan kc18: quarantined corrupt keychain plist -> %s\n", bak);
                    return CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
                }
            } else {
                free(buf);
            }
            if (readErrOut) {
                *readErrOut = true;
            }
            return CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
        }
        close(fd);
    } else if (errno != ENOENT && readErrOut) {
        *readErrOut = true;
    }
    return CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
}

static bool zizhan_kc_save_locked(CFDictionaryRef store) {
    if (!store) {
        return false;
    }
    CFDataRef data = CFPropertyListCreateData(NULL, store, kCFPropertyListBinaryFormat_v1_0, 0, NULL);
    if (!data) {
        return false;
    }
    char path[512], tmp[536];
    zizhan_kc_plist_path(path, sizeof(path));
    snprintf(tmp, sizeof(tmp), "%s.tmp.XXXXXX", path);
    int fd = mkstemp(tmp);
    bool saved = false;
    if (fd >= 0) {
        (void)fchmod(fd, 0600);
        const UInt8 *p = CFDataGetBytePtr(data);
        const CFIndex len = CFDataGetLength(data);
        CFIndex off = 0;
        bool ioOk = true;
        while (off < len) {
            ssize_t w = write(fd, p + off, (size_t)(len - off));
            if (w < 0 && errno == EINTR) {
                continue;
            }
            if (w <= 0) {
                ioOk = false;
                break;
            }
            off += w;
        }
        if (ioOk && off == len && fsync(fd) == 0) {
            close(fd);
            if (rename(tmp, path) == 0) {
                saved = true;
            } else {
                (void)unlink(tmp);
            }
        } else {
            close(fd);
            (void)unlink(tmp);
        }
    }
    CFRelease(data);
    return saved;
}

#include "zizhan-keychain18.h"

static OSStatus zizhan_hook_SecItemAdd(CFDictionaryRef attributes, CFTypeRef *result) {
    OSStatus st = gOrigSecItemAdd ? gOrigSecItemAdd(attributes, result) : -34018;
    const bool syncFallback = (st == -50 || st == -25308) && zizhan_kc_query_wants_sync_or_dp(attributes);
    if (st != -34018 && st != -25291 && !syncFallback) {
        return st;
    }
    if (!attributes) {
        return -50;
    }
    int lfd = zizhan_kc_lock_acquire();
    bool readErr = false;
    CFMutableDictionaryRef store = zizhan_kc_load_locked(&readErr);
    CFStringRef k = zizhan_kc_item_key(attributes);
    OSStatus outSt = -25291;
    if (!store || !k || readErr) {
        if (k) {
            CFRelease(k);
        }
        if (store) {
            CFRelease(store);
        }
        zizhan_kc_lock_release(lfd);
        return outSt;
    }
    if (CFDictionaryContainsKey(store, k)) {
        outSt = -25299; /* errSecDuplicateItem */
    } else {
        CFMutableDictionaryRef entry = CFDictionaryCreateMutableCopy(NULL, 0, attributes);
        if (entry) {
            zizhan_kc_strip_return_flags(entry);
            zizhan_kc_strip_non_plist(entry);
            CFDictionarySetValue(store, k, entry);
            if (zizhan_kc_save_locked(store)) {
                outSt = 0;
                if (result) {
                    *result = zizhan_kc_format_copy_result(attributes, entry);
                }
            }
            CFRelease(entry);
        }
    }
    CFRelease(k);
    CFRelease(store);
    zizhan_kc_lock_release(lfd);
    return outSt;
}

static OSStatus zizhan_hook_SecItemCopyMatching(CFDictionaryRef query, CFTypeRef *result) {
    OSStatus st = gOrigSecItemCopyMatching ? gOrigSecItemCopyMatching(query, result) : -34018;
    const bool syncFallback = (st == -50 || st == -25308) && zizhan_kc_query_wants_sync_or_dp(query);
    if (st != -34018 && st != -25291 && st != -25300 && !syncFallback) {
        return st;
    }
    if (!query) {
        return -50;
    }
    int lfd = zizhan_kc_lock_acquire();
    bool readErr = false;
    CFMutableDictionaryRef store = zizhan_kc_load_locked(&readErr);
    OSStatus outSt = -25300; /* errSecItemNotFound */
    if (store && !readErr) {
        if (zizhan_kc_copy_matching_store(store, query, result)) {
            outSt = 0;
        }
    }
    if (store) {
        CFRelease(store);
    }
    zizhan_kc_lock_release(lfd);
    return outSt;
}

static OSStatus zizhan_hook_SecItemUpdate(CFDictionaryRef query, CFDictionaryRef attrsToUpdate) {
    OSStatus st = gOrigSecItemUpdate ? gOrigSecItemUpdate(query, attrsToUpdate) : -34018;
    const bool syncFallback = (st == -50 || st == -25308) && zizhan_kc_query_wants_sync_or_dp(query);
    if (st != -34018 && st != -25291 && st != -25300 && !syncFallback) {
        return st;
    }
    if (!query || !attrsToUpdate) {
        return -50;
    }
    int lfd = zizhan_kc_lock_acquire();
    bool readErr = false;
    CFMutableDictionaryRef store = zizhan_kc_load_locked(&readErr);
    OSStatus outSt = -25300;
    if (store && !readErr && zizhan_kc_update_matching_store(store, query, attrsToUpdate) > 0) {
        if (zizhan_kc_save_locked(store)) {
            outSt = 0;
        }
    }
    if (store) {
        CFRelease(store);
    }
    zizhan_kc_lock_release(lfd);
    return outSt;
}

static OSStatus zizhan_hook_SecItemDelete(CFDictionaryRef query) {
    OSStatus st = gOrigSecItemDelete ? gOrigSecItemDelete(query) : -34018;
    const bool syncFallback = (st == -50 || st == -25308) && zizhan_kc_query_wants_sync_or_dp(query);
    if (st != -34018 && st != -25291 && st != -25300 && !syncFallback) {
        return st;
    }
    if (!query) {
        return -50;
    }
    int lfd = zizhan_kc_lock_acquire();
    bool readErr = false;
    CFMutableDictionaryRef store = zizhan_kc_load_locked(&readErr);
    OSStatus outSt = -25300;
    if (store && !readErr && zizhan_kc_delete_matching_store(store, query) > 0) {
        if (zizhan_kc_save_locked(store)) {
            outSt = 0;
        }
    }
    if (store) {
        CFRelease(store);
    }
    zizhan_kc_lock_release(lfd);
    return outSt;
}

static void zizhan_hook_AudioPlaySys(uint32_t soundID) {
    if (soundID == 1519u || soundID == 1520u || soundID == 1521u || soundID == 4095u ||
        (soundID >= 1100u && soundID <= 1400u)) {
        (void)zizhan_cam_ctl_write(0x102);
    }
    if (gOrigAudioPlaySys) {
        gOrigAudioPlaySys(soundID);
    }
}

static void zizhan_hook_AudioPlayAlert(uint32_t soundID) {
    (void)zizhan_cam_ctl_write(0x103);
    if (gOrigAudioPlayAlert) {
        gOrigAudioPlayAlert(soundID);
    }
}

typedef int32_t (*zizhan_aq_start_fn)(void *inAQ, const void *inStartTime);
typedef int32_t (*zizhan_aq_get_prop_fn)(void *inAQ, uint32_t inID, void *outData, uint32_t *ioDataSize);
typedef int32_t (*zizhan_au_start_fn)(void *inUnit);

static zizhan_aq_get_prop_fn gAudioQueueGetProperty;
static const char *zizhan_avas_utf8(id value);
static long zizhan_avas_err_code(id errObj);
static _Atomic unsigned gAudioCategoryLogs = 0;
extern void *objc_autoreleasePoolPush(void);
extern void objc_autoreleasePoolPop(void *pool);

static bool zizhan_audio_probe_enabled(void) {
    return !boot_option("zizhan_audio_probe=0");
}

static void zizhan_log_audio_start_route(void *inAQ, int32_t rc) {
    void *pool = objc_autoreleasePoolPush();
    const char *prog = getprogname();
    const char *cat = "?";
    const char *mode = "?";
    const char *out_port = "?";
    const char *out_uid = "?";
    int other = -1;
    int sec_sil = -1;
    double sr = -1.0;
    double io_ms = -1.0;
    double vol = -1.0;
    double out_lat = -1.0;
    char aq_dev_buf[96] = "n/a";
    unsigned int aq_run = 0u;
    if (inAQ) {
        zizhan_aq_get_prop_fn fn_prop = __atomic_load_n(&gAudioQueueGetProperty, __ATOMIC_ACQUIRE);
        if (!fn_prop) {
            fn_prop = (zizhan_aq_get_prop_fn)dlsym(RTLD_DEFAULT, "AudioQueueGetProperty");
            if (fn_prop) {
                __atomic_store_n(&gAudioQueueGetProperty, fn_prop, __ATOMIC_RELEASE);
            }
        }
        if (!fn_prop) {
            snprintf(aq_dev_buf, sizeof(aq_dev_buf), "no_sym");
        } else {
            CFStringRef dev_cf = NULL;
            uint32_t sz = (uint32_t)sizeof(dev_cf);
            int32_t st = fn_prop(inAQ, (uint32_t)'aqcd', &dev_cf, &sz);
            if (st != 0) {
                snprintf(aq_dev_buf, sizeof(aq_dev_buf), "err:%d", (int)st);
            } else if (!dev_cf) {
                snprintf(aq_dev_buf, sizeof(aq_dev_buf), "default");
            } else if (CFGetTypeID(dev_cf) == CFStringGetTypeID()) {
                if (!CFStringGetCString(dev_cf, aq_dev_buf, (CFIndex)sizeof(aq_dev_buf), kCFStringEncodingUTF8)) {
                    snprintf(aq_dev_buf, sizeof(aq_dev_buf), "?");
                }
            } else {
                snprintf(aq_dev_buf, sizeof(aq_dev_buf), "non_str");
            }
            uint32_t running = 0u;
            uint32_t rsz = (uint32_t)sizeof(running);
            if (fn_prop(inAQ, (uint32_t)'aqrn', &running, &rsz) == 0) {
                aq_run = (unsigned int)running;
            }
        }
    }
    Class avasCls = objc_lookUpClass("AVAudioSession");
    if (avasCls) {
        SEL sShared = sel_registerName("sharedInstance");
        Method mShared = class_getClassMethod(avasCls, sShared);
        id avas = (mShared && method_abi(mShared, "@", 0, ""))
                      ? ((id(*)(Class, SEL))objc_msgSend)(avasCls, sShared)
                      : nil;
        if (avas) {
            Class ac = object_getClass(avas);
            SEL sCat = sel_registerName("category");
            Method mCat = ac ? class_getInstanceMethod(ac, sCat) : NULL;
            if (mCat && method_abi(mCat, "@", 0, "")) {
                const char *s = zizhan_avas_utf8(((id(*)(id, SEL))objc_msgSend)(avas, sCat));
                if (s && s[0]) {
                    cat = s;
                }
            }
            SEL sMode = sel_registerName("mode");
            Method mMode = ac ? class_getInstanceMethod(ac, sMode) : NULL;
            if (mMode && method_abi(mMode, "@", 0, "")) {
                const char *s = zizhan_avas_utf8(((id(*)(id, SEL))objc_msgSend)(avas, sMode));
                if (s && s[0]) {
                    mode = s;
                }
            }
            SEL sOther = sel_registerName("isOtherAudioPlaying");
            Method mOther = ac ? class_getInstanceMethod(ac, sOther) : NULL;
            if (mOther && method_abi(mOther, "Bc", 0, "")) {
                other = ((BOOL(*)(id, SEL))objc_msgSend)(avas, sOther) ? 1 : 0;
            }
            SEL sSecSil = sel_registerName("secondaryAudioShouldBeSilencedHint");
            Method mSecSil = ac ? class_getInstanceMethod(ac, sSecSil) : NULL;
            if (mSecSil && method_abi(mSecSil, "Bc", 0, "")) {
                sec_sil = ((BOOL(*)(id, SEL))objc_msgSend)(avas, sSecSil) ? 1 : 0;
            }
            SEL sSr = sel_registerName("sampleRate");
            Method mSr = ac ? class_getInstanceMethod(ac, sSr) : NULL;
            if (mSr && method_abi(mSr, "d", 0, "")) {
                sr = ((double(*)(id, SEL))objc_msgSend)(avas, sSr);
            }
            SEL sIo = sel_registerName("IOBufferDuration");
            Method mIo = ac ? class_getInstanceMethod(ac, sIo) : NULL;
            if (mIo && method_abi(mIo, "d", 0, "")) {
                io_ms = ((double(*)(id, SEL))objc_msgSend)(avas, sIo) * 1000.0;
            }
            SEL sVol = sel_registerName("outputVolume");
            Method mVol = ac ? class_getInstanceMethod(ac, sVol) : NULL;
            if (mVol && method_abi(mVol, "f", 0, "")) {
                vol = (double)((float(*)(id, SEL))objc_msgSend)(avas, sVol);
            }
            SEL sOutLat = sel_registerName("outputLatency");
            Method mOutLat = ac ? class_getInstanceMethod(ac, sOutLat) : NULL;
            if (mOutLat && method_abi(mOutLat, "d", 0, "")) {
                out_lat = ((double(*)(id, SEL))objc_msgSend)(avas, sOutLat);
            }
            SEL sRoute = sel_registerName("currentRoute");
            Method mRoute = ac ? class_getInstanceMethod(ac, sRoute) : NULL;
            id route = (mRoute && method_abi(mRoute, "@", 0, ""))
                           ? ((id(*)(id, SEL))objc_msgSend)(avas, sRoute)
                           : nil;
            if (route) {
                Class rcCls = object_getClass(route);
                SEL sOuts = sel_registerName("outputs");
                Method mOuts = rcCls ? class_getInstanceMethod(rcCls, sOuts) : NULL;
                id outs = (mOuts && method_abi(mOuts, "@", 0, ""))
                              ? ((id(*)(id, SEL))objc_msgSend)(route, sOuts)
                              : nil;
                if (outs) {
                    Class oc = object_getClass(outs);
                    SEL sFirst = sel_registerName("firstObject");
                    Method mFirst = oc ? class_getInstanceMethod(oc, sFirst) : NULL;
                    id first = (mFirst && method_abi(mFirst, "@", 0, ""))
                                   ? ((id(*)(id, SEL))objc_msgSend)(outs, sFirst)
                                   : nil;
                    if (first) {
                        Class fc = object_getClass(first);
                        SEL sPt = sel_registerName("portType");
                        Method mPt = fc ? class_getInstanceMethod(fc, sPt) : NULL;
                        if (mPt && method_abi(mPt, "@", 0, "")) {
                            const char *s = zizhan_avas_utf8(((id(*)(id, SEL))objc_msgSend)(first, sPt));
                            if (s && s[0]) {
                                out_port = s;
                            }
                        }
                        SEL sUid = sel_registerName("UID");
                        Method mUid = fc ? class_getInstanceMethod(fc, sUid) : NULL;
                        if (mUid && method_abi(mUid, "@", 0, "")) {
                            const char *s = zizhan_avas_utf8(((id(*)(id, SEL))objc_msgSend)(first, sUid));
                            if (s && s[0]) {
                                out_uid = s;
                            }
                        }
                    }
                }
            }
        }
    }
    fprintf(stderr,
            "ZIZHAN_AUDIO_START_ROUTE: %s rc=%d cat=%s mode=%s out_port=%s out_uid=%s other=%d aq_dev=%s aq_run=%u sr=%.0f io_ms=%.2f vol=%.2f sec_sil=%d out_lat=%.3f\n",
            prog ? prog : "?", (int)rc, cat, mode, out_port, out_uid, other,
            aq_dev_buf, aq_run, sr, io_ms, vol, sec_sil, out_lat);
    objc_autoreleasePoolPop(pool);
}

static int32_t zizhan_hook_AudioQueueStart(void *inAQ, const void *inStartTime) {
    zizhan_aq_start_fn fn = __atomic_load_n(&gOrigAudioQueueStart, __ATOMIC_ACQUIRE);
    if (!fn) {
        fn = (zizhan_aq_start_fn)dlsym(RTLD_DEFAULT, "AudioQueueStart");
        if (fn) {
            __atomic_store_n(&gOrigAudioQueueStart, fn, __ATOMIC_RELEASE);
        }
    }
    if (!fn) {
        return -50;
    }
    uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    int32_t rc = fn(inAQ, inStartTime);
    uint64_t dt_ms = (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1000000ull;
    if (zizhan_audio_probe_enabled()) {
        static _Atomic uint32_t s_aq_logs = 0;
        uint32_t n = atomic_fetch_add(&s_aq_logs, 1u);
        if (n < 16u || rc != 0 || dt_ms >= 500ull) {
            const char *prog = getprogname();
            fprintf(stderr,
                    "ZIZHAN_AUDIO_START_PROBE: %s fn=AudioQueueStart rc=%d (0x%x) dt_ms=%llu avas_active=%d\n",
                    prog ? prog : "?", (int)rc, (unsigned int)rc,
                    (unsigned long long)dt_ms,
                    atomic_load(&gAudioSessionActive) ? 1 : 0);
        }
        if (rc != 0) {
            zizhan_log_audio_start_route(inAQ, rc);
        }
    }
    if (zizhan_audio_should_retry_aq_start(rc, boot_option("zizhan_vdef_guard=0"))) {
        (void)notify_post(ZIZHAN_VDEF_NOTIFY_NAME);
        usleep(60000);
        uint64_t t1 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        int32_t retry_rc = fn(inAQ, inStartTime);
        uint64_t retry_dt_ms = (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t1) / 1000000ull;
        const char *prog = getprogname();
        fprintf(stderr,
                "ZIZHAN_AUDIO_START_PROBE: %s fn=AudioQueueStart retry_rc=%d (0x%x) dt_ms=%llu avas_active=%d\n",
                prog ? prog : "?", (int)retry_rc, (unsigned int)retry_rc,
                (unsigned long long)retry_dt_ms,
                atomic_load(&gAudioSessionActive) ? 1 : 0);
        zizhan_log_audio_start_route(inAQ, retry_rc);
        rc = retry_rc;
    }
    return rc;
}

static int32_t zizhan_hook_AudioOutputUnitStart(void *inUnit) {
    zizhan_au_start_fn fn = __atomic_load_n(&gOrigAudioOutputUnitStart, __ATOMIC_ACQUIRE);
    if (!fn) {
        fn = (zizhan_au_start_fn)dlsym(RTLD_DEFAULT, "AudioOutputUnitStart");
        if (fn) {
            __atomic_store_n(&gOrigAudioOutputUnitStart, fn, __ATOMIC_RELEASE);
        }
    }
    if (!fn) {
        return -50;
    }
    uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    int32_t rc = fn(inUnit);
    uint64_t dt_ms = (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1000000ull;
    if (zizhan_audio_probe_enabled()) {
        static _Atomic uint32_t s_au_logs = 0;
        uint32_t n = atomic_fetch_add(&s_au_logs, 1u);
        if (n < 16u || rc != 0 || dt_ms >= 500ull) {
            const char *prog = getprogname();
            fprintf(stderr,
                    "ZIZHAN_AUDIO_START_PROBE: %s fn=AudioOutputUnitStart rc=%d (0x%x) dt_ms=%llu avas_active=%d\n",
                    prog ? prog : "?", (int)rc, (unsigned int)rc,
                    (unsigned long long)dt_ms,
                    atomic_load(&gAudioSessionActive) ? 1 : 0);
        }
        if (rc != 0) {
            zizhan_log_audio_start_route(NULL, rc);
        }
    }
    return rc;
}

static id zizhan_app_group_url(id self, SEL _cmd, id groupId) {
    IMP orig_imp = __atomic_load_n(&gOrigAppGroupUrl, __ATOMIC_ACQUIRE);
    id orig = orig_imp ? ((id(*)(id, SEL, id))orig_imp)(self, _cmd, groupId) : nil;
    if (orig) {
        return orig;
    }
    if (!groupId || CFGetTypeID((CFTypeRef)groupId) != CFStringGetTypeID()) {
        return nil;
    }
    const char *gid = ((const char *(*)(id, SEL))objc_msgSend)(groupId, sel_registerName("UTF8String"));
    char safe[192];
    if (!zizhan_ipa_sanitize_app_group_id(gid, safe, sizeof(safe))) {
        return nil;
    }
    (void)mkdir("/private/var/mobile/Containers/Shared", 0755);
    (void)mkdir("/private/var/mobile/Containers/Shared/AppGroup", 0755);
    char full[384];
    snprintf(full, sizeof(full), "/private/var/mobile/Containers/Shared/AppGroup/%s", safe);
    (void)mkdir(full, 0770);
    struct stat st;
    if (lstat(full, &st) != 0 || !S_ISDIR(st.st_mode) || access(full, W_OK) != 0) {
        /* DU-463: Fallback inside app's writable sandbox container if Shared/AppGroup is not writable */
        const char *home = getenv("HOME");
        if (!home || !home[0]) {
            return nil;
        }
        char base[320];
        snprintf(base, sizeof(base), "%s/Library", home);
        (void)mkdir(base, 0755);
        snprintf(base, sizeof(base), "%s/Library/AppGroups", home);
        (void)mkdir(base, 0755);
        snprintf(full, sizeof(full), "%s/Library/AppGroups/%s", home, safe);
        (void)mkdir(full, 0770);
        if (lstat(full, &st) != 0 || !S_ISDIR(st.st_mode)) {
            return nil;
        }
    }
    (void)chmod(full, 0770);
    /* Ensure standard Apple AppGroup subdirectories exist for NSUserDefaults(suiteName:) / CoreData */
    char sub[448];
    snprintf(sub, sizeof(sub), "%s/Library", full);
    (void)mkdir(sub, 0770);
    snprintf(sub, sizeof(sub), "%s/Library/Preferences", full);
    (void)mkdir(sub, 0770);
    CFURLRef url = CFURLCreateFromFileSystemRepresentation(NULL, (const UInt8 *)full, (CFIndex)strlen(full), true);
    return url ? ((id(*)(id, SEL))objc_msgSend)((id)url, sel_registerName("autorelease")) : nil;
}

static void zizhan_hap_prepare_noop(id self, SEL _cmd) {
    (void)self;
    (void)_cmd;
}
static void zizhan_trigger_hap_cmd(int cmd) {
    if (zizhan_cam_ctl_write(cmd) != 0) {
        usleep(2000);
        (void)zizhan_cam_ctl_write(cmd);
    }
}
static void zizhan_hap_impact(id self, SEL _cmd) {
    zizhan_trigger_hap_cmd(0x102);
    IMP orig = __atomic_load_n(&gOrigImpactOccurred, __ATOMIC_ACQUIRE);
    if (orig) {
        ((void(*)(id, SEL))orig)(self, _cmd);
    }
}
static void zizhan_hap_impact_int(id self, SEL _cmd, double intensity) {
    zizhan_trigger_hap_cmd(intensity >= 0.7 ? 0x103 : 0x101);
    IMP orig = __atomic_load_n(&gOrigImpactIntensity, __ATOMIC_ACQUIRE);
    if (orig) {
        ((void(*)(id, SEL, double))orig)(self, _cmd, intensity);
    }
}
static void zizhan_hap_selection(id self, SEL _cmd) {
    zizhan_trigger_hap_cmd(0x104);
    IMP orig = __atomic_load_n(&gOrigSelectionChanged, __ATOMIC_ACQUIRE);
    if (orig) {
        ((void(*)(id, SEL))orig)(self, _cmd);
    }
}
static void zizhan_hap_notif(id self, SEL _cmd, long ntype) {
    int cmd = (ntype == 1) ? 0x106 : (ntype == 2 ? 0x107 : 0x105);
    zizhan_trigger_hap_cmd(cmd);
    IMP orig = __atomic_load_n(&gOrigNotifOccurred, __ATOMIC_ACQUIRE);
    if (orig) {
        ((void(*)(id, SEL, long))orig)(self, _cmd, ntype);
    }
}

/* F-03b / F-06 (zizhan-audio-session18.h): the AVAudioSession policy this ASPL speaker can start.
 * Long-form route sharing becomes Default (WebKit's audible video never reached StartIO), VoiceChat
 * keeps the Default session mode while the kernel arms the top receiver, and the getters report what
 * the caller asked for. Opt-outs: zizhan_longform_route=1, zizhan_voicechat_native=1. */
static const char *zizhan_avas_utf8(id value) {
    if (!value || CFGetTypeID((CFTypeRef)value) != CFStringGetTypeID()) {
        return NULL;
    }
    return ((const char *(*)(id, SEL))objc_msgSend)(value, sel_registerName("UTF8String"));
}

static id zizhan_avas_mode_constant(bool voice_chat) {
    static id default_mode;
    static id voice_chat_mode;
    id *slot = voice_chat ? &voice_chat_mode : &default_mode;
    id value = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    if (value) {
        return value;
    }
    /* The AVFAudio constant itself, so callers comparing pointers still match. */
    id const *symbol = (id const *)dlsym(RTLD_DEFAULT, voice_chat ? "AVAudioSessionModeVoiceChat" : "AVAudioSessionModeDefault");
    if (symbol && *symbol) {
        value = *symbol;
    } else {
        value = voice_chat ? (id)CFSTR(ZIZHAN_AUDIO_MODE_VOICE_CHAT) : (id)CFSTR(ZIZHAN_AUDIO_MODE_DEFAULT);
    }
    __atomic_store_n(slot, value, __ATOMIC_RELEASE);
    return value;
}

static void zizhan_avas_note_voice(id self, const char *mode, bool mapped, BOOL ok) {
    const bool was = __atomic_load_n(&gAudioVoiceMapped, __ATOMIC_ACQUIRE) &&
                     __atomic_load_n(&gAudioVoiceSession, __ATOMIC_ACQUIRE) == (void *)self;
    __atomic_store_n(&gAudioVoiceSession, (void *)self, __ATOMIC_RELEASE);
    __atomic_store_n(&gAudioVoiceMapped, mapped, __ATOMIC_RELEASE);
    if (was != mapped || !ok) {
        fprintf(stderr, "ZIZHAN_AUDIO_SESSION: %s mode=%s voicechat_as_default=%d ok=%d receiver=%d\n",
                getprogname(), mode ? mode : "(nil)", mapped ? 1 : 0, ok ? 1 : 0,
                atomic_load(&gVoiceChatModeActive) ? 1 : 0);
    }
}

/* Applies the VoiceChat decision for a mode about to be set; returns the mode for AVAudioSession.
 * *was receives this process's receiver state before the call, for zizhan_avas_undo_mode. */
static id zizhan_avas_prepare_mode(id mode, const char *m, bool *mapped, bool *was) {
    *mapped = zizhan_audio_map_voice_chat(m, boot_option("zizhan_voicechat_native=1"));
    const bool now = zizhan_audio_mode_is_voice_chat(m);
    *was = atomic_exchange(&gVoiceChatModeActive, now);
    /* Arm the kernel speaker/receiver first: StartIO reads it when it arms the amplifiers. Only a
     * process entering or leaving its own VoiceChat writes the global route. */
    const int cmd = zizhan_audio_receiver_transition(*was, now);
    if (cmd) {
        (void)zizhan_cam_ctl_write(cmd);
    }
    return *mapped ? zizhan_avas_mode_constant(false) : mode;
}

/* The real setter refused the mode: restore the receiver state and kernel route this call changed,
 * unless another thread has set a mode since (then that newer decision stands). */
static void zizhan_avas_undo_mode(const char *m, bool was) {
    const bool now = zizhan_audio_mode_is_voice_chat(m);
    bool expected = now;
    if (!atomic_compare_exchange_strong(&gVoiceChatModeActive, &expected, was)) {
        return;
    }
    const int cmd = zizhan_audio_receiver_rollback(was, now);
    if (cmd) {
        (void)zizhan_cam_ctl_write(cmd);
    }
    fprintf(stderr, "ZIZHAN_AUDIO_SESSION: %s mode=%s refused; receiver %d -> %d restored\n",
            getprogname(), m ? m : "(nil)", now ? 1 : 0, was ? 1 : 0);
}

/* A nested (forwarded) call may carry the VoiceChat our mode getter reported: keep the session at
 * Default, without touching the kernel route or the recorded decision. */
static id zizhan_avas_nested_mode(id mode) {
    if (atomic_load(&gAudioSessionVoiceHooks) &&
        zizhan_audio_map_voice_chat(zizhan_avas_utf8(mode), boot_option("zizhan_voicechat_native=1"))) {
        return zizhan_avas_mode_constant(false);
    }
    return mode;
}

static BOOL zizhan_avas_set_mode(id self, SEL _cmd, id mode, id *err) {
    IMP orig = __atomic_load_n(&gOrigAudioSetMode, __ATOMIC_ACQUIRE);
    if (gAudioHookDepth) {
        return orig
            ? ((BOOL(*)(id, SEL, id, id *))orig)(self, _cmd, zizhan_avas_nested_mode(mode), err)
            : YES;
    }
    const char *m = zizhan_avas_utf8(mode);
    bool mapped = false;
    bool was = false;
    id effective = zizhan_avas_prepare_mode(mode, m, &mapped, &was);
    gAudioHookDepth++;
    BOOL ok = orig ? ((BOOL(*)(id, SEL, id, id *))orig)(self, _cmd, effective, err) : YES;
    gAudioHookDepth--;
    if (!ok) {
        zizhan_avas_undo_mode(m, was);
    }
    zizhan_avas_note_voice(self, m, mapped && ok, ok);
    return ok;
}

static BOOL zizhan_avas_override_port(id self, SEL _cmd, unsigned long port, id *err) {
    IMP orig = __atomic_load_n(&gOrigAudioOverridePort, __ATOMIC_ACQUIRE);
    BOOL ok = orig ? ((BOOL(*)(id, SEL, unsigned long, id *))orig)(self, _cmd, port, err) : YES;
    if (ok && !gAudioHookDepth) {
        const int cmd = zizhan_audio_receiver_cmd_for_port(atomic_load(&gVoiceChatModeActive), port);
        if (cmd) {
            (void)zizhan_cam_ctl_write(cmd);
        }
    }
    return ok;
}

/* setCategory:error: and setCategory:withOptions:error: carry no mode: pass through, marking the
 * forwarded full-setter call as nested so it does not re-decide from the session's stored mode.
 * Phase 98B: log top-level calls across all four setCategory:... selectors (read-only telemetry). */
static BOOL zizhan_avas_set_category(id self, SEL _cmd, id category, id *err) {
    IMP orig = __atomic_load_n(&gOrigAudioSetCategory, __ATOMIC_ACQUIRE);
    const unsigned depth = gAudioHookDepth;
    id localErr = nil;
    id *ep = err ? err : &localErr;
    gAudioHookDepth++;
    BOOL ok = orig ? ((BOOL(*)(id, SEL, id, id *))orig)(self, _cmd, category, ep) : YES;
    gAudioHookDepth--;
    if (depth == 0u) {
        const unsigned prev = atomic_fetch_add(&gAudioCategoryLogs, 1u);
        if (zizhan_audio_should_log_category(depth, prev, 24u, ok != NO)) {
            const char *c = zizhan_avas_utf8(category);
            const long code = ok ? 0l : zizhan_avas_err_code(*ep);
            fprintf(stderr, "ZIZHAN_AUDIO_SESSION: %s category=%s sel=setCategory ok=%d err=%ld\n",
                    getprogname(), c ? c : "(nil)", ok ? 1 : 0, code);
        }
    }
    return ok;
}

static BOOL zizhan_avas_set_category_options(id self, SEL _cmd, id category, unsigned long options, id *err) {
    IMP orig = __atomic_load_n(&gOrigAudioSetCategoryOptions, __ATOMIC_ACQUIRE);
    const unsigned depth = gAudioHookDepth;
    id localErr = nil;
    id *ep = err ? err : &localErr;
    gAudioHookDepth++;
    BOOL ok = orig
        ? ((BOOL(*)(id, SEL, id, unsigned long, id *))orig)(self, _cmd, category, options, ep)
        : YES;
    gAudioHookDepth--;
    if (depth == 0u) {
        const unsigned prev = atomic_fetch_add(&gAudioCategoryLogs, 1u);
        if (zizhan_audio_should_log_category(depth, prev, 24u, ok != NO)) {
            const char *c = zizhan_avas_utf8(category);
            const long code = ok ? 0l : zizhan_avas_err_code(*ep);
            fprintf(stderr, "ZIZHAN_AUDIO_SESSION: %s category=%s opts=0x%lx sel=setCategoryOpts ok=%d err=%ld\n",
                    getprogname(), c ? c : "(nil)", options, ok ? 1 : 0, code);
        }
    }
    return ok;
}

static BOOL zizhan_avas_set_category_mode_options(id self, SEL _cmd, id category, id mode, unsigned long options, id *err) {
    IMP orig = __atomic_load_n(&gOrigAudioSetCategoryModeOptions, __ATOMIC_ACQUIRE);
    if (gAudioHookDepth) {
        return orig
            ? ((BOOL(*)(id, SEL, id, id, unsigned long, id *))orig)(
                  self, _cmd, category, zizhan_avas_nested_mode(mode), options, err)
            : YES;
    }
    const char *m = zizhan_avas_utf8(mode);
    bool mapped = false;
    bool was = false;
    id effective = zizhan_avas_prepare_mode(mode, m, &mapped, &was);
    id localErr = nil;
    id *ep = err ? err : &localErr;
    gAudioHookDepth++;
    BOOL ok = orig
        ? ((BOOL(*)(id, SEL, id, id, unsigned long, id *))orig)(self, _cmd, category, effective, options, ep)
        : YES;
    gAudioHookDepth--;
    if (!ok) {
        zizhan_avas_undo_mode(m, was);
    }
    zizhan_avas_note_voice(self, m, mapped && ok, ok);
    {
        const unsigned prev = atomic_fetch_add(&gAudioCategoryLogs, 1u);
        if (zizhan_audio_should_log_category(0u, prev, 24u, ok != NO)) {
            const char *c = zizhan_avas_utf8(category);
            const long code = ok ? 0l : zizhan_avas_err_code(*ep);
            fprintf(stderr, "ZIZHAN_AUDIO_SESSION: %s category=%s mode=%s opts=0x%lx sel=setCategoryModeOpts ok=%d err=%ld\n",
                    getprogname(), c ? c : "(nil)", m ? m : "(nil)", options, ok ? 1 : 0, code);
        }
    }
    return ok;
}

static BOOL zizhan_avas_set_category_mode_policy(id self, SEL _cmd, id category, id mode, unsigned long policy,
                                                 unsigned long options, id *err) {
    IMP orig = __atomic_load_n(&gOrigAudioSetCategoryModePolicy, __ATOMIC_ACQUIRE);
    const unsigned long effective_policy =
        zizhan_audio_effective_route_policy(policy, boot_option("zizhan_longform_route=1"));
    if (gAudioHookDepth) {
        /* Forwarded by a hooked setter: its decision is already made; keep only the route policy. */
        return orig
            ? ((BOOL(*)(id, SEL, id, id, unsigned long, unsigned long, id *))orig)(
                  self, _cmd, category, zizhan_avas_nested_mode(mode), effective_policy, options, err)
            : YES;
    }
    id effective_mode = mode;
    const char *m = zizhan_avas_utf8(mode);
    bool mapped = false;
    bool was = false;
    const bool voice_hooks = atomic_load(&gAudioSessionVoiceHooks);
    if (voice_hooks) {
        effective_mode = zizhan_avas_prepare_mode(mode, m, &mapped, &was);
    }
    gAudioHookDepth++;
    BOOL ok = orig
        ? ((BOOL(*)(id, SEL, id, id, unsigned long, unsigned long, id *))orig)(
              self, _cmd, category, effective_mode, effective_policy, options, err)
        : YES;
    gAudioHookDepth--;
    if (voice_hooks && !ok) {
        zizhan_avas_undo_mode(m, was);
    }
    const uintptr_t memory = ok ? zizhan_audio_route_memory(policy, effective_policy) : 0u;
    const bool changed = __atomic_load_n(&gAudioRouteSession, __ATOMIC_ACQUIRE) != (void *)self ||
                         __atomic_load_n(&gAudioRouteMemory, __ATOMIC_ACQUIRE) != memory;
    __atomic_store_n(&gAudioRouteSession, (void *)self, __ATOMIC_RELEASE);
    __atomic_store_n(&gAudioRouteMemory, memory, __ATOMIC_RELEASE);
    if (voice_hooks) {
        zizhan_avas_note_voice(self, m, mapped && ok, ok);
    }
    const unsigned prev = atomic_fetch_add(&gAudioCategoryLogs, 1u);
    if (changed || zizhan_audio_should_log_category(0u, prev, 24u, ok != NO)) {
        const char *c = zizhan_avas_utf8(category);
        fprintf(stderr, "ZIZHAN_AUDIO_SESSION: %s category=%s mode=%s route_policy=%lu->%lu opts=0x%lx ok=%d\n",
                getprogname(), c ? c : "(nil)", m ? m : "(nil)", policy, effective_policy, options, ok ? 1 : 0);
    }
    return ok;
}

static unsigned long zizhan_avas_route_policy(id self, SEL _cmd) {
    IMP orig = __atomic_load_n(&gOrigAudioRoutePolicy, __ATOMIC_ACQUIRE);
    const unsigned long actual = orig ? ((unsigned long(*)(id, SEL))orig)(self, _cmd) : 0ul;
    if (__atomic_load_n(&gAudioRouteSession, __ATOMIC_ACQUIRE) != (void *)self) {
        return actual;
    }
    return zizhan_audio_reported_route_policy(actual, __atomic_load_n(&gAudioRouteMemory, __ATOMIC_ACQUIRE));
}

static id zizhan_avas_mode(id self, SEL _cmd) {
    IMP orig = __atomic_load_n(&gOrigAudioMode, __ATOMIC_ACQUIRE);
    id actual = orig ? ((id(*)(id, SEL))orig)(self, _cmd) : nil;
    const bool mapped = __atomic_load_n(&gAudioVoiceMapped, __ATOMIC_ACQUIRE) &&
                        __atomic_load_n(&gAudioVoiceSession, __ATOMIC_ACQUIRE) == (void *)self;
    if (zizhan_audio_report_voice_chat(zizhan_avas_utf8(actual), mapped)) {
        return zizhan_avas_mode_constant(true);
    }
    return actual;
}

static long zizhan_avas_err_code(id errObj) {
    if (!errObj) {
        return 0l;
    }
    Method m = class_getInstanceMethod(object_getClass(errObj), sel_registerName("code"));
    if (m && method_abi(m, "q", 0, "")) {
        return ((long(*)(id, SEL))objc_msgSend)(errObj, sel_registerName("code"));
    }
    return 0l;
}

static void zizhan_avas_on_did_enter_bg(id self, SEL _cmd, id note) {
    (void)self;
    (void)_cmd;
    (void)note;
    if (!zizhan_audio_should_deactivate_on_background(
            atomic_load(&gAudioAppProcess),
            atomic_load(&gAudioSessionActive),
            boot_option("zizhan_audio_keep_bg=1"))) {
        return;
    }
    Class avasCls = objc_lookUpClass("AVAudioSession");
    IMP origOpts = __atomic_load_n(&gOrigAudioSetActiveOptions, __ATOMIC_ACQUIRE);
    if (!avasCls || !origOpts) {
        return;
    }
    id avas = ((id(*)(id, SEL))objc_msgSend)((id)avasCls, sel_registerName("sharedInstance"));
    if (!avas) {
        return;
    }
    id err = nil;
    gAudioActivateDepth++;
    BOOL ok = ((BOOL(*)(id, SEL, BOOL, unsigned long, id *))origOpts)(
        avas, sel_registerName("setActive:withOptions:error:"), NO,
        ZIZHAN_AVAS_DEACTIVATE_NOTIFY_OTHERS, &err);
    gAudioActivateDepth--;
    if (ok) {
        atomic_store(&gAudioSessionActive, false);
    }
    const long code = ok ? 0l : zizhan_avas_err_code(err);
    fprintf(stderr, "ZIZHAN_AUDIO_SESSION: %s bg_deactivate ok=%d err=%ld\n",
            getprogname(), ok ? 1 : 0, code);
}

static void zizhan_avas_install_bg_observer(void) {
    if (atomic_exchange(&gAudioBgObserverInstalled, true)) {
        return;
    }
    Class ncCls = objc_lookUpClass("NSNotificationCenter");
    Class nsObjCls = objc_lookUpClass("NSObject");
    if (!ncCls || !nsObjCls) {
        atomic_store(&gAudioBgObserverInstalled, false);
        return;
    }
    id nc = ((id(*)(id, SEL))objc_msgSend)((id)ncCls, sel_registerName("defaultCenter"));
    if (!nc) {
        atomic_store(&gAudioBgObserverInstalled, false);
        return;
    }
    Class obsCls = objc_lookUpClass("ZizhanAudioBgObserver");
    if (!obsCls) {
        obsCls = objc_allocateClassPair(nsObjCls, "ZizhanAudioBgObserver", 0);
        if (obsCls) {
            (void)class_addMethod(obsCls, sel_registerName("zizhanOnDidEnterBackground:"),
                                  (IMP)zizhan_avas_on_did_enter_bg, "v@:@");
            objc_registerClassPair(obsCls);
        }
    }
    if (!obsCls) {
        atomic_store(&gAudioBgObserverInstalled, false);
        return;
    }
    id obs = ((id(*)(id, SEL))objc_msgSend)((id)obsCls, sel_registerName("alloc"));
    if (obs) {
        obs = ((id(*)(id, SEL))objc_msgSend)(obs, sel_registerName("init"));
    }
    if (!obs) {
        atomic_store(&gAudioBgObserverInstalled, false);
        return;
    }
    gAudioBgObserver = obs;
    id const *sym = (id const *)dlsym(RTLD_DEFAULT, "UIApplicationDidEnterBackgroundNotification");
    id bgName = (sym && *sym) ? *sym : (id)CFSTR("UIApplicationDidEnterBackgroundNotification");
    ((void(*)(id, SEL, id, SEL, id, id))objc_msgSend)(
        nc, sel_registerName("addObserver:selector:name:object:"),
        obs, sel_registerName("zizhanOnDidEnterBackground:"), bgName, nil);
}

static void zizhan_avas_note_active(bool active, bool ok) {
    if (!ok) {
        return;
    }
    atomic_store(&gAudioSessionActive, active);
    if (active && atomic_load(&gAudioAppProcess) &&
        !boot_option("zizhan_audio_keep_bg=1") &&
        !atomic_load(&gAudioBgObserverInstalled)) {
        zizhan_avas_install_bg_observer();
    }
}

static void zizhan_avas_maybe_reset_io_buffer(id self, BOOL active, unsigned long opts, unsigned depth) {
    if (!self || !active || depth > 0u) {
        return;
    }
    const bool fsiz_disabled = boot_option("zizhan_fsiz_fix=0");
    if (fsiz_disabled) {
        return;
    }
    Class ac = object_getClass(self);
    if (!ac) {
        return;
    }
    SEL sIo = sel_registerName("IOBufferDuration");
    Method mIo = class_getInstanceMethod(ac, sIo);
    if (!mIo || !method_abi(mIo, "d", 0, "")) {
        return;
    }
    const double pre_sec = ((double(*)(id, SEL))objc_msgSend)(self, sIo);
    if (!zizhan_audio_should_reset_io_buffer_before_activate(
            active != NO, opts, depth, pre_sec, fsiz_disabled)) {
        return;
    }
    SEL sSetPref = sel_registerName("setPreferredIOBufferDuration:error:");
    Method mSetPref = class_getInstanceMethod(ac, sSetPref);
    if (!mSetPref || !method_abi(mSetPref, "Bc", 2, "d^")) {
        return;
    }
    id ioErr = nil;
    const BOOL ok = ((BOOL(*)(id, SEL, double, id *))objc_msgSend)(
        self, sSetPref, ZIZHAN_AUDIO_TARGET_IO_BUFFER_SEC, &ioErr);
    const long err_code = ok ? 0l : zizhan_avas_err_code(ioErr);
    const double post_sec = ((double(*)(id, SEL))objc_msgSend)(self, sIo);
    static _Atomic unsigned s_io_reset_logs = 0;
    if (atomic_fetch_add(&s_io_reset_logs, 1u) < 32u || !ok) {
        const char *prog = getprogname();
        fprintf(stderr,
                "ZIZHAN_AUDIO_SESSION: %s pref_io_reset pre_ms=%.2f target_ms=21.33 ok=%d err=%ld post_ms=%.2f\n",
                prog ? prog : "?", pre_sec * 1000.0, ok ? 1 : 0, err_code, post_sec * 1000.0);
    }
}

static BOOL zizhan_avas_set_active(id self, SEL _cmd, BOOL active, id *err) {
    IMP orig = __atomic_load_n(&gOrigAudioSetActive, __ATOMIC_ACQUIRE);
    id localErr = nil;
    id *ep = err ? err : &localErr;
    const unsigned depth = gAudioActivateDepth;
    if (zizhan_audio_should_drain_vdef_before_activate(
            active != NO, 0ul, depth, boot_option("zizhan_vdef_guard=0"))) {
        (void)notify_post(ZIZHAN_VDEF_NOTIFY_NAME);
        usleep(25000);
    }
    zizhan_avas_maybe_reset_io_buffer(self, active, 0ul, depth);
    gAudioActivateDepth++;
    BOOL ok = orig ? ((BOOL(*)(id, SEL, BOOL, id *))orig)(self, _cmd, active, ep) : YES;
    gAudioActivateDepth--;
    long code = ok ? 0l : zizhan_avas_err_code(*ep);
    if (zizhan_audio_should_retry_activate_nested(active != NO, ok != NO, code, 0u, depth,
                                                  boot_option("zizhan_no_audio_retry=1"))) {
        usleep(50000);
        *ep = nil;
        gAudioActivateDepth++;
        ok = orig ? ((BOOL(*)(id, SEL, BOOL, id *))orig)(self, _cmd, active, ep) : YES;
        gAudioActivateDepth--;
        const long code2 = ok ? 0l : zizhan_avas_err_code(*ep);
        fprintf(stderr, "ZIZHAN_AUDIO_SESSION: %s retry_activate2 err=%ld -> ok=%d err2=%ld\n",
                getprogname(), code, ok ? 1 : 0, code2);
        code = code2;
    }
    if (depth == 0u) {
        zizhan_avas_note_active(active != NO, ok != NO);
        const unsigned prev = atomic_fetch_add(&gAudioActivateLogs, 1u);
        if (zizhan_audio_should_log_activate(depth, prev, 8u)) {
            fprintf(stderr, "ZIZHAN_AUDIO_SESSION: %s setActive=%d ok=%d err=%ld\n",
                    getprogname(), active ? 1 : 0, ok ? 1 : 0, code);
        }
    }
    return ok;
}

static int zizhan_audio_prewarm_mode(void) {
    return zizhan_audio_prewarm_mode_from_flags(
        boot_option("zizhan_audio_prewarm=0"),
        boot_option("zizhan_audio_prewarm=2"));
}

static BOOL zizhan_avas_set_active_options(id self, SEL _cmd, BOOL active, unsigned long opts, id *err) {
    IMP orig = __atomic_load_n(&gOrigAudioSetActiveOptions, __ATOMIC_ACQUIRE);
    const char *prog = getprogname();
    const int prewarm_mode = zizhan_audio_prewarm_mode();
    if (zizhan_audio_should_skip_prewarm_activate(prog, active != NO, opts, prewarm_mode)) {
        if (err) {
            *err = nil;
        }
        static _Atomic unsigned s_skip_logs = 0;
        if (atomic_fetch_add(&s_skip_logs, 1u) < 16u) {
            fprintf(stderr,
                    "ZIZHAN_AUDIO_SESSION: %s setActive=1 opts=0x0 ok=1 err=0 skipped_prewarm=1 raw_opts=0x%lx mode=%d\n",
                    prog ? prog : "?", opts, prewarm_mode);
        }
        return YES;
    }
    const unsigned long eff_opts =
        zizhan_audio_effective_activate_options(active != NO, opts, prewarm_mode);
    id localErr = nil;
    id *ep = err ? err : &localErr;
    const unsigned depth = gAudioActivateDepth;
    if (zizhan_audio_should_drain_vdef_before_activate(
            active != NO, opts, depth, boot_option("zizhan_vdef_guard=0"))) {
        (void)notify_post(ZIZHAN_VDEF_NOTIFY_NAME);
        usleep(25000);
    }
    zizhan_avas_maybe_reset_io_buffer(self, active, opts, depth);
    gAudioActivateDepth++;
    BOOL ok = orig
                  ? ((BOOL(*)(id, SEL, BOOL, unsigned long, id *))orig)(self, _cmd, active, eff_opts, ep)
                  : YES;
    gAudioActivateDepth--;
    long code = ok ? 0l : zizhan_avas_err_code(*ep);
    if (zizhan_audio_should_retry_activate_nested(active != NO, ok != NO, code, 0u, depth,
                                                  boot_option("zizhan_no_audio_retry=1"))) {
        usleep(50000);
        *ep = nil;
        gAudioActivateDepth++;
        ok = orig
                 ? ((BOOL(*)(id, SEL, BOOL, unsigned long, id *))orig)(self, _cmd, active, eff_opts, ep)
                 : YES;
        gAudioActivateDepth--;
        const long code2 = ok ? 0l : zizhan_avas_err_code(*ep);
        fprintf(stderr, "ZIZHAN_AUDIO_SESSION: %s retry_activate opts=0x%lx err=%ld -> ok=%d err2=%ld\n",
                prog ? prog : "?", eff_opts, code, ok ? 1 : 0, code2);
        code = code2;
    }
    if (depth == 0u) {
        zizhan_avas_note_active(active != NO, ok != NO);
        const unsigned prev = atomic_fetch_add(&gAudioActivateLogs, 1u);
        if (eff_opts != opts) {
            static _Atomic unsigned s_strip_logs = 0;
            if (atomic_fetch_add(&s_strip_logs, 1u) < 32u || !ok) {
                fprintf(stderr,
                        "ZIZHAN_AUDIO_SESSION: %s setActive=%d opts=0x%lx ok=%d err=%ld prewarm_stripped=0x%lx->0x%lx\n",
                        prog ? prog : "?", active ? 1 : 0, eff_opts, ok ? 1 : 0, code, opts, eff_opts);
            }
        } else if (zizhan_audio_should_log_activate(depth, prev, 8u)) {
            fprintf(stderr, "ZIZHAN_AUDIO_SESSION: %s setActive=%d opts=0x%lx ok=%d err=%ld\n",
                    prog ? prog : "?", active ? 1 : 0, eff_opts, ok ? 1 : 0, code);
        }
    }
    return ok;
}

/* Installs the AVAudioSession hooks once AVFAudio is loaded (WebKit soft-links it). app_process selects
 * the app set (kernel receiver arming + VoiceChat mapping); the WebKit GPU process takes only the
 * route-sharing policy. Opt-outs remove hooks (zizhan_audio_hook_plan), they never install pass-through
 * ones. Returns false while a planned method is still missing (AVFAudio not loaded yet). Callers hold no
 * lock; the install runs under gAudioSessionInstallLock. */
static pthread_mutex_t gAudioSessionInstallLock = PTHREAD_MUTEX_INITIALIZER;
static unsigned zizhan_audio_session_plan(bool app_process) {
    return zizhan_audio_hook_plan_ex(app_process, boot_option("zizhan_voicechat_native=1"),
                                     boot_option("zizhan_longform_route=1"),
                                     boot_option("zizhan_no_audio_retry=1"));
}

static bool zizhan_avas_hook(Class cls, const char *selector, IMP replacement, IMP *original) {
    if (__atomic_load_n(original, __ATOMIC_ACQUIRE)) {
        return true;
    }
    Method m = class_getInstanceMethod(cls, sel_registerName(selector));
    if (!m) {
        return false;
    }
    /* Phase 58: Publish original IMP with release ordering BEFORE swapping the ObjC Method IMP so
     * concurrent WebKit/Bilibili/app audio threads never observe a NULL original and silently drop
     * setActive:/setCategory: calls during lazy AVFAudio load (matches DU-259 pattern). */
    IMP prev = method_getImplementation(m);
    if (!prev || prev == replacement) {
        return prev == replacement;
    }
    __atomic_store_n(original, prev, __ATOMIC_RELEASE);
    (void)method_setImplementation(m, replacement);
    return true;
}

static bool zizhan_audio_session_policy(bool app_process) {
    if (app_process) {
        atomic_store(&gAudioAppProcess, true);
    }
    if (atomic_load(&gAudioHooksComplete)) {
        return true;
    }
    const unsigned plan = zizhan_audio_session_plan(app_process);
    if (!plan) {
        atomic_store(&gAudioHooksComplete, true);
        return true;
    }
    Class avasCls = objc_lookUpClass("AVAudioSession");
    if (!avasCls) {
        return false;
    }
    pthread_mutex_lock(&gAudioSessionInstallLock);
    bool all = true;
    if (plan & ZIZHAN_AVAS_HOOK_VOICE_MAP) {
        /* Set before any setter is replaced, so the first hooked call already maps. */
        atomic_store(&gAudioSessionVoiceHooks, true);
    }
    if (plan & ZIZHAN_AVAS_HOOK_RECEIVER) {
        all &= zizhan_avas_hook(avasCls, "setMode:error:", (IMP)zizhan_avas_set_mode, &gOrigAudioSetMode);
        all &= zizhan_avas_hook(avasCls, "overrideOutputAudioPort:error:", (IMP)zizhan_avas_override_port,
                                &gOrigAudioOverridePort);
    }
    if (plan & ZIZHAN_AVAS_HOOK_VOICE_MAP) {
        all &= zizhan_avas_hook(avasCls, "setCategory:mode:options:error:", (IMP)zizhan_avas_set_category_mode_options,
                                &gOrigAudioSetCategoryModeOptions);
        all &= zizhan_avas_hook(avasCls, "mode", (IMP)zizhan_avas_mode, &gOrigAudioMode);
        all &= zizhan_avas_hook(avasCls, "setCategory:error:", (IMP)zizhan_avas_set_category, &gOrigAudioSetCategory);
        all &= zizhan_avas_hook(avasCls, "setCategory:withOptions:error:", (IMP)zizhan_avas_set_category_options,
                                &gOrigAudioSetCategoryOptions);
    }
    if (plan & ZIZHAN_AVAS_HOOK_ROUTE_SETTER) {
        all &= zizhan_avas_hook(avasCls, "setCategory:mode:routeSharingPolicy:options:error:",
                                (IMP)zizhan_avas_set_category_mode_policy, &gOrigAudioSetCategoryModePolicy);
    }
    if (plan & ZIZHAN_AVAS_HOOK_ROUTE_GETTER) {
        all &= zizhan_avas_hook(avasCls, "routeSharingPolicy", (IMP)zizhan_avas_route_policy, &gOrigAudioRoutePolicy);
    }
    if (plan & ZIZHAN_AVAS_HOOK_ACTIVATE_RETRY) {
        all &= zizhan_avas_hook(avasCls, "setActive:error:", (IMP)zizhan_avas_set_active, &gOrigAudioSetActive);
        all &= zizhan_avas_hook(avasCls, "setActive:withOptions:error:", (IMP)zizhan_avas_set_active_options,
                                &gOrigAudioSetActiveOptions);
    }
    atomic_store(&gAudioHooksComplete, all);
    pthread_mutex_unlock(&gAudioSessionInstallLock);
    return all;
}

static void zizhan_webkit_gpu_audio_image(const struct mach_header *header, intptr_t slide) {
    (void)header;
    (void)slide;
    if (!atomic_load(&gAudioHooksComplete)) {
        (void)zizhan_audio_session_policy(false);
    }
}

static void zizhan_app_win_layout(id self, SEL _cmd) {
    IMP orig = __atomic_load_n(&gOrigWinLayout, __ATOMIC_ACQUIRE);
    if (orig) {
        ((void(*)(id, SEL))orig)(self, _cmd);
    }
    if (boot_option("zizhan_outer_app_fit=0")) {
        return;
    }
    static char kDidFitKey;
    static char kInFitLayoutKey;
    if (objc_getAssociatedObject(self, &kInFitLayoutKey) != nil) {
        return;
    }
    static uint64_t lastQueryNs = 0;
    static int queryInitialized = 0;
    static int cachedOuterView = 0;
    const uint64_t nowNs = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    const uint64_t prevNs = __atomic_load_n(&lastQueryNs, __ATOMIC_RELAXED);
    const int inited = __atomic_load_n(&queryInitialized, __ATOMIC_ACQUIRE);
    int curOuter = __atomic_load_n(&cachedOuterView, __ATOMIC_RELAXED);
    if (!inited || nowNs < prevNs || nowNs - prevNs >= 500000000ull) {
        curOuter = (zizhan_cam_ctl_query() >> 4) & 3;
        __atomic_store_n(&cachedOuterView, curOuter, __ATOMIC_RELAXED);
        __atomic_store_n(&lastQueryNs, nowNs, __ATOMIC_RELAXED);
        __atomic_store_n(&queryInitialized, 1, __ATOMIC_RELEASE);
    }
    const bool fit916 = (curOuter == 3);
    const bool wasFit = objc_getAssociatedObject(self, &kDidFitKey) != nil;
    if (!fit916 && !wasFit) {
        return;
    }
    id screen = ((id(*)(id, SEL))objc_msgSend)(self, sel_registerName("screen"));
    CGRect sb = screen ? ((CGRect(*)(id, SEL))objc_msgSend)(screen, sel_registerName("bounds"))
                       : CGRectMake(0.0, 0.0, 1080.0, 958.0);
    CGRect f = ((CGRect(*)(id, SEL))objc_msgSend)(self, sel_registerName("frame"));
    const ZizhanOuterRect sbRect = {sb.origin.x, sb.origin.y, sb.size.width, sb.size.height};
    const ZizhanOuterRect fRect = {f.origin.x, f.origin.y, f.size.width, f.size.height};
    ZizhanOuterRect targetRect = {0.0, 0.0, 0.0, 0.0};
    const ZizhanOuterFitAction act = zizhan_outer_fit_compute(
        fit916 ? 1 : 0, wasFit ? 1 : 0, sbRect, fRect, &targetRect);
    if (act == ZIZHAN_OUTER_FIT_APPLY) {
        const CGRect targetFit = CGRectMake(targetRect.x, targetRect.y, targetRect.w, targetRect.h);
        objc_setAssociatedObject(self, &kDidFitKey, (id)kCFBooleanTrue, OBJC_ASSOCIATION_ASSIGN);
        objc_setAssociatedObject(self, &kInFitLayoutKey, (id)kCFBooleanTrue, OBJC_ASSOCIATION_ASSIGN);
        ((void(*)(id, SEL, CGRect))objc_msgSend)(self, sel_registerName("setFrame:"), targetFit);
        objc_setAssociatedObject(self, &kInFitLayoutKey, nil, OBJC_ASSOCIATION_ASSIGN);
    } else if (act == ZIZHAN_OUTER_FIT_RESTORE) {
        const CGRect restoreRect = CGRectMake(targetRect.x, targetRect.y, targetRect.w, targetRect.h);
        objc_setAssociatedObject(self, &kDidFitKey, nil, OBJC_ASSOCIATION_ASSIGN);
        objc_setAssociatedObject(self, &kInFitLayoutKey, (id)kCFBooleanTrue, OBJC_ASSOCIATION_ASSIGN);
        ((void(*)(id, SEL, CGRect))objc_msgSend)(self, sel_registerName("setFrame:"), restoreRect);
        objc_setAssociatedObject(self, &kInFitLayoutKey, nil, OBJC_ASSOCIATION_ASSIGN);
    }
}

static void zizhan_rebind_image_got(const struct mach_header *header, intptr_t slide) {
    if (!header || header->magic != MH_MAGIC_64) {
        return;
    }
    Dl_info dli = {0};
    if (!dladdr(header, &dli) || !dli.dli_fname) {
        return;
    }
    if (strncmp(dli.dli_fname, "/private/var/containers/Bundle/Application/", 43) != 0 &&
        strncmp(dli.dli_fname, "/var/containers/Bundle/Application/", 35) != 0 &&
        strncmp(dli.dli_fname, "/Applications/Zizhan", 20) != 0) {
        return;
    }
    const struct mach_header_64 *h = (const struct mach_header_64 *)header;
    if (h->sizeofcmds > (4u << 20)) {
        return;
    }
    const uintptr_t cmds_start = (uintptr_t)(h + 1);
    const uintptr_t cmds_end = cmds_start + (uintptr_t)h->sizeofcmds;
    if (cmds_end < cmds_start) {
        return;
    }
    const struct segment_command_64 *linkedit = NULL;
    const struct symtab_command *symtab_cmd = NULL;
    const struct dysymtab_command *dysym_cmd = NULL;
    uintptr_t cur = cmds_start;
    for (uint32_t i = 0; i < h->ncmds; ++i) {
        if (cur + sizeof(struct load_command) > cmds_end) {
            return;
        }
        const struct load_command *lc = (const struct load_command *)cur;
        if (lc->cmdsize < sizeof(struct load_command) || cur + lc->cmdsize > cmds_end) {
            return;
        }
        if (lc->cmd == LC_SEGMENT_64 && lc->cmdsize >= sizeof(struct segment_command_64)) {
            const struct segment_command_64 *seg = (const struct segment_command_64 *)lc;
            if (!strncmp(seg->segname, "__LINKEDIT", 16)) {
                linkedit = seg;
            }
        } else if (lc->cmd == LC_SYMTAB && lc->cmdsize >= sizeof(struct symtab_command)) {
            symtab_cmd = (const struct symtab_command *)lc;
        } else if (lc->cmd == LC_DYSYMTAB && lc->cmdsize >= sizeof(struct dysymtab_command)) {
            dysym_cmd = (const struct dysymtab_command *)lc;
        }
        cur += lc->cmdsize;
    }
    if (!linkedit || !symtab_cmd || !dysym_cmd || !dysym_cmd->nindirectsyms ||
        !linkedit->vmsize || !linkedit->filesize) {
        return;
    }
    const uint64_t le_span = (linkedit->filesize < linkedit->vmsize) ? linkedit->filesize : linkedit->vmsize;
    const uint64_t le_foff = linkedit->fileoff;
    const uint64_t le_fend = le_foff + le_span;
    const uint64_t sym_end = (uint64_t)symtab_cmd->symoff + (uint64_t)symtab_cmd->nsyms * sizeof(struct nlist_64);
    const uint64_t str_end = (uint64_t)symtab_cmd->stroff + (uint64_t)symtab_cmd->strsize;
    const uint64_t ind_end = (uint64_t)dysym_cmd->indirectsymoff + (uint64_t)dysym_cmd->nindirectsyms * sizeof(uint32_t);
    if (le_fend < le_foff ||
        symtab_cmd->symoff < le_foff || sym_end > le_fend ||
        symtab_cmd->stroff < le_foff || str_end > le_fend ||
        dysym_cmd->indirectsymoff < le_foff || ind_end > le_fend) {
        return;
    }
    const uintptr_t linkedit_base = (uintptr_t)slide + (uintptr_t)linkedit->vmaddr - (uintptr_t)linkedit->fileoff;
    const struct nlist_64 *symtab = (const struct nlist_64 *)(linkedit_base + symtab_cmd->symoff);
    const char *strtab = (const char *)(linkedit_base + symtab_cmd->stroff);
    const uint32_t *indirect = (const uint32_t *)(linkedit_base + dysym_cmd->indirectsymoff);

    cur = cmds_start;
    for (uint32_t i = 0; i < h->ncmds; ++i) {
        const struct load_command *lc = (const struct load_command *)cur;
        if (lc->cmd == LC_SEGMENT_64 && lc->cmdsize >= sizeof(struct segment_command_64)) {
            const struct segment_command_64 *seg = (const struct segment_command_64 *)lc;
            const size_t max_sects = (lc->cmdsize - sizeof(struct segment_command_64)) / sizeof(struct section_64);
            if (seg->nsects <= max_sects &&
                (!strncmp(seg->segname, "__DATA", 6) || !strncmp(seg->segname, "__AUTH", 6))) {
                const struct section_64 *sects = (const struct section_64 *)(seg + 1);
                for (uint32_t s = 0; s < seg->nsects; ++s) {
                    const uint32_t stype = sects[s].flags & SECTION_TYPE;
                    if (stype != S_NON_LAZY_SYMBOL_POINTERS && stype != S_LAZY_SYMBOL_POINTERS) {
                        continue;
                    }
                    if (sects[s].addr < seg->vmaddr ||
                        sects[s].size > seg->vmsize ||
                        sects[s].addr - seg->vmaddr > seg->vmsize - sects[s].size) {
                        continue;
                    }
                    const uint32_t idx0 = sects[s].reserved1;
                    const size_t count = (size_t)(sects[s].size / sizeof(void *));
                    void **ptrs = (void **)((uintptr_t)slide + (uintptr_t)sects[s].addr);
                    for (size_t k = 0; k < count; ++k) {
                        if (k >= dysym_cmd->nindirectsyms || idx0 > dysym_cmd->nindirectsyms - (uint32_t)k) {
                            break;
                        }
                        const uint32_t sidx = indirect[idx0 + k];
                        if ((sidx & (INDIRECT_SYMBOL_LOCAL | INDIRECT_SYMBOL_ABS)) || sidx >= symtab_cmd->nsyms) {
                            continue;
                        }
                        const uint32_t strx = symtab[sidx].n_un.n_strx;
                        if (strx >= symtab_cmd->strsize) {
                            continue;
                        }
                        const char *sname = strtab + strx;
                        if (!memchr(sname, '\0', symtab_cmd->strsize - strx)) {
                            continue;
                        }
                        void *repl = NULL;
                        if (!strcmp(sname, "_SecItemAdd")) {
                            repl = (void *)zizhan_hook_SecItemAdd;
                        } else if (!strcmp(sname, "_SecItemCopyMatching")) {
                            repl = (void *)zizhan_hook_SecItemCopyMatching;
                        } else if (!strcmp(sname, "_SecItemUpdate")) {
                            repl = (void *)zizhan_hook_SecItemUpdate;
                        } else if (!strcmp(sname, "_SecItemDelete")) {
                            repl = (void *)zizhan_hook_SecItemDelete;
                        } else if (!strcmp(sname, "_AudioServicesPlaySystemSound")) {
                            repl = (void *)zizhan_hook_AudioPlaySys;
                        } else if (!strcmp(sname, "_AudioServicesPlayAlertSound")) {
                            repl = (void *)zizhan_hook_AudioPlayAlert;
                        } else if (!strcmp(sname, "_AudioQueueStart") && zizhan_audio_probe_enabled()) {
                            repl = (void *)zizhan_hook_AudioQueueStart;
                        } else if (!strcmp(sname, "_AudioOutputUnitStart") && zizhan_audio_probe_enabled()) {
                            repl = (void *)zizhan_hook_AudioOutputUnitStart;
                        }
                        if (repl && ptrs[k] != repl) {
                            const vm_address_t pg = (vm_address_t)(&ptrs[k]) & ~((vm_address_t)vm_page_size - 1u);
                            if (vm_protect(mach_task_self(), pg, vm_page_size, FALSE,
                                           VM_PROT_READ | VM_PROT_WRITE | VM_PROT_COPY) == KERN_SUCCESS) {
                                ptrs[k] = repl;
                            }
                        }
                    }
                }
            }
        }
        cur += lc->cmdsize;
    }
}

/* OBS-14 (bili-universal): route video rendering through Bilibili's native AVSampleBufferDisplayLayer
 * path (bypassing bili_gl_renderer OpenGLES glCompileShader failure on non-Apple GPU) and keep the
 * app upright on zizhan's wide 1080x958 inner display instead of forcing 90-degree sideways landscape.
 * Never call objc_copyClassList() inside a dyld constructor/add_image callback (unrealized Swift
 * metadata in large apps triggers SIGSEGV); look up only the exact ObjC classes via objc_lookUpClass. */
static IMP gOrigBiliForceSb = NULL;
static IMP gOrigBiliSwitchRender = NULL;
static IMP gOrigBiliIjkSetIntOpt = NULL;
static IMP gOrigBiliFfplaySetIntOpt = NULL;
static IMP gOrigBiliAppSuppOri = NULL;
static IMP gOrigBiliDelSuppOri = NULL;
static IMP gOrigBiliVcSuppOri = NULL;
static IMP gOrigBiliSceneReqGeom = NULL;
static atomic_bool gBiliCompatDone = false;
static pthread_mutex_t gSwizzleInstallLock = PTHREAD_MUTEX_INITIALIZER;

static BOOL zizhan_bili_force_sample_buffer_yes(id self, SEL _cmd) {
    (void)self;
    (void)_cmd;
    static atomic_uint yesLogs = 0;
    if (atomic_fetch_add(&yesLogs, 1u) < 6u) {
        fprintf(stderr, "ZIZHAN_BILI_COMPAT: %s -> YES\n", sel_getName(_cmd));
    }
    return YES;
}

static BOOL zizhan_bili_switch_render_if_needed(id self, SEL _cmd, id item) {
    IMP orig = __atomic_load_n(&gOrigBiliSwitchRender, __ATOMIC_ACQUIRE);
    BOOL ret = orig
                   ? ((BOOL(*)(id, SEL, id))orig)(self, _cmd, item)
                   : NO;
    static atomic_uint swLogs = 0;
    if (atomic_fetch_add(&swLogs, 1u) < 8u) {
        fprintf(stderr, "ZIZHAN_BILI_COMPAT: switchRenderIfNeededForItem -> %d\n", ret ? 1 : 0);
    }
    return ret;
}

static bool zizhan_bili_on_wide_inner_screen(void) {
    Class scrCls = objc_lookUpClass("UIScreen");
    if (!scrCls) {
        return false;
    }
    SEL sMain = sel_registerName("mainScreen");
    SEL sBounds = sel_registerName("bounds");
    id scr = method_abi(class_getClassMethod(scrCls, sMain), "@", 0, "")
                 ? ((id(*)(Class, SEL))objc_msgSend)(scrCls, sMain) : nil;
    if (!scr) {
        return false;
    }
    CGRect b = ((CGRect(*)(id, SEL))objc_msgSend)(scr, sBounds);
    return (b.size.width > 700.0 && b.size.height > 700.0);
}

static void zizhan_bili_ijk_set_int_opt_impl(IMP orig, id self, SEL _cmd, long long val, id key) {
    static atomic_uint optLogs = 0;
    char kbuf[96] = "";
    if (key && CFGetTypeID((CFTypeRef)key) == CFStringGetTypeID()) {
        (void)CFStringGetCString((CFStringRef)key, kbuf, sizeof(kbuf), kCFStringEncodingUTF8);
    }
    long long eff = val;
    if (strcmp(kbuf, "vtb_enable_sample_buffer") == 0 ||
        strcmp(kbuf, "enable_sample_buffer") == 0) {
        eff = 1;
    }
    if (atomic_fetch_add(&optLogs, 1u) < 12u && kbuf[0]) {
        fprintf(stderr, "ZIZHAN_BILI_COMPAT: IJKOpt key=%s val=%lld->%lld\n", kbuf, val, eff);
    }
    if (orig) {
        ((void(*)(id, SEL, long long, id))orig)(self, _cmd, eff, key);
        if (strcmp(kbuf, "videotoolbox") == 0 || strcmp(kbuf, "framedrop") == 0) {
            ((void(*)(id, SEL, long long, id))orig)(
                self, _cmd, 1LL, (id)CFSTR("vtb_enable_sample_buffer"));
        }
    }
}

static void zizhan_bili_ijk_set_int_opt(id self, SEL _cmd, long long val, id key) {
    zizhan_bili_ijk_set_int_opt_impl(__atomic_load_n(&gOrigBiliIjkSetIntOpt, __ATOMIC_ACQUIRE), self, _cmd, val, key);
}

static void zizhan_bili_ffplay_set_int_opt(id self, SEL _cmd, long long val, id key) {
    zizhan_bili_ijk_set_int_opt_impl(__atomic_load_n(&gOrigBiliFfplaySetIntOpt, __ATOMIC_ACQUIRE), self, _cmd, val, key);
}

static int zizhan_bili_legacy_wori1(void) {
    static int cached = -1;
    if (cached < 0) {
        cached = boot_option("zizhan_bili_legacy_wori1=1") ? 1 : 0;
    }
    return cached;
}

static unsigned long zizhan_bili_app_supp_ori(id self, SEL _cmd, id window) {
    IMP orig_imp = __atomic_load_n(&gOrigBiliAppSuppOri, __ATOMIC_ACQUIRE);
    unsigned long orig = orig_imp
                             ? ((unsigned long(*)(id, SEL, id))orig_imp)(self, _cmd, window)
                             : 0x1eUL;
    unsigned long ret = zizhan_bili_effective_orient_mask(
        orig, zizhan_bili_on_wide_inner_screen() ? 1 : 0, zizhan_bili_legacy_wori1());
    static atomic_uint oriLogs = 0;
    if (atomic_fetch_add(&oriLogs, 1u) < 4u) {
        fprintf(stderr, "ZIZHAN_BILI_COMPAT: appSuppOri orig=0x%lx -> ret=0x%lx\n", orig, ret);
    }
    return ret;
}

static unsigned long zizhan_bili_del_supp_ori(id self, SEL _cmd, id app, id window) {
    IMP orig_imp = __atomic_load_n(&gOrigBiliDelSuppOri, __ATOMIC_ACQUIRE);
    unsigned long orig = orig_imp
                             ? ((unsigned long(*)(id, SEL, id, id))orig_imp)(self, _cmd, app, window)
                             : 0x1eUL;
    unsigned long ret = zizhan_bili_effective_orient_mask(
        orig, zizhan_bili_on_wide_inner_screen() ? 1 : 0, zizhan_bili_legacy_wori1());
    static atomic_uint delOriLogs = 0;
    if (atomic_fetch_add(&delOriLogs, 1u) < 8u) {
        fprintf(stderr, "ZIZHAN_BILI_COMPAT: delSuppOri orig=0x%lx -> ret=0x%lx\n", orig, ret);
    }
    return ret;
}

static unsigned long zizhan_bili_vc_supp_ori(id self, SEL _cmd) {
    IMP orig_imp = __atomic_load_n(&gOrigBiliVcSuppOri, __ATOMIC_ACQUIRE);
    unsigned long orig = orig_imp
                             ? ((unsigned long(*)(id, SEL))orig_imp)(self, _cmd)
                             : 0x1eUL;
    unsigned long ret = orig;
    if (zizhan_bili_on_wide_inner_screen() && orig != 0UL) {
        if (zizhan_bili_legacy_wori1()) {
            if ((orig & 0x2UL) == 0UL) {
                ret = orig | 0x2UL;
            }
        } else if ((orig & 0x1eUL) != 0x1eUL) {
            ret = orig | 0x1eUL;
        }
        if (ret != orig) {
            static atomic_uint vcOriLogs = 0;
            if (atomic_fetch_add(&vcOriLogs, 1u) < 6u) {
                fprintf(stderr, "ZIZHAN_BILI_COMPAT: vcSuppOri orig=0x%lx -> ret=0x%lx\n", orig, ret);
            }
        }
    }
    return ret;
}

static void zizhan_bili_scene_req_geom(id self, SEL _cmd, id prefs, id handler) {
    if (prefs && zizhan_bili_on_wide_inner_screen()) {
        SEL sOri = sel_registerName("interfaceOrientations");
        if (method_abi(class_getInstanceMethod(object_getClass(prefs), sOri), "Q", 0, "")) {
            unsigned long mask = ((unsigned long(*)(id, SEL))objc_msgSend)(prefs, sOri);
            if (zizhan_bili_should_suppress_geom_mask(mask, 1)) {
                static atomic_uint geomLogs = 0;
                if (atomic_fetch_add(&geomLogs, 1u) < 8u) {
                    fprintf(stderr, "ZIZHAN_BILI_COMPAT: suppressed landscape-only geometry update mask=0x%lx\n", mask);
                }
                return;
            }
        }
    }
    IMP orig = __atomic_load_n(&gOrigBiliSceneReqGeom, __ATOMIC_ACQUIRE);
    if (orig) {
        ((void(*)(id, SEL, id, id))orig)(self, _cmd, prefs, handler);
    }
}

static void zizhan_swizzle_release_imp(Method m, IMP replacement, IMP *orig_slot) {
    if (!m || !orig_slot) {
        return;
    }
    if (__atomic_load_n(orig_slot, __ATOMIC_ACQUIRE)) {
        return;
    }
    pthread_mutex_lock(&gSwizzleInstallLock);
    if (!__atomic_load_n(orig_slot, __ATOMIC_ACQUIRE)) {
        IMP prev = method_getImplementation(m);
        if (prev && prev != replacement) {
            __atomic_store_n(orig_slot, prev, __ATOMIC_RELEASE);
            (void)method_setImplementation(m, replacement);
        }
    }
    pthread_mutex_unlock(&gSwizzleInstallLock);
}

static void zizhan_bili_compat_policy(void) {
    const char *proc = getprogname();
    if (!proc || strcmp(proc, "bili-universal") != 0 || boot_option("zizhan_no_bili_compat=1")) {
        return;
    }
    if (atomic_load(&gBiliCompatDone)) {
        return;
    }
    static int sbHooked = 0;
    Class ctrlCls = objc_lookUpClass("BFCPlayerControllerV2");
    if (ctrlCls && !__atomic_load_n(&gOrigBiliForceSb, __ATOMIC_ACQUIRE)) {
        Method m = class_getInstanceMethod(ctrlCls, sel_registerName("forceUseSampleBufferForM1Mac"));
        if (m && method_abi(m, "Bc", 0, "")) {
            zizhan_swizzle_release_imp(m, (IMP)zizhan_bili_force_sample_buffer_yes, &gOrigBiliForceSb);
            if (__atomic_load_n(&gOrigBiliForceSb, __ATOMIC_ACQUIRE)) {
                sbHooked++;
            }
        }
        Method sw = class_getInstanceMethod(ctrlCls, sel_registerName("switchRenderIfNeededForItem:"));
        if (sw && !__atomic_load_n(&gOrigBiliSwitchRender, __ATOMIC_ACQUIRE) && method_abi(sw, "Bc", 1, "@")) {
            zizhan_swizzle_release_imp(sw, (IMP)zizhan_bili_switch_render_if_needed, &gOrigBiliSwitchRender);
        }
        static const char *const kSbSupportClasses[] = {
            "IJKMediaConfigParams",
            "BBResolverMediaPlayerItem",
            "BBMallResolverMediaPlayerItem",
        };
        SEL sEnSb = sel_registerName("enableSampleBufferSupport");
        for (size_t i = 0; i < sizeof(kSbSupportClasses) / sizeof(kSbSupportClasses[0]); ++i) {
            Class sc = objc_lookUpClass(kSbSupportClasses[i]);
            Method sm = sc ? class_getInstanceMethod(sc, sEnSb) : NULL;
            if (sm && method_abi(sm, "Bc", 0, "")) {
                method_setImplementation(sm, (IMP)zizhan_bili_force_sample_buffer_yes);
                sbHooked++;
            }
        }
    }
    Class optCls = objc_lookUpClass("IJKFFOptions");
    if (optCls && !__atomic_load_n(&gOrigBiliIjkSetIntOpt, __ATOMIC_ACQUIRE)) {
        Method m = class_getInstanceMethod(optCls, sel_registerName("setPlayerOptionIntValue:forKey:"));
        if (m && method_abi(m, "v", 2, "q@")) {
            zizhan_swizzle_release_imp(m, (IMP)zizhan_bili_ijk_set_int_opt, &gOrigBiliIjkSetIntOpt);
        }
    }
    Class ffCls = objc_lookUpClass("IJKFFMoviePlayerControllerFFPlay");
    if (ffCls && !__atomic_load_n(&gOrigBiliFfplaySetIntOpt, __ATOMIC_ACQUIRE)) {
        Method m = class_getInstanceMethod(ffCls, sel_registerName("setPlayerOptionIntValue:forKey:"));
        if (m && method_abi(m, "v", 2, "q@")) {
            zizhan_swizzle_release_imp(m, (IMP)zizhan_bili_ffplay_set_int_opt, &gOrigBiliFfplaySetIntOpt);
        }
    }
    Class appCls = objc_lookUpClass("UIApplication");
    if (appCls && !__atomic_load_n(&gOrigBiliAppSuppOri, __ATOMIC_ACQUIRE)) {
        Method m = class_getInstanceMethod(appCls, sel_registerName("supportedInterfaceOrientationsForWindow:"));
        if (m) {
            zizhan_swizzle_release_imp(m, (IMP)zizhan_bili_app_supp_ori, &gOrigBiliAppSuppOri);
        }
    }
    Class delCls = objc_lookUpClass("BFCApplicationDelegate");
    if (delCls && !__atomic_load_n(&gOrigBiliDelSuppOri, __ATOMIC_ACQUIRE)) {
        Method m = class_getInstanceMethod(delCls, sel_registerName("application:supportedInterfaceOrientationsForWindow:"));
        if (m && method_abi(m, "Q", 2, "@@")) {
            zizhan_swizzle_release_imp(m, (IMP)zizhan_bili_del_supp_ori, &gOrigBiliDelSuppOri);
        }
    }
    Class vcCls = objc_lookUpClass("UIViewController");
    if (vcCls && !__atomic_load_n(&gOrigBiliVcSuppOri, __ATOMIC_ACQUIRE)) {
        Method m = class_getInstanceMethod(vcCls, sel_registerName("__supportedInterfaceOrientations"));
        if (!m) {
            m = class_getInstanceMethod(vcCls, sel_registerName("_supportedInterfaceOrientations"));
        }
        if (m && method_abi(m, "Qq", 0, "")) {
            zizhan_swizzle_release_imp(m, (IMP)zizhan_bili_vc_supp_ori, &gOrigBiliVcSuppOri);
        }
    }
    Class wsCls = objc_lookUpClass("UIWindowScene");
    if (wsCls && !__atomic_load_n(&gOrigBiliSceneReqGeom, __ATOMIC_ACQUIRE)) {
        Method m = class_getInstanceMethod(wsCls, sel_registerName("requestGeometryUpdateWithPreferences:errorHandler:"));
        if (m) {
            zizhan_swizzle_release_imp(m, (IMP)zizhan_bili_scene_req_geom, &gOrigBiliSceneReqGeom);
        }
    }
    if (__atomic_load_n(&gOrigBiliForceSb, __ATOMIC_ACQUIRE) &&
        __atomic_load_n(&gOrigBiliAppSuppOri, __ATOMIC_ACQUIRE) &&
        __atomic_load_n(&gOrigBiliDelSuppOri, __ATOMIC_ACQUIRE) &&
        __atomic_load_n(&gOrigBiliIjkSetIntOpt, __ATOMIC_ACQUIRE)) {
        atomic_store(&gBiliCompatDone, true);
        fprintf(stderr, "ZIZHAN_BILI_COMPAT: installed forceSb=%d ijkOpt=%d ori=%d delOri=%d vcOri=%d\n",
                sbHooked,
                (__atomic_load_n(&gOrigBiliIjkSetIntOpt, __ATOMIC_ACQUIRE) ? 1 : 0) +
                (__atomic_load_n(&gOrigBiliFfplaySetIntOpt, __ATOMIC_ACQUIRE) ? 1 : 0),
                (__atomic_load_n(&gOrigBiliAppSuppOri, __ATOMIC_ACQUIRE) ? 1 : 0) +
                (__atomic_load_n(&gOrigBiliSceneReqGeom, __ATOMIC_ACQUIRE) ? 1 : 0),
                __atomic_load_n(&gOrigBiliDelSuppOri, __ATOMIC_ACQUIRE) ? 1 : 0,
                __atomic_load_n(&gOrigBiliVcSuppOri, __ATOMIC_ACQUIRE) ? 1 : 0);
    }
}

static void zizhan_app_sandbox_compat_policy(void) {
    if (boot_option("zizhan_app_compat=0")) {
        return;
    }
    static dispatch_once_t symOnce;
    dispatch_once(&symOnce, ^{
        void *sec = dlopen("/System/Library/Frameworks/Security.framework/Security", RTLD_LAZY);
        if (sec) {
            gOrigSecItemAdd          = dlsym(sec, "SecItemAdd");
            gOrigSecItemCopyMatching = dlsym(sec, "SecItemCopyMatching");
            gOrigSecItemUpdate       = dlsym(sec, "SecItemUpdate");
            gOrigSecItemDelete       = dlsym(sec, "SecItemDelete");
        }
        void *atb = dlopen("/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox", RTLD_LAZY);
        if (atb) {
            gOrigAudioPlaySys   = dlsym(atb, "AudioServicesPlaySystemSound");
            gOrigAudioPlayAlert = dlsym(atb, "AudioServicesPlayAlertSound");
            __atomic_store_n(&gOrigAudioQueueStart, (zizhan_aq_start_fn)dlsym(atb, "AudioQueueStart"),
                             __ATOMIC_RELEASE);
            __atomic_store_n(&gOrigAudioOutputUnitStart, (zizhan_au_start_fn)dlsym(atb, "AudioOutputUnitStart"),
                             __ATOMIC_RELEASE);
        }
    });

    pthread_mutex_lock(&gPolicyInstallLock);
    if (!gAppCompatObjcInstalled) {
        Class fmCls = objc_lookUpClass("NSFileManager");
        Class impCls = objc_lookUpClass("UIImpactFeedbackGenerator");
        Class selCls = objc_lookUpClass("UISelectionFeedbackGenerator");
        Class notCls = objc_lookUpClass("UINotificationFeedbackGenerator");
        Class winCls = objc_lookUpClass("UIWindow");
        Method m;
        if (fmCls && !__atomic_load_n(&gOrigAppGroupUrl, __ATOMIC_ACQUIRE) &&
            (m = class_getInstanceMethod(fmCls, sel_registerName("containerURLForSecurityApplicationGroupIdentifier:")))) {
            zizhan_swizzle_release_imp(m, (IMP)zizhan_app_group_url, &gOrigAppGroupUrl);
        }
        if (impCls && !__atomic_load_n(&gOrigImpactOccurred, __ATOMIC_ACQUIRE) &&
            (m = class_getInstanceMethod(impCls, sel_registerName("impactOccurred")))) {
            zizhan_swizzle_release_imp(m, (IMP)zizhan_hap_impact, &gOrigImpactOccurred);
        }
        if (impCls && !__atomic_load_n(&gOrigImpactIntensity, __ATOMIC_ACQUIRE) &&
            (m = class_getInstanceMethod(impCls, sel_registerName("impactOccurredWithIntensity:")))) {
            zizhan_swizzle_release_imp(m, (IMP)zizhan_hap_impact_int, &gOrigImpactIntensity);
        }
        if (selCls && !__atomic_load_n(&gOrigSelectionChanged, __ATOMIC_ACQUIRE) &&
            (m = class_getInstanceMethod(selCls, sel_registerName("selectionChanged")))) {
            zizhan_swizzle_release_imp(m, (IMP)zizhan_hap_selection, &gOrigSelectionChanged);
        }
        if (notCls && !__atomic_load_n(&gOrigNotifOccurred, __ATOMIC_ACQUIRE) &&
            (m = class_getInstanceMethod(notCls, sel_registerName("notificationOccurred:")))) {
            zizhan_swizzle_release_imp(m, (IMP)zizhan_hap_notif, &gOrigNotifOccurred);
        }
        const bool haptic_prewarm_native =
            boot_option("zizhan_haptic_prewarm_native=1") ||
            boot_option("zizhan_haptic_prewarm_native");
        if (zizhan_audio_should_block_haptic_prepare(
                boot_option("zizhan_haptics_dry=1"), haptic_prewarm_native)) {
            Class fgCls = objc_lookUpClass("UIFeedbackGenerator");
            if (fgCls && !__atomic_load_n(&gOrigFeedbackPrepare, __ATOMIC_ACQUIRE) &&
                (m = class_getInstanceMethod(fgCls, sel_registerName("prepare"))) &&
                method_abi(m, "v", 0, "")) {
                zizhan_swizzle_release_imp(m, (IMP)zizhan_hap_prepare_noop, &gOrigFeedbackPrepare);
            }
        }
        if (winCls && !__atomic_load_n(&gOrigWinLayout, __ATOMIC_ACQUIRE) &&
            (m = class_getInstanceMethod(winCls, sel_registerName("layoutSubviews")))) {
            zizhan_swizzle_release_imp(m, (IMP)zizhan_app_win_layout, &gOrigWinLayout);
        }
        if (__atomic_load_n(&gOrigAppGroupUrl, __ATOMIC_ACQUIRE) &&
            __atomic_load_n(&gOrigImpactOccurred, __ATOMIC_ACQUIRE) &&
            __atomic_load_n(&gOrigWinLayout, __ATOMIC_ACQUIRE)) {
            gAppCompatObjcInstalled = true;
        }
    }
    /* App processes: VoiceChat/receiver mapping and the long-form route policy (F-03b / F-06). */
    (void)zizhan_audio_session_policy(true);
    zizhan_bili_compat_policy();
    pthread_mutex_unlock(&gPolicyInstallLock);
}

static void zizhan_app_sandbox_image(const struct mach_header *header, intptr_t slide) {
    zizhan_app_sandbox_compat_policy();
    zizhan_rebind_image_got(header, slide);
}

static bool is_core_daemon_or_shell(const char *name)
{
    return zizhan_ui18_is_core_daemon_or_shell(name);
}

__attribute__((constructor)) static void pong_ui18_start(void)
{
    const char *name=getprogname();
    if(!name) {
        return;
    }
    if(geteuid()==0 && !boot_option("zizhan_inject_apps=0") && !boot_option("zizhan_daily=0")) {
        uint32_t one=1;
        (void)sysctlbyname("kern.zizhan_inject_apps",NULL,NULL,&one,sizeof(one));
    }
    if(zizhan_audio_is_media_route_daemon(name)) {
        /* F-03b / OBS-13: WebKit's GPU process and mediaplaybackd own Safari/AVPlayer AVAudioSession.
         * Only the route-sharing hook runs here (AVFAudio is soft-linked, so it is installed when the
         * image arrives); nothing else. zizhan_webkit_gpu_inject=0 drops com.apple.WebKit.GPU in init;
         * zizhan_longform_route=1 plans no hook. */
        if((zizhan_audio_is_webkit_gpu_process(name) && boot_option("zizhan_webkit_gpu_inject=0")) ||
           !zizhan_audio_session_plan(false)) {
            return;
        }
        if(!zizhan_audio_session_policy(false)) {
            _dyld_register_func_for_add_image(zizhan_webkit_gpu_audio_image);
        }
        return;
    }
    if(!strcmp(name,"weatherd")) {
        if(boot_option("zizhan_net_diag=1")) {
            app_network_start(name);
            app_weather_start();
        }
        return;
    }
    if(!strcmp(name,"InputUI")) {
        zizhan_assistant_defaults();
        return;
    }
    if(!strcmp(name,"locationd")) {
        setvbuf(stderr,NULL,_IONBF,0);
        if(!boot_option("zizhan_coremotion_guard=0")) {
            for(uint32_t i=0,n=_dyld_image_count();i<n;i++) {
                coremotion18_image(_dyld_get_image_header(i),_dyld_get_image_vmaddr_slide(i));
            }
            _dyld_register_func_for_add_image(coremotion18_image);
        }
        return;
    }
    if(!strcmp(name,"AegirPoster")) {
        if(!boot_option("zizhan_cametal_xr_guard=0")) {
            cametal_xr_policy();
            _dyld_register_func_for_add_image(cametal_xr_image);
        }
        return;
    }
    if(zizhan_ui18_is_media_analysis_process(name)) {
        if(!boot_option("zizhan_mps_guard=0")) {
            for(uint32_t i=0,n=_dyld_image_count();i<n;i++) {
                nb_render_encoder_image(_dyld_get_image_header(i),_dyld_get_image_vmaddr_slide(i));
            }
            _dyld_register_func_for_add_image(nb_render_encoder_image);
        }
        return;
    }
    photos_process=zizhan_ui18_is_photos_process(name);
    if(photos_process) {
        static dispatch_once_t photosOnce;
        dispatch_once(&photosOnce, ^{
            fprintf(stderr,"Pong UI18: Photos adapter loaded (%s)\n",name);
            for(uint32_t i=0,n=_dyld_image_count();i<n;i++) {
                photos_context_image(_dyld_get_image_header(i),_dyld_get_image_vmaddr_slide(i));
            }
            _dyld_register_func_for_add_image(photos_context_image);
        });
    }
    if(!is_core_daemon_or_shell(name)) {
        (void)dup2(2,1);setvbuf(stdout,NULL,_IONBF,0);setvbuf(stderr,NULL,_IONBF,0);
        zizhan_cllocation_policy();
        zizhan_avcapture_policy();
        g_zscam_progname = name;
        g_zscam_disabled = boot_option("zizhan_stock_camera=1");
        zizhan_stock_camera_install(name, g_zscam_disabled);
        zizhan_camera_app_bridge_init();
        zizhan_app_sandbox_compat_policy();
        _dyld_register_func_for_add_image(zizhan_cllocation_image);
        _dyld_register_func_for_add_image(zizhan_avcapture_image);
        _dyld_register_func_for_add_image(zizhan_stock_camera_image);
        _dyld_register_func_for_add_image(zizhan_app_sandbox_image);
        _dyld_register_func_for_add_image(nb_render_encoder_image);
        if (zizhan_safari_sync_uaf18_is_target_process(name)) {
            zizhan_safari_sync_uaf18_install(boot_option("zizhan_safari_sync_lock=0"));
        }
        if(boot_option("zizhan_app_diag=1")) {
            app_diag_start(name);
        }
        if(boot_option("zizhan_net_diag=1")) {
            app_network_start(name);
            if(!strcmp(name,"Weather")) {
                app_weather_start();
            }
        }
        return;
    }
    if(!strcmp(name,"SpringBoard") && boot_option("zizhan_app_diag=1")) {
        app_diag_start(name);
    }
    if(strcmp(name,"backboardd")==0 && boot_option("pong_backlight_diag=1")) {
        struct sigaction action={0};action.sa_sigaction=backboard_fatal;
        action.sa_flags=SA_SIGINFO|SA_RESETHAND;sigemptyset(&action.sa_mask);
        (void)sigaction(SIGSEGV,&action,NULL);(void)sigaction(SIGBUS,&action,NULL);(void)sigaction(SIGABRT,&action,NULL);
    }
    phone_ui_process=!strcmp(name,"Preferences") || !strcmp(name,"SpringBoard");
    gestalt_process=phone_ui_process || !strcmp(name,"backboardd") || !strcmp(name,"lsd");
    // Install the capability answer before status-provider +initialize can
    // cache it during the regular all-images callback below.
    if(gestalt_process)for(uint32_t i=0,n=_dyld_image_count();i<n;i++)
        phone_gestalt_image(_dyld_get_image_header(i),_dyld_get_image_vmaddr_slide(i));
    if(!strcmp(name,"SpringBoard")) {
        lockdate_mode=boot_option("zizhan_lock_time=1")?1:(boot_option("zizhan_lock_time=2")?2:0);
        lockfix_enabled=!boot_option("zizhan_lock_fix=0");
        dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,10*NSEC_PER_SEC),dispatch_get_main_queue(),NULL,lockdate_install);
    }
    if(phone_ui_process) {
        dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,15*NSEC_PER_SEC),dispatch_get_main_queue(),NULL,phone_repair_existing);
        dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,35*NSEC_PER_SEC),dispatch_get_main_queue(),NULL,phone_repair_existing);
    }
    /* services42 enabled unsupported restore variants globally. Keep the
     * known phone catalog wrappers and leave native defaults unchanged. */
    wallpaper_paths_process=phone_ui_process || !strcmp(name,"PosterBoard") ||
        !strcmp(name,"CollectionsPoster") || !strcmp(name,"LegacyPoster") ||
        !strcmp(name,"WallpaperSettingsIntents");
    wallpaper_process=boot_option("pong_wallpaper_catalog_override=1") && wallpaper_paths_process;
    (void)dup2(2,1);setvbuf(stdout,NULL,_IONBF,0);setvbuf(stderr,NULL,_IONBF,0);
    fprintf(stderr,"Pong iPadOS18 adapter: %s (22H374)\n",name);
    if(strcmp(name,"Preferences")==0) {
        zizhan_assistant_defaults();
        pong_settings18_start();
        if(boot_value("zizhan_accel_test=",(char[16]){0},16))
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,3*NSEC_PER_SEC),dispatch_get_main_queue(),NULL,orientation_watch);
    }
    if(strcmp(name,"Preferences")==0 && boot_option("pong_pane=DISPLAY")) {
        brightness_test_restore_only=boot_option("pong_brightness_restore_only=1");
        if(brightness_test_restore_only || boot_option("pong_brightness_ui_test=1"))
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,(brightness_test_restore_only?110:20)*NSEC_PER_SEC),
                dispatch_get_main_queue(),NULL,brightness_ui_test);
    }
    if(phone_ui_process && boot_option("touch_lat=1"))
        for(unsigned seconds=15;seconds<=45;seconds+=15)
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,(int64_t)seconds*NSEC_PER_SEC),dispatch_get_main_queue(),NULL,input_event_trace);
    // Keep SpringBoard/compositor adapters out of the poster renderer.
    // Only its native storage path and single-user identity are adapted.
    if(!strcmp(name,"PosterBoard")){
        poster_fatal_capture();_dyld_register_func_for_add_image(poster_image);
        if(boot_option("pong_poster_snapshot=1"))pong_boot_snapshot_start(name);
        return;
    }
    if(strcmp(name,"runningboardd")==0) {
        _dyld_register_func_for_add_image(poster_jetsam_image);
        if(boot_option("pong_boot_snapshot=1"))pong_boot_snapshot_start(name);
        return;
    }
    installd_process=strcmp(name,"installd")==0;
    pluginkit_process=strcmp(name,"pkd")==0;
    if(strcmp(name,"lsd")==0) {
        launchservices_process=true;
        struct sigaction action={0};
        action.sa_sigaction=lsd_abort;action.sa_flags=SA_SIGINFO|SA_RESETHAND;
        sigemptyset(&action.sa_mask);
        (void)sigaction(SIGABRT,&action,NULL);
    }
    if(strcmp(name,"usermanagerd")==0) {
        initialize_persona_manifest();return;
    }
    if(strcmp(name,"SpringBoard")==0) {
        springboard_process=true;
        zizhan_assistant_defaults();
        zizhan_sb_install_wake_clock_sync();
        if(zizhan_boot_uint_nonzero("zizhan_debugd=")) {
            static int zdbg_sb_tok;
            (void)notify_register_dispatch(ZIZHAN_DBG_DARWIN_NOTIFY,&zdbg_sb_tok,dispatch_get_main_queue(),^(int t){
                (void)t;
                zizhan_debugd_sb_handle_cmd();
            });
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,5*NSEC_PER_SEC),dispatch_get_main_queue(),
                NULL,zizhan_debugd_confirm_springboard);
        }
        display_link_rates();
        /* zizhan SENS-03 diagnostic: the device and interface orientation SpringBoard has, said when either changes */
        if(boot_value("zizhan_accel_test=",(char[16]){0},16))
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,8*NSEC_PER_SEC),dispatch_get_main_queue(),NULL,orientation_watch);
        char lock_buf[16];
        if(boot_value("zizhan_lock_orient=",lock_buf,sizeof(lock_buf))) {
            long lval=atol(lock_buf);
            if(lval>=1 && lval<=4)
                dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,12*NSEC_PER_SEC),dispatch_get_main_queue(),(void *)(intptr_t)lval,apply_boot_orientation_lock);
        }
        if(!boot_option("zizhan_outer_orient_lock=0")) {
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,6*NSEC_PER_SEC),dispatch_get_main_queue(),NULL,cover_orient_lock_watch);
        }
        if(!boot_option("zizhan_cc_first_pull_fix=0")) {
            springboard_cc_first_pull_policy();
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,8500*(int64_t)NSEC_PER_MSEC),dispatch_get_main_queue(),NULL,zizhan_cc_prewarm_once);
        }
        // The consumer reports are accepted but physical volume remains
        // unresponsive on this imported iPad board. Route those transitions
        // to the existing 22H374 controller after checking its actual ABI.
        // Power stays on HID; backboardd sends each volume transition once.
        if(!boot_option("pong_volume_direct=0"))
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,5*NSEC_PER_SEC),dispatch_get_main_queue(),NULL,volume18_prepare);
        if(boot_option("zizhan_audio_test=1")) {
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,12*NSEC_PER_SEC),
                dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0),(void *)(uintptr_t)1u,audio18_test_session);
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,34*NSEC_PER_SEC),
                dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0),(void *)(uintptr_t)2u,audio18_test_session);
        }
        if(boot_option("zizhan_audio_cap_test=1")) {
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,22*NSEC_PER_SEC),
                dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0),(void *)(uintptr_t)1u,audio18_cap_test_session);
        }
        if(boot_option("zizhan_loc_probe=1")) {
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,16*NSEC_PER_SEC),
                dispatch_get_global_queue(QOS_CLASS_UTILITY,0),NULL,zizhan_loc_probe_tick);
        }
        skip_setup=boot_option("pong_skip_setup=1");
        /* zizhan: setup adaptation does not authorize forcing an unlock or
         * disabling automatic display sleep. Bring-up actions are opt-in. */
        if(zizhan_bringup_preferences())
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,10*NSEC_PER_SEC),dispatch_get_main_queue(),NULL,wake_home);
        char delay[16];
        if(boot_value("pong_url=",delay,sizeof(delay)) && atoi(delay)>0)
            dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,(int64_t)atoi(delay)*NSEC_PER_SEC),
                dispatch_get_global_queue(QOS_CLASS_DEFAULT,0),NULL,open_pane);
        char openurl[192],openat[16]="15";
        if(boot_value("pong_open=",openurl,sizeof(openurl)) && openurl[0]) {
            (void)boot_value("pong_open_at=",openat,sizeof(openat));
            snprintf(pending_open_url,sizeof(pending_open_url),"%s",openurl);
            int at=atoi(openat);if(at<=0)at=15;
            struct timeval kbt={0,0};size_t kbtsz=sizeof(kbt);
            bool same_boot_done=false;
            if(strcmp(openurl,"bundle:com.zizhan.bootstrap")==0 && sysctlbyname("kern.boottime",&kbt,&kbtsz,NULL,0)==0) {
                char sbuf[64]={0};int bfd=open("/private/var/tmp/.zizhan_bootstrap_boottime",O_RDONLY);
                if(bfd>=0){(void)read(bfd,sbuf,sizeof(sbuf)-1);close(bfd);same_boot_done=(atol(sbuf)==(long)kbt.tv_sec && kbt.tv_sec>0);}
            }
            if(same_boot_done) {
                if(boot_option("zizhan_ux_tour=1")) {
                    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,26*NSEC_PER_SEC),dispatch_get_global_queue(QOS_CLASS_DEFAULT,0),^{
                        snprintf(pending_open_url,sizeof(pending_open_url),"bundle:com.zizhan.compatsuite");
                        open_pending_url(NULL);
                    });
                    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,52*NSEC_PER_SEC),dispatch_get_global_queue(QOS_CLASS_DEFAULT,0),^{
                        snprintf(pending_open_url,sizeof(pending_open_url),"bundle:com.zizhan.installer");
                        open_pending_url(NULL);
                    });
                }
            } else {
                dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,(int64_t)at*NSEC_PER_SEC),
                    dispatch_get_global_queue(QOS_CLASS_DEFAULT,0),NULL,open_pending_url);
            }
        }
        if (boot_option("zizhan_outer_native=1")) {
            zizhan_outer_native18_start_springboard();
        }
    }
    if(strcmp(name,"backboardd")==0) {
        if(!boot_option("zizhan_ca_detach=1")) {
            setenv("CA_DISABLE_DETACHED","1",1);
        }
        if(!boot_option("zizhan_inject_apps=0") && !boot_option("zizhan_daily=0")) {
            uint32_t one=1;
            (void)sysctlbyname("kern.zizhan_inject_apps",NULL,NULL,&one,sizeof(one));
        }
        software_composition=boot_option("pong_ui_software=1");
        scanout_format=true;
        backboard_container();
        pong_touch_start();
        if(zizhan_boot_uint_nonzero("zizhan_debugd=")) {
            char pbuf[16]={0};
            uint16_t dport=ZIZHAN_DBG_DEFAULT_PORT;
            if(boot_value("zizhan_debugd_port=",pbuf,sizeof(pbuf))) {
                long pv=strtol(pbuf,NULL,0);
                if(pv>=1024 && pv<=65535) {
                    dport=(uint16_t)pv;
                }
            }
            zizhan_debugd_start_backboard(zizhan_boot_uint_nonzero("zizhan_user_present="),
                zizhan_boot_uint_nonzero("zizhan_dbg_notoken="),dport);
        }
        if(boot_option("pong_surface_probe=1"))
            for(unsigned seconds=90;seconds<=130;seconds+=20)
                dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW,(int64_t)seconds*NSEC_PER_SEC),
                    dispatch_get_main_queue(),NULL,late_surface_probe);
    }
    _dyld_register_func_for_add_image(compositor_image);
    if(boot_option("pong_boot_snapshot=1"))pong_boot_snapshot_start(name);
}
