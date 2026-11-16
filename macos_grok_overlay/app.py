# Python libraries
import os
import sys
import time

# Apple libraries
import objc
from AppKit import *
from WebKit import *
from Quartz import *
from AVFoundation import AVCaptureDevice, AVMediaTypeAudio
from Foundation import (
    NSData,
    NSDate,
    NSDownloadsDirectory,
    NSMutableURLRequest,
    NSObject,
    NSOperationQueue,
    NSUserDefaults,
    NSSearchPathForDirectoriesInDomains,
    NSTimer,
    NSUserDomainMask,
    NSURL,
    NSURLRequest,
    NSURLRequestReloadIgnoringLocalCacheData,
    NSURLSession,
)

# Local libraries
from .constants import (
    ALWAYS_ON_TOP_DEFAULTS_KEY,
    APP_TITLE,
    CORNER_RADIUS,
    DRAG_AREA_HEIGHT,
    LOGO_BLACK_PATH,
    LOGO_WHITE_PATH,
    FRAME_SAVE_NAME,
    STATUS_ITEM_CONTEXT,
    WEBSITE,
)
from .launcher import (
    install_startup,
    uninstall_startup,
)
from .listener import (
    global_show_hide_listener,
    load_custom_launcher_trigger,
    set_custom_launcher_trigger,
)
from .usage import (
    CREDITS_URL,
    USAGE_POLL_SECONDS,
    classify_usage_response,
    cookie_header,
    load_grok_access_token,
    menu_bar_title,
    reset_menu_title,
    usage_menu_title,
)
from .web_policy import (
    always_on_top_enabled,
    is_grok_origin,
    is_internal_navigation,
    macos_major_version,
    safari_user_agent,
    unique_download_path,
)


def read_always_on_top():
    defaults = NSUserDefaults.standardUserDefaults()
    stored = defaults.objectForKey_(ALWAYS_ON_TOP_DEFAULTS_KEY)
    if stored is None:
        return always_on_top_enabled(None)
    return always_on_top_enabled(bool(defaults.boolForKey_(ALWAYS_ON_TOP_DEFAULTS_KEY)))


def _url_is_internal(url):
    if url is None:
        return False
    try:
        host = url.host()
        path = url.path()
    except Exception:
        return False
    return is_internal_navigation(str(host or ""), str(path or ""))


def overlay_collection_behavior():
    """Spaces and fullscreen flags for a floating overlay.

    The same set is applied again after wake and display changes. macOS
    drops collection behavior across those events, which leaves the window
    on one Space. Full Screen Auxiliary is what lets it draw over a
    full-screen app. CanJoinAllApplications is the macOS 13+ overlay flag.
    """
    behavior = (
        NSWindowCollectionBehaviorCanJoinAllSpaces
        | NSWindowCollectionBehaviorStationary
        | NSWindowCollectionBehaviorFullScreenAuxiliary
        | NSWindowCollectionBehaviorFullScreenDisallowsTiling
    )
    if macos_major_version() >= 13:
        behavior |= globals().get("NSWindowCollectionBehaviorCanJoinAllApplications", 0)
    return behavior


# Custom window (contains entire application).
class AppWindow(NSWindow):
    # Explicitly allow key window status
    def canBecomeKeyWindow(self):
        return True

    # Required to capture "Command+..." sequences.
    def keyDown_(self, event):
        self.delegate().keyDown_(event)


# Custom view (contains click-and-drag area on top sliver of overlay).
class DragArea(NSView):
    def initWithFrame_(self, frame):
        objc.super(DragArea, self).initWithFrame_(frame)
        self.setWantsLayer_(True)
        return self

    # macOS 27's NSView default is YES, so the system starts its own window
    # drag. That drag fights performWindowDragWithEvent_ and the window
    # stutters. Keep the system path off and follow the pointer directly.
    def mouseDownCanMoveWindow(self):
        return False

    def mouseDown_(self, event):
        window = self.window()
        if window is not None:
            window.performWindowDragWithEvent_(event)

    # Used to update top-bar background to (roughly) match app color.
    def setBackgroundColor_(self, color):
        self.layer().setBackgroundColor_(color.CGColor())


# The main delegate for running the overlay app.
class AppDelegate(NSObject):
    # The main application setup.
    def applicationDidFinishLaunching_(self, notification):
        # Run as accessory app
        NSApp.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
        # Create a borderless, floating, resizable window
        self.window = AppWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(500, 200, 550, 580),
            NSWindowStyleMaskBorderless | NSWindowStyleMaskResizable,
            # NSBorderlessWindowMask | NSResizableWindowMask,  # Worked BEFORE Tahoe update
            NSBackingStoreBuffered,
            False
        )
        self._always_on_top = read_always_on_top()
        self.restoreWindowBehavior_(None)
        # Save the last position and size
        self.window.setFrameAutosaveName_(FRAME_SAVE_NAME)
        # Create the webview for the main application.
        config = WKWebViewConfiguration.alloc().init()
        config.preferences().setJavaScriptCanOpenWindowsAutomatically_(True)
        # Private preference from before the media-capture delegate existed.
        # A missing key must not prevent the overlay from launching.
        try:
            config.preferences().setValue_forKey_(True, "mediaDevicesEnabled")
        except Exception as exc:
            print(f"Could not set the legacy media-devices preference: {exc}", flush=True)
        # Initialize the WebView with a frame
        self.webview = WKWebView.alloc().initWithFrame_configuration_(
            ((0, 0), (800, 600)),  # Frame: origin (0,0), size (800x600)
            config
        )
        self.webview.setUIDelegate_(self)
        self.webview.setNavigationDelegate_(self)
        self.webview.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)  # Resizes with window
        # Match the Safari version to the running macOS release. A Safari 17
        # token is rejected or served a reduced page on current grok.com.
        self.webview.setCustomUserAgent_(safari_user_agent())
        # Make window transparent so that the corners can be rounded
        self.window.setOpaque_(False)
        self.window.setBackgroundColor_(NSColor.clearColor())
        # Set up content view with rounded corners
        content_view = NSView.alloc().initWithFrame_(self.window.contentView().bounds())
        content_view.setWantsLayer_(True)
        content_view.layer().setCornerRadius_(CORNER_RADIUS)
        content_view.layer().setBackgroundColor_(NSColor.whiteColor().CGColor())
        self.window.setContentView_(content_view)
        # Set up drag area (top sliver, full width)
        content_bounds = content_view.bounds()
        self.drag_area = DragArea.alloc().initWithFrame_(
            NSMakeRect(0, content_bounds.size.height - DRAG_AREA_HEIGHT, content_bounds.size.width, DRAG_AREA_HEIGHT)
        )
        content_view.addSubview_(self.drag_area)
        # Add close button to the drag area
        close_button = NSButton.alloc().initWithFrame_(NSMakeRect(5, 5, 20, 20))
        close_button.setBordered_(False)
        close_button.setImage_(NSImage.imageWithSystemSymbolName_accessibilityDescription_("xmark.circle.fill", None))
        close_button.setTarget_(self)
        close_button.setAction_("hideWindow:")
        self.drag_area.addSubview_(close_button)
        # Update the webview sizinug and insert it below drag area.
        content_view.addSubview_(self.webview)
        self.webview.setFrame_(NSMakeRect(0, 0, content_bounds.size.width, content_bounds.size.height - DRAG_AREA_HEIGHT))
        # Contat the target website.
        url = NSURL.URLWithString_(WEBSITE)
        request = NSURLRequest.requestWithURL_(url)
        self.webview.loadRequest_(request)
        # Set up script message handler for background color changes
        configuration = self.webview.configuration()
        user_content_controller = configuration.userContentController()
        user_content_controller.addScriptMessageHandler_name_(self, "backgroundColorHandler")
        # Inject JavaScript to monitor background color changes
        script = """
            function _post(bg){try{const h=window.webkit?.messageHandlers?.backgroundColorHandler;h&&h.postMessage(bg);}catch(e){}}
            function _getColor(el){if(!el) return null; const c=getComputedStyle(el).backgroundColor; return (!c||c==='rgba(0, 0, 0, 0)'||c==='transparent')?null:c;}
            function sendBackgroundColor(){
                const bg=_getColor(document.body)||_getColor(document.documentElement)||'rgb(255,255,255)';
                _post(bg);
            }
            document.addEventListener('DOMContentLoaded', sendBackgroundColor);
            window.addEventListener('load', sendBackgroundColor);
            new MutationObserver(sendBackgroundColor).observe(document.documentElement,{attributes:true,attributeFilter:['style'],subtree:true,childList:true});
        """
        user_script = WKUserScript.alloc().initWithSource_injectionTime_forMainFrameOnly_(script, WKUserScriptInjectionTimeAtDocumentEnd, True)
        user_content_controller.addUserScript_(user_script)
        # Create status bar item with logo
        # Variable length so the weekly usage percent can sit beside the logo.
        self.status_item = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
        self._usage_fetched_at = 0.0
        script_dir = os.path.dirname(os.path.abspath(__file__))
        logo_white_path = os.path.join(script_dir, LOGO_WHITE_PATH)
        self.logo_white = NSImage.alloc().initWithContentsOfFile_(logo_white_path)
        self.logo_white.setSize_(NSSize(18, 18))
        logo_black_path = os.path.join(script_dir, LOGO_BLACK_PATH)
        self.logo_black = NSImage.alloc().initWithContentsOfFile_(logo_black_path)
        self.logo_black.setSize_(NSSize(18, 18))
        # Set the initial logo image based on the current appearance
        self.updateStatusItemImage()
        status_button = self.status_item.button()
        if status_button is not None:
            status_button.setImagePosition_(NSImageLeft)
            status_button.setTitle_("")
        # Observe system appearance changes
        self.status_item.button().addObserver_forKeyPath_options_context_(
            self, "effectiveAppearance", NSKeyValueObservingOptionNew, STATUS_ITEM_CONTEXT
        )
        # Create status bar menu
        menu = NSMenu.alloc().init()
        # Create and configure menu items with explicit targets
        show_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Show "+APP_TITLE, "showWindow:", "")
        show_item.setTarget_(self)
        menu.addItem_(show_item)
        hide_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Hide "+APP_TITLE, "hideWindow:", "h")
        hide_item.setTarget_(self)
        menu.addItem_(hide_item)
        self.always_on_top_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Always on Top", "toggleAlwaysOnTop:", ""
        )
        self.always_on_top_item.setTarget_(self)
        menu.addItem_(self.always_on_top_item)
        self.updateAlwaysOnTopItem()
        home_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Home", "goToWebsite:", "g")
        home_item.setTarget_(self)
        menu.addItem_(home_item)
        self.usage_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Usage", "", "")
        self.usage_item.setEnabled_(False)
        menu.addItem_(self.usage_item)
        self.usage_reset_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Resets", "", "")
        self.usage_reset_item.setEnabled_(False)
        self.usage_reset_item.setHidden_(True)
        menu.addItem_(self.usage_reset_item)
        clear_data_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Clear Web Cache", "clearWebViewData:", "")
        clear_data_item.setTarget_(self)
        menu.addItem_(clear_data_item)
        # Microphone.
        mic_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Request Microphone Access", "requestMicrophoneAccess:", "")
        mic_item.setTarget_(self)
        menu.addItem_(mic_item)
        # Intall / uninstall autolauncher.
        install_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Install Autolauncher", "install:", "")
        install_item.setTarget_(self)
        menu.addItem_(install_item)
        uninstall_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Uninstall Autolauncher", "uninstall:", "")
        uninstall_item.setTarget_(self)
        menu.addItem_(uninstall_item)
        # ----------------------------------------
        menu.addItem_(NSMenuItem.separatorItem())
        # Trigger.
        set_trigger_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Set New Trigger", "setTrigger:", "")
        set_trigger_item.setTarget_(self)
        menu.addItem_(set_trigger_item)
        trigger_label = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Current Trigger", "", "")
        trigger_label.setEnabled_(False)
        menu.addItem_(trigger_label)
        self.trigger_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("", "", "")
        self.trigger_item.setEnabled_(False)
        menu.addItem_(self.trigger_item)
        menu.addItem_(NSMenuItem.separatorItem())
        # ----------------------------------------
        # Quit.
        quit_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Quit", "terminate:", "q")
        quit_item.setTarget_(NSApp)
        menu.addItem_(quit_item)
        # Set the menu for the status item
        self.status_item.setMenu_(menu)
        # Add resize observer
        NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
            self, 'windowDidResize:', NSWindowDidResizeNotification, self.window
        )
        # Sleep and display changes drop the Spaces behavior set at launch.
        NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
            self, 'restoreWindowBehavior:', NSApplicationDidChangeScreenParametersNotification, None
        )
        NSWorkspace.sharedWorkspace().notificationCenter().addObserver_selector_name_object_(
            self, 'restoreWindowBehavior:', NSWorkspaceDidWakeNotification, None
        )
        # Create the event tap for key-down events
        tap = CGEventTapCreate(
            kCGSessionEventTap, # Tap at the session level
            kCGHeadInsertEventTap, # Insert at the head of the event queue
            kCGEventTapOptionDefault, # Actively filter events
            CGEventMaskBit(kCGEventKeyDown), # Capture key-down events
            global_show_hide_listener(self), # Your callback function
            None # Optional user info (refcon)
        )
        self.event_tap = tap
        if tap:
            # Integrate the tap into the run loop
            source = CFMachPortCreateRunLoopSource(None, tap, 0)
            CFRunLoopAddSource(CFRunLoopGetCurrent(), source, kCFRunLoopCommonModes)
            CGEventTapEnable(tap, True)
            # CFRunLoopRun() # Start the run loop (causes HANG as of Tahoe)
        else:
            print("Failed to create event tap.")
            print("Grant Accessibility access for this app. If System Settings also lists it under Input Monitoring, allow that too.")
            request_listen = globals().get("CGRequestListenEventAccess")
            if request_listen is not None:
                try:
                    request_listen()
                except Exception as exc:
                    print(f"Could not request Input Monitoring access: {exc}", flush=True)
        # Load the custom launch trigger if the user set it.
        load_custom_launcher_trigger(self)
        # Set the delegate of the window to this parent application.
        self.window.setDelegate_(self)
        self.usage_timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            USAGE_POLL_SECONDS, self, "refreshUsage:", None, True
        )
        # Make sure this window is shown and focused.
        self.showWindow_(None)

    # Logic to show the overlay, make it the key window, and focus on the typing area.
    def showWindow_(self, sender):
        # hide_ leaves the process hidden. Unhide before ordering the window
        # forward. activateIgnoringOtherApps: is the call that still takes
        # focus from the front app; NSApp.activate does not promise that.
        NSApp.unhide_(None)
        self.window.makeKeyAndOrderFront_(None)
        NSApp.activateIgnoringOtherApps_(True)
        self.window.orderFrontRegardless()
        # Execute the JavaScript to focus the textarea in the WKWebView
        self.webview.evaluateJavaScript_completionHandler_(
            "[...document.querySelectorAll('textarea')].sort((a,b)=>a.contains(b)?-1:b.contains(a)?1:0).pop()?.focus();",
            None
        )

    # Hide the overlay and allow focus to return to the next visible application.
    def hideWindow_(self, sender):
        NSApp.hide_(None)
    
    # Go to the default landing website for the overlay (in case accidentally navigated away).
    def goToWebsite_(self, sender):
        url = NSURL.URLWithString_(WEBSITE)
        request = NSURLRequest.requestWithURL_(url)
        self.webview.loadRequest_(request)
    
    # Clear the webview cache data (in case cookies cause errors).
    def clearWebViewData_(self, sender):
        dataStore = self.webview.configuration().websiteDataStore()
        dataTypes = WKWebsiteDataStore.allWebsiteDataTypes()
        dataStore.removeDataOfTypes_modifiedSince_completionHandler_(
            dataTypes,
            NSDate.distantPast(),
            lambda: print("Data cleared")
        )

    # Explicitly request microphone permission from macOS.
    def requestMicrophoneAccess_(self, sender):
        try:
            AVCaptureDevice.requestAccessForMediaType_completionHandler_(
                AVMediaTypeAudio,
                lambda granted: print(f"Microphone access {'granted' if granted else 'denied'}.", flush=True)
            )
        except Exception as e:
            print(f"Failed to request microphone access: {e}", flush=True)

    # Go to the default landing website for the overlay (in case accidentally navigated away).
    def install_(self, sender):
        if install_startup():
            # Exit the current process since a new one will launch.
            print("Installation successful, exiting.", flush=True)
            NSApp.terminate_(None)
        else:
            print("Installation unsuccessful.", flush=True)

    # Go to the default landing website for the overlay (in case accidentally navigated away).
    def uninstall_(self, sender):
        if uninstall_startup():
            NSApp.hide_(None)

    # Handle the 'Set Trigger' menu item click.
    def setTrigger_(self, sender):
        set_custom_launcher_trigger(self)

    def updateTriggerMenu(self, key_string=""):
        self.trigger_item.setTitle_("    " + key_string)

    # For capturing key commands while the key window (in focus).
    def keyDown_(self, event):
        modifiers = event.modifierFlags()
        key_command = modifiers & NSEventModifierFlagCommand
        key_alt = modifiers & NSEventModifierFlagOption
        key_shift = modifiers & NSEventModifierFlagShift
        key_control = modifiers & NSEventModifierFlagControl
        key = event.charactersIgnoringModifiers()
        # Command (NOT alt)
        if (key_command or key_control) and (not key_alt):
            # Select all
            if key == 'a':
                self.window.firstResponder().selectAll_(None)
            # Copy
            elif key == 'c':
                self.window.firstResponder().copy_(None)
            # Cut
            elif key == 'x':
                self.window.firstResponder().cut_(None)
            # Paste
            elif key == 'v':
                self.window.firstResponder().paste_(None)
            # Hide
            elif key == 'h':
                self.hideWindow_(None)
            # Quit
            elif key == 'q':
                NSApp.terminate_(None)
            # # Undo (causes crash for some reason)
            # elif key == 'z':
            #     self.window.firstResponder().undo_(None)

    def restoreWindowBehavior_(self, notification):
        # Wake and display changes clear collection behavior. Put back the
        # set that matches the menu toggle, not always the floating one.
        self.applyAlwaysOnTop()

    def applyAlwaysOnTop(self):
        if self._always_on_top:
            self.window.setLevel_(NSFloatingWindowLevel)
            self.window.setCollectionBehavior_(overlay_collection_behavior())
            return
        self.window.setLevel_(NSNormalWindowLevel)
        self.window.setCollectionBehavior_(NSWindowCollectionBehaviorDefault)

    def updateAlwaysOnTopItem(self):
        item = getattr(self, "always_on_top_item", None)
        if item is None:
            return
        state = NSControlStateValueOn if self._always_on_top else NSControlStateValueOff
        item.setState_(state)

    def toggleAlwaysOnTop_(self, sender):
        self._always_on_top = not self._always_on_top
        NSUserDefaults.standardUserDefaults().setBool_forKey_(
            self._always_on_top, ALWAYS_ON_TOP_DEFAULTS_KEY
        )
        self.applyAlwaysOnTop()
        self.updateAlwaysOnTopItem()

    # Handler for when the window resizes (adjusts the drag area).
    def windowDidResize_(self, notification):
        bounds = self.window.contentView().bounds()
        w, h = bounds.size.width, bounds.size.height
        self.drag_area.setFrame_(NSMakeRect(0, h - DRAG_AREA_HEIGHT, w, DRAG_AREA_HEIGHT))
        self.webview.setFrame_(NSMakeRect(0, 0, w, h - DRAG_AREA_HEIGHT))

    def webView_decidePolicyForNavigationAction_decisionHandler_(self, webview, action, decisionHandler):
        try:
            download = False
            if action.respondsToSelector_("shouldPerformDownload"):
                download = bool(action.shouldPerformDownload())
            if download:
                decisionHandler(WKNavigationActionPolicyDownload)
                return
            request = action.request()
            url = request.URL() if request is not None else None
            internal = _url_is_internal(url)
            if action.targetFrame() is None:
                if internal and request is not None:
                    webview.loadRequest_(request)
                elif url is not None:
                    NSWorkspace.sharedWorkspace().openURL_(url)
                decisionHandler(WKNavigationActionPolicyCancel)
                return
            if action.navigationType() == WKNavigationTypeLinkActivated and not internal:
                if url is not None:
                    NSWorkspace.sharedWorkspace().openURL_(url)
                decisionHandler(WKNavigationActionPolicyCancel)
                return
        except Exception as exc:
            print(f"Navigation policy failed: {exc}", flush=True)
            decisionHandler(WKNavigationActionPolicyAllow)
            return
        decisionHandler(WKNavigationActionPolicyAllow)

    def webView_didFinishNavigation_(self, webview, navigation):
        self.refreshUsage_(None)

    def refreshUsage_(self, sender):
        """Ask grok.com for the weekly usage percent on the signed-in account."""
        webview = getattr(self, "webview", None)
        if webview is None or getattr(self, "_usage_in_flight", False):
            return
        now = time.monotonic()
        if now - getattr(self, "_usage_fetched_at", 0.0) < 10:
            return
        self._usage_in_flight = True
        self._usage_fetched_at = now
        try:
            store = webview.configuration().websiteDataStore().httpCookieStore()
            store.getAllCookies_(self._usageCookies_)
        except Exception as exc:
            self._usage_in_flight = False
            self._usage_fetched_at = 0.0
            print(f"Could not read the grok.com session: {exc}", flush=True)

    def _usageCookies_(self, cookies):
        pairs = []
        try:
            for cookie in cookies or []:
                pairs.append((
                    str(cookie.name() or ""),
                    str(cookie.value() or ""),
                    str(cookie.domain() or ""),
                ))
        except Exception as exc:
            print(f"Could not read grok.com cookies: {exc}", flush=True)
            pairs = []
        header = cookie_header(pairs)
        if header:
            self._requestUsage_authorization_triedBearer_(header, None, False)
            return
        token = load_grok_access_token()
        if token:
            self._requestUsage_authorization_triedBearer_("", "Bearer " + token, True)
            return
        self._usage_in_flight = False
        self._showUsage_reading_status_nbytesOnMain_("signed_out", None, 0, 0)

    def _requestUsage_authorization_triedBearer_(self, cookie_value, authorization, tried_bearer):
        request = NSMutableURLRequest.requestWithURL_cachePolicy_timeoutInterval_(
            NSURL.URLWithString_(CREDITS_URL),
            NSURLRequestReloadIgnoringLocalCacheData,
            15.0,
        )
        request.setHTTPMethod_("POST")
        body = b"\x00\x00\x00\x00\x00"
        request.setHTTPBody_(NSData.dataWithBytes_length_(body, len(body)))
        request.setValue_forHTTPHeaderField_("application/grpc-web+proto", "Content-Type")
        request.setValue_forHTTPHeaderField_("application/grpc-web+proto", "Accept")
        request.setValue_forHTTPHeaderField_("1", "x-grpc-web")
        request.setValue_forHTTPHeaderField_("https://grok.com", "Origin")
        request.setValue_forHTTPHeaderField_("https://grok.com/?_s=usage", "Referer")
        request.setValue_forHTTPHeaderField_("macos-grok-overlay", "User-Agent")
        if cookie_value:
            request.setValue_forHTTPHeaderField_(cookie_value, "Cookie")
        if authorization:
            request.setValue_forHTTPHeaderField_(authorization, "Authorization")

        def finished(data, response, error):
            self._usageFinished_response_error_triedBearer_(
                data, response, error, bool(tried_bearer)
            )

        try:
            task = NSURLSession.sharedSession().dataTaskWithRequest_completionHandler_(request, finished)
            task.resume()
        except Exception as exc:
            self._usage_in_flight = False
            print(f"Could not ask grok.com for usage: {exc}", flush=True)

    def _usageFinished_response_error_triedBearer_(self, data, response, error, tried_bearer):
        status = 0
        header_status = None
        raw = b""
        if response is not None and response.respondsToSelector_("statusCode"):
            try:
                status = int(response.statusCode())
            except Exception:
                status = 0
        if response is not None and response.respondsToSelector_("allHeaderFields"):
            try:
                for key, value in response.allHeaderFields().items():
                    if str(key).lower() == "grpc-status":
                        header_status = str(value)
                        break
            except Exception:
                header_status = None
        if data is not None:
            try:
                raw = bytes(data)
            except Exception:
                raw = b""
        kind, reading = classify_usage_response(status, header_status, raw)
        if kind != "reading" and not tried_bearer:
            token = load_grok_access_token()
            if token:
                self._requestUsage_authorization_triedBearer_("", "Bearer " + token, True)
                return
        if error is not None and status == 0 and not getattr(self, "_usage_error_logged", False):
            self._usage_error_logged = True
            print(f"Could not reach grok.com usage: {error.localizedDescription()}", flush=True)
        self._usage_in_flight = False
        self._showUsage_reading_status_nbytesOnMain_(kind, reading, status, len(raw))

    def _showUsage_reading_status_nbytesOnMain_(self, kind, reading, status, nbytes):
        def apply():
            self._showUsage_reading_status_nbytes_(kind, reading, status, nbytes)
        NSOperationQueue.mainQueue().addOperationWithBlock_(apply)

    def _showUsage_reading_status_nbytes_(self, kind, reading, status, nbytes):
        button = self.status_item.button() if getattr(self, "status_item", None) is not None else None
        if kind == "keep" or button is None:
            if kind == "keep" and not getattr(self, "_usage_empty_logged", False):
                self._usage_empty_logged = True
                print(f"Usage reply had no percent (HTTP {status}, {nbytes} bytes).", flush=True)
            return
        if kind == "signed_out":
            button.setTitle_("")
            self.usage_item.setTitle_("Usage: sign in on grok.com")
            self.usage_reset_item.setHidden_(True)
            if not getattr(self, "_usage_signed_out_logged", False):
                self._usage_signed_out_logged = True
                print("Usage: sign in on grok.com to show the weekly percent.", flush=True)
            return
        title = menu_bar_title(reading.percent)
        if title != getattr(self, "_usage_title", None):
            self._usage_title = title
            print(f"Weekly usage:{title}", flush=True)
        button.setTitle_(title)
        self.usage_item.setTitle_(usage_menu_title(reading))
        reset = reset_menu_title(reading)
        if reset:
            self.usage_reset_item.setTitle_(reset)
            self.usage_reset_item.setHidden_(False)
        else:
            self.usage_reset_item.setHidden_(True)

    def webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(self, webview, configuration, action, features):
        request = action.request() if action is not None else None
        url = request.URL() if request is not None else None
        if _url_is_internal(url) and request is not None:
            webview.loadRequest_(request)
        elif url is not None:
            NSWorkspace.sharedWorkspace().openURL_(url)
        return None

    def webView_navigationAction_didBecomeDownload_(self, webview, action, download):
        download.setDelegate_(self)
        self._active_download = download

    def webView_navigationResponse_didBecomeDownload_(self, webview, response, download):
        download.setDelegate_(self)
        self._active_download = download

    def download_decideDestinationUsingResponse_suggestedFilename_completionHandler_(self, download, response, filename, completionHandler):
        try:
            directories = NSSearchPathForDirectoriesInDomains(
                NSDownloadsDirectory, NSUserDomainMask, True
            )
            directory = directories[0] if directories else os.path.expanduser("~/Downloads")
            path = unique_download_path(directory, filename)
            completionHandler(NSURL.fileURLWithPath_(path))
        except Exception as exc:
            print(f"Could not choose a download destination: {exc}", flush=True)
            completionHandler(None)

    def download_didFailWithError_(self, download, error):
        print(f"Download failed: {error}", flush=True)

    def webView_requestMediaCapturePermissionForOrigin_initiatedByFrame_type_decisionHandler_(self, webview, origin, frame, captureType, decisionHandler):
        decision = WKPermissionDecisionDeny
        try:
            host = origin.host() if origin is not None else ""
            if is_grok_origin(str(host or "")):
                decision = WKPermissionDecisionGrant
        except Exception as exc:
            print(f"Media capture permission check failed: {exc}", flush=True)
        decisionHandler(decision)

    def webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(self, webview, parameters, frame, completionHandler):
        # Setting a UI delegate without this method makes WebKit cancel
        # every file picker. grok.com uses that picker for attachments.
        try:
            panel = NSOpenPanel.openPanel()
            panel.setCanChooseFiles_(True)
            allows_directories = False
            allows_multiple = False
            if parameters is not None:
                if parameters.respondsToSelector_("allowsDirectories"):
                    allows_directories = bool(parameters.allowsDirectories())
                if parameters.respondsToSelector_("allowsMultipleSelection"):
                    allows_multiple = bool(parameters.allowsMultipleSelection())
            panel.setCanChooseDirectories_(allows_directories)
            panel.setAllowsMultipleSelection_(allows_multiple)
            if panel.runModal() == NSModalResponseOK:
                completionHandler(list(panel.URLs()))
            else:
                completionHandler(None)
        except Exception as exc:
            print(f"File panel failed: {exc}", flush=True)
            completionHandler(None)

    # Handler for setting the background color based on the web page background color.
    def userContentController_didReceiveScriptMessage_(self, userContentController, message):
        if message.name() == "backgroundColorHandler":
            bg_color_str = message.body()
            # Convert CSS color to NSColor (assuming RGB for simplicity)
            if bg_color_str.startswith("rgb") and ("(" in bg_color_str) and (")" in bg_color_str):
                rgb_values = [float(val) for val in bg_color_str[bg_color_str.index("(")+1:bg_color_str.index(")")].split(",")]
                r, g, b = [val / 255.0 for val in rgb_values[:3]]
                color = NSColor.colorWithCalibratedRed_green_blue_alpha_(r, g, b, 1.0)
                self.drag_area.setBackgroundColor_(color)

    # Logic for checking what color the logo in the status bar should be, and setting appropriate logo.
    def updateStatusItemImage(self):
        appearance = self.status_item.button().effectiveAppearance()
        webview = getattr(self, "webview", None)
        if webview is not None:
            webview.setAppearance_(appearance)
        if appearance.bestMatchFromAppearancesWithNames_([NSAppearanceNameAqua, NSAppearanceNameDarkAqua]) == NSAppearanceNameDarkAqua:
            self.status_item.button().setImage_(self.logo_white)
        else:
            self.status_item.button().setImage_(self.logo_black)

    # Observer that is triggered whenever the color of the status bar logo might need to be updated.
    def observeValueForKeyPath_ofObject_change_context_(self, keyPath, object, change, context):
        if context == STATUS_ITEM_CONTEXT and keyPath == "effectiveAppearance":
            self.updateStatusItemImage()

    # System triggered appearance changes that might affect logo color.
    def appearanceDidChange_(self, notification):
        # Update the logo image when the system appearance changes
        self.updateStatusItemImage()
