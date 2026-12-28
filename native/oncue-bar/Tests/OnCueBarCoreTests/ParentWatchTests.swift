import XCTest
@testable import OnCueBarCore

final class ParentWatchTests: XCTestCase {
    private func options(_ arguments: [String]) throws -> BarOptions {
        try parseBarArguments(arguments)
    }

    // ---- argument parsing ---------------------------------------------------------------

    func testMissingParentFlagKeepsTheOldBehaviour() throws {
        let parsed = try options(["--port", "8780"])
        XCTAssertEqual(parsed.port, 8780)
        XCTAssertEqual(parsed.hotkey, defaultBarHotkey)
        XCTAssertNil(parsed.parentPid)
    }

    func testValidParentPidIsParsed() throws {
        let parsed = try options(["--port", "8780", "--parent-pid", "4242", "--hotkey", "ctrl+option+x"])
        XCTAssertEqual(parsed.parentPid, 4242)
        XCTAssertEqual(parsed.hotkey, "ctrl+option+x")
    }

    func testParentPidMayComeBeforeThePort() throws {
        let parsed = try options(["--parent-pid", "77", "--port", "8781"])
        XCTAssertEqual(parsed.port, 8781)
        XCTAssertEqual(parsed.parentPid, 77)
    }

    func testMissingPortStillFails() {
        XCTAssertThrowsError(try options(["--parent-pid", "42"])) {
            XCTAssertEqual($0 as? BarOptionError, .missingPort)
        }
    }

    func testUnparsableOrZeroParentPidIsAnError() {
        XCTAssertThrowsError(try options(["--port", "8780", "--parent-pid", "abc"])) {
            XCTAssertEqual($0 as? BarOptionError, .invalidParentPid("abc"))
        }
        XCTAssertThrowsError(try options(["--port", "8780", "--parent-pid", "0"])) {
            XCTAssertEqual($0 as? BarOptionError, .invalidParentPid("0"))
        }
        XCTAssertThrowsError(try options(["--port", "8780", "--parent-pid"])) {
            XCTAssertEqual($0 as? BarOptionError, .invalidParentPid(nil))
        }
    }

    // ---- the should-quit-at-start decision ----------------------------------------------

    func testMissingFlagDoesNotWatch() {
        XCTAssertEqual(parentWatchPlan(parentPid: nil, currentParentPid: 500, isAlive: { _ in true }), .none)
    }

    func testLiveParentIsWatched() {
        let plan = parentWatchPlan(parentPid: 4242, currentParentPid: 4242, isAlive: { $0 == 4242 })
        XCTAssertEqual(plan, .watch(pid: 4242))
    }

    func testDeadParentQuitsAtOnce() {
        let plan = parentWatchPlan(parentPid: 4242, currentParentPid: 900, isAlive: { _ in false })
        XCTAssertEqual(plan, .terminateNow)
    }

    func testOrphanedBarQuitsAtOnceEvenWhenThePidLooksAlive() {
        // getppid() == 1 means the parent already died and the bar was reparented to launchd.
        let plan = parentWatchPlan(parentPid: 4242, currentParentPid: 1, isAlive: { _ in true })
        XCTAssertEqual(plan, .terminateNow)
    }

    func testParentProcessExistsRejectsTheUnusablePids() {
        XCTAssertFalse(parentProcessExists(0))
        XCTAssertFalse(parentProcessExists(1))
        XCTAssertFalse(parentProcessExists(-3))
    }

    func testParentProcessExistsSeesThisProcess() {
        XCTAssertTrue(parentProcessExists(getpid()))
    }
}
