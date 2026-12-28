import Foundation

/// Whether a response from the shell's web view must be saved instead of shown. Only the shell's own
/// local server (`http://127.0.0.1:<port>`) qualifies; every other origin keeps normal navigation.
/// A missing header is not an attachment; a MIME type WebKit cannot show is a download.
public func shellResponseIsDownload(
    url: URL?, port: Int, contentDisposition: String?, canShowMIMEType: Bool
) -> Bool {
    guard let url, url.scheme == "http", url.host == "127.0.0.1", url.port == port else { return false }
    if !canShowMIMEType { return true }
    guard let value = contentDisposition else { return false }
    let kind = value.split(separator: ";", maxSplits: 1).first.map {
        $0.trimmingCharacters(in: .whitespaces).lowercased()
    }
    return kind == "attachment"
}

/// Whether a navigation action that WebKit flags as a download may be granted. Only the shell's own
/// server qualifies: `http://127.0.0.1:<port>/...`, a `blob:` URL minted by that server's pages
/// (`blob:http://127.0.0.1:<port>/<id>`), or a `data:` URL requested from a page of that server
/// (`sourceFrameURL`). Anything else is not granted and falls through to the normal policy.
public func shellActionIsAllowedDownload(url: URL?, port: Int, sourceFrameURL: URL?) -> Bool {
    guard let url else { return false }
    func isLocal(_ candidate: URL?) -> Bool {
        guard let candidate else { return false }
        return candidate.scheme == "http" && candidate.host == "127.0.0.1" && candidate.port == port
    }
    switch url.scheme {
    case "http":
        return isLocal(url)
    case "blob":
        let prefix = "blob:"
        let text = url.absoluteString
        guard text.hasPrefix(prefix) else { return false }
        return isLocal(URL(string: String(text.dropFirst(prefix.count))))
    case "data":
        return isLocal(sourceFrameURL)
    default:
        return false
    }
}

/// A file name that is safe to offer in a save panel: control characters are dropped, path separators
/// split the name and `.`/`..` parts are discarded, the rest is joined with `_` (the extension stays).
/// An empty result becomes `download`.
public func safeSuggestedFilename(_ name: String) -> String {
    let cleaned = String(name.unicodeScalars.filter { !CharacterSet.controlCharacters.contains($0) })
    let parts = cleaned
        .split(whereSeparator: { $0 == "/" || $0 == "\\" })
        .map { $0.trimmingCharacters(in: .whitespaces) }
        .filter { !$0.isEmpty && $0 != "." && $0 != ".." }
    let joined = parts.joined(separator: "_")
    return joined.isEmpty ? "download" : joined
}
