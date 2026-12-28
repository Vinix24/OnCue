import AVFoundation
import OnCueBarCore
import WebKit

final class PermissionBridge: NSObject, WKScriptMessageHandlerWithReply {
    private let loginItems: LoginItemController?
    private let consentNotifications: ConsentNotificationController?
    private weak var view: ShellWebView?
    private let done: (() -> Void)?
    private let allowsRequest: Bool
    private let monitor: PermissionMonitor
    static let requestLine = "  requestMicrophone: () => call('requestMicrophone'),\n"
    static let script = """
    const call = (type, pane) => window.webkit.messageHandlers.oncueShell.postMessage(pane === undefined ? {type} : {type, pane});
    window.oncueShell = { platform: "macos",
      getLoginItem: () => call('getLoginItem'),
      setLoginItem: enabled => window.webkit.messageHandlers.oncueShell.postMessage({type: 'setLoginItem', enabled}),
      openLoginItemsSettings: () => call('openLoginItemsSettings'),
      getConsentNotifications: () => call('getConsentNotifications'),
      setConsentNotifications: enabled => window.webkit.messageHandlers.oncueShell.postMessage({type: 'setConsentNotifications', enabled}),
      getPermissions: () => call('getPermissions'),
      requestMicrophone: () => call('requestMicrophone'),
      openSettings: pane => call('openSettings', pane),
      onPermissions: callback => window.addEventListener('oncue-permissions', event => callback(event.detail))
    };
    """
    static func source(allowsRequest: Bool) -> String {
        allowsRequest ? script : script.replacingOccurrences(of: requestLine, with: "")
    }

    init(view: ShellWebView, allowsRequest: Bool = true, loginItems: LoginItemController? = nil,
         consentNotifications: ConsentNotificationController? = nil, done: (() -> Void)? = nil) {
        self.loginItems = loginItems
        self.consentNotifications = consentNotifications
        self.view = view
        self.done = done
        self.allowsRequest = allowsRequest
        // The setup card owns its polling lifetime; the library keeps its monitor.
        monitor = PermissionMonitor(view: view, pollsWhileVisible: !allowsRequest, activated: { [weak view] in
            view?.evaluateJavaScript("window.dispatchEvent(new CustomEvent('oncue-activated'))")
        }) { [weak view] state in
            view?.evaluateJavaScript("window.dispatchEvent(new CustomEvent('oncue-permissions', {detail:{microphone:'\(state.rawValue)'}}))")
        }
        super.init()
        let content = view.configuration.userContentController
        content.addScriptMessageHandler(self, contentWorld: .page, name: "oncueShell")
        content.addUserScript(WKUserScript(source: Self.source(allowsRequest: allowsRequest), injectionTime: .atDocumentStart, forMainFrameOnly: true))
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage,
                               replyHandler: @escaping (Any?, String?) -> Void) {
        guard let view, message.webView === view, message.frameInfo.isMainFrame,
              message.frameInfo.securityOrigin.protocol == "http", message.frameInfo.securityOrigin.host == "127.0.0.1",
              message.frameInfo.securityOrigin.port == view.port,
              let body = message.body as? [String: Any], let type = body["type"] as? String else {
            shellLog.error("ignored invalid permission bridge message")
            replyHandler(nil, "Invalid permission message"); return
        }
        switch type {
        case "getLoginItem", "setLoginItem", "openLoginItemsSettings":
            guard let loginItems else { replyHandler(nil, "Login item action failed"); return }
            do {
                if type == "openLoginItemsSettings" {
                    loginItems.openLoginItemsSettings(); replyHandler(true, nil)
                } else if type == "setLoginItem" {
                    guard let enabled = body["enabled"] as? Bool else { replyHandler(nil, "Login item action failed"); return }
                    replyHandler(["status": try loginItems.setEnabled(enabled).status.rawValue], nil)
                } else { replyHandler(["status": loginItems.status.rawValue], nil) }
            } catch { replyHandler(nil, "Login item action failed") }
        case "getConsentNotifications", "setConsentNotifications":
            guard let notifications = consentNotifications else { replyHandler(nil, "Notification action failed"); return }
            let send = { (status: String) in replyHandler(["enabled": notifications.enabled, "status": status], nil) }
            if type == "getConsentNotifications" { notifications.status(send); return }
            guard let enabled = body["enabled"] as? Bool else { replyHandler(nil, "Notification action failed"); return }
            notifications.setEnabled(enabled, reply: send)
        case "getPermissions": replyHandler(["microphone": monitor.refresh().rawValue], nil)
        case "requestMicrophone" where allowsRequest:
            AVCaptureDevice.requestAccess(for: .audio) { [self] _ in
                DispatchQueue.main.async { replyHandler(["microphone": self.monitor.refresh().rawValue], nil) }
            }
        case "openSettings" where SystemSettingsPane.open(body["pane"] as? String): replyHandler(true, nil)
        case "firstStartDone" where done != nil: done?(); replyHandler(true, nil)
        default:
            shellLog.error("ignored unsupported permission bridge message")
            replyHandler(nil, "Permission action failed")
        }
    }
}
