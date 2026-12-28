import AppKit
import XCTest
@testable import OnCueBarCore

final class MenuModelTests: XCTestCase {
    let menu = shellMainMenu()
    var items: [MenuItemModel] { menu.flatMap(\.items).filter { $0.action != nil } }

    func item(_ title: String) -> MenuItemModel? { items.first { $0.title == title } }

    func testSettingsAndSearchItemsHaveTheirKeys() {
        XCTAssertEqual(menu.map(\.title), ["OnCue", "Edit", "View", "Window"])
        XCTAssertEqual(item("Settings…").map { [$0.key, $0.action] }, [",", "showSettings:"])
        XCTAssertEqual(item("Settings…")?.modifiers, .command)
        XCTAssertEqual(item("Search Recordings").map { [$0.key, $0.action] }, ["k", "searchRecordings:"])
        XCTAssertEqual(item("Search Recordings")?.modifiers, .command)
        XCTAssertTrue(menu.first { $0.title == "OnCue" }!.items.contains { $0.title == "Settings…" })
        XCTAssertTrue(menu.first { $0.title == "View" }!.items.contains { $0.title == "Search Recordings" })
    }

    func testSettingsWindowIsFixedSize() {
        XCTAssertEqual(ShellWindowLayout.settingsSize, CGSize(width: 560, height: 640))
        let mask = ShellWindowLayout.settingsStyleMask()
        XCTAssertFalse(mask.contains(.resizable))
        XCTAssertTrue(mask.contains(.closable))
    }

    func testKeyEquivalentsAndStandardEditSelectors() {
        XCTAssertEqual(item("Quit OnCue").map { [$0.key, $0.action] }, ["q", "quitOnCue:"])
        XCTAssertEqual(item("Close")?.key, "w")
        XCTAssertEqual(item("Show Library").map { [$0.key, $0.action] }, ["0", "showLibrary:"])
        XCTAssertEqual(item("Redo")?.modifiers, [.command, .shift])
        XCTAssertEqual(item("Delete")?.modifiers, [])
        let edit = menu.first { $0.title == "Edit" }!.items.compactMap(\.action)
        XCTAssertEqual(edit, ["undo:", "redo:", "cut:", "copy:", "paste:", "delete:", "selectAll:"])
    }

    func testLookupTextIsUsedForMenuAndItemTitles() {
        let translated = shellMainMenu { "t:\($0)" }
        XCTAssertEqual(translated.map(\.title), ["OnCue", "t:edit", "t:view", "t:window"])
        XCTAssertEqual(translated[0].items[0].title, "t:about")
        XCTAssertTrue(translated.flatMap(\.items).filter { $0.action != nil }.allSatisfy { $0.title.hasPrefix("t:") })
    }

    func testEachMissingOrEmptyTextFallsBackToEnglish() {
        let partial = shellMainMenu { ["copy": "Kopieer", "paste": ""][$0] }
        XCTAssertEqual(partial[1].items.map(\.title), ["Undo", "Redo", "", "Cut", "Kopieer", "Paste", "Delete", "Select All"])
        XCTAssertEqual(partial.map(\.title), menu.map(\.title))
    }

    func testTranslationChangesTitlesOnly() {
        let translated = shellMainMenu { "t:\($0)" }
        XCTAssertEqual(translated.map { $0.items.map(\.action) }, menu.map { $0.items.map(\.action) })
        XCTAssertEqual(translated.map { $0.items.map(\.key) }, menu.map { $0.items.map(\.key) })
        XCTAssertEqual(translated.map { $0.items.map(\.modifiers.rawValue) }, menu.map { $0.items.map(\.modifiers.rawValue) })
        XCTAssertEqual(translated.map(\.isWindowMenu), [false, false, false, true])
    }

    func testNoDuplicateKeyEquivalents() {
        let keyed = items.filter { !$0.key.isEmpty }.map { "\($0.key)/\($0.modifiers.rawValue)" }
        XCTAssertEqual(Set(keyed).count, keyed.count, "\(keyed)")
    }
}
