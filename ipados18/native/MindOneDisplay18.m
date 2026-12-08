/*
 * SPDX-FileCopyrightText: 2026 MindOne Contributors
 * SPDX-License-Identifier: MIT
 */

#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>
#import <IOKit/IOKitLib.h>
#import <objc/runtime.h>
#import <objc/message.h>
#import <mach-o/dyld.h>
#import <dlfcn.h>
#import <os/log.h>
#import <os/lock.h>
#import <time.h>
#import <unistd.h>
#import <string.h>

typedef struct {
    CGFloat top;
    CGFloat left;
    CGFloat bottom;
    CGFloat right;
} MOEdgeInsets;

typedef struct {
    CGSize size;
    double scale;
    double continuousCornerRadius;
} MOIconImageInfo;

enum {
    MOUITraitSizeClassCompact = 1,
    MOUIUserInterfaceIdiomPhone = 0
};

static os_log_t gLog;
static NSDictionary *gConfig;
static BOOL gIsSpringBoard;
static BOOL gIsInputUI;
static BOOL gIsAppProcess;
static BOOL gHooksInstalled;
static BOOL gSharedUIKitHooksInstalled;
static BOOL gSpringBoardHooksInstalled;
static BOOL gInputHooksInstalled;
static BOOL gAppHooksInstalled;
static os_unfair_lock gHookInstallLock = OS_UNFAIR_LOCK_INIT;
static os_unfair_lock gKBCacheLock = OS_UNFAIR_LOCK_INIT;
static BOOL gKBCachedValid;
static BOOL gKBCachedConnected;
static uint64_t gKBCachedAtNs;
static NSMutableSet<NSString *> *gAppliedDynamicKeys;
static NSString *gBundleID;

typedef __attribute__((ns_returns_retained)) id (*MOInitInsetsFn)(__attribute__((ns_consumed)) id, SEL, double, double, double, double);
typedef __attribute__((ns_returns_retained)) id (*MOInitLayoutFn)(__attribute__((ns_consumed)) id, SEL, id);

static os_log_t MOLogHandle(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        gLog = os_log_create("dev.mindone.display18", "runtime");
    });
    return gLog;
}

static BOOL MOReturnOK(Method m, const char *accepted) {
    if (!m || !accepted || !accepted[0]) {
        return YES;
    }
    char ret[128] = {0};
    method_getReturnType(m, ret, sizeof(ret));
    const char *r = ret;
    while (*r == 'r' || *r == 'n' || *r == 'N' || *r == 'o' || *r == 'O' || *r == 'R' || *r == 'V') {
        r++;
    }
    if (accepted[0] == '{') {
        if (strcmp(r, accepted) == 0) {
            return YES;
        }
        const char *eqA = strchr(accepted, '=');
        const char *eqR = strchr(r, '=');
        if (eqA && eqR && strcmp(eqA, eqR) == 0) {
            return YES;
        }
        return NO;
    }
    return strchr(accepted, r[0]) != NULL;
}

static IMP MOHookEx(Class cls, SEL sel, BOOL meta, unsigned int expectedArgs, const char *acceptedRet, id block) {
    if (!cls || !sel || !block) {
        return NULL;
    }
    Class target = meta ? object_getClass((id)cls) : cls;
    if (!target) {
        return NULL;
    }
    Method m = meta ? class_getClassMethod(cls, sel) : class_getInstanceMethod(cls, sel);
    if (!m) {
        os_log_debug(MOLogHandle(), "skip missing %{public}s%{public}s", class_getName(cls), sel_getName(sel));
        return NULL;
    }
    unsigned int nargs = method_getNumberOfArguments(m);
    if (expectedArgs > 0 && nargs != expectedArgs) {
        os_log_info(MOLogHandle(), "skip argcount %{public}s.%{public}s got=%u want=%u",
                    class_getName(cls), sel_getName(sel), nargs, expectedArgs);
        return NULL;
    }
    if (!MOReturnOK(m, acceptedRet)) {
        char ret[64] = {0};
        method_getReturnType(m, ret, sizeof(ret));
        os_log_info(MOLogHandle(), "skip rettype %{public}s.%{public}s got=%{public}s want=%{public}s",
                    class_getName(cls), sel_getName(sel), ret, acceptedRet ? acceptedRet : "");
        return NULL;
    }
    IMP newImp = imp_implementationWithBlock(block);
    if (!newImp) {
        return NULL;
    }
    const char *types = method_getTypeEncoding(m);
    if (class_addMethod(target, sel, newImp, types)) {
        return method_getImplementation(m);
    }
    return method_setImplementation(m, newImp);
}

static BOOL MOConfigBool(NSString *key, BOOL fallback) {
    id v = gConfig[key];
    return [v respondsToSelector:@selector(boolValue)] ? [v boolValue] : fallback;
}

static double MOConfigDouble(NSString *key, double fallback) {
    id v = gConfig[key];
    return [v respondsToSelector:@selector(doubleValue)] ? [v doubleValue] : fallback;
}

static NSInteger MOConfigInt(NSString *key, NSInteger fallback) {
    id v = gConfig[key];
    return [v respondsToSelector:@selector(integerValue)] ? [v integerValue] : fallback;
}

static NSString *MOConfigString(NSString *key, NSString *fallback) {
    id v = gConfig[key];
    return [v isKindOfClass:[NSString class]] ? (NSString *)v : fallback;
}

static NSArray *MOConfigArray(NSString *key) {
    id v = gConfig[key];
    return [v isKindOfClass:[NSArray class]] ? (NSArray *)v : @[];
}

static void MOLoadConfig(void) {
    NSMutableDictionary *merged = [NSMutableDictionary dictionary];
    NSDictionary *sys = [NSDictionary dictionaryWithContentsOfFile:@"/System/Library/Viva/mindone-display18-hooks.plist"];
    if ([sys isKindOfClass:[NSDictionary class]]) {
        [merged addEntriesFromDictionary:sys];
    }
    NSDictionary *usr = [NSDictionary dictionaryWithContentsOfFile:@"/var/mobile/Library/Preferences/dev.mindone.display.plist"];
    if ([usr isKindOfClass:[NSDictionary class]]) {
        [merged addEntriesFromDictionary:usr];
    }
    gConfig = [merged copy];
}

static BOOL MOReadDispU32(io_registry_entry_t entry, CFStringRef key, uint32_t *out) {
    CFTypeRef ref = IORegistryEntryCreateCFProperty(entry, key, kCFAllocatorDefault, 0);
    if (!ref) {
        return NO;
    }
    BOOL ok = NO;
    if (CFGetTypeID(ref) == CFDataGetTypeID() && CFDataGetLength((CFDataRef)ref) >= 4) {
        memcpy(out, CFDataGetBytePtr((CFDataRef)ref), 4);
        ok = YES;
    } else if (CFGetTypeID(ref) == CFNumberGetTypeID()) {
        int64_t val = 0;
        if (CFNumberGetValue((CFNumberRef)ref, kCFNumberSInt64Type, &val)) {
            *out = (uint32_t)val;
            ok = YES;
        }
    }
    CFRelease(ref);
    return ok;
}

static BOOL MOGateCheck(void) {
    if (access("/var/jb/usr/lib/MindOneDisplay.off", F_OK) == 0) {
        return NO;
    }
    mach_port_t port = 0;
    io_registry_entry_t disp = IORegistryEntryFromPath(port, "IODeviceTree:/arm-io/disp0");
    if (disp != IO_OBJECT_NULL) {
        uint32_t w = 0, h = 0;
        BOOL okW = MOReadDispU32(disp, CFSTR("canvas-width"), &w);
        BOOL okH = MOReadDispU32(disp, CFSTR("canvas-height"), &h);
        IOObjectRelease(disp);
        if (okW && okH) {
            return (w == 1080 && h == 1240);
        }
    }
    typedef CFTypeRef (*MGCopyAnswerFn)(CFStringRef);
    MGCopyAnswerFn fn = (MGCopyAnswerFn)dlsym(RTLD_DEFAULT, "MGCopyAnswer");
    if (fn) {
        CFTypeRef w = fn(CFSTR("main-screen-width"));
        CFTypeRef h = fn(CFSTR("main-screen-height"));
        int64_t wi = 0, hi = 0;
        BOOL ok = NO;
        if (w && h && CFGetTypeID(w) == CFNumberGetTypeID() && CFGetTypeID(h) == CFNumberGetTypeID()) {
            CFNumberGetValue((CFNumberRef)w, kCFNumberSInt64Type, &wi);
            CFNumberGetValue((CFNumberRef)h, kCFNumberSInt64Type, &hi);
            ok = (wi == 1080 && hi == 1240);
        }
        if (w) CFRelease(w);
        if (h) CFRelease(h);
        if (ok) {
            return YES;
        }
    }
    return NO;
}

static BOOL MOIsHardwareKeyboardConnected(void) {
    uint64_t nowNs = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    os_unfair_lock_lock(&gKBCacheLock);
    BOOL valid = gKBCachedValid && (nowNs - gKBCachedAtNs) < 1000000000ULL;
    BOOL cached = gKBCachedConnected;
    os_unfair_lock_unlock(&gKBCacheLock);
    if (valid) {
        return cached;
    }
    BOOL connected = NO;
    @try {
        Class kbImpl = NSClassFromString(@"UIKeyboardImpl");
        SEL activeSel = NSSelectorFromString(@"activeInstance");
        SEL hwSel = NSSelectorFromString(@"isInHardwareKeyboardMode");
        if (kbImpl && [kbImpl respondsToSelector:activeSel]) {
            id active = ((id (*)(id, SEL))objc_msgSend)(kbImpl, activeSel);
            if (active && [active respondsToSelector:hwSel]) {
                connected = ((BOOL (*)(id, SEL))objc_msgSend)(active, hwSel);
            }
        }
        if (!connected) {
            typedef Boolean (*GSEventHWFn)(void);
            GSEventHWFn gs = (GSEventHWFn)dlsym(RTLD_DEFAULT, "GSEventIsHardwareKeyboardAttached");
            if (gs && gs()) {
                connected = YES;
            }
        }
        if (!connected) {
            Class gcKb = NSClassFromString(@"GCKeyboard");
            SEL coalSel = NSSelectorFromString(@"coalescedKeyboard");
            if (gcKb && [gcKb respondsToSelector:coalSel]) {
                id kb = ((id (*)(id, SEL))objc_msgSend)(gcKb, coalSel);
                if (kb != nil) {
                    connected = YES;
                }
            }
        }
    } @catch (NSException *ex) {
        os_log_debug(MOLogHandle(), "hwkb check exception: %{public}@", ex.reason);
    }
    os_unfair_lock_lock(&gKBCacheLock);
    gKBCachedConnected = connected;
    gKBCachedAtNs = nowNs;
    gKBCachedValid = YES;
    os_unfair_lock_unlock(&gKBCacheLock);
    return connected;
}

static BOOL MOShouldForceCompactForCurrentApp(void) {
    if (!MOConfigBool(@"ForceCompactMode", YES)) {
        return NO;
    }
    if (MOConfigBool(@"RegularModeWhenKumiAttached", NO) && MOIsHardwareKeyboardConnected()) {
        return NO;
    }
    if (gBundleID && [MOConfigArray(@"RegularModeWhitelist") containsObject:gBundleID]) {
        return NO;
    }
    return YES;
}

static BOOL MOShouldCompactWindow(id win) {
    if (!win || !MOShouldForceCompactForCurrentApp()) {
        return NO;
    }
    NSString *clsName = NSStringFromClass([win class]);
    static NSSet *excluded;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        excluded = [NSSet setWithObjects:
            @"UITextEffectsWindow",
            @"UIRemoteKeyboardWindow",
            @"_UIInteractiveHighlightEffectWindow",
            @"UIStatusBarWindow",
            @"_UIHostedWindow",
            @"SBSecureWindow",
            nil];
    });
    if ([excluded containsObject:clsName]) {
        return NO;
    }
    @try {
        SEL levelSel = NSSelectorFromString(@"windowLevel");
        if ([win respondsToSelector:levelSel]) {
            double level = ((double (*)(id, SEL))objc_msgSend)(win, levelSel);
            if (level > 1.0) {
                return NO;
            }
        }
        SEL sceneSel = NSSelectorFromString(@"windowScene");
        if ([win respondsToSelector:sceneSel]) {
            id scene = ((id (*)(id, SEL))objc_msgSend)(win, sceneSel);
            if (scene) {
                SEL sessSel = NSSelectorFromString(@"session");
                if ([scene respondsToSelector:sessSel]) {
                    id session = ((id (*)(id, SEL))objc_msgSend)(scene, sessSel);
                    SEL roleSel = NSSelectorFromString(@"role");
                    if (session && [session respondsToSelector:roleSel]) {
                        id role = ((id (*)(id, SEL))objc_msgSend)(session, roleSel);
                        if ([role isKindOfClass:[NSString class]] &&
                            ![role isEqualToString:@"UIWindowSceneSessionRoleApplication"]) {
                            return NO;
                        }
                    }
                }
            }
        }
    } @catch (NSException *ex) {
        return NO;
    }
    return YES;
}

static void MOApplyCompactTraits(id target) {
    if (!target) {
        return;
    }
    @try {
        SEL ovSel = NSSelectorFromString(@"traitOverrides");
        SEL setHSel = NSSelectorFromString(@"setHorizontalSizeClass:");
        if ([target respondsToSelector:ovSel]) {
            id overrides = ((id (*)(id, SEL))objc_msgSend)(target, ovSel);
            if (overrides && [overrides respondsToSelector:setHSel]) {
                ((void (*)(id, SEL, NSInteger))objc_msgSend)(overrides, setHSel, MOUITraitSizeClassCompact);
            }
        }
    } @catch (NSException *ex) {
        os_log_debug(MOLogHandle(), "compact trait exception: %{public}@", ex.reason);
    }
}

static void MOApplyCompactToScene(id scene) {
    if (!scene || !MOShouldForceCompactForCurrentApp()) {
        return;
    }
    @try {
        SEL winSel = NSSelectorFromString(@"windows");
        if ([scene respondsToSelector:winSel]) {
            id windows = ((id (*)(id, SEL))objc_msgSend)(scene, winSel);
            if ([windows isKindOfClass:[NSArray class]]) {
                for (id w in (NSArray *)windows) {
                    if (MOShouldCompactWindow(w)) {
                        MOApplyCompactTraits(w);
                    }
                }
            }
        }
    } @catch (NSException *ex) {
    }
}

static BOOL MOAppWantsClassicFallback(id sbApp) {
    if (!sbApp) {
        return NO;
    }
    @try {
        SEL bidSel = NSSelectorFromString(@"bundleIdentifier");
        if ([sbApp respondsToSelector:bidSel]) {
            id bid = ((id (*)(id, SEL))objc_msgSend)(sbApp, bidSel);
            if ([bid isKindOfClass:[NSString class]]) {
                return [MOConfigArray(@"ClassicModeFallbackApps") containsObject:bid];
            }
        }
    } @catch (NSException *ex) {
    }
    return NO;
}

static void MOInstallAppHooks(void) {
    if (gAppHooksInstalled || !gIsAppProcess) {
        return;
    }
    Class uiWin = NSClassFromString(@"UIWindow");
    if (!uiWin) {
        return;
    }
    gAppHooksInstalled = YES;

    __block IMP origSetScene = NULL;
    origSetScene = MOHookEx(uiWin, NSSelectorFromString(@"setWindowScene:"), NO, 3, "v", ^(id selfObj, id scene) {
        if (origSetScene) {
            ((void (*)(id, SEL, id))origSetScene)(selfObj, NSSelectorFromString(@"setWindowScene:"), scene);
        }
        if (MOShouldCompactWindow(selfObj)) {
            MOApplyCompactTraits(selfObj);
        }
    });

    __block IMP origSetRoot = NULL;
    origSetRoot = MOHookEx(uiWin, NSSelectorFromString(@"setRootViewController:"), NO, 3, "v", ^(id selfObj, id vc) {
        if (MOShouldCompactWindow(selfObj)) {
            MOApplyCompactTraits(selfObj);
        }
        if (origSetRoot) {
            ((void (*)(id, SEL, id))origSetRoot)(selfObj, NSSelectorFromString(@"setRootViewController:"), vc);
        }
    });

    __block IMP origMakeKey = NULL;
    origMakeKey = MOHookEx(uiWin, NSSelectorFromString(@"makeKeyAndVisible"), NO, 2, "v", ^(id selfObj) {
        if (MOShouldCompactWindow(selfObj)) {
            MOApplyCompactTraits(selfObj);
        }
        if (origMakeKey) {
            ((void (*)(id, SEL))origMakeKey)(selfObj, NSSelectorFromString(@"makeKeyAndVisible"));
        }
    });

    __block IMP origSetHidden = NULL;
    origSetHidden = MOHookEx(uiWin, NSSelectorFromString(@"setHidden:"), NO, 3, "v", ^(id selfObj, BOOL hidden) {
        if (!hidden && MOShouldCompactWindow(selfObj)) {
            MOApplyCompactTraits(selfObj);
        }
        if (origSetHidden) {
            ((void (*)(id, SEL, BOOL))origSetHidden)(selfObj, NSSelectorFromString(@"setHidden:"), hidden);
        }
    });

    NSNotificationCenter *nc = [NSNotificationCenter defaultCenter];
    for (NSString *name in @[@"UISceneWillConnectNotification", @"UISceneDidActivateNotification"]) {
        [nc addObserverForName:name object:nil queue:nil usingBlock:^(NSNotification *note) {
            MOApplyCompactToScene(note.object);
        }];
    }
}

static void MOInstallSharedUIKitHooks(void) {
    if (gSharedUIKitHooksInstalled) {
        return;
    }
    Class padBar = NSClassFromString(@"_UIStatusBarVisualProvider_Pad");
    Class sbClass = NSClassFromString(@"_UIStatusBar");
    if (!padBar && !sbClass) {
        return;
    }
    gSharedUIKitHooksInstalled = YES;
    if (padBar) {
        double sbH = MOConfigDouble(@"SafeTop", 24.0);
        MOHookEx(padBar, NSSelectorFromString(@"height"), YES, 2, "d", ^double(id selfObj __unused) {
            return sbH;
        });
        MOEdgeInsets barIns = {0.0, 12.0, 0.0, 12.0};
        if (!MOHookEx(padBar, NSSelectorFromString(@"edgeInsets"), YES, 2, "{NSDirectionalEdgeInsets=dddd}", ^MOEdgeInsets(id selfObj __unused) {
            return barIns;
        })) {
            MOHookEx(padBar, NSSelectorFromString(@"edgeInsets"), NO, 2, "{UIEdgeInsets=dddd}", ^MOEdgeInsets(id selfObj __unused) {
                return barIns;
            });
        }
        MOHookEx(padBar, NSSelectorFromString(@"expandedEdgeInsets"), NO, 2, "{NSDirectionalEdgeInsets=dddd}", ^MOEdgeInsets(id selfObj __unused) {
            return barIns;
        });
    }
    if (padBar) {
        SEL vpSel = NSSelectorFromString(@"visualProviderSubclassForScreen:visualProviderInfo:");
        for (NSString *vpName in @[@"_UIStatusBarVisualProvider_Pad", @"_UIStatusBarVisualProvider_iOS"]) {
            Class vpCls = NSClassFromString(vpName);
            if (vpCls) {
                __block IMP origVP = NULL;
                origVP = MOHookEx(vpCls, vpSel, YES, 4, "#", ^Class(id selfObj, id screen, id info) {
                    Class r = origVP ? ((Class (*)(id, SEL, id, id))origVP)(selfObj, vpSel, screen, info) : Nil;
                    return r ? r : padBar;
                });
            }
        }
    }
}

static void MOInstallInputHooks(void) {
    if (gInputHooksInstalled) {
        return;
    }
    Class asstCls = NSClassFromString(@"UITextInputAssistantItem");
    Class kbImpl = NSClassFromString(@"UIKeyboardImpl");
    if (!asstCls && !kbImpl) {
        return;
    }
    gInputHooksInstalled = YES;

    NSNotificationCenter *nc = [NSNotificationCenter defaultCenter];
    for (NSString *n in @[@"UIKeyboardWillChangeFrameNotification",
                          @"GCKeyboardDidConnectNotification",
                          @"GCKeyboardDidDisconnectNotification"]) {
        [nc addObserverForName:n object:nil queue:nil usingBlock:^(NSNotification *note __unused) {
            os_unfair_lock_lock(&gKBCacheLock);
            gKBCachedValid = NO;
            os_unfair_lock_unlock(&gKBCacheLock);
        }];
    }

    if (asstCls) {
        __block IMP origLead = NULL;
        SEL leadSel = NSSelectorFromString(@"leadingBarButtonGroups");
        origLead = MOHookEx(asstCls, leadSel, NO, 2, "@", ^id(id selfObj) {
            if (MOConfigBool(@"HideHardwareKeyboardBar", YES) && MOIsHardwareKeyboardConnected()) {
                return @[];
            }
            return origLead ? ((id (*)(id, SEL))origLead)(selfObj, leadSel) : @[];
        });

        __block IMP origTrail = NULL;
        SEL trailSel = NSSelectorFromString(@"trailingBarButtonGroups");
        origTrail = MOHookEx(asstCls, trailSel, NO, 2, "@", ^id(id selfObj) {
            if (MOConfigBool(@"HideHardwareKeyboardBar", YES) && MOIsHardwareKeyboardConnected()) {
                return @[];
            }
            return origTrail ? ((id (*)(id, SEL))origTrail)(selfObj, trailSel) : @[];
        });

        __block IMP origHas = NULL;
        SEL hasSel = NSSelectorFromString(@"_hasItemsToDisplay");
        origHas = MOHookEx(asstCls, hasSel, NO, 2, "Bc", ^BOOL(id selfObj) {
            if (MOConfigBool(@"HideHardwareKeyboardBar", YES) && MOIsHardwareKeyboardConnected()) {
                return NO;
            }
            return origHas ? ((BOOL (*)(id, SEL))origHas)(selfObj, hasSel) : NO;
        });
    }

    if (kbImpl) {
        __block IMP origShows = NULL;
        SEL showsSel = NSSelectorFromString(@"showsCandidateBar");
        origShows = MOHookEx(kbImpl, showsSel, NO, 2, "Bc", ^BOOL(id selfObj) {
            if (MOConfigBool(@"HideHardwareKeyboardBar", YES) && MOIsHardwareKeyboardConnected()) {
                return NO;
            }
            return origShows ? ((BOOL (*)(id, SEL))origShows)(selfObj, showsSel) : NO;
        });

        __block IMP origShould = NULL;
        SEL shouldSel = NSSelectorFromString(@"shouldShowCandidateBar");
        origShould = MOHookEx(kbImpl, shouldSel, NO, 2, "Bc", ^BOOL(id selfObj) {
            if (MOConfigBool(@"HideHardwareKeyboardBar", YES) && MOIsHardwareKeyboardConnected()) {
                return NO;
            }
            return origShould ? ((BOOL (*)(id, SEL))origShould)(selfObj, shouldSel) : NO;
        });
    }

    for (NSString *plcName in @[@"UIInputViewSetPlacementAssistantOnScreen",
                                @"UIInputViewSetPlacementClassicAssistantOnScreen",
                                @"UIInputViewSetPlacementCompactAssistantOnScreen",
                                @"UIInputViewSetPlacementCompactAssistantOnScreenLeft",
                                @"UIInputViewSetPlacementCompactAssistantOnScreenRight",
                                @"UIInputViewSetPlacementAssistantOnScreenForNonKeyboard"]) {
        Class plc = NSClassFromString(plcName);
        if (plc) {
            __block IMP origPlc = NULL;
            SEL plcSel = NSSelectorFromString(@"showsInputOrAssistantViews");
            origPlc = MOHookEx(plc, plcSel, NO, 2, "Bc", ^BOOL(id selfObj) {
                if (MOConfigBool(@"HideHardwareKeyboardBar", YES) && MOIsHardwareKeyboardConnected()) {
                    return NO;
                }
                return origPlc ? ((BOOL (*)(id, SEL))origPlc)(selfObj, plcSel) : NO;
            });
        }
    }

    Class asstVC = NSClassFromString(@"UISystemInputAssistantViewController");
    if (asstVC) {
        __block IMP origAsstH = NULL;
        SEL asstSel = NSSelectorFromString(@"preferredHeightForTraitCollection:");
        origAsstH = MOHookEx(asstVC, asstSel, NO, 3, "d", ^double(id selfObj, id tc) {
            if (MOConfigBool(@"HideHardwareKeyboardBar", YES) && MOIsHardwareKeyboardConnected()) {
                return 0.0;
            }
            return origAsstH ? ((double (*)(id, SEL, id))origAsstH)(selfObj, asstSel, tc) : 0.0;
        });

        __block IMP origAsstHO = NULL;
        SEL asstOSel = NSSelectorFromString(@"preferredHeightForTraitCollection:orientation:");
        origAsstHO = MOHookEx(asstVC, asstOSel, NO, 4, "d", ^double(id selfObj, id tc, NSInteger ori) {
            if (MOConfigBool(@"HideHardwareKeyboardBar", YES) && MOIsHardwareKeyboardConnected()) {
                return 0.0;
            }
            return origAsstHO ? ((double (*)(id, SEL, id, NSInteger))origAsstHO)(selfObj, asstOSel, tc, ori) : 0.0;
        });
    }

    Class kbTraits = NSClassFromString(@"UIKBScreenTraits");
    if (kbTraits) {
        BOOL hasPhoneLayouts = access("/System/Library/PrivateFrameworks/TextInput.framework/KBLayouts_iPhone.dat", R_OK) == 0;
        __block IMP origRefSz = NULL;
        SEL refSel = NSSelectorFromString(@"keyboardScreenReferenceSize");
        origRefSz = MOHookEx(kbTraits, refSel, NO, 2, "{CGSize=dd}", ^CGSize(id selfObj) {
            CGSize s = origRefSz ? ((CGSize (*)(id, SEL))origRefSz)(selfObj, refSel) : CGSizeZero;
            if (hasPhoneLayouts && !MOIsHardwareKeyboardConnected()) {
                if (s.width <= 600.0 && s.height <= 640.0) {
                    return (s.width <= s.height) ? CGSizeMake(430.0, 932.0) : CGSizeMake(932.0, 430.0);
                }
            }
            return s;
        });
        if (hasPhoneLayouts) {
            __block IMP origIdiom = NULL;
            SEL idiomSel = NSSelectorFromString(@"idiom");
            origIdiom = MOHookEx(kbTraits, idiomSel, NO, 2, "qQ", ^NSInteger(id selfObj) {
                if (!MOIsHardwareKeyboardConnected()) {
                    return MOUIUserInterfaceIdiomPhone;
                }
                return origIdiom ? ((NSInteger (*)(id, SEL))origIdiom)(selfObj, idiomSel) : 1;
            });
        }
    }
}

static void MOSetEdgeInsetsIfSupported(id edgeInfo, NSString *selName, double top, double left, double bottom, double right) {
    @try {
        Class insCls = NSClassFromString(@"UIEdgeInsets");
        (void)insCls;
        Class uisIns = NSClassFromString(@"UISApplicationSupportDisplayEdgeInsetsWrapper");
        SEL initSel = NSSelectorFromString(@"initWithTop:left:bottom:right:");
        SEL setter = NSSelectorFromString(selName);
        if (uisIns && [edgeInfo respondsToSelector:setter]) {
            if ([uisIns instancesRespondToSelector:initSel]) {
                id w = ((MOInitInsetsFn)objc_msgSend)([uisIns alloc], initSel, top, left, bottom, right);
                if (w) {
                    ((void (*)(id, SEL, id))objc_msgSend)(edgeInfo, setter, w);
                }
            }
        }
    } @catch (NSException *ex) {
    }
}

static void MOInstallSpringBoardHooks(void) {
    if (gSpringBoardHooksInstalled || !gIsSpringBoard) {
        return;
    }
    Class sbApp = NSClassFromString(@"SBApplication");
    if (!sbApp) {
        return;
    }
    gSpringBoardHooksInstalled = YES;

    if (MOConfigBool(@"FullscreenClassicApps", YES)) {
        __block IMP origIsClassic = NULL;
        SEL isClassicSel = NSSelectorFromString(@"isClassic");
        origIsClassic = MOHookEx(sbApp, isClassicSel, NO, 2, "Bc", ^BOOL(id selfObj) {
            if (MOAppWantsClassicFallback(selfObj)) {
                return origIsClassic ? ((BOOL (*)(id, SEL))origIsClassic)(selfObj, isClassicSel) : NO;
            }
            return NO;
        });

        for (NSString *selStr in @[@"_classicMode", @"_defaultClassicMode", @"_classicModeFromSupportedTypes"]) {
            __block IMP origM = NULL;
            SEL mSel = NSSelectorFromString(selStr);
            origM = MOHookEx(sbApp, mSel, NO, 2, "qQ", ^NSInteger(id selfObj) {
                if (MOAppWantsClassicFallback(selfObj)) {
                    return origM ? ((NSInteger (*)(id, SEL))origM)(selfObj, mSel) : 0;
                }
                return 0;
            });
        }

        for (NSString *selStr in @[@"classicAppPhoneAppRunningOnPad", @"classicAppScaled",
                                   @"_classicAppScaledPhoneOnPad", @"_classicAppScaledPadOnPad"]) {
            __block IMP origB = NULL;
            SEL bSel = NSSelectorFromString(selStr);
            origB = MOHookEx(sbApp, bSel, NO, 2, "Bc", ^BOOL(id selfObj) {
                if (MOAppWantsClassicFallback(selfObj)) {
                    return origB ? ((BOOL (*)(id, SEL))origB)(selfObj, bSel) : NO;
                }
                return NO;
            });
        }

        __block IMP origBestExt = NULL;
        SEL bestExtSel = NSSelectorFromString(@"_bestAvailableClassicModeForHostingExtensionContainedInApplication:");
        origBestExt = MOHookEx(sbApp, bestExtSel, YES, 3, "qQ", ^NSInteger(id selfObj, id app) {
            if (app && MOAppWantsClassicFallback(app)) {
                return origBestExt ? ((NSInteger (*)(id, SEL, id))origBestExt)(selfObj, bestExtSel, app) : 0;
            }
            return 0;
        });
    }

    Class rectShape = NSClassFromString(@"UISDisplaySingleRectShape");
    if (rectShape) {
        MOHookEx(rectShape, NSSelectorFromString(@"sb_displayShapeForScreenType:"), YES, 3, "@", ^id(id selfObj __unused, NSUInteger st __unused) {
            return nil;
        });
    }

    Class edgeCls = NSClassFromString(@"UISApplicationSupportDisplayEdgeInfo");
    if (edgeCls) {
        double safeTop = MOConfigDouble(@"SafeTop", 24.0);
        double safeBot = MOConfigDouble(@"SafeBottom", 21.0);
        double landTop = MOConfigDouble(@"SafeLandscapeTop", 24.0);
        double landBot = MOConfigDouble(@"SafeLandscapeBottom", 21.0);
        SEL edgeSel = NSSelectorFromString(@"sbh_displayEdgeInfoForScreenType:");
        __block IMP origEdge = NULL;
        origEdge = MOHookEx(edgeCls, edgeSel, YES, 3, "@", ^id(id selfObj, NSUInteger st) {
            id info = origEdge ? ((id (*)(id, SEL, NSUInteger))origEdge)(selfObj, edgeSel, st) : nil;
            if (info) {
                MOSetEdgeInsetsIfSupported(info, @"setSafeAreaInsetsPortrait:", safeTop, 0.0, safeBot, 0.0);
                MOSetEdgeInsetsIfSupported(info, @"setSafeAreaInsetsPortraitUpsideDown:", safeTop, 0.0, safeBot, 0.0);
                MOSetEdgeInsetsIfSupported(info, @"setSafeAreaInsetsLandscapeLeft:", landTop, 0.0, landBot, 0.0);
                MOSetEdgeInsetsIfSupported(info, @"setSafeAreaInsetsLandscapeRight:", landTop, 0.0, landBot, 0.0);
                MOSetEdgeInsetsIfSupported(info, @"setPeripheryInsets:", 0.0, 0.0, 0.0, 0.0);
                SEL homeSel = NSSelectorFromString(@"setHomeAffordanceOverlayAllowance:");
                if ([info respondsToSelector:homeSel]) {
                    ((void (*)(id, SEL, id))objc_msgSend)(info, homeSel, @(safeBot));
                }
            }
            return info;
        });
    }

    Class layoutProv = NSClassFromString(@"SBHDefaultIconListLayoutProvider");
    if (layoutProv) {
        NSString *gridProf = MOConfigString(@"HomeGridProfile", @"4x4");
        BOOL is5x4 = [gridProf isEqualToString:@"5x4"];
        NSUInteger rootCols = is5x4 ? 5 : 4;
        NSUInteger rootRows = 4;
        double rootIcon = is5x4 ? 72.0 : 76.0;
        MOEdgeInsets rootIns = is5x4 ? (MOEdgeInsets){34.0, 22.0, 118.0, 22.0} : (MOEdgeInsets){36.0, 36.0, 124.0, 36.0};
        NSInteger dockMax = MOConfigInt(@"DockMaxIcons", 4);
        if (dockMax < 4) dockMax = 4;
        if (dockMax > 5) dockMax = 5;

        __block IMP origLayout = NULL;
        SEL layoutSel = NSSelectorFromString(@"layoutForIconLocation:");
        origLayout = MOHookEx(layoutProv, layoutSel, NO, 3, "@", ^id(id selfObj, id loc) {
            id layout = origLayout ? ((id (*)(id, SEL, id))origLayout)(selfObj, layoutSel, loc) : nil;
            if (!layout || ![loc isKindOfClass:[NSString class]]) {
                return layout;
            }
            @try {
                SEL cfgSel = NSSelectorFromString(@"layoutConfiguration");
                if (![layout respondsToSelector:cfgSel]) {
                    return layout;
                }
                id cfg = ((id (*)(id, SEL))objc_msgSend)(layout, cfgSel);
                if (!cfg) {
                    return layout;
                }
                id mut = [cfg respondsToSelector:@selector(copy)] ? [cfg copy] : cfg;
                SEL setCols = NSSelectorFromString(@"setNumberOfPortraitColumns:");
                SEL setRows = NSSelectorFromString(@"setNumberOfPortraitRows:");
                SEL setLCols = NSSelectorFromString(@"setNumberOfLandscapeColumns:");
                SEL setLRows = NSSelectorFromString(@"setNumberOfLandscapeRows:");
                SEL setIns = NSSelectorFromString(@"setPortraitLayoutInsets:");
                SEL setLIns = NSSelectorFromString(@"setLandscapeLayoutInsets:");
                SEL setIcon = NSSelectorFromString(@"setIconImageInfo:");
                NSString *locStr = (NSString *)loc;
                if ([locStr isEqualToString:@"SBIconLocationRoot"]) {
                    if ([mut respondsToSelector:setCols]) ((void (*)(id, SEL, NSUInteger))objc_msgSend)(mut, setCols, rootCols);
                    if ([mut respondsToSelector:setRows]) ((void (*)(id, SEL, NSUInteger))objc_msgSend)(mut, setRows, rootRows);
                    if ([mut respondsToSelector:setLCols]) ((void (*)(id, SEL, NSUInteger))objc_msgSend)(mut, setLCols, rootCols);
                    if ([mut respondsToSelector:setLRows]) ((void (*)(id, SEL, NSUInteger))objc_msgSend)(mut, setLRows, rootRows);
                    if ([mut respondsToSelector:setIns]) ((void (*)(id, SEL, MOEdgeInsets))objc_msgSend)(mut, setIns, rootIns);
                    if ([mut respondsToSelector:setLIns]) ((void (*)(id, SEL, MOEdgeInsets))objc_msgSend)(mut, setLIns, rootIns);
                    Method mIcon = class_getInstanceMethod([mut class], setIcon);
                    if (mIcon && method_getNumberOfArguments(mIcon) == 3) {
                        char argType[64] = {0};
                        method_getArgumentType(mIcon, 2, argType, sizeof(argType));
                        NSUInteger argSize = 0;
                        NSGetSizeAndAlignment(argType, &argSize, NULL);
                        if (argSize == sizeof(MOIconImageInfo) && strstr(argType, "dd}") != NULL) {
                            MOIconImageInfo ii = { CGSizeMake(rootIcon, rootIcon), 2.0, rootIcon * 0.2237 };
                            ((void (*)(id, SEL, MOIconImageInfo))objc_msgSend)(mut, setIcon, ii);
                        }
                    }
                } else if ([locStr isEqualToString:@"SBIconLocationDock"] ||
                           [locStr isEqualToString:@"SBIconLocationFloatingDock"]) {
                    if ([mut respondsToSelector:setCols]) ((void (*)(id, SEL, NSUInteger))objc_msgSend)(mut, setCols, (NSUInteger)dockMax);
                    if ([mut respondsToSelector:setRows]) ((void (*)(id, SEL, NSUInteger))objc_msgSend)(mut, setRows, 1);
                    if ([mut respondsToSelector:setLCols]) ((void (*)(id, SEL, NSUInteger))objc_msgSend)(mut, setLCols, (NSUInteger)dockMax);
                    if ([mut respondsToSelector:setLRows]) ((void (*)(id, SEL, NSUInteger))objc_msgSend)(mut, setLRows, 1);
                } else if ([locStr isEqualToString:@"SBIconLocationFolder"]) {
                    if ([mut respondsToSelector:setCols]) ((void (*)(id, SEL, NSUInteger))objc_msgSend)(mut, setCols, 3);
                    if ([mut respondsToSelector:setRows]) ((void (*)(id, SEL, NSUInteger))objc_msgSend)(mut, setRows, 3);
                } else {
                    return layout;
                }
                Class layoutCls = [layout class];
                SEL initCfg = NSSelectorFromString(@"initWithLayoutConfiguration:");
                if ([layoutCls instancesRespondToSelector:initCfg]) {
                    id rebuilt = ((MOInitLayoutFn)objc_msgSend)([layoutCls alloc], initCfg, mut);
                    if (rebuilt) {
                        return rebuilt;
                    }
                }
            } @catch (NSException *ex) {
            }
            return layout;
        });
    }

    Class dockDef = NSClassFromString(@"SBFloatingDockDefaults");
    if (dockDef) {
        MOHookEx(dockDef, NSSelectorFromString(@"recentsEnabled"), NO, 2, "Bc", ^BOOL(id selfObj __unused) {
            return NO;
        });
    }
    Class dockSug = NSClassFromString(@"SBFloatingDockSuggestionsModel");
    if (dockSug) {
        MOHookEx(dockSug, NSSelectorFromString(@"maxSuggestions"), NO, 2, "qQ", ^NSUInteger(id selfObj __unused) {
            return 0;
        });
        MOHookEx(dockSug, NSSelectorFromString(@"recentsEnabled"), NO, 2, "Bc", ^BOOL(id selfObj __unused) {
            return NO;
        });
    }
    Class dockPlat = NSClassFromString(@"SBFloatingDockPlatterView");
    if (dockPlat) {
        MOHookEx(dockPlat, NSSelectorFromString(@"maximumContinuousCornerRadius"), NO, 2, "d", ^double(id selfObj __unused) {
            return 24.0;
        });
    }
    Class ccOpts = NSClassFromString(@"CCUILayoutOptions");
    if (ccOpts) {
        double ccEdge = MOConfigDouble(@"CCItemEdgeSize", 68.0);
        double ccSpace = MOConfigDouble(@"CCItemSpacing", 12.0);
        MOHookEx(ccOpts, NSSelectorFromString(@"itemEdgeSize"), NO, 2, "d", ^double(id selfObj __unused) {
            return ccEdge;
        });
        MOHookEx(ccOpts, NSSelectorFromString(@"itemSpacing"), NO, 2, "d", ^double(id selfObj __unused) {
            return ccSpace;
        });
    }
    Class ccLayout = NSClassFromString(@"_TtC15ControlCenterUI14IconListLayout");
    if (ccLayout) {
        NSUInteger ccCols = (NSUInteger)MOConfigInt(@"CCColumns", 4);
        if (ccCols < 4) ccCols = 4;
        MOHookEx(ccLayout, NSSelectorFromString(@"numberOfColumnsForOrientation:"), NO, 3, "qQ", ^NSUInteger(id selfObj __unused, NSInteger ori __unused) {
            return ccCols;
        });
    }
}

static void MORunDynamicProbesAndOverrides(void) {
    if (!gAppliedDynamicKeys) {
        gAppliedDynamicKeys = [NSMutableSet set];
    }
    for (id item in MOConfigArray(@"probe")) {
        if (![item isKindOfClass:[NSString class]]) {
            continue;
        }
        NSString *probeKey = [@"probe:" stringByAppendingString:(NSString *)item];
        if ([gAppliedDynamicKeys containsObject:probeKey]) {
            continue;
        }
        Class cls = NSClassFromString((NSString *)item);
        if (!cls) {
            continue;
        }
        [gAppliedDynamicKeys addObject:probeKey];
        unsigned int count = 0;
        Method *methods = class_copyMethodList(cls, &count);
        os_log_info(MOLogHandle(), "probe %{public}@ methods=%u", item, count);
        if (methods) {
            free(methods);
        }
    }
    for (id entry in MOConfigArray(@"overrides")) {
        if (![entry isKindOfClass:[NSDictionary class]]) {
            continue;
        }
        NSDictionary *d = (NSDictionary *)entry;
        NSString *clsName = d[@"class"];
        NSString *selName = d[@"selector"];
        NSString *kind = d[@"kind"];
        id val = d[@"value"];
        if (![clsName isKindOfClass:[NSString class]] || ![selName isKindOfClass:[NSString class]]) {
            continue;
        }
        BOOL meta = [d[@"meta"] respondsToSelector:@selector(boolValue)] ? [d[@"meta"] boolValue] : NO;
        NSString *ovKey = [NSString stringWithFormat:@"ov:%@:%@:%d", clsName, selName, meta ? 1 : 0];
        if ([gAppliedDynamicKeys containsObject:ovKey]) {
            continue;
        }
        Class cls = NSClassFromString(clsName);
        if (!cls) {
            continue;
        }
        [gAppliedDynamicKeys addObject:ovKey];
        SEL sel = NSSelectorFromString(selName);
        if ([kind isEqualToString:@"bool"]) {
            BOOL bv = [val respondsToSelector:@selector(boolValue)] ? [val boolValue] : NO;
            MOHookEx(cls, sel, meta, 2, "Bc", ^BOOL(id selfObj __unused) { return bv; });
        } else if ([kind isEqualToString:@"int"]) {
            NSInteger iv = [val respondsToSelector:@selector(integerValue)] ? [val integerValue] : 0;
            MOHookEx(cls, sel, meta, 2, "qQ", ^NSInteger(id selfObj __unused) { return iv; });
        } else if ([kind isEqualToString:@"double"]) {
            double dv = [val respondsToSelector:@selector(doubleValue)] ? [val doubleValue] : 0.0;
            MOHookEx(cls, sel, meta, 2, "d", ^double(id selfObj __unused) { return dv; });
        }
    }
}

static void MOInstallEligibleHooks(void) {
    os_unfair_lock_lock(&gHookInstallLock);
    if (!gHooksInstalled) {
        os_unfair_lock_unlock(&gHookInstallLock);
        return;
    }
    if (!gIsSpringBoard && !gIsInputUI && !gIsAppProcess && NSClassFromString(@"UIApplication") != Nil) {
        gIsAppProcess = YES;
    }
    MOInstallSharedUIKitHooks();
    if (gIsSpringBoard) {
        MOInstallSpringBoardHooks();
    }
    if (gIsInputUI || gIsAppProcess || gIsSpringBoard) {
        MOInstallInputHooks();
    }
    if (gIsAppProcess) {
        MOInstallAppHooks();
    }
    MORunDynamicProbesAndOverrides();
    os_unfair_lock_unlock(&gHookInstallLock);
}

static void MOImageAddedCallback(const struct mach_header *mh __unused, intptr_t slide __unused) {
    MOInstallEligibleHooks();
}

__attribute__((constructor))
static void MindOneDisplay18Init(void) {
    @autoreleasepool {
        MOLoadConfig();
        if (!MOConfigBool(@"DisplayHooks", YES)) {
            return;
        }
        if (!MOGateCheck()) {
            return;
        }
        gBundleID = [[NSBundle mainBundle] bundleIdentifier];
        const char *prog = getprogname();
        gIsSpringBoard = [gBundleID isEqualToString:@"com.apple.springboard"] ||
                         (prog && strcmp(prog, "SpringBoard") == 0);
        gIsInputUI = [gBundleID isEqualToString:@"com.apple.InputUI"] ||
                     (prog && strcmp(prog, "InputUI") == 0);
        gIsAppProcess = !gIsSpringBoard && !gIsInputUI && (NSClassFromString(@"UIApplication") != Nil);
        gHooksInstalled = YES;
        MOInstallEligibleHooks();
        _dyld_register_func_for_add_image(MOImageAddedCallback);
        os_log_info(MOLogHandle(), "MindOneDisplay18 loaded pid=%d sb=%d input=%d app=%d bid=%{public}@",
                    getpid(), gIsSpringBoard, gIsInputUI, gIsAppProcess, gBundleID ? gBundleID : @"(none)");
    }
}
