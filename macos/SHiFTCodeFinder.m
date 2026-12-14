#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>

static NSString *const kShiftSafariUserAgent =
    @"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    @"AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15";

static NSString *const kShiftLoginURL = @"https://shift.gearboxsoftware.com/account";
static NSString *const kShiftMessageHandlerName = @"shiftLogin";

@interface ShiftAppDelegate : NSObject <NSApplicationDelegate, NSWindowDelegate, WKUIDelegate, WKNavigationDelegate, WKScriptMessageHandler>
@property (strong) NSWindow *window;
@property (strong) WKWebView *webView;
@property (strong) NSTask *serverTask;
@property (assign) BOOL loaded;
@property (copy) NSString *serverBaseURL;
@property (copy) NSString *csrfToken;

// Native official SHiFT.com login window + OAuth popup windows
@property (strong) NSWindow *loginWindow;
@property (strong) WKWebView *loginWebView;
@property (strong) NSTextField *loginStatusLabel;
@property (strong) NSMutableArray<NSWindow *> *popupWindows;
@property (strong) NSMutableArray<WKWebView *> *popupWebViews;
@property (strong) NSTimer *cookiePollTimer;
@property (copy) NSString *lastCheckedCookieSig;
@property (assign) BOOL verifyingSession;
@property (assign) BOOL loginSucceeded;
@end

@implementation ShiftAppDelegate

- (instancetype)init {
    self = [super init];
    if (self) {
        _popupWindows = [NSMutableArray array];
        _popupWebViews = [NSMutableArray array];
    }
    return self;
}

- (void)setupMenus {
    NSMenu *menubar = [[NSMenu alloc] init];

    NSMenuItem *appItem = [[NSMenuItem alloc] init];
    [menubar addItem:appItem];
    NSMenu *appMenu = [[NSMenu alloc] initWithTitle:@"SHiFT Code Finder"];
    [appMenu addItemWithTitle:@"Close Window" action:@selector(performClose:) keyEquivalent:@"w"];
    [appMenu addItem:[NSMenuItem separatorItem]];
    [appMenu addItemWithTitle:@"Quit SHiFT Code Finder" action:@selector(terminate:) keyEquivalent:@"q"];
    [appItem setSubmenu:appMenu];

    NSMenuItem *editItem = [[NSMenuItem alloc] init];
    [menubar addItem:editItem];
    NSMenu *editMenu = [[NSMenu alloc] initWithTitle:@"Edit"];
    [editMenu addItemWithTitle:@"Undo" action:@selector(undo:) keyEquivalent:@"z"];
    [editMenu addItemWithTitle:@"Redo" action:@selector(redo:) keyEquivalent:@"Z"];
    [editMenu addItem:[NSMenuItem separatorItem]];
    [editMenu addItemWithTitle:@"Cut" action:@selector(cut:) keyEquivalent:@"x"];
    [editMenu addItemWithTitle:@"Copy" action:@selector(copy:) keyEquivalent:@"c"];
    [editMenu addItemWithTitle:@"Paste" action:@selector(paste:) keyEquivalent:@"v"];
    [editMenu addItemWithTitle:@"Select All" action:@selector(selectAll:) keyEquivalent:@"a"];
    [editItem setSubmenu:editMenu];

    [NSApp setMainMenu:menubar];
}

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    (void)notification;
    [self setupMenus];

    NSRect frame = NSMakeRect(0, 0, 1120, 840);
    NSWindowStyleMask style = NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                              NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable;
    self.window = [[NSWindow alloc] initWithContentRect:frame
                                              styleMask:style
                                                backing:NSBackingStoreBuffered
                                                  defer:NO];
    self.window.title = @"SHiFT Code Finder";
    self.window.delegate = self;
    self.window.appearance = [NSAppearance appearanceNamed:NSAppearanceNameDarkAqua];
    self.window.backgroundColor = [NSColor colorWithSRGBRed:0.051 green:0.059 blue:0.090 alpha:1.0];
    self.window.titlebarAppearsTransparent = YES;
    [self.window center];

    WKWebViewConfiguration *cfg = [[WKWebViewConfiguration alloc] init];
    [cfg.userContentController addScriptMessageHandler:self name:kShiftMessageHandlerName];

    self.webView = [[WKWebView alloc] initWithFrame:frame configuration:cfg];
    self.webView.UIDelegate = self;
    self.webView.navigationDelegate = self;
    [self.webView setValue:@NO forKey:@"drawsBackground"];
    self.webView.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    [self.webView loadHTMLString:@"<!doctype html><html><body style='margin:0;background:#0d0f17;color:#9aa3b2;font-family:-apple-system,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh'>Starting SHiFT Code Finder...</body></html>" baseURL:nil];

    self.window.contentView = self.webView;
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];

    [self startServer];
}

- (NSString *)locateScriptDirectory {
    NSFileManager *fm = [NSFileManager defaultManager];
    NSString *resDir = [[NSBundle mainBundle] resourcePath];
    if (resDir.length > 0 && [fm fileExistsAtPath:[resDir stringByAppendingPathComponent:@"shift_codes.py"]]) {
        return resDir;
    }
    NSString *bundleParent = [[[NSBundle mainBundle] bundlePath] stringByDeletingLastPathComponent];
    if (bundleParent.length > 0 && [fm fileExistsAtPath:[bundleParent stringByAppendingPathComponent:@"shift_codes.py"]]) {
        return bundleParent;
    }
    NSString *grandParent = [bundleParent stringByDeletingLastPathComponent];
    if (grandParent.length > 0 && [fm fileExistsAtPath:[grandParent stringByAppendingPathComponent:@"shift_codes.py"]]) {
        return grandParent;
    }
    return nil;
}

- (BOOL)pythonHasDependencies:(NSString *)pythonPath {
    if (!pythonPath.length || ![[NSFileManager defaultManager] isExecutableFileAtPath:pythonPath]) {
        return NO;
    }
    NSTask *probe = [[NSTask alloc] init];
    probe.executableURL = [NSURL fileURLWithPath:pythonPath];
    probe.arguments = @[ @"-c", @"import requests, bs4, lxml" ];
    probe.standardOutput = [NSPipe pipe];
    probe.standardError = [NSPipe pipe];
    NSError *err = nil;
    if (![probe launchAndReturnError:&err]) {
        return NO;
    }
    [probe waitUntilExit];
    return probe.terminationStatus == 0;
}

- (BOOL)pythonIsRunnable:(NSString *)pythonPath {
    if (!pythonPath.length || ![[NSFileManager defaultManager] isExecutableFileAtPath:pythonPath]) {
        return NO;
    }
    NSTask *probe = [[NSTask alloc] init];
    probe.executableURL = [NSURL fileURLWithPath:pythonPath];
    probe.arguments = @[ @"-c", @"import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" ];
    probe.standardOutput = [NSPipe pipe];
    probe.standardError = [NSPipe pipe];
    NSError *err = nil;
    if (![probe launchAndReturnError:&err]) {
        return NO;
    }
    [probe waitUntilExit];
    return probe.terminationStatus == 0;
}

- (void)showStatusHTML:(NSString *)message isError:(BOOL)isError {
    NSString *safe = [[[message ?: @"" stringByReplacingOccurrencesOfString:@"&" withString:@"&amp;"]
        stringByReplacingOccurrencesOfString:@"<" withString:@"&lt;"]
        stringByReplacingOccurrencesOfString:@">" withString:@"&gt;"];
    NSString *color = isError ? @"#f87171" : @"#9aa3b2";
    NSString *html = [NSString stringWithFormat:
        @"<!doctype html><html><body style='margin:0;background:#0d0f17;color:%@;"
         "font-family:-apple-system,sans-serif;display:flex;align-items:center;"
         "justify-content:center;height:100vh;padding:24px;text-align:center;"
         "white-space:pre-wrap;line-height:1.5'>%@</body></html>",
        color, safe];
    dispatch_async(dispatch_get_main_queue(), ^{
        [self.webView loadHTMLString:html baseURL:nil];
    });
}

- (NSString *)resolveOrBootstrapPythonInDir:(NSString *)scriptDir errorOut:(NSString **)errorOut {
    NSFileManager *fm = [NSFileManager defaultManager];

    // 1. Local venv next to script (dev checkout)
    NSString *localVenv = [scriptDir stringByAppendingPathComponent:@".venv/bin/python"];
    if ([self pythonHasDependencies:localVenv]) {
        return localVenv;
    }

    // 2. App-managed persistent venv (~/.cache/shift-codes/venv)
    NSString *cacheVenvDir = [NSHomeDirectory() stringByAppendingPathComponent:@".cache/shift-codes/venv"];
    NSString *cacheVenvPy = [cacheVenvDir stringByAppendingPathComponent:@"bin/python"];
    if ([self pythonHasDependencies:cacheVenvPy]) {
        return cacheVenvPy;
    }

    // 3. Standard macOS Python 3 locations (GUI apps have a minimal PATH)
    NSMutableArray<NSString *> *candidates = [NSMutableArray arrayWithArray:@[
        @"/opt/homebrew/bin/python3",
        @"/Library/Frameworks/Python.framework/Versions/Current/bin/python3",
        @"/usr/local/bin/python3",
        @"/usr/bin/python3",
    ]];
    NSString *envPath = NSProcessInfo.processInfo.environment[@"PATH"];
    for (NSString *dir in [envPath componentsSeparatedByString:@":"]) {
        if (dir.length > 0) {
            NSString *cand = [dir stringByAppendingPathComponent:@"python3"];
            if (![candidates containsObject:cand]) {
                [candidates addObject:cand];
            }
        }
    }

    NSString *firstPython = nil;
    for (NSString *cand in candidates) {
        if (![fm isExecutableFileAtPath:cand]) continue;
        if ([self pythonHasDependencies:cand]) {
            return cand;
        }
        if (!firstPython && [self pythonIsRunnable:cand]) {
            firstPython = cand;
        }
    }

    if (!firstPython) {
        if (errorOut) {
            *errorOut = @"Python 3.9+ was not found on this Mac.\n\nInstall Python 3 from https://www.python.org/downloads/ (or via Homebrew: brew install python), then reopen SHiFT Code Finder.";
        }
        return nil;
    }

    // First-run bootstrap: create isolated ~/.cache/shift-codes/venv with required deps
    [self showStatusHTML:@"Setting up Python environment (first launch only)..." isError:NO];

    NSString *cacheParent = [cacheVenvDir stringByDeletingLastPathComponent];
    [fm createDirectoryAtPath:cacheParent withIntermediateDirectories:YES attributes:nil error:nil];

    if (![fm isExecutableFileAtPath:cacheVenvPy]) {
        NSTask *venvTask = [[NSTask alloc] init];
        venvTask.executableURL = [NSURL fileURLWithPath:firstPython];
        venvTask.arguments = @[ @"-m", @"venv", cacheVenvDir ];
        NSPipe *vPipe = [NSPipe pipe];
        venvTask.standardOutput = vPipe;
        venvTask.standardError = vPipe;
        NSError *err = nil;
        if (![venvTask launchAndReturnError:&err]) {
            if (errorOut) {
                *errorOut = [NSString stringWithFormat:@"Failed to create Python venv: %@", err.localizedDescription ?: @"unknown error"];
            }
            return nil;
        }
        [venvTask waitUntilExit];
        if (venvTask.terminationStatus != 0) {
            NSData *outData = [vPipe.fileHandleForReading readDataToEndOfFile];
            NSString *outStr = [[NSString alloc] initWithData:outData encoding:NSUTF8StringEncoding] ?: @"";
            if (errorOut) {
                *errorOut = [NSString stringWithFormat:@"Failed to create Python venv:\n%@", outStr];
            }
            return nil;
        }
    }

    NSTask *pipTask = [[NSTask alloc] init];
    pipTask.executableURL = [NSURL fileURLWithPath:cacheVenvPy];
    pipTask.arguments = @[ @"-m", @"pip", @"install", @"-q", @"requests", @"beautifulsoup4", @"lxml" ];
    NSPipe *pPipe = [NSPipe pipe];
    pipTask.standardOutput = pPipe;
    pipTask.standardError = pPipe;
    NSError *pipErr = nil;
    if (![pipTask launchAndReturnError:&pipErr]) {
        if (errorOut) {
            *errorOut = [NSString stringWithFormat:@"Failed to install Python dependencies: %@", pipErr.localizedDescription ?: @"unknown error"];
        }
        return nil;
    }
    [pipTask waitUntilExit];
    if (pipTask.terminationStatus != 0) {
        NSData *outData = [pPipe.fileHandleForReading readDataToEndOfFile];
        NSString *outStr = [[NSString alloc] initWithData:outData encoding:NSUTF8StringEncoding] ?: @"";
        if (errorOut) {
            *errorOut = [NSString stringWithFormat:@"Failed to install dependencies (requests, beautifulsoup4, lxml):\n%@", outStr];
        }
        return nil;
    }

    return cacheVenvPy;
}

- (void)startServer {
    NSString *scriptDir = [self locateScriptDirectory];
    if (!scriptDir.length) {
        [self showStatusHTML:@"Could not locate shift_codes.py inside the app bundle." isError:YES];
        return;
    }
    NSString *script = [scriptDir stringByAppendingPathComponent:@"shift_codes.py"];

    __weak typeof(self) weakSelf = self;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        __strong typeof(weakSelf) strongSelf = weakSelf;
        if (!strongSelf) return;

        NSString *resolveErr = nil;
        NSString *pythonExe = [strongSelf resolveOrBootstrapPythonInDir:scriptDir errorOut:&resolveErr];
        if (!pythonExe.length) {
            [strongSelf showStatusHTML:(resolveErr ?: @"Could not locate a working Python 3 interpreter.") isError:YES];
            return;
        }

        dispatch_async(dispatch_get_main_queue(), ^{
            __strong typeof(weakSelf) s = weakSelf;
            if (!s) return;
            [s launchServerWithPython:pythonExe script:script scriptDir:scriptDir];
        });
    });
}

- (void)launchServerWithPython:(NSString *)pythonExe script:(NSString *)script scriptDir:(NSString *)scriptDir {
    NSTask *task = [[NSTask alloc] init];
    task.currentDirectoryURL = [NSURL fileURLWithPath:scriptDir];
    task.executableURL = [NSURL fileURLWithPath:pythonExe];
    task.arguments = @[ @"-u", script, @"--gui", @"--no-browser", @"--port", @"0" ];

    NSPipe *pipe = [NSPipe pipe];
    task.standardOutput = pipe;
    task.standardError = pipe;

    __weak typeof(self) weakSelf = self;
    NSMutableString *buf = [NSMutableString string];
    pipe.fileHandleForReading.readabilityHandler = ^(NSFileHandle *fh) {
        NSData *data = [fh availableData];
        if (data.length == 0) {
            fh.readabilityHandler = nil;
            return;
        }
        NSString *chunk = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
        if (!chunk) return;
        [buf appendString:chunk];
        if (!weakSelf.loaded) {
            NSRange r = [buf rangeOfString:@"http://127.0.0.1:[0-9]+/" options:NSRegularExpressionSearch];
            if (r.location != NSNotFound) {
                NSString *urlStr = [buf substringWithRange:r];
                NSString *baseStr = [urlStr hasSuffix:@"/"]
                    ? [urlStr substringToIndex:urlStr.length - 1]
                    : urlStr;
                weakSelf.loaded = YES;
                dispatch_async(dispatch_get_main_queue(), ^{
                    weakSelf.serverBaseURL = baseStr;
                    NSURL *u = [NSURL URLWithString:urlStr];
                    if (u) {
                        [weakSelf.webView loadRequest:[NSURLRequest requestWithURL:u]];
                    }
                });
            }
        }
    };

    task.terminationHandler = ^(NSTask *terminatedTask) {
        __strong typeof(weakSelf) s = weakSelf;
        if (!s || s.loaded) return;
        NSString *tail = buf.length > 800 ? [buf substringFromIndex:buf.length - 800] : [buf copy];
        NSString *msg = [NSString stringWithFormat:@"Backend exited (status %d) before starting.\n\n%@",
                         terminatedTask.terminationStatus, tail ?: @""];
        [s showStatusHTML:msg isError:YES];
    };

    NSError *err = nil;
    if ([task launchAndReturnError:&err]) {
        self.serverTask = task;
    } else {
        NSString *msg = err ? err.localizedDescription : @"Failed to start Python backend";
        [self showStatusHTML:[NSString stringWithFormat:@"Failed to launch backend: %@", msg] isError:YES];
    }
}

#pragma mark - Helpers

- (BOOL)isLocalhostURL:(NSURL *)url {
    if (!url) return NO;
    NSString *scheme = url.scheme.lowercaseString;
    NSString *host = url.host.lowercaseString;
    if (![scheme isEqualToString:@"http"] && ![scheme isEqualToString:@"https"]) {
        return NO;
    }
    return [host isEqualToString:@"127.0.0.1"] || [host isEqualToString:@"localhost"];
}

- (BOOL)isShiftHost:(NSString *)host {
    if (!host.length) return NO;
    NSString *h = host.lowercaseString;
    return [h isEqualToString:@"shift.gearboxsoftware.com"] ||
           [h hasSuffix:@".shift.gearboxsoftware.com"];
}

- (BOOL)isShiftCookieDomain:(NSString *)domain {
    if (!domain.length) return NO;
    NSString *d = domain.lowercaseString;
    while ([d hasPrefix:@"."]) {
        d = [d substringFromIndex:1];
    }
    return [d isEqualToString:@"shift.gearboxsoftware.com"] ||
           [d hasSuffix:@".shift.gearboxsoftware.com"] ||
           [d isEqualToString:@"gearboxsoftware.com"];
}

- (BOOL)isLoginOrPopupWebView:(WKWebView *)wv {
    if (!wv) return NO;
    return (wv == self.loginWebView) || [self.popupWebViews containsObject:wv];
}

- (void)notifyMainUIState:(NSString *)state message:(NSString *)message {
    NSMutableDictionary *payload = [NSMutableDictionary dictionary];
    payload[@"state"] = state ?: @"";
    if (message.length > 0) {
        payload[@"message"] = message;
    }
    NSError *jsonErr = nil;
    NSData *jsonData = [NSJSONSerialization dataWithJSONObject:payload options:0 error:&jsonErr];
    if (!jsonData || jsonErr) return;
    NSString *jsonStr = [[NSString alloc] initWithData:jsonData encoding:NSUTF8StringEncoding];
    if (!jsonStr) return;
    NSString *js = [NSString stringWithFormat:@"if (window.__shiftNativeLoginStatus) { window.__shiftNativeLoginStatus(%@); }", jsonStr];
    dispatch_async(dispatch_get_main_queue(), ^{
        [self.webView evaluateJavaScript:js completionHandler:nil];
    });
}

- (void)updateLoginStatusForURL:(NSURL *)url {
    if (!self.loginStatusLabel) return;
    NSString *host = url.host ?: @"shift.gearboxsoftware.com";
    BOOL isHttps = [url.scheme.lowercaseString isEqualToString:@"https"];
    self.loginStatusLabel.stringValue = isHttps
        ? [NSString stringWithFormat:@"🔒 %@", host]
        : host;
}

#pragma mark - JS -> Cocoa Message Handler

- (void)userContentController:(WKUserContentController *)userContentController
      didReceiveScriptMessage:(WKScriptMessage *)message {
    (void)userContentController;
    if (![message.name isEqualToString:kShiftMessageHandlerName]) return;
    if (![message.body isKindOfClass:[NSDictionary class]]) return;

    NSDictionary *dict = (NSDictionary *)message.body;
    NSString *action = [dict[@"action"] isKindOfClass:[NSString class]] ? dict[@"action"] : @"";

    if ([action isEqualToString:@"open"]) {
        NSString *tok = [dict[@"csrfToken"] isKindOfClass:[NSString class]] ? dict[@"csrfToken"] : nil;
        if (tok.length > 0) {
            self.csrfToken = tok;
        }
        NSString *apiBase = [dict[@"apiBase"] isKindOfClass:[NSString class]] ? dict[@"apiBase"] : nil;
        if (apiBase.length > 0) {
            NSURL *baseURL = [NSURL URLWithString:apiBase];
            if ([self isLocalhostURL:baseURL]) {
                self.serverBaseURL = [apiBase hasSuffix:@"/"]
                    ? [apiBase substringToIndex:apiBase.length - 1]
                    : apiBase;
            }
        }
        [self openShiftLoginWindow];
    } else if ([action isEqualToString:@"clearCookies"]) {
        [self closeShiftLoginWindowSilent:YES];
    }
}

#pragma mark - Official SHiFT.com Login Window

- (void)openShiftLoginWindow {
    if (self.loginWindow) {
        [self.loginWindow makeKeyAndOrderFront:nil];
        [NSApp activateIgnoringOtherApps:YES];
        return;
    }

    self.loginSucceeded = NO;
    self.verifyingSession = NO;
    self.lastCheckedCookieSig = nil;

    NSRect winRect = NSMakeRect(0, 0, 560, 760);
    NSWindowStyleMask style = NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                              NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable;
    NSWindow *win = [[NSWindow alloc] initWithContentRect:winRect
                                                styleMask:style
                                                  backing:NSBackingStoreBuffered
                                                    defer:NO];
    win.title = @"Sign in to Gearbox SHiFT";
    win.delegate = self;
    win.releasedWhenClosed = NO;
    win.appearance = [NSAppearance appearanceNamed:NSAppearanceNameDarkAqua];
    win.backgroundColor = [NSColor colorWithSRGBRed:0.051 green:0.059 blue:0.090 alpha:1.0];
    win.minSize = NSMakeSize(420, 560);

    // Position neatly relative to main window
    if (self.window) {
        NSRect mainF = self.window.frame;
        CGFloat x = NSMidX(mainF) - winRect.size.width / 2.0;
        CGFloat y = NSMidY(mainF) - winRect.size.height / 2.0;
        [win setFrameOrigin:NSMakePoint(x, y)];
    } else {
        [win center];
    }

    NSView *container = [[NSView alloc] initWithFrame:winRect];
    container.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;

    CGFloat barH = 42.0;
    NSView *topBar = [[NSView alloc] initWithFrame:NSMakeRect(0, winRect.size.height - barH, winRect.size.width, barH)];
    topBar.wantsLayer = YES;
    topBar.layer.backgroundColor = [NSColor colorWithSRGBRed:0.071 green:0.086 blue:0.133 alpha:1.0].CGColor;
    topBar.autoresizingMask = NSViewWidthSizable | NSViewMinYMargin;

    NSView *sep = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, winRect.size.width, 1.0)];
    sep.wantsLayer = YES;
    sep.layer.backgroundColor = [NSColor colorWithSRGBRed:0.145 green:0.188 blue:0.278 alpha:1.0].CGColor;
    sep.autoresizingMask = NSViewWidthSizable;
    [topBar addSubview:sep];

    NSTextField *urlLabel = [NSTextField labelWithString:@"🔒 shift.gearboxsoftware.com"];
    urlLabel.frame = NSMakeRect(14, 11, winRect.size.width - 210, 20);
    urlLabel.font = [NSFont monospacedSystemFontOfSize:12.0 weight:NSFontWeightMedium];
    urlLabel.textColor = [NSColor colorWithSRGBRed:0.65 green:0.74 blue:0.84 alpha:1.0];
    urlLabel.lineBreakMode = NSLineBreakByTruncatingTail;
    urlLabel.autoresizingMask = NSViewWidthSizable;
    [topBar addSubview:urlLabel];
    self.loginStatusLabel = urlLabel;

    NSButton *verifyBtn = [NSButton buttonWithTitle:@"Verify Now" target:self action:@selector(onManualVerifyClicked:)];
    verifyBtn.bezelStyle = NSBezelStyleRounded;
    verifyBtn.controlSize = NSControlSizeSmall;
    verifyBtn.frame = NSMakeRect(winRect.size.width - 186, 8, 96, 26);
    verifyBtn.autoresizingMask = NSViewMinXMargin;
    [topBar addSubview:verifyBtn];

    NSButton *cancelBtn = [NSButton buttonWithTitle:@"Cancel" target:self action:@selector(onLoginCancelClicked:)];
    cancelBtn.bezelStyle = NSBezelStyleRounded;
    cancelBtn.controlSize = NSControlSizeSmall;
    cancelBtn.frame = NSMakeRect(winRect.size.width - 84, 8, 72, 26);
    cancelBtn.autoresizingMask = NSViewMinXMargin;
    [topBar addSubview:cancelBtn];

    // Ephemeral website data store: starts clean, never persists Sony/Xbox/Steam/Epic cookies to disk
    WKWebViewConfiguration *loginCfg = [[WKWebViewConfiguration alloc] init];
    loginCfg.websiteDataStore = [WKWebsiteDataStore nonPersistentDataStore];
    loginCfg.preferences.javaScriptCanOpenWindowsAutomatically = YES;

    WKWebView *wv = [[WKWebView alloc] initWithFrame:NSMakeRect(0, 0, winRect.size.width, winRect.size.height - barH)
                                       configuration:loginCfg];
    wv.customUserAgent = kShiftSafariUserAgent;
    wv.UIDelegate = self;
    wv.navigationDelegate = self;
    wv.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;

    [container addSubview:wv];
    [container addSubview:topBar];
    win.contentView = container;

    self.loginWindow = win;
    self.loginWebView = wv;

    [win makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];

    [self notifyMainUIState:@"opened"
                    message:@"Sign in on the official Gearbox SHiFT window (PSN, Xbox, Steam, Epic, Nintendo, 2K, Google, or Email)..."];

    NSURL *startURL = [NSURL URLWithString:kShiftLoginURL];
    [wv loadRequest:[NSURLRequest requestWithURL:startURL]];

    // Gentle fallback poll in case an OAuth popup updates cookies without reloading the main login frame
    __weak typeof(self) weakSelf = self;
    self.cookiePollTimer = [NSTimer scheduledTimerWithTimeInterval:1.5 repeats:YES block:^(NSTimer * _Nonnull timer) {
        (void)timer;
        [weakSelf checkLoginCookiesForce:NO userInitiated:NO];
    }];
}

- (void)onManualVerifyClicked:(id)sender {
    (void)sender;
    [self checkLoginCookiesForce:YES userInitiated:YES];
}

- (void)onLoginCancelClicked:(id)sender {
    (void)sender;
    [self closeShiftLoginWindowSilent:NO];
}

- (void)closeAllPopupWindows {
    NSArray<NSWindow *> *wins = [self.popupWindows copy];
    [self.popupWindows removeAllObjects];
    [self.popupWebViews removeAllObjects];
    for (NSWindow *pw in wins) {
        pw.delegate = nil;
        [pw close];
    }
}

- (void)closeShiftLoginWindowSilent:(BOOL)silent {
    if (self.cookiePollTimer) {
        [self.cookiePollTimer invalidate];
        self.cookiePollTimer = nil;
    }
    [self closeAllPopupWindows];

    NSWindow *win = self.loginWindow;
    self.loginWindow = nil;
    self.loginWebView = nil;
    self.loginStatusLabel = nil;
    self.verifyingSession = NO;
    self.lastCheckedCookieSig = nil;

    if (win) {
        win.delegate = nil;
        [win close];
    }
    if (!silent && !self.loginSucceeded) {
        [self notifyMainUIState:@"closed" message:@"SHiFT sign-in window closed."];
    }
}

#pragma mark - Cookie Verification via Local Server

- (void)checkLoginCookiesForce:(BOOL)force userInitiated:(BOOL)userInitiated {
    if (!self.loginWebView || self.loginSucceeded || self.verifyingSession) return;
    if (!self.serverBaseURL.length || !self.csrfToken.length) return;

    NSURL *currentURL = self.loginWebView.URL;
    if (!force && ![self isShiftHost:currentURL.host]) {
        return;
    }

    __weak typeof(self) weakSelf = self;
    [self.loginWebView.configuration.websiteDataStore.httpCookieStore getAllCookies:^(NSArray<NSHTTPCookie *> *cookies) {
        dispatch_async(dispatch_get_main_queue(), ^{
            __strong typeof(weakSelf) strongSelf = weakSelf;
            if (!strongSelf || !strongSelf.loginWebView || strongSelf.loginSucceeded || strongSelf.verifyingSession) {
                return;
            }

            NSMutableArray<NSDictionary *> *shiftCookies = [NSMutableArray array];
            NSMutableArray<NSString *> *sigParts = [NSMutableArray array];

            for (NSHTTPCookie *c in cookies) {
                if (![strongSelf isShiftCookieDomain:c.domain]) continue;
                if (!c.name.length || !c.value.length) continue;
                [shiftCookies addObject:@{
                    @"name": c.name,
                    @"value": c.value,
                    @"domain": c.domain ?: @"shift.gearboxsoftware.com",
                    @"path": c.path ?: @"/",
                }];
                [sigParts addObject:[NSString stringWithFormat:@"%@|%@=%@", c.domain ?: @"", c.name, c.value]];
            }

            if (shiftCookies.count == 0) {
                if (userInitiated && strongSelf.loginStatusLabel) {
                    strongSelf.loginStatusLabel.stringValue = @"No SHiFT session cookie yet — finish signing in below";
                }
                return;
            }

            [sigParts sortUsingSelector:@selector(compare:)];
            NSString *sig = [sigParts componentsJoinedByString:@";"];
            if (!force && [sig isEqualToString:strongSelf.lastCheckedCookieSig]) {
                return;
            }

            strongSelf.verifyingSession = YES;
            strongSelf.lastCheckedCookieSig = sig;

            if (userInitiated && strongSelf.loginStatusLabel) {
                strongSelf.loginStatusLabel.stringValue = @"Verifying SHiFT session...";
            }

            NSString *endpoint = [strongSelf.serverBaseURL stringByAppendingString:@"/api/shift/save-session"];
            NSURL *postURL = [NSURL URLWithString:endpoint];
            if (!postURL) {
                strongSelf.verifyingSession = NO;
                return;
            }

            NSError *jsonErr = nil;
            NSData *body = [NSJSONSerialization dataWithJSONObject:@{ @"cookies": shiftCookies }
                                                           options:0
                                                             error:&jsonErr];
            if (!body || jsonErr) {
                strongSelf.verifyingSession = NO;
                return;
            }

            NSMutableURLRequest *req = [NSMutableURLRequest requestWithURL:postURL];
            req.HTTPMethod = @"POST";
            req.HTTPBody = body;
            req.timeoutInterval = 20.0;
            [req setValue:@"application/json" forHTTPHeaderField:@"Content-Type"];
            [req setValue:strongSelf.csrfToken forHTTPHeaderField:@"X-Shift-Token"];

            NSURLSessionDataTask *task = [[NSURLSession sharedSession] dataTaskWithRequest:req
                completionHandler:^(NSData *data, NSURLResponse *response, NSError *error) {
                    NSInteger statusCode = [response isKindOfClass:[NSHTTPURLResponse class]]
                        ? ((NSHTTPURLResponse *)response).statusCode
                        : 0;
                    NSDictionary *respDict = nil;
                    if (data.length > 0) {
                        id parsed = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
                        if ([parsed isKindOfClass:[NSDictionary class]]) {
                            respDict = (NSDictionary *)parsed;
                        }
                    }

                    dispatch_async(dispatch_get_main_queue(), ^{
                        __strong typeof(weakSelf) s = weakSelf;
                        if (!s) return;
                        s.verifyingSession = NO;

                        BOOL ok = (!error && statusCode == 200 &&
                                   [respDict[@"ok"] boolValue] &&
                                   [respDict[@"signed_in"] boolValue]);
                        if (ok) {
                            s.loginSucceeded = YES;
                            NSString *msg = [respDict[@"message"] isKindOfClass:[NSString class]]
                                ? respDict[@"message"]
                                : @"Signed in on SHiFT.com (session verified & saved locally).";
                            [s closeShiftLoginWindowSilent:YES];
                            [s.window makeKeyAndOrderFront:nil];
                            [NSApp activateIgnoringOtherApps:YES];
                            [s notifyMainUIState:@"signed_in" message:msg];
                        } else if (userInitiated && s.loginStatusLabel) {
                            s.loginStatusLabel.stringValue = @"Not signed in yet — finish signing in below";
                            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(3.0 * NSEC_PER_SEC)),
                                           dispatch_get_main_queue(), ^{
                                if (s.loginWebView) {
                                    [s updateLoginStatusForURL:s.loginWebView.URL];
                                }
                            });
                        }
                    });
                }];
            [task resume];
        });
    }];
}

#pragma mark - WKUIDelegate

- (WKWebView *)webView:(WKWebView *)webView
    createWebViewWithConfiguration:(WKWebViewConfiguration *)configuration
               forNavigationAction:(WKNavigationAction *)navigationAction
                    windowFeatures:(WKWindowFeatures *)windowFeatures {
    // Main app window: open external links in the user's default browser
    if (webView == self.webView) {
        if (navigationAction.request.URL) {
            [[NSWorkspace sharedWorkspace] openURL:navigationAction.request.URL];
        }
        return nil;
    }

    // Login window or child OAuth popup: keep popups inside our shared WebKit session
    if ([self isLoginOrPopupWebView:webView]) {
        CGFloat w = (windowFeatures.width && windowFeatures.width.doubleValue >= 360)
            ? windowFeatures.width.doubleValue : 520.0;
        CGFloat h = (windowFeatures.height && windowFeatures.height.doubleValue >= 400)
            ? windowFeatures.height.doubleValue : 680.0;

        NSRect popupRect = NSMakeRect(0, 0, w, h);
        NSWindowStyleMask style = NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                                  NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable;
        NSWindow *popupWin = [[NSWindow alloc] initWithContentRect:popupRect
                                                         styleMask:style
                                                           backing:NSBackingStoreBuffered
                                                             defer:NO];
        popupWin.title = @"Sign In";
        popupWin.delegate = self;
        popupWin.releasedWhenClosed = NO;
        popupWin.appearance = [NSAppearance appearanceNamed:NSAppearanceNameDarkAqua];
        popupWin.backgroundColor = [NSColor colorWithSRGBRed:0.051 green:0.059 blue:0.090 alpha:1.0];

        if (self.loginWindow) {
            NSRect f = self.loginWindow.frame;
            [popupWin setFrameOrigin:NSMakePoint(NSMidX(f) - w / 2.0 + 24.0, NSMidY(f) - h / 2.0 - 20.0)];
        } else {
            [popupWin center];
        }

        WKWebView *popupWV = [[WKWebView alloc] initWithFrame:popupRect configuration:configuration];
        popupWV.customUserAgent = kShiftSafariUserAgent;
        popupWV.UIDelegate = self;
        popupWV.navigationDelegate = self;
        popupWV.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
        popupWin.contentView = popupWV;

        [self.popupWindows addObject:popupWin];
        [self.popupWebViews addObject:popupWV];

        [popupWin makeKeyAndOrderFront:nil];
        [NSApp activateIgnoringOtherApps:YES];
        return popupWV;
    }

    return nil;
}

- (void)webViewDidClose:(WKWebView *)webView {
    NSUInteger idx = [self.popupWebViews indexOfObject:webView];
    if (idx != NSNotFound && idx < self.popupWindows.count) {
        NSWindow *pw = self.popupWindows[idx];
        [self.popupWebViews removeObjectAtIndex:idx];
        [self.popupWindows removeObjectAtIndex:idx];
        pw.delegate = nil;
        [pw close];

        if (self.loginWindow) {
            [self.loginWindow makeKeyAndOrderFront:nil];
        }
        __weak typeof(self) weakSelf = self;
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.4 * NSEC_PER_SEC)),
                       dispatch_get_main_queue(), ^{
            [weakSelf checkLoginCookiesForce:YES userInitiated:NO];
        });
    }
}

- (void)webView:(WKWebView *)webView
    runJavaScriptAlertPanelWithMessage:(NSString *)message
                      initiatedByFrame:(WKFrameInfo *)frame
                     completionHandler:(void (^)(void))completionHandler {
    (void)webView; (void)frame;
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = @"SHiFT Sign-In";
    alert.informativeText = message ?: @"";
    [alert addButtonWithTitle:@"OK"];
    [alert runModal];
    completionHandler();
}

- (void)webView:(WKWebView *)webView
    runJavaScriptConfirmPanelWithMessage:(NSString *)message
                        initiatedByFrame:(WKFrameInfo *)frame
                       completionHandler:(void (^)(BOOL))completionHandler {
    (void)webView; (void)frame;
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = @"SHiFT Sign-In";
    alert.informativeText = message ?: @"";
    [alert addButtonWithTitle:@"OK"];
    [alert addButtonWithTitle:@"Cancel"];
    NSModalResponse resp = [alert runModal];
    completionHandler(resp == NSAlertFirstButtonReturn);
}

#pragma mark - WKNavigationDelegate

- (void)webView:(WKWebView *)webView
    decidePolicyForNavigationAction:(WKNavigationAction *)navigationAction
                    decisionHandler:(void (^)(WKNavigationActionPolicy))decisionHandler {
    NSURL *u = navigationAction.request.URL;

    if (webView == self.webView) {
        if (u && ([u.scheme.lowercaseString isEqualToString:@"http"] ||
                  [u.scheme.lowercaseString isEqualToString:@"https"]) &&
            ![self isLocalhostURL:u]) {
            [[NSWorkspace sharedWorkspace] openURL:u];
            decisionHandler(WKNavigationActionPolicyCancel);
            return;
        }
        decisionHandler(WKNavigationActionPolicyAllow);
        return;
    }

    if ([self isLoginOrPopupWebView:webView]) {
        NSString *scheme = u.scheme.lowercaseString ?: @"";
        if ([scheme isEqualToString:@"https"] ||
            [scheme isEqualToString:@"http"] ||
            [scheme isEqualToString:@"about"] ||
            [scheme isEqualToString:@"blob"] ||
            [scheme isEqualToString:@"data"] ||
            scheme.length == 0) {
            decisionHandler(WKNavigationActionPolicyAllow);
        } else {
            decisionHandler(WKNavigationActionPolicyCancel);
        }
        return;
    }

    decisionHandler(WKNavigationActionPolicyAllow);
}

- (void)webView:(WKWebView *)webView didStartProvisionalNavigation:(WKNavigation *)navigation {
    (void)navigation;
    if (webView == self.loginWebView) {
        [self updateLoginStatusForURL:webView.URL];
    }
}

- (void)webView:(WKWebView *)webView didCommitNavigation:(WKNavigation *)navigation {
    (void)navigation;
    if (webView == self.loginWebView) {
        [self updateLoginStatusForURL:webView.URL];
    }
}

- (void)webView:(WKWebView *)webView didFinishNavigation:(WKNavigation *)navigation {
    (void)navigation;
    if (webView == self.loginWebView) {
        [self updateLoginStatusForURL:webView.URL];
        if ([self isShiftHost:webView.URL.host]) {
            [self checkLoginCookiesForce:YES userInitiated:NO];
        }
    } else if ([self.popupWebViews containsObject:webView]) {
        NSUInteger idx = [self.popupWebViews indexOfObject:webView];
        if (idx != NSNotFound && idx < self.popupWindows.count && webView.URL.host.length > 0) {
            self.popupWindows[idx].title = [NSString stringWithFormat:@"Sign In — %@", webView.URL.host];
        }
        if ([self isShiftHost:webView.URL.host]) {
            [self checkLoginCookiesForce:YES userInitiated:NO];
        }
    }
}

#pragma mark - NSWindowDelegate & App Lifecycle

- (void)windowWillClose:(NSNotification *)notification {
    NSWindow *closing = notification.object;
    if (closing == self.loginWindow) {
        if (self.cookiePollTimer) {
            [self.cookiePollTimer invalidate];
            self.cookiePollTimer = nil;
        }
        [self closeAllPopupWindows];
        self.loginWindow = nil;
        self.loginWebView = nil;
        self.loginStatusLabel = nil;
        self.verifyingSession = NO;
        self.lastCheckedCookieSig = nil;
        if (!self.loginSucceeded) {
            [self notifyMainUIState:@"closed" message:@"SHiFT sign-in window closed."];
        }
        return;
    }

    NSUInteger popupIdx = [self.popupWindows indexOfObject:closing];
    if (popupIdx != NSNotFound) {
        [self.popupWindows removeObjectAtIndex:popupIdx];
        if (popupIdx < self.popupWebViews.count) {
            [self.popupWebViews removeObjectAtIndex:popupIdx];
        }
        return;
    }

    if (closing == self.window) {
        [self closeShiftLoginWindowSilent:YES];
    }
}

- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)sender {
    (void)sender;
    return YES;
}

- (void)applicationWillTerminate:(NSNotification *)notification {
    (void)notification;
    [self closeShiftLoginWindowSilent:YES];
    [self.webView.configuration.userContentController removeScriptMessageHandlerForName:kShiftMessageHandlerName];
    if (self.serverTask && self.serverTask.isRunning) {
        [self.serverTask terminate];
    }
}

@end

int main(int argc, const char *argv[]) {
    (void)argc; (void)argv;
    @autoreleasepool {
        NSApplication *app = [NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        ShiftAppDelegate *delegate = [[ShiftAppDelegate alloc] init];
        app.delegate = delegate;
        [app run];
    }
    return 0;
}
