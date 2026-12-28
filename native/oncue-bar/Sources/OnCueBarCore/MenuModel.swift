import AppKit

/// One menu item as a value: `action` is the selector name, nil for a separator.
public struct MenuItemModel: Equatable {
    public let title: String
    public let action: String?
    public let key: String
    public let modifiers: NSEvent.ModifierFlags

    public static let separator = MenuItemModel(title: "", action: nil, key: "", modifiers: [])
}

public struct MenuModel: Equatable {
    public let title: String
    public let items: [MenuItemModel]
    /// AppKit lists the open windows in this menu; a translated title cannot identify it.
    public var isWindowMenu = false
}

private func item(_ title: String, _ action: String, _ key: String = "", _ modifiers: NSEvent.ModifierFlags = .command) -> MenuItemModel {
    MenuItemModel(title: title, action: action, key: key, modifiers: key.isEmpty ? [] : modifiers)
}

/// The shell's main menu (app-schil.md 2.2, 2.4). Settings… (Cmd+,) opens the settings window and
/// Search Recordings (Cmd+K) focuses the library's search. The Edit items use the standard
/// selectors, so copy and paste work in every web view through the responder chain.
/// `lookup` reads the catalogue's `native_menu` section; a missing or empty text stays English,
/// which is also the whole menu before the server is up.
public func shellMainMenu(_ lookup: (String) -> String? = { _ in nil }) -> [MenuModel] {
    func text(_ key: String, _ english: String) -> String {
        guard let found = lookup(key), !found.isEmpty else { return english }
        return found
    }
    return [
        MenuModel(title: "OnCue", items: [
            item(text("about", "About OnCue"), "orderFrontStandardAboutPanel:"),
            .separator,
            item(text("settings", "Settings…"), "showSettings:", ","),
            .separator,
            item(text("hide_app", "Hide OnCue"), "hide:", "h"),
            item(text("hide_others", "Hide Others"), "hideOtherApplications:", "h", [.command, .option]),
            item(text("show_all", "Show All"), "unhideAllApplications:"),
            .separator,
            item(text("quit", "Quit OnCue"), "quitOnCue:", "q"),
        ]),
        MenuModel(title: text("edit", "Edit"), items: [
            item(text("undo", "Undo"), "undo:", "z"),
            item(text("redo", "Redo"), "redo:", "z", [.command, .shift]),
            .separator,
            item(text("cut", "Cut"), "cut:", "x"),
            item(text("copy", "Copy"), "copy:", "c"),
            item(text("paste", "Paste"), "paste:", "v"),
            item(text("delete", "Delete"), "delete:"),
            item(text("select_all", "Select All"), "selectAll:", "a"),
        ]),
        MenuModel(title: text("view", "View"), items: [
            item(text("search_recordings", "Search Recordings"), "searchRecordings:", "k"),
        ]),
        MenuModel(title: text("window", "Window"), items: [
            item(text("show_library", "Show Library"), "showLibrary:", "0"),
            .separator,
            item(text("close", "Close"), "performClose:", "w"),
            item(text("minimize", "Minimize"), "performMiniaturize:", "m"),
            item(text("zoom", "Zoom"), "performZoom:"),
            .separator,
            item(text("bring_all_to_front", "Bring All to Front"), "arrangeInFront:"),
        ], isWindowMenu: true),
    ]
}
