import Foundation

/// The open autostart prompt as the bar's socket describes it (`pending_consent`, `consent_required`).
/// The notification offers only Record (notes) and No; the layer choice stays in the window and the bar.
public struct ConsentPrompt: Equatable {
    public let promptId: String
    public let app: String

    /// Nil without a `prompt_id`.
    public init?(_ body: Any?) {
        guard let body = body as? [String: Any], let id = body["prompt_id"] as? String, !id.isEmpty else { return nil }
        promptId = id
        app = body["app"] as? String ?? ""
    }
}

/// A notification button; the raw value is its action identifier.
public enum ConsentButton: String, CaseIterable {
    case notes, no

    public static let categoryIdentifier = "oncue.consent"
}

/// Post (or replace: the identifier is the prompt id), or remove the notification with this identifier.
public enum ConsentNotificationAction: Equatable { case post(ConsentPrompt), remove(String) }

/// Turns the bar socket's consent messages into notification actions, and a button press into the
/// bar's answer message. One notification per prompt id. A prompt is closed only when the server
/// resolves it (or a `state` no longer carries it); a press whose answer is lost posts it again.
public struct ConsentNotificationPlan {
    public private(set) var shown: ConsentPrompt?
    private var closed: Set<String> = []
    private var answering: String?
    public init() {}

    public mutating func apply(_ body: Any) -> [ConsentNotificationAction] {
        guard let message = body as? [String: Any], let type = message["type"] as? String else { return [] }
        switch type {
        case "state":
            guard let pending = message["pending_consent"] else { return [] }
            if pending is NSNull { return close(shown?.promptId) }
            guard let prompt = ConsentPrompt(pending), prompt != shown else { return [] }
            return close(shown?.promptId) + show(prompt)
        case "consent_required":
            return ConsentPrompt(message).map { show($0) } ?? []
        case "consent_resolved":
            guard let id = message["prompt_id"] as? String, !id.isEmpty else { return [] }
            return close(id)
        case "consent_failed":
            guard let id = message["prompt_id"] as? String else { return [] }
            return answerLost(promptId: id)
        default: return []
        }
    }

    public mutating func disconnected() -> [ConsentNotificationAction] {
        answering = nil
        return clear()
    }

    /// The answer for a button press on the shown prompt; nil for an old, closed or already pressed
    /// prompt, an unknown button, or the notification body (macOS's default action). Never a `layer`:
    /// the server reads a Yes without one as notes.
    public mutating func answer(promptId: String, actionIdentifier: String) -> [String: String]? {
        guard let prompt = shown, prompt.promptId == promptId, !closed.contains(promptId), answering != promptId,
              let button = ConsentButton(rawValue: actionIdentifier) else { return nil }
        answering = promptId
        return ["action": "consent", "prompt_id": promptId, "answer": button == .no ? "no" : "yes"]
    }

    /// The pressed answer never reached the server, or the server refused it: ask again.
    public mutating func answerLost(promptId: String) -> [ConsentNotificationAction] {
        guard answering == promptId else { return [] }
        answering = nil
        guard let prompt = shown, prompt.promptId == promptId else { return [] }
        return [.post(prompt)]
    }

    private mutating func show(_ prompt: ConsentPrompt) -> [ConsentNotificationAction] {
        guard !closed.contains(prompt.promptId), answering != prompt.promptId else { return [] }
        let removed = clear().filter { $0 != .remove(prompt.promptId) }
        shown = prompt
        return removed + [.post(prompt)]
    }

    private mutating func close(_ id: String?) -> [ConsentNotificationAction] {
        guard let id else { return [] }
        closed.insert(id)
        if answering == id { answering = nil }
        return shown?.promptId == id ? clear() : []
    }

    private mutating func clear() -> [ConsentNotificationAction] {
        guard let id = shown?.promptId else { return [] }
        shown = nil
        return [.remove(id)]
    }
}
