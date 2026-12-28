import Darwin
import Foundation
import XCTest
@testable import OnCueBarCore

/// A real HTTP listener on 127.0.0.1 with a port the kernel picks; every request gets `body()`.
final class FakeStatusServer {
    let port: Int
    private let fd: Int32

    init(body: @escaping () -> String) throws {
        let listener = socket(AF_INET, SOCK_STREAM, 0)
        fd = listener
        var addr = sockaddr_in(sin_len: UInt8(MemoryLayout<sockaddr_in>.size), sin_family: sa_family_t(AF_INET),
                               sin_port: 0, sin_addr: in_addr(s_addr: inet_addr("127.0.0.1")), sin_zero: (0, 0, 0, 0, 0, 0, 0, 0))
        var size = socklen_t(MemoryLayout<sockaddr_in>.size)
        let bound = withUnsafeMutablePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(listener, $0, size) == 0 && getsockname(listener, $0, &size) == 0 }
        }
        guard bound, listen(listener, 8) == 0 else { throw POSIXError(.EADDRINUSE) }
        port = Int(UInt16(bigEndian: addr.sin_port))
        Thread.detachNewThread {
            while true {
                let client = accept(listener, nil, nil)
                if client < 0 { return }
                var buffer = [UInt8](repeating: 0, count: 4096)
                _ = read(client, &buffer, buffer.count)
                let text = body()
                let reply = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: \(text.utf8.count)\r\nConnection: close\r\n\r\n\(text)"
                _ = reply.withCString { write(client, $0, strlen($0)) }
                close(client)
            }
        }
    }

    deinit { close(fd) }
}

final class ServerSupervisorTests: XCTestCase {
    var root: URL!
    var states: [SupervisorState] = []
    let lock = NSLock()

    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory.appendingPathComponent("oncue-supervisor-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root.appendingPathComponent("run"), withIntermediateDirectories: true)
    }

    func supervisor(runtime: URL?) -> ServerSupervisor {
        ServerSupervisor(locator: ServerLocator(appSupport: root), runtime: runtime, environment: [:],
                         callbackQueue: DispatchQueue(label: "test")) { [unowned self] state in
            self.lock.lock(); self.states.append(state); self.lock.unlock()
        }
    }

    func waitFor(_ state: SupervisorState, timeout: TimeInterval = 10) {
        let end = Date().addingTimeInterval(timeout)
        while Date() < end {
            lock.lock(); let seen = states.contains(state); lock.unlock()
            if seen { return }
            Thread.sleep(forTimeInterval: 0.05)
        }
        XCTFail("never reached \(state); saw \(states)")
    }

    func stop(_ supervisor: ServerSupervisor, deadline: TimeInterval = 5) -> StopOutcome? {
        let done = expectation(description: "stop")
        var outcome: StopOutcome?
        supervisor.stop(deadline: deadline) { outcome = $0; done.fulfill() }
        wait(for: [done], timeout: deadline + 5)
        return outcome
    }

    /// A runtime stand-in that records it was started, then runs `body`.
    func script(_ body: String) throws -> URL {
        let url = root.appendingPathComponent("OnCue-runtime")
        try "#!/bin/sh\necho $$ > \"\(root.path)/spawned\"\n\(body)\n".write(to: url, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: url.path)
        return url
    }

    var spawned: Bool { FileManager.default.fileExists(atPath: root.appendingPathComponent("spawned").path) }

    /// The stand-in's own pid, which it wrote before printing anything.
    var childPid: String { ((try? String(contentsOf: root.appendingPathComponent("spawned"), encoding: .utf8)) ?? "0").trimmingCharacters(in: .newlines) }

    func testLiveRuntimeIsAttachedNeverSpawnedAndNeverSignalled() throws {
        let pid = getpid()
        let server = try FakeStatusServer { #"{"app":"oncue","phase":"recording","pid":\#(pid)}"# }
        try #"{"schema":1,"port":\#(server.port),"pid":\#(pid)}"#.write(to: root.appendingPathComponent("run/server.json"), atomically: true, encoding: .utf8)
        let subject = supervisor(runtime: try script("exit 0"))
        subject.start()
        waitFor(.ready(port: server.port))
        XCTAssertFalse(spawned)
        XCTAssertNil(subject.ownedPid)
        XCTAssertEqual(stop(subject), .leftAttached)
    }

    func testNoLiveRuntimeSpawnsOneAndQuitStopsIt() throws {
        let server = try FakeStatusServer { #"{"app":"oncue","phase":"idle","pid":\#(self.childPid)}"# }
        // A stale endpoint file (dead pid) is skipped, not attached.
        try #"{"schema":1,"port":\#(server.port),"pid":999999}"#.write(to: root.appendingPathComponent("run/server.json"), atomically: true, encoding: .utf8)
        let subject = supervisor(runtime: try script("echo 'ONCUE_READY port=\(server.port)'\nexec sleep 30"))
        subject.start()
        waitFor(.ready(port: server.port))
        XCTAssertTrue(spawned)
        let pid = try XCTUnwrap(subject.ownedPid)
        XCTAssertEqual(stop(subject), .stopped)
        XCTAssertFalse(parentProcessExists(pid))
    }

    func testRuntimeThatIgnoresSigtermIsKilledAfterTheDeadline() throws {
        let server = try FakeStatusServer { #"{"app":"oncue","phase":"idle","pid":\#(self.childPid)}"# }
        let subject = supervisor(runtime: try script("trap '' TERM\necho 'ONCUE_READY port=\(server.port)'\nwhile :; do sleep 0.2; done"))
        subject.start()
        waitFor(.ready(port: server.port))
        XCTAssertEqual(stop(subject, deadline: 0.5), .killed)
    }

    func testReadyLineFromAnotherProcessIsNotReady() throws {
        let server = try FakeStatusServer { #"{"app":"oncue","phase":"idle","pid":\#(getpid())}"# }
        let subject = supervisor(runtime: try script("echo 'ONCUE_READY port=\(server.port)'\nexec sleep 30"))
        subject.start()
        waitFor(.failed("Port \(server.port) did not answer as this OnCue."))
        XCTAssertFalse(states.contains(.ready(port: server.port)))
        XCTAssertEqual(stop(subject), .stopped)
    }

    func testRetryRevalidatesTheSameChildAfterTransientReadinessFailure() throws {
        var reads = 0
        let server = try FakeStatusServer {
            reads += 1
            return reads == 1 ? "{}" : #"{"app":"oncue","phase":"idle","pid":\#(self.childPid)}"#
        }
        let subject = supervisor(runtime: try script("echo 'ONCUE_READY port=\(server.port)'\nexec sleep 30"))
        subject.start()
        waitFor(.failed("Port \(server.port) did not answer as this OnCue."))
        let pid = subject.ownedPid
        subject.start()
        waitFor(.ready(port: server.port))
        XCTAssertEqual(subject.ownedPid, pid)
        XCTAssertEqual(stop(subject), .stopped)
    }

    func testTakenPortIsReportedAsForeignService() throws {
        let runtime = try script("echo 'ONCUE_PORT_TAKEN port=4321'\nexit 1")
        for _ in 0..<50 {
            lock.lock(); states.removeAll(); lock.unlock()
            let subject = supervisor(runtime: runtime)
            subject.start()
            waitFor(.foreignService(port: 4321), timeout: 2)
            let end = Date().addingTimeInterval(2)
            while subject.ownedPid != nil && Date() < end { Thread.sleep(forTimeInterval: 0.01) }
            XCTAssertNil(subject.ownedPid)
            subject.callbackQueue.sync {}
            lock.lock(); let seen = states; lock.unlock()
            XCTAssertEqual(seen, [.starting, .foreignService(port: 4321)])
        }
    }

    func testFinalPortTakenLineIsConsumedAfterTermination() throws {
        // The inherited pipe delivers its last line after the runtime has already exited.
        let subject = supervisor(runtime: try script("(sleep 0.25; echo 'ONCUE_PORT_TAKEN port=4321') &\nexit 1"))
        subject.start()
        waitFor(.foreignService(port: 4321), timeout: 2)
        subject.callbackQueue.sync {}
        lock.lock(); let seen = states; lock.unlock()
        XCTAssertEqual(seen, [.starting, .foreignService(port: 4321)])
    }

    func testExitDoesNotWaitIndefinitelyForGrandchildStdout() throws {
        let subject = supervisor(runtime: try script("sleep 5 &\nexit 3"))
        subject.start()
        waitFor(.failed("OnCue stopped while starting (exit 3)."), timeout: 2)
        XCTAssertNil(subject.ownedPid)
    }

    func testMissingOrDyingRuntimeFailsWithoutGuessingAPort() throws {
        let missing = supervisor(runtime: root.appendingPathComponent("absent"))
        missing.start()
        waitFor(.failed("OnCue-runtime was not found next to the app."))
        XCTAssertEqual(stop(missing), .noRuntime)
        let dying = supervisor(runtime: try script("exit 3"))
        dying.start()
        waitFor(.failed("OnCue stopped while starting (exit 3)."))
    }
}
