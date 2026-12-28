import AppKit

/// Geometry and style of the shell's windows, testable without a window (app-schil.md 2.2).
public enum ShellWindowLayout {
    public static let libraryMinimumSize = CGSize(width: 640, height: 480)
    public static let libraryDefaultSize = CGSize(width: 960, height: 680)
    public static let libraryAutosaveName = "OnCueLibrary"

    public static let firstStartSize = CGSize(width: 480, height: 620)
    public static func firstStartStyleMask() -> NSWindow.StyleMask { [.titled, .closable, .miniaturizable] }

    public static let settingsSize = CGSize(width: 560, height: 640)
    public static let settingsAutosaveName = "OnCueSettings"

    /// Run in the settings page when its window is shown again: Escape or the dialog's x closes only
    /// the dialog, so every Cmd+, reopens it (a no-op while it is open or before the page has loaded).
    public static let reopenSettingsScript = "window.OnCueSettings && window.OnCueSettings.open()"

    /// The origin that centres `windowSize` in `visibleFrame`, never left of or below the frame.
    public static func centeredOrigin(visibleFrame: CGRect, windowSize: CGSize) -> CGPoint {
        CGPoint(
            x: max(visibleFrame.minX, (visibleFrame.minX + (visibleFrame.width - windowSize.width) / 2).rounded(.down)),
            y: max(visibleFrame.minY, (visibleFrame.minY + (visibleFrame.height - windowSize.height) / 2).rounded(.down))
        )
    }

    public static func libraryStyleMask() -> NSWindow.StyleMask { [.titled, .closable, .miniaturizable, .resizable] }

    /// Settings is a fixed-size window: it can be closed and minimized, never resized.
    public static func settingsStyleMask() -> NSWindow.StyleMask { [.titled, .closable, .miniaturizable] }
}
