import Darwin
import Foundation

public enum SingleInstanceError: Error, Equatable {
    case pathEscapesRoot(String)
    case cannotOpen(errno: Int32)
    case alreadyRunning
}

/// One shell per user: an exclusive `flock` on `run/shell.lock` under the app-support root.
/// A second launch posts `showLibraryNotification` and exits (app-schil.md 2.1).
public enum SingleInstanceGuard {
    public static let showLibraryNotification = "nl.vincentvandeth.oncue.showLibrary"
    public static let lockRelativePath = "run/shell.lock"

    /// The lock path under `root`, refused when it leaves the root. The directory is created and
    /// resolved once (symlinks included) before the check, so a link out of the root is refused too.
    public static func lockURL(root: URL, relative: String = lockRelativePath) throws -> URL {
        guard !relative.hasPrefix("/"), !relative.split(separator: "/").contains("..") else {
            throw SingleInstanceError.pathEscapesRoot(relative)
        }
        let candidate = root.appendingPathComponent(relative)
        let directory = candidate.deletingLastPathComponent()
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        guard let realRoot = realPath(root), let realDirectory = realPath(directory),
              realDirectory == realRoot || realDirectory.hasPrefix(realRoot + "/") else {
            throw SingleInstanceError.pathEscapesRoot(relative)
        }
        return URL(fileURLWithPath: realDirectory).appendingPathComponent(candidate.lastPathComponent)
    }

    /// Takes the lock and returns the descriptor, which must stay open for the life of the process.
    public static func acquire(at url: URL) throws -> Int32 {
        let fd = open(url.path, O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0o600)
        guard fd >= 0 else { throw SingleInstanceError.cannotOpen(errno: errno) }
        guard flock(fd, LOCK_EX | LOCK_NB) == 0 else {
            let error = errno
            close(fd)
            if error == EWOULDBLOCK { throw SingleInstanceError.alreadyRunning }
            throw SingleInstanceError.cannotOpen(errno: error)
        }
        return fd
    }

    private static func realPath(_ url: URL) -> String? {
        guard let resolved = realpath(url.path, nil) else { return nil }
        defer { free(resolved) }
        return String(cString: resolved)
    }
}
