import Foundation

/// Only the page's explicit silenceState command can show or hide the panel.
public func silenceWindowVisibility(_ body: Any) -> Bool? {
    guard let message = body as? [String: Any], message["type"] as? String == "silenceState" else { return nil }
    if message["pending"] is NSNull { return false }
    guard let prompt = message["pending"] as? [String: Any], prompt["state"] as? String == "pending" else { return nil }
    return true
}
