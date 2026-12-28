import AppKit
import OnCueBarCore

/// Turns `shellMainMenu()` into AppKit menus. Items have no target, so the responder chain
/// delivers them: the web view for the Edit items, the app delegate for the shell's own actions.
enum MenuBuilder {
    static func mainMenu(_ model: [MenuModel] = shellMainMenu()) -> NSMenu {
        let main = NSMenu()
        for menuModel in model {
            let menu = NSMenu(title: menuModel.title)
            for itemModel in menuModel.items {
                guard let action = itemModel.action else { menu.addItem(.separator()); continue }
                let item = NSMenuItem(title: itemModel.title, action: NSSelectorFromString(action), keyEquivalent: itemModel.key)
                item.keyEquivalentModifierMask = itemModel.modifiers
                menu.addItem(item)
            }
            let top = NSMenuItem(title: menuModel.title, action: nil, keyEquivalent: "")
            top.submenu = menu
            main.addItem(top)
            if menuModel.isWindowMenu { NSApp.windowsMenu = menu }
        }
        return main
    }
}
