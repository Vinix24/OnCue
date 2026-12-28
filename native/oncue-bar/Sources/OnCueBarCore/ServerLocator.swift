import Foundation

/// Where a candidate port came from, in the order the shell tries them (app-schil.md 2.6).
public enum EndpointSource: Equatable {
    case handshake, serverFile, environment
}

/// A port to check, with the pid `/status` must name (when one is known). Every candidate
/// must answer with the full OnCue identity.
public struct EndpointCandidate: Equatable {
    public let port: Int
    public let expectedPid: Int32?
    public let source: EndpointSource
}

public enum LocateResult: Equatable {
    case found(port: Int, pid: Int32)
    case none
}

/// `ONCUE_READY port=<n>` from the runtime's stdout; nil for any other line.
public func parseReadyLine(_ line: String) -> Int? { portAfter("ONCUE_READY port=", in: line) }

/// `ONCUE_PORT_TAKEN port=<n>`: the runtime found its port used by another program.
public func parsePortTakenLine(_ line: String) -> Int? { portAfter("ONCUE_PORT_TAKEN port=", in: line) }

private func portAfter(_ prefix: String, in line: String) -> Int? {
    let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
    guard trimmed.hasPrefix(prefix), let port = Int(trimmed.dropFirst(prefix.count)), (1...65535).contains(port) else {
        return nil
    }
    return port
}

/// The pid and port of the one server's `run/server.json` (`schema` 1).
/// Anything else, including a parse failure, is nil: a file is never a running server by itself.
public func parseEndpointFile(_ data: Data) -> (port: Int, pid: Int32)? {
    guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let port = exactInt(object["port"]), (1...65535).contains(port),
          let pid = exactInt(object["pid"]), pid > 1, pid <= Int(Int32.max) else { return nil }
    guard exactInt(object["schema"]) == 1 else { return nil }
    return (port, Int32(pid))
}

/// The pid a `/status` body names when it is OnCue: `app == "oncue"`, a string `phase`, an
/// integer `pid`. A missing or different `app` never passes.
public func oncueStatusPid(_ data: Data) -> Int32? {
    guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          object["phase"] is String,
          let pid = exactInt(object["pid"]), pid > 1, pid <= Int(Int32.max) else { return nil }
    guard let app = object["app"] as? String, app == "oncue" else { return nil }
    return Int32(pid)
}

/// JSON booleans and floats bridge to NSNumber too; only a real integer counts.
private func exactInt(_ value: Any?) -> Int? {
    guard let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
          !CFNumberIsFloatType(number) else { return nil }
    return number.intValue
}

/// Finds a running OnCue without guessing: no port is compiled in and there is no fallback.
public struct ServerLocator {
    public let appSupport: URL

    public init(appSupport: URL) { self.appSupport = appSupport }

    public var serverFile: URL { appSupport.appendingPathComponent("run/server.json") }

    /// The candidates in order. A file whose pid is dead or that does not parse is skipped.
    public func candidates(
        handshakePort: Int?,
        childPid: Int32?,
        environment: [String: String],
        readFile: (URL) -> Data? = { try? Data(contentsOf: $0) },
        isAlive: (Int32) -> Bool = parentProcessExists
    ) -> [EndpointCandidate] {
        var list: [EndpointCandidate] = []
        if let handshakePort, let childPid {
            list.append(EndpointCandidate(port: handshakePort, expectedPid: childPid, source: .handshake))
        }
        if let data = readFile(serverFile) {
            if let entry = parseEndpointFile(data) {
                if isAlive(entry.pid) {
                    list.append(EndpointCandidate(port: entry.port, expectedPid: entry.pid, source: .serverFile))
                }
            } else {
                NSLog("OnCue: skipping unreadable endpoint file %@", serverFile.path)
            }
        }
        if let pinned = environment["ONCUE_SERVER_PORT"].flatMap({ Int($0) }), (1...65535).contains(pinned) {
            list.append(EndpointCandidate(port: pinned, expectedPid: nil, source: .environment))
        }
        return list
    }

    /// The first candidate whose `/status` answers with the exact identity (and the expected pid).
    /// `status` returns the body of `GET /status` on a port, or nil when nothing answered with 200.
    public func locate(_ candidates: [EndpointCandidate], status: (Int) -> Data?) -> LocateResult {
        for candidate in candidates {
            guard let body = status(candidate.port),
                  let pid = oncueStatusPid(body) else { continue }
            if let expected = candidate.expectedPid, expected != pid { continue }
            return .found(port: candidate.port, pid: pid)
        }
        return .none
    }
}
