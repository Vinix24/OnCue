import Foundation

/// Invalid messages leave visibility unchanged; only a known stopped phase may hide the bar.
public func barVisibility(_ body: Any, shellMode: Bool) -> Bool? {
    guard let message = body as? [String: Any], let phase = message["phase"] as? String else { return nil }
    switch phase {
    case "recording", "paused", "lost", "notice", "transcribing": return true
    case "idle", "ready", "failed", "incomplete": return !shellMode
    default: return nil
    }
}

/// True only for the bar logo's request to bring the library window forward.
public func barRequestsLibrary(_ body: Any) -> Bool {
    (body as? [String: Any])?["action"] as? String == "showLibrary"
}
