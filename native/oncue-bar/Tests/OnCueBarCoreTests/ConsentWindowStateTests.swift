import XCTest
@testable import OnCueBarCore

final class ConsentWindowStateTests: XCTestCase {
    func testPromptShowsAndNullHides() {
        XCTAssertEqual(consentPanelVisibility(for: ["type": "consentState", "pending": ["prompt_id": "p1"]]), true)
        XCTAssertEqual(consentPanelVisibility(for: ["type": "consentState", "pending": NSNull()]), false)
    }

    func testMissingMalformedAndUnknownMessagesDoNotChangeVisibility() {
        for body: Any in [NSNull(), "bad", [:], ["type": "unknown", "pending": NSNull()],
                          ["type": "consentState"], ["type": "consentState", "pending": true],
                          ["type": "consentState", "pending": [:]],
                          ["type": "consentState", "pending": ["prompt_id": NSNull()]],
                          ["type": "consentState", "pending": ["prompt_id": ""]]] {
            XCTAssertNil(consentPanelVisibility(for: body))
        }
    }
}
