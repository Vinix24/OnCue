/// ServiceManagement's four known states, plus a fail-closed future/unknown state.
public enum LoginItemStatus: String, Equatable {
    case enabled, requiresApproval, notRegistered, notFound, unknown
}

public enum LoginItemAction: Equatable {
    case none, register, unregister
}

/// A request is satisfied only by a confirmed enabled or not-registered state.
/// The caller renders `message` and re-reads the status after a change or returning from Settings.
public struct LoginItemPlan: Equatable {
    public let status: LoginItemStatus
    public let action: LoginItemAction
    public let isSatisfied: Bool
    public let message: String?
}

public func loginItemPlan(enabled: Bool, status: LoginItemStatus) -> LoginItemPlan {
    let action: LoginItemAction
    let message: String?
    switch (enabled, status) {
    case (true, .notRegistered):
        action = .register
        message = nil
    case (false, .enabled), (false, .requiresApproval):
        action = .unregister
        message = nil
    case (true, .requiresApproval):
        action = .none
        message = "Allow OnCue in System Settings > General > Login Items to start it at login."
    case (_, .notFound):
        action = .none
        message = "macOS could not find the OnCue login item. Open the installed OnCue app and try again."
    case (_, .unknown):
        action = .none
        message = "macOS returned an unknown login item status. Check OnCue in System Settings > General > Login Items."
    case (true, .enabled), (false, .notRegistered):
        action = .none
        message = nil
    }
    return LoginItemPlan(
        status: status, action: action,
        isSatisfied: enabled ? status == .enabled : status == .notRegistered,
        message: message
    )
}
