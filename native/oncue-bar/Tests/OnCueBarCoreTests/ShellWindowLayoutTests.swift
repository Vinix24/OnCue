import AppKit
import XCTest
@testable import OnCueBarCore

final class ShellWindowLayoutTests: XCTestCase {
    func testCenteredOrigin() {
        let size = CGSize(width: 400, height: 200)
        XCTAssertEqual(ShellWindowLayout.centeredOrigin(visibleFrame: CGRect(x: 0, y: 0, width: 1440, height: 900), windowSize: size),
                       CGPoint(x: 520, y: 350))
        // A second display left of the main one, and a visible frame below the menu bar.
        XCTAssertEqual(ShellWindowLayout.centeredOrigin(visibleFrame: CGRect(x: -1920, y: 100, width: 1920, height: 1055), windowSize: size),
                       CGPoint(x: -1160, y: 527))
    }

    func testWindowLargerThanTheScreenStaysOnIt() {
        let origin = ShellWindowLayout.centeredOrigin(visibleFrame: CGRect(x: 10, y: 20, width: 600, height: 400),
                                                      windowSize: ShellWindowLayout.libraryDefaultSize)
        XCTAssertEqual(origin, CGPoint(x: 10, y: 20))
    }

    func testLibraryIsANormalResizableWindow() {
        XCTAssertEqual(ShellWindowLayout.libraryStyleMask(), [.titled, .closable, .miniaturizable, .resizable])
        XCTAssertEqual(ShellWindowLayout.libraryMinimumSize, CGSize(width: 640, height: 480))
    }

    func testReopenScriptIsGuardedAndOpensTheDialog() {
        let script = ShellWindowLayout.reopenSettingsScript
        XCTAssertTrue(script.hasPrefix("window.OnCueSettings &&"))
        XCTAssertTrue(script.hasSuffix("window.OnCueSettings.open()"))
    }
}
