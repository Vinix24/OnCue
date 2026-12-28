import Darwin
import Foundation

/// The bar's command-line options. The launcher always passes a port, optionally a
/// hotkey and — since the parent watch — the pid of the OnCue process that started it.
public struct BarOptions: Equatable {
    public let port: Int
    public let hotkey: String
    public let parentPid: Int32?

    public init(port: Int, hotkey: String, parentPid: Int32?) {
        self.port = port
        self.hotkey = hotkey
        self.parentPid = parentPid
    }
}

/// Why the arguments could not be read. Both end in a non-zero exit, with the
/// message on stderr; an unparsable parent pid is an error rather than a silent
/// "no watch", which would leave the bar on screen after OnCue is gone.
public enum BarOptionError: Error, Equatable {
    case missingPort
    case invalidParentPid(String?)
}

public let defaultBarHotkey = "ctrl+option+r"

/// Reads `--port <n>`, `--hotkey <spec>` and `--parent-pid <n>` (in any order).
/// Unknown arguments are ignored, as before.
public func parseBarArguments(_ arguments: [String], defaultHotkey: String = defaultBarHotkey) throws -> BarOptions {
    var port: Int?
    var hotkey = defaultHotkey
    var parentPid: Int32?
    var args = arguments.makeIterator()
    while let arg = args.next() {
        switch arg {
        case "--port":
            port = args.next().flatMap { Int($0) }
        case "--hotkey":
            hotkey = args.next() ?? hotkey
        case "--parent-pid":
            guard let value = args.next() else { throw BarOptionError.invalidParentPid(nil) }
            guard let parsed = Int32(value), parsed > 1 else { throw BarOptionError.invalidParentPid(value) }
            parentPid = parsed
        default:
            break
        }
    }
    guard let port, (1...65535).contains(port) else { throw BarOptionError.missingPort }
    return BarOptions(port: port, hotkey: hotkey, parentPid: parentPid)
}

/// True when `pid` names a live process. `kill(pid, 0)` succeeds for one we may
/// signal and fails with `EPERM` for one we may not; both mean it still exists.
public func parentProcessExists(_ pid: Int32) -> Bool {
    guard pid > 1 else { return false }
    if kill(pid_t(pid), 0) == 0 { return true }
    return errno == EPERM
}

/// What to do about the parent at start.
public enum ParentWatchPlan: Equatable {
    /// The parent is alive: terminate the bar when it exits.
    case watch(pid: Int32)
    /// The parent is already gone (or this process is orphaned): quit now.
    case terminateNow
    /// No `--parent-pid` (an older launcher): keep the old behaviour.
    case none
}

/// Decides the parent watch from the parsed pid, `getppid()` and a liveness probe.
/// A given pid that is already gone, or a bar that already has pid 1 as its parent,
/// must quit at once; only a live parent is worth watching.
public func parentWatchPlan(
    parentPid: Int32?,
    currentParentPid: Int32 = getppid(),
    isAlive: (Int32) -> Bool = parentProcessExists
) -> ParentWatchPlan {
    guard let parentPid else { return .none }
    if currentParentPid == 1 { return .terminateNow }
    guard isAlive(parentPid) else { return .terminateNow }
    return .watch(pid: parentPid)
}
