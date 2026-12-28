import AppKit
import OnCueBarCore

/// The library: a normal resizable window with the server's `/` page, or the offline card while
/// the server is not ready. Closing it never quits the app; the Dock icon and Cmd+0 bring it back.
final class LibraryWindowController {
    private let loginItems: LoginItemController
    private let consentNotifications: ConsentNotificationController
    let window: NSWindow
    private var webView: ShellWebView?
    private weak var actions: OfflineActions?

    init(actions: OfflineActions, loginItems: LoginItemController, consentNotifications: ConsentNotificationController) {
        self.loginItems = loginItems
        self.consentNotifications = consentNotifications
        self.actions = actions
        window = NSWindow(
            contentRect: NSRect(origin: .zero, size: ShellWindowLayout.libraryDefaultSize),
            styleMask: ShellWindowLayout.libraryStyleMask(),
            backing: .buffered,
            defer: false
        )
        window.title = "OnCue"
        window.isReleasedWhenClosed = false
        window.contentMinSize = ShellWindowLayout.libraryMinimumSize
        window.setAccessibilityRole(.window)
        window.setAccessibilityLabel("OnCue recordings")
        if !window.setFrameUsingName(ShellWindowLayout.libraryAutosaveName), let screen = NSScreen.main?.visibleFrame {
            window.setFrameOrigin(ShellWindowLayout.centeredOrigin(visibleFrame: screen, windowSize: ShellWindowLayout.libraryDefaultSize))
        }
        window.setFrameAutosaveName(ShellWindowLayout.libraryAutosaveName)
        apply(.starting)
    }

    func show() {
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    /// Cmd+K: the library comes forward, then the page's own search opens. A page without the handler
    /// (still loading, or the offline card) is a no-op that is logged.
    func focusSearch() {
        show()
        guard let webView else {
            shellLog.log("search focus ignored: the library page is not showing")
            return
        }
        webView.evaluateJavaScript("window.oncueShellFocusSearch && window.oncueShellFocusSearch()") { result, error in
            if let error { shellLog.error("search focus failed: \(error.localizedDescription, privacy: .public)") }
            else if (result as? Bool) != true { shellLog.log("search focus ignored: the page has no handler") }
        }
    }

    /// In `.ready` the page loads (again, after any other state); otherwise the offline card shows.
    func apply(_ new: SupervisorState) {
        guard case let .ready(port) = new else {
            webView = nil
            if let actions { window.contentView = OfflineView(state: new, actions: actions) }
            return
        }
        if webView?.port == port { return }
        let view = ShellWebView(port: port)
        _ = PermissionBridge(view: view, allowsRequest: false, loginItems: loginItems, consentNotifications: consentNotifications)
        view.setAccessibilityLabel("OnCue recordings")
        view.onLoadFailure = { [weak self, weak view] error in
            guard let self, let view, self.webView === view else { return }
            self.apply(.failed("The library page did not load: \(error.localizedDescription)"))
        }
        webView = view
        window.contentView = view
        view.load(URLRequest(url: URL(string: "http://127.0.0.1:\(port)/")!))
        window.makeFirstResponder(view)
    }
}
