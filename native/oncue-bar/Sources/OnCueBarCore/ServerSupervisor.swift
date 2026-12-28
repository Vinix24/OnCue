import Foundation

public enum SupervisorState: Equatable {
    case starting, ready(port: Int), failed(String), foreignService(port: Int)
}

/// What a stop did: the shell signals only a runtime it started itself.
public enum StopOutcome: Equatable {
    case noRuntime, leftAttached, stopped, killed
}

/// `GET /status` on 127.0.0.1; the body on HTTP 200, nil for anything else.
public func fetchStatus(port: Int, timeout: TimeInterval = 1) -> Data? {
    guard let url = URL(string: "http://127.0.0.1:\(port)/status") else { return nil }
    var request = URLRequest(url: url)
    request.timeoutInterval = timeout
    let done = DispatchSemaphore(value: 0)
    var body: Data?
    URLSession.shared.dataTask(with: request) { data, response, _ in
        if (response as? HTTPURLResponse)?.statusCode == 200 { body = data }
        done.signal()
    }.resume()
    return done.wait(timeout: .now() + timeout + 1) == .success ? body : nil
}

/// Finds or starts the runtime (app-schil.md 2.6). Discovery runs before any spawn: a live OnCue is
/// attached, never duplicated. A spawned runtime counts as ready only after its `ONCUE_READY` line
/// and a `/status` naming its own pid. A runtime that stops shows the failed card with Retry; the shell
/// never restarts or signals a runtime it only attached to.
public final class ServerSupervisor {
    public static let readyTimeout: TimeInterval = 60
    public static let probeInterval: TimeInterval = 2
    /// How long a quit waits for the runtime's own shutdown before SIGKILL. The one server's
    /// `SHUTDOWN_DEADLINE_S` replaces it when the shell reads that value.
    public static let stopDeadline: TimeInterval = 30

    let locator: ServerLocator
    let runtime: URL?
    let environment: [String: String]
    let logFile: URL?
    let callbackQueue: DispatchQueue
    let onChange: (SupervisorState) -> Void
    let queue = DispatchQueue(label: "nl.vincentvandeth.oncue.supervisor")

    private var state = SupervisorState.starting
    private var childPort: Int?
    private var child: Process?
    private var stdoutBuffer = Data()
    private var stdoutEnded = false
    private var terminationObserved = false
    private var attachedPid: Int32?
    private var stopping = false
    private var probe: DispatchSourceTimer?

    public init(
        locator: ServerLocator, runtime: URL?, environment: [String: String], logFile: URL? = nil,
        callbackQueue: DispatchQueue = .main, onChange: @escaping (SupervisorState) -> Void
    ) {
        self.locator = locator
        self.runtime = runtime
        self.environment = environment
        self.logFile = logFile
        self.callbackQueue = callbackQueue
        self.onChange = onChange
    }

    /// The pid of the runtime this shell started, nil when it attached or has none.
    public var ownedPid: Int32? { queue.sync { child?.processIdentifier } }

    /// Discovery, then attach or spawn. Also Retry: with an owned runtime alive it revalidates its identity.
    public func start() { queue.async { self.discoverOrSpawn() } }

    private func set(_ new: SupervisorState) { state = new; callbackQueue.async { self.onChange(new) } }

    private func discoverOrSpawn() {
        guard !stopping else { return set(state) }
        if let child {
            guard let port = childPort else { return set(state) }
            let identified = fetchStatus(port: port).flatMap { oncueStatusPid($0) } == child.processIdentifier
            return set(identified ? .ready(port: port) : .failed("Port \(port) did not answer as this OnCue."))
        }
        probe?.cancel()
        set(.starting)
        let candidates = locator.candidates(handshakePort: nil, childPid: nil, environment: environment)
        guard case let .found(port, pid) = locator.locate(candidates, status: { fetchStatus(port: $0) }) else { return spawn() }
        NSLog("OnCue: attached to the running OnCue (pid %d, port %d)", pid, port)
        attachedPid = pid
        set(.ready(port: port))
        watchAttached(port: port, pid: pid)
    }

    private func spawn() {
        guard let runtime, FileManager.default.isExecutableFile(atPath: runtime.path) else {
            return set(.failed("OnCue-runtime was not found next to the app."))
        }
        let process = Process()
        process.executableURL = runtime
        process.environment = environment.merging(["ONCUE_SHELL": "1", "ONCUE_NO_BROWSER": "1"]) { _, new in new }
        let log = logFile.flatMap(openLog)
        if let log { process.standardError = log }
        let pipe = Pipe()
        process.standardOutput = pipe
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            if chunk.isEmpty { handle.readabilityHandler = nil } else { log?.write(chunk) }
            // Queue EOF behind every chunk so termination cannot discard the last handshake.
            self?.queue.async {
                guard let self, self.child === process else { return }
                if chunk.isEmpty {
                    self.stdoutEnded = true
                    if self.terminationObserved { self.exited(process) }
                } else {
                    self.consume(chunk, from: process)
                }
            }
        }
        process.terminationHandler = { [weak self] ended in
            self?.queue.async {
                guard let self, self.child === ended else { return }
                self.terminationObserved = true
                if self.stdoutEnded {
                    self.exited(ended)
                } else {
                    // A grandchild may keep stdout open after the runtime exits.
                    self.queue.asyncAfter(deadline: .now() + 1) { [weak self] in self?.exited(ended) }
                }
            }
        }
        stdoutBuffer = Data()
        stdoutEnded = false
        terminationObserved = false
        do { try process.run() } catch { return set(.failed("OnCue-runtime could not start: \(error.localizedDescription)")) }
        child = process
        queue.asyncAfter(deadline: .now() + Self.readyTimeout) { [weak self] in
            guard let self, self.child === process, self.state == .starting else { return }
            self.set(.failed("OnCue did not start within \(Int(Self.readyTimeout)) seconds."))
            process.terminate()
        }
    }

    private func openLog(_ url: URL) -> FileHandle? {
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        let fd = open(url.path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0o600)
        return fd < 0 ? nil : FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    }

    private func consume(_ chunk: Data, from process: Process) {
        guard process === child else { return }
        stdoutBuffer.append(chunk)
        while let newline = stdoutBuffer.firstIndex(of: UInt8(ascii: "\n")) {
            let line = String(decoding: stdoutBuffer[..<newline], as: UTF8.self)
            stdoutBuffer.removeSubrange(...newline)
            if let port = parseReadyLine(line) {
                childPort = port
                let pid = process.processIdentifier
                let identified = fetchStatus(port: port).flatMap { oncueStatusPid($0) } == pid
                set(identified ? .ready(port: port) : .failed("Port \(port) did not answer as this OnCue."))
            } else if let port = parsePortTakenLine(line) {
                set(.foreignService(port: port))
            }
        }
    }

    private func exited(_ process: Process) {
        guard process === child else { return }
        child = nil
        childPort = nil
        let code = process.terminationStatus
        switch state {
        case _ where stopping, .failed, .foreignService: break
        case .ready: set(.failed("OnCue stopped (exit \(code))."))
        case .starting: set(.failed("OnCue stopped while starting (exit \(code))."))
        }
    }

    /// An attached runtime has no termination handler: a `/status` probe every 2 s notices it is gone.
    private func watchAttached(port: Int, pid: Int32) {
        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now() + Self.probeInterval, repeating: Self.probeInterval)
        timer.setEventHandler { [weak self] in
            guard let self, !self.stopping, self.attachedPid == pid else { return }
            // The pid was checked against the full identity at attach; the same pid is the same process.
            guard fetchStatus(port: port).flatMap({ oncueStatusPid($0) }) != pid else { return }
            self.probe?.cancel()
            self.attachedPid = nil
            self.set(.failed("OnCue on port \(port) stopped answering."))
        }
        probe = timer
        timer.resume()
    }

    /// Quit: SIGTERM to the runtime this shell started, SIGKILL after `deadline`. An attached runtime is left alone.
    public func stop(deadline: TimeInterval = stopDeadline, completion: @escaping (StopOutcome) -> Void) {
        queue.async {
            self.stopping = true
            self.probe?.cancel()
            guard let process = self.child, process.isRunning else {
                let outcome: StopOutcome = self.attachedPid == nil ? .noRuntime : .leftAttached
                self.callbackQueue.async { completion(outcome) }
                return
            }
            kill(process.processIdentifier, SIGTERM)
            self.awaitExit(process, until: Date().addingTimeInterval(deadline), completion: completion)
        }
    }

    private func awaitExit(_ process: Process, until end: Date, completion: @escaping (StopOutcome) -> Void) {
        if !process.isRunning {
            callbackQueue.async { completion(.stopped) }
        } else if Date() >= end {
            NSLog("OnCue: the runtime did not stop in time; killing it, its last flush may be lost")
            kill(process.processIdentifier, SIGKILL)
            callbackQueue.async { completion(.killed) }
        } else {
            queue.asyncAfter(deadline: .now() + 0.1) { self.awaitExit(process, until: end, completion: completion) }
        }
    }
}
