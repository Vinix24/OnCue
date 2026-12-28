import XCTest
@testable import OnCueBarCore

final class BarVisibilityTests: XCTestCase {
    func testShellOnlyShowsRecordingPausedLostNoticeOrTranscribing() {
        for phase in ["recording", "paused", "lost", "notice", "transcribing"] {
            XCTAssertEqual(barVisibility(["phase": phase], shellMode: true), true)
        }
        for phase in ["idle", "ready", "failed", "incomplete"] {
            XCTAssertEqual(barVisibility(["phase": phase], shellMode: true), false)
        }
    }

    func testStandaloneAlwaysShows() {
        for phase in ["idle", "recording", "paused", "lost", "notice", "transcribing", "ready", "failed", "incomplete"] {
            XCTAssertEqual(barVisibility(["phase": phase], shellMode: false), true)
        }
    }

    func testOnlyTheShowLibraryActionRequestsTheLibrary() {
        XCTAssertTrue(barRequestsLibrary(["action": "showLibrary"]))
        for body: Any in [NSNull(), "showLibrary", [:], ["action": NSNull()], ["action": "quit"], ["phase": "showLibrary"]] {
            XCTAssertFalse(barRequestsLibrary(body))
        }
        XCTAssertNil(barVisibility(["action": "showLibrary"], shellMode: true))
    }

    func testInvalidMessageCannotHideTheBar() {
        for body: Any in [NSNull(), "idle", [:], ["phase": NSNull()], ["phase": true], ["phase": "unknown"]] {
            XCTAssertNil(barVisibility(body, shellMode: true))
            XCTAssertNil(barVisibility(body, shellMode: false))
        }
    }
}
