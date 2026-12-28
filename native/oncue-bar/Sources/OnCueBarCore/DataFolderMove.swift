import Darwin
import Foundation

/// The user data folder was called `SalesCopilot` before the rebrand. The shell moves it to OnCue before
/// it takes its lock; `core/paths.py` applies the same rules when no shell runs. Nothing is deleted or merged;
/// an unused OnCue without recordings next to a `SalesCopilot` with recordings is set aside as `OnCue.unused-<UTC>`.
/// Both sides decide and rename under one exclusive `flock` on `<parent>/.oncue-move.lock`.
public enum DataFolderMove {
    public static let oldName = "SalesCopilot"
    public static let newName = "OnCue"
    /// The shell's and the server's single-instance locks, and the pin of a Python process using the old folder.
    public static let oldLocks = ["run/shell.lock", "data/run/one-server.lock", "run/in-use.lock"]
    /// The shared migration lock in the parent folder; the Python side takes the same file.
    public static let moveLockName = ".oncue-move.lock"
    /// A running v1.0.0 holds no lock; its run files (`server/legacy_guard.py`) name its live pid.
    public static let oldRunFiles = ["data/run/notetaker.json", "data/run/copilot.json"]

    public enum Decision: Equatable {
        case nothing, bothExist, oldInUse, move, setAside
    }

    /// The rules, without touching the disk. `newIsSpare`: the new folder is unused and has no
    /// recordings while the old one has at least one.
    public static func decide(oldExists: Bool, newExists: Bool, oldLockHeld: Bool, newIsSpare: Bool = false) -> Decision {
        if newExists { return !oldExists ? .nothing : (newIsSpare && !oldLockHeld ? .setAside : .bothExist) }
        if !oldExists { return .nothing }
        return oldLockHeld ? .oldInUse : .move
    }

    /// Applies the rules under `parent` and returns the folder to use this run. Holds the move lock
    /// from the first look at the folders through the rename and `pin`, which takes the shell lock in the
    /// chosen folder so no other launch moves it; `rename` is replaceable for tests only.
    public static func resolve(
        parent: URL, log: (String) -> Void, rename: (String, String) -> Int32 = { Darwin.rename($0, $1) },
        pin: (URL) -> Void = { _ in }
    ) -> URL {
        let old = parent.appendingPathComponent(oldName), new = parent.appendingPathComponent(newName)
        let lockPath = parent.appendingPathComponent(moveLockName).path
        let lockFd = open(lockPath, O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0o600)
        var lockErr = lockFd < 0 ? errno : 0
        if lockFd >= 0 && flock(lockFd, LOCK_EX) != 0 { lockErr = errno }
        defer { if lockFd >= 0 { close(lockFd) } }
        let use = choose(old: old, new: new, lockErr: lockErr, lockPath: lockPath, log: log, rename: rename)
        pin(use)
        return use
    }

    private static func choose(
        old: URL, new: URL, lockErr: Int32, lockPath: String, log: (String) -> Void, rename: (String, String) -> Int32
    ) -> URL {
        let oldExists = exists(old), newExists = exists(new)
        if lockErr != 0 && lockErr != ENOENT {
            log("cannot take \(lockPath) (\(String(cString: strerror(lockErr)))); not moving \(old.path) this run")
        }
        // Without the lock the move is unsafe, so the old folder counts as in use.
        let oldInUse = oldExists && (lockErr != 0 || lockHeld(in: old) || oldPidAlive(in: old))
        var keep = "", newIsSpare = false, useOld = false
        if oldExists && newExists {
            if lockErr != 0 { keep = "the move lock is not held" }
            else if lockHeld(in: new) || oldPidAlive(in: new) { keep = "\(new.path) is in use" }
            else if hasSession(in: new) != false { keep = "\(new.path) holds recordings" }
            else if oldInUse { keep = "\(old.path) is in use and \(new.path) is empty"; useOld = true }
            else if hasSession(in: old) != true { keep = "\(old.path) holds no recordings" }
            else { newIsSpare = true }
        }
        switch decide(oldExists: oldExists, newExists: newExists, oldLockHeld: oldInUse, newIsSpare: newIsSpare) {
        case .nothing:
            return new
        case .bothExist:
            let use = useOld ? old : new
            log("both \(old.path) and \(new.path) exist; using \(use.path) and moving nothing: \(keep)")
            return use
        case .setAside:
            let format = ISO8601DateFormatter()
            format.formatOptions = [.withYear, .withMonth, .withDay, .withTime, .withTimeZone]  // 20261126T101500Z
            let aside = new.deletingLastPathComponent().appendingPathComponent("\(newName).unused-\(format.string(from: Date()))")
            if exists(aside) || rename(new.path, aside.path) != 0 {
                log("both \(old.path) and \(new.path) exist; could not set \(new.path) aside, using it")
                return new
            }
            log("set the empty \(new.path) aside as \(aside.path); moving \(old.path) there")
            return move(old: old, new: new, log: log, rename: rename)
        case .oldInUse:
            log("\(old.path) is in use by another OnCue; not moving it to \(new.path) this run")
            return old
        case .move:
            return move(old: old, new: new, log: log, rename: rename)
        }
    }

    private static func move(old: URL, new: URL, log: (String) -> Void, rename: (String, String) -> Int32) -> URL {
        if rename(old.path, new.path) != 0 {
            let err = errno
            // Never hand back a folder that is gone: the caller would recreate it.
            let use = exists(old) ? old : new
            log("could not move \(old.path) to \(new.path) (\(String(cString: strerror(err)))); using \(use.path) this run")
            return use
        }
        log("moved \(old.path) to \(new.path)")
        return new
    }

    /// Whether `folder/data/sessions` has an entry not starting with "." (not .DS_Store); nil when unreadable.
    static func hasSession(in folder: URL) -> Bool? {
        let path = folder.appendingPathComponent("data/sessions").path
        guard let dir = opendir(path) else { return errno == ENOENT ? false : nil }
        defer { closedir(dir) }
        while let entry = readdir(dir) {
            let name = withUnsafeBytes(of: entry.pointee.d_name) { String(decoding: $0.prefix { $0 != 0 }, as: UTF8.self) }
            if !name.hasPrefix(".") { return true }
        }
        return false
    }

    /// True when a run file of a v1.0.0 in `folder` names a live process, or is there but not readable
    /// as one (as in `core/paths.py`): only a missing file counts as absent.
    static func oldPidAlive(in folder: URL) -> Bool {
        for relative in oldRunFiles {
            let path = folder.appendingPathComponent(relative).path
            var info = stat()
            if lstat(path, &info) != 0 && errno == ENOENT { continue }
            guard let data = FileManager.default.contents(atPath: path),
                  let body = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let number = body["pid"] as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
                  let pid = Int32(exactly: number.doubleValue), pid > 0
            else { return true }  // there but not a valid pid: cannot prove no v1.0.0 runs
            if kill(pid, 0) == 0 { return true }
            if errno == EPERM { return true }
        }
        return false
    }

    private static func exists(_ url: URL) -> Bool {
        var info = stat()
        return lstat(url.path, &info) == 0
    }

    /// True when another process holds a lock in `folder`, or when that cannot be checked.
    static func lockHeld(in folder: URL) -> Bool {
        for relative in oldLocks {
            let fd = open(folder.appendingPathComponent(relative).path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW)
            if fd < 0 {
                if errno == ENOENT { continue }
                return true
            }
            defer { close(fd) }
            if flock(fd, LOCK_EX | LOCK_NB) != 0 { return true }
        }
        return false
    }
}
