import AppKit
import OnCueBarCore
import WebKit
import os

let shellLog = Logger(subsystem: "nl.vincentvandeth.oncue", category: "shell")

/// The app the user sees (app-schil.md 2.1, ADR-011): Dock icon, menu bar, library window, and the
/// runtime as a child it found or started. Kept alive here; `NSApp.delegate` is weak.
var shellDelegate: ShellAppDelegate?
var shellTermSource: DispatchSourceSignal?
/// The single-instance lock; open for the life of the process.
var shellLockDescriptor: Int32 = -1

final class ShellAppDelegate: NSObject, NSApplicationDelegate, OfflineActions {
    let appSupport: URL
    var supervisor: ServerSupervisor!
    var quitCoordinator: QuitCoordinator!
    var library: LibraryWindowController!
    private var searchRequested = false
    private var state = SupervisorState.starting
    private var reveal = false
    private lazy var firstStart = FirstStartWindowController(actions: self)
    private var loginItems: LoginItemController!
    lazy var settings = SettingsWindowController(loginItems: loginItems, consentNotifications: consentNotifications)
    let consent = ConsentWindowController()
    private(set) lazy var consentNotifications = ConsentNotificationController { [weak self] in self?.consent.bringToFront() }
    let silence = SilenceWindowController()
    private var menuModel = shellMainMenu()
    private let calendarSource = CalendarSource()

    init(appSupport: URL) { self.appSupport = appSupport }

    var logFile: URL { appSupport.appendingPathComponent("data/logs/runtime.log") }

    func applicationDidFinishLaunching(_ notification: Notification) {
        loginItems = LoginItemController()
        // SMAppService.mainApp supplies a login Apple event, not a command-line argument.
        let event = NSAppleEventManager.shared().currentAppleEvent
        let loginLaunch = event?.eventID == kAEOpenApplication
            && event?.paramDescriptor(forKeyword: keyAEPropData)?.enumCodeValue == keyAELaunchedAsLogInItem
        reveal = opensLibraryAtLaunch(
            arguments: Array(CommandLine.arguments.dropFirst()), isLoginItemLaunch: loginLaunch
        )
        NSApp.mainMenu = MenuBuilder.mainMenu(menuModel)
        library = LibraryWindowController(actions: self, loginItems: loginItems, consentNotifications: consentNotifications)
        // In the bundle the Python entry sits next to the shell as OnCue-runtime (app-schil.md 2.8).
        let runtime = Bundle.main.executableURL?.deletingLastPathComponent().appendingPathComponent("OnCue-runtime")
        supervisor = ServerSupervisor(
            locator: ServerLocator(appSupport: appSupport), runtime: runtime,
            environment: ProcessInfo.processInfo.environment, logFile: logFile
        ) { [weak self] state in self?.apply(state) }
        quitCoordinator = QuitCoordinator(supervisor: supervisor)
        DistributedNotificationCenter.default().addObserver(
            forName: Notification.Name(SingleInstanceGuard.showLibraryNotification), object: nil, queue: .main
        ) { [weak self] _ in self?.showLibrary(nil) }
        firstStart.onClose = { [weak self] in self?.reveal = false }
        firstStart.onComplete = { [weak self] port, reveal in
            guard let self else { return }
            if controller?.port != port { controller?.close(); controller = BarController(port: port, shellMode: true) }
            self.library.apply(.ready(port: port))
            if reveal { self.library.show() }
            if self.searchRequested { self.library.focusSearch(); self.searchRequested = false }
        }
        registerHotkey(defaultBarHotkey)
        // After an update WebKit can still hold the pages of the old version. Only cached files go, before
        // the first page loads; what a page stored itself (local storage, cookies) stays.
        WKWebsiteDataStore.default().removeData(
            ofTypes: [WKWebsiteDataTypeDiskCache, WKWebsiteDataTypeMemoryCache], modifiedSince: .distantPast
        ) { [weak self] in self?.supervisor.start() }
    }

    func apply(_ state: SupervisorState) {
        self.state = state
        quitCoordinator.port = nil
        calendarSource.stop()
        if case let .ready(port) = state {
            quitCoordinator.port = port
            calendarSource.start(port: port)
            refreshTitles(port: port)
        }
        if case .ready = state {} else { library.apply(state) }
        firstStart.apply(state, reveal: reveal)
        settings.apply(state)
        consent.apply(state)
        consentNotifications.apply(state)
        silence.apply(state)
    }

    /// Menu and window titles in the app language. Runs when the server is ready and after every page
    /// load: a language change reloads the open pages, including the hidden consent page.
    func refreshTitles(port: Int) {
        barTexts.fetch(port: port) { [weak self] in
            guard let self else { return }
            self.settings.refreshTitle()
            let model = shellMainMenu(barTexts.menuText)
            guard model != self.menuModel else { return }
            self.menuModel = model
            NSApp.mainMenu = MenuBuilder.mainMenu(model)
            // The new Window menu starts without the windows that are already open.
            for window in NSApp.windows where window.isVisible && !window.isExcludedFromWindowsMenu && !(window is NSPanel) {
                NSApp.addWindowsItem(window, title: window.title, filename: false)
            }
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showLibrary(nil)
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    /// Stops only a runtime this shell started; waits for its own shutdown before the app exits.
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let supervisor else { return .terminateNow }
        supervisor.stop { outcome in
            shellLog.log("runtime on quit: \(String(describing: outcome), privacy: .public)")
            NSApp.reply(toApplicationShouldTerminate: true)
        }
        return .terminateLater
    }

    // Menu and offline-card actions, reached through the responder chain.
    @objc func quitOnCue(_ sender: Any?) { quitCoordinator.quit() }
    @objc func retry(_ sender: Any?) { supervisor.start() }
    @objc func showLibrary(_ sender: Any?) { reveal = true; firstStart.apply(state, reveal: true) }
    @objc func showSettings(_ sender: Any?) { settings.show() }
    @objc func searchRecordings(_ sender: Any?) { searchRequested = true; showLibrary(sender) }

    @objc func showLogs(_ sender: Any?) {
        let target = FileManager.default.fileExists(atPath: logFile.path) ? logFile : appSupport
        NSWorkspace.shared.activateFileViewerSelecting([target])
    }
}

/// Shell mode: one instance per user, then the app. A second launch asks the first to show its library.
func runShell() -> Never {
    // A `SalesCopilot` folder from before the rebrand moves to OnCue (DataFolderMove). The lock is taken
    // under the move lock, in the chosen folder, so no other launch moves that folder afterwards.
    let parent = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support")
    var lock: Result<Int32, Error> = .failure(SingleInstanceError.cannotOpen(errno: 0))
    let support = DataFolderMove.resolve(parent: parent, log: { message in
        FileHandle.standardError.write(Data("OnCue: \(message)\n".utf8))
        shellLog.log("data folder: \(message, privacy: .public)")
    }, pin: { folder in lock = Result { try SingleInstanceGuard.acquire(at: SingleInstanceGuard.lockURL(root: folder)) } })
    do {
        shellLockDescriptor = try lock.get()
    } catch SingleInstanceError.alreadyRunning {
        DistributedNotificationCenter.default().postNotificationName(
            Notification.Name(SingleInstanceGuard.showLibraryNotification), object: nil, userInfo: nil, deliverImmediately: true
        )
        exit(0)
    } catch {
        FileHandle.standardError.write(Data("OnCue: cannot take the single-instance lock: \(error)\n".utf8))
        exit(1)
    }
    let app = NSApplication.shared
    app.setActivationPolicy(.regular)
    shellDelegate = ShellAppDelegate(appSupport: support)
    app.delegate = shellDelegate
    signal(SIGTERM, SIG_IGN)
    shellTermSource = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
    shellTermSource?.setEventHandler { requestTermination() }
    shellTermSource?.resume()
    app.run()
    exit(0)
}
