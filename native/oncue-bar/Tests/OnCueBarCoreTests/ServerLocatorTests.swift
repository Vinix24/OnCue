import Foundation
import XCTest
@testable import OnCueBarCore

final class ServerLocatorTests: XCTestCase {
    let locator = ServerLocator(appSupport: URL(fileURLWithPath: "/support"))

    func status(app: String? = "oncue", pid: Int) -> Data {
        var body: [String: Any] = ["phase": "idle", "pid": pid]
        if let app { body["app"] = app }
        return try! JSONSerialization.data(withJSONObject: body)
    }

    func files(_ map: [String: String]) -> (URL) -> Data? {
        { url in map[url.path].map { Data($0.utf8) } }
    }

    func testHandshakePortWinsOverTheFiles() {
        let list = locator.candidates(
            handshakePort: 41000, childPid: 900, environment: [:],
            readFile: files(["/support/run/server.json": #"{"schema":1,"port":42000,"pid":800}"#]), isAlive: { _ in true }
        )
        XCTAssertEqual(list.map(\.source), [.handshake, .serverFile])
        let result = locator.locate(list) { $0 == 41000 ? self.status(pid: 900) : self.status(pid: 800) }
        XCTAssertEqual(result, .found(port: 41000, pid: 900))
    }

    func testLiveServerFileIsAttachedAndStalePidIsSkipped() {
        let read = files([
            "/support/run/server.json": #"{"schema":1,"port":42000,"pid":800}"#,
        ])
        let live = locator.candidates(handshakePort: nil, childPid: nil, environment: [:], readFile: read, isAlive: { _ in true })
        XCTAssertEqual(locator.locate(live) { $0 == 42000 ? self.status(pid: 800) : nil }, .found(port: 42000, pid: 800))
        let stale = locator.candidates(handshakePort: nil, childPid: nil, environment: [:], readFile: read, isAlive: { _ in false })
        XCTAssertEqual(stale, [])
    }

    func testStatusMustNameTheFilesPid() {
        let list = locator.candidates(
            handshakePort: nil, childPid: nil, environment: [:],
            readFile: files(["/support/run/server.json": #"{"schema":1,"port":42000,"pid":800}"#]), isAlive: { _ in true }
        )
        XCTAssertEqual(locator.locate(list) { _ in self.status(pid: 801) }, .none)
    }

    func testMalformedFilesAreSkippedNotTrusted() {
        for text in ["", "{", "[]", #"{"schema":2,"port":42000,"pid":800}"#, #"{"port":42000,"pid":800}"#,
                     #"{"schema":1,"port":"42000","pid":800}"#, #"{"schema":1,"port":42000,"pid":true}"#,
                     #"{"schema":1,"port":42000.5,"pid":800}"#, #"{"schema":1,"port":0,"pid":800}"#] {
            let list = locator.candidates(
                handshakePort: nil, childPid: nil, environment: [:],
                readFile: files(["/support/run/server.json": text]), isAlive: { _ in true }
            )
            XCTAssertEqual(list, [], text)
        }
    }

    func testNothingFoundNeverFallsBackToAKnownPort() {
        let list = locator.candidates(handshakePort: nil, childPid: nil, environment: [:], readFile: { _ in nil }, isAlive: { _ in true })
        XCTAssertEqual(list, [])
        var asked: [Int] = []
        XCTAssertEqual(locator.locate(list) { asked.append($0); return self.status(pid: 5) }, .none)
        XCTAssertEqual(asked, [])
    }

    func testEnvironmentPortIsAnExplicitOverrideWithFullIdentity() {
        let list = locator.candidates(handshakePort: nil, childPid: nil, environment: ["ONCUE_SERVER_PORT": "44000"], readFile: { _ in nil })
        XCTAssertEqual(list, [EndpointCandidate(port: 44000, expectedPid: nil, source: .environment)])
        XCTAssertEqual(locator.locate(list) { _ in self.status(pid: 55) }, .found(port: 44000, pid: 55))
        XCTAssertEqual(locator.locate(list) { _ in self.status(app: nil, pid: 55) }, .none)
        XCTAssertEqual(locator.candidates(handshakePort: nil, childPid: nil, environment: ["ONCUE_SERVER_PORT": "x"], readFile: { _ in nil }), [])
    }

    func testIdentityRejectsForeignAndOtherApps() {
        XCTAssertNil(oncueStatusPid(status(app: "other", pid: 5)))
        XCTAssertNil(oncueStatusPid(status(app: nil, pid: 5)))
        XCTAssertEqual(oncueStatusPid(status(app: "oncue", pid: 5)), 5)
        XCTAssertNil(oncueStatusPid(Data("<html>".utf8)))
        XCTAssertNil(oncueStatusPid(Data(#"{"app":"oncue","phase":"idle","pid":"5"}"#.utf8)))
        XCTAssertNil(oncueStatusPid(Data(#"{"app":"oncue","pid":5}"#.utf8)))
    }

    func testLegacyRunFilesAreNeverRead() {
        var read: [String] = []
        let list = locator.candidates(handshakePort: nil, childPid: nil, environment: [:], readFile: { read.append($0.path); return nil })
        XCTAssertEqual(list, [])
        XCTAssertEqual(read, ["/support/run/server.json"])
    }

    func testAForeignServiceOnTheFilesPortIsNotAttached() {
        let list = locator.candidates(
            handshakePort: nil, childPid: nil, environment: [:],
            readFile: files(["/support/run/server.json": #"{"schema":1,"port":42000,"pid":800}"#]), isAlive: { _ in true }
        )
        XCTAssertEqual(locator.locate(list) { _ in self.status(app: "other", pid: 800) }, .none)
        XCTAssertEqual(locator.locate(list) { _ in self.status(app: nil, pid: 800) }, .none)
        XCTAssertEqual(locator.locate(list) { _ in Data("<html>".utf8) }, .none)
    }

    func testNearIdenticalEndpointFilesAreIgnored() {
        let read = files([
            "/support/run/server.json": #"{"schema":1,"port":42000,"pid":800}"#,
            "/support/run/server.json.tmp": #"{"schema":1,"port":42001,"pid":801}"#,
            "/support/run/.server.abc.tmp": #"{"schema":1,"port":42002,"pid":802}"#,
            "/support/run/server-old.json": #"{"schema":1,"port":42003,"pid":803}"#,
            "/support/data/run/notetaker.json": #"{"port":43000,"pid":700}"#,
            "/support/data/run/copilot.json": #"{"port":43001,"pid":701}"#,
        ])
        let list = locator.candidates(handshakePort: nil, childPid: nil, environment: [:], readFile: read, isAlive: { _ in true })
        XCTAssertEqual(list, [EndpointCandidate(port: 42000, expectedPid: 800, source: .serverFile)])
        // A server that answers with another pid than the file names is not the file's server.
        XCTAssertEqual(locator.locate(list) { _ in self.status(pid: 801) }, .none)
        XCTAssertEqual(locator.locate(list) { _ in self.status(pid: 800) }, .found(port: 42000, pid: 800))
    }

    func testRuntimeLines() {
        XCTAssertEqual(parseReadyLine("ONCUE_READY port=41000\n"), 41000)
        XCTAssertEqual(parsePortTakenLine("ONCUE_PORT_TAKEN port=8780"), 8780)
        for line in ["ONCUE_READY port=", "ONCUE_READY port=0", "ONCUE_READY port=99999", "READY 41000", "ONCUE_READY port=4x"] {
            XCTAssertNil(parseReadyLine(line), line)
        }
    }
}
