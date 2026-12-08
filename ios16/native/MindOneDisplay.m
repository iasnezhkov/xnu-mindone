// SPDX-FileCopyrightText: 2026 MindOne Contributors
// SPDX-License-Identifier: MIT

#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>
#import <IOKit/IOKitLib.h>

typedef struct {
    CGFloat top;
    CGFloat left;
    CGFloat bottom;
    CGFloat right;
} MOEdgeInsets;
#import <objc/runtime.h>
#import <objc/message.h>
#import <mach-o/dyld.h>
#import <dlfcn.h>
#import <os/log.h>
#import <unistd.h>

static NSString *const MOConfigPath = @"/System/Library/Viva/mindone-display-hooks.plist";
static NSString *const MOPrefsPath = @"/var/mobile/Library/Preferences/dev.mindone.display.plist";
static NSString *const MOWallpaperDefaultPath = @"/var/jb/usr/share/mindone/wallpaper.jpg";
static const char *const MOKillSwitchPath = "/var/jb/usr/lib/MindOneDisplay.off";
static const NSInteger MOWallpaperTag = 0x4d4f5750;

static const NSInteger MOPanelWidthPx = 1080;
static const NSInteger MOPanelHeightPx = 1240;
static const CGFloat MOLogicalWidthPt = 540.0;
static const CGFloat MOLogicalHeightPt = 620.0;
static const long long MOClassicLegacyMode = 3;

static double MOSafeTop = 20.0;
static double MOSafeBottom = 21.0;
static double MOSafeLandscapeBottom = 21.0;
static double MOCCItemEdge = 78.0;
static double MOCCItemSpacing = 16.0;
static CGSize MOKbRefPortrait = { 430.0, 932.0 };
static CGSize MOKbRefLandscape = { 932.0, 430.0 };

static BOOL MOIsSpringBoard;
static BOOL MOCCInstalled;
static BOOL MOKbInstalled;
static BOOL MOStatusBarInstalled;
static BOOL MOWallpaperEnabled = YES;
static BOOL MOWallpaperInstalled;
static NSString *MOWallpaperPath;
static BOOL MOCCInPortrait;
static CGFloat MOCCMargin;

static IMP MOOrigEdge;
static IMP MOOrigClassic;
static IMP MOOrigKbRef;
static IMP MOOrigStatusBarVP;
static IMP MOOrigCCEdge;
static IMP MOOrigCCSpacing;
static IMP MOOrigCCLayoutViews;
static IMP MOOrigCCGridInsets;
static IMP MOOrigCCStatusInsets;
static IMP MOOrigCCLabelInsets;
static IMP MOOrigCCSensorInsets;

static NSMutableArray<NSDictionary *> *MOPending;

static os_log_t MOLog(void) {
    static os_log_t log;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        log = os_log_create("dev.mindone.display", "hooks");
    });
    return log;
}

static double MOConfigDouble(NSDictionary *dict, NSString *key, double fallback) {
    id val = dict[key];
    return [val respondsToSelector:@selector(doubleValue)] ? [val doubleValue] : fallback;
}

static CGSize MOConfigSize(NSDictionary *dict, NSString *key, CGSize fallback) {
    id val = dict[key];
    if ([val isKindOfClass:[NSArray class]] && [(NSArray *)val count] == 2) {
        return CGSizeMake([val[0] doubleValue], [val[1] doubleValue]);
    }
    return fallback;
}

static NSDictionary *MOLoadConfig(void) {
    NSMutableDictionary *merged = [NSMutableDictionary dictionary];
    NSDictionary *sys = [NSDictionary dictionaryWithContentsOfFile:MOConfigPath];
    if ([sys isKindOfClass:[NSDictionary class]]) {
        [merged addEntriesFromDictionary:sys];
    }
    NSDictionary *user = [NSDictionary dictionaryWithContentsOfFile:MOPrefsPath];
    if ([user isKindOfClass:[NSDictionary class]]) {
        [merged addEntriesFromDictionary:user];
    }
    return merged;
}

static NSInteger MODTInteger(const char *path, CFStringRef key) {
    io_registry_entry_t entry = IORegistryEntryFromPath(kIOMainPortDefault, path);
    if (entry == MACH_PORT_NULL) {
        return -1;
    }
    CFTypeRef value = IORegistryEntryCreateCFProperty(entry, key, kCFAllocatorDefault, 0);
    IOObjectRelease(entry);
    if (!value) {
        return -1;
    }
    NSInteger result = -1;
    if (CFGetTypeID(value) == CFNumberGetTypeID()) {
        CFNumberGetValue((CFNumberRef)value, kCFNumberNSIntegerType, &result);
    } else if (CFGetTypeID(value) == CFDataGetTypeID() && CFDataGetLength((CFDataRef)value) >= 4) {
        uint32_t raw = 0;
        CFDataGetBytes((CFDataRef)value, CFRangeMake(0, 4), (UInt8 *)&raw);
        result = (NSInteger)raw;
    }
    CFRelease(value);
    return result;
}

static BOOL MOGate(void) {
    static BOOL gated;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        if (access(MOKillSwitchPath, F_OK) == 0) {
            gated = NO;
            return;
        }
        NSInteger w = MODTInteger("IODeviceTree:/arm-io/disp0", CFSTR("canvas-width"));
        NSInteger h = MODTInteger("IODeviceTree:/arm-io/disp0", CFSTR("canvas-height"));
        if (w == MOPanelWidthPx && h == MOPanelHeightPx) {
            gated = YES;
            return;
        }
        CFTypeRef (*copyAnswer)(CFStringRef) = (CFTypeRef (*)(CFStringRef))dlsym(RTLD_DEFAULT, "MGCopyAnswer");
        if (!copyAnswer) {
            return;
        }
        id mw = CFBridgingRelease(copyAnswer(CFSTR("main-screen-width")));
        id mh = CFBridgingRelease(copyAnswer(CFSTR("main-screen-height")));
        gated = [mw isKindOfClass:[NSNumber class]] && [mh isKindOfClass:[NSNumber class]] &&
                [mw integerValue] == MOPanelWidthPx && [mh integerValue] == MOPanelHeightPx;
    });
    return gated;
}

static BOOL MOReturnOK(Method m, const char *accepted) {
    if (!accepted) {
        return YES;
    }
    char ret[64] = {0};
    method_getReturnType(m, ret, sizeof(ret));
    if (!ret[0]) {
        return NO;
    }
    if (accepted[0] == '{') {
        return strncmp(ret, accepted, strlen(accepted)) == 0;
    }
    return strchr(accepted, ret[0]) != NULL;
}

static IMP MOHook(Class cls, SEL sel, BOOL meta, const char *accepted, id block) {
    if (!cls) {
        return NULL;
    }
    Class target = meta ? object_getClass(cls) : cls;
    Method m = class_getInstanceMethod(target, sel);
    if (!m || !MOReturnOK(m, accepted)) {
        os_log(MOLog(), "skip %{public}s %{public}s", class_getName(cls), sel_getName(sel));
        return NULL;
    }
    IMP replacement = imp_implementationWithBlock(block);
    IMP original = method_getImplementation(m);
    if (!class_addMethod(target, sel, replacement, method_getTypeEncoding(m))) {
        original = method_setImplementation(m, replacement);
    }
    os_log(MOLog(), "hook %{public}s %{public}s", class_getName(cls), sel_getName(sel));
    return original;
}

static id MOWrapInsets(double top, double left, double bottom, double right) {
    Class wrapperClass = NSClassFromString(@"UISApplicationSupportDisplayEdgeInsetsWrapper");
    id wrapper = [wrapperClass new];
    if (!wrapper) {
        return nil;
    }
    @try {
        [wrapper setValue:@(top) forKey:@"topInset"];
        [wrapper setValue:@(left) forKey:@"leftInset"];
        [wrapper setValue:@(bottom) forKey:@"bottomInset"];
        [wrapper setValue:@(right) forKey:@"rightInset"];
    } @catch (NSException *e) {
        os_log(MOLog(), "insets wrapper %{public}@", e.reason);
        return nil;
    }
    return wrapper;
}

static void MOInstallShape(void) {
    MOHook(NSClassFromString(@"UISDisplaySingleRectShape"),
           NSSelectorFromString(@"sb_displayShapeForScreenType:"), YES, "@",
           ^id(id obj, NSInteger type) {
        (void)obj;
        (void)type;
        return nil;
    });
}

static void MOApplyInsets(id info) {
    id portrait = MOWrapInsets(MOSafeTop, 0.0, MOSafeBottom, 0.0);
    id landscape = MOWrapInsets(0.0, 0.0, MOSafeLandscapeBottom, 0.0);
    id zero = MOWrapInsets(0.0, 0.0, 0.0, 0.0);
    if (!portrait || !landscape || !zero) {
        return;
    }
    NSDictionary<NSString *, id> *values = @{
        @"safeAreaInsetsPortrait": portrait,
        @"safeAreaInsetsLandscapeLeft": landscape,
        @"safeAreaInsetsLandscapeRight": landscape,
        @"peripheryInsets": zero,
    };
    [values enumerateKeysAndObjectsUsingBlock:^(NSString *key, id value, BOOL *stop) {
        (void)stop;
        @try {
            [info setValue:value forKey:key];
        } @catch (NSException *e) {
            os_log(MOLog(), "edge key %{public}@ %{public}@", key, e.reason);
        }
    }];
}

static void MOInstallEdge(void) {
    SEL sel = NSSelectorFromString(@"_sbh_displayEdgeInfoForScreenType:");
    MOOrigEdge = MOHook(NSClassFromString(@"UISApplicationSupportDisplayEdgeInfo"), sel, YES, "@",
                        ^id(id obj, NSInteger type) {
        id info = ((id (*)(id, SEL, NSInteger))MOOrigEdge)(obj, sel, type);
        if (!info) {
            return nil;
        }
        id copy = [info conformsToProtocol:@protocol(NSCopying)] ? [info copy] : info;
        MOApplyInsets(copy);
        return copy;
    });
}

static BOOL MOUsesSplashBoard(id app) {
    SEL usesSel = NSSelectorFromString(@"usesSplashBoard");
    SEL infoSel = NSSelectorFromString(@"info");
    if ([app respondsToSelector:usesSel]) {
        return ((BOOL (*)(id, SEL))objc_msgSend)(app, usesSel);
    }
    id info = [app respondsToSelector:infoSel] ? ((id (*)(id, SEL))objc_msgSend)(app, infoSel) : nil;
    if ([info respondsToSelector:usesSel]) {
        return ((BOOL (*)(id, SEL))objc_msgSend)(info, usesSel);
    }
    return NO;
}

static void MOInstallClassic(void) {
    SEL sel = NSSelectorFromString(@"_defaultClassicMode");
    MOOrigClassic = MOHook(NSClassFromString(@"SBApplication"), sel, NO, "qQ", ^long long(id app) {
        long long mode = ((long long (*)(id, SEL))MOOrigClassic)(app, sel);
        if (mode == 0) {
            return 0;
        }
        return MOUsesSplashBoard(app) ? 0 : MOClassicLegacyMode;
    });
}

static BOOL MOInstallKeyboard(void) {
    if (MOKbInstalled) {
        return YES;
    }
    Class cls = NSClassFromString(@"UIKBScreenTraits");
    if (!cls) {
        return NO;
    }
    SEL sel = NSSelectorFromString(@"keyboardScreenReferenceSize");
    MOOrigKbRef = MOHook(cls, sel, NO, "{CGSize=dd}", ^CGSize(id obj) {
        CGSize sz = ((CGSize (*)(id, SEL))MOOrigKbRef)(obj, sel);
        if (fabs(sz.width - MOLogicalWidthPt) < 0.5 && fabs(sz.height - MOLogicalHeightPt) < 0.5) {
            return MOKbRefPortrait;
        }
        if (fabs(sz.width - MOLogicalHeightPt) < 0.5 && fabs(sz.height - MOLogicalWidthPt) < 0.5) {
            return MOKbRefLandscape;
        }
        return sz;
    });
    MOKbInstalled = YES;
    return YES;
}

static BOOL MOInstallStatusBar(void) {
    if (MOStatusBarInstalled) {
        return YES;
    }
    Class cls = NSClassFromString(@"_UIStatusBarVisualProvider_Phone");
    if (!cls) {
        return NO;
    }
    SEL sel = NSSelectorFromString(@"visualProviderSubclassForScreen:visualProviderInfo:");
    MOOrigStatusBarVP = MOHook(cls, sel, YES, "#", ^Class(id obj, id screen, id info) {
        Class res = ((Class (*)(id, SEL, id, id))MOOrigStatusBarVP)(obj, sel, screen, info);
        if (res) {
            return res;
        }
        return NSClassFromString(@"_UIStatusBarVisualProvider_LegacyPhone");
    });
    MOStatusBarInstalled = YES;
    return YES;
}

static id MOLoadWallpaperImage(void) {
    static id cached;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        Class imgCls = NSClassFromString(@"UIImage");
        if (!imgCls || MOWallpaperPath.length == 0 ||
            access(MOWallpaperPath.fileSystemRepresentation, R_OK) != 0) {
            return;
        }
        id raw = ((id (*)(id, SEL, id))objc_msgSend)(imgCls, NSSelectorFromString(@"imageWithContentsOfFile:"), MOWallpaperPath);
        if (!raw) {
            return;
        }
        CGImageRef src = ((CGImageRef (*)(id, SEL))objc_msgSend)(raw, NSSelectorFromString(@"CGImage"));
        if (!src) {
            cached = raw;
            return;
        }
        size_t w = CGImageGetWidth(src);
        size_t h = CGImageGetHeight(src);
        CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
        if (!cs || w == 0 || h == 0) {
            if (cs) {
                CGColorSpaceRelease(cs);
            }
            cached = raw;
            return;
        }
        CGContextRef ctx = CGBitmapContextCreate(NULL, w, h, 8, w * 4, cs,
                                                 (CGBitmapInfo)kCGBitmapByteOrder32Little | (CGBitmapInfo)kCGImageAlphaPremultipliedFirst);
        CGColorSpaceRelease(cs);
        if (!ctx) {
            cached = raw;
            return;
        }
        CGContextDrawImage(ctx, CGRectMake(0.0, 0.0, (CGFloat)w, (CGFloat)h), src);
        CGImageRef bgra = CGBitmapContextCreateImage(ctx);
        CGContextRelease(ctx);
        if (!bgra) {
            cached = raw;
            return;
        }
        id converted = ((id (*)(id, SEL, CGImageRef))objc_msgSend)(imgCls, NSSelectorFromString(@"imageWithCGImage:"), bgra);
        CGImageRelease(bgra);
        cached = converted ?: raw;
    });
    return cached;
}

static void MOApplyWallpaperToView(id view, BOOL sendToBack) {
    if (!view || !MOWallpaperEnabled || MOWallpaperPath.length == 0 ||
        access(MOWallpaperPath.fileSystemRepresentation, R_OK) != 0) {
        return;
    }
    @try {
        CGRect bounds = ((CGRect (*)(id, SEL))objc_msgSend)(view, NSSelectorFromString(@"bounds"));
        if (bounds.size.width <= 0.0 || bounds.size.height <= 0.0) {
            bounds = CGRectMake(0.0, 0.0, MOLogicalWidthPt, MOLogicalHeightPt);
        }
        id imgView = ((id (*)(id, SEL, NSInteger))objc_msgSend)(view, NSSelectorFromString(@"viewWithTag:"), MOWallpaperTag);
        if (!imgView) {
            Class ivCls = NSClassFromString(@"UIImageView");
            if (!ivCls) {
                return;
            }
            id img = MOLoadWallpaperImage();
            if (!img) {
                return;
            }
            id allocIv = ((id (*)(id, SEL))objc_msgSend)(ivCls, NSSelectorFromString(@"alloc"));
            imgView = ((id (*)(id, SEL, CGRect))objc_msgSend)(allocIv, NSSelectorFromString(@"initWithFrame:"), bounds);
            if (!imgView) {
                return;
            }
            ((void (*)(id, SEL, id))objc_msgSend)(imgView, NSSelectorFromString(@"setImage:"), img);
            ((void (*)(id, SEL, NSInteger))objc_msgSend)(imgView, NSSelectorFromString(@"setTag:"), MOWallpaperTag);
            ((void (*)(id, SEL, NSInteger))objc_msgSend)(imgView, NSSelectorFromString(@"setContentMode:"), 2);
            ((void (*)(id, SEL, BOOL))objc_msgSend)(imgView, NSSelectorFromString(@"setClipsToBounds:"), YES);
            ((void (*)(id, SEL, BOOL))objc_msgSend)(imgView, NSSelectorFromString(@"setUserInteractionEnabled:"), NO);
            ((void (*)(id, SEL, NSUInteger))objc_msgSend)(imgView, NSSelectorFromString(@"setAutoresizingMask:"), 18);
            if (sendToBack) {
                ((void (*)(id, SEL, id, NSInteger))objc_msgSend)(view, NSSelectorFromString(@"insertSubview:atIndex:"), imgView, 0);
            } else {
                ((void (*)(id, SEL, id))objc_msgSend)(view, NSSelectorFromString(@"addSubview:"), imgView);
            }
            os_log(MOLog(), "wallpaper applied %{public}@ (%.0fx%.0f)", MOWallpaperPath, bounds.size.width, bounds.size.height);
        } else {
            ((void (*)(id, SEL, CGRect))objc_msgSend)(imgView, NSSelectorFromString(@"setFrame:"), bounds);
            if (sendToBack) {
                ((void (*)(id, SEL, id))objc_msgSend)(view, NSSelectorFromString(@"sendSubviewToBack:"), imgView);
            } else {
                ((void (*)(id, SEL, id))objc_msgSend)(view, NSSelectorFromString(@"bringSubviewToFront:"), imgView);
            }
        }
    } @catch (NSException *e) {
        os_log(MOLog(), "wallpaper exception %{public}@", e.reason);
    }
}

static void MOApplyWallpaper(id vc, BOOL sendToBack) {
    if (!vc) {
        return;
    }
    @try {
        id view = ((id (*)(id, SEL))objc_msgSend)(vc, NSSelectorFromString(@"view"));
        MOApplyWallpaperToView(view, sendToBack);
    } @catch (NSException *e) {
        os_log(MOLog(), "wallpaper vc exception %{public}@", e.reason);
    }
}

static BOOL MOWallpaperHooked[6];

static void MOApplyWallpaperToWindows(void) {
    if (!MOIsSpringBoard || !MOWallpaperEnabled) {
        return;
    }
    @try {
        Class appCls = NSClassFromString(@"UIApplication");
        if (!appCls) {
            return;
        }
        id app = ((id (*)(id, SEL))objc_msgSend)(appCls, NSSelectorFromString(@"sharedApplication"));
        if (!app) {
            return;
        }
        NSArray *wins = ((id (*)(id, SEL))objc_msgSend)(app, NSSelectorFromString(@"windows"));
        for (id win in wins) {
            const char *cname = class_getName([win class]);
            if (!cname) {
                continue;
            }
            BOOL isHome = strstr(cname, "HomeScreenWindow") != NULL;
            BOOL isCover = strstr(cname, "CoverSheetWindow") != NULL;
            BOOL isWp = strstr(cname, "Wallpaper") != NULL;
            if (isHome || isCover || isWp) {
                id rvc = ((id (*)(id, SEL))objc_msgSend)(win, NSSelectorFromString(@"rootViewController"));
                id target = rvc ? ((id (*)(id, SEL))objc_msgSend)(rvc, NSSelectorFromString(@"view")) : win;
                MOApplyWallpaperToView(target, isHome || isCover);
            }
        }
    } @catch (NSException *e) {
        os_log(MOLog(), "wallpaper window scan exception %{public}@", e.reason);
    }
}

static BOOL MOInstallWallpaper(void) {
    if (!MOIsSpringBoard || !MOWallpaperEnabled) {
        return MOWallpaperInstalled;
    }
    static NSString *const kNames[6] = {
        @"SBHomeScreenViewController",
        @"SBCoverSheetPrimarySlidingViewController",
        @"PBUIPosterWallpaperViewController",
        @"PBUIPosterWallpaperRemoteViewController",
        @"PBUIWallpaperViewController",
        @"SBWallpaperViewController",
    };
    BOOL allHooked = YES;
    for (int i = 0; i < 6; i++) {
        if (MOWallpaperHooked[i]) {
            continue;
        }
        Class cls = NSClassFromString(kNames[i]);
        if (!cls) {
            allHooked = NO;
            continue;
        }
        BOOL back = (i < 2);
        SEL loadSel = NSSelectorFromString(@"viewDidLoad");
        __block IMP origLoad = NULL;
        origLoad = MOHook(cls, loadSel, NO, "v", ^(id obj) {
            if (origLoad) {
                ((void (*)(id, SEL))origLoad)(obj, loadSel);
            }
            MOApplyWallpaper(obj, back);
        });
        SEL layoutSel = NSSelectorFromString(@"viewDidLayoutSubviews");
        __block IMP origLayout = NULL;
        origLayout = MOHook(cls, layoutSel, NO, "v", ^(id obj) {
            if (origLayout) {
                ((void (*)(id, SEL))origLayout)(obj, layoutSel);
            }
            MOApplyWallpaper(obj, back);
        });
        MOWallpaperHooked[i] = (origLoad != NULL || origLayout != NULL);
        if (!MOWallpaperHooked[i]) {
            allHooked = NO;
        }
    }
    MOWallpaperInstalled = allHooked;
    return MOWallpaperInstalled;
}

static BOOL MOInstallControlCenter(void) {
    if (!MOIsSpringBoard || MOCCInstalled) {
        return MOCCInstalled;
    }
    Class optsCls = NSClassFromString(@"CCUILayoutOptions");
    Class presCls = NSClassFromString(@"CCUIOverlayStatusBarPresentationProvider");
    if (!optsCls || !presCls) {
        return NO;
    }
    SEL edgeSel = NSSelectorFromString(@"itemEdgeSize");
    MOOrigCCEdge = MOHook(optsCls, edgeSel, NO, "d", ^CGFloat(id obj) {
        (void)obj;
        return (CGFloat)MOCCItemEdge;
    });
    SEL spacingSel = NSSelectorFromString(@"itemSpacing");
    MOOrigCCSpacing = MOHook(optsCls, spacingSel, NO, "d", ^CGFloat(id obj) {
        (void)obj;
        return (CGFloat)MOCCItemSpacing;
    });
    SEL layoutSel = NSSelectorFromString(@"layoutViews");
    MOOrigCCLayoutViews = MOHook(presCls, layoutSel, NO, "v", ^(id obj) {
        @try {
            id metrics = [obj valueForKey:@"metricsProvider"];
            long orient = [[metrics valueForKey:@"overlayInterfaceOrientation"] longValue];
            CGRect frame = CGRectZero;
            NSValue *frameVal = [metrics valueForKey:@"overlayContainerFrame"];
            if ([frameVal isKindOfClass:[NSValue class]]) {
                [frameVal getValue:&frame size:sizeof(frame)];
            }
            double gridWidth = 4.0 * MOCCItemEdge + 3.0 * MOCCItemSpacing;
            MOCCInPortrait = (orient == 1 || orient == 2) && frame.size.width > gridWidth;
            MOCCMargin = MOCCInPortrait ? (CGFloat)floor((frame.size.width - gridWidth) / 2.0) : 0.0;
        } @catch (NSException *e) {
            (void)e;
            MOCCInPortrait = NO;
            MOCCMargin = 0.0;
        }
        ((void (*)(id, SEL))MOOrigCCLayoutViews)(obj, layoutSel);
        MOCCInPortrait = NO;
    });
    SEL gridSel = NSSelectorFromString(@"setEdgeInsets:");
    MOOrigCCGridInsets = MOHook(NSClassFromString(@"CCUILayoutView"), gridSel, NO, "v", ^(id obj, MOEdgeInsets insets) {
        if (MOCCInPortrait) {
            insets.left = MOCCMargin;
            insets.right = MOCCMargin;
        }
        ((void (*)(id, SEL, MOEdgeInsets))MOOrigCCGridInsets)(obj, gridSel, insets);
    });
    SEL statusSel = NSSelectorFromString(@"setExpandedEdgeInsets:");
    MOOrigCCStatusInsets = MOHook(NSClassFromString(@"CCUIStatusBar"), statusSel, NO, "v", ^(id obj, MOEdgeInsets insets) {
        if (MOCCInPortrait) {
            insets.left = MOCCMargin;
            insets.right = MOCCMargin;
        }
        ((void (*)(id, SEL, MOEdgeInsets))MOOrigCCStatusInsets)(obj, statusSel, insets);
    });
    SEL labelSel = NSSelectorFromString(@"setEdgeInsets:");
    MOOrigCCLabelInsets = MOHook(NSClassFromString(@"CCUIStatusLabelViewController"), labelSel, NO, "v", ^(id obj, MOEdgeInsets insets) {
        if (MOCCInPortrait) {
            insets.left = MOCCMargin;
            insets.right = MOCCMargin;
        }
        ((void (*)(id, SEL, MOEdgeInsets))MOOrigCCLabelInsets)(obj, labelSel, insets);
    });
    SEL sensorSel = NSSelectorFromString(@"setSensorAttributionEdgeInsets:");
    MOOrigCCSensorInsets = MOHook(NSClassFromString(@"CCUIHeaderPocketView"), sensorSel, NO, "v", ^(id obj, MOEdgeInsets insets) {
        if (MOCCInPortrait) {
            insets.left = MOCCMargin;
            insets.right = MOCCMargin;
        }
        ((void (*)(id, SEL, MOEdgeInsets))MOOrigCCSensorInsets)(obj, sensorSel, insets);
    });
    MOCCInstalled = YES;
    return YES;
}

static id MOPick(NSDictionary *entry, long long arg) {
    NSDictionary *byArg = [entry[@"by_arg"] isKindOfClass:[NSDictionary class]] ? entry[@"by_arg"] : nil;
    return byArg[[NSString stringWithFormat:@"%lld", arg]] ?: entry[@"value"];
}

static BOOL MOMatches(NSDictionary *entry, NSNumber *original) {
    NSNumber *expect = entry[@"if_original"];
    return ![expect isKindOfClass:[NSNumber class]] || [expect isEqualToNumber:original];
}

static BOOL MOInstallOverride(NSDictionary *entry) {
    Class cls = NSClassFromString(entry[@"class"]);
    if (!cls) {
        return NO;
    }
    SEL sel = NSSelectorFromString(entry[@"selector"]);
    BOOL meta = [entry[@"meta"] boolValue];
    Method m = class_getInstanceMethod(meta ? object_getClass(cls) : cls, sel);
    if (!m || method_getNumberOfArguments(m) > 3) {
        os_log(MOLog(), "override absent %{public}@ %{public}@", entry[@"class"], entry[@"selector"]);
        return YES;
    }
    char ret[64] = {0};
    method_getReturnType(m, ret, sizeof(ret));
    __block IMP orig = NULL;
    id block = nil;
    if (ret[0] == 'd') {
        block = ^double(id obj, long long arg) {
            double o = ((double (*)(id, SEL, long long))orig)(obj, sel, arg);
            id v = MOPick(entry, arg);
            return ([v isKindOfClass:[NSNumber class]] && MOMatches(entry, @(o))) ? [v doubleValue] : o;
        };
    } else if (ret[0] == 'q' || ret[0] == 'Q') {
        block = ^long long(id obj, long long arg) {
            long long o = ((long long (*)(id, SEL, long long))orig)(obj, sel, arg);
            id v = MOPick(entry, arg);
            return ([v isKindOfClass:[NSNumber class]] && MOMatches(entry, @(o))) ? [v longLongValue] : o;
        };
    } else if (strncmp(ret, "{CGSize=dd}", 11) == 0) {
        block = ^CGSize(id obj, long long arg) {
            CGSize o = ((CGSize (*)(id, SEL, long long))orig)(obj, sel, arg);
            id v = MOPick(entry, arg);
            if (![v isKindOfClass:[NSArray class]] || [(NSArray *)v count] != 2) {
                return o;
            }
            return CGSizeMake([v[0] doubleValue], [v[1] doubleValue]);
        };
    } else if (strncmp(ret, "{UIEdgeInsets=dddd}", 19) == 0) {
        block = ^MOEdgeInsets(id obj, long long arg) {
            MOEdgeInsets o = ((MOEdgeInsets (*)(id, SEL, long long))orig)(obj, sel, arg);
            id v = MOPick(entry, arg);
            if (![v isKindOfClass:[NSArray class]] || [(NSArray *)v count] != 4) {
                return o;
            }
            return (MOEdgeInsets){
                [v[0] doubleValue],
                [v[1] doubleValue],
                [v[2] doubleValue],
                [v[3] doubleValue]
            };
        };
    }
    if (!block) {
        os_log(MOLog(), "override type %{public}s unsupported", ret);
        return YES;
    }
    orig = MOHook(cls, sel, meta, NULL, block);
    return YES;
}

static void MOProbe(NSArray *names) {
    for (id name in names) {
        if (![name isKindOfClass:[NSString class]]) {
            continue;
        }
        Class cls = NSClassFromString(name);
        if (!cls) {
            os_log(MOLog(), "probe absent %{public}@", name);
            continue;
        }
        for (int meta = 0; meta < 2; meta++) {
            unsigned int count = 0;
            Method *list = class_copyMethodList(meta ? object_getClass(cls) : cls, &count);
            for (unsigned int i = 0; i < count; i++) {
                const char *types = method_getTypeEncoding(list[i]);
                os_log(MOLog(), "probe %{public}@ %{public}c%{public}s %{public}s", name, meta ? '+' : '-',
                       sel_getName(method_getName(list[i])), types ? types : "");
            }
            free(list);
        }
    }
}

static void MOInstallOverrides(NSArray *entries, BOOL springboard) {
    for (id entry in entries) {
        if (![entry isKindOfClass:[NSDictionary class]]) {
            continue;
        }
        NSString *scope = [entry[@"scope"] isKindOfClass:[NSString class]] ? entry[@"scope"] : @"springboard";
        if (!springboard && ![scope isEqualToString:@"all"]) {
            continue;
        }
        if (!MOInstallOverride(entry)) {
            [MOPending addObject:entry];
        }
    }
}

static void MOImageAdded(const struct mach_header *mh, intptr_t slide) {
    (void)mh;
    (void)slide;
    if (!MOKbInstalled) {
        MOInstallKeyboard();
    }
    if (!MOStatusBarInstalled) {
        MOInstallStatusBar();
    }
    if (MOIsSpringBoard && !MOCCInstalled) {
        MOInstallControlCenter();
    }
    if (MOIsSpringBoard && MOWallpaperEnabled && !MOWallpaperInstalled) {
        MOInstallWallpaper();
    }
    if (MOPending.count > 0) {
        NSArray *retry = [MOPending copy];
        [MOPending removeAllObjects];
        MOInstallOverrides(retry, MOIsSpringBoard);
    }
}

__attribute__((constructor)) static void MOInit(void) {
    if (!MOGate()) {
        return;
    }
    @autoreleasepool {
        NSDictionary *config = MOLoadConfig();
        id enabled = config[@"DisplayHooks"];
        if (enabled && ![enabled boolValue]) {
            os_log(MOLog(), "disabled by DisplayHooks preference");
            return;
        }
        MOSafeTop = MOConfigDouble(config, @"SafeTop", MOSafeTop);
        MOSafeBottom = MOConfigDouble(config, @"SafeBottom", MOSafeBottom);
        MOSafeLandscapeBottom = MOConfigDouble(config, @"SafeLandscapeBottom", MOSafeLandscapeBottom);
        MOCCItemEdge = MOConfigDouble(config, @"CCItemEdge", MOCCItemEdge);
        MOCCItemSpacing = MOConfigDouble(config, @"CCItemSpacing", MOCCItemSpacing);
        MOKbRefPortrait = MOConfigSize(config, @"KeyboardRefPortrait", MOKbRefPortrait);
        MOKbRefLandscape = MOConfigSize(config, @"KeyboardRefLandscape", MOKbRefLandscape);
        id wpEnabled = config[@"WallpaperHook"];
        if (wpEnabled) {
            MOWallpaperEnabled = [wpEnabled boolValue];
        }
        MOWallpaperPath = [config[@"WallpaperPath"] isKindOfClass:[NSString class]] ? config[@"WallpaperPath"] : MOWallpaperDefaultPath;

        MOIsSpringBoard = [NSBundle.mainBundle.bundleIdentifier isEqualToString:@"com.apple.springboard"] ||
                          strcmp(getprogname(), "SpringBoard") == 0;
        MOPending = [NSMutableArray array];
        if ([config[@"probe"] isKindOfClass:[NSArray class]]) {
            MOProbe(config[@"probe"]);
        }
        if (MOIsSpringBoard) {
            MOInstallShape();
            MOInstallEdge();
            MOInstallClassic();
            MOInstallControlCenter();
            MOInstallWallpaper();
        }
        MOInstallKeyboard();
        MOInstallStatusBar();
        NSArray *entries = [config[@"overrides"] isKindOfClass:[NSArray class]] ? config[@"overrides"] : @[];
        MOInstallOverrides(entries, MOIsSpringBoard);
        if (!MOKbInstalled || !MOStatusBarInstalled || (MOIsSpringBoard && (!MOCCInstalled || (MOWallpaperEnabled && !MOWallpaperInstalled))) || MOPending.count > 0) {
            _dyld_register_func_for_add_image(MOImageAdded);
        }
        if (MOPending.count > 0 || (MOIsSpringBoard && MOWallpaperEnabled)) {
            __block id token = [NSNotificationCenter.defaultCenter addObserverForName:@"UIApplicationDidFinishLaunchingNotification"
                                                                             object:nil
                                                                              queue:nil
                                                                         usingBlock:^(NSNotification *note) {
                (void)note;
                if (MOPending.count > 0) {
                    NSArray *retry = [MOPending copy];
                    [MOPending removeAllObjects];
                    MOInstallOverrides(retry, MOIsSpringBoard);
                }
                if (MOIsSpringBoard && MOWallpaperEnabled) {
                    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(1.5 * NSEC_PER_SEC)),
                                   dispatch_get_main_queue(), ^{
                        MOApplyWallpaperToWindows();
                    });
                }
                [NSNotificationCenter.defaultCenter removeObserver:token];
            }];
        }
        os_log(MOLog(), "active in %{public}s (springboard=%d safe=%.1f/%.1f cc=%.0f/%.0f)",
               getprogname(), MOIsSpringBoard ? 1 : 0, MOSafeTop, MOSafeBottom, MOCCItemEdge, MOCCItemSpacing);
    }
}
