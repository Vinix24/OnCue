import XCTest
@testable import OnCueBarCore

final class LoginItemPlanTests: XCTestCase {
    func testBridgeStatusNames() {
        let statuses: [LoginItemStatus] = [.enabled, .requiresApproval, .notRegistered, .notFound, .unknown]
        XCTAssertEqual(statuses.map(\.rawValue), ["enabled", "requiresApproval", "notRegistered", "notFound", "unknown"])
    }

    func testEnablingRegistersAnUnregisteredApp() {
        let plan = loginItemPlan(enabled: true, status: .notRegistered)
        XCTAssertEqual(plan.status, .notRegistered)
        XCTAssertEqual(plan.action, .register)
        XCTAssertFalse(plan.isSatisfied)
        XCTAssertNil(plan.message)
    }

    func testAlreadyEnabledDoesNothing() {
        let plan = loginItemPlan(enabled: true, status: .enabled)
        XCTAssertEqual(plan.action, .none)
        XCTAssertTrue(plan.isSatisfied)
        XCTAssertNil(plan.message)
    }

    func testPendingApprovalDoesNotRegisterAgainAndExplainsHowToApprove() {
        let plan = loginItemPlan(enabled: true, status: .requiresApproval)
        XCTAssertEqual(plan.status, .requiresApproval)
        XCTAssertEqual(plan.action, .none)
        XCTAssertFalse(plan.isSatisfied)
        XCTAssertEqual(plan.message, "Allow OnCue in System Settings > General > Login Items to start it at login.")
    }

    func testDisablingUnregistersEnabledAndPendingApps() {
        for status in [LoginItemStatus.enabled, .requiresApproval] {
            let plan = loginItemPlan(enabled: false, status: status)
            XCTAssertEqual(plan.status, status)
            XCTAssertEqual(plan.action, .unregister)
            XCTAssertFalse(plan.isSatisfied)
            XCTAssertNil(plan.message)
        }
    }

    func testAlreadyDisabledDoesNothing() {
        let plan = loginItemPlan(enabled: false, status: .notRegistered)
        XCTAssertEqual(plan.action, .none)
        XCTAssertTrue(plan.isSatisfied)
        XCTAssertNil(plan.message)
    }

    func testNotFoundBlocksEitherRequestWithGuidance() {
        for enabled in [true, false] {
            let plan = loginItemPlan(enabled: enabled, status: .notFound)
            XCTAssertEqual(plan.status, .notFound)
            XCTAssertEqual(plan.action, .none)
            XCTAssertFalse(plan.isSatisfied)
            XCTAssertEqual(plan.message, "macOS could not find the OnCue login item. Open the installed OnCue app and try again.")
        }
    }

    func testUnknownStatusBlocksEitherRequestWithGuidance() {
        for enabled in [true, false] {
            let plan = loginItemPlan(enabled: enabled, status: .unknown)
            XCTAssertEqual(plan.status, .unknown)
            XCTAssertEqual(plan.action, .none)
            XCTAssertFalse(plan.isSatisfied)
            XCTAssertEqual(plan.message, "macOS returned an unknown login item status. Check OnCue in System Settings > General > Login Items.")
        }
    }
}
