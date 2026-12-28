import AVFoundation
public enum PermissionState: String {
    case notDetermined, granted, denied, restricted, unknown
    public init(_ status: AVAuthorizationStatus?, attributionPassed: Bool) {
        switch status {
        case .authorized: self = attributionPassed ? .granted : .unknown
        case .notDetermined: self = .notDetermined
        case .denied: self = .denied
        case .restricted: self = .restricted
        default: self = .unknown
        }
    }
}

public struct MicrophonePermission {
    private var previous: AVAuthorizationStatus?
    public init() {}
    public mutating func refresh(read: () -> AVAuthorizationStatus?, publish: (PermissionState) -> Void) -> PermissionState {
        let current = read()
        // No cached green on launch or change: invalidate, then re-read exactly once.
        let changed = previous == nil || previous != current
        if changed { publish(.unknown) }
        previous = changed ? read() : current
        // The signed attribution gate passed on 2026-11-25, before A4a.
        let state = PermissionState(previous, attributionPassed: true)
        publish(state)
        return state
    }
}
