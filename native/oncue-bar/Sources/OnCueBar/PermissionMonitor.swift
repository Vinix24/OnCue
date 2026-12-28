import AppKit
import AVFoundation
import OnCueBarCore
final class PermissionMonitor {
    private weak var view: ShellWebView?
    private var state = MicrophonePermission()
    private var timer: Timer?
    private var observers: [NSObjectProtocol] = []
    private let publish: (PermissionState) -> Void
    private let pollsWhileVisible: Bool
    init(view: ShellWebView, pollsWhileVisible: Bool, activated: @escaping () -> Void,
         publish: @escaping (PermissionState) -> Void) {
        self.view = view
        self.pollsWhileVisible = pollsWhileVisible
        self.publish = publish
        for name in [NSApplication.didBecomeActiveNotification, NSWindow.didBecomeKeyNotification] {
            observers.append(NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                guard let self, self.view?.window?.isVisible == true else { return }
                _ = self.refresh()
                activated()
            })
        }
    }

    func refresh() -> PermissionState {
        if pollsWhileVisible && timer == nil && view?.window?.isVisible == true {
            timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] timer in
                guard let self, self.view?.window?.isVisible == true else { timer.invalidate(); self?.timer = nil; return }
                _ = self.refresh()
            }
        }
        return state.refresh(read: { AVCaptureDevice.authorizationStatus(for: .audio) }, publish: publish)
    }

    deinit { timer?.invalidate(); observers.forEach(NotificationCenter.default.removeObserver) }
}
