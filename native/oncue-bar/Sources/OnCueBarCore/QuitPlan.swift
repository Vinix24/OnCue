import CoreGraphics
import Foundation

/// The part of the recording server's /status answer the quit action needs.
public struct ServerStatus: Equatable {
    public let phase: String
    public let pid: Int?

    public init(phase: String, pid: Int?) {
        self.phase = phase
        self.pid = pid
    }
}

/// Reads a /status body. Anything that is not a JSON object with a string
/// `phase` counts as no answer.
public func parseServerStatus(_ data: Data) -> ServerStatus? {
    guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let phase = object["phase"] as? String else { return nil }
    return ServerStatus(phase: phase, pid: object["pid"] as? Int)
}

/// The question a quit has to ask first, named by its catalogue key (recorder
/// section of the i18n catalog) so the caller renders it in the app language.
/// The English text is the fallback when the catalogue has not arrived yet.
public enum QuitQuestion: Equatable {
    /// A recording is running and would be finished before quitting.
    case recording
    /// The server status is missing or not one this bar understands.
    case statusUnknown

    /// Catalogue key under the recorder section.
    public var catalogKey: String {
        switch self {
        case .recording: return "bar_quit_recording_question"
        case .statusUnknown: return "bar_quit_status_unknown_question"
        }
    }

    /// English text used until the catalogue loads (and when it never does).
    public var englishFallback: String {
        switch self {
        case .recording: return "A recording is running. Finish it and quit OnCue?"
        case .statusUnknown: return "Status unknown. Quit anyway?"
        }
    }
}

/// What "Quit OnCue" does: an optional question to ask first, and the server
/// pid to send SIGTERM to once the user agrees (or at once without a
/// question). Without a pid only the bar quits.
public struct QuitPlan: Equatable {
    public let question: QuitQuestion?
    public let signalPid: Int?
}

public func quitPlan(for status: ServerStatus?) -> QuitPlan {
    guard let status else {
        return QuitPlan(question: .statusUnknown, signalPid: nil)
    }
    switch status.phase {
    case "recording":
        return QuitPlan(question: .recording, signalPid: status.pid)
    case "idle", "transcribing", "ready", "failed":
        return QuitPlan(question: nil, signalPid: status.pid)
    default:
        return QuitPlan(question: .statusUnknown, signalPid: status.pid)
    }
}

/// The screen that carries the menu bar is the first one in AppKit's list.
public func menuBarScreenFrame(visibleFrames: [CGRect], fallback: CGRect) -> CGRect {
    visibleFrames.first ?? fallback
}
