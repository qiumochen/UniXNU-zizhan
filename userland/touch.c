/* Pong touch-to-HID bridge.
 * Runs in backboardd, reads only actual Goodix samples. No graphics hooks. */
#include <CoreFoundation/CoreFoundation.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <unistd.h>
#include <fcntl.h>
#include <errno.h>
#include <math.h>
#include <poll.h>
#include <sys/sysctl.h>
#include <mach/mach_time.h>
#include <notify.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include "touch.h"
#include "zizhan-cb-cm-guard18.h"
#include "zizhan-oslog18.h"
#include "zizhan-cllocation18.h"
#define say(...) fprintf(stderr,__VA_ARGS__)
/* IOKit's HID event system, the part that has no public header on iOS (prototypes checked against 20F66) */
typedef struct __IOHIDEvent *IOHIDEventRef;
typedef struct __IOHIDEventSystemClient *IOHIDEventSystemClientRef;
typedef struct __IOHIDServiceClient *IOHIDServiceClientRef;

/* IOHIDVirtualServiceClientCallbacksV2 */
struct virtual_service_callbacks {
	uint64_t version;               /* 2 */
	void (*notification)(void *target, void *refcon, IOHIDServiceClientRef service, uint32_t type, CFDictionaryRef property);
	Boolean (*setProperty)(void *target, void *refcon, IOHIDServiceClientRef service, CFStringRef key, CFTypeRef value);
	CFTypeRef (*copyProperty)(void *target, void *refcon, IOHIDServiceClientRef service, CFStringRef key);
	IOHIDEventRef (*copyEvent)(void *target, void *refcon, IOHIDServiceClientRef service, uint32_t type, IOHIDEventRef matching, uint32_t options);
	int (*setOutputEvent)(void *target, void *refcon, IOHIDServiceClientRef service, IOHIDEventRef event);
	CFTypeRef (*copyMatchingEvent)(void *target, void *refcon, IOHIDServiceClientRef service, CFDictionaryRef matching);
};

static IOHIDEventSystemClientRef (*IOHIDEventSystemClientCreateWithType)(CFAllocatorRef allocator, int type, CFDictionaryRef attributes);
static void (*IOHIDEventSystemClientScheduleWithDispatchQueue)(IOHIDEventSystemClientRef client, dispatch_queue_t queue);
static IOHIDServiceClientRef (*IOHIDVirtualServiceClientCreateWithCallbacks)(IOHIDEventSystemClientRef client, CFDictionaryRef attributes,
    const struct virtual_service_callbacks *callbacks, void *target, void *refcon);
static Boolean (*IOHIDVirtualServiceClientRemove)(IOHIDServiceClientRef service);
static Boolean (*IOHIDVirtualServiceClientDispatchEvent)(IOHIDServiceClientRef service, IOHIDEventRef event);
static IOHIDEventRef (*IOHIDEventCreateDigitizerEvent)(CFAllocatorRef allocator, uint64_t time, uint32_t transducer, uint32_t index,
    uint32_t identity, uint32_t event_mask, uint32_t button_mask, double x, double y, double z, double tip_pressure,
    double barrel_pressure, double twist, Boolean range, Boolean touch, uint32_t options);
static IOHIDEventRef (*IOHIDEventCreateDigitizerFingerEvent)(CFAllocatorRef allocator, uint64_t time, uint32_t index, uint32_t identity,
    uint32_t event_mask, double x, double y, double z, double tip_pressure, double twist, Boolean range, Boolean touch,
    uint32_t options);
static IOHIDEventRef (*IOHIDEventCreateKeyboardEvent)(CFAllocatorRef allocator, uint64_t time,
    uint32_t usage_page,uint32_t usage,Boolean down,uint32_t options);
static void (*IOHIDEventAppendEvent)(IOHIDEventRef parent, IOHIDEventRef child, uint32_t options);
static void (*IOHIDEventSetIntegerValue)(IOHIDEventRef event, uint32_t field, CFIndex value);
/* zizhan SENS-03/04: x, y, z in g; ambient light in lux */
static IOHIDEventRef (*IOHIDEventCreateAccelerometerEvent)(CFAllocatorRef allocator, uint64_t time, double x, double y, double z,
    uint32_t options);
static IOHIDEventRef (*IOHIDEventCreateGyroEvent)(CFAllocatorRef allocator, uint64_t time, double x, double y, double z,
    uint32_t options);
static IOHIDEventRef (*IOHIDEventCreateCompassEvent)(CFAllocatorRef allocator, uint64_t time, double x, double y, double z,
    uint32_t options);
static IOHIDEventRef (*IOHIDEventCreateCompassEventWithType)(CFAllocatorRef allocator, uint64_t time, double x, double y, double z,
    uint32_t type, uint32_t subType, uint32_t options);
static IOHIDEventRef (*IOHIDEventCreateAmbientLightSensorEvent)(CFAllocatorRef allocator, uint64_t time, uint32_t value,
    uint32_t options);
#include "zizhan-hid-gyro-mag.h"
/* an orientation event of the "CoreMotion usage" kind: usage says how the device is held */
static IOHIDEventRef (*IOHIDEventCreateDeviceOrientationEventWithUsage)(CFAllocatorRef allocator, uint64_t time, uint32_t usage,
    uint32_t options);
static IOHIDEventRef (*IOHIDEventCreateVendorDefinedEvent)(CFAllocatorRef allocator, uint64_t time, uint32_t page, uint32_t usage,
    uint32_t version, uint8_t *data, CFIndex length, uint32_t options);

#define HID_CLIENT_SIMPLE               4       /* a client that only sends */
#define HID_CLIENT_RATE_CONTROLLED      3       /* what IOHIDEventSystemClientCreate() makes */
#define HID_PAGE_DIGITIZER              0x0d
#define HID_USAGE_TOUCH_SCREEN          0x04
#define HID_PAGE_CONSUMER               0x0c
#define HID_USAGE_CONSUMER_CONTROL      0x01
#define HID_USAGE_POWER                 0x30    /* the lock button */
#define HID_USAGE_MENU                  0x40    /* the home button */
#define HID_PAGE_APPLE_VENDOR           0xff00
#define HID_USAGE_ACCELEROMETER         0x03    /* kHIDUsage_AppleVendor_Accelerometer */
#define HID_USAGE_AMBIENT_LIGHT         0x04    /* kHIDUsage_AppleVendor_AmbientLightSensor */
#define HID_PAGE_SENSOR                 0x20
#define HID_USAGE_DEVICE_ORIENTATION    0x8a    /* kHIDUsage_Snsr_Orientation_DeviceOrientation */
#define HID_USAGE_VOLUME_UP             0xe9
#define HID_USAGE_VOLUME_DOWN           0xea
#define DIGITIZER_HAND                  3       /* kIOHIDDigitizerTransducerTypeHand */
#define DIGITIZER_RANGE                 0x1     /* event mask: what has changed */
#define DIGITIZER_TOUCH                 0x2
#define DIGITIZER_POSITION              0x4
#define DIGITIZER_FROM_EDGE_TIP         0x800   /* not a change: this finger came in over an edge of the screen */
#define FIELD_IS_BUILT_IN               0x4
#define FIELD_DIGITIZER_DISPLAY_INTEGRATED 0xb0019

#define MAX_FINGERS     10

/*
 * A finger that lands this close to an edge of the screen (a fraction of the width or the height)
 * is said to have come in over that edge. Apple's touch controller tells that from the shape of
 * the contact and marks the finger's events; UIKit's screen edge recognizers (the swipe up that
 * leaves an application, the swipe back in a navigation stack, the pull down from the top) take
 * no touch that is not so marked, whatever its path. All we have is where the finger landed.
 */
#define EDGE_SIDE       (16.0 / 375)
#define EDGE_TOP        (16.0 / 812)
#define EDGE_BOTTOM     (34.0 / 812)    /* the strip below the applications' content, where the home bar is */

static struct {
	bool touching, edge;
	double x, y;
} fingers[MAX_FINGERS];

static CFNumberRef
number(int value)
{
	return CFNumberCreate(NULL, kCFNumberIntType, &value);
}

/* A service of ours (the callbacks' refcon): what it says of itself, and whether the event server has taken it. */
struct service {
	CFMutableDictionaryRef properties;
	bool opened;
	bool display;
	bool sensor;            /* zizhan SENS-03: say what the event server and its clients set on it */
	unsigned told;
};

/* The properties of a service of ours; the event server asks for them one at a time. */
static CFTypeRef
service_copy_property(__attribute__((unused)) void *target, void *refcon, __attribute__((unused)) IOHIDServiceClientRef service, CFStringRef key)
{
    const struct service *state = (const struct service *)refcon;
    if (!state || !state->properties) {
        return NULL;
    }
    CFTypeRef value=key?CFDictionaryGetValue(state->properties,key):NULL;
	return value ? CFRetain(value) : NULL;
}

/*
 * What the window server last asked of the touch screen ("TouchDetectionMode"), in the low
 * byte: 1 = report touches; TOUCH_MODE_WAKE while the display is off and a tap is to wake it
 * -- which Apple's multitouch controller then does on its own; TOUCH_MODE_OFF = nothing at
 * all. (Seen: 0xff and 0xfe during the boot, 0x1 with the display on, 0x1fe after the lock
 * button.)
 */
#define TOUCH_MODE_WAKE         0xfe
#define TOUCH_MODE_OFF          0xff
static int touch_mode;
static int touch_edge_legacy;
static bool latency_trace;
static mach_timebase_info_data_t latency_clock;

/* Query folded lid state (bit 6 of kern.zizhan_cam_ctrl); returns 1 if folded, 0 otherwise. */
static int zizhan_touch_lid_closed(void)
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
    int out = 0;
    size_t out_sz = sizeof(out);
    if (mib_len > 0 && sysctl(mib, (u_int)mib_len, &out, &out_sz, NULL, 0) == 0) {
        return (int)(((uint32_t)out >> 6) & 1u);
    }
    return 0;
}
static uint64_t latency_us(uint64_t ticks)
{
    return latency_clock.denom ? (uint64_t)((__uint128_t)ticks * latency_clock.numer / latency_clock.denom / 1000) : 0;
}

/* What the event server tells a service of ours: said once per name, to learn what there is. */
static Boolean
service_set_property(__attribute__((unused)) void *target, void *refcon, __attribute__((unused)) IOHIDServiceClientRef service, CFStringRef key,
    CFTypeRef value)
{
    struct service *state = (struct service *)refcon;
    if (!state) {
        return false;
    }
	/* the last thing the event server does when it opens a service; see make_service() */
	if (key != NULL && value != NULL && CFEqual(key, CFSTR("DeviceOpenedByEventSystem")) &&
	    CFGetTypeID(value) == CFBooleanGetTypeID()) {
		__atomic_store_n(&state->opened,CFBooleanGetValue(value),__ATOMIC_RELEASE);
	}
	if (state->sensor && key != NULL && state->told++ < 24) {
		char name[64] = "?", text[96] = "?";
		CFStringRef shown = value ? CFCopyDescription(value) : NULL;

		CFStringGetCString(key, name, sizeof(name), kCFStringEncodingUTF8);
		if (shown) {
			CFStringGetCString(shown, text, sizeof(text), kCFStringEncodingUTF8);
			CFRelease(shown);
		}
		say("Zizhan sensors HID: set %s = %s\n", name, text);
	}
	if (state->display && key != NULL && value != NULL &&
        CFEqual(key, CFSTR("TouchDetectionMode")) && CFGetTypeID(value) == CFNumberGetTypeID()) {
		int mode = 0;

		CFNumberGetValue(value, kCFNumberIntType, &mode);
		if (mode != __atomic_load_n(&touch_mode,__ATOMIC_RELAXED)) {
			say("Pong touch HID: touch detection mode %#x\n", mode);
		}
		__atomic_store_n(&touch_mode,mode,__ATOMIC_RELAXED);
	}
	return true;
}

static void
service_notification(__attribute__((unused)) void *target, __attribute__((unused)) void *refcon, __attribute__((unused)) IOHIDServiceClientRef service,
    __attribute__((unused)) uint32_t type, __attribute__((unused)) CFDictionaryRef property)
{
}

static const struct virtual_service_callbacks service_callbacks = {
	.version = 2, .notification = service_notification, .setProperty = service_set_property,
	.copyProperty = service_copy_property,
};

/*
 * A HID service of ours inside the event server: built in, with one usage.
 *
 * The event server is this very program, and it is still starting. A client that reaches it at
 * the wrong moment of that (backboardd's "HID system open ... start": the connection is made
 * and then replaced, "IOHIDEventSystemServer died. Reestablishing connection.") is left with a
 * service the server cannot talk to and never opens -- and a touch screen that backboardd waits
 * for in vain ("still waiting for a main screen digitizer"). When that moment comes depends on
 * how fast the machine is and on how many processors it has, so no fixed delay avoids it:
 * the service is made again until the server has opened it.
 */
static IOHIDServiceClientRef
make_service(IOHIDEventSystemClientRef client, const char *product, int page, int usage, bool display)
{
	struct service *made = calloc(1, sizeof(*made));
	IOHIDServiceClientRef service = NULL;
	CFMutableDictionaryRef properties = CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks,
	    &kCFTypeDictionaryValueCallBacks);
	CFMutableDictionaryRef pair = CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks,
	    &kCFTypeDictionaryValueCallBacks);
	CFStringRef name = CFStringCreateWithCString(NULL, product, kCFStringEncodingUTF8);
	CFNumberRef page_number = number(page), usage_number = number(usage), zero = number(0);
	CFArrayRef pairs;
	if (!made || !properties || !pair || !name || !page_number || !usage_number || !zero) {
		free(made);
		if (properties) {
			CFRelease(properties);
		}
		if (pair) {
			CFRelease(pair);
		}
		if (name) {
			CFRelease(name);
		}
		if (page_number) {
			CFRelease(page_number);
		}
		if (usage_number) {
			CFRelease(usage_number);
		}
		if (zero) {
			CFRelease(zero);
		}
		return NULL;
	}

	CFDictionarySetValue(pair, CFSTR("DeviceUsagePage"), page_number);
	CFDictionarySetValue(pair, CFSTR("DeviceUsage"), usage_number);
	pairs = CFArrayCreate(NULL, (const void **)&pair, 1, &kCFTypeArrayCallBacks);
	if (!pairs) {
		free(made);
		CFRelease(properties);
		CFRelease(pair);
		CFRelease(name);
		CFRelease(page_number);
		CFRelease(usage_number);
		CFRelease(zero);
		return NULL;
	}
	CFDictionarySetValue(properties, CFSTR("PrimaryUsagePage"), page_number);
	CFDictionarySetValue(properties, CFSTR("PrimaryUsage"), usage_number);
	CFDictionarySetValue(properties, CFSTR("DeviceUsagePage"), page_number);
	CFDictionarySetValue(properties, CFSTR("DeviceUsage"), usage_number);
	CFDictionarySetValue(properties, CFSTR("DeviceUsagePairs"), pairs);
	CFDictionarySetValue(properties, CFSTR("Built-In"), kCFBooleanTrue);
	CFDictionarySetValue(properties, CFSTR("Transport"), display?CFSTR("SPI"):CFSTR("Virtual"));
	CFDictionarySetValue(properties, CFSTR("Manufacturer"), CFSTR("Pong"));
	CFDictionarySetValue(properties, CFSTR("Product"), name);
	CFDictionarySetValue(properties, CFSTR("VendorID"), zero);
	CFDictionarySetValue(properties, CFSTR("ProductID"), zero);
	if (page == 1 && usage == 6) {
		CFNumberRef ansi_country = number(33);
		if (ansi_country != NULL) {
			CFDictionarySetValue(properties, CFSTR("CountryCode"), ansi_country);
			CFRelease(ansi_country);
		}
		CFDictionarySetValue(properties, CFSTR("StandardType"), zero);
	}
	if (display) {
		CFDictionarySetValue(properties, CFSTR("DisplayIntegrated"), kCFBooleanTrue);
	}
	/* the dictionary stays: it is what service_copy_property() answers from */
	made->properties = properties;
	made->display = display;
	made->sensor = page == HID_PAGE_APPLE_VENDOR || page == HID_PAGE_SENSOR;
	CFRelease(pair);CFRelease(pairs);CFRelease(name);
	CFRelease(page_number);CFRelease(usage_number);CFRelease(zero);
	for (int attempt = 1; attempt <= 20; attempt++) {
		__atomic_store_n(&made->opened,false,__ATOMIC_RELEASE);
		service = IOHIDVirtualServiceClientCreateWithCallbacks(client, properties, &service_callbacks, NULL, made);
		if (service == NULL) {
            sleep(1);continue;
		}
		for (int tenths = 0; tenths < ZIZHAN_TOUCH_OPEN_TENTHS && !__atomic_load_n(&made->opened,__ATOMIC_ACQUIRE); tenths++) {
			usleep(100000);
		}
		if (__atomic_load_n(&made->opened,__ATOMIC_ACQUIRE)) {
			break;
		}
		say("Pong touch HID: the event server has not opened \"%s\" (attempt %d): making it again\n", product, attempt);
		IOHIDVirtualServiceClientRemove(service);
		CFRelease(service);
		service = NULL;
	}
	return service;
}

/* One frame of the touch screen: the hand, and under it every finger that is down or has just lifted. */
static void
send_touch(IOHIDServiceClientRef screen, const struct pong_touch *t)
{
	uint32_t change = t->type == PONG_TOUCH_MOVE ? DIGITIZER_POSITION : DIGITIZER_RANGE | DIGITIZER_TOUCH;
	IOHIDEventRef hand, finger;
	bool any = false;
	unsigned f = t->finger;

	if (f >= MAX_FINGERS ||
	    (t->type != PONG_TOUCH_DOWN && t->type != PONG_TOUCH_MOVE && t->type != PONG_TOUCH_UP) ||
	    (t->type != PONG_TOUCH_DOWN && !fingers[f].touching)) {
		return;
	}
	fingers[f].touching = t->type != PONG_TOUCH_UP;
	double nx = (double)t->x / 65535.0;
	double ny = (double)t->y / 65535.0;
	if (nx < 0.0) {
		nx = 0.0;
	} else if (nx > 1.0) {
		nx = 1.0;
	}
	if (ny < 0.0) {
		ny = 0.0;
	} else if (ny > 1.0) {
		ny = 1.0;
	}
	fingers[f].x = nx;
	fingers[f].y = ny;
	if (t->type == PONG_TOUCH_DOWN) {
		const int lid_closed = zizhan_touch_lid_closed();
		const int legacy = __atomic_load_n(&touch_edge_legacy, __ATOMIC_RELAXED);
		fingers[f].edge = zizhan_touch_is_edge(fingers[f].x, fingers[f].y, lid_closed, legacy) != 0;
	}
	for (unsigned i = 0; i < MAX_FINGERS; i++) {
		any |= fingers[i].touching;
	}

	hand = IOHIDEventCreateDigitizerEvent(NULL, t->time, DIGITIZER_HAND, 0, 0, change & ~DIGITIZER_RANGE, 0, fingers[f].x,
	    fingers[f].y, 0, 0, 0, 0, any, any, 0);
    if (!hand) return;
	IOHIDEventSetIntegerValue(hand, FIELD_DIGITIZER_DISPLAY_INTEGRATED, 1);
	IOHIDEventSetIntegerValue(hand, FIELD_IS_BUILT_IN, 1);
	for (unsigned i = 0; i < MAX_FINGERS; i++) {
		if (!fingers[i].touching && i != f) {
			continue;
		}
		finger = IOHIDEventCreateDigitizerFingerEvent(NULL, t->time, i + 1, i + 2,
		    (i == f ? change : 0) | (fingers[i].edge ? DIGITIZER_FROM_EDGE_TIP : 0), fingers[i].x, fingers[i].y, 0,
		    fingers[i].touching ? 1.0 : 0.0, 0, fingers[i].touching, fingers[i].touching, 0);
        if (!finger) {CFRelease(hand);return;}
		IOHIDEventSetIntegerValue(finger, FIELD_DIGITIZER_DISPLAY_INTEGRATED, 1);
		IOHIDEventAppendEvent(hand, finger, 0);
		CFRelease(finger);
	}
    if (!IOHIDVirtualServiceClientDispatchEvent(screen,hand)) {
        static unsigned failures;
        if (failures++<3) fprintf(stderr,"Pong touch HID: event dispatch refused\n");
    }
	CFRelease(hand);
}

/* A real tap can wake the display in the requested wake-detection mode.
 * This consumer service is the tap-to-wake adapter, not a physical button
 * driver. Do not send the same contact into a locked/asleep application. */
static void
tap_wake(IOHIDServiceClientRef control,uint64_t time)
{
    if (!control || !IOHIDEventCreateKeyboardEvent) return;
    for (unsigned down=1;;down=0) {
        IOHIDEventRef event=IOHIDEventCreateKeyboardEvent(NULL,time,HID_PAGE_CONSUMER,HID_USAGE_POWER,down,0);
        if (event) {
            IOHIDEventSetIntegerValue(event,FIELD_IS_BUILT_IN,1);
            IOHIDVirtualServiceClientDispatchEvent(control,event);CFRelease(event);
        }
        if (!down) break;
    }
}

static void
release_contacts(IOHIDServiceClientRef screen,uint64_t time)
{
    for (unsigned i=0;i<MAX_FINGERS;i++) if (fingers[i].touching) {
        struct pong_touch up={time,PONG_TOUCH_UP,i,
            (uint32_t)(fingers[i].x*65535),(uint32_t)(fingers[i].y*65535)};
        send_touch(screen,&up);
    }
}

static void *
input_thread(void *unused)
{
    (void)unused;pthread_setname_np("Pong touch HID");
    int device=-1;
    for (unsigned i=0;i<30 && device<0;i++) {
        device=open("/dev/pong-touch",O_RDONLY);
        if (device<0) sleep(1);
    }
    if (device<0) {say("Pong touch HID: real touch device unavailable (%s); SKIP\n",strerror(errno));return NULL;}
    IOHIDEventSystemClientRef client=NULL;IOHIDServiceClientRef screen=NULL,wake_control=NULL;
    const int types[]={HID_CLIENT_SIMPLE,HID_CLIENT_RATE_CONTROLLED};
    /* Register during BackBoard's main-screen digitizer initialization.
     * make_service already retries a server that is not ready yet. */
    for (unsigned i=0;i<2 && !screen;i++) {
        client=IOHIDEventSystemClientCreateWithType(NULL,types[i],NULL);
        if (!client) continue;
        dispatch_queue_t q = dispatch_queue_create("pong.touch.hid", NULL);
        if (!q) {
            CFRelease(client);
            continue;
        }
        IOHIDEventSystemClientScheduleWithDispatchQueue(client, q);
        dispatch_release(q);
        screen=make_service(client,"Pong Goodix Berlin-D",HID_PAGE_DIGITIZER,HID_USAGE_TOUCH_SCREEN,true);
        if (!screen) CFRelease(client);
    }
    if (!screen) {say("Pong touch HID: server did not open digitizer; SKIP\n");close(device);return NULL;}
    if (IOHIDEventCreateKeyboardEvent)
        wake_control=make_service(client,"Pong touch wake control",HID_PAGE_CONSUMER,HID_USAGE_CONSUMER_CONTROL,false);
    say("Pong touch HID: display-integrated digitizer opened\n");
    if (wake_control) say("Pong touch HID: tap-to-wake consumer opened\n");
    char bootargs[2048]={};size_t bootargs_size=sizeof(bootargs)-1;
    if (sysctlbyname("kern.zizhan_bootargs",bootargs,&bootargs_size,NULL,0) != 0) {
        bootargs_size=sizeof(bootargs)-1;
        (void)sysctlbyname("kern.bootargs",bootargs,&bootargs_size,NULL,0);
    }
    bootargs[sizeof(bootargs)-1]=0;
    {
        const char *option=strstr(bootargs,"touch_lat=1");
        latency_trace=option && (option==bootargs || option[-1]==' ') && (option[11]==0 || option[11]==' ');
        const int edge_leg=zizhan_hid_edge_tip_legacy_enabled(bootargs);
        __atomic_store_n(&touch_edge_legacy,edge_leg,__ATOMIC_RELAXED);
        say("Pong touch HID: edge_tip_legacy=%d (inner_edge=%.1fpt)\n",edge_leg,ZIZHAN_INNER_EDGE_PT);
    }
    if(mach_timebase_info(&latency_clock)!=KERN_SUCCESS)latency_trace=false;
    unsigned latency_count=0,first_move=0;
    struct pong_touch sample;unsigned count=0,waking=0;ssize_t length;
    while ((length=read(device,&sample,sizeof(sample)))>0 || (length<0 && errno==EINTR)) {
        const uint64_t received=latency_trace?mach_absolute_time():0;
        if (length<0) continue;
        if (length!=(ssize_t)sizeof(sample) || sample.type<PONG_TOUCH_DOWN || sample.type>PONG_TOUCH_UP) continue;
        if (sample.finger>=MAX_FINGERS) continue;
        if (count++<4) say("Pong touch HID: type=%u finger=%u xy=%u,%u\n",sample.type,sample.finger,sample.x,sample.y);
        unsigned mode=(unsigned)__atomic_load_n(&touch_mode,__ATOMIC_RELAXED)&0xff;
        unsigned bit=1u<<sample.finger;
        if (mode==TOUCH_MODE_OFF || mode==TOUCH_MODE_WAKE) {
            release_contacts(screen,sample.time);
            if (mode==TOUCH_MODE_WAKE && sample.type==PONG_TOUCH_DOWN && !waking)
                tap_wake(wake_control,sample.time);
            if (sample.type==PONG_TOUCH_UP) waking&=~bit;else waking|=bit;
            continue;
        }
        if (waking&bit) {if (sample.type==PONG_TOUCH_UP) waking&=~bit;continue;}
        send_touch(screen,&sample);
        if(latency_trace && latency_count<120) {
            if(sample.type==PONG_TOUCH_DOWN)first_move&=~bit;
            if(sample.type==PONG_TOUCH_DOWN || (sample.type==PONG_TOUCH_MOVE && !(first_move&bit))) {
                if(sample.type==PONG_TOUCH_MOVE)first_move|=bit;
                fprintf(stderr,"tl: h type %u sample %llu received %llu sent %llu\n",sample.type,
                    latency_us(sample.time),latency_us(received),latency_us(mach_absolute_time()));
                latency_count++;
            }
            if(sample.type==PONG_TOUCH_UP)first_move&=~bit;
        }
    }
    /* Release outstanding contacts if the physical source goes away. */
    release_contacts(screen,mach_absolute_time());
    if (wake_control) {IOHIDVirtualServiceClientRemove(wake_control);CFRelease(wake_control);}
    close(device);IOHIDVirtualServiceClientRemove(screen);CFRelease(screen);CFRelease(client);
    return NULL;
}

static void *
buttons_thread(void *unused)
{
    (void)unused;pthread_setname_np("Pong physical keys");
    int fd=-1;
    for (unsigned i=0;i<30 && fd<0;i++) {fd=open("/dev/pong-buttons",O_RDONLY);if (fd<0) sleep(1);}
    if (fd<0) {say("Pong keys HID: verified PMIC input unavailable; SKIP\n");return NULL;}
    IOHIDEventSystemClientRef client=NULL;IOHIDServiceClientRef keys=NULL;
    const int types[]={HID_CLIENT_SIMPLE,HID_CLIENT_RATE_CONTROLLED};
    for (unsigned i=0;i<2 && !keys;i++) {
        client=IOHIDEventSystemClientCreateWithType(NULL,types[i],NULL);
        if (!client) continue;
        dispatch_queue_t q = dispatch_queue_create("pong.keys.hid", NULL);
        if (!q) {
            CFRelease(client);
            continue;
        }
        IOHIDEventSystemClientScheduleWithDispatchQueue(client, q);
        dispatch_release(q);
        keys=make_service(client,"Pong physical side and volume keys",HID_PAGE_CONSUMER,HID_USAGE_CONSUMER_CONTROL,false);
        if (!keys) CFRelease(client);
    }
    if (!keys) {say("Pong keys HID: event server unavailable; SKIP\n");close(fd);return NULL;}
    say("Pong keys HID: physical side/volume consumer opened\n");
    struct pong_touch sample;ssize_t n;unsigned held=0;
    int ready=-1,volume_tokens[2]={-1,-1};uint64_t volume_counts[2]={0,0};
    (void)notify_register_check("dev.unixnu.pong.volume18.ready",&ready);
    (void)notify_register_check("dev.unixnu.pong.volume18.increase",&volume_tokens[0]);
    (void)notify_register_check("dev.unixnu.pong.volume18.decrease",&volume_tokens[1]);
    const uint32_t usages[]={HID_USAGE_POWER,HID_USAGE_VOLUME_UP,HID_USAGE_VOLUME_DOWN};
    while ((n=read(fd,&sample,sizeof(sample)))>0 || (n<0 && errno==EINTR)) {
        if (n<0) continue;
        if (n!=(ssize_t)sizeof(sample) || sample.finger>=3 ||
            (sample.type!=PONG_BUTTON_DOWN && sample.type!=PONG_BUTTON_UP)) continue;
        bool down=sample.type==PONG_BUTTON_DOWN;
        uint64_t native_ready=0;
        if (sample.finger && ready>=0 && !notify_get_state(ready,&native_ready) && native_ready==1 &&
            volume_tokens[sample.finger-1]>=0) {
            // Darwin24 accepted the consumer HID report but did not dispatch
            // its volume action on this imported iPad board. Deliver only
            // volume transitions to SpringBoard's actual volume controller.
            // A press counter preserves a short click if notify coalesces
            // its down/up pair; power remains on the working HID route.
            unsigned index=sample.finger-1;
            if(down)volume_counts[index]++;
            uint64_t state=(volume_counts[index]<<1)|(unsigned)down;
            if(!notify_set_state(volume_tokens[index],state) &&
               !notify_post(index?"dev.unixnu.pong.volume18.decrease":"dev.unixnu.pong.volume18.increase")) {
                say("Pong keys18: volume=%u down=%u native action queued\n",index,down);
                continue;
            }
        }
        IOHIDEventRef event=IOHIDEventCreateKeyboardEvent(NULL,sample.time,HID_PAGE_CONSUMER,
            usages[sample.finger],down,0);
        if (!event) continue;
        IOHIDEventSetIntegerValue(event,FIELD_IS_BUILT_IN,1);
        Boolean sent=IOHIDVirtualServiceClientDispatchEvent(keys,event);CFRelease(event);
        if (down) held|=1u<<sample.finger;else held&=~(1u<<sample.finger);
        say("Pong keys HID: key=%u down=%u sent=%u\n",sample.finger,down,sent);
    }
    for (unsigned i=0;i<3;i++) if (held&(1u<<i)) {
        IOHIDEventRef up=IOHIDEventCreateKeyboardEvent(NULL,mach_absolute_time(),HID_PAGE_CONSUMER,usages[i],false,0);
        if (up) {IOHIDVirtualServiceClientDispatchEvent(keys,up);CFRelease(up);}
    }
    IOHIDVirtualServiceClientRemove(keys);CFRelease(keys);CFRelease(client);close(fd);return NULL;
}

/*
 * zizhan SENS-03 / OBS-15: dispatch a CoreMotion {0x20, 0x8a} device orientation event (usage 100..106)
 * with a monotonically growing vendor-defined timestamp child (page 0xff15, usage 2) so CLOrientationNotifier
 * never drops the sample as stale.
 */
static Boolean
zizhan_dispatch_orient_event(IOHIDServiceClientRef held, uint64_t stamp, int orient)
{
    if (!held || !IOHIDEventCreateDeviceOrientationEventWithUsage || !IOHIDEventCreateVendorDefinedEvent) {
        return false;
    }
    IOHIDEventRef turned=IOHIDEventCreateDeviceOrientationEventWithUsage(NULL,stamp,100u+(uint32_t)orient,0);
    if (!turned) {
        return false;
    }
    IOHIDEventRef clock=IOHIDEventCreateVendorDefinedEvent(NULL,stamp,0xff15,2,0,(uint8_t *)&stamp,sizeof(stamp),0);
    if (clock) {
        IOHIDEventAppendEvent(turned,clock,0);
        CFRelease(clock);
    }
    IOHIDEventSetIntegerValue(turned,FIELD_IS_BUILT_IN,1);
    const Boolean sent=IOHIDVirtualServiceClientDispatchEvent(held,turned);
    CFRelease(turned);
    return sent;
}

/*
 * zizhan SENS-03: the accelerometer of the sensor DSP as a built-in HID accelerometer. /dev/zizhan-sensors (XNU patch 0038)
 * appears once the DSP has listed the sensor, about a minute after the desktop, and only with boot-arg zizhan_slpi=4; samples
 * are mm/s2 in the Android sense (+z reads +g lying face up). iOS reads -1 g on z there, so every axis changes sign.
 */
/* Diagnostic (boot-arg zizhan_accel_test): what CoreMotion's orientation detector, the one backboardd itself listens to, makes
 * of the samples. 1 portrait, 2 upside down, 3 and 4 landscape, 5 face up, 6 face down. */
static void
orientation_probe(void)
{
    Class manager_class=objc_getClass("CMDeviceOrientationManager"),queue_class=objc_getClass("NSOperationQueue");
    if (!manager_class || !queue_class) {say("Zizhan sensors HID: no CMDeviceOrientationManager in this process\n");return;}
    id manager=((id(*)(id,SEL))objc_msgSend)(((id(*)(Class,SEL))objc_msgSend)(manager_class,sel_registerName("alloc")),sel_registerName("init"));
    id queue=((id(*)(id,SEL))objc_msgSend)(((id(*)(Class,SEL))objc_msgSend)(queue_class,sel_registerName("alloc")),sel_registerName("init"));
    SEL start=sel_registerName("startDeviceOrientationUpdatesToQueue:withHandler:");
    if (!manager || !queue || !class_respondsToSelector(manager_class,start)) {say("Zizhan sensors HID: orientation manager unusable\n");return;}
    void (^handler)(id,id)=^(id orientation,id error) {
        static unsigned said;
        SEL value=sel_registerName("orientation");
        int now=orientation && class_respondsToSelector(object_getClass(orientation),value)?
            ((int(*)(id,SEL))objc_msgSend)(orientation,value):-1;
        if (said++<60) say("Zizhan sensors HID: CoreMotion orientation %d%s\n",now,error?" (error)":"");
    };
    ((void(*)(id,SEL,id,id))objc_msgSend)(manager,start,queue,(id)handler);
    SEL available=sel_registerName("isDeviceOrientationAvailable"),active=sel_registerName("isDeviceOrientationActive");
    say("Zizhan sensors HID: orientation probe started (available %d active %d)\n",
        class_respondsToSelector(manager_class,available)?(int)((BOOL(*)(id,SEL))objc_msgSend)(manager,available):-1,
        class_respondsToSelector(manager_class,active)?(int)((BOOL(*)(id,SEL))objc_msgSend)(manager,active):-1);
}

static uint64_t
zizhan_mach_ticks_to_ns(uint64_t ticks)
{
    static mach_timebase_info_data_t tb = {0, 0};
    if (tb.denom == 0) {
        (void)mach_timebase_info(&tb);
    }
    if (tb.denom == 0) {
        return ticks;
    }
    return (ticks / tb.denom) * tb.numer + ((ticks % tb.denom) * tb.numer) / tb.denom;
}

static void
zizhan_service_sb_reassert(int sb_reassert_tok,
                           int hid_tilted_tok,
                           IOHIDServiceClientRef held,
                           ZizhanOrientFilter *orient_filter,
                           ZizhanUnfoldedSeedState *seed_st,
                           int *last_held,
                           int orientation_test)
{
    if (sb_reassert_tok == -1 || !held || !orient_filter || !seed_st || !last_held || orientation_test) {
        return;
    }
    uint64_t req_ori = 0ull;
    if (notify_get_state(sb_reassert_tok, &req_ori) != NOTIFY_STATUS_OK) {
        return;
    }
    if (req_ori < 1ull || req_ori > 4ull) {
        return;
    }
    (void)notify_set_state(sb_reassert_tok, 0ull);
    if (zizhan_touch_lid_closed() != 0) {
        return;
    }
    const int target = (int)req_ori;
    if (*last_held != 5) {
        (void)zizhan_dispatch_orient_event(held, mach_absolute_time(), 5);
        usleep(60000);
    }
    const Boolean sent = zizhan_dispatch_orient_event(held, mach_absolute_time(), target);
    zizhan_orient_filter_seed(orient_filter, target);
    *last_held = target;
    seed_st->hold_faceup_samples = 20u;
    if (hid_tilted_tok != -1) {
        (void)notify_set_state(hid_tilted_tok, (uint64_t)target);
    }
    say("Zizhan sensors HID: reasserted orientation 5->%d sent=%d\n", target, sent);
}

static void *
sensors_thread(void *unused)
{
    (void)unused;pthread_setname_np("Zizhan sensors HID");
    char args[2048]={0};size_t bytes=sizeof(args)-1;
    if (sysctlbyname("kern.zizhan_bootargs",args,&bytes,NULL,0) && ((bytes=sizeof(args)-1),sysctlbyname("kern.bootargs",args,&bytes,NULL,0))) return NULL;
    args[sizeof(args)-1]=0;
    /* Default ON with daily SLPI mode 4 (disabled via zizhan_slpi=0 / non-4 / pong_adsp=1 / zizhan_daily=0),
     * or enabled explicitly by zizhan_slpi=4 / zizhan_gnss=1|2. */
    if (!zizhan_hid_slpi_enabled(args)) {
        return NULL;
    }
    /*
     * Both services are made at once, the orientation device first, long before the first sample (the DSP lists its sensors
     * about a minute after the desktop). CoreMotion on the iPad7,12 identity does not compute the orientation from the
     * accelerometer: its orientation notifier waits for a HID device with usage pair {0x20, 0x8a} that reports it ("Service
     * for device with usage pair {32, 138} is not ready", sens-4), as the motion coprocessor does there. When the
     * accelerometer appeared first and late, after display off/on had left a configuration to send, the notifier sent it
     * through its still missing orientation device and backboardd and SpringBoard died in CoreMotion (sens-9).
     */
    const int want_gyro_mag=zizhan_hid_gyro_mag_enabled(args);
    const int want_compass_typed=zizhan_hid_compass_typed_enabled(args);
    const int gyro_invert=zizhan_hid_gyro_invert_enabled(args);
    const int orient_low_tilt=zizhan_hid_orient_low_tilt_enabled(args);
    const int orient_gyro_gate=zizhan_hid_orient_gyro_gate_enabled(args);
    const int want_unfolded_seed=zizhan_hid_unfolded_seed_enabled(args);
    IOHIDEventSystemClientRef client=NULL;IOHIDServiceClientRef accel=NULL,held=NULL,als=NULL,gyro=NULL,compass=NULL;
    const int types[]={HID_CLIENT_SIMPLE,HID_CLIENT_RATE_CONTROLLED};
    for (unsigned i=0;i<2 && !accel;i++) {
        client=IOHIDEventSystemClientCreateWithType(NULL,types[i],NULL);
        if (!client) { continue; }
        dispatch_queue_t q = dispatch_queue_create("zizhan.sensors.hid", NULL);
        if (!q) {
            CFRelease(client);
            continue;
        }
        IOHIDEventSystemClientScheduleWithDispatchQueue(client, q);
        dispatch_release(q);
        if (IOHIDEventCreateDeviceOrientationEventWithUsage && IOHIDEventCreateVendorDefinedEvent && !held) {
            held=make_service(client,"Zizhan device orientation",HID_PAGE_SENSOR,HID_USAGE_DEVICE_ORIENTATION,false);
        }
        if (IOHIDEventCreateAmbientLightSensorEvent && !als) {
            als=make_service(client,"Zizhan ambient light",HID_PAGE_APPLE_VENDOR,HID_USAGE_AMBIENT_LIGHT,false);
        }
        if (want_gyro_mag && IOHIDEventCreateGyroEvent && !gyro) {
            gyro=make_service(client,"Zizhan gyroscope",HID_PAGE_APPLE_VENDOR,ZIZHAN_HID_USAGE_GYRO,false);
        }
        if (want_gyro_mag && (IOHIDEventCreateCompassEvent || IOHIDEventCreateCompassEventWithType) && !compass) {
            compass=make_service(client,"Zizhan compass",HID_PAGE_APPLE_VENDOR,ZIZHAN_HID_USAGE_COMPASS,false);
        }
        accel=make_service(client,"Zizhan accelerometer",HID_PAGE_APPLE_VENDOR,HID_USAGE_ACCELEROMETER,false);
        if (!accel) {
            if (compass) {IOHIDVirtualServiceClientRemove(compass);CFRelease(compass);compass=NULL;}
            if (gyro) {IOHIDVirtualServiceClientRemove(gyro);CFRelease(gyro);gyro=NULL;}
            if (als) {IOHIDVirtualServiceClientRemove(als);CFRelease(als);als=NULL;}
            if (held) {IOHIDVirtualServiceClientRemove(held);CFRelease(held);held=NULL;}
            CFRelease(client);
        }
    }
    if (!accel) {say("Zizhan sensors HID: server did not open the accelerometer; SKIP\n");return NULL;}
    if (want_gyro_mag) {
        const int use_typed_compass = want_compass_typed && (IOHIDEventCreateCompassEventWithType != NULL);
        say("Zizhan sensors HID: accelerometer opened, orientation %s, ambient light %s, gyro %s, compass %s (%s, gyro_invert=%d, low_tilt=%d, gyro_gate=%d)\n",
            held?"opened":"unavailable",als?"opened":"unavailable",
            gyro?"opened":"unavailable",compass?"opened":"unavailable",
            use_typed_compass?"typed2,1":"legacy",gyro_invert,orient_low_tilt,orient_gyro_gate);
    } else {
        say("Zizhan sensors HID: accelerometer opened, orientation %s, ambient light %s (low_tilt=%d, gyro_gate=%d)\n",
            held?"opened":"unavailable",als?"opened":"unavailable",orient_low_tilt,orient_gyro_gate);
    }
    /* zizhan_orient_test=1: report the orientations 0..6 in turn, about 10 s each, whatever the accelerometer says */
    const int orientation_test=strstr(args,"zizhan_orient_test=1")!=NULL;
    ZizhanOrientFilter orient_filter = {0, 0, 0};
    ZizhanUnfoldedSeedState seed_st = {0, 0, 0, 0u};
    int last_held=-1;
    int sb_ready_tok=-1;
    int hid_tilted_tok=-1;
    int sb_reassert_tok=-1;
    if (!orientation_test) {
        (void)notify_register_check(ZIZHAN_HID_LAST_TILTED_NOTIFY, &hid_tilted_tok);
        (void)notify_register_check(ZIZHAN_SB_REASSERT_ORIENT_NOTIFY, &sb_reassert_tok);
        if (sb_reassert_tok != -1) {
            (void)notify_set_state(sb_reassert_tok, 0ull);
        }
    }
    if (want_unfolded_seed && !orientation_test) {
        (void)notify_register_check(ZIZHAN_SB_ORIENT_READY_NOTIFY, &sb_ready_tok);
    }
    /* Phase 101A/101C: Seed unfolded upright orientation (usage 104 -> wori=4) immediately after the
     * virtual orientation service opens and BEFORE blocking on /dev/zizhan-sensors (18-50s SLPI
     * SUID enumeration window). Never seeds while folded (lid_closed != 0). */
    const int init_lid_closed = zizhan_touch_lid_closed();
    const int init_seed_ori = orientation_test ? 0 : zizhan_hid_initial_seed_orient(want_unfolded_seed, init_lid_closed);
    if (held && init_seed_ori > 0) {
        const Boolean sent = zizhan_dispatch_orient_event(held, mach_absolute_time(), init_seed_ori);
        zizhan_orient_filter_seed(&orient_filter, init_seed_ori);
        last_held = init_seed_ori;
        if (hid_tilted_tok != -1) {
            (void)notify_set_state(hid_tilted_tok, (uint64_t)init_seed_ori);
        }
        say("Zizhan sensors HID: unfolded seed orientation -> %d sent=%d (lid=%d)\n", init_seed_ori, sent, init_lid_closed);
    }
    int device=-1;
    for (unsigned i=0;i<2400 && device<0;i++) {
        device=open("/dev/zizhan-sensors",O_RDONLY);
        if (device<0) {
            zizhan_service_sb_reassert(sb_reassert_tok, hid_tilted_tok, held,
                &orient_filter, &seed_st, &last_held, orientation_test);
            int sb_ready_hit = 0;
            if (sb_ready_tok != -1) {
                int chk = 0;
                if (notify_check(sb_ready_tok, &chk) == NOTIFY_STATUS_OK && chk != 0) {
                    sb_ready_hit = 1;
                }
            }
            const int fallback_hit = (i == 40u && !seed_st.fallback_done && seed_st.handshakes_done == 0);
            if ((sb_ready_hit || fallback_hit) && held &&
                zizhan_hid_seed_should_fire(&seed_st, want_unfolded_seed, zizhan_touch_lid_closed(), orientation_test)) {
                if (last_held != 5) {
                    (void)zizhan_dispatch_orient_event(held, mach_absolute_time(), 5);
                    usleep(60000);
                }
                const Boolean sent = zizhan_dispatch_orient_event(held, mach_absolute_time(), 4);
                zizhan_orient_filter_seed(&orient_filter, 4);
                last_held = 4;
                if (hid_tilted_tok != -1) {
                    (void)notify_set_state(hid_tilted_tok, 4ull);
                }
                seed_st.handshakes_done++;
                if (fallback_hit) {
                    seed_st.fallback_done = 1;
                }
                seed_st.hold_faceup_samples = 6u;
                say("Zizhan sensors HID: unfolded handshake 5->4 sent=%d (trigger=%s n=%d)\n",
                    sent, sb_ready_hit ? "sb_ready" : "wait_fallback", seed_st.handshakes_done);
            }
            usleep(250000);
        }
    }
    if (device<0) {
        if (sb_ready_tok != -1) { (void)notify_cancel(sb_ready_tok); }
        if (hid_tilted_tok != -1) { (void)notify_cancel(hid_tilted_tok); }
        if (sb_reassert_tok != -1) { (void)notify_cancel(sb_reassert_tok); }
        say("Zizhan sensors HID: no /dev/zizhan-sensors after 10 minutes (%s); the services stay silent\n",strerror(errno));
        return NULL;
    }
    say("Zizhan sensors HID: samples from /dev/zizhan-sensors\n");
    if (strstr(args,"zizhan_accel_test=")) {
        orientation_probe();
    }
    int gnss_tok_sv=-1,gnss_tok_ll=-1,gnss_tok_aa=-1,gnss_tok_vl=-1;
    uint16_t gnss_seq=0;
    int32_t gnss_hacc_cm=0,gnss_alt_dm=0,gnss_spd_cms=0,gnss_hdg_ddeg=-1;
    uint8_t gnss_used=0;
    unsigned gnss_logs=0;
    (void)notify_register_check(ZIZHAN_GNSS_NOTIFY_SV,&gnss_tok_sv);
    (void)notify_register_check(ZIZHAN_GNSS_NOTIFY_LATLON,&gnss_tok_ll);
    (void)notify_register_check(ZIZHAN_GNSS_NOTIFY_ACCALT,&gnss_tok_aa);
    (void)notify_register_check(ZIZHAN_GNSS_NOTIFY_VEL,&gnss_tok_vl);
    double last_gyro_l1_dps = 0.0;
    uint64_t last_gyro_ns = 0ull;
    struct pong_touch sample;unsigned count=0,als_count=0,aux_count=0,refused=0;ssize_t length;
    for (;;) {
        zizhan_service_sb_reassert(sb_reassert_tok, hid_tilted_tok, held,
            &orient_filter, &seed_st, &last_held, orientation_test);
        struct pollfd pfd;
        pfd.fd = device;
        pfd.events = POLLIN;
        pfd.revents = 0;
        int pr = poll(&pfd, 1, 250);
        if (pr == 0) {
            continue;
        }
        if (pr < 0) {
            if (errno == EINTR) {
                continue;
            }
            break;
        }
        length = read(device, &sample, sizeof(sample));
        if (length < 0) {
            if (errno == EINTR) {
                continue;
            }
            break;
        }
        if (length == 0) {
            break;
        }
        if (length!=(ssize_t)sizeof(sample)) continue;
        if (sample.type==ZIZHAN_SENSOR_GNSS_POS) {
            gnss_hacc_cm=(int32_t)sample.y;
            if (gnss_tok_ll!=-1) (void)notify_set_state(gnss_tok_ll,zizhan_gnss_pack_latlon((int32_t)sample.finger,(int32_t)sample.x));
            if (gnss_tok_aa!=-1) (void)notify_set_state(gnss_tok_aa,zizhan_gnss_pack_accalt(gnss_hacc_cm,gnss_alt_dm));
            continue;
        }
        if (sample.type==ZIZHAN_SENSOR_GNSS_ALT) {
            gnss_alt_dm=(int32_t)sample.finger;
            gnss_spd_cms=(int32_t)sample.x;
            gnss_hdg_ddeg=(int32_t)sample.y;
            if (gnss_tok_aa!=-1) (void)notify_set_state(gnss_tok_aa,zizhan_gnss_pack_accalt(gnss_hacc_cm,gnss_alt_dm));
            if (gnss_tok_vl!=-1) (void)notify_set_state(gnss_tok_vl,zizhan_gnss_pack_vel(gnss_spd_cms,gnss_hdg_ddeg,gnss_used));
            continue;
        }
        if (sample.type==ZIZHAN_SENSOR_GNSS_SV) {
            uint32_t a=sample.finger,b=sample.x;
            uint8_t eng=(uint8_t)(a&0xffu),fix=(uint8_t)((a>>8)&0xffu),vis=(uint8_t)((a>>16)&0xffu),trk=(uint8_t)((a>>24)&0xffu);
            uint16_t cn0=(uint16_t)(b&0xffffu);
            gnss_used=(uint8_t)((b>>16)&0xffu);
            ++gnss_seq;
            if (gnss_tok_vl!=-1) (void)notify_set_state(gnss_tok_vl,zizhan_gnss_pack_vel(gnss_spd_cms,gnss_hdg_ddeg,gnss_used));
            if (gnss_tok_sv!=-1) (void)notify_set_state(gnss_tok_sv,zizhan_gnss_pack_sv(eng,fix,vis,trk,cn0,gnss_seq));
            if (fix>=1u) (void)notify_post(ZIZHAN_GNSS_NOTIFY_UPDATED);
            if (gnss_logs<12 || (gnss_logs%20u)==0u) {
                say("Zizhan sensors HID: gnss seq=%u eng=%u fix=%u vis=%u trk=%u used=%u cn0=%.1f\n",
                    gnss_seq,eng,fix,vis,trk,gnss_used,cn0/10.0);
            }
            ++gnss_logs;
            continue;
        }
        if (sample.type==ZIZHAN_SENSOR_LIGHT) {
            if (als && IOHIDEventCreateAmbientLightSensorEvent) {
                int32_t ml=(int32_t)sample.finger;
                uint32_t lux = (ml > 0) ? (((uint32_t)ml + 500u) / 1000u) : 0u;
                IOHIDEventRef lev=IOHIDEventCreateAmbientLightSensorEvent(NULL,sample.time,lux,0);
                if (lev) {
                    IOHIDEventSetIntegerValue(lev,FIELD_IS_BUILT_IN,1);
                    (void)IOHIDVirtualServiceClientDispatchEvent(als,lev);
                    CFRelease(lev);
                }
            }
            if (als_count++<8) say("Zizhan sensors HID: als #%u %.3f lux\n",als_count,(int32_t)sample.finger/1000.0);
            continue;
        }
        if (sample.type==ZIZHAN_SENSOR_GYRO) {
            const double gx=zizhan_gyro_mrad_to_dps_signed((int32_t)sample.finger,gyro_invert);
            const double gy=zizhan_gyro_mrad_to_dps_signed((int32_t)sample.x,gyro_invert);
            const double gz=zizhan_gyro_mrad_to_dps_signed((int32_t)sample.y,gyro_invert);
            last_gyro_l1_dps = fabs(gx) + fabs(gy) + fabs(gz);
            last_gyro_ns = zizhan_mach_ticks_to_ns(sample.time ? sample.time : mach_absolute_time());
            if (gyro && IOHIDEventCreateGyroEvent) {
                IOHIDEventRef gev=IOHIDEventCreateGyroEvent(NULL,sample.time,gx,gy,gz,0);
                if (gev) {
                    IOHIDEventSetIntegerValue(gev,FIELD_IS_BUILT_IN,1);
                    (void)IOHIDVirtualServiceClientDispatchEvent(gyro,gev);
                    CFRelease(gev);
                }
                if (aux_count++<16) {
                    say("Zizhan sensors HID: gyro %.2f %.2f %.2f dps\n",gx,gy,gz);
                }
                continue;
            }
        }
        if (sample.type==ZIZHAN_SENSOR_MAG && compass && (IOHIDEventCreateCompassEvent || IOHIDEventCreateCompassEventWithType)) {
            double mx=0.0,my=0.0,mz=0.0;
            zizhan_gyro_mag_convert_vec3_signed((int32_t)sample.finger,(int32_t)sample.x,(int32_t)sample.y,0,gyro_invert,&mx,&my,&mz);
            IOHIDEventRef mev=NULL;
            if (want_compass_typed && IOHIDEventCreateCompassEventWithType) {
                mev=IOHIDEventCreateCompassEventWithType(NULL,sample.time,mx,my,mz,
                    ZIZHAN_HID_COMPASS_TYPE_CALIBRATED,ZIZHAN_HID_COMPASS_SUBTYPE_DEFAULT,0);
            }
            if (!mev && IOHIDEventCreateCompassEvent) {
                mev=IOHIDEventCreateCompassEvent(NULL,sample.time,mx,my,mz,0);
            }
            if (mev) {
                IOHIDEventSetIntegerValue(mev,FIELD_IS_BUILT_IN,1);
                (void)IOHIDVirtualServiceClientDispatchEvent(compass,mev);
                CFRelease(mev);
            }
            if (aux_count++<16) {
                say("Zizhan sensors HID: compass %.2f %.2f %.2f uT\n",mx,my,mz);
            }
            continue;
        }
        if (sample.type>=ZIZHAN_SENSOR_GYRO && sample.type<=ZIZHAN_SENSOR_PROXIMITY) {
            if (aux_count++<16) {
                say("Zizhan sensors HID: aux type=%u a=%d b=%d c=%d\n",
                    sample.type,(int32_t)sample.finger,(int32_t)sample.x,(int32_t)sample.y);
            }
            continue;
        }
        if (sample.type!=ZIZHAN_SENSOR_ACCEL) continue;
        const double g=9806.65;
        const double x=-(int32_t)sample.finger/g,y=-(int32_t)sample.x/g,z=-(int32_t)sample.y/g;
        IOHIDEventRef event=IOHIDEventCreateAccelerometerEvent(NULL,sample.time,x,y,z,0);
        if (!event) continue;
        IOHIDEventSetIntegerValue(event,FIELD_IS_BUILT_IN,1);
        if (!IOHIDVirtualServiceClientDispatchEvent(accel,event)) refused++;
        CFRelease(event);
        const uint64_t accel_ns = zizhan_mach_ticks_to_ns(sample.time ? sample.time : mach_absolute_time());
        const int swinging = zizhan_orient_gyro_is_swinging(orient_gyro_gate, last_gyro_l1_dps, accel_ns, last_gyro_ns);
        const int now_held=orientation_test?(int)(count/500%7):zizhan_orient_filter_step_gated(&orient_filter,x,y,z,orient_low_tilt,swinging);
        if (!orientation_test) {
            /* Only mark real tilt when filter actually changes to a tilted orientation (not the initial seed). */
            if (now_held != last_held && now_held >= 1 && now_held <= 4) {
                zizhan_hid_seed_observe_tilt(&seed_st, now_held);
            }
            /* Phase 101C: Poll SpringBoard readiness handshake (and ~10s fallback if flat) while no real tilt seen. */
            int sb_ready_hit = 0;
            if (sb_ready_tok != -1 && !seed_st.seen_real_tilt && seed_st.handshakes_done < 3 && (count % 8u) == 0u) {
                int chk = 0;
                if (notify_check(sb_ready_tok, &chk) == NOTIFY_STATUS_OK && chk != 0) {
                    sb_ready_hit = 1;
                }
            }
            const int fallback_hit = (!seed_st.seen_real_tilt && !seed_st.fallback_done && seed_st.handshakes_done == 0 && count == 400u);
            if ((sb_ready_hit || fallback_hit) && held &&
                zizhan_hid_seed_should_fire(&seed_st, want_unfolded_seed, zizhan_touch_lid_closed(), orientation_test)) {
                if (last_held != 5) {
                    (void)zizhan_dispatch_orient_event(held, sample.time, 5);
                    usleep(60000);
                }
                const Boolean sent = zizhan_dispatch_orient_event(held, mach_absolute_time(), 4);
                zizhan_orient_filter_seed(&orient_filter, 4);
                last_held = 4;
                if (hid_tilted_tok != -1) {
                    (void)notify_set_state(hid_tilted_tok, 4ull);
                }
                seed_st.handshakes_done++;
                if (fallback_hit) {
                    seed_st.fallback_done = 1;
                }
                seed_st.hold_faceup_samples = 6u;
                say("Zizhan sensors HID: unfolded handshake 5->4 sent=%d (trigger=%s n=%d)\n",
                    sent, sb_ready_hit ? "sb_ready" : "sample_fallback", seed_st.handshakes_done);
            }
        }
        if (held && now_held!=last_held && (now_held || orientation_test)) {
            if (!orientation_test && zizhan_hid_seed_should_defer_flat(&seed_st, now_held)) {
                /* Hold target orientation briefly right after 5->target seed/reassert while flat on desk; real tilts bypass this. */
                if (last_held >= 1 && last_held <= 4) {
                    zizhan_orient_filter_seed(&orient_filter, last_held);
                }
            } else {
                /* CoreMotion's CLOrientationNotifier::onIohidEvent takes field 0xa0004 of an orientation event and accepts
                 * 100..106: 100 + the orientation (0 unknown, 1 portrait ... 6 face down); anything else is "invalid" */
                const Boolean sent = zizhan_dispatch_orient_event(held, sample.time, now_held);
                say("Zizhan sensors HID: orientation %d -> %d sent=%d\n",last_held,now_held,sent);
                last_held=now_held;
                if (hid_tilted_tok != -1 && now_held >= 1 && now_held <= 4) {
                    (void)notify_set_state(hid_tilted_tok, (uint64_t)now_held);
                }
            }
        }
        if (count<4 || count%500==0) {
            say("Zizhan sensors HID: accel #%u %.3f %.3f %.3f g (refused %u)\n",count,x,y,z,refused);
        }
        count++;
    }
    if (sb_ready_tok != -1) {
        (void)notify_cancel(sb_ready_tok);
    }
    if (hid_tilted_tok != -1) {
        (void)notify_cancel(hid_tilted_tok);
    }
    if (sb_reassert_tok != -1) {
        (void)notify_cancel(sb_reassert_tok);
    }
    if (compass) {IOHIDVirtualServiceClientRemove(compass);CFRelease(compass);}
    if (gyro) {IOHIDVirtualServiceClientRemove(gyro);CFRelease(gyro);}
    if (als) {IOHIDVirtualServiceClientRemove(als);CFRelease(als);}
    if (held) {IOHIDVirtualServiceClientRemove(held);CFRelease(held);}
    close(device);IOHIDVirtualServiceClientRemove(accel);CFRelease(accel);CFRelease(client);
    return NULL;
}

#include "zizhan-keyboard-test18.h"

void
pong_touch_start(void)
{
#define RESOLVE(name) do { name=(__typeof__(name))dlsym(RTLD_DEFAULT,#name); if (!name) {say("Pong touch HID: unavailable " #name "; SKIP\n");return;} } while (0)
    RESOLVE(IOHIDEventSystemClientCreateWithType);
    RESOLVE(IOHIDEventSystemClientScheduleWithDispatchQueue);
    RESOLVE(IOHIDVirtualServiceClientCreateWithCallbacks);
    RESOLVE(IOHIDVirtualServiceClientRemove);
    RESOLVE(IOHIDVirtualServiceClientDispatchEvent);
    RESOLVE(IOHIDEventCreateDigitizerEvent);
    RESOLVE(IOHIDEventCreateDigitizerFingerEvent);
    /* Physical touches remain available if this optional wake API is absent. */
    IOHIDEventCreateKeyboardEvent=(__typeof__(IOHIDEventCreateKeyboardEvent))dlsym(RTLD_DEFAULT,"IOHIDEventCreateKeyboardEvent");
    RESOLVE(IOHIDEventAppendEvent);
    RESOLVE(IOHIDEventSetIntegerValue);
#undef RESOLVE
    pthread_t thread;
    if (!pthread_create(&thread,NULL,input_thread,NULL)) pthread_detach(thread);
    if (IOHIDEventCreateKeyboardEvent && !pthread_create(&thread,NULL,buttons_thread,NULL)) pthread_detach(thread);
    IOHIDEventCreateAccelerometerEvent=(__typeof__(IOHIDEventCreateAccelerometerEvent))dlsym(RTLD_DEFAULT,"IOHIDEventCreateAccelerometerEvent");
    IOHIDEventCreateGyroEvent=(__typeof__(IOHIDEventCreateGyroEvent))dlsym(RTLD_DEFAULT,"IOHIDEventCreateGyroEvent");
    IOHIDEventCreateCompassEvent=(__typeof__(IOHIDEventCreateCompassEvent))dlsym(RTLD_DEFAULT,"IOHIDEventCreateCompassEvent");
    IOHIDEventCreateCompassEventWithType=(__typeof__(IOHIDEventCreateCompassEventWithType))
        dlsym(RTLD_DEFAULT,"IOHIDEventCreateCompassEventWithType");
    IOHIDEventCreateAmbientLightSensorEvent=(__typeof__(IOHIDEventCreateAmbientLightSensorEvent))
        dlsym(RTLD_DEFAULT,"IOHIDEventCreateAmbientLightSensorEvent");
    IOHIDEventCreateDeviceOrientationEventWithUsage=(__typeof__(IOHIDEventCreateDeviceOrientationEventWithUsage))
        dlsym(RTLD_DEFAULT,"IOHIDEventCreateDeviceOrientationEventWithUsage");
    IOHIDEventCreateVendorDefinedEvent=(__typeof__(IOHIDEventCreateVendorDefinedEvent))dlsym(RTLD_DEFAULT,"IOHIDEventCreateVendorDefinedEvent");
    if (IOHIDEventCreateAccelerometerEvent && !pthread_create(&thread,NULL,sensors_thread,NULL)) pthread_detach(thread);
    char testargs[1024]={0},testurl[160]={0};size_t testbytes=sizeof testargs;
    if(IOHIDEventCreateKeyboardEvent && !sysctlbyname("kern.bootargs",testargs,&testbytes,NULL,0)) {
        testargs[sizeof testargs-1]=0;
        if(app_type_option(testargs,"zizhan_type_url=",testurl,sizeof testurl) &&
            !pthread_create(&thread,NULL,app_keyboard_thread,NULL))pthread_detach(thread);
    }
}
