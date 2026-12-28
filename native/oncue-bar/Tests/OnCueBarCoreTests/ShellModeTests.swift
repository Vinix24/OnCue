import XCTest
@testable import OnCueBarCore

final class ShellModeTests: XCTestCase {
    func testShellIsTheDefaultAndTheBarMustBeAskedFor() {
        for arguments in [[], ["--port", "8760"], ["--shell"], ["--login"]] {
            XCTAssertTrue(wantsShellMode(arguments: arguments, environment: [:]), "\(arguments)")
        }
        XCTAssertTrue(wantsShellMode(arguments: [], environment: ["ONCUE_BAR_ONLY": "0"]))
        XCTAssertFalse(wantsShellMode(arguments: ["--bar-only"], environment: [:]))
        XCTAssertFalse(wantsShellMode(arguments: ["--port", "1", "--bar-only"], environment: [:]))
        XCTAssertFalse(wantsShellMode(arguments: [], environment: ["ONCUE_BAR_ONLY": "1"]))
        XCTAssertFalse(wantsShellMode(arguments: ["--shell"], environment: ["ONCUE_BAR_ONLY": "1"]))
    }
}

final class LaunchWindowTests: XCTestCase {
    func testSystemLoginLaunchWithoutArgumentsOpensNoWindow() {
        XCTAssertFalse(opensLibraryAtLaunch(arguments: [], isLoginItemLaunch: true))
        XCTAssertFalse(opensLibraryAtLaunch(arguments: ["--shell"], isLoginItemLaunch: true))
        XCTAssertFalse(opensLibraryAtLaunch(arguments: ["--login"], isLoginItemLaunch: true))
    }

    func testLoginLaunchOpensNoWindowAndAManualLaunchOpensTheLibrary() {
        XCTAssertFalse(opensLibraryAtLaunch(arguments: ["--shell", "--login"]))
        XCTAssertFalse(opensLibraryAtLaunch(arguments: ["--login"]))
        XCTAssertTrue(opensLibraryAtLaunch(arguments: []))
        XCTAssertTrue(opensLibraryAtLaunch(arguments: ["--shell"]))
        XCTAssertTrue(opensLibraryAtLaunch(arguments: ["--logins"]))
    }
}
