import AppKit
import OnCueBarCore
import WebKit

private final class SilencePanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

final class SilenceWindowController: NSObject, WKScriptMessageHandler {
    private let panel = SilencePanel(
        contentRect: NSRect(x: 0, y: 0, width: 380, height: 210),
        styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false
    )
    private var webView: ShellWebView?
    private var shownAt: TimeInterval = .infinity

    override init() {
        super.init()
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = false
        panel.becomesKeyOnlyIfNeeded = true
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.setAccessibilityRole(.window)
        panel.setAccessibilityLabel("OnCue silence question")
    }

    func apply(_ state: SupervisorState) {
        webView?.configuration.userContentController.removeScriptMessageHandler(forName: "oncueShell")
        webView = nil
        panel.contentView = nil
        panel.orderOut(nil)
        guard case let .ready(port) = state else { return }
        let view = ShellWebView(port: port)
        webView = view
        view.configuration.userContentController.add(self, name: "oncueShell")
        view.onLoadFailure = { [weak self, weak view] error in
            guard let self, let view, self.webView === view else { return }
            shellLog.error("silence page did not load: \(error.localizedDescription, privacy: .public)")
            self.apply(.failed(error.localizedDescription))
        }
        panel.contentView = view
        panel.makeFirstResponder(view)
        view.load(URLRequest(url: URL(string: "http://127.0.0.1:\(port)/silence")!))
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let view = webView, message.webView === view, message.frameInfo.isMainFrame,
              message.frameInfo.securityOrigin.protocol == "http",
              message.frameInfo.securityOrigin.host == "127.0.0.1",
              message.frameInfo.securityOrigin.port == view.port,
              let visible = silenceWindowVisibility(message.body) else {
            shellLog.error("ignored invalid silence window message")
            return
        }
        if visible {
            if let screen = NSScreen.screens.first?.visibleFrame {
                var origin = topRightOrigin(visibleFrame: screen, windowSize: panel.frame.size, margin: BarLayout.margin)
                origin.y -= BarLayout.panelSize.height + BarLayout.margin
                panel.setFrameOrigin(origin)
            }
            panel.ignoresMouseEvents = true
            panel.orderFrontRegardless()
            shownAt = ProcessInfo.processInfo.systemUptime
            DispatchQueue.main.asyncAfter(deadline: .now() + panelMouseDelay) { [weak self] in
                guard let self else { return }
                self.panel.ignoresMouseEvents = !panelMouseReady(
                    shownAt: self.shownAt, now: ProcessInfo.processInfo.systemUptime)
            }
        } else { panel.orderOut(nil) }
    }
}
