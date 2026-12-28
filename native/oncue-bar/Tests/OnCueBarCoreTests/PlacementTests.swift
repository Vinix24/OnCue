import CoreGraphics
import XCTest
@testable import OnCueBarCore

final class PlacementTests: XCTestCase {
    private let size = CGSize(width: 290, height: 56)

    func testTopRightOnScreenAtZeroOrigin() {
        let frame = CGRect(x: 0, y: 0, width: 1440, height: 900)
        let origin = topRightOrigin(visibleFrame: frame, windowSize: size, margin: 12)
        XCTAssertEqual(origin, CGPoint(x: 1440 - 290 - 12, y: 900 - 56 - 12))
    }

    func testMenuBarInsetKeepsBarBelowMenuBar() {
        let frame = CGRect(x: 0, y: 0, width: 1440, height: 900 - 38)
        let origin = topRightOrigin(visibleFrame: frame, windowSize: size, margin: 12)
        XCTAssertEqual(origin.y, 862 - 56 - 12)
        XCTAssertEqual(origin.x, 1138)
    }

    func testScreenWithNonZeroOrigin() {
        let frame = CGRect(x: -1920, y: 200, width: 1920, height: 1055)
        let origin = topRightOrigin(visibleFrame: frame, windowSize: size, margin: 12)
        XCTAssertEqual(origin, CGPoint(x: -290 - 12, y: 1255 - 56 - 12))
    }

    func testPanelIsWiderByTheCloseButton() {
        XCTAssertEqual(BarLayout.panelSize.width, BarLayout.gripWidth + BarLayout.webSize.width + BarLayout.closeButtonWidth)
        XCTAssertEqual(BarLayout.panelSize.height, BarLayout.webSize.height)
        XCTAssertGreaterThan(BarLayout.panelSize.width, 290 + 56)
    }

    func testCloseButtonSitsInsideThePanelAndRightOfTheWebView() {
        let button = BarLayout.closeButtonFrame
        let web = BarLayout.webFrame
        XCTAssertGreaterThanOrEqual(button.minX, web.maxX)
        XCTAssertEqual(button.minX, web.maxX)
        XCTAssertEqual(button.maxX, BarLayout.panelSize.width)
        XCTAssertEqual(button.minY, 0)
        XCTAssertEqual(button.maxY, BarLayout.panelSize.height)
        let panel = CGRect(origin: .zero, size: BarLayout.panelSize)
        XCTAssertTrue(panel.contains(button))
    }

    func testWiderPanelKeepsTheTopRightMargin() {
        let frame = CGRect(x: 0, y: 0, width: 1440, height: 900)
        let origin = topRightOrigin(visibleFrame: frame, windowSize: BarLayout.panelSize, margin: BarLayout.margin)
        XCTAssertEqual(origin.x + BarLayout.panelSize.width, frame.maxX - BarLayout.margin)
        XCTAssertEqual(origin.y + BarLayout.panelSize.height, frame.maxY - BarLayout.margin)
        XCTAssertEqual(origin.x, frame.maxX - BarLayout.panelSize.width - 12)
    }
}
