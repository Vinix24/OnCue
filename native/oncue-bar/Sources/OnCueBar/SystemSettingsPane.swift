import AppKit
import OnCueBarCore

extension SystemSettingsPane {
    static func open(_ name: String?) -> Bool {
        guard let url = url(for: name) else { return false }
        return NSWorkspace.shared.open(url)
    }
}
