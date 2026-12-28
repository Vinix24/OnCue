import OnCueBarCore
import ServiceManagement

/// Registers the running app bundle. Constructing the controller never changes login settings.
@available(macOS 13.0, *)
@MainActor
final class LoginItemController {
    private let service = SMAppService.mainApp

    var status: LoginItemStatus {
        switch service.status {
        case .enabled: return .enabled
        case .requiresApproval: return .requiresApproval
        case .notRegistered: return .notRegistered
        case .notFound: return .notFound
        @unknown default: return .unknown
        }
    }

    /// Call in response to an explicit setting change. Errors propagate; the returned plan uses
    /// the actual status after the operation, so registration never implies approval.
    func setEnabled(_ enabled: Bool) throws -> LoginItemPlan {
        switch loginItemPlan(enabled: enabled, status: status).action {
        case .register: try service.register()
        case .unregister: try service.unregister()
        case .none: break
        }
        return loginItemPlan(enabled: enabled, status: status)
    }

    /// Call only when the user chooses to manage approval, then refresh `status` on return.
    func openLoginItemsSettings() {
        SMAppService.openSystemSettingsLoginItems()
    }
}
