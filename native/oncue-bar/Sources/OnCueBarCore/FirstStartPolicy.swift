import Foundation

public enum FirstStartPolicy {
    public static let startingGracePeriod: TimeInterval = 1.5

    public static func revealDelay(for state: SupervisorState) -> TimeInterval {
        switch state {
        case .starting: return startingGracePeriod
        case .ready, .failed, .foreignService: return 0
        }
    }

    private struct State: Decodable { let complete: Bool }
    /// Used at launch and again after Done. nil is unreadable, never permission to open the library.
    public static func shouldShow(data: Data?, statusCode: Int?) -> Bool? {
        guard statusCode == 200, let data, let state = try? JSONDecoder().decode(State.self, from: data) else { return nil }
        return !state.complete
    }
}
