import AppKit
import OnCueBarCore
import WebKit

final class FirstStartWindowController: NSObject, NSWindowDelegate {
    private let window = NSWindow(contentRect: NSRect(origin: .zero, size: ShellWindowLayout.firstStartSize),
                                  styleMask: ShellWindowLayout.firstStartStyleMask(), backing: .buffered, defer: false)
    private var webView: ShellWebView?
    private var generation = 0
    private weak var actions: OfflineActions?
    var onClose: (() -> Void)?
    var onComplete: ((Int, Bool) -> Void)?

    init(actions: OfflineActions) {
        self.actions = actions
        super.init()
        window.delegate = self
        window.title = "OnCue"
        window.isReleasedWhenClosed = false
        window.setAccessibilityLabel("OnCue setup")
        window.backgroundColor = .windowBackgroundColor
        if let screen = NSScreen.main?.visibleFrame {
            window.setFrameOrigin(ShellWindowLayout.centeredOrigin(visibleFrame: screen, windowSize: window.frame.size))
        }
    }

    func windowWillClose(_ notification: Notification) { generation += 1; onClose?() }

    func apply(_ state: SupervisorState, reveal: Bool) {
        generation += 1
        guard case let .ready(port) = state else { return showError(state, reveal: reveal) }
        check(port: port, reveal: reveal, afterDone: false)
    }

    private func clearPage() {
        webView?.configuration.userContentController.removeScriptMessageHandler(forName: "oncueShell")
        webView = nil
        window.contentView = nil
    }

    private func showError(_ state: SupervisorState, reveal: Bool) {
        clearPage()
        if let actions { window.contentView = OfflineView(state: state, actions: actions) }
        guard reveal else { return }
        let delay = FirstStartPolicy.revealDelay(for: state)
        guard delay > 0 else { return show() }
        let read = generation
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
            guard let self, self.generation == read else { return }
            self.show()
        }
    }

    private func show() { window.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true) }

    private func check(port: Int, reveal: Bool, afterDone: Bool) {
        generation += 1
        let read = generation
        var request = URLRequest(url: URL(string: "http://127.0.0.1:\(port)/api/first-start")!, cachePolicy: .reloadIgnoringLocalCacheData)
        request.timeoutInterval = 3
        URLSession.shared.dataTask(with: request) { [weak self] data, response, _ in
            let pending = FirstStartPolicy.shouldShow(data: data, statusCode: (response as? HTTPURLResponse)?.statusCode)
            DispatchQueue.main.async {
                guard let self, self.generation == read else { return }
                if pending == false {
                    self.clearPage(); self.window.close(); self.onComplete?(port, reveal)
                } else if pending == true && !afterDone {
                    if self.webView?.port != port { self.load(port: port) }
                    if reveal { self.show() }
                } else { self.showError(.failed("Setup state could not be confirmed. Retry setup."), reveal: reveal) }
            }
        }.resume()
    }

    private func load(port: Int) {
        clearPage()
        let view = ShellWebView(port: port, soundWithoutClick: true)
        webView = view
        _ = PermissionBridge(view: view) { [weak self] in self?.check(port: port, reveal: true, afterDone: true) }
        view.onLoadFailure = { [weak self, weak view] error in
            guard let self, let view, self.webView === view else { return }
            self.showError(.failed(error.localizedDescription), reveal: self.window.isVisible)
        }
        window.contentView = view
        view.load(URLRequest(url: URL(string: "http://127.0.0.1:\(port)/first-start")!))
        window.makeFirstResponder(view)
    }

}
