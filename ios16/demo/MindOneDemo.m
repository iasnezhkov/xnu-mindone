// SPDX-FileCopyrightText: 2026 MindOne Contributors
// SPDX-License-Identifier: MIT

#import <UIKit/UIKit.h>
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#import <mach/mach_time.h>

static NSString *const kDemoMSL =
@"#include <metal_stdlib>\n"
"using namespace metal;\n"
"struct VOut { float4 pos [[position]]; float2 uv; };\n"
"struct Uniforms { float t; float2 touch; float active; };\n"
"vertex VOut v_main(uint vid [[vertex_id]]) {\n"
"    float2 p[3] = { float2(-1,-1), float2(3,-1), float2(-1,3) };\n"
"    VOut o; o.pos = float4(p[vid], 0, 1); o.uv = p[vid] * 0.5 + 0.5; return o;\n"
"}\n"
"fragment float4 f_main(VOut in [[stage_in]], constant Uniforms &u [[buffer(0)]]) {\n"
"    float2 p = in.uv * 2.0 - 1.0;\n"
"    float r = length(p);\n"
"    float w = 0.5 + 0.5 * sin(r * 10.0 - u.t * 3.2 + atan2(p.y, p.x) * 3.0);\n"
"    float3 col = float3(0.08 + 0.35 * w, 0.14 + 0.55 * (1.0 - w), 0.32 + 0.55 * sin(u.t + r * 4.0) * 0.5 + 0.25);\n"
"    if (u.active > 0.5) {\n"
"        float d = length(in.uv - u.touch);\n"
"        float ring = exp(-pow((d - 0.12) * 28.0, 2.0)) + exp(-d * 18.0);\n"
"        col += float3(1.0, 0.72, 0.25) * ring;\n"
"    }\n"
"    return float4(col, 1.0);\n"
"}\n";

typedef struct {
    float t;
    float tx;
    float ty;
    float active;
} DemoUniforms;

@interface TouchOverlayView : UIView
@property (nonatomic, copy) void (^onTouch)(CGPoint norm, BOOL active, NSUInteger count);
@end

@implementation TouchOverlayView {
    NSMutableArray<NSMutableArray<NSValue *> *> *_strokes;
    NSMutableDictionary<NSValue *, NSMutableArray<NSValue *> *> *_live;
}

- (instancetype)initWithFrame:(CGRect)f {
    if ((self = [super initWithFrame:f])) {
        self.opaque = NO;
        self.backgroundColor = UIColor.clearColor;
        self.multipleTouchEnabled = YES;
        _strokes = [NSMutableArray array];
        _live = [NSMutableDictionary dictionary];
    }
    return self;
}

- (void)clearStrokes {
    [_strokes removeAllObjects];
    [_live removeAllObjects];
    [self setNeedsDisplay];
}

- (void)emitTouch:(NSSet<UITouch *> *)all active:(BOOL)active {
    UITouch *t = all.anyObject;
    CGPoint p = t ? [t locationInView:self] : CGPointZero;
    CGFloat w = MAX(self.bounds.size.width, 1.0);
    CGFloat h = MAX(self.bounds.size.height, 1.0);
    if (self.onTouch) {
        self.onTouch(CGPointMake(p.x / w, 1.0 - p.y / h), active, all.count);
    }
}

- (void)touchesBegan:(NSSet<UITouch *> *)ts withEvent:(UIEvent *)e {
    for (UITouch *t in ts) {
        NSMutableArray *s = [NSMutableArray arrayWithObject:[NSValue valueWithCGPoint:[t locationInView:self]]];
        [_strokes addObject:s];
        if (_strokes.count > 24) {
            [_strokes removeObjectAtIndex:0];
        }
        _live[[NSValue valueWithNonretainedObject:t]] = s;
    }
    [self emitTouch:e.allTouches active:YES];
    [self setNeedsDisplay];
}

- (void)touchesMoved:(NSSet<UITouch *> *)ts withEvent:(UIEvent *)e {
    for (UITouch *t in ts) {
        NSMutableArray *s = _live[[NSValue valueWithNonretainedObject:t]];
        [s addObject:[NSValue valueWithCGPoint:[t locationInView:self]]];
    }
    [self emitTouch:e.allTouches active:YES];
    [self setNeedsDisplay];
}

- (void)touchesEnded:(NSSet<UITouch *> *)ts withEvent:(UIEvent *)e {
    (void)e;
    for (UITouch *t in ts) {
        [_live removeObjectForKey:[NSValue valueWithNonretainedObject:t]];
    }
    [self emitTouch:ts active:(_live.count > 0)];
    [self setNeedsDisplay];
}

- (void)touchesCancelled:(NSSet<UITouch *> *)ts withEvent:(UIEvent *)e {
    [self touchesEnded:ts withEvent:e];
}

- (void)drawRect:(CGRect)rect {
    (void)rect;
    CGContextRef ctx = UIGraphicsGetCurrentContext();
    CGContextSetLineWidth(ctx, 4.0);
    CGContextSetLineCap(ctx, kCGLineCapRound);
    CGContextSetLineJoin(ctx, kCGLineJoinRound);
    NSUInteger idx = 0;
    for (NSArray<NSValue *> *s in _strokes) {
        if (s.count < 2) {
            idx++;
            continue;
        }
        CGFloat hue = fmod((CGFloat)idx * 0.17, 1.0);
        [[UIColor colorWithHue:hue saturation:0.85 brightness:1.0 alpha:0.9] setStroke];
        CGContextBeginPath(ctx);
        CGPoint p0 = s[0].CGPointValue;
        CGContextMoveToPoint(ctx, p0.x, p0.y);
        for (NSUInteger i = 1; i < s.count; i++) {
            CGPoint pi = s[i].CGPointValue;
            CGContextAddLineToPoint(ctx, pi.x, pi.y);
        }
        CGContextStrokePath(ctx);
        idx++;
    }
}

@end

@interface MetalCanvasView : UIView
@property (nonatomic, readonly) NSString *gpuStatus;
@property (nonatomic) DemoUniforms uniforms;
- (void)renderFrame:(float)dt;
@end

@implementation MetalCanvasView {
    id<MTLDevice> _dev;
    id<MTLCommandQueue> _q;
    id<MTLRenderPipelineState> _pso;
}

+ (Class)layerClass {
    return CAMetalLayer.class;
}

- (instancetype)initWithFrame:(CGRect)f {
    if ((self = [super initWithFrame:f])) {
        self.backgroundColor = [UIColor colorWithWhite:0.08 alpha:1.0];
        _dev = MTLCreateSystemDefaultDevice();
        if (!_dev) {
            _gpuStatus = @"Metal: unavailable (CPU fallback)";
            return self;
        }
        CAMetalLayer *ml = (CAMetalLayer *)self.layer;
        ml.device = _dev;
        ml.pixelFormat = MTLPixelFormatBGRA8Unorm;
        ml.framebufferOnly = YES;
        _q = [_dev newCommandQueue];
        NSError *err = nil;
        id<MTLLibrary> lib = [_dev newLibraryWithSource:kDemoMSL options:nil error:&err];
        if (!lib) {
            _gpuStatus = [NSString stringWithFormat:@"%@ (MSL err)", _dev.name];
            return self;
        }
        MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
        d.vertexFunction = [lib newFunctionWithName:@"v_main"];
        d.fragmentFunction = [lib newFunctionWithName:@"f_main"];
        d.colorAttachments[0].pixelFormat = ml.pixelFormat;
        _pso = [_dev newRenderPipelineStateWithDescriptor:d error:&err];
        _gpuStatus = _pso ? [NSString stringWithFormat:@"Metal: %@", _dev.name] : @"Metal: PSO err";
    }
    return self;
}

- (void)layoutSubviews {
    [super layoutSubviews];
    CAMetalLayer *ml = (CAMetalLayer *)self.layer;
    CGFloat sc = UIScreen.mainScreen.scale;
    ml.contentsScale = sc;
    ml.drawableSize = CGSizeMake(MAX(1.0, self.bounds.size.width * sc), MAX(1.0, self.bounds.size.height * sc));
}

- (void)renderFrame:(float)dt {
    _uniforms.t += dt;
    if (!_pso || !_q) {
        return;
    }
    CAMetalLayer *ml = (CAMetalLayer *)self.layer;
    id<CAMetalDrawable> dr = [ml nextDrawable];
    if (!dr) {
        return;
    }
    MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
    rp.colorAttachments[0].texture = dr.texture;
    rp.colorAttachments[0].loadAction = MTLLoadActionClear;
    rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    rp.colorAttachments[0].clearColor = MTLClearColorMake(0.05, 0.07, 0.12, 1.0);
    id<MTLCommandBuffer> cb = [_q commandBuffer];
    id<MTLRenderCommandEncoder> enc = [cb renderCommandEncoderWithDescriptor:rp];
    [enc setRenderPipelineState:_pso];
    [enc setFragmentBytes:&_uniforms length:sizeof(_uniforms) atIndex:0];
    [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [enc endEncoding];
    [cb presentDrawable:dr];
    [cb commit];
}

@end

@interface DemoViewController : UIViewController <UITableViewDataSource, UITextViewDelegate>
@end

@implementation DemoViewController {
    UILabel *_hud;
    UISegmentedControl *_tabs;
    UIButton *_hzBtn;
    MetalCanvasView *_metalView;
    TouchOverlayView *_touchView;
    UIView *_notesWrap;
    UITextView *_notes;
    UILabel *_notesInfo;
    UITableView *_scrollTable;
    CADisplayLink *_dl;
    CFTimeInterval _lastTS;
    CFTimeInterval _fpsWinStart;
    int _fpsFrames;
    double _fpsVal;
    int _targetHz;
    NSUInteger _touches;
}

- (void)viewDidLoad {
    [super viewDidLoad];
    self.view.backgroundColor = [UIColor colorWithWhite:0.06 alpha:1.0];
    _targetHz = 60;

    _hud = [UILabel new];
    _hud.numberOfLines = 2;
    _hud.font = [UIFont monospacedSystemFontOfSize:13 weight:UIFontWeightSemibold];
    _hud.textColor = UIColor.whiteColor;
    _hud.backgroundColor = [UIColor colorWithWhite:0.12 alpha:0.95];
    _hud.layer.cornerRadius = 10;
    _hud.clipsToBounds = YES;
    _hud.textAlignment = NSTextAlignmentCenter;

    _hzBtn = [UIButton buttonWithType:UIButtonTypeSystem];
    [_hzBtn setTitle:@"60Hz" forState:UIControlStateNormal];
    _hzBtn.titleLabel.font = [UIFont monospacedSystemFontOfSize:13 weight:UIFontWeightBold];
    _hzBtn.backgroundColor = UIColor.systemIndigoColor;
    [_hzBtn setTitleColor:UIColor.whiteColor forState:UIControlStateNormal];
    _hzBtn.layer.cornerRadius = 10;
    [_hzBtn addTarget:self action:@selector(toggleHz) forControlEvents:UIControlEventTouchUpInside];

    _tabs = [[UISegmentedControl alloc] initWithItems:@[@"Metal+Touch", @"Notes", @"Scroll 500"]];
    _tabs.selectedSegmentIndex = 0;
    [_tabs addTarget:self action:@selector(switchTab) forControlEvents:UIControlEventValueChanged];

    _metalView = [[MetalCanvasView alloc] initWithFrame:CGRectZero];
    _touchView = [[TouchOverlayView alloc] initWithFrame:CGRectZero];
    __weak typeof(self) wself = self;
    _touchView.onTouch = ^(CGPoint norm, BOOL active, NSUInteger count) {
        DemoViewController *s = wself;
        if (!s) {
            return;
        }
        s->_touches = count;
        DemoUniforms u = s->_metalView.uniforms;
        u.tx = (float)norm.x;
        u.ty = (float)norm.y;
        u.active = active ? 1.0f : 0.0f;
        s->_metalView.uniforms = u;
    };
    UIButton *clr = [UIButton buttonWithType:UIButtonTypeSystem];
    [clr setTitle:@"Clear" forState:UIControlStateNormal];
    clr.backgroundColor = [UIColor colorWithWhite:0.0 alpha:0.55];
    [clr setTitleColor:UIColor.whiteColor forState:UIControlStateNormal];
    clr.layer.cornerRadius = 8;
    clr.frame = CGRectMake(12, 12, 72, 34);
    [clr addTarget:_touchView action:@selector(clearStrokes) forControlEvents:UIControlEventTouchUpInside];
    [_touchView addSubview:clr];

    _notesWrap = [UIView new];
    _notesWrap.backgroundColor = [UIColor colorWithWhite:0.10 alpha:1.0];
    _notesInfo = [UILabel new];
    _notesInfo.font = [UIFont monospacedSystemFontOfSize:13 weight:UIFontWeightMedium];
    _notesInfo.textColor = UIColor.lightGrayColor;
    _notes = [UITextView new];
    _notes.font = [UIFont systemFontOfSize:19];
    _notes.textColor = UIColor.whiteColor;
    _notes.backgroundColor = [UIColor colorWithWhite:0.14 alpha:1.0];
    _notes.layer.cornerRadius = 12;
    _notes.keyboardAppearance = UIKeyboardAppearanceDark;
    _notes.delegate = self;
    _notes.text = @"iKKO MindOne iOS 16.7.16\nTap here to test keyboard & typing.\n";
    UIToolbar *kbBar = [[UIToolbar alloc] initWithFrame:CGRectMake(0, 0, 320, 44)];
    kbBar.items = @[
        [[UIBarButtonItem alloc] initWithTitle:@"Clear" style:UIBarButtonItemStylePlain target:self action:@selector(clearNotes)],
        [[UIBarButtonItem alloc] initWithBarButtonSystemItem:UIBarButtonSystemItemFlexibleSpace target:nil action:nil],
        [[UIBarButtonItem alloc] initWithBarButtonSystemItem:UIBarButtonSystemItemDone target:self action:@selector(hideKb)],
    ];
    _notes.inputAccessoryView = kbBar;
    [_notesWrap addSubview:_notesInfo];
    [_notesWrap addSubview:_notes];
    [self textViewDidChange:_notes];

    _scrollTable = [[UITableView alloc] initWithFrame:CGRectZero style:UITableViewStylePlain];
    _scrollTable.backgroundColor = [UIColor colorWithWhite:0.08 alpha:1.0];
    _scrollTable.dataSource = self;
    _scrollTable.rowHeight = 64;

    [self.view addSubview:_metalView];
    [self.view addSubview:_touchView];
    [self.view addSubview:_notesWrap];
    [self.view addSubview:_scrollTable];
    [self.view addSubview:_hud];
    [self.view addSubview:_hzBtn];
    [self.view addSubview:_tabs];

    [self switchTab];

    _dl = [CADisplayLink displayLinkWithTarget:self selector:@selector(tick:)];
    _dl.preferredFrameRateRange = CAFrameRateRangeMake(60, 60, 60);
    [_dl addToRunLoop:NSRunLoop.mainRunLoop forMode:NSRunLoopCommonModes];
}

- (void)viewDidLayoutSubviews {
    [super viewDidLayoutSubviews];
    UIEdgeInsets sa = self.view.safeAreaInsets;
    CGFloat w = self.view.bounds.size.width;
    CGFloat h = self.view.bounds.size.height;
    CGFloat top = sa.top + 8;
    _hud.frame = CGRectMake(12, top, w - 96, 44);
    _hzBtn.frame = CGRectMake(w - 76, top, 64, 44);
    _tabs.frame = CGRectMake(12, top + 52, w - 24, 34);
    CGRect body = CGRectMake(0, top + 94, w, MAX(1.0, h - (top + 94) - sa.bottom));
    _metalView.frame = body;
    _touchView.frame = body;
    _notesWrap.frame = body;
    _notesInfo.frame = CGRectMake(16, 8, body.size.width - 32, 24);
    _notes.frame = CGRectMake(12, 36, body.size.width - 24, MAX(80.0, body.size.height - 48));
    _scrollTable.frame = body;
}

- (void)toggleHz {
    _targetHz = (_targetHz == 60) ? 96 : 60;
    [_hzBtn setTitle:[NSString stringWithFormat:@"%dHz", _targetHz] forState:UIControlStateNormal];
    _dl.preferredFrameRateRange = CAFrameRateRangeMake(60, (float)_targetHz, (float)_targetHz);
}

- (void)switchTab {
    NSInteger i = _tabs.selectedSegmentIndex;
    _metalView.hidden = (i != 0);
    _touchView.hidden = (i != 0);
    _notesWrap.hidden = (i != 1);
    _scrollTable.hidden = (i != 2);
    if (i != 1) {
        [_notes resignFirstResponder];
    }
}

- (void)clearNotes {
    _notes.text = @"";
    [self textViewDidChange:_notes];
}

- (void)hideKb {
    [_notes resignFirstResponder];
}

- (void)textViewDidChange:(UITextView *)tv {
    _notesInfo.text = [NSString stringWithFormat:@"Chars: %lu  Lines: %lu",
                       (unsigned long)tv.text.length,
                       (unsigned long)[tv.text componentsSeparatedByString:@"\n"].count];
}

- (void)tick:(CADisplayLink *)dl {
    CFTimeInterval now = dl.timestamp;
    float dt = _lastTS > 0 ? (float)MIN(now - _lastTS, 0.1) : (1.0f / 60.0f);
    _lastTS = now;
    if (_fpsWinStart == 0) {
        _fpsWinStart = now;
    }
    _fpsFrames++;
    if (now - _fpsWinStart >= 0.5) {
        _fpsVal = (double)_fpsFrames / (now - _fpsWinStart);
        _fpsFrames = 0;
        _fpsWinStart = now;
        CGRect sb = UIScreen.mainScreen.bounds;
        UIEdgeInsets sa = self.view.safeAreaInsets;
        _hud.text = [NSString stringWithFormat:@"%.1f FPS (req %d) | T:%lu | %.0fx%.0f@%.0fx\n%@ | SA %.0f/%.0f",
                     _fpsVal, _targetHz, (unsigned long)_touches,
                     sb.size.width, sb.size.height, UIScreen.mainScreen.scale,
                     _metalView.gpuStatus, sa.top, sa.bottom];
    }
    if (!_metalView.hidden) {
        [_metalView renderFrame:dt];
    }
}

- (NSInteger)tableView:(UITableView *)tv numberOfRowsInSection:(NSInteger)s {
    (void)tv;
    (void)s;
    return 500;
}

- (UITableViewCell *)tableView:(UITableView *)tv cellForRowAtIndexPath:(NSIndexPath *)ip {
    UITableViewCell *c = [tv dequeueReusableCellWithIdentifier:@"r"];
    if (!c) {
        c = [[UITableViewCell alloc] initWithStyle:UITableViewCellStyleSubtitle reuseIdentifier:@"r"];
        c.backgroundColor = [UIColor colorWithWhite:0.11 alpha:1.0];
        c.textLabel.textColor = UIColor.whiteColor;
        c.detailTextLabel.textColor = UIColor.lightGrayColor;
    }
    CGFloat hue = fmod((CGFloat)ip.row * 0.037, 1.0);
    c.textLabel.text = [NSString stringWithFormat:@"Row #%03ld  MindOne 60/96 FPS Scroll Test", (long)ip.row];
    c.detailTextLabel.text = [NSString stringWithFormat:@"Hue %.2f  %.0fx%.0f @%.0fx",
                              hue, self.view.bounds.size.width, self.view.bounds.size.height, UIScreen.mainScreen.scale];
    c.imageView.image = [UIImage systemImageNamed:@"sparkles"];
    c.imageView.tintColor = [UIColor colorWithHue:hue saturation:0.85 brightness:0.95 alpha:1.0];
    return c;
}

@end

@interface DemoAppDelegate : UIResponder <UIApplicationDelegate>
@property (nonatomic, strong) UIWindow *window;
@end

@implementation DemoAppDelegate

- (BOOL)application:(UIApplication *)a didFinishLaunchingWithOptions:(NSDictionary *)o {
    (void)a;
    (void)o;
    self.window = [[UIWindow alloc] initWithFrame:UIScreen.mainScreen.bounds];
    self.window.rootViewController = [DemoViewController new];
    [self.window makeKeyAndVisible];
    return YES;
}

@end

int main(int argc, char *argv[]) {
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil, NSStringFromClass(DemoAppDelegate.class));
    }
}
