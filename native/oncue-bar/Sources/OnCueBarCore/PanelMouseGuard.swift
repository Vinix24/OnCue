import Foundation

public let panelMouseDelay: TimeInterval = 0.5
public func panelMouseReady(shownAt: TimeInterval, now: TimeInterval) -> Bool {
    shownAt.isFinite && now.isFinite && now - shownAt >= panelMouseDelay
}
