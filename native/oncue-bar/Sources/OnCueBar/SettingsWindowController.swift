import AppKit
import OnCueBarCore

/// Settings: a small fixed-size window with the server's `/settings` page, which shows the settings
/// dialog full-window. The shell only hosts it; it writes no configuration itself. A second Cmd+,
/// brings the same window forward and a closed window is recreated on demand.
final class SettingsWindowController {
    private let loginItems: LoginItemController
    private let consentNotifications: ConsentNotificationController
    init(loginItems: LoginItemController, consentNotifications: ConsentNotificationController) {
        self.loginItems = loginItems
        self.consentNotifications = consentNotifications
    }
    private var window: NSWindow?
    private var webView: ShellWebView?
    private var port: Int?

    /// The server's port while it is ready, nil otherwise. A new port reloads an open window.
    func apply(_ state: SupervisorState) {
        if case let .ready(newPort) = state { port = newPort } else { port = nil }
        if let window, let port, window.isVisible { load(into: window, port: port) }
    }

    func refreshTitle() { window?.title = Self.title() }

    private static func title() -> String { barTexts.menuText("settings_window") ?? "Settings" }

    func show() {
        guard let port else {
            shellLog.error("settings requested while the server is not ready")
            NSSound.beep()
            return
        }
        let target = window ?? makeWindow()
        window = target
        if webView?.port != port {
            load(into: target, port: port)
        } else {
            webView?.evaluateJavaScript(ShellWindowLayout.reopenSettingsScript) { _, error in
                if let error { shellLog.error("settings dialog did not reopen: \(error.localizedDescription, privacy: .public)") }
            }
        }
        target.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func makeWindow() -> NSWindow {
        let made = NSWindow(
            contentRect: NSRect(origin: .zero, size: ShellWindowLayout.settingsSize),
            styleMask: ShellWindowLayout.settingsStyleMask(),
            backing: .buffered,
            defer: false
        )
        made.title = Self.title()
        made.isReleasedWhenClosed = false
        made.setAccessibilityRole(.window)
        made.setAccessibilityLabel("OnCue settings")
        made.center()
        return made
    }

    private func load(into target: NSWindow, port: Int) {
        let view = ShellWebView(port: port)
        _ = PermissionBridge(view: view, allowsRequest: false, loginItems: loginItems, consentNotifications: consentNotifications)
        view.setAccessibilityLabel("OnCue settings")
        view.onLoadFailure = { [weak self, weak view] error in
            guard let self, let view, self.webView === view else { return }
            shellLog.error("settings page did not load: \(error.localizedDescription, privacy: .public)")
            self.webView = nil
            target.contentView = nil
        }
        webView = view
        target.contentView = view
        view.load(URLRequest(url: URL(string: "http://127.0.0.1:\(port)/settings")!))
        target.makeFirstResponder(view)
    }
}
