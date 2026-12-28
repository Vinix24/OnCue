import XCTest
@testable import OnCueBarCore

final class FirstStartPolicyTests: XCTestCase {
    func testOnlyStartingWaitsForTheRevealGracePeriod() {
        XCTAssertEqual(FirstStartPolicy.startingGracePeriod, 1.5)
        XCTAssertEqual(FirstStartPolicy.revealDelay(for: .starting), FirstStartPolicy.startingGracePeriod)
        XCTAssertEqual(FirstStartPolicy.revealDelay(for: .failed("Startup failed")), 0)
        XCTAssertEqual(FirstStartPolicy.revealDelay(for: .foreignService(port: 9000)), 0)
        XCTAssertEqual(FirstStartPolicy.revealDelay(for: .ready(port: 9000)), 0)
    }

    func testLaunchAndDoneRequireAnExactPersistedBoolean() {
        for (json, expected) in [("{\"complete\":true}", false), ("{\"complete\":false}", true)] {
            XCTAssertEqual(FirstStartPolicy.shouldShow(data: Data(json.utf8), statusCode: 200), expected)
        }
        for json in ["{}", "null", "[]", "broken", "{\"complete\":null}", "{\"complete\":1}", "{\"complete\":\"yes\"}"] {
            XCTAssertNil(FirstStartPolicy.shouldShow(data: Data(json.utf8), statusCode: 200))
        }
        XCTAssertNil(FirstStartPolicy.shouldShow(data: nil, statusCode: 200))
        for status in [nil, 500, 204] { XCTAssertNil(FirstStartPolicy.shouldShow(data: Data("{\"complete\":true}".utf8), statusCode: status)) }
        XCTAssertEqual(ShellWindowLayout.firstStartSize, CGSize(width: 480, height: 620))
        XCTAssertEqual(ShellWindowLayout.firstStartStyleMask(), [.titled, .closable, .miniaturizable])
    }
}
