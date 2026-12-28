import Foundation

/// A calendar event as the shell reads it. Location, notes and URL only serve to find a call link.
public struct ShellCalendarEvent: Equatable {
    public let title: String
    public let start: Date
    public let end: Date
    public let location: String?
    public let notes: String?
    public let url: URL?

    public init(title: String, start: Date, end: Date, location: String?, notes: String?, url: URL?) {
        self.title = title; self.start = start; self.end = end
        self.location = location; self.notes = notes; self.url = url
    }
}

/// One item of the POST body. It holds exactly these four fields and nothing else.
public struct CalendarCandidate: Equatable {
    public let title: String
    public let start: String
    public let end: String
    public let service: String

    public var json: [String: String] { ["title": title, "start": start, "end": end, "service": service] }
}

public enum CalendarAuthorization: Equatable { case fullAccess, notDetermined, other }
public enum CalendarPollAction: Equatable { case read, ask, nothing }

public enum CalendarAccess {
    /// What one poll may do. Only an explicit `enabled == true` leads to a read or a permission prompt.
    public static func action(enabled: Bool?, authorization: CalendarAuthorization) -> CalendarPollAction {
        guard enabled == true else { return .nothing }
        switch authorization {
        case .fullAccess: return .read
        case .notDetermined: return .ask
        case .other: return .nothing
        }
    }
}

public enum CalendarCandidates {
    public static let hosts = ["teams.microsoft.com", "meet.google.com", "zoom.us", "meet.proton.me"]
    public static let before: TimeInterval = 10 * 60
    public static let after: TimeInterval = 12 * 60
    public static let maxItems = 50
    public static let maxTitle = 300

    /// The canonical host of the first call link in `text`, or nil. A subdomain counts; a look-alike does not.
    public static func service(in text: String) -> String? {
        let separators = CharacterSet(charactersIn: " \t\r\n<>\"'()[]{},;")
        for word in text.components(separatedBy: separators) where word.lowercased().contains("://") || word.contains(".") {
            let candidate = word.lowercased().contains("://") ? word : "https://" + word
            guard let host = URLComponents(string: candidate)?.host?.lowercased() else { continue }
            if let match = hosts.first(where: { host == $0 || host.hasSuffix("." + $0) }) { return match }
        }
        return nil
    }

    static func service(of event: ShellCalendarEvent) -> String? {
        let texts = [event.location, event.notes, event.url?.absoluteString].compactMap { $0 }
        for text in texts { if let match = service(in: text) { return match } }
        return nil
    }

    public static func items(from events: [ShellCalendarEvent], now: Date) -> [CalendarCandidate] {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        formatter.timeZone = .current
        let kept: [(ShellCalendarEvent, String)] = events.compactMap { event in
            guard event.start >= now.addingTimeInterval(-before), event.start <= now.addingTimeInterval(after),
                  let service = service(of: event) else { return nil }
            return (event, service)
        }
        let closest = kept.sorted { abs($0.0.start.timeIntervalSince(now)) < abs($1.0.start.timeIntervalSince(now)) }
        return closest.prefix(maxItems).map { event, service in
            CalendarCandidate(
                title: String(String.UnicodeScalarView(event.title.unicodeScalars.prefix(maxTitle))), start: formatter.string(from: event.start),
                end: formatter.string(from: event.end), service: service
            )
        }
    }
}
