import AppKit
import OnCueBarCore
import UserNotifications

/// The autostart question as a macOS notification (opt-in, default off). Listens to the bar's socket
/// (`/ws`) like the bar page, posts through `ConsentNotificationPlan` and sends the pressed button's
/// answer to the single prompt owner. Without authorization nothing is posted; the consent window still asks.
final class ConsentNotificationController: NSObject, UNUserNotificationCenterDelegate {
    private var plan = ConsentNotificationPlan()
    private var socket: URLSessionWebSocketTask?
    private var port: Int?
    private var deniedLogged = false
    private let onOpen: () -> Void
    // UserNotifications needs an app bundle; a bare `swift run` binary has none.
    private let center = Bundle.main.bundleURL.pathExtension == "app" ? UNUserNotificationCenter.current() : nil

    init(onOpen: @escaping () -> Void) {
        self.onOpen = onOpen
        super.init()
        center?.delegate = self
    }

    var enabled: Bool { UserDefaults.standard.bool(forKey: "consentNotifications") }

    func apply(_ state: SupervisorState) {
        if case let .ready(newPort) = state { port = newPort } else { port = nil }
        reconnect()
    }

    /// Turning it on is the only moment macOS is asked; the reply carries the authorization status.
    func setEnabled(_ on: Bool, reply: @escaping (String) -> Void) {
        UserDefaults.standard.set(on, forKey: "consentNotifications")
        reconnect()
        guard on, let center else { status(reply); return }
        center.requestAuthorization(options: [.alert, .sound]) { [weak self] _, error in
            if let error { shellLog.error("notification authorization failed: \(error.localizedDescription, privacy: .public)") }
            DispatchQueue.main.async { self?.status(reply) }
        }
    }

    func status(_ reply: @escaping (String) -> Void) {
        guard let center else { reply("unavailable"); return }
        let names: [UNAuthorizationStatus: String] = [.authorized: "authorized", .denied: "denied", .notDetermined: "notDetermined"]
        center.getNotificationSettings { settings in DispatchQueue.main.async { reply(names[settings.authorizationStatus] ?? "unknown") } }
    }

    private func reconnect() {
        socket?.cancel(with: .goingAway, reason: nil)
        socket = nil
        perform(plan.disconnected())
        guard enabled, center != nil, let port, let url = URL(string: "ws://127.0.0.1:\(port)/ws") else { return }
        let task = URLSession.shared.webSocketTask(with: url)
        socket = task
        task.resume()
        receive(on: task)
    }

    private func receive(on task: URLSessionWebSocketTask) {
        task.receive { [weak self] result in
            DispatchQueue.main.async {
                guard let self, self.socket === task else { return }
                if case let .success(.string(text)) = result,
                   let body = try? JSONSerialization.jsonObject(with: Data(text.utf8)) {
                    self.perform(self.plan.apply(body))
                }
                guard case let .failure(error) = result else { self.receive(on: task); return }
                shellLog.error("consent notification socket closed: \(error.localizedDescription, privacy: .public)")
                self.perform(self.plan.disconnected())
                DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in
                    if let self, self.socket === task { self.reconnect() }
                }
            }
        }
    }

    private func perform(_ actions: [ConsentNotificationAction]) {
        guard let center else { return }
        for action in actions {
            switch action {
            case let .remove(id):
                center.removePendingNotificationRequests(withIdentifiers: [id])
                center.removeDeliveredNotifications(withIdentifiers: [id])
            case let .post(prompt):
                center.getNotificationSettings { [weak self] settings in
                    DispatchQueue.main.async { self?.post(prompt, center: center, authorized: settings.authorizationStatus == .authorized) }
                }
            }
        }
    }

    /// Runs on the main queue right before the request is added: only the prompt the plan still shows, only while on.
    private func post(_ prompt: ConsentPrompt, center: UNUserNotificationCenter, authorized: Bool) {
        guard enabled, plan.shown == prompt else { return }
        guard authorized else {
            if !deniedLogged { shellLog.log("consent notification not shown: notifications are not authorized") }
            deniedLogged = true
            return
        }
        let titles: [ConsentButton: (String, String)] = [.notes: ("autostart_record", "Record"), .no: ("autostart_no", "No")]
        let actions = ConsentButton.allCases.map { button in
            UNNotificationAction(identifier: button.rawValue, title: barTexts.text(titles[button]!.0, fallback: titles[button]!.1))
        }
        center.setNotificationCategories([UNNotificationCategory(
            identifier: ConsentButton.categoryIdentifier, actions: actions, intentIdentifiers: [], options: [])])
        let content = UNMutableNotificationContent()
        content.title = "OnCue"
        content.body = barTexts.text("autostart_question", fallback: "{app} detected. Record this call? Check that the others agree.")
            .replacingOccurrences(of: "{app}", with: prompt.app)
        content.categoryIdentifier = ConsentButton.categoryIdentifier
        content.sound = .default
        center.add(UNNotificationRequest(identifier: prompt.promptId, content: content, trigger: nil)) { error in
            if let error { shellLog.error("consent notification failed: \(error.localizedDescription, privacy: .public)") }
        }
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler completionHandler: @escaping () -> Void) {
        let id = response.notification.request.identifier, action = response.actionIdentifier
        DispatchQueue.main.async {
            defer { completionHandler() }
            if action == UNNotificationDefaultActionIdentifier { self.onOpen(); return }
            guard let socket = self.socket, let message = self.plan.answer(promptId: id, actionIdentifier: action),
                  let data = try? JSONSerialization.data(withJSONObject: message), let text = String(data: data, encoding: .utf8) else {
                shellLog.log("ignored a consent notification answer for a prompt that is no longer open")
                return
            }
            socket.send(.string(text)) { error in
                guard let error else { return }
                shellLog.error("consent answer not sent: \(error.localizedDescription, privacy: .public)")
                DispatchQueue.main.async { if self.socket === socket { self.perform(self.plan.answerLost(promptId: id)) } }
            }
        }
    }
}
