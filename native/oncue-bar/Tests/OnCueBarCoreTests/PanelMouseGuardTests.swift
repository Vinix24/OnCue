import XCTest
@testable import OnCueBarCore

final class PanelMouseGuardTests: XCTestCase {
    func testMouseGuardUsesTheLatestShowTime() {
        for now in [9, 10, 10.499, .nan, .infinity] { XCTAssertFalse(panelMouseReady(shownAt: 10, now: now)) }
        XCTAssertTrue(panelMouseReady(shownAt: 10, now: 10.5))
        XCTAssertFalse(panelMouseReady(shownAt: 10.3, now: 10.5))
        XCTAssertTrue(panelMouseReady(shownAt: 10.3, now: 10.8))
        XCTAssertFalse(panelMouseReady(shownAt: .infinity, now: 10.5))
    }
}
