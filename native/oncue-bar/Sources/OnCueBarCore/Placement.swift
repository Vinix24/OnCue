import CoreGraphics

/// Fixed geometry of the floating bar: a drag grip, the web view, and the
/// close button at the right edge. Keeping it here makes the layout unit-testable
/// without starting AppKit.
public enum BarLayout {
    public static let gripWidth: CGFloat = 10
    public static let webSize = CGSize(width: 340, height: 56)
    public static let closeButtonWidth: CGFloat = 28
    public static let margin: CGFloat = 12

    /// Whole panel: grip + web view + close button.
    public static let panelSize = CGSize(
        width: gripWidth + webSize.width + closeButtonWidth,
        height: webSize.height
    )

    /// The web view, immediately right of the drag grip.
    public static let webFrame = CGRect(x: gripWidth, y: 0, width: webSize.width, height: webSize.height)

    /// The close button, at the right edge and outside the web view.
    public static let closeButtonFrame = CGRect(
        x: gripWidth + webSize.width,
        y: 0,
        width: closeButtonWidth,
        height: webSize.height
    )
}

/// Top-right origin of a window inside the visible frame of a screen.
/// AppKit coordinates: the origin is bottom-left, y grows upwards.
public func topRightOrigin(visibleFrame: CGRect, windowSize: CGSize, margin: CGFloat) -> CGPoint {
    CGPoint(
        x: visibleFrame.maxX - windowSize.width - margin,
        y: visibleFrame.maxY - windowSize.height - margin
    )
}
