import AppKit
import OnCueBarCore

/// The shell's only way to quit: `applicationShouldTerminate` answers `.terminateLater`, so
/// `terminate` must not run inside a main-queue block (`runFromMainRunLoop`).
func requestTermination() {
    runFromMainRunLoop { NSApp.terminate(nil) }
}

/// App-menu Quit and Cmd+Q (app-schil.md 2.1). When this shell owns the runtime, a running recording
/// is asked about first, because quitting stops it. An attached runtime keeps running after the shell
/// quits, so there is nothing to ask. The stop itself happens in `applicationShouldTerminate`.
final class QuitCoordinator {
    let supervisor: ServerSupervisor
    var port: Int?

    init(supervisor: ServerSupervisor) { self.supervisor = supervisor }

    func quit() {
        guard let port, supervisor.ownedPid != nil else { requestTermination(); return }
        DispatchQueue.global().async {
            let plan = quitPlan(for: fetchStatus(port: port, timeout: 2).flatMap(parseServerStatus))
            DispatchQueue.main.async { Self.confirm(plan.question) }
        }
    }

    private static func confirm(_ question: QuitQuestion?) {
        if let question {
            NSApp.activate(ignoringOtherApps: true)
            let alert = NSAlert()
            alert.messageText = barTexts.text(question.catalogKey, fallback: question.englishFallback)
            alert.addButton(withTitle: barTexts.text("bar_quit_confirm", fallback: "Quit"))
            alert.addButton(withTitle: barTexts.text("bar_quit_cancel", fallback: "Cancel"))
            guard alert.runModal() == .alertFirstButtonReturn else { return }
        }
        requestTermination()
    }
}
