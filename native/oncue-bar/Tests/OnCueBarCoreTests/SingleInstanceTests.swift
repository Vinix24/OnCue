import Foundation
import XCTest
@testable import OnCueBarCore

final class SingleInstanceTests: XCTestCase {
    var root: URL!

    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory.appendingPathComponent("oncue-lock-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    }

    func testLockPathStaysUnderTheRoot() throws {
        let url = try SingleInstanceGuard.lockURL(root: root)
        XCTAssertTrue(url.path.hasSuffix("/run/shell.lock"))
        let real = realpath(root.path, nil)!
        defer { free(real) }
        XCTAssertTrue(url.path.hasPrefix(String(cString: real) + "/run/"))
    }

    func testEscapesAreRefused() throws {
        for relative in ["../shell.lock", "run/../../shell.lock", "/tmp/shell.lock"] {
            XCTAssertThrowsError(try SingleInstanceGuard.lockURL(root: root, relative: relative)) {
                XCTAssertEqual($0 as? SingleInstanceError, .pathEscapesRoot(relative))
            }
        }
        let outside = FileManager.default.temporaryDirectory.appendingPathComponent("oncue-out-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: outside, withIntermediateDirectories: true)
        try FileManager.default.createSymbolicLink(at: root.appendingPathComponent("link"), withDestinationURL: outside)
        XCTAssertThrowsError(try SingleInstanceGuard.lockURL(root: root, relative: "link/shell.lock"))
    }

    func testSecondAcquisitionFailsUntilTheFirstIsReleased() throws {
        let url = try SingleInstanceGuard.lockURL(root: root)
        let fd = try SingleInstanceGuard.acquire(at: url)
        XCTAssertThrowsError(try SingleInstanceGuard.acquire(at: url)) {
            XCTAssertEqual($0 as? SingleInstanceError, .alreadyRunning)
        }
        close(fd)
        close(try SingleInstanceGuard.acquire(at: url))
    }

    func testSymlinkAtTheLockPathIsRefused() throws {
        let target = root.appendingPathComponent("elsewhere")
        FileManager.default.createFile(atPath: target.path, contents: nil)
        let url = try SingleInstanceGuard.lockURL(root: root)
        try FileManager.default.createSymbolicLink(at: url, withDestinationURL: target)
        XCTAssertThrowsError(try SingleInstanceGuard.acquire(at: url)) {
            XCTAssertEqual($0 as? SingleInstanceError, .cannotOpen(errno: ELOOP))
        }
    }

    func testNotificationNameIsStable() {
        XCTAssertEqual(SingleInstanceGuard.showLibraryNotification, "nl.vincentvandeth.oncue.showLibrary")
    }
}
