import AppKit
import OnCueBarCore

/// What the offline card's buttons do; the shell's app delegate answers them.
@objc protocol OfflineActions: AnyObject {
    func retry(_ sender: Any?)
    func showLogs(_ sender: Any?)
    func quitOnCue(_ sender: Any?)
}

/// The native card a window shows while the server is not ready (app-schil.md 2.6): one line per
/// state, never a WebKit error page. Native, so it also works when WebKit or the server is the problem.
final class OfflineView: NSView {
    init(state: SupervisorState, actions: OfflineActions) {
        super.init(frame: .zero)
        let (text, buttons) = Self.content(for: state)
        let label = NSTextField(wrappingLabelWithString: text)
        label.alignment = .center
        label.textColor = .textColor
        label.font = .systemFont(ofSize: 15, weight: .medium)
        let stack = NSStackView(views: [label])
        stack.orientation = .vertical
        stack.spacing = 18
        if buttons.isEmpty {
            let spinner = NSProgressIndicator()
            spinner.style = .spinning
            spinner.startAnimation(nil)
            stack.insertArrangedSubview(spinner, at: 0)
        } else {
            let row = buttons.map { NSButton(title: $0.0, target: actions, action: $0.1) }
            row.forEach { $0.font = .systemFont(ofSize: 13, weight: .semibold) }
            row[0].keyEquivalent = "\r"  // Enter retries
            stack.addArrangedSubview(NSStackView(views: row))
        }
        stack.translatesAutoresizingMaskIntoConstraints = false
        addSubview(stack)
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: centerYAnchor),
            stack.widthAnchor.constraint(lessThanOrEqualTo: widthAnchor, constant: -48),
        ])
        setAccessibilityElement(true)
        setAccessibilityRole(.group)
        setAccessibilityLabel(text)
    }

    override func draw(_ dirtyRect: NSRect) {
        NSColor.textBackgroundColor.setFill()
        bounds.fill()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    static func content(for state: SupervisorState) -> (String, [(String, Selector)]) {
        let retry = ("Retry", #selector(OfflineActions.retry(_:)))
        let quit = ("Quit", #selector(OfflineActions.quitOnCue(_:)))
        switch state {
        case .starting, .ready: return ("Starting OnCue…", [])
        case let .failed(reason):
            return ("OnCue could not start. \(reason)", [retry, ("Show Logs", #selector(OfflineActions.showLogs(_:))), quit])
        case let .foreignService(port):
            return ("Port \(port) is used by another program. Close it and try again.", [retry, quit])
        }
    }
}
