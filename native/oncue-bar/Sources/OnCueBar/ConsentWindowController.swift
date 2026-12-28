import AppKit
import OnCueBarCore
import WebKit

private final class ConsentPanel: NSPanel {
    override var canBecomeKey: Bool { true }
}

/// The page owns consent; the shell only hosts its current visibility.
final class ConsentWindowController: NSObject, WKScriptMessageHandler {
    private let panel = ConsentPanel(
        contentRect: NSRect(x: 0, y: 0, width: 380, height: 230),
        styleMask: [.titled, .nonactivatingPanel], backing: .buffered, defer: false
    )
    private var webView: ShellWebView?
    private var shownAt: TimeInterval = .infinity

    override init() {
        super.init()
        panel.title = "OnCue"
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = false
        panel.becomesKeyOnlyIfNeeded = true
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.setAccessibilityRole(.window)
        panel.setAccessibilityLabel("OnCue recording consent")
        if let screen = NSScreen.screens.first?.visibleFrame {
            var origin = topRightOrigin(visibleFrame: screen, windowSize: panel.frame.size, margin: BarLayout.margin)
            origin.y -= BarLayout.panelSize.height + BarLayout.margin
            panel.setFrameOrigin(origin)
        }
    }

    func apply(_ state: SupervisorState) {
        panel.orderOut(nil)
        shownAt = .infinity
        webView?.configuration.userContentController.removeScriptMessageHandler(forName: "oncueShell")
        webView = nil
        panel.contentView = nil
        guard case let .ready(port) = state else { return }
        let view = ShellWebView(port: port)
        view.configuration.preferences.tabFocusesLinks = true
        view.configuration.userContentController.add(self, name: "oncueShell")
        view.setAccessibilityLabel("OnCue recording consent")
        view.onLoadFailure = { [weak self, weak view] error in
            guard let self, let view, self.webView === view else { return }
            shellLog.error("consent page did not load: \(error.localizedDescription, privacy: .public)")
            self.apply(.failed(error.localizedDescription))
        }
        webView = view
        panel.contentView = view
        panel.makeFirstResponder(view)
        view.load(URLRequest(url: URL(string: "http://127.0.0.1:\(port)/consent")!))
    }

    /// A click on the consent notification's body: bring the open question forward.
    func bringToFront() {
        guard webView != nil, shownAt.isFinite else { return }
        panel.orderFrontRegardless()
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let view = webView, message.webView === view, message.frameInfo.isMainFrame,
              message.frameInfo.securityOrigin.protocol == "http",
              message.frameInfo.securityOrigin.host == "127.0.0.1",
              message.frameInfo.securityOrigin.port == view.port,
              let visible = consentPanelVisibility(for: message.body) else {
            shellLog.error("ignored invalid consent bridge message")
            return
        }
        if visible {
            panel.ignoresMouseEvents = true
            panel.orderFrontRegardless()
            shownAt = ProcessInfo.processInfo.systemUptime
            DispatchQueue.main.asyncAfter(deadline: .now() + panelMouseDelay) { [weak self] in
                guard let self else { return }
                self.panel.ignoresMouseEvents = !panelMouseReady(
                    shownAt: self.shownAt, now: ProcessInfo.processInfo.systemUptime)
            }
        } else { panel.orderOut(nil); shownAt = .infinity }
    }
}
