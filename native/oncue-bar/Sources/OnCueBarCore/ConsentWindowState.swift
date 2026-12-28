import Foundation

/// nil means an invalid bridge message: leave visibility unchanged, never interpret it as an answer.
public func consentPanelVisibility(for body: Any) -> Bool? {
    guard let body = body as? [String: Any], body["type"] as? String == "consentState" else { return nil }
    if body["pending"] is NSNull { return false }
    guard let pending = body["pending"] as? [String: Any],
          let id = pending["prompt_id"] as? String, !id.isEmpty else { return nil }
    return true
}
