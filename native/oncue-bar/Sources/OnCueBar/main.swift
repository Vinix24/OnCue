import AppKit
import Carbon.HIToolbox
import OnCueBarCore
import os
import WebKit

let bundleId = Bundle.main.bundleIdentifier ?? "nl.vnxdigital.oncue.bar"
let log = Logger(subsystem: bundleId, category: "bar")

let gripWidth = BarLayout.gripWidth
let webSize = BarLayout.webSize
let panelSize = BarLayout.panelSize
let margin = BarLayout.margin

/// Keeps the process source alive; a deallocated source stops sending events.
var parentWatch: DispatchSourceProtocol?

/// Ends the bar when the OnCue process that started it exits. SIGKILL, a crash or a Force
/// Quit gives the launcher no chance to stop the bar, so the bar watches its parent itself.
func watchParent(_ pid: Int32) -> DispatchSourceProtocol {
    let source = DispatchSource.makeProcessSource(identifier: pid_t(pid), eventMask: .exit, queue: .main)
    source.setEventHandler { NSApp.terminate(nil) }
    source.resume()
    return source
}

/// Native texts from the server's own catalog (`/api/config` names the language, `/i18n/<lang>.json`
/// holds the strings), the same source the pages read. English until the catalog arrives.
final class BarTexts {
    private let lock = NSLock()
    private var strings: [String: String] = [:]
    private var menuStrings: [String: String] = [:]
    private var latestFetch = 0

    func text(_ key: String, fallback: String) -> String {
        lock.lock(); defer { lock.unlock() }
        return strings[key] ?? fallback
    }

    func menuText(_ key: String) -> String? {
        lock.lock(); defer { lock.unlock() }
        return menuStrings[key]
    }

    /// Fetches the catalogue; `completion` runs on the main thread afterwards, also
    /// when the fetch fails, so the caller can refresh labels that use fallbacks.
    func fetch(port: Int, completion: (() -> Void)? = nil) {
        lock.lock()
        latestFetch += 1
        let generation = latestFetch
        lock.unlock()
        let base = "http://127.0.0.1:\(port)"
        let finish = { DispatchQueue.main.async { completion?() } }
        var request = URLRequest(url: URL(string: "\(base)/api/config")!)
        request.timeoutInterval = 3
        URLSession.shared.dataTask(with: request) { [weak self] data, _, _ in
            guard let data,
                  let config = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let language = config["language"] as? String,
                  language.allSatisfy({ $0.isLetter }),
                  let url = URL(string: "\(base)/i18n/\(language).json") else {
                finish()
                return
            }
            var catalogRequest = URLRequest(url: url)
            catalogRequest.timeoutInterval = 3
            URLSession.shared.dataTask(with: catalogRequest) { data, _, _ in
                defer { finish() }
                guard let data,
                      let catalog = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                      let recorder = catalog["recorder"] as? [String: String] else { return }
                guard let self else { return }
                self.lock.lock(); defer { self.lock.unlock() }
                // A slow answer from before a language change must not replace a newer one.
                guard generation == self.latestFetch else { return }
                self.strings = recorder
                self.menuStrings = catalog["native_menu"] as? [String: String] ?? [:]
            }.resume()
        }.resume()
    }
}

let barTexts = BarTexts()

func quitMenu(target: AnyObject, action: Selector) -> NSMenu {
    let menu = NSMenu()
    let item = NSMenuItem(title: barTexts.text("bar_quit", fallback: "Quit OnCue"), action: action, keyEquivalent: "")
    item.target = target
    menu.addItem(item)
    return menu
}

/// Drag handle: moves the window without activating the app.
final class GripView: NSView {
    var onRightClick: ((NSEvent, NSView) -> Void)?
    override func mouseDown(with event: NSEvent) { window?.performDrag(with: event) }
    override func rightMouseDown(with event: NSEvent) { onRightClick?(event, self) }
    override func draw(_ dirtyRect: NSRect) {
        NSColor.textBackgroundColor.setFill()
        bounds.fill()
        NSColor.textColor.setFill()
        for dy in stride(from: -8 as CGFloat, through: 8, by: 8) {
            for dx in [-2 as CGFloat, 2] {
                NSBezierPath(ovalIn: NSRect(x: bounds.midX + dx - 1.25, y: bounds.midY + dy - 1.25, width: 2.5, height: 2.5)).fill()
            }
        }
    }
}

/// Borderless X at the right edge of the panel. It lives outside the web view so
/// it also works when the page shows the "connection lost" view.
final class CloseButton: NSButton {
    private let normalTint = NSColor.secondaryLabelColor
    private let hoverTint = NSColor.textColor
    private var trackingArea: NSTrackingArea?

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        isBordered = false
        imagePosition = .imageOnly
        contentTintColor = normalTint
        image = NSImage(systemSymbolName: "xmark", accessibilityDescription: nil)
        image?.isTemplate = true
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let trackingArea { removeTrackingArea(trackingArea) }
        let area = NSTrackingArea(
            rect: bounds,
            options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
            owner: self,
            userInfo: nil
        )
        addTrackingArea(area)
        trackingArea = area
    }

    override func mouseEntered(with event: NSEvent) { contentTintColor = hoverTint }
    override func mouseExited(with event: NSEvent) { contentTintColor = normalTint }

    override func draw(_ dirtyRect: NSRect) {
        NSColor.textBackgroundColor.setFill()
        bounds.fill()
        NSColor.separatorColor.setFill()
        NSRect(x: 0, y: 6, width: 1, height: bounds.height - 12).fill()
        super.draw(dirtyRect)
    }
}

final class BarWebView: WKWebView {
    var quitMenuProvider: (() -> NSMenu)?
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func willOpenMenu(_ menu: NSMenu, with event: NSEvent) {
        guard let custom = quitMenuProvider?() else { return }
        menu.removeAllItems()
        for item in custom.items {
            custom.removeItem(item)
            menu.addItem(item)
        }
    }
}

final class BarController: NSObject, WKNavigationDelegate, WKScriptMessageHandler {
    let port: Int
    let shellMode: Bool
    let panel: NSPanel
    let webView: BarWebView
    let closeButton: CloseButton
    var retryScheduled = false

    var barURL: URL { URL(string: "http://127.0.0.1:\(port)/bar")! }

    init(port: Int, shellMode: Bool = false) {
        self.port = port
        self.shellMode = shellMode
        webView = BarWebView(frame: BarLayout.webFrame)
        closeButton = CloseButton(frame: BarLayout.closeButtonFrame)
        panel = NSPanel(
            contentRect: NSRect(origin: .zero, size: panelSize),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        super.init()
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = false
        panel.becomesKeyOnlyIfNeeded = true
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.hasShadow = true

        let content = NSView(frame: NSRect(origin: .zero, size: panelSize))
        let grip = GripView(frame: NSRect(x: 0, y: 0, width: gripWidth, height: webSize.height))
        content.addSubview(grip)
        let makeMenu = { [unowned self] in quitMenu(target: self, action: #selector(self.quitOnCue)) }
        grip.onRightClick = { event, view in NSMenu.popUpContextMenu(makeMenu(), with: event, for: view) }
        webView.quitMenuProvider = makeMenu
        webView.navigationDelegate = self
        webView.setValue(false, forKey: "drawsBackground")
        content.addSubview(webView)
        closeButton.target = self
        closeButton.action = #selector(quitOnCue)
        content.addSubview(closeButton)
        refreshTexts()
        panel.contentView = content

        // The screen with the menu bar is the first one; NSScreen.main follows keyboard focus.
        let screen = menuBarScreenFrame(
            visibleFrames: NSScreen.screens.map { $0.visibleFrame },
            fallback: NSRect(x: 0, y: 0, width: 1440, height: 900)
        )
        panel.setFrameOrigin(topRightOrigin(visibleFrame: screen, windowSize: panelSize, margin: margin))
        if shellMode { webView.configuration.userContentController.add(self, name: "oncueBarState") }
        else { panel.orderFrontRegardless() }
        load()
    }

    func close() {
        webView.configuration.userContentController.removeScriptMessageHandler(forName: "oncueBarState")
        panel.close()
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard shellMode, message.webView === webView, message.frameInfo.isMainFrame,
              message.frameInfo.securityOrigin.protocol == "http",
              message.frameInfo.securityOrigin.host == "127.0.0.1",
              message.frameInfo.securityOrigin.port == port else {
            log.error("ignored bar message from an unexpected source")
            return
        }
        if barRequestsLibrary(message.body) {
            shellDelegate?.showLibrary(nil)
            return
        }
        guard let visible = barVisibility(message.body, shellMode: shellMode) else {
            log.error("ignored invalid bar visibility message")
            return
        }
        if visible { panel.orderFrontRegardless() }
        else { panel.orderOut(nil) }
    }

    /// Tooltip and accessibility label follow the catalogue; the fallback stays
    /// until (and if) it arrives.
    func refreshTexts() {
        let quit = barTexts.text("bar_quit", fallback: "Quit OnCue")
        closeButton.toolTip = quit
        closeButton.setAccessibilityLabel(quit)
    }

    func load() {
        retryScheduled = false
        barTexts.fetch(port: port) { [weak self] in self?.refreshTexts() }
        webView.load(URLRequest(url: barURL))
    }

    func showLost() {
        if shellMode { panel.orderFrontRegardless() }
        log.error("loading \(self.barURL.absoluteString, privacy: .public) failed, retrying in 2 s")
        webView.loadHTMLString(lostPage(), baseURL: nil)
        guard !retryScheduled else { return }
        retryScheduled = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in self?.load() }
    }

    func isBarURL(_ url: URL) -> Bool {
        url.scheme == "http" && url.host == "127.0.0.1" && url.port == port && url.path == "/bar"
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor action: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        if action.targetFrame == nil || action.navigationType == .linkActivated {
            if !shellMode, url.scheme == "http" || url.scheme == "https" { NSWorkspace.shared.open(url) }
            else { log.error("blocked navigation to \(url.absoluteString, privacy: .public)") }
            decisionHandler(.cancel)
        } else if isBarURL(url) || url.absoluteString == "about:blank" {
            decisionHandler(.allow)
        } else {
            log.error("blocked navigation to \(url.absoluteString, privacy: .public)")
            decisionHandler(.cancel)
        }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        showLost()
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        showLost()
    }

    // The real WKNavigationDelegate selector; a hidden shell bar must come back if its page dies.
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { showLost() }

    @objc func quitOnCue() {
        if let shellDelegate { shellDelegate.quitCoordinator.quit(); return }
        var request = URLRequest(url: URL(string: "http://127.0.0.1:\(port)/status")!)
        request.timeoutInterval = 2
        URLSession.shared.dataTask(with: request) { data, response, _ in
            let ok = (response as? HTTPURLResponse)?.statusCode == 200
            let status = ok ? data.flatMap(parseServerStatus) : nil
            DispatchQueue.main.async { Self.finishQuit(plan: quitPlan(for: status)) }
        }.resume()
    }

    static func finishQuit(plan: QuitPlan) {
        if let question = plan.question {
            NSApp.activate(ignoringOtherApps: true)
            let alert = NSAlert()
            alert.messageText = barTexts.text(question.catalogKey, fallback: question.englishFallback)
            alert.addButton(withTitle: barTexts.text("bar_quit_confirm", fallback: "Quit"))
            alert.addButton(withTitle: barTexts.text("bar_quit_cancel", fallback: "Cancel"))
            guard alert.runModal() == .alertFirstButtonReturn else { return }
        }
        if let pid = plan.signalPid, pid > 1 {
            if kill(pid_t(pid), SIGTERM) != 0 {
                log.error("SIGTERM to server pid \(pid) failed (errno \(errno))")
            }
        }
        NSApp.terminate(nil)
    }

    func toggleRecording() {
        webView.evaluateJavaScript("window.oncueBar && window.oncueBar.toggle()") { _, error in
            if let error { log.error("hotkey toggle failed: \(error.localizedDescription, privacy: .public)") }
        }
    }
}

func lostPage() -> String {
    let text = barTexts.text("bar_connection_lost", fallback: "connection lost")
    return """
<!DOCTYPE html><meta charset="utf-8"><style>
:root { color-scheme: light dark; }
html, body { margin: 0; background: Canvas; color: CanvasText; }
div {
    width: 340px; height: 56px; box-sizing: border-box; border: 1px solid currentColor;
    display: flex; align-items: center; padding: 0 12px; overflow-wrap: anywhere;
    font: 600 12px/1.3 -apple-system, system-ui, sans-serif;
}
</style><div>\(text)</div>
"""
}

var controller: BarController?

func registerHotkey(_ spec: String) {
    do {
        let parsed = try parseHotkey(spec)
        var eventType = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        let installed = InstallEventHandler(GetApplicationEventTarget(), { _, _, _ in
            DispatchQueue.main.async { controller?.toggleRecording() }
            return noErr
        }, 1, &eventType, nil, nil)
        var ref: EventHotKeyRef?
        let id = EventHotKeyID(signature: OSType(0x4F43_4252), id: 1)
        let status = RegisterEventHotKey(parsed.keyCode, parsed.modifiers, id, GetApplicationEventTarget(), 0, &ref)
        if installed != noErr || status != noErr {
            log.error("hotkey registration failed (handler \(installed), key \(status)), running without hotkey")
        }
    } catch {
        log.error("invalid hotkey '\(spec, privacy: .public)': \(String(describing: error), privacy: .public), running without hotkey")
    }
}

if CommandLine.arguments.contains("--shell-version") {
    guard let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String,
          !version.isEmpty else { exit(2) }
    print(version)
    exit(0)
}

// Shell mode only on an explicit request; every existing caller keeps the bar entry below.
if wantsShellMode(arguments: Array(CommandLine.arguments.dropFirst()), environment: ProcessInfo.processInfo.environment) {
    runShell()
}

let options: BarOptions
do {
    options = try parseBarArguments(Array(CommandLine.arguments.dropFirst()))
} catch BarOptionError.missingPort {
    FileHandle.standardError.write(Data("OnCue Bar: --port <n> is required and must be a number\n".utf8))
    exit(2)
} catch {
    FileHandle.standardError.write(Data("OnCue Bar: invalid arguments: \(error)\n".utf8))
    exit(2)
}

let app = NSApplication.shared
signal(SIGTERM, SIG_IGN)
let termSource = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
termSource.setEventHandler { NSApp.terminate(nil) }
termSource.resume()
switch parentWatchPlan(parentPid: options.parentPid) {
case .terminateNow:
    // The OnCue process is already gone, or this bar was orphaned before it could watch.
    NSApp.terminate(nil)
    exit(0)
case let .watch(pid):
    parentWatch = watchParent(pid)
case .none:
    break
}
app.setActivationPolicy(.accessory)
controller = BarController(port: options.port)
registerHotkey(options.hotkey)
app.run()
