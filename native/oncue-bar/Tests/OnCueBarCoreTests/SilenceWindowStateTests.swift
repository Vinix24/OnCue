import XCTest
@testable import OnCueBarCore

final class SilenceWindowStateTests: XCTestCase {
    func testOnlySilenceStateRoutesShowAndHide() {
        XCTAssertEqual(silenceWindowVisibility(["type": "silenceState", "pending": ["state": "pending"]]), true)
        XCTAssertEqual(silenceWindowVisibility(["type": "silenceState", "pending": NSNull()]), false)
        for body: Any in [NSNull(), "bad", [:], ["type": "other", "pending": NSNull()],
                         ["type": "silenceState"], ["type": "silenceState", "pending": true],
                         ["type": "silenceState", "pending": ["state": "unknown"]]] {
            XCTAssertNil(silenceWindowVisibility(body))
        }
    }
}
