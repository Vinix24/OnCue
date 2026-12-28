import EventKit
import Foundation
import OnCueBarCore

/// Feeds the server's calendar holder (F2). Every 60 seconds it asks the server whether the switch is on;
/// only then does it touch EventKit. Titles, notes and links are never logged: counts and states only.
final class CalendarSource {
    private let store = EKEventStore()
    private var port: Int?
    private var timer: Timer?
    private var observer: NSObjectProtocol?
    private var generation = 0
    private var asking = false

    func start(port: Int) {
        stop()
        self.port = port
        generation += 1
        timer = Timer.scheduledTimer(withTimeInterval: 60, repeats: true) { [weak self] _ in self?.tick() }
        observer = NotificationCenter.default.addObserver(forName: .EKEventStoreChanged, object: store, queue: .main) { [weak self] _ in
            self?.tick()
        }
        tick()
    }

    func stop() {
        timer?.invalidate(); timer = nil
        if let observer { NotificationCenter.default.removeObserver(observer) }
        observer = nil
        port = nil
        generation += 1
    }

    private func tick() {
        guard let port else { return }
        let read = generation
        var request = URLRequest(url: URL(string: "http://127.0.0.1:\(port)/api/context/calendar")!, cachePolicy: .reloadIgnoringLocalCacheData)
        request.timeoutInterval = 3
        URLSession.shared.dataTask(with: request) { [weak self] data, response, _ in
            let enabled = (response as? HTTPURLResponse)?.statusCode == 200
                ? (data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] })?["enabled"] as? Bool : nil
            DispatchQueue.main.async {
                guard let self, self.generation == read else { return }
                let status = EKEventStore.authorizationStatus(for: .event)
                let authorization: CalendarAuthorization = status == .fullAccess ? .fullAccess : status == .notDetermined ? .notDetermined : .other
                // Switch off, unreachable, malformed or no access: EventKit is not read.
                switch CalendarAccess.action(enabled: enabled, authorization: authorization) {
                case .read: self.post(port: port, read: read)
                case .ask: self.ask()
                case .nothing: shellLog.info("calendar: not posting (switch off, server unreachable or no access)")
                }
            }
        }.resume()
    }

    /// The permission answer never posts: it starts a fresh poll, which asks the switch again.
    private func ask() {
        guard !asking else { return }
        asking = true
        store.requestFullAccessToEvents { [weak self] granted, _ in
            DispatchQueue.main.async {
                guard let self else { return }
                self.asking = false
                shellLog.info("calendar: access \(granted ? "granted" : "refused", privacy: .public)")
                if granted { self.tick() }
            }
        }
    }

    private func post(port: Int, read: Int) {
        guard generation == read else { return }
        let now = Date()
        let window = store.predicateForEvents(
            withStart: now.addingTimeInterval(-CalendarCandidates.before),
            end: now.addingTimeInterval(CalendarCandidates.after), calendars: nil
        )
        let events = store.events(matching: window).map {
            ShellCalendarEvent(title: $0.title ?? "", start: $0.startDate, end: $0.endDate,
                               location: $0.location, notes: $0.notes, url: $0.url)
        }
        let items = CalendarCandidates.items(from: events, now: now)
        var request = URLRequest(url: URL(string: "http://127.0.0.1:\(port)/api/context/calendar")!)
        request.httpMethod = "POST"
        request.timeoutInterval = 3
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try? JSONSerialization.data(withJSONObject: ["source": "shell", "items": items.map(\.json)])
        URLSession.shared.dataTask(with: request) { _, response, _ in
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            shellLog.info("calendar: posted \(items.count, privacy: .public) items, status \(status, privacy: .public)")
        }.resume()
    }
}
