import AppKit
import OnCueBarCore
import WebKit

/// The shell's web view: loads only pages of the local server it was made for. A link elsewhere
/// opens in the default browser; any other navigation is refused and logged. Responses of the local
/// server that are attachments are saved through a save panel; file inputs open an open panel.
final class ShellWebView: WKWebView, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
    let port: Int
    var onLoadFailure: ((Error) -> Void)?

    init(port: Int, soundWithoutClick: Bool = false) {
        self.port = port
        let configuration = WKWebViewConfiguration()
        if soundWithoutClick { configuration.mediaTypesRequiringUserActionForPlayback = [] }
        super.init(frame: .zero, configuration: configuration)
        navigationDelegate = self
        uiDelegate = self
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override var needsPanelToBecomeKey: Bool { true }


    func webView(
        _ webView: WKWebView,
        decidePolicyFor action: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        if action.shouldPerformDownload,
           shellActionIsAllowedDownload(
               url: url, port: port, sourceFrameURL: action.sourceFrame.request.url) {
            decisionHandler(.download)
            return
        }
        if url.scheme == "http" && url.host == "127.0.0.1" && url.port == port && action.targetFrame != nil {
            decisionHandler(.allow)
            return
        }
        if url.scheme == "http" || url.scheme == "https" { NSWorkspace.shared.open(url) }
        else { shellLog.error("blocked navigation to \(url.absoluteString, privacy: .public)") }
        decisionHandler(.cancel)
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor response: WKNavigationResponse,
        decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void
    ) {
        let disposition = (response.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition")
        let isDownload = shellResponseIsDownload(
            url: response.response.url, port: port,
            contentDisposition: disposition, canShowMIMEType: response.canShowMIMEType)
        decisionHandler(isDownload ? .download : .allow)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(
        _ download: WKDownload,
        decideDestinationUsing response: URLResponse,
        suggestedFilename: String,
        completionHandler: @escaping (URL?) -> Void
    ) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = safeSuggestedFilename(suggestedFilename)
        panel.directoryURL = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
        panel.canCreateDirectories = true
        let finish: (NSApplication.ModalResponse) -> Void = { result in
            completionHandler(result == .OK ? panel.url : nil)
        }
        if let window { panel.beginSheetModal(for: window, completionHandler: finish) }
        else { finish(panel.runModal()) }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        shellLog.error("download failed: \(error.localizedDescription, privacy: .public)")
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = "The download failed"
        alert.informativeText = error.localizedDescription
        alert.runModal()
    }

    func webView(
        _ webView: WKWebView,
        runOpenPanelWith parameters: WKOpenPanelParameters,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping ([URL]?) -> Void
    ) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseFiles = true
        panel.canChooseDirectories = parameters.allowsDirectories
        let finish: (NSApplication.ModalResponse) -> Void = { result in
            completionHandler(result == .OK ? panel.urls : nil)
        }
        if let window { panel.beginSheetModal(for: window, completionHandler: finish) }
        else { finish(panel.runModal()) }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) { shellDelegate?.refreshTitles(port: port) }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) { onLoadFailure?(error) }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) { onLoadFailure?(error) }
}
