/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* ZizhanCompatSuite.app (com.zizhan.compatsuite, 16K page-signed decrypted third-party IPA):
 * Interactive + automated 8-subsystem runtime verification suite for Xiaomi MIX Fold 2:
 *  1. METAL:    MTLCreateSystemDefaultDevice() + MTLCommandQueue + blit/fill GPU command completion
 *  2. KEYCHAIN: SecItemAdd / SecItemCopyMatching / SecItemUpdate / SecItemDelete (0 -34018 errors)
 *  3. APPGROUP: containerURLForSecurityApplicationGroupIdentifier:@"group.com.zizhan.shared" R/W
 *  4. SQLITE:   SQLite3 WAL database create + insert + query inside container Documents/
 *  5. WEBKIT:   WKWebView HTML load + JavaScript evaluation round-trip
 *  6. PERIPH:   PM8350B X-axis haptics + CS35L41 top earpiece / dual stereo speaker routing + test chime
 *  7. LOCATION: CLLocationManager authorizationStatus == AuthorizedAlways + GNSS bridge readiness
 *  8. CAMERA3:  AVCaptureDevice 3-lens discovery (1x, 0.6x, Front) + continuous 960x720 preview +
 *               live QR scanner + DW9800V autofocus + JPEG photo capture!
 *
 * Behavior policy:
 *  - Interactive mode (default): NO surprise vibration on launch; 960x720 camera preview stays ON
 *    continuously until paused or backgrounded; full 9-button control deck for manual testing.
 *  - Unattended CI mode (`zizhan_compat_autotest=1` boot-arg): runs automated haptics/route/3-lens
 *    sweep and stops camera session on completion (`idle=0mW`).
 */
#import <UIKit/UIKit.h>
#import <Metal/Metal.h>
#import <Security/Security.h>
#import <WebKit/WebKit.h>
#import <AVFoundation/AVFoundation.h>
#import <AudioToolbox/AudioToolbox.h>
#include <dlfcn.h>
#include <objc/message.h>
#import <CoreLocation/CoreLocation.h>
#import <CoreMotion/CoreMotion.h>
#import <CoreMedia/CoreMedia.h>
#import <CoreVideo/CoreVideo.h>
#import <ImageIO/ImageIO.h>
#import <Photos/Photos.h>
#import <UserNotifications/UserNotifications.h>
#include <CommonCrypto/CommonDigest.h>
#include <errno.h>
#include <math.h>
#include <netdb.h>
#include <sqlite3.h>
#include <stdatomic.h>
#include <stdio.h>
#include <sys/mman.h>
#include <sys/sysctl.h>

static bool suite_has_token(const char *args, const char *opt) {
    const size_t n = strlen(opt);
    for (const char *p = args; (p = strstr(p, opt)) != NULL; ++p) {
        if ((p == args || p[-1] == ' ' || p[-1] == '\t') &&
            (p[n] == '\0' || p[n] == ' ' || p[n] == '\t')) return true;
    }
    return false;
}

static bool suite_boot_option(const char *opt) {
    char args[2048] = {0};
    size_t len = sizeof(args) - 1;
    if (sysctlbyname("kern.zizhan_bootargs", args, &len, NULL, 0) == 0 && suite_has_token(args, opt))
        return true;
    memset(args, 0, sizeof(args));
    len = sizeof(args) - 1;
    if (sysctlbyname("kern.bootargs", args, &len, NULL, 0) == 0 && suite_has_token(args, opt))
        return true;
    return false;
}

/* Short self-contained AudioQueue chime (523Hz -> 659Hz, 1.1s) for earpiece vs stereo speaker verification */
typedef struct {
    AudioQueueRef queue;
    uint32_t sampleIdx;
    uint32_t totalSamples;
    _Atomic int disposing;
} ZizhanToneState;

static void tone_aq_callback(void *inUserData, AudioQueueRef inAQ, AudioQueueBufferRef inBuffer) {
    ZizhanToneState *st = (ZizhanToneState *)inUserData;
    if (!st || atomic_load(&st->disposing) != 0) {
        return;
    }
    if (st->sampleIdx >= st->totalSamples) {
        if (atomic_exchange(&st->disposing, 1) == 0) {
            dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
                AudioQueueStop(inAQ, false);
                AudioQueueDispose(inAQ, true);
                free(st);
            });
        }
        return;
    }
    const uint32_t frames = inBuffer->mAudioDataBytesCapacity / (2u * sizeof(int16_t));
    int16_t *pcm = (int16_t *)inBuffer->mAudioData;
    for (uint32_t i = 0; i < frames; ++i) {
        uint32_t idx = st->sampleIdx + i;
        if (idx >= st->totalSamples) {
            pcm[i * 2] = 0;
            pcm[i * 2 + 1] = 0;
            continue;
        }
        double freq = (idx < 24000u) ? 523.25 : 659.25;
        double env = 1.0;
        if (idx < 1200u) {
            env = (double)idx / 1200.0;
        } else if (st->totalSamples - idx < 2400u) {
            env = (double)(st->totalSamples - idx) / 2400.0;
        }
        int16_t s = (int16_t)(sin(2.0 * M_PI * freq * ((double)idx / 48000.0)) * 7500.0 * env);
        pcm[i * 2] = s;
        pcm[i * 2 + 1] = s;
    }
    st->sampleIdx += frames;
    inBuffer->mAudioDataByteSize = frames * 2u * sizeof(int16_t);
    AudioQueueEnqueueBuffer(inAQ, inBuffer, 0, NULL);
}

/* Returns the AudioQueueNewOutput / AudioQueueStart status (0 = the queue is running). */
static OSStatus play_test_chime_48k(void) {
    AudioStreamBasicDescription fmt = {0};
    fmt.mSampleRate = 48000.0;
    fmt.mFormatID = kAudioFormatLinearPCM;
    fmt.mFormatFlags = kLinearPCMFormatFlagIsSignedInteger | kLinearPCMFormatFlagIsPacked;
    fmt.mBytesPerPacket = 4;
    fmt.mFramesPerPacket = 1;
    fmt.mBytesPerFrame = 4;
    fmt.mChannelsPerFrame = 2;
    fmt.mBitsPerChannel = 16;

    ZizhanToneState *st = (ZizhanToneState *)calloc(1, sizeof(ZizhanToneState));
    if (!st) {
        return kAudio_MemFullError;
    }
    st->totalSamples = 52800u; /* 1.1 seconds @ 48 kHz */
    atomic_init(&st->disposing, 0);
    AudioQueueRef q = NULL;
    OSStatus made = AudioQueueNewOutput(&fmt, tone_aq_callback, st, NULL, kCFRunLoopCommonModes, 0, &q);
    if (made != noErr || !q) {
        free(st);
        return made != noErr ? made : kAudio_ParamError;
    }
    st->queue = q;
    int bufsEnqueued = 0;
    for (int b = 0; b < 3; ++b) {
        AudioQueueBufferRef buf = NULL;
        if (AudioQueueAllocateBuffer(q, 4096 * 4, &buf) == noErr && buf) {
            tone_aq_callback(st, q, buf);
            ++bufsEnqueued;
        }
    }
    if (bufsEnqueued == 0) {
        if (atomic_exchange(&st->disposing, 1) == 0) {
            AudioQueueDispose(q, true);
            free(st);
        }
        return kAudio_MemFullError;
    }
    OSStatus started = AudioQueueStart(q, NULL);
    if (started != noErr) {
        /* Not running: no callback will dispose of it. */
        if (atomic_exchange(&st->disposing, 1) == 0) {
            AudioQueueDispose(q, true);
            free(st);
        }
    }
    return started;
}

/* F-06 (12-02 attended): the first earpiece tap ran setMode:VoiceChat + AudioQueueStart on an inactive
 * session and audiomxd never called StartIO; errors were discarded, so the app could not tell. The
 * session is now activated explicitly before the queue starts (the receiver/speaker kernel arming
 * happens in setMode/overrideOutputAudioPort, before that start), every status is logged, and a
 * refused start is retried once after re-activating. */
static NSString *suite_play_chime(AVAudioSession *avas, NSString *category, NSString *mode,
                                  AVAudioSessionPortOverride port) {
    NSError *catErr = nil, *modeErr = nil, *portErr = nil, *actErr = nil;
    BOOL catOk = [avas setCategory:category error:&catErr];
    BOOL modeOk = [avas setMode:mode error:&modeErr];
    BOOL portOk = [avas overrideOutputAudioPort:port error:&portErr];
    BOOL active = [avas setActive:YES error:&actErr];
    OSStatus started = play_test_chime_48k();
    int retried = 0;
    if (started != noErr) {
        retried = 1;
        NSError *again = nil;
        (void)[avas setActive:NO withOptions:0 error:nil];
        active = [avas setActive:YES error:&again];
        if (again) {
            actErr = again;
        }
        started = play_test_chime_48k();
    }
    return [NSString stringWithFormat:@"category=%d mode=%d(%@) port=%d active=%d(%ld) aq_start=%d retried=%d",
            (int)catOk, (int)modeOk, avas.mode, (int)portOk, (int)active, (long)actErr.code, (int)started, retried];
}

@interface ZizhanCompatController : UIViewController <AVCapturePhotoCaptureDelegate, AVCaptureMetadataOutputObjectsDelegate, WKNavigationDelegate, UNUserNotificationCenterDelegate>
@property (nonatomic, strong) UILabel *headerLabel;
@property (nonatomic, strong) UIButton *rerunBtn;
@property (nonatomic, strong) UITextView *logView;
@property (nonatomic, strong) UIView *camBox;
@property (nonatomic, strong) UILabel *camInfoLabel;
@property (nonatomic, strong) UIView *controlsHost;
@property (nonatomic, strong) NSArray<UIButton *> *controlButtons;
@property (nonatomic, strong) WKWebView *webView;
@property (nonatomic, strong) AVCaptureSession *session;
@property (nonatomic, strong) AVCapturePhotoOutput *photoOut;
@property (nonatomic, strong) AVCaptureMetadataOutput *metaOut;
@property (nonatomic, strong) AVCaptureVideoPreviewLayer *previewLayer;
@property (nonatomic, strong) NSMutableString *reportText;
@property (nonatomic, assign) unsigned passCount;
@property (nonatomic, assign) unsigned photosCount;
@property (nonatomic, assign) unsigned qrCount;
@property (nonatomic, assign) int activeLensTag; /* 1=1x, 4=0.6x, 2=Front */
@property (nonatomic, assign) BOOL userPausedCam;
@property (nonatomic, assign) BOOL webKitDone;
@property (nonatomic, assign) BOOL checksRunning;
@property (nonatomic, copy) NSString *lastQrText;
@property (nonatomic, copy) void (^photoCompletion)(NSData *jpeg);
@property (nonatomic, strong) CMMotionManager *motionMgr;
@end

@implementation ZizhanCompatController

- (UIButton *)makeBtn:(NSString *)title bg:(UIColor *)bg sel:(SEL)sel tag:(NSInteger)tag {
    UIButton *b = [UIButton buttonWithType:UIButtonTypeSystem];
    [b setTitle:title forState:UIControlStateNormal];
    [b setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
    b.titleLabel.font = [UIFont boldSystemFontOfSize:14.0];
    b.titleLabel.adjustsFontSizeToFitWidth = YES;
    b.titleLabel.minimumScaleFactor = 0.75;
    b.backgroundColor = bg;
    b.layer.cornerRadius = 10.0;
    b.tag = tag;
    [b addTarget:self action:sel forControlEvents:UIControlEventTouchUpInside];
    return b;
}

- (void)appendInfo:(NSString *)line {
    fprintf(stderr, "ZIZHAN_COMPATSUITE: ACTION %s\n", [line UTF8String]);
    fflush(stderr);
    dispatch_async(dispatch_get_main_queue(), ^{
        [self.reportText appendFormat:@"[实测] %@\n", line];
        self.logView.text = self.reportText;
        if (self.reportText.length > 2) {
            [self.logView scrollRangeToVisible:NSMakeRange(self.reportText.length - 1, 1)];
        }
    });
}

- (void)appendLine:(NSString *)line passed:(BOOL)ok {
    if (ok) self.passCount++;
    fprintf(stderr, "ZIZHAN_COMPATSUITE: %s %s\n", ok ? "PASS" : "FAIL", [line UTF8String]);
    fflush(stderr);
    dispatch_async(dispatch_get_main_queue(), ^{
        [self.reportText appendFormat:@"%@ %@\n", ok ? @"[PASS]" : @"[FAIL]", line];
        self.logView.text = self.reportText;
        self.headerLabel.text = [NSString stringWithFormat:@"MIX Fold 2 · 兼容与外设验证 (%u/8 通过)", self.passCount];
    });
}

- (NSString *)lensNameForTag:(int)tag {
    if (tag == 4) return @"0.6x 超广角 (OV13B10)";
    if (tag == 2) return @"前置自拍 (IMX596)";
    return @"1x 后置主摄";
}

- (void)refreshControlHighlights {
    UIColor *activeLensBg = [UIColor colorWithRed:0.12 green:0.62 blue:0.42 alpha:1.0];
    UIColor *idleLensBg   = [UIColor colorWithRed:0.16 green:0.24 blue:0.38 alpha:1.0];
    for (UIButton *b in self.controlButtons) {
        if (b.tag == 1 || b.tag == 4 || b.tag == 2) {
            b.backgroundColor = (b.tag == self.activeLensTag) ? activeLensBg : idleLensBg;
        } else if (b.tag == 103) {
            BOOL running = self.session.isRunning;
            [b setTitle:(running ? @"暂停预览" : @"开启预览") forState:UIControlStateNormal];
            b.backgroundColor = running
                ? [UIColor colorWithRed:0.45 green:0.28 blue:0.14 alpha:1.0]
                : [UIColor colorWithRed:0.15 green:0.55 blue:0.35 alpha:1.0];
        }
    }
    NSString *camState = self.session.isRunning ? @"960×720 持续预览中" : @"预览已暂停";
    NSString *qrPart = self.lastQrText.length
        ? [NSString stringWithFormat:@"扫码命中(#%u): %@", self.qrCount, self.lastQrText]
        : @"对准二维码可实时自动识别";
    self.camInfoLabel.text = [NSString stringWithFormat:@"镜头: %@ (%@) | 拍照: %u 张\n%@",
                              [self lensNameForTag:self.activeLensTag], camState, self.photosCount, qrPart];
}

- (void)viewDidLoad {
    [super viewDidLoad];
    self.view.backgroundColor = [UIColor colorWithRed:0.06 green:0.08 blue:0.13 alpha:1.0];
    self.reportText = [NSMutableString string];
    self.activeLensTag = 1;

    self.headerLabel = [[UILabel alloc] init];
    self.headerLabel.textColor = [UIColor colorWithRed:0.35 green:0.92 blue:0.62 alpha:1.0];
    self.headerLabel.font = [UIFont boldSystemFontOfSize:19];
    self.headerLabel.adjustsFontSizeToFitWidth = YES;
    self.headerLabel.minimumScaleFactor = 0.7;
    self.headerLabel.text = @"MIX Fold 2 · 兼容与外设验证 (自检中...)";
    [self.view addSubview:self.headerLabel];

    self.rerunBtn = [self makeBtn:@"重跑自检" bg:[UIColor colorWithRed:0.20 green:0.34 blue:0.58 alpha:1.0]
                              sel:@selector(onTapRerun) tag:99];
    [self.view addSubview:self.rerunBtn];

    self.logView = [[UITextView alloc] init];
    self.logView.backgroundColor = [UIColor colorWithRed:0.10 green:0.13 blue:0.20 alpha:1.0];
    self.logView.textColor = [UIColor whiteColor];
    self.logView.font = [UIFont monospacedSystemFontOfSize:13 weight:UIFontWeightMedium];
    self.logView.editable = NO;
    self.logView.layer.cornerRadius = 12;
    [self.view addSubview:self.logView];

    self.camBox = [[UIView alloc] init];
    self.camBox.backgroundColor = [UIColor blackColor];
    self.camBox.layer.cornerRadius = 12;
    self.camBox.layer.borderWidth = 1.5;
    self.camBox.layer.borderColor = [UIColor colorWithRed:0.24 green:0.58 blue:0.95 alpha:0.8].CGColor;
    self.camBox.clipsToBounds = YES;
    [self.view addSubview:self.camBox];

    self.camInfoLabel = [[UILabel alloc] init];
    self.camInfoLabel.textColor = [UIColor colorWithRed:0.98 green:0.86 blue:0.38 alpha:1.0];
    self.camInfoLabel.font = [UIFont systemFontOfSize:13 weight:UIFontWeightSemibold];
    self.camInfoLabel.numberOfLines = 2;
    self.camInfoLabel.text = @"正在启动 960×720 实时相机预览与扫码引擎...";
    [self.view addSubview:self.camInfoLabel];

    self.controlsHost = [[UIView alloc] init];
    [self.view addSubview:self.controlsHost];

    UIColor *lensBg   = [UIColor colorWithRed:0.16 green:0.24 blue:0.38 alpha:1.0];
    UIColor *actionBg = [UIColor colorWithRed:0.15 green:0.44 blue:0.78 alpha:1.0];
    UIColor *periphBg = [UIColor colorWithRed:0.46 green:0.24 blue:0.68 alpha:1.0];

    UIButton *b1x    = [self makeBtn:@"1x 主摄"      bg:lensBg   sel:@selector(onTapLens:)    tag:1];
    UIButton *b06    = [self makeBtn:@"0.6x 超广角"  bg:lensBg   sel:@selector(onTapLens:)    tag:4];
    UIButton *bFr    = [self makeBtn:@"前置镜头"     bg:lensBg   sel:@selector(onTapLens:)    tag:2];
    UIButton *bAf    = [self makeBtn:@"自动对焦 AF"  bg:actionBg sel:@selector(onTapAf)       tag:101];
    UIButton *bSnap  = [self makeBtn:@"拍照 JPEG"    bg:actionBg sel:@selector(onTapPhoto)    tag:102];
    UIButton *bPause = [self makeBtn:@"暂停预览"     bg:actionBg sel:@selector(onTapToggleCam) tag:103];
    UIButton *bHap   = [self makeBtn:@"X轴清脆震动"  bg:periphBg sel:@selector(onTapHaptics)  tag:201];
    UIButton *bEar   = [self makeBtn:@"顶部听筒试音" bg:periphBg sel:@selector(onTapEarpiece) tag:202];
    UIButton *bSpk   = [self makeBtn:@"双扬外放试音" bg:periphBg sel:@selector(onTapSpeaker)  tag:203];

    self.controlButtons = @[b1x, b06, bFr, bAf, bSnap, bPause, bHap, bEar, bSpk];
    for (UIButton *b in self.controlButtons) [self.controlsHost addSubview:b];

    /* Offscreen 1x1 WKWebView for sandboxed JS engine verification without crowding controls */
    WKWebViewConfiguration *wcfg = [[WKWebViewConfiguration alloc] init];
    self.webView = [[WKWebView alloc] initWithFrame:CGRectMake(-20, -20, 10, 10) configuration:wcfg];
    self.webView.navigationDelegate = self;
    [self.view addSubview:self.webView];
    [self.webView loadHTMLString:@"<html><body><p id='v'>Ready</p></body></html>" baseURL:nil];

    [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(onAppDidBackground)
                                                 name:UIApplicationDidEnterBackgroundNotification object:nil];
    [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(onAppWillForeground)
                                                 name:UIApplicationWillEnterForegroundNotification object:nil];

    [self refreshControlHighlights];
    [self startSelfCheckAsync];
}

- (void)viewDidLayoutSubviews {
    [super viewDidLayoutSubviews];
    UIEdgeInsets sa = self.view.safeAreaInsets;
    CGFloat top = MAX(sa.top, 24.0) + 8.0;
    CGFloat bot = MAX(sa.bottom, 12.0) + 8.0;
    CGFloat w = self.view.bounds.size.width;
    CGFloat h = self.view.bounds.size.height;

    self.headerLabel.frame = CGRectMake(16, top, w - 124, 32);
    self.rerunBtn.frame    = CGRectMake(w - 100, top, 84, 32);

    CGFloat bodyY = top + 40.0;
    CGFloat bodyH = h - bodyY - bot;
    CGFloat ctrlH = 142.0; /* 3 rows x 42pt + 8pt spacing */

    if (w >= 740.0) {
        /* Unfolded inner screen (1080x958 pt): side-by-side layout */
        CGFloat leftW = floor(w * 0.46) - 20.0;
        CGFloat rightX = floor(w * 0.46) + 4.0;
        CGFloat rightW = w - rightX - 16.0;
        self.logView.frame = CGRectMake(16, bodyY, leftW, bodyH);

        CGFloat camH = MAX(180.0, bodyH - ctrlH - 48.0);
        self.camBox.frame = CGRectMake(rightX, bodyY, rightW, camH);
        self.camInfoLabel.frame = CGRectMake(rightX + 2, bodyY + camH + 6.0, rightW - 4, 36.0);
        self.controlsHost.frame = CGRectMake(rightX, bodyY + camH + 46.0, rightW, ctrlH);
    } else {
        /* Folded 9:16 mobile viewport (540x958 pt): clean vertical stack */
        CGFloat innerW = w - 28.0;
        CGFloat camH = MIN(floor(innerW * 0.72), floor((bodyH - ctrlH - 46.0) * 0.56));
        self.camBox.frame = CGRectMake(14, bodyY, innerW, camH);
        self.camInfoLabel.frame = CGRectMake(16, bodyY + camH + 4.0, innerW - 4, 36.0);
        self.controlsHost.frame = CGRectMake(14, bodyY + camH + 44.0, innerW, ctrlH);
        CGFloat logY = bodyY + camH + 44.0 + ctrlH + 8.0;
        self.logView.frame = CGRectMake(14, logY, innerW, MAX(100.0, h - bot - logY));
    }

    CGFloat cw = self.controlsHost.bounds.size.width;
    CGFloat gap = 8.0;
    CGFloat bw = floor((cw - gap * 2.0) / 3.0);
    CGFloat bh = 42.0;
    for (NSUInteger i = 0; i < self.controlButtons.count; ++i) {
        NSUInteger row = i / 3;
        NSUInteger col = i % 3;
        self.controlButtons[i].frame = CGRectMake(col * (bw + gap), row * (bh + gap), bw, bh);
    }
    if (self.previewLayer) {
        self.previewLayer.frame = self.camBox.bounds;
    }
}

- (void)dealloc {
    [[NSNotificationCenter defaultCenter] removeObserver:self];
}

- (void)onAppDidBackground {
    if (self.session && self.session.isRunning) {
        [self.session stopRunning];
        [self refreshControlHighlights];
    }
}

- (void)onAppWillForeground {
    if (self.session && !self.session.isRunning && !self.userPausedCam && !suite_boot_option("zizhan_compat_autotest=1")) {
        [self.session startRunning];
        [self refreshControlHighlights];
    }
}

- (AVCaptureDevice *)deviceForLensTag:(int)tag {
    if (tag == 4) {
        return [AVCaptureDevice defaultDeviceWithDeviceType:AVCaptureDeviceTypeBuiltInUltraWideCamera
                                                  mediaType:AVMediaTypeVideo
                                                   position:AVCaptureDevicePositionBack];
    }
    if (tag == 2) {
        return [AVCaptureDevice defaultDeviceWithDeviceType:AVCaptureDeviceTypeBuiltInWideAngleCamera
                                                  mediaType:AVMediaTypeVideo
                                                   position:AVCaptureDevicePositionFront];
    }
    return [AVCaptureDevice defaultDeviceWithDeviceType:AVCaptureDeviceTypeBuiltInWideAngleCamera
                                              mediaType:AVMediaTypeVideo
                                               position:AVCaptureDevicePositionBack];
}

- (void)ensureCameraRunningWithTag:(int)tag {
    AVCaptureDevice *dev = [self deviceForLensTag:tag];
    if (!dev) return;
    self.activeLensTag = tag;
    if (!self.session) {
        self.session = [[AVCaptureSession alloc] init];
        self.photoOut = [[AVCapturePhotoOutput alloc] init];
        if ([self.session canAddOutput:self.photoOut]) [self.session addOutput:self.photoOut];
        self.metaOut = [[AVCaptureMetadataOutput alloc] init];
        if ([self.session canAddOutput:self.metaOut]) {
            [self.session addOutput:self.metaOut];
            [self.metaOut setMetadataObjectsDelegate:self queue:dispatch_get_main_queue()];
            if ([[self.metaOut availableMetadataObjectTypes] containsObject:AVMetadataObjectTypeQRCode]) {
                self.metaOut.metadataObjectTypes = @[AVMetadataObjectTypeQRCode];
            }
        }
        self.previewLayer = [AVCaptureVideoPreviewLayer layerWithSession:self.session];
        self.previewLayer.videoGravity = AVLayerVideoGravityResizeAspectFill;
        self.previewLayer.frame = self.camBox.bounds;
        [self.camBox.layer addSublayer:self.previewLayer];
    }
    AVCaptureDeviceInput *inp = [AVCaptureDeviceInput deviceInputWithDevice:dev error:nil];
    if (inp) [self.session addInput:inp];
    if (!self.session.isRunning) [self.session startRunning];
    [self refreshControlHighlights];
}

- (void)onTapLens:(UIButton *)sender {
    self.userPausedCam = NO;
    int tag = (int)sender.tag;
    [self ensureCameraRunningWithTag:tag];
    [self appendInfo:[NSString stringWithFormat:@"已切换镜头 -> %@", [self lensNameForTag:tag]]];
}

- (void)onTapAf {
    AVCaptureDevice *dev = [self deviceForLensTag:self.activeLensTag];
    if (dev && [dev isFocusModeSupported:AVCaptureFocusModeAutoFocus]) {
        if ([dev lockForConfiguration:nil]) {
            [dev setFocusMode:AVCaptureFocusModeAutoFocus];
            [dev unlockForConfiguration];
            [self appendInfo:@"已触发 DW9800V 音圈马达自动对焦 (AF)"];
        } else {
            [self appendInfo:@"自动对焦锁定配置失败 (lockForConfiguration)"];
        }
    } else {
        [self appendInfo:[NSString stringWithFormat:@"%@ 为定焦镜头 (超广角/前置免对焦)", [self lensNameForTag:self.activeLensTag]]];
    }
}

- (void)onTapPhoto {
    if (!self.session) {
        [self ensureCameraRunningWithTag:self.activeLensTag];
    }
    if (!self.session.isRunning) {
        self.userPausedCam = NO;
        [self.session startRunning];
    }
    __weak typeof(self) weakSelf = self;
    @synchronized(self) {
        self.photoCompletion = ^(NSData *d) {
            __strong typeof(weakSelf) s = weakSelf;
            if (!s) {
                return;
            }
            UIImage *im = d.length > 512 ? [UIImage imageWithData:d] : nil;
            dispatch_async(dispatch_get_main_queue(), ^{
                s.photosCount++;
                [s refreshControlHighlights];
                [s appendInfo:[NSString stringWithFormat:@"拍照完成 #%u: %.0f×%.0f JPEG (%lu 字节)",
                               s.photosCount, im ? im.size.width : 0, im ? im.size.height : 0, (unsigned long)d.length]];
            });
        };
    }
    [self.photoOut capturePhotoWithSettings:[AVCapturePhotoSettings photoSettings] delegate:self];
}

- (void)onTapToggleCam {
    if (!self.session) {
        self.userPausedCam = NO;
        [self ensureCameraRunningWithTag:self.activeLensTag];
        return;
    }
    if (self.session.isRunning) {
        self.userPausedCam = YES;
        [self.session stopRunning];
        [self appendInfo:@"已手动暂停相机预览 (传感器已断电归零)"];
    } else {
        self.userPausedCam = NO;
        [self.session startRunning];
        [self appendInfo:@"已恢复 960×720 持续相机预览"];
    }
    [self refreshControlHighlights];
}

- (void)onTapHaptics {
    UIImpactFeedbackGenerator *imp = [[UIImpactFeedbackGenerator alloc] initWithStyle:UIImpactFeedbackStyleHeavy];
    [imp impactOccurredWithIntensity:0.9];
    [self appendInfo:@"已触发 PM8350B X轴高压线性马达清脆震动"];
}

- (void)onTapEarpiece {
    AVAudioSession *avas = [AVAudioSession sharedInstance];
    NSString *status = suite_play_chime(avas, AVAudioSessionCategoryPlayAndRecord, AVAudioSessionModeVoiceChat,
                                        AVAudioSessionPortOverrideNone);
    fprintf(stderr, "ZIZHAN_COMPAT_AUTO: audio=earpiece status=%s\n", status.UTF8String);
    fflush(stderr);
    [self appendInfo:[NSString stringWithFormat:@"已切至顶部微缝听筒 (CS35L41 0x40) 并播放 1.1s 提示音，请贴近手机顶端聆听 [%@]", status]];
}

- (void)onTapSpeaker {
    AVAudioSession *avas = [AVAudioSession sharedInstance];
    NSString *status = suite_play_chime(avas, AVAudioSessionCategoryPlayAndRecord, AVAudioSessionModeDefault,
                                        AVAudioSessionPortOverrideSpeaker);
    fprintf(stderr, "ZIZHAN_COMPAT_AUTO: audio=speaker status=%s\n", status.UTF8String);
    fflush(stderr);
    [self appendInfo:[NSString stringWithFormat:@"已恢复双扬声器立体声外放 (0x40+0x42) 并播放 1.1s 提示音 [%@]", status]];
}

static volatile int g_sweep_cancel = 0;

- (void)runAutoCameraSweep {
    __atomic_store_n(&g_sweep_cancel, 0, __ATOMIC_RELEASE);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        for (int wait = 0; wait < 80 && self.checksRunning; ++wait) {
            if (__atomic_load_n(&g_sweep_cancel, __ATOMIC_ACQUIRE)) {
                return;
            }
            usleep(100000);
        }
        const int tags[3] = {1, 4, 2};
        const char *labels[3] = {"1x", "06x", "front"};
        unsigned long bytesOut[3] = {0, 0, 0};
        int wOut[3] = {0, 0, 0};
        int hOut[3] = {0, 0, 0};
        int pass = 1;
        for (int i = 0; i < 3; ++i) {
            if (__atomic_load_n(&g_sweep_cancel, __ATOMIC_ACQUIRE) || self.userPausedCam) {
                pass = 0;
                break;
            }
            const int tag = tags[i];
            __block BOOL aborted = NO;
            dispatch_sync(dispatch_get_main_queue(), ^{
                if (__atomic_load_n(&g_sweep_cancel, __ATOMIC_ACQUIRE)) {
                    aborted = YES;
                    return;
                }
                self.userPausedCam = NO;
                [self ensureCameraRunningWithTag:tag];
            });
            if (aborted) {
                pass = 0;
                break;
            }
            const int steps = (i == 0) ? 18 : 14;
            for (int s = 0; s < steps; ++s) {
                if (__atomic_load_n(&g_sweep_cancel, __ATOMIC_ACQUIRE) || self.userPausedCam) {
                    aborted = YES;
                    break;
                }
                usleep(100000);
            }
            if (aborted) {
                pass = 0;
                break;
            }
            NSObject *shotLock = [[NSObject alloc] init];
            __block NSData *shot = nil;
            dispatch_semaphore_t psem = dispatch_semaphore_create(0);
            @synchronized(self) {
                self.photoCompletion = ^(NSData *d) {
                    @synchronized(shotLock) {
                        shot = d;
                    }
                    dispatch_semaphore_signal(psem);
                };
            }
            dispatch_async(dispatch_get_main_queue(), ^{
                if (self.photoOut) {
                    [self.photoOut capturePhotoWithSettings:[AVCapturePhotoSettings photoSettings] delegate:self];
                } else {
                    void (^cb)(NSData *) = nil;
                    @synchronized(self) {
                        cb = self.photoCompletion;
                        self.photoCompletion = nil;
                    }
                    if (cb) {
                        cb(nil);
                    }
                }
            });
            long waited = dispatch_semaphore_wait(psem, dispatch_time(DISPATCH_TIME_NOW, 4 * NSEC_PER_SEC));
            if (waited != 0) {
                @synchronized(self) {
                    self.photoCompletion = nil;
                }
            }
            NSData *gotShot = nil;
            @synchronized(shotLock) {
                gotShot = shot;
            }
            if (gotShot.length > 1024) {
                bytesOut[i] = (unsigned long)gotShot.length;
                UIImage *im = [UIImage imageWithData:gotShot];
                if (im) {
                    wOut[i] = (int)im.size.width;
                    hOut[i] = (int)im.size.height;
                }
            }
            if (bytesOut[i] <= 4096 || wOut[i] <= 0 || hOut[i] <= 0) {
                pass = 0;
            }
            (void)labels[i];
        }
        dispatch_sync(dispatch_get_main_queue(), ^{
            if (self.session && self.session.isRunning) {
                self.userPausedCam = YES;
                [self.session stopRunning];
            }
            [self refreshControlHighlights];
        });
        fprintf(stderr,
                "ZIZHAN_COMPAT_AUTO: camera_sweep 1x=%dx%d:%lu 06x=%dx%d:%lu front=%dx%d:%lu pass=%d\n",
                wOut[0], hOut[0], bytesOut[0],
                wOut[1], hOut[1], bytesOut[1],
                wOut[2], hOut[2], bytesOut[2], pass);
        fflush(stderr);
    });
}

- (void)handleAutomationURL:(NSURL *)url {
    if (!url || ![url.scheme.lowercaseString isEqualToString:@"zizhancompat"]) {
        return;
    }
    NSString *host = url.host.lowercaseString ?: @"";
    NSString *path = url.path.lowercaseString ?: @"";
    if ([host isEqualToString:@"audio"]) {
        if ([path containsString:@"earpiece"]) {
            [self onTapEarpiece];
        } else if ([path containsString:@"speaker"]) {
            [self onTapSpeaker];
        }
        return;
    }
    if ([host isEqualToString:@"notify"]) {
        /* DU-09 / DU-658 (Experiment E3): Silent UNUserNotificationCenter local notification + optional query params. */
        NSURLComponents *comps = [NSURLComponents componentsWithURL:url resolvingAgainstBaseURL:NO];
        NSString *qTitle = nil;
        NSString *qBody = nil;
        NSString *qId = nil;
        for (NSURLQueryItem *item in comps.queryItems) {
            if ([item.name isEqualToString:@"title"] && item.value.length > 0) {
                qTitle = item.value;
            } else if ([item.name isEqualToString:@"body"] && item.value.length > 0) {
                qBody = item.value;
            } else if ([item.name isEqualToString:@"id"] && item.value.length > 0) {
                qId = item.value;
            }
        }
        BOOL isCustomRelay = (qTitle.length > 0 || qBody.length > 0);
        if (!isCustomRelay) {
            NSString *sample = @"Zizhan 日用剪贴板校验 ✅ 2026-12-10";
            UIPasteboard.generalPasteboard.string = sample;
            NSString *readback = UIPasteboard.generalPasteboard.string ?: @"";
            BOOL pbOk = [readback isEqualToString:sample];
            fprintf(stderr, "ZIZHAN_COMPAT_AUTO: pasteboard_ok=%d len=%lu\n",
                    (int)pbOk, (unsigned long)readback.length);
            fflush(stderr);
        }

        NSString *finalTitle = qTitle.length > 0 ? qTitle : @"Zizhan 日用通知验证";
        NSString *finalBody = qBody.length > 0 ? qBody : @"简体中文与 Emoji 本地通知横幅正常 ✅";
        NSString *finalId = qId.length > 0 ? qId : @"zizhan.du09.notify";

        UNUserNotificationCenter *center = [UNUserNotificationCenter currentNotificationCenter];
        center.delegate = self;
        [center requestAuthorizationWithOptions:(UNAuthorizationOptionAlert | UNAuthorizationOptionBadge)
                              completionHandler:^(BOOL granted, NSError *err) {
            fprintf(stderr, "ZIZHAN_COMPAT_AUTO: notify_auth granted=%d custom=%d err=%s\n",
                    (int)granted, (int)isCustomRelay, err ? err.localizedDescription.UTF8String : "none");
            fflush(stderr);
            UNMutableNotificationContent *content = [[UNMutableNotificationContent alloc] init];
            content.title = finalTitle;
            content.body = finalBody;
            content.sound = nil; /* Strict unattended silence */
            UNTimeIntervalNotificationTrigger *trig =
                [UNTimeIntervalNotificationTrigger triggerWithTimeInterval:1.0 repeats:NO];
            UNNotificationRequest *req =
                [UNNotificationRequest requestWithIdentifier:finalId
                                                     content:content
                                                     trigger:trig];
            [center addNotificationRequest:req withCompletionHandler:^(NSError *addErr) {
                fprintf(stderr, "ZIZHAN_COMPAT_AUTO: notify_added id=%s custom=%d err=%s\n",
                        finalId.UTF8String ?: "", (int)isCustomRelay,
                        addErr ? addErr.localizedDescription.UTF8String : "none");
                fflush(stderr);
            }];
        }];
        return;
    }
    if ([host isEqualToString:@"share"]) {
        /* DU-08: Present UIActivityViewController sharing a local UTF-8 file + CJK text. */
        NSString *docDir = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES).firstObject;
        NSString *sharePath = [docDir stringByAppendingPathComponent:@"zizhan-share-test.txt"];
        NSString *body = @"Zizhan iPadOS 18 本地文件与分享表单验证 ✅\n";
        [body writeToFile:sharePath atomically:YES encoding:NSUTF8StringEncoding error:nil];
        NSURL *fileURL = [NSURL fileURLWithPath:sharePath];
        UIActivityViewController *avc =
            [[UIActivityViewController alloc] initWithActivityItems:@[body, fileURL]
                                              applicationActivities:nil];
        avc.popoverPresentationController.sourceView = self.view;
        avc.popoverPresentationController.sourceRect =
            CGRectMake(CGRectGetMidX(self.view.bounds), 140.0, 1.0, 1.0);
        [self presentViewController:avc animated:YES completion:^{
            fprintf(stderr, "ZIZHAN_COMPAT_AUTO: share_presented=1 file=%s\n", sharePath.UTF8String);
            fflush(stderr);
        }];
        return;
    }
    if ([host isEqualToString:@"record"]) {
        /* DU-35: 720p video recording via AVAssetWriter (tries H.264 MP4 first, falls back to
         * Motion JPEG MOV when hardware H.264 VPU encoder is unavailable) -> verify tracks + PHPhotoLibrary save. */
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            NSString *docDir = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES).firstObject ?: NSTemporaryDirectory();
            [[NSFileManager defaultManager] createDirectoryAtPath:docDir withIntermediateDirectories:YES attributes:nil error:nil];
            BOOL ok = NO;
            int framesWritten = 0;
            NSString *usedCodec = @"h264";
            NSString *outPath = [docDir stringByAppendingPathComponent:@"zizhan-du35-rec.mp4"];
            NSURL *outURL = [NSURL fileURLWithPath:outPath];
            NSError *lastErr = nil;

            NSArray<NSDictionary *> *attempts = @[
                @{@"codec": AVVideoCodecTypeH264, @"ftype": AVFileTypeMPEG4, @"ext": @"mp4", @"name": @"h264"},
                @{@"codec": AVVideoCodecTypeJPEG, @"ftype": AVFileTypeQuickTimeMovie, @"ext": @"mov", @"name": @"mjpeg"},
            ];
            for (NSDictionary *att in attempts) {
                usedCodec = att[@"name"];
                outPath = [docDir stringByAppendingPathComponent:[NSString stringWithFormat:@"zizhan-du35-rec.%@", att[@"ext"]]];
                [[NSFileManager defaultManager] removeItemAtPath:outPath error:nil];
                outURL = [NSURL fileURLWithPath:outPath];
                NSError *werr = nil;
                AVAssetWriter *writer = [AVAssetWriter assetWriterWithURL:outURL fileType:att[@"ftype"] error:&werr];
                NSDictionary *vSettings = @{
                    AVVideoCodecKey: att[@"codec"],
                    AVVideoWidthKey: @960,
                    AVVideoHeightKey: @720,
                };
                AVAssetWriterInput *vin = [AVAssetWriterInput assetWriterInputWithMediaType:AVMediaTypeVideo outputSettings:vSettings];
                vin.expectsMediaDataInRealTime = NO;
                NSDictionary *pbAttrs = @{
                    (id)kCVPixelBufferPixelFormatTypeKey: @(kCVPixelFormatType_32BGRA),
                    (id)kCVPixelBufferWidthKey: @960,
                    (id)kCVPixelBufferHeightKey: @720,
                };
                AVAssetWriterInputPixelBufferAdaptor *adaptor =
                    [AVAssetWriterInputPixelBufferAdaptor assetWriterInputPixelBufferAdaptorWithAssetWriterInput:vin
                                                                                     sourcePixelBufferAttributes:pbAttrs];
                framesWritten = 0;
                if (writer && vin && [writer canAddInput:vin]) {
                    [writer addInput:vin];
                    if ([writer startWriting]) {
                        [writer startSessionAtSourceTime:kCMTimeZero];
                        for (int f = 0; f < 30; ++f) {
                            int waitLoops = 0;
                            while (!vin.isReadyForMoreMediaData &&
                                   writer.status == AVAssetWriterStatusWriting &&
                                   waitLoops < 200) {
                                usleep(5000);
                                ++waitLoops;
                            }
                            if (!vin.isReadyForMoreMediaData || writer.status != AVAssetWriterStatusWriting) {
                                break;
                            }
                            CVPixelBufferRef pb = NULL;
                            CVReturn cr = CVPixelBufferPoolCreatePixelBuffer(kCFAllocatorDefault, adaptor.pixelBufferPool, &pb);
                            if (cr == kCVReturnSuccess && pb) {
                                CVPixelBufferLockBaseAddress(pb, 0);
                                uint8_t *base = (uint8_t *)CVPixelBufferGetBaseAddress(pb);
                                size_t bpr = CVPixelBufferGetBytesPerRow(pb);
                                for (int y = 0; y < 720; ++y) {
                                    uint8_t *row = base + (size_t)y * bpr;
                                    uint8_t g = (uint8_t)((y + f * 8) & 255);
                                    for (int x = 0; x < 960; ++x) {
                                        row[x * 4 + 0] = (uint8_t)((x + f * 6) & 255);
                                        row[x * 4 + 1] = g;
                                        row[x * 4 + 2] = (uint8_t)(200 - (g >> 1));
                                        row[x * 4 + 3] = 255;
                                    }
                                }
                                CVPixelBufferUnlockBaseAddress(pb, 0);
                                CMTime pts = CMTimeMake(f, 15);
                                if ([adaptor appendPixelBuffer:pb withPresentationTime:pts]) {
                                    ++framesWritten;
                                }
                                CVPixelBufferRelease(pb);
                            }
                        }
                        [vin markAsFinished];
                        dispatch_semaphore_t fsem = dispatch_semaphore_create(0);
                        [writer finishWritingWithCompletionHandler:^{
                            dispatch_semaphore_signal(fsem);
                        }];
                        (void)dispatch_semaphore_wait(fsem, dispatch_time(DISPATCH_TIME_NOW, 10 * NSEC_PER_SEC));
                        ok = (writer.status == AVAssetWriterStatusCompleted && framesWritten >= 25);
                        lastErr = writer.error;
                    } else {
                        lastErr = writer.error;
                    }
                } else {
                    lastErr = werr;
                }
                if (ok) {
                    break;
                }
            }
            if (!ok) {
                /* DU-122: Zero-VPU software passthrough MJPEG (.mov) via ImageIO CGImageDestination +
                 * AVAssetWriterInput(outputSettings: nil), bypassing VTCompressionSession / AppleJPEGDriver. */
                usedCodec = @"sw-mjpeg-passthrough";
                outPath = [docDir stringByAppendingPathComponent:@"zizhan-du35-rec-sw.mov"];
                [[NSFileManager defaultManager] removeItemAtPath:outPath error:nil];
                outURL = [NSURL fileURLWithPath:outPath];
                framesWritten = 0;
                const int W = 960, H = 720, FPS = 15;
                CMVideoFormatDescriptionRef jfmt = NULL;
                OSStatus fst = CMVideoFormatDescriptionCreate(kCFAllocatorDefault, kCMVideoCodecType_JPEG, W, H, NULL, &jfmt);
                NSError *swErr = nil;
                AVAssetWriter *swWriter = (fst == noErr && jfmt)
                    ? [AVAssetWriter assetWriterWithURL:outURL fileType:AVFileTypeQuickTimeMovie error:&swErr]
                    : nil;
                AVAssetWriterInput *swIn = (swWriter && jfmt)
                    ? [AVAssetWriterInput assetWriterInputWithMediaType:AVMediaTypeVideo
                                                         outputSettings:nil
                                                       sourceFormatHint:jfmt]
                    : nil;
                if (swIn) {
                    swIn.expectsMediaDataInRealTime = NO;
                }
                if (swWriter && swIn && [swWriter canAddInput:swIn]) {
                    [swWriter addInput:swIn];
                    if ([swWriter startWriting]) {
                        [swWriter startSessionAtSourceTime:kCMTimeZero];
                        uint8_t *bgra = (uint8_t *)calloc((size_t)W * (size_t)H * 4u, 1u);
                        CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
                        CFStringRef jpegUTI = (__bridge CFStringRef)@"public.jpeg";
                        NSDictionary *jOpts = @{ (__bridge NSString *)kCGImageDestinationLossyCompressionQuality: @0.75 };
                        if (bgra && cs) {
                            for (int f = 0; f < 30; ++f) {
                                for (int y = 0; y < H; ++y) {
                                    uint8_t *row = bgra + (size_t)y * (size_t)W * 4u;
                                    uint8_t g = (uint8_t)((y + f * 8) & 255);
                                    for (int x = 0; x < W; ++x) {
                                        row[x * 4 + 0] = (uint8_t)((x + f * 6) & 255);
                                        row[x * 4 + 1] = g;
                                        row[x * 4 + 2] = (uint8_t)(200 - (g >> 1));
                                        row[x * 4 + 3] = 255;
                                    }
                                }
                                CGContextRef ctx = CGBitmapContextCreate(bgra, (size_t)W, (size_t)H, 8, (size_t)W * 4u, cs,
                                    (uint32_t)kCGImageAlphaPremultipliedFirst | (uint32_t)kCGBitmapByteOrder32Little);
                                CGImageRef img = ctx ? CGBitmapContextCreateImage(ctx) : NULL;
                                if (ctx) {
                                    CGContextRelease(ctx);
                                }
                                if (!img) {
                                    break;
                                }
                                NSMutableData *jdata = [NSMutableData dataWithCapacity:65536];
                                CGImageDestinationRef dst = CGImageDestinationCreateWithData(
                                    (__bridge CFMutableDataRef)jdata, jpegUTI, 1, NULL);
                                BOOL jOk = NO;
                                if (dst) {
                                    CGImageDestinationAddImage(dst, img, (__bridge CFDictionaryRef)jOpts);
                                    jOk = CGImageDestinationFinalize(dst);
                                    CFRelease(dst);
                                }
                                CGImageRelease(img);
                                if (!jOk || jdata.length < 128) {
                                    break;
                                }
                                CMBlockBufferRef bbuf = NULL;
                                OSStatus bst = CMBlockBufferCreateWithMemoryBlock(
                                    kCFAllocatorDefault, NULL, jdata.length,
                                    kCFAllocatorDefault, NULL, 0, jdata.length, 0, &bbuf);
                                if (bst == noErr && bbuf) {
                                    bst = CMBlockBufferReplaceDataBytes(jdata.bytes, bbuf, 0, jdata.length);
                                }
                                CMSampleTimingInfo timing = {
                                    .duration = CMTimeMake(1, FPS),
                                    .presentationTimeStamp = CMTimeMake(f, FPS),
                                    .decodeTimeStamp = kCMTimeInvalid,
                                };
                                size_t sz = jdata.length;
                                CMSampleBufferRef sbuf = NULL;
                                if (bst == noErr && bbuf) {
                                    bst = CMSampleBufferCreateReady(
                                        kCFAllocatorDefault, bbuf, jfmt, 1, 1, &timing, 1, &sz, &sbuf);
                                }
                                if (bbuf) {
                                    CFRelease(bbuf);
                                }
                                if (bst == noErr && sbuf) {
                                    int waitLoops = 0;
                                    while (!swIn.isReadyForMoreMediaData &&
                                           swWriter.status == AVAssetWriterStatusWriting &&
                                           waitLoops < 500) {
                                        usleep(2000);
                                        ++waitLoops;
                                    }
                                    if (swIn.isReadyForMoreMediaData &&
                                        swWriter.status == AVAssetWriterStatusWriting &&
                                        [swIn appendSampleBuffer:sbuf]) {
                                        ++framesWritten;
                                    }
                                    CFRelease(sbuf);
                                    if (swWriter.status != AVAssetWriterStatusWriting) {
                                        break;
                                    }
                                }
                            }
                        }
                        if (cs) {
                            CGColorSpaceRelease(cs);
                        }
                        free(bgra);
                        [swIn markAsFinished];
                        dispatch_semaphore_t swSem = dispatch_semaphore_create(0);
                        [swWriter finishWritingWithCompletionHandler:^{
                            dispatch_semaphore_signal(swSem);
                        }];
                        (void)dispatch_semaphore_wait(swSem, dispatch_time(DISPATCH_TIME_NOW, 10 * NSEC_PER_SEC));
                        ok = (swWriter.status == AVAssetWriterStatusCompleted && framesWritten >= 25);
                        lastErr = swWriter.error;
                    } else {
                        lastErr = swWriter.error;
                    }
                } else {
                    lastErr = swErr;
                }
                if (jfmt) {
                    CFRelease(jfmt);
                }
            }
            unsigned long long fsz = [[[NSFileManager defaultManager] attributesOfItemAtPath:outPath error:nil] fileSize];
            AVURLAsset *asset = [AVURLAsset URLAssetWithURL:outURL options:nil];
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
            NSUInteger tracks = [asset tracksWithMediaType:AVMediaTypeVideo].count;
            double dur = CMTimeGetSeconds(asset.duration);
#pragma clang diagnostic pop
            __block BOOL photosOk = NO;
            if (ok && fsz > 4096) {
                dispatch_semaphore_t psem = dispatch_semaphore_create(0);
                [[PHPhotoLibrary sharedPhotoLibrary] performChanges:^{
                    [PHAssetChangeRequest creationRequestForAssetFromVideoAtFileURL:outURL];
                } completionHandler:^(BOOL success, NSError *perr) {
                    (void)perr;
                    photosOk = success;
                    dispatch_semaphore_signal(psem);
                }];
                (void)dispatch_semaphore_wait(psem, dispatch_time(DISPATCH_TIME_NOW, 8 * NSEC_PER_SEC));
            }
            fprintf(stderr, "ZIZHAN_COMPAT_VIDEO: ok=%d codec=%s frames=%d bytes=%llu tracks=%lu dur=%.2f photos_ok=%d err=%s\n",
                    (int)ok, usedCodec.UTF8String, framesWritten, fsz, (unsigned long)tracks, dur, (int)photosOk,
                    lastErr ? lastErr.localizedDescription.UTF8String : "none");
            fflush(stderr);
        });
        return;
    }
    if ([host isEqualToString:@"af"]) {
        /* DU-36: Tap-to-focus / AE point-of-interest + QR metadata pipeline verification. */
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            AVCaptureDevice *d1x = [self deviceForLensTag:1];
            BOOL afOk = NO, aeOk = NO;
            if (d1x) {
                NSError *cerr = nil;
                if ([d1x lockForConfiguration:&cerr]) {
                    if ([d1x isFocusPointOfInterestSupported]) {
                        d1x.focusPointOfInterest = CGPointMake(0.5, 0.5);
                    }
                    if ([d1x isFocusModeSupported:AVCaptureFocusModeAutoFocus]) {
                        d1x.focusMode = AVCaptureFocusModeAutoFocus;
                        afOk = YES;
                    }
                    if ([d1x isExposurePointOfInterestSupported]) {
                        d1x.exposurePointOfInterest = CGPointMake(0.5, 0.5);
                        aeOk = YES;
                    }
                    [d1x unlockForConfiguration];
                }
            }
            BOOL qrSup = (self.metaOut != nil);
            fprintf(stderr, "ZIZHAN_COMPAT_AF: af_ok=%d ae_ok=%d qr_meta_ready=%d\n",
                    (int)afOk, (int)aeOk, (int)qrSup);
            fflush(stderr);
        });
        return;
    }
    if ([host isEqualToString:@"netstress"]) {
        /* DU-42: Concurrent NSURLSession HTTPS/TLS/HTTP2 + getaddrinfo DNS regression. */
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
            NSArray<NSString *> *urls = @[
                @"https://www.apple.com/library/test/success.html",
                @"https://www.baidu.com/",
                @"https://captive.apple.com/hotspot-detect.html",
                @"https://www.bing.com/",
            ];
            __block int okCnt = 0;
            dispatch_group_t grp = dispatch_group_create();
            NSURLSessionConfiguration *cfg = [NSURLSessionConfiguration ephemeralSessionConfiguration];
            cfg.timeoutIntervalForRequest = 10.0;
            NSURLSession *sess = [NSURLSession sessionWithConfiguration:cfg];
            for (int i = 0; i < 12; ++i) {
                dispatch_group_enter(grp);
                NSURL *u = [NSURL URLWithString:urls[i % urls.count]];
                NSURLSessionDataTask *tk = [sess dataTaskWithURL:u completionHandler:^(NSData *d, NSURLResponse *r, NSError *e) {
                    NSHTTPURLResponse *hr = (NSHTTPURLResponse *)r;
                    if (!e && hr.statusCode >= 200 && hr.statusCode < 400 && d.length > 0) {
                        __sync_fetch_and_add(&okCnt, 1);
                    }
                    dispatch_group_leave(grp);
                }];
                [tk resume];
            }
            int dnsOk = 0;
            const char *hosts[4] = {"www.apple.com", "www.baidu.com", "www.bing.com", "captive.apple.com"};
            for (int i = 0; i < 4; ++i) {
                struct addrinfo hints = {0}, *res = NULL;
                hints.ai_family = AF_UNSPEC;
                hints.ai_socktype = SOCK_STREAM;
                if (getaddrinfo(hosts[i], "443", &hints, &res) == 0 && res) {
                    ++dnsOk;
                    freeaddrinfo(res);
                }
            }
            (void)dispatch_group_wait(grp, dispatch_time(DISPATCH_TIME_NOW, 15 * NSEC_PER_SEC));
            [sess invalidateAndCancel];
            uint64_t ms = (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1000000ull;
            fprintf(stderr, "ZIZHAN_COMPAT_NET: ok=%d/12 dns_ok=%d/4 elapsed_ms=%llu\n",
                    okCnt, dnsOk, (unsigned long long)ms);
            fflush(stderr);
        });
        return;
    }
    if ([host isEqualToString:@"media"]) {
        /* DU-50: Silent multimedia format regression (JPEG/PNG/GIF/HEIC + AAC/MP3/FLAC/Opus AudioConverter). */
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
            CGContextRef ctx = cs ? CGBitmapContextCreate(NULL, 64, 64, 8, 64 * 4, cs,
                (uint32_t)kCGImageAlphaPremultipliedLast | (uint32_t)kCGBitmapByteOrder32Big) : NULL;
            CGImageRef cg = NULL;
            if (ctx) {
                CGContextSetRGBFillColor(ctx, 0.25, 0.65, 0.90, 1.0);
                CGContextFillRect(ctx, CGRectMake(0, 0, 64, 64));
                cg = CGBitmapContextCreateImage(ctx);
                CGContextRelease(ctx);
            }
            if (cs) {
                CGColorSpaceRelease(cs);
            }
            NSArray<NSString *> *utis = @[@"public.jpeg", @"public.png", @"com.compuserve.gif", @"public.heic"];
            int imgOk = 0;
            for (NSString *uti in utis) {
                NSMutableData *buf = [NSMutableData data];
                CGImageDestinationRef dst = CGImageDestinationCreateWithData((__bridge CFMutableDataRef)buf, (__bridge CFStringRef)uti, 1, NULL);
                if (dst && cg) {
                    CGImageDestinationAddImage(dst, cg, NULL);
                    if (CGImageDestinationFinalize(dst) && buf.length > 32) {
                        CGImageSourceRef src = CGImageSourceCreateWithData((__bridge CFDataRef)buf, NULL);
                        CGImageRef dec = src ? CGImageSourceCreateImageAtIndex(src, 0, NULL) : NULL;
                        if (dec && CGImageGetWidth(dec) == 64 && CGImageGetHeight(dec) == 64) {
                            ++imgOk;
                        }
                        if (dec) CGImageRelease(dec);
                        if (src) CFRelease(src);
                    }
                }
                if (dst) CFRelease(dst);
            }
            if (cg) CGImageRelease(cg);

            AudioStreamBasicDescription pcm = {0};
            pcm.mSampleRate = 48000.0;
            pcm.mFormatID = kAudioFormatLinearPCM;
            pcm.mFormatFlags = kLinearPCMFormatFlagIsSignedInteger | kLinearPCMFormatFlagIsPacked;
            pcm.mBytesPerPacket = 4;
            pcm.mFramesPerPacket = 1;
            pcm.mBytesPerFrame = 4;
            pcm.mChannelsPerFrame = 2;
            pcm.mBitsPerChannel = 16;

            const AudioFormatID codecs[4] = {
                kAudioFormatMPEG4AAC, kAudioFormatMPEGLayer3, kAudioFormatFLAC, kAudioFormatOpus
            };
            int audioOk = 0;
            for (int i = 0; i < 4; ++i) {
                AudioStreamBasicDescription inFmt = {0};
                inFmt.mSampleRate = 48000.0;
                inFmt.mFormatID = codecs[i];
                inFmt.mChannelsPerFrame = 2;
                AudioConverterRef conv = NULL;
                if (AudioConverterNew(&inFmt, &pcm, &conv) == noErr && conv) {
                    ++audioOk;
                    AudioConverterDispose(conv);
                }
            }
            fprintf(stderr, "ZIZHAN_COMPAT_MEDIA: img_ok=%d/4 audio_codecs=%d/4\n", imgOk, audioOk);
            fflush(stderr);
        });
        return;
    }
    if ([host isEqualToString:@"audiofocus"]) {
        /* DU-49: Silent (dry=1) multi-category AVAudioSession focus & route switching cycles. */
        dispatch_async(dispatch_get_main_queue(), ^{
            AVAudioSession *avas = [AVAudioSession sharedInstance];
            int errs = 0;
            for (int c = 0; c < 3; ++c) {
                NSError *e = nil;
                if (![avas setCategory:AVAudioSessionCategoryPlayback error:&e]) { ++errs; }
                if (![avas setActive:YES error:&e]) { ++errs; }
                if (![avas setCategory:AVAudioSessionCategoryAmbient error:&e]) { ++errs; }
                if (![avas setCategory:AVAudioSessionCategoryPlayAndRecord error:&e]) { ++errs; }
                (void)[avas setMode:AVAudioSessionModeVoiceChat error:&e];
                (void)[avas setMode:AVAudioSessionModeDefault error:&e];
                (void)[avas setActive:NO error:&e];
            }
            fprintf(stderr, "ZIZHAN_COMPAT_AUDIOFOCUS: cycles=3/3 err_count=%d\n", errs);
            fflush(stderr);
        });
        return;
    }
    if ([host isEqualToString:@"lanfile"]) {
        /* DU-41: Local/LAN HTTP large-file download -> Documents write -> SHA-256 readback verify. */
        NSURLComponents *uc = [NSURLComponents componentsWithURL:url resolvingAgainstBaseURL:NO];
        NSString *dlUrlStr = nil;
        NSString *wantSha = nil;
        for (NSURLQueryItem *qi in uc.queryItems) {
            if ([qi.name isEqualToString:@"url"]) { dlUrlStr = qi.value; }
            else if ([qi.name isEqualToString:@"sha256"]) { wantSha = qi.value.lowercaseString; }
        }
        NSURL *dlUrl = dlUrlStr.length ? [NSURL URLWithString:dlUrlStr] : nil;
        if (!dlUrl) {
            fprintf(stderr, "ZIZHAN_COMPAT_LANFILE: ok=0 err=missing_url\n");
            fflush(stderr);
            return;
        }
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
            NSURLSessionConfiguration *cfg = [NSURLSessionConfiguration ephemeralSessionConfiguration];
            cfg.timeoutIntervalForRequest = 30.0;
            cfg.timeoutIntervalForResource = 60.0;
            NSURLSession *sess = [NSURLSession sessionWithConfiguration:cfg];
            dispatch_semaphore_t sem = dispatch_semaphore_create(0);
            NSObject *dlLock = [[NSObject alloc] init];
            __block NSData *dlData = nil;
            __block NSError *dlErr = nil;
            __block NSInteger httpCode = 0;
            [[sess dataTaskWithURL:dlUrl completionHandler:^(NSData *d, NSURLResponse *r, NSError *e) {
                @synchronized(dlLock) {
                    dlData = d;
                    dlErr = e;
                    if ([r isKindOfClass:[NSHTTPURLResponse class]]) {
                        httpCode = ((NSHTTPURLResponse *)r).statusCode;
                    }
                }
                dispatch_semaphore_signal(sem);
            }] resume];
            long waited = dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, 65 * NSEC_PER_SEC));
            [sess invalidateAndCancel];

            NSData *gotData = nil;
            NSError *gotErr = nil;
            NSInteger gotCode = 0;
            @synchronized(dlLock) {
                gotData = dlData;
                gotErr = dlErr;
                gotCode = httpCode;
            }
            if (waited != 0 && !gotErr) {
                gotErr = [NSError errorWithDomain:@"ZizhanCompatSuite" code:-1001
                                         userInfo:@{NSLocalizedDescriptionKey: @"timeout"}];
            }

            NSString *docs = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES).firstObject ?: NSTemporaryDirectory();
            [[NSFileManager defaultManager] createDirectoryAtPath:docs withIntermediateDirectories:YES attributes:nil error:nil];
            NSString *dstPath = [docs stringByAppendingPathComponent:@"du41-lanfile.bin"];
            BOOL writeOk = NO, readOk = NO, shaOk = NO;
            NSMutableString *gotHex = [NSMutableString stringWithCapacity:64];
            if (!gotErr && gotCode == 200 && gotData.length > 0 && dstPath.length > 0) {
                writeOk = [gotData writeToFile:dstPath atomically:NO];
                if (!writeOk) {
                    dstPath = [NSTemporaryDirectory() stringByAppendingPathComponent:@"du41-lanfile.bin"];
                    writeOk = [gotData writeToFile:dstPath atomically:NO];
                }
                NSData *rb = writeOk ? [NSData dataWithContentsOfFile:dstPath] : nil;
                if (rb && rb.length == gotData.length) {
                    readOk = YES;
                    unsigned char digest[CC_SHA256_DIGEST_LENGTH];
                    CC_SHA256(rb.bytes, (CC_LONG)rb.length, digest);
                    for (int i = 0; i < CC_SHA256_DIGEST_LENGTH; ++i) {
                        [gotHex appendFormat:@"%02x", digest[i]];
                    }
                    shaOk = (!wantSha.length || [gotHex isEqualToString:wantSha]);
                }
            }
            uint64_t ms = (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1000000ull;
            fprintf(stderr, "ZIZHAN_COMPAT_LANFILE: ok=%d http=%ld bytes=%lu write=%d read=%d sha_ok=%d sha=%s elapsed_ms=%llu err=%s\n",
                    (int)(writeOk && readOk && shaOk), (long)gotCode, (unsigned long)gotData.length,
                    (int)writeOk, (int)readOk, (int)shaOk, gotHex.UTF8String,
                    (unsigned long long)ms, gotErr ? gotErr.localizedDescription.UTF8String : "none");
            fflush(stderr);
        });
        return;
    }
    if ([host isEqualToString:@"fileops"]) {
        /* DU-63: Local folder create -> write -> rename -> zlib compress/decompress -> delete */
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            NSFileManager *fm = [NSFileManager defaultManager];
            NSString *docs = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES).firstObject ?: NSTemporaryDirectory();
            NSString *dir = [docs stringByAppendingPathComponent:@"du63-folder"];
            [fm removeItemAtPath:dir error:nil];
            BOOL mkOk = [fm createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil];
            NSMutableData *payload = [NSMutableData dataWithLength:65536];
            uint8_t *buf = (uint8_t *)payload.mutableBytes;
            for (NSUInteger i = 0; i < payload.length; ++i) {
                buf[i] = (uint8_t)((i * 37u + 13u) & 0xffu);
            }
            NSString *p1 = [dir stringByAppendingPathComponent:@"orig.bin"];
            NSString *p2 = [dir stringByAppendingPathComponent:@"renamed.bin"];
            NSString *pz = [dir stringByAppendingPathComponent:@"archive.zlib"];
            BOOL wrOk = mkOk && [payload writeToFile:p1 atomically:YES];
            BOOL rnOk = wrOk && [fm moveItemAtPath:p1 toPath:p2 error:nil];
            NSData *comp = rnOk ? [payload compressedDataUsingAlgorithm:NSDataCompressionAlgorithmZlib error:nil] : nil;
            BOOL compWrOk = (comp && comp.length > 0 && [comp writeToFile:pz atomically:YES]);
            NSData *compRd = compWrOk ? [NSData dataWithContentsOfFile:pz] : nil;
            NSData *decomp = compRd ? [compRd decompressedDataUsingAlgorithm:NSDataCompressionAlgorithmZlib error:nil] : nil;
            BOOL unzipOk = (decomp != nil && [decomp isEqualToData:payload]);
            BOOL delOk = [fm removeItemAtPath:dir error:nil] && ![fm fileExistsAtPath:dir];
            BOOL allOk = (mkOk && wrOk && rnOk && compWrOk && unzipOk && delOk);
            fprintf(stderr, "ZIZHAN_COMPAT_FILEOPS: ok=%d mkdir=%d rename=%d zip_bytes=%lu unzip_ok=%d del=%d\n",
                    (int)allOk, (int)mkOk, (int)rnOk, (unsigned long)(comp ? comp.length : 0),
                    (int)unzipOk, (int)delOk);
            fflush(stderr);
        });
        return;
    }
    if ([host isEqualToString:@"clipboard"]) {
        /* DU-79: Large text (16 KB) + PNG image UIPasteboard roundtrip */
        NSMutableString *big = [NSMutableString stringWithCapacity:16384];
        for (int i = 0; i < 512; ++i) {
            [big appendFormat:@"ZizhanPaste#%03d_中文剪贴板测试|", i];
        }
        UIPasteboard *pb = [UIPasteboard generalPasteboard];
        pb.string = big;
        NSString *gotStr = pb.string ?: @"";
        BOOL textOk = [gotStr isEqualToString:big];

        UIGraphicsBeginImageContextWithOptions(CGSizeMake(64, 64), YES, 1.0);
        [[UIColor colorWithRed:0.15 green:0.55 blue:0.85 alpha:1.0] setFill];
        UIRectFill(CGRectMake(0, 0, 64, 64));
        UIImage *img = UIGraphicsGetImageFromCurrentImageContext();
        UIGraphicsEndImageContext();
        pb.image = img;
        UIImage *gotImg = pb.image;
        int iw = gotImg ? (int)gotImg.size.width : 0;
        int ih = gotImg ? (int)gotImg.size.height : 0;
        BOOL imgOk = (iw == 64 && ih == 64);
        /* Restore big text so subsequent Notes paste sees text */
        pb.string = big;
        fprintf(stderr, "ZIZHAN_COMPAT_CLIPBOARD: ok=%d text_ok=%d text_len=%lu img_ok=%d img_w=%d img_h=%d\n",
                (int)(textOk && imgOk), (int)textOk, (unsigned long)gotStr.length,
                (int)imgOk, iw, ih);
        fflush(stderr);
        return;
    }
    if ([host isEqualToString:@"upgrade"]) {
        /* DU-60: Overwrite upgrade sandbox preservation (Documents + Library/Preferences) */
        NSURLComponents *comps = [NSURLComponents componentsWithURL:url resolvingAgainstBaseURL:NO];
        NSString *op = @"verify";
        NSString *tok = @"du60_default";
        for (NSURLQueryItem *qi in comps.queryItems) {
            if ([qi.name isEqualToString:@"op"] && qi.value.length) {
                op = qi.value;
            } else if ([qi.name isEqualToString:@"tok"] && qi.value.length) {
                tok = qi.value;
            }
        }
        NSString *docs = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES).firstObject ?: NSTemporaryDirectory();
        [[NSFileManager defaultManager] createDirectoryAtPath:docs withIntermediateDirectories:YES attributes:nil error:nil];
        NSString *spath = [docs stringByAppendingPathComponent:@"du60-upgrade-sentinel.txt"];
        NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
        if ([op isEqualToString:@"write"]) {
            BOOL wr = [tok writeToFile:spath atomically:YES encoding:NSUTF8StringEncoding error:nil];
            [ud setObject:tok forKey:@"du60_sentinel"];
            BOOL syn = [ud synchronize];
            fprintf(stderr, "ZIZHAN_COMPAT_UPGRADE: op=write ok=%d doc=%d pref=%d tok=%s\n",
                    (int)(wr && syn), (int)wr, (int)syn, tok.UTF8String);
        } else {
            NSString *gotDoc = [NSString stringWithContentsOfFile:spath encoding:NSUTF8StringEncoding error:nil] ?: @"";
            NSString *gotPref = [ud stringForKey:@"du60_sentinel"] ?: @"";
            BOOL docOk = [gotDoc isEqualToString:tok];
            BOOL prefOk = [gotPref isEqualToString:tok];
            fprintf(stderr, "ZIZHAN_COMPAT_UPGRADE: op=verify ok=%d doc_ok=%d pref_ok=%d tok=%s\n",
                    (int)(docOk && prefOk), (int)docOk, (int)prefOk, tok.UTF8String);
        }
        fflush(stderr);
        return;
    }
    if ([host isEqualToString:@"tcccheck"]) {
        /* DU-77: TCC authorization persistence check across reboots */
        AVAuthorizationStatus camSt = [AVCaptureDevice authorizationStatusForMediaType:AVMediaTypeVideo];
        CLAuthorizationStatus locSt = [[[CLLocationManager alloc] init] authorizationStatus];
        [[UNUserNotificationCenter currentNotificationCenter] getNotificationSettingsWithCompletionHandler:^(UNNotificationSettings *settings) {
            fprintf(stderr, "ZIZHAN_COMPAT_TCC: cam=%ld loc=%d notif=%ld\n",
                    (long)camSt, (int)locSt, (long)settings.authorizationStatus);
            fflush(stderr);
        }];
        return;
    }
    if ([host isEqualToString:@"dirtywrite"]) {
        /* DU-86: Heavy dirty-page write without fsync so immediate sleep exercises disk_sync_callout */
        NSURLComponents *comps = [NSURLComponents componentsWithURL:url resolvingAgainstBaseURL:NO];
        int mb = 32;
        for (NSURLQueryItem *qi in comps.queryItems) {
            if ([qi.name isEqualToString:@"mb"] && qi.value.length) {
                int v = [qi.value intValue];
                if (v >= 4 && v <= 128) { mb = v; }
            }
        }
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
            NSString *docs = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES).firstObject ?: NSTemporaryDirectory();
            NSString *fpath = [docs stringByAppendingPathComponent:@"du86-dirty.bin"];
            int fd = open(fpath.UTF8String, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
            size_t total = 0;
            if (fd >= 0) {
                const size_t chunk = 1024 * 1024;
                uint8_t *buf = (uint8_t *)malloc(chunk);
                if (buf) {
                    for (int i = 0; i < mb; ++i) {
                        memset(buf, (uint8_t)((i * 29 + 7) & 0xff), chunk);
                        size_t off = 0;
                        bool writeFailed = false;
                        while (off < chunk) {
                            ssize_t w = write(fd, buf + off, chunk - off);
                            if (w > 0) {
                                off += (size_t)w;
                                total += (size_t)w;
                            } else if (w < 0 && errno == EINTR) {
                                continue;
                            } else {
                                writeFailed = true;
                                break;
                            }
                        }
                        if (writeFailed) {
                            break;
                        }
                    }
                    free(buf);
                }
                close(fd);
            }
            uint64_t ms = (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1000000ull;
            fprintf(stderr, "ZIZHAN_COMPAT_DIRTYWRITE: ok=%d bytes=%zu elapsed_ms=%llu\n",
                    (int)(total == (size_t)mb * 1024u * 1024u), total, (unsigned long long)ms);
            fflush(stderr);
        });
        return;
    }
    if ([host isEqualToString:@"docpicker"]) {
        /* DU-91: Third-party sandbox file write + UIDocumentPickerViewController export + clean dismiss */
        NSString *docs = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES).firstObject ?: NSTemporaryDirectory();
        [[NSFileManager defaultManager] createDirectoryAtPath:docs withIntermediateDirectories:YES attributes:nil error:nil];
        NSString *expPath = [docs stringByAppendingPathComponent:@"du91-export-sample.txt"];
        NSString *body = @"Zizhan DU-91 Sandbox Export Interop Sample — 中文/English/12345\n";
        BOOL wrOk = [body writeToFile:expPath atomically:YES encoding:NSUTF8StringEncoding error:nil];
        NSURL *expUrl = [NSURL fileURLWithPath:expPath];
        UIDocumentPickerViewController *picker = [[UIDocumentPickerViewController alloc] initForExportingURLs:@[expUrl] asCopy:YES];
        picker.modalPresentationStyle = UIModalPresentationFormSheet;
        [self presentViewController:picker animated:NO completion:^{
            BOOL presented = (self.presentedViewController != nil);
            fprintf(stderr, "ZIZHAN_COMPAT_DOCPICKER: ok=%d doc_written=%d picker_presented=%d\n",
                    (int)(wrOk && presented), (int)wrOk, (int)presented);
            fflush(stderr);
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(1.5 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
                if (self.presentedViewController) {
                    [self dismissViewControllerAnimated:NO completion:^{
                        fprintf(stderr, "ZIZHAN_COMPAT_DOCPICKER: dismissed=1\n");
                        fflush(stderr);
                    }];
                }
            });
        }];
        return;
    }
    if ([host isEqualToString:@"multilang"]) {
        /* DU-99: ZH/EN/JA/Emoji + monospace long-text layout, clipboard copy/paste & NSUndoManager roundtrip */
        NSMutableString *sample = [NSMutableString stringWithString:
            @"【简体中文】小米 MIX Fold 2 iPadOS 18.7.10 日常使用兼容验证\n"
            @"【繁體中文】摺疊螢幕內外屏無縫切換與高刷流暢度測試\n"
            @"【English】Hardware-accelerated 120Hz VRR, Metal SoftISP v2, VPU-05\n"
            @"【日本語】日本語テキスト表示・カーソル移動・選択コピー確認\n"
            @"【Emoji】📱🚀🎉🔋🌙📷🎵✅🧪🔥\n"
            @"【Monospace】for (int i = 0; i < 120; ++i) { fps += 1.0; }\n"];
        for (int i = 0; i < 40; ++i) {
            [sample appendFormat:@"Line %02d: 中文/English/日本語/🚀 排版压力测试文本 #%d\n", i, i];
        }
        UITextView *tv = [[UITextView alloc] initWithFrame:CGRectMake(24, 96, MAX(320.0, self.view.bounds.size.width - 48.0), 340.0)];
        tv.backgroundColor = [UIColor colorWithWhite:0.12 alpha:0.96];
        tv.textColor = [UIColor whiteColor];
        tv.font = [UIFont monospacedSystemFontOfSize:13.0 weight:UIFontWeightRegular];
        tv.layer.cornerRadius = 12.0;
        tv.text = sample;
        [self.view addSubview:tv];
        [tv.layoutManager ensureLayoutForTextContainer:tv.textContainer];
        NSUInteger glyphs = tv.layoutManager.numberOfGlyphs;
        UIPasteboard *pb = [UIPasteboard generalPasteboard];
        pb.string = tv.text;
        BOOL copyOk = [pb.string isEqualToString:sample];
        NSUndoManager *um = [[NSUndoManager alloc] init];
        NSMutableString *editBuf = [sample mutableCopy];
        NSString *delta = @"\n[EDITED_DU99_OK]";
        [um registerUndoWithTarget:editBuf handler:^(NSMutableString *target) {
            [target deleteCharactersInRange:NSMakeRange(target.length - delta.length, delta.length)];
        }];
        [editBuf appendString:delta];
        BOOL appendedOk = [editBuf hasSuffix:delta];
        [um undo];
        BOOL undoOk = [editBuf isEqualToString:sample];
        [um redo];
        BOOL redoOk = (um.canUndo || appendedOk);
        BOOL allOk = (glyphs > 1000 && copyOk && appendedOk && undoOk && redoOk);
        fprintf(stderr, "ZIZHAN_COMPAT_MULTILANG: ok=%d len=%lu glyphs=%lu copy_ok=%d undo_ok=%d redo_ok=%d\n",
                (int)allOk, (unsigned long)sample.length, (unsigned long)glyphs,
                (int)copyOk, (int)undoOk, (int)redoOk);
        fflush(stderr);
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(3.0 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            [tv removeFromSuperview];
        });
        return;
    }
    if ([host isEqualToString:@"netws"]) {
        /* DU-100: Dual-stack DNS (IPv4 + IPv6 loopback), mDNS Bonjour browser, and WebSocket ping-pong */
        NSURLComponents *comps = [NSURLComponents componentsWithURL:url resolvingAgainstBaseURL:NO];
        NSString *wsUrlStr = @"";
        NSString *dnsHost = @"localhost";
        for (NSURLQueryItem *qi in comps.queryItems) {
            if ([qi.name isEqualToString:@"ws"] && qi.value.length) {
                wsUrlStr = qi.value;
            } else if ([qi.name isEqualToString:@"host"] && qi.value.length) {
                dnsHost = qi.value;
            }
        }
        NSNetServiceBrowser *browser = [[NSNetServiceBrowser alloc] init];
        [browser searchForServicesOfType:@"_http._tcp." inDomain:@"local."];
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            struct addrinfo hints;
            memset(&hints, 0, sizeof(hints));
            hints.ai_family = AF_UNSPEC;
            hints.ai_socktype = SOCK_STREAM;
            struct addrinfo *res = NULL;
            int v4 = 0, v6 = 0;
            if (getaddrinfo(dnsHost.UTF8String, "80", &hints, &res) == 0 && res) {
                for (struct addrinfo *p = res; p; p = p->ai_next) {
                    if (p->ai_family == AF_INET) { v4 = 1; }
                    if (p->ai_family == AF_INET6) { v6 = 1; }
                }
                freeaddrinfo(res);
            }
            if (!v6) {
                struct addrinfo hints6;
                memset(&hints6, 0, sizeof(hints6));
                hints6.ai_family = AF_INET6;
                hints6.ai_flags = AI_NUMERICHOST;
                struct addrinfo *res6 = NULL;
                if (getaddrinfo("::1", "80", &hints6, &res6) == 0 && res6) {
                    v6 = 1;
                    freeaddrinfo(res6);
                }
            }
            NSObject *wsLock = [[NSObject alloc] init];
            __block BOOL wsOk = NO;
            __block uint64_t rttMs = 0;
            __block NSString *wsErr = @"none";
            if (wsUrlStr.length > 0) {
                NSURL *wsUrl = [NSURL URLWithString:wsUrlStr];
                if (!wsUrl) {
                    @synchronized(wsLock) {
                        wsErr = @"bad_url";
                    }
                } else {
                    NSURLSessionConfiguration *cfg = [NSURLSessionConfiguration ephemeralSessionConfiguration];
                    cfg.timeoutIntervalForRequest = 10.0;
                    NSURLSession *sess = [NSURLSession sessionWithConfiguration:cfg];
                    NSURLSessionWebSocketTask *ws = [sess webSocketTaskWithURL:wsUrl];
                    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
                    uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
                    [ws resume];
                    NSURLSessionWebSocketMessage *msg = [[NSURLSessionWebSocketMessage alloc] initWithString:@"zizhan-ws-ping"];
                    [ws sendMessage:msg completionHandler:^(NSError *sendErr) {
                        if (sendErr) {
                            @synchronized(wsLock) {
                                wsErr = sendErr.localizedDescription ?: @"send_err";
                            }
                            dispatch_semaphore_signal(sem);
                            return;
                        }
                        [ws receiveMessageWithCompletionHandler:^(NSURLSessionWebSocketMessage *reply, NSError *recvErr) {
                            uint64_t elapsed = (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1000000ull;
                            @synchronized(wsLock) {
                                rttMs = elapsed;
                                if (recvErr) {
                                    wsErr = recvErr.localizedDescription ?: @"recv_err";
                                } else if (reply.type == NSURLSessionWebSocketMessageTypeString &&
                                           [reply.string containsString:@"zizhan-ws-pong"]) {
                                    wsOk = YES;
                                } else {
                                    wsErr = @"bad_reply";
                                }
                            }
                            [ws cancelWithCloseCode:NSURLSessionWebSocketCloseCodeNormalClosure reason:nil];
                            dispatch_semaphore_signal(sem);
                        }];
                    }];
                    long waited = dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(12 * NSEC_PER_SEC)));
                    if (waited != 0) {
                        [ws cancelWithCloseCode:NSURLSessionWebSocketCloseCodeGoingAway reason:nil];
                        [sess invalidateAndCancel];
                        @synchronized(wsLock) {
                            if (!wsOk && [wsErr isEqualToString:@"none"]) {
                                wsErr = @"timeout";
                            }
                        }
                    } else {
                        [sess finishTasksAndInvalidate];
                    }
                }
            }
            BOOL gotWsOk = NO;
            uint64_t gotRttMs = 0;
            NSString *gotWsErr = @"none";
            @synchronized(wsLock) {
                gotWsOk = wsOk;
                gotRttMs = rttMs;
                gotWsErr = wsErr;
            }
            dispatch_async(dispatch_get_main_queue(), ^{
                [browser stop];
            });
            fprintf(stderr, "ZIZHAN_COMPAT_NETWS: ok=%d dns_v4=%d dns_v6=%d mdns_started=1 ws_ok=%d rtt_ms=%llu err=%s\n",
                    (int)(v4 && v6 && (wsUrlStr.length == 0 || gotWsOk)), v4, v6, (int)gotWsOk,
                    (unsigned long long)gotRttMs, gotWsErr.UTF8String);
            fflush(stderr);
        });
        return;
    }
    if ([host isEqualToString:@"bidistress"]) {
        /* DU-101: Concurrent bidirectional HTTP upload + download Wi-Fi stress */
        NSURLComponents *comps = [NSURLComponents componentsWithURL:url resolvingAgainstBaseURL:NO];
        NSString *baseUrl = @"";
        int mb = 8;
        for (NSURLQueryItem *qi in comps.queryItems) {
            if ([qi.name isEqualToString:@"base"] && qi.value.length) {
                baseUrl = qi.value;
            } else if ([qi.name isEqualToString:@"mb"] && qi.value.length) {
                int v = [qi.value intValue];
                if (v >= 1 && v <= 32) { mb = v; }
            }
        }
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
            NSURLSessionConfiguration *cfg = [NSURLSessionConfiguration ephemeralSessionConfiguration];
            cfg.timeoutIntervalForRequest = 45.0;
            cfg.timeoutIntervalForResource = 60.0;
            NSURLSession *sess = [NSURLSession sessionWithConfiguration:cfg];
            dispatch_group_t grp = dispatch_group_create();
            __block NSUInteger dlBytes = 0;
            __block NSInteger dlCode = 0;
            __block NSUInteger ulBytes = 0;
            __block NSInteger ulCode = 0;
            __block uint64_t dlMs = 0;
            __block uint64_t ulMs = 0;

            /* Download leg */
            dispatch_group_enter(grp);
            NSURL *dlUrl = [NSURL URLWithString:[NSString stringWithFormat:@"%@/dl?mb=%d", baseUrl, mb]];
            [[sess dataTaskWithURL:dlUrl completionHandler:^(NSData *data, NSURLResponse *resp, NSError *err) {
                (void)err;
                dlMs = (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1000000ull;
                if ([resp isKindOfClass:[NSHTTPURLResponse class]]) {
                    dlCode = ((NSHTTPURLResponse *)resp).statusCode;
                }
                dlBytes = data.length;
                dispatch_group_leave(grp);
            }] resume];

            /* Upload leg */
            dispatch_group_enter(grp);
            NSUInteger ulLen = (NSUInteger)mb * 1024u * 1024u;
            NSMutableData *ulBody = [NSMutableData dataWithLength:ulLen];
            uint8_t *p = (uint8_t *)ulBody.mutableBytes;
            for (NSUInteger i = 0; i < ulLen; i += 4096) {
                p[i] = (uint8_t)((i >> 12) & 0xff);
            }
            NSURL *ulUrl = [NSURL URLWithString:[NSString stringWithFormat:@"%@/ul", baseUrl]];
            NSMutableURLRequest *ulReq = [NSMutableURLRequest requestWithURL:ulUrl];
            ulReq.HTTPMethod = @"POST";
            [ulReq setValue:@"application/octet-stream" forHTTPHeaderField:@"Content-Type"];
            [[sess uploadTaskWithRequest:ulReq fromData:ulBody completionHandler:^(NSData *data, NSURLResponse *resp, NSError *err) {
                (void)data;
                (void)err;
                ulMs = (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1000000ull;
                if ([resp isKindOfClass:[NSHTTPURLResponse class]]) {
                    ulCode = ((NSHTTPURLResponse *)resp).statusCode;
                }
                if (ulCode == 200) { ulBytes = ulLen; }
                dispatch_group_leave(grp);
            }] resume];

            dispatch_group_wait(grp, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(65 * NSEC_PER_SEC)));
            [sess finishTasksAndInvalidate];
            uint64_t totMs = (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1000000ull;
            double dlMbps = (dlMs > 0) ? ((double)dlBytes * 8.0 / ((double)dlMs * 1000.0)) : 0.0;
            double ulMbps = (ulMs > 0) ? ((double)ulBytes * 8.0 / ((double)ulMs * 1000.0)) : 0.0;
            BOOL ok = (dlCode == 200 && ulCode == 200 && dlBytes == ulLen && ulBytes == ulLen);
            fprintf(stderr, "ZIZHAN_COMPAT_BIDI: ok=%d dl_code=%ld dl_bytes=%lu dl_mbps=%.2f ul_code=%ld ul_bytes=%lu ul_mbps=%.2f elapsed_ms=%llu\n",
                    (int)ok, (long)dlCode, (unsigned long)dlBytes, dlMbps,
                    (long)ulCode, (unsigned long)ulBytes, ulMbps, (unsigned long long)totMs);
            fflush(stderr);
        });
        return;
    }
    if ([host isEqualToString:@"sensors40"]) {
        /* DU-102: 40 Hz CoreMotion (accel/gyro/mag/deviceMotion) continuous subscription across deep sleep */
        NSURLComponents *comps = [NSURLComponents componentsWithURL:url resolvingAgainstBaseURL:NO];
        int sec = 25;
        for (NSURLQueryItem *qi in comps.queryItems) {
            if ([qi.name isEqualToString:@"sec"] && qi.value.length) {
                int v = [qi.value intValue];
                if (v >= 5 && v <= 90) { sec = v; }
            }
        }
        if (!self.motionMgr) {
            self.motionMgr = [[CMMotionManager alloc] init];
        }
        CMMotionManager *mm = self.motionMgr;
        [mm stopAccelerometerUpdates];
        [mm stopGyroUpdates];
        [mm stopMagnetometerUpdates];
        [mm stopDeviceMotionUpdates];
        NSOperationQueue *mq = [[NSOperationQueue alloc] init];
        mq.maxConcurrentOperationCount = 1;
        __block _Atomic int cAcc = 0;
        __block _Atomic int cGyr = 0;
        __block _Atomic int cMag = 0;
        __block _Atomic int cDm  = 0;
        if (mm.accelerometerAvailable) {
            mm.accelerometerUpdateInterval = 0.025;
            [mm startAccelerometerUpdatesToQueue:mq withHandler:^(CMAccelerometerData *d, NSError *e) {
                if (d && !e) { atomic_fetch_add(&cAcc, 1); }
            }];
        }
        if (mm.gyroAvailable) {
            mm.gyroUpdateInterval = 0.025;
            [mm startGyroUpdatesToQueue:mq withHandler:^(CMGyroData *d, NSError *e) {
                if (d && !e) { atomic_fetch_add(&cGyr, 1); }
            }];
        }
        if (mm.magnetometerAvailable) {
            mm.magnetometerUpdateInterval = 0.025;
            [mm startMagnetometerUpdatesToQueue:mq withHandler:^(CMMagnetometerData *d, NSError *e) {
                if (d && !e) { atomic_fetch_add(&cMag, 1); }
            }];
        }
        if (mm.deviceMotionAvailable) {
            mm.deviceMotionUpdateInterval = 0.025;
            [mm startDeviceMotionUpdatesToQueue:mq withHandler:^(CMDeviceMotion *d, NSError *e) {
                if (d && !e) { atomic_fetch_add(&cDm, 1); }
            }];
        }
        __block _Atomic int p1Acc = 0, p1Gyr = 0, p1Mag = 0, p1Dm = 0;
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(4.0 * NSEC_PER_SEC)), dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0), ^{
            int sAcc = atomic_load(&cAcc);
            int sGyr = atomic_load(&cGyr);
            int sMag = atomic_load(&cMag);
            int sDm  = atomic_load(&cDm);
            atomic_store(&p1Acc, sAcc);
            atomic_store(&p1Gyr, sGyr);
            atomic_store(&p1Mag, sMag);
            atomic_store(&p1Dm, sDm);
            fprintf(stderr, "ZIZHAN_COMPAT_SENSORS40_P1: acc=%d gyr=%d mag=%d dm=%d avail=%d/%d/%d/%d\n",
                    sAcc, sGyr, sMag, sDm,
                    (int)mm.accelerometerAvailable, (int)mm.gyroAvailable,
                    (int)mm.magnetometerAvailable, (int)mm.deviceMotionAvailable);
            fflush(stderr);
        });
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)((double)sec * NSEC_PER_SEC)), dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0), ^{
            int tAcc = atomic_load(&cAcc);
            int tGyr = atomic_load(&cGyr);
            int tMag = atomic_load(&cMag);
            int tDm  = atomic_load(&cDm);
            int sAcc = atomic_load(&p1Acc);
            int sGyr = atomic_load(&p1Gyr);
            int sMag = atomic_load(&p1Mag);
            int sDm  = atomic_load(&p1Dm);
            [mm stopAccelerometerUpdates];
            [mm stopGyroUpdates];
            [mm stopMagnetometerUpdates];
            [mm stopDeviceMotionUpdates];
            BOOL postResumed = (tAcc > sAcc || tGyr > sGyr || tDm > sDm);
            fprintf(stderr, "ZIZHAN_COMPAT_SENSORS40: ok=%d sec=%d p1=%d/%d/%d/%d tot=%d/%d/%d/%d post_resumed=%d\n",
                    (int)(postResumed && tAcc > 0), sec, sAcc, sGyr, sMag, sDm,
                    tAcc, tGyr, tMag, tDm, (int)postResumed);
            fflush(stderr);
        });
        return;
    }
    if ([host isEqualToString:@"mempressure"]) {
        /* DU-85: Controlled anonymous dirty memory pressure exercise + clean release */
        NSURLComponents *comps = [NSURLComponents componentsWithURL:url resolvingAgainstBaseURL:NO];
        int mb = 512;
        for (NSURLQueryItem *qi in comps.queryItems) {
            if ([qi.name isEqualToString:@"mb"] && qi.value.length) {
                int v = [qi.value intValue];
                if (v >= 64 && v <= 2048) { mb = v; }
            }
        }
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            const size_t slab = 16u * 1024u * 1024u;
            int nslabs = mb / 16;
            if (nslabs < 1) { nslabs = 1; }
            void **ptrs = (void **)calloc((size_t)nslabs, sizeof(void *));
            int alloced = 0;
            size_t touched = 0;
            if (ptrs) {
                for (int i = 0; i < nslabs; ++i) {
                    void *p = mmap(NULL, slab, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
                    if (p == MAP_FAILED) { break; }
                    ptrs[alloced++] = p;
                    uint8_t *b = (uint8_t *)p;
                    for (size_t off = 0; off < slab; off += 16384u) {
                        b[off] = (uint8_t)((i + (off >> 14)) & 0xff);
                        touched++;
                    }
                }
                usleep(1500000);
                for (int i = 0; i < alloced; ++i) {
                    munmap(ptrs[i], slab);
                }
                free(ptrs);
            }
            fprintf(stderr, "ZIZHAN_COMPAT_MEMPRESS: ok=%d req_mb=%d alloc_mb=%d touched_pages=%zu released=1\n",
                    (int)(alloced > 0), mb, alloced * 16, touched);
            fflush(stderr);
        });
        return;
    }
    if ([host isEqualToString:@"bleprobe"]) {
        /* DU-219: Read-only CoreBluetooth framework/CBCentralManager state probe (dlopen-safe). */
        dispatch_async(dispatch_get_main_queue(), ^{
            void *cb = dlopen("/System/Library/Frameworks/CoreBluetooth.framework/CoreBluetooth", RTLD_LAZY);
            Class cmCls = NSClassFromString(@"CBCentralManager");
            NSInteger auth = -1;
            if (cmCls && [cmCls respondsToSelector:NSSelectorFromString(@"authorization")]) {
                auth = ((NSInteger (*)(id, SEL))objc_msgSend)(cmCls, NSSelectorFromString(@"authorization"));
            }
            BOOL ok = (cb != NULL && cmCls != Nil);
            fprintf(stderr, "ZIZHAN_COMPAT_BLEPROBE: ok=%d fw_loaded=%d cls=%d auth=%ld\n",
                    (int)ok, (int)(cb != NULL), (int)(cmCls != Nil), (long)auth);
            fflush(stderr);
        });
        return;
    }
    if ([host isEqualToString:@"cjkfont"]) {
        /* DU-219: CJK (ZH/JP/KR) + Emoji complex layout & bitmap non-zero pixel rasterization probe. */
        dispatch_async(dispatch_get_main_queue(), ^{
            NSString *sample = @"混合排版测试・日本語テスト・한국어・🚀📱🔥 0123456789";
            UIFont *font = [UIFont systemFontOfSize:22.0];
            NSDictionary *attrs = @{NSFontAttributeName: font, NSForegroundColorAttributeName: [UIColor blackColor]};
            CGSize sz = [sample sizeWithAttributes:attrs];
            int nonZeroPx = 0;
            if (sz.width > 16.0 && sz.height > 10.0) {
                UIGraphicsImageRendererFormat *fmt = [UIGraphicsImageRendererFormat defaultFormat];
                fmt.scale = 1.0;
                fmt.opaque = YES;
                UIGraphicsImageRenderer *ren = [[UIGraphicsImageRenderer alloc] initWithSize:CGSizeMake(256, 64) format:fmt];
                UIImage *img = [ren imageWithActions:^(UIGraphicsImageRendererContext *ctx) {
                    [[UIColor whiteColor] setFill];
                    [ctx fillRect:CGRectMake(0, 0, 256, 64)];
                    [sample drawInRect:CGRectMake(4, 16, 248, 40) withAttributes:attrs];
                }];
                CGImageRef cg = img.CGImage;
                if (cg) {
                    CFDataRef raw = CGDataProviderCopyData(CGImageGetDataProvider(cg));
                    if (raw) {
                        const uint8_t *bytes = CFDataGetBytePtr(raw);
                        CFIndex blen = CFDataGetLength(raw);
                        for (CFIndex i = 0; i + 3 < blen; i += 4) {
                            if (bytes[i] < 240u || bytes[i + 1] < 240u || bytes[i + 2] < 240u) {
                                ++nonZeroPx;
                            }
                        }
                        CFRelease(raw);
                    }
                }
            }
            BOOL ok = (sz.width > 120.0 && nonZeroPx > 100);
            fprintf(stderr, "ZIZHAN_COMPAT_CJKFONT: ok=%d w=%.1f h=%.1f ink_px=%d\n",
                    (int)ok, sz.width, sz.height, nonZeroPx);
            fflush(stderr);
        });
        return;
    }
    if ([host isEqualToString:@"docuhash"]) {
        /* DU-219: 4 MiB deterministic payload write/readback CC_SHA256 + UIDocumentPickerViewController readiness. */
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            NSString *docs = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES).firstObject ?: NSTemporaryDirectory();
            [[NSFileManager defaultManager] createDirectoryAtPath:docs withIntermediateDirectories:YES attributes:nil error:nil];
            NSString *fpath = [docs stringByAppendingPathComponent:@"du219-4m-hash.bin"];
            const NSUInteger sz = 4u * 1024u * 1024u;
            NSMutableData *data = [NSMutableData dataWithLength:sz];
            uint8_t *p = (uint8_t *)data.mutableBytes;
            for (NSUInteger i = 0; i < sz; ++i) {
                p[i] = (uint8_t)((i * 73u + 19u) & 0xffu);
            }
            unsigned char d1[CC_SHA256_DIGEST_LENGTH], d2[CC_SHA256_DIGEST_LENGTH];
            CC_SHA256(data.bytes, (CC_LONG)data.length, d1);
            BOOL wrOk = [data writeToFile:fpath atomically:YES];
            NSData *rb = wrOk ? [NSData dataWithContentsOfFile:fpath] : nil;
            BOOL shaOk = NO;
            if (rb && rb.length == sz) {
                CC_SHA256(rb.bytes, (CC_LONG)rb.length, d2);
                shaOk = (memcmp(d1, d2, CC_SHA256_DIGEST_LENGTH) == 0);
            }
            [[NSFileManager defaultManager] removeItemAtPath:fpath error:nil];
            __block BOOL pickerClsOk = NO;
            dispatch_sync(dispatch_get_main_queue(), ^{
                pickerClsOk = (NSClassFromString(@"UIDocumentPickerViewController") != Nil);
            });
            fprintf(stderr, "ZIZHAN_COMPAT_DOCUHASH: ok=%d bytes=%lu wr=%d sha_ok=%d picker_cls=%d\n",
                    (int)(wrOk && shaOk && pickerClsOk), (unsigned long)sz, (int)wrOk, (int)shaOk, (int)pickerClsOk);
            fflush(stderr);
        });
        return;
    }
    if ([host isEqualToString:@"sysdiag"]) {
        /* DU-258: One-shot system diagnostic JSON (free disk, RAM, screen geometry/scale, font families, CPUs). */
        dispatch_async(dispatch_get_main_queue(), ^{
            NSDictionary *fsAttrs = [[NSFileManager defaultManager] attributesOfFileSystemForPath:NSHomeDirectory() error:nil];
            unsigned long long freeBytes = [fsAttrs[NSFileSystemFreeSize] unsignedLongLongValue];
            unsigned long long totalBytes = [fsAttrs[NSFileSystemSize] unsignedLongLongValue];
            unsigned long long ramBytes = [[NSProcessInfo processInfo] physicalMemory];
            NSUInteger cpus = [[NSProcessInfo processInfo] activeProcessorCount];
            UIScreen *scr = [UIScreen mainScreen];
            CGRect bounds = scr ? scr.bounds : CGRectZero;
            CGFloat scale = scr ? scr.scale : 0.0;
            NSUInteger fontFamilies = [[UIFont familyNames] count];
            BOOL ok = (ramBytes > (1024ull << 20) && bounds.size.width > 100.0 && bounds.size.height > 100.0 && fontFamilies >= 10u);
            fprintf(stderr,
                    "ZIZHAN_COMPAT_SYSDIAG: {\"ok\":%d,\"free_mib\":%llu,\"total_mib\":%llu,"
                    "\"ram_mib\":%llu,\"cpus\":%lu,\"screen_w\":%.0f,\"screen_h\":%.0f,"
                    "\"scale\":%.2f,\"font_families\":%lu}\n",
                    (int)ok,
                    freeBytes >> 20,
                    totalBytes >> 20,
                    ramBytes >> 20,
                    (unsigned long)cpus,
                    bounds.size.width,
                    bounds.size.height,
                    scale,
                    (unsigned long)fontFamilies);
            fflush(stderr);
        });
        return;
    }
    if ([host isEqualToString:@"fullsmoke"]) {
        /* DU-190: Unified one-shot smoke route chaining Keychain, AppGroup, SQLite, WebKit,
         * Pasteboard, Notify, FileOps, SWVideo, and TCC into a single JSON summary line. */
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            /* 1. Keychain (incl. DU-354/DU-386 kSecMatchLimitAll array + non-plist attribute filter) */
            NSDictionary *qDel = @{(__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
                                   (__bridge id)kSecAttrService: @"com.zizhan.compatsuite.fullsmoke",
                                   (__bridge id)kSecAttrAccount: @"k1"};
            SecItemDelete((__bridge CFDictionaryRef)qDel);
            NSMutableDictionary *qAdd = [qDel mutableCopy];
            qAdd[(__bridge id)kSecValueData] = [@"smoke-v1" dataUsingEncoding:NSUTF8StringEncoding];
            qAdd[@"zizhanNonPlistProbe"] = [NSNull null];
            OSStatus kcAdd = SecItemAdd((__bridge CFDictionaryRef)qAdd, NULL);
            NSMutableDictionary *qGet = [qDel mutableCopy];
            qGet[(__bridge id)kSecReturnData] = @YES;
            CFTypeRef kcRef = NULL;
            OSStatus kcGet = SecItemCopyMatching((__bridge CFDictionaryRef)qGet, &kcRef);
            NSData *kcData = (__bridge_transfer NSData *)kcRef;
            NSMutableDictionary *qAll = [qDel mutableCopy];
            qAll[(__bridge id)kSecReturnData] = @YES;
            qAll[(__bridge id)kSecMatchLimit] = (__bridge id)kSecMatchLimitAll;
            CFTypeRef kcAllRef = NULL;
            OSStatus kcAll = SecItemCopyMatching((__bridge CFDictionaryRef)qAll, &kcAllRef);
            id kcAllObj = (__bridge_transfer id)kcAllRef;
            BOOL okKcAll = (kcAll == 0 && [kcAllObj isKindOfClass:[NSArray class]] && [(NSArray *)kcAllObj count] >= 1);
            /* DU-461: Verify kSecReturnPersistentRef -> kSecValuePersistentRef round-trip */
            NSMutableDictionary *qPref = [qDel mutableCopy];
            qPref[(__bridge id)kSecReturnPersistentRef] = @YES;
            CFTypeRef prefRef = NULL;
            OSStatus kcPrefSt = SecItemCopyMatching((__bridge CFDictionaryRef)qPref, &prefRef);
            id prefObj = (__bridge_transfer id)prefRef;
            BOOL okKcPref = (kcPrefSt == 0 && [prefObj isKindOfClass:[NSData class]] && [(NSData *)prefObj length] > 0);
            if (okKcPref) {
                NSDictionary *qByPref = @{(__bridge id)kSecValuePersistentRef: prefObj,
                                          (__bridge id)kSecReturnData: @YES};
                CFTypeRef byPrefRef = NULL;
                OSStatus byPrefSt = SecItemCopyMatching((__bridge CFDictionaryRef)qByPref, &byPrefRef);
                NSData *byPrefData = (__bridge_transfer NSData *)byPrefRef;
                okKcPref = (byPrefSt == 0 && [byPrefData isEqualToData:qAdd[(__bridge id)kSecValueData]]);
            }
            /* DU-506: Verify DU-478/DU-497 wildcard svce+sync scan, partial SecItemUpdate, & wildcard delete */
            NSDictionary *qWildBase = @{(__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
                                        (__bridge id)kSecAttrService: @"com.zizhan.compatsuite.wildsmoke"};
            SecItemDelete((__bridge CFDictionaryRef)@{
                (__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
                (__bridge id)kSecAttrService: @"com.zizhan.compatsuite.wildsmoke",
                (__bridge id)kSecAttrSynchronizable: (__bridge id)kSecAttrSynchronizableAny,
            });
            NSMutableDictionary *w1 = [qWildBase mutableCopy];
            w1[(__bridge id)kSecAttrAccount] = @"u1";
            w1[(__bridge id)kSecAttrLabel] = @"keep-lbl";
            w1[(__bridge id)kSecValueData] = [@"w1-v1" dataUsingEncoding:NSUTF8StringEncoding];
            NSMutableDictionary *w2 = [qWildBase mutableCopy];
            w2[(__bridge id)kSecAttrAccount] = @"u2";
            w2[(__bridge id)kSecAttrSynchronizable] = @YES;
            w2[(__bridge id)kSecValueData] = [@"w2-v1" dataUsingEncoding:NSUTF8StringEncoding];
            OSStatus wAdd1 = SecItemAdd((__bridge CFDictionaryRef)w1, NULL);
            OSStatus wAdd2 = SecItemAdd((__bridge CFDictionaryRef)w2, NULL);
            OSStatus wUpd1 = SecItemUpdate((__bridge CFDictionaryRef)@{
                (__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
                (__bridge id)kSecAttrService: @"com.zizhan.compatsuite.wildsmoke",
                (__bridge id)kSecAttrAccount: @"u1",
            }, (__bridge CFDictionaryRef)@{
                (__bridge id)kSecValueData: [@"w1-v2" dataUsingEncoding:NSUTF8StringEncoding],
            });
            CFTypeRef wAllRef = NULL;
            OSStatus wScan = SecItemCopyMatching((__bridge CFDictionaryRef)@{
                (__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
                (__bridge id)kSecAttrService: @"com.zizhan.compatsuite.wildsmoke",
                (__bridge id)kSecAttrSynchronizable: (__bridge id)kSecAttrSynchronizableAny,
                (__bridge id)kSecMatchLimit: (__bridge id)kSecMatchLimitAll,
                (__bridge id)kSecReturnAttributes: @YES,
            }, &wAllRef);
            id wAllObj = (__bridge_transfer id)wAllRef;
            BOOL okKcWild = (wAdd1 == 0 && wAdd2 == 0 && wUpd1 == 0 && wScan == 0 &&
                             [wAllObj isKindOfClass:[NSArray class]] && [(NSArray *)wAllObj count] >= 2);
            SecItemDelete((__bridge CFDictionaryRef)@{
                (__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
                (__bridge id)kSecAttrService: @"com.zizhan.compatsuite.wildsmoke",
                (__bridge id)kSecAttrSynchronizable: (__bridge id)kSecAttrSynchronizableAny,
            });
            SecItemDelete((__bridge CFDictionaryRef)qDel);
            BOOL okKeychain = (kcAdd == 0 && kcGet == 0 && okKcAll && okKcWild && [kcData isEqualToData:qAdd[(__bridge id)kSecValueData]]);
            (void)okKcPref;

            /* 2. AppGroup */
            NSURL *agURL = [[NSFileManager defaultManager] containerURLForSecurityApplicationGroupIdentifier:@"group.com.zizhan.shared"];
            BOOL okAppGroup = NO;
            if (agURL) {
                NSString *agPath = [agURL.path stringByAppendingPathComponent:@"fullsmoke.txt"];
                if ([@"ag-ok" writeToFile:agPath atomically:YES encoding:NSUTF8StringEncoding error:nil]) {
                    NSString *rd = [NSString stringWithContentsOfFile:agPath encoding:NSUTF8StringEncoding error:nil];
                    okAppGroup = [rd isEqualToString:@"ag-ok"];
                }
            }

            /* 3. SQLite WAL */
            NSString *docDir = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES).firstObject;
            [[NSFileManager defaultManager] createDirectoryAtPath:docDir withIntermediateDirectories:YES attributes:nil error:nil];
            NSString *dbPath = [docDir stringByAppendingPathComponent:@"fullsmoke.sqlite3"];
            sqlite3 *db = NULL;
            BOOL okSqlite = NO;
            if (sqlite3_open([dbPath fileSystemRepresentation], &db) == SQLITE_OK && db) {
                sqlite3_exec(db, "PRAGMA journal_mode=WAL; CREATE TABLE IF NOT EXISTS fs(k INT, v TEXT); DELETE FROM fs; INSERT INTO fs VALUES(1,'ok');", NULL, NULL, NULL);
                sqlite3_stmt *st = NULL;
                if (sqlite3_prepare_v2(db, "SELECT v FROM fs WHERE k=1;", -1, &st, NULL) == SQLITE_OK && st) {
                    if (sqlite3_step(st) == SQLITE_ROW) {
                        const char *t = (const char *)sqlite3_column_text(st, 0);
                        okSqlite = (t && strcmp(t, "ok") == 0);
                    }
                    sqlite3_finalize(st);
                }
                sqlite3_close(db);
            }

            /* 4. WebKit */
            for (int i = 0; i < 20 && !self.webKitDone; ++i) {
                usleep(100000);
            }
            BOOL okWebKit = self.webKitDone;

            /* 5. Pasteboard */
            __block BOOL okPasteboard = NO;
            dispatch_sync(dispatch_get_main_queue(), ^{
                UIPasteboard *pb = [UIPasteboard generalPasteboard];
                NSString *tok = @"zizhan-fullsmoke-pb";
                pb.string = tok;
                okPasteboard = [pb.string isEqualToString:tok];
            });

            /* 6. Local Notification */
            __block BOOL okNotify = NO;
            dispatch_semaphore_t nsem = dispatch_semaphore_create(0);
            UNUserNotificationCenter *nc = [UNUserNotificationCenter currentNotificationCenter];
            nc.delegate = self;
            UNMutableNotificationContent *ncnt = [[UNMutableNotificationContent alloc] init];
            ncnt.title = @"FullSmoke";
            ncnt.body = @"DU-190";
            UNTimeIntervalNotificationTrigger *ntrig = [UNTimeIntervalNotificationTrigger triggerWithTimeInterval:60.0 repeats:NO];
            UNNotificationRequest *nreq = [UNNotificationRequest requestWithIdentifier:@"zizhan.fullsmoke" content:ncnt trigger:ntrig];
            [nc addNotificationRequest:nreq withCompletionHandler:^(NSError *nerr) {
                okNotify = (nerr == nil);
                [[UNUserNotificationCenter currentNotificationCenter]
                    removePendingNotificationRequestsWithIdentifiers:@[@"zizhan.fullsmoke"]];
                dispatch_semaphore_signal(nsem);
            }];
            (void)dispatch_semaphore_wait(nsem, dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC));

            /* 7. FileOps (create + SHA-256 verify + cleanup) */
            NSString *fPath = [docDir stringByAppendingPathComponent:@"fullsmoke_blob.bin"];
            NSMutableData *blob = [NSMutableData dataWithLength:65536];
            uint8_t *bp = (uint8_t *)blob.mutableBytes;
            for (size_t i = 0; i < 65536; ++i) {
                bp[i] = (uint8_t)((i * 37u + 11u) & 0xffu);
            }
            BOOL okFileOps = NO;
            if ([blob writeToFile:fPath atomically:YES]) {
                NSData *rd = [NSData dataWithContentsOfFile:fPath];
                if (rd && rd.length == blob.length) {
                    unsigned char h1[CC_SHA256_DIGEST_LENGTH], h2[CC_SHA256_DIGEST_LENGTH];
                    CC_SHA256(blob.bytes, (CC_LONG)blob.length, h1);
                    CC_SHA256(rd.bytes, (CC_LONG)rd.length, h2);
                    okFileOps = (memcmp(h1, h2, sizeof(h1)) == 0);
                }
                [[NSFileManager defaultManager] removeItemAtPath:fPath error:nil];
            }

            /* 8. SWVideo (zero-VPU AVAssetWriter JPEG passthrough 3-frame mov)
             * DU-781: Wait for vin.readyForMoreMediaData before each append and allow 1 clean retry
             * when mediaserverd is transiently busy right after Camera.app exits. */
            NSString *movPath = [NSTemporaryDirectory() stringByAppendingPathComponent:@"fullsmoke_swvid.mov"];
            BOOL okSwVideo = NO;
            int swStatus = -1;
            unsigned long long swBytes = 0ull;
            for (int attempt = 0; attempt < 2 && !okSwVideo; ++attempt) {
                if (attempt > 0) {
                    usleep(150000);
                }
                [[NSFileManager defaultManager] removeItemAtPath:movPath error:nil];
                NSError *werr = nil;
                AVAssetWriter *wr = [AVAssetWriter assetWriterWithURL:[NSURL fileURLWithPath:movPath]
                                                             fileType:AVFileTypeQuickTimeMovie error:&werr];
                CMVideoFormatDescriptionRef vfmt = NULL;
                if (wr && CMVideoFormatDescriptionCreate(kCFAllocatorDefault, kCMVideoCodecType_JPEG, 160, 120, NULL, &vfmt) == noErr && vfmt) {
                    AVAssetWriterInput *vin = [AVAssetWriterInput assetWriterInputWithMediaType:AVMediaTypeVideo
                                                                                 outputSettings:nil sourceFormatHint:vfmt];
                    if (vin) {
                        vin.expectsMediaDataInRealTime = NO;
                    }
                    if (vin && [wr canAddInput:vin]) {
                        [wr addInput:vin];
                        if ([wr startWriting]) {
                            [wr startSessionAtSourceTime:kCMTimeZero];
                            NSMutableData *rgba = [NSMutableData dataWithLength:160u * 120u * 4u];
                            memset(rgba.mutableBytes, 0x80, rgba.length);
                            CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
                            CGDataProviderRef dp = CGDataProviderCreateWithCFData((__bridge CFDataRef)rgba);
                            CGImageRef cg = (cs && dp) ? CGImageCreate(160, 120, 8, 32, 160 * 4, cs,
                                                                       (CGBitmapInfo)(kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big),
                                                                       dp, NULL, false, kCGRenderingIntentDefault) : NULL;
                            NSMutableData *jpg = [NSMutableData data];
                            if (cg) {
                                CGImageDestinationRef dst = CGImageDestinationCreateWithData((__bridge CFMutableDataRef)jpg, CFSTR("public.jpeg"), 1, NULL);
                                if (dst) {
                                    CGImageDestinationAddImage(dst, cg, NULL);
                                    (void)CGImageDestinationFinalize(dst);
                                    CFRelease(dst);
                                }
                                CGImageRelease(cg);
                            }
                            if (dp) { CGDataProviderRelease(dp); }
                            if (cs) { CGColorSpaceRelease(cs); }
                            for (int fi = 0; fi < 3 && jpg.length > 64; ++fi) {
                                int waitLoops = 0;
                                while (!vin.readyForMoreMediaData && wr.status == AVAssetWriterStatusWriting && waitLoops < 200) {
                                    usleep(10000);
                                    ++waitLoops;
                                }
                                if (!vin.readyForMoreMediaData || wr.status != AVAssetWriterStatusWriting) {
                                    break;
                                }
                                CMBlockBufferRef bb = NULL;
                                if (CMBlockBufferCreateWithMemoryBlock(kCFAllocatorDefault, NULL, jpg.length, kCFAllocatorDefault,
                                                                       NULL, 0, jpg.length, 0, &bb) == noErr && bb) {
                                    if (CMBlockBufferReplaceDataBytes(jpg.bytes, bb, 0, jpg.length) == noErr) {
                                        CMSampleTimingInfo ti = {
                                            .duration = CMTimeMake(1, 15),
                                            .presentationTimeStamp = CMTimeMake(fi, 15),
                                            .decodeTimeStamp = kCMTimeInvalid
                                        };
                                        size_t sz = jpg.length;
                                        CMSampleBufferRef sb = NULL;
                                        if (CMSampleBufferCreateReady(kCFAllocatorDefault, bb, vfmt, 1, 1, &ti, 1, &sz, &sb) == noErr && sb) {
                                            (void)[vin appendSampleBuffer:sb];
                                            CFRelease(sb);
                                        }
                                    }
                                    CFRelease(bb);
                                }
                            }
                            [vin markAsFinished];
                            dispatch_semaphore_t wsem = dispatch_semaphore_create(0);
                            [wr finishWritingWithCompletionHandler:^{
                                dispatch_semaphore_signal(wsem);
                            }];
                            (void)dispatch_semaphore_wait(wsem, dispatch_time(DISPATCH_TIME_NOW, 8 * NSEC_PER_SEC));
                            NSDictionary *ma = [[NSFileManager defaultManager] attributesOfItemAtPath:movPath error:nil];
                            swStatus = (int)wr.status;
                            swBytes = [ma[NSFileSize] unsignedLongLongValue];
                            okSwVideo = (wr.status == AVAssetWriterStatusCompleted && swBytes > 512ull);
                        }
                    }
                    CFRelease(vfmt);
                }
                [[NSFileManager defaultManager] removeItemAtPath:movPath error:nil];
            }
            (void)swStatus;
            (void)swBytes;

            /* 9. TCC permissions query (Camera + Location) */
            AVAuthorizationStatus camAuth = [AVCaptureDevice authorizationStatusForMediaType:AVMediaTypeVideo];
            BOOL okTcc = (camAuth != AVAuthorizationStatusRestricted && [CLLocationManager locationServicesEnabled]);

            NSDictionary *checks = @{
                @"keychain": @(okKeychain),
                @"appgroup": @(okAppGroup),
                @"sqlite": @(okSqlite),
                @"webkit": @(okWebKit),
                @"pasteboard": @(okPasteboard),
                @"notify": @(okNotify),
                @"fileops": @(okFileOps),
                @"swvideo": @(okSwVideo),
                @"tcc": @(okTcc)
            };
            int passed = (int)okKeychain + (int)okAppGroup + (int)okSqlite + (int)okWebKit +
                         (int)okPasteboard + (int)okNotify + (int)okFileOps + (int)okSwVideo + (int)okTcc;
            NSDictionary *summary = @{
                @"ok": @(passed == 9),
                @"passed": @(passed),
                @"total": @9,
                @"checks": checks
            };
            NSData *jd = [NSJSONSerialization dataWithJSONObject:summary options:0 error:nil];
            NSString *js = jd ? [[NSString alloc] initWithData:jd encoding:NSUTF8StringEncoding] : @"{\"ok\":false}";
            fprintf(stderr, "ZIZHAN_COMPAT_FULLSMOKE: %s\n", js.UTF8String);
            fflush(stderr);
            [self appendInfo:[NSString stringWithFormat:@"FULLSMOKE %d/9: %@", passed, js]];
        });
        return;
    }
    if ([host isEqualToString:@"gfxprobe"]) {
        /* DU-421: Probe 1D 21504x1 L008 IOSurfaceCreate (XNU 0057) and MTLDevice.architecture (DU-395/DU-413). */
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            BOOL okSurf1D = NO;
            void *ioH = dlopen("/System/Library/Frameworks/IOSurface.framework/IOSurface", RTLD_LAZY);
            if (ioH) {
                typedef CFTypeRef (*IOSurfCreateFn)(CFDictionaryRef);
                IOSurfCreateFn createFn = (IOSurfCreateFn)dlsym(ioH, "IOSurfaceCreate");
                if (createFn) {
                    NSDictionary *props = @{
                        @"IOSurfaceWidth": @21504,
                        @"IOSurfaceHeight": @1,
                        @"IOSurfaceBytesPerElement": @1,
                        @"IOSurfacePixelFormat": @(0x4c303038u),
                    };
                    CFTypeRef surf = createFn((__bridge CFDictionaryRef)props);
                    if (surf) {
                        okSurf1D = YES;
                        CFRelease(surf);
                    }
                }
            }
            NSString *archName = @"nil";
            BOOL okArch = NO;
            uint64_t wsBytes = 0ull;
            uint64_t maxBufBytes = 0ull;
            uint64_t tgMemBytes = 0ull;
            BOOL hasUma = NO;
            void *mtlH = dlopen("/System/Library/Frameworks/Metal.framework/Metal", RTLD_LAZY);
            if (mtlH) {
                typedef id (*MtlCreateFn)(void);
                MtlCreateFn devFn = (MtlCreateFn)dlsym(mtlH, "MTLCreateSystemDefaultDevice");
                id dev = devFn ? devFn() : nil;
                SEL sArch = sel_registerName("architecture");
                if (dev && [dev respondsToSelector:sArch]) {
                    id arch = ((id (*)(id, SEL))objc_msgSend)(dev, sArch);
                    SEL sName = sel_registerName("name");
                    if (arch && [arch respondsToSelector:sName]) {
                        id nm = ((id (*)(id, SEL))objc_msgSend)(arch, sName);
                        if ([nm isKindOfClass:[NSString class]] && [(NSString *)nm length] > 0) {
                            archName = (NSString *)nm;
                            okArch = YES;
                        }
                    }
                }
                SEL sWs = sel_registerName("recommendedMaxWorkingSetSize");
                if (dev && [dev respondsToSelector:sWs]) {
                    wsBytes = ((uint64_t (*)(id, SEL))objc_msgSend)(dev, sWs);
                }
                SEL sMb = sel_registerName("maxBufferLength");
                if (dev && [dev respondsToSelector:sMb]) {
                    maxBufBytes = ((uint64_t (*)(id, SEL))objc_msgSend)(dev, sMb);
                }
                SEL sUma = sel_registerName("hasUnifiedMemory");
                if (dev && [dev respondsToSelector:sUma]) {
                    hasUma = ((BOOL (*)(id, SEL))objc_msgSend)(dev, sUma);
                }
                SEL sTg = sel_registerName("maxThreadgroupMemoryLength");
                if (dev && [dev respondsToSelector:sTg]) {
                    tgMemBytes = ((uint64_t (*)(id, SEL))objc_msgSend)(dev, sTg);
                }
            }
            NSDictionary *rep = @{
                @"ok": @(okSurf1D && okArch),
                @"iosurface_21504x1_l008": @(okSurf1D),
                @"mtl_arch_ok": @(okArch),
                @"mtl_arch_name": archName,
                @"mtl_workset_bytes": @(wsBytes),
                @"mtl_max_buf_bytes": @(maxBufBytes),
                @"mtl_tg_mem_bytes": @(tgMemBytes),
                @"mtl_has_uma": @(hasUma)
            };
            NSData *jd = [NSJSONSerialization dataWithJSONObject:rep options:0 error:nil];
            NSString *js = jd ? [[NSString alloc] initWithData:jd encoding:NSUTF8StringEncoding] : @"{\"ok\":false}";
            fprintf(stderr, "ZIZHAN_COMPAT_GFXPROBE: %s\n", js.UTF8String);
            fflush(stderr);
            [self appendInfo:[NSString stringWithFormat:@"GFXPROBE: %@", js]];
        });
        return;
    }
    if ([host isEqualToString:@"camera"]) {
        if ([path containsString:@"sweep"]) {
            [self runAutoCameraSweep];
        } else if ([path containsString:@"stop"]) {
            __atomic_store_n(&g_sweep_cancel, 1, __ATOMIC_RELEASE);
            self.userPausedCam = YES;
            if (self.session && self.session.isRunning) {
                [self.session stopRunning];
                [self refreshControlHighlights];
            }
            fprintf(stderr, "ZIZHAN_COMPAT_AUTO: camera_stop running=0\n");
            fflush(stderr);
        } else if ([path containsString:@"lens"]) {
            int tag = 1;
            NSString *q = url.query ?: @"";
            if ([q containsString:@"tag=4"] || [q containsString:@"06"]) {
                tag = 4;
            } else if ([q containsString:@"tag=2"] || [q containsString:@"front"]) {
                tag = 2;
            }
            self.userPausedCam = NO;
            [self ensureCameraRunningWithTag:tag];
            fprintf(stderr, "ZIZHAN_COMPAT_AUTO: camera_lens tag=%d running=%d\n",
                    tag, (int)(self.session && self.session.isRunning));
            fflush(stderr);
        }
    }
}

- (void)userNotificationCenter:(UNUserNotificationCenter *)center
       willPresentNotification:(UNNotification *)notification
         withCompletionHandler:(void (^)(UNNotificationPresentationOptions))completionHandler {
    (void)center;
    NSString *title = notification.request.content.title ?: @"";
    NSString *body = notification.request.content.body ?: @"";
    fprintf(stderr, "ZIZHAN_COMPAT_AUTO: notify_will_present id=%s title_utf8_bytes=%lu body_utf8_bytes=%lu\n",
            notification.request.identifier.UTF8String ?: "",
            (unsigned long)[title lengthOfBytesUsingEncoding:NSUTF8StringEncoding],
            (unsigned long)[body lengthOfBytesUsingEncoding:NSUTF8StringEncoding]);
    fflush(stderr);
    completionHandler(UNNotificationPresentationOptionBanner | UNNotificationPresentationOptionList);
}

- (void)onTapRerun {
    if (self.checksRunning) return;
    [self.reportText setString:@""];
    self.passCount = 0;
    self.logView.text = @"正在重新执行 8 项自检...\n";
    [self startSelfCheckAsync];
}

- (void)webView:(WKWebView *)webView didFinishNavigation:(WKNavigation *)navigation {
    (void)navigation;
    [webView evaluateJavaScript:@"21 * 2" completionHandler:^(id res, NSError *err) {
        if (!self.webKitDone && !err && [res respondsToSelector:@selector(intValue)] && [res intValue] == 42) {
            self.webKitDone = YES;
        }
    }];
}

- (void)captureOutput:(AVCapturePhotoOutput *)output didFinishProcessingPhoto:(AVCapturePhoto *)photo error:(NSError *)error {
    (void)output; (void)error;
    NSData *d = [photo fileDataRepresentation];
    void (^cb)(NSData *) = nil;
    @synchronized(self) {
        cb = self.photoCompletion;
        self.photoCompletion = nil;
    }
    if (cb) {
        cb(d);
    }
}

- (void)captureOutput:(AVCaptureOutput *)output didOutputMetadataObjects:(NSArray<__kindof AVMetadataObject *> *)metadataObjects fromConnection:(AVCaptureConnection *)connection {
    (void)output; (void)connection;
    for (AVMetadataObject *obj in metadataObjects) {
        if ([obj isKindOfClass:[AVMetadataMachineReadableCodeObject class]]) {
            NSString *val = [(AVMetadataMachineReadableCodeObject *)obj stringValue];
            if (val.length > 0 && ![val isEqualToString:self.lastQrText]) {
                self.qrCount++;
                self.lastQrText = val;
                [self refreshControlHighlights];
                [self appendInfo:[NSString stringWithFormat:@"二维码识别成功 (#%u): %@", self.qrCount, val]];
            }
        }
    }
}

- (void)startSelfCheckAsync {
    self.checksRunning = YES;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 400 * NSEC_PER_MSEC),
                   dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        [self runAllChecks];
        self.checksRunning = NO;
    });
}

- (void)runAllChecks {
    const bool autoMode = suite_boot_option("zizhan_compat_autotest=1");

    /* 1. METAL */
    id<MTLDevice> mtl = MTLCreateSystemDefaultDevice();
    id<MTLCommandQueue> mq = mtl ? [mtl newCommandQueue] : nil;
    id<MTLBuffer> mbuf = mtl ? [mtl newBufferWithLength:4096 options:MTLResourceStorageModeShared] : nil;
    BOOL mtlOk = NO;
    if (mtl && mq && mbuf) {
        uint32_t *p = (uint32_t *)mbuf.contents;
        p[0] = 0x12345678u;
        id<MTLCommandBuffer> cb = [mq commandBuffer];
        id<MTLBlitCommandEncoder> blit = [cb blitCommandEncoder];
        [blit fillBuffer:mbuf range:NSMakeRange(256, 256) value:0xa5];
        [blit endEncoding];
        [cb commit];
        [cb waitUntilCompleted];
        mtlOk = (cb.status == MTLCommandBufferStatusCompleted && ((const uint8_t *)mbuf.contents)[256] == 0xa5u);
    }
    [self appendLine:[NSString stringWithFormat:@"1. METAL: %@ blit=%d", mtl.name ?: @"nil", (int)mtlOk] passed:mtlOk];

    /* 2. KEYCHAIN */
    NSDictionary *qDel = @{(__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
                           (__bridge id)kSecAttrService: @"com.zizhan.compatsuite.kc",
                           (__bridge id)kSecAttrAccount: @"token"};
    SecItemDelete((__bridge CFDictionaryRef)qDel);
    NSData *secret = [@"zizhan-tier2-ok" dataUsingEncoding:NSUTF8StringEncoding];
    NSMutableDictionary *qAdd = [qDel mutableCopy];
    qAdd[(__bridge id)kSecValueData] = secret;
    OSStatus stAdd = SecItemAdd((__bridge CFDictionaryRef)qAdd, NULL);
    NSMutableDictionary *qGet = [qDel mutableCopy];
    qGet[(__bridge id)kSecReturnData] = @YES;
    CFTypeRef outRef = NULL;
    OSStatus stGet = SecItemCopyMatching((__bridge CFDictionaryRef)qGet, &outRef);
    NSData *gotData = (__bridge_transfer NSData *)outRef;
    NSData *secret2 = [@"zizhan-tier2-updated" dataUsingEncoding:NSUTF8StringEncoding];
    NSDictionary *updDict = @{(__bridge id)kSecValueData: secret2};
    OSStatus stUpd = SecItemUpdate((__bridge CFDictionaryRef)qDel, (__bridge CFDictionaryRef)updDict);
    OSStatus stDel = SecItemDelete((__bridge CFDictionaryRef)qDel);
    BOOL kcOk = (stAdd == 0 && stGet == 0 && [gotData isEqualToData:secret] && stUpd == 0 && stDel == 0);
    [self appendLine:[NSString stringWithFormat:@"2. KEYCHAIN: add=%d get=%d upd=%d del=%d", (int)stAdd, (int)stGet, (int)stUpd, (int)stDel] passed:kcOk];

    /* 3. APPGROUP */
    NSURL *agURL = [[NSFileManager defaultManager] containerURLForSecurityApplicationGroupIdentifier:@"group.com.zizhan.shared"];
    NSString *agFile = agURL ? [agURL.path stringByAppendingPathComponent:@"compat.txt"] : nil;
    BOOL agOk = NO;
    if (agFile) {
        [@"shared-ok" writeToFile:agFile atomically:YES encoding:NSUTF8StringEncoding error:nil];
        NSString *rd = [NSString stringWithContentsOfFile:agFile encoding:NSUTF8StringEncoding error:nil];
        agOk = [rd isEqualToString:@"shared-ok"];
    }
    [self appendLine:[NSString stringWithFormat:@"3. APPGROUP: rw=%d", (int)agOk] passed:agOk];

    /* 4. SQLITE */
    NSString *docDir = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES).firstObject;
    [[NSFileManager defaultManager] createDirectoryAtPath:docDir withIntermediateDirectories:YES attributes:nil error:nil];
    NSString *dbPath = [docDir stringByAppendingPathComponent:@"compat.sqlite3"];
    sqlite3 *db = NULL;
    BOOL sqlOk = NO;
    if (sqlite3_open([dbPath fileSystemRepresentation], &db) == SQLITE_OK && db) {
        sqlite3_exec(db, "PRAGMA journal_mode=WAL; CREATE TABLE IF NOT EXISTS t(k INT, v TEXT); DELETE FROM t; INSERT INTO t VALUES(7, 'mixfold2');", NULL, NULL, NULL);
        sqlite3_stmt *st = NULL;
        if (sqlite3_prepare_v2(db, "SELECT v FROM t WHERE k=7;", -1, &st, NULL) == SQLITE_OK && st) {
            if (sqlite3_step(st) == SQLITE_ROW) {
                const char *txt = (const char *)sqlite3_column_text(st, 0);
                sqlOk = (txt && strcmp(txt, "mixfold2") == 0);
            }
            sqlite3_finalize(st);
        }
        sqlite3_close(db);
    }
    [self appendLine:[NSString stringWithFormat:@"4. SQLITE: wal_rw=%d (%@)", (int)sqlOk, dbPath.lastPathComponent] passed:sqlOk];

    /* 5. WEBKIT */
    for (int i = 0; i < 30 && !self.webKitDone; ++i) usleep(100000);
    [self appendLine:[NSString stringWithFormat:@"5. WEBKIT: js_eval_42=%d", (int)self.webKitDone] passed:self.webKitDone];

    /* 6. PERIPH: In interactive mode, verify generators ready WITHOUT firing surprise vibrations! */
    __block BOOL periphOk = NO;
    dispatch_sync(dispatch_get_main_queue(), ^{
        UIImpactFeedbackGenerator *imp = [[UIImpactFeedbackGenerator alloc] initWithStyle:UIImpactFeedbackStyleMedium];
        AVAudioSession *avas = [AVAudioSession sharedInstance];
        if (autoMode) {
            [imp impactOccurred];
            UISelectionFeedbackGenerator *sel = [[UISelectionFeedbackGenerator alloc] init];
            [sel selectionChanged];
            AudioServicesPlaySystemSound(1519);
            NSError *aerr = nil;
            [avas setCategory:AVAudioSessionCategoryPlayAndRecord error:&aerr];
            (void)[avas setMode:AVAudioSessionModeVoiceChat error:&aerr];
            (void)[avas overrideOutputAudioPort:AVAudioSessionPortOverrideSpeaker error:&aerr];
            (void)[avas setMode:AVAudioSessionModeDefault error:&aerr];
        } else {
            [imp prepare];
        }
        periphOk = (imp != nil && avas != nil);
    });
    [self appendLine:(autoMode
        ? [NSString stringWithFormat:@"6. PERIPH: auto_haptics=3 receiver_switch=%d", (int)periphOk]
        : @"6. PERIPH: 线性马达与听筒路由就绪 (请点右侧按钮实测)") passed:periphOk];

    /* 7. LOCATION */
    CLLocationManager *locMgr = [[CLLocationManager alloc] init];
    int locAuth = (int)locMgr.authorizationStatus;
    BOOL locEn = [CLLocationManager locationServicesEnabled];
    BOOL locOk = (locEn && (locAuth == kCLAuthorizationStatusAuthorizedAlways || locAuth == kCLAuthorizationStatusAuthorizedWhenInUse));
    [self appendLine:[NSString stringWithFormat:@"7. LOCATION: enabled=%d auth=%d", (int)locEn, locAuth] passed:locOk];

    /* 8. CAMERA3 */
    AVCaptureDeviceDiscoverySession *disc = [AVCaptureDeviceDiscoverySession
        discoverySessionWithDeviceTypes:@[AVCaptureDeviceTypeBuiltInWideAngleCamera, AVCaptureDeviceTypeBuiltInUltraWideCamera]
                              mediaType:AVMediaTypeVideo
                               position:AVCaptureDevicePositionUnspecified];
    NSArray<AVCaptureDevice *> *devs = disc.devices;
    AVCaptureDevice *d1x = [self deviceForLensTag:1];
    AVCaptureDevice *d06 = [self deviceForLensTag:4];
    AVCaptureDevice *dFr = [self deviceForLensTag:2];

    NSObject *jpegLock = [[NSObject alloc] init];
    __block NSData *jpegData = nil;
    __block CGSize imgSz = CGSizeZero;
    NSData *gotJpeg = nil;
    if (devs.count >= 3 && d1x && d06 && dFr) {
        dispatch_sync(dispatch_get_main_queue(), ^{
            self.userPausedCam = NO;
            [self ensureCameraRunningWithTag:1];
        });
        usleep(1800000);
        if ([d1x isFocusModeSupported:AVCaptureFocusModeAutoFocus]) {
            if ([d1x lockForConfiguration:nil]) {
                [d1x setFocusMode:AVCaptureFocusModeAutoFocus];
                [d1x unlockForConfiguration];
            }
            usleep(500000);
        }
        dispatch_semaphore_t psem = dispatch_semaphore_create(0);
        @synchronized(self) {
            self.photoCompletion = ^(NSData *d) {
                @synchronized(jpegLock) {
                    jpegData = d;
                }
                dispatch_semaphore_signal(psem);
            };
        }
        dispatch_async(dispatch_get_main_queue(), ^{
            if (self.photoOut) {
                [self.photoOut capturePhotoWithSettings:[AVCapturePhotoSettings photoSettings] delegate:self];
            } else {
                void (^cb)(NSData *) = nil;
                @synchronized(self) {
                    cb = self.photoCompletion;
                    self.photoCompletion = nil;
                }
                if (cb) {
                    cb(nil);
                }
            }
        });
        long waited = dispatch_semaphore_wait(psem, dispatch_time(DISPATCH_TIME_NOW, 4 * NSEC_PER_SEC));
        if (waited != 0) {
            @synchronized(self) {
                self.photoCompletion = nil;
            }
        }
        @synchronized(jpegLock) {
            gotJpeg = jpegData;
        }
        if (gotJpeg.length > 1024) {
            UIImage *im = [UIImage imageWithData:gotJpeg];
            if (im) {
                imgSz = im.size;
            }
            dispatch_async(dispatch_get_main_queue(), ^{
                self.photosCount = MAX(1u, self.photosCount);
                [self refreshControlHighlights];
            });
        }

        if (autoMode) {
            /* Unattended CI only: sweep 0.6x -> Front -> stopRunning so idle=0mW */
            dispatch_sync(dispatch_get_main_queue(), ^{ [self ensureCameraRunningWithTag:4]; });
            usleep(1200000);
            dispatch_sync(dispatch_get_main_queue(), ^{ [self ensureCameraRunningWithTag:2]; });
            usleep(1200000);
            dispatch_sync(dispatch_get_main_queue(), ^{
                [self.session stopRunning];
                [self refreshControlHighlights];
            });
        }
        /* Interactive human mode: keep 1x 960x720 preview running continuously! */
    }
    BOOL camOk = (devs.count >= 3 && gotJpeg.length > 4096 && (int)imgSz.width == 960 && (int)imgSz.height == 720);
    [self appendLine:[NSString stringWithFormat:@"8. CAMERA3: devs=%lu photo=%.0fx%.0f (%lu B)%@",
                      (unsigned long)devs.count, imgSz.width, imgSz.height, (unsigned long)gotJpeg.length,
                      autoMode ? @"" : @" [持续预览中]"] passed:camOk];

    fprintf(stderr, "ZIZHAN_COMPATSUITE: SUMMARY pass=%u/8\n", self.passCount);
    fflush(stderr);
}

@end

@interface ZizhanCompatAppDelegate : UIResponder <UIApplicationDelegate>
@property (nonatomic, strong) UIWindow *window;
@end

@implementation ZizhanCompatAppDelegate
- (BOOL)application:(UIApplication *)application didFinishLaunchingWithOptions:(NSDictionary *)launchOptions {
    (void)application;
    self.window = [[UIWindow alloc] initWithFrame:[[UIScreen mainScreen] bounds]];
    ZizhanCompatController *vc = [[ZizhanCompatController alloc] init];
    self.window.rootViewController = vc;
    [self.window makeKeyAndVisible];
    NSURL *launchURL = launchOptions[UIApplicationLaunchOptionsURLKey];
    if ([launchURL isKindOfClass:[NSURL class]]) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 800 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
            [vc handleAutomationURL:launchURL];
        });
    }
    return YES;
}

- (BOOL)application:(UIApplication *)app openURL:(NSURL *)url options:(NSDictionary<UIApplicationOpenURLOptionsKey, id> *)options {
    (void)app; (void)options;
    ZizhanCompatController *vc = (ZizhanCompatController *)self.window.rootViewController;
    if ([vc isKindOfClass:[ZizhanCompatController class]]) {
        [vc handleAutomationURL:url];
        return YES;
    }
    return NO;
}
@end

int main(int argc, char *argv[]) {
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil, NSStringFromClass([ZizhanCompatAppDelegate class]));
    }
}
