import Darwin
import Foundation
import XCTest
@testable import OnCueBarCore

final class DataFolderMoveTests: XCTestCase {
    var parent: URL!
    var logs: [String] = []
    var old: URL { parent.appendingPathComponent("SalesCopilot") }
    var new: URL { parent.appendingPathComponent("OnCue") }

    override func setUpWithError() throws {
        parent = FileManager.default.temporaryDirectory.appendingPathComponent("oncue-move-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: old.appendingPathComponent("data/sessions/s1"), withIntermediateDirectories: true)
        try Data("RIFF".utf8).write(to: old.appendingPathComponent("data/sessions/s1/mic.wav"))
    }

    override func tearDown() { chmod(parent.path, 0o700) }

    private func resolve() -> URL { DataFolderMove.resolve(parent: parent) { self.logs.append($0) } }

    func testRules() {
        XCTAssertEqual(DataFolderMove.decide(oldExists: true, newExists: false, oldLockHeld: false), .move)
        XCTAssertEqual(DataFolderMove.decide(oldExists: true, newExists: false, oldLockHeld: true), .oldInUse)
        XCTAssertEqual(DataFolderMove.decide(oldExists: true, newExists: true, oldLockHeld: false), .bothExist)
        XCTAssertEqual(DataFolderMove.decide(oldExists: true, newExists: true, oldLockHeld: false, newIsSpare: true), .setAside)
        XCTAssertEqual(DataFolderMove.decide(oldExists: true, newExists: true, oldLockHeld: true, newIsSpare: true), .bothExist)
        XCTAssertEqual(DataFolderMove.decide(oldExists: false, newExists: true, oldLockHeld: false), .nothing)
        XCTAssertEqual(DataFolderMove.decide(oldExists: false, newExists: false, oldLockHeld: false), .nothing)
    }

    func testOnlyTheOldFolderMoves() throws {
        XCTAssertEqual(resolve().path, new.path)
        XCTAssertEqual(try Data(contentsOf: new.appendingPathComponent("data/sessions/s1/mic.wav")), Data("RIFF".utf8))
        XCTAssertFalse(FileManager.default.fileExists(atPath: old.path))
        XCTAssertEqual(resolve().path, new.path)  // a second start is a no-op
    }

    func testAnEmptyNewFolderIsSetAsideAndTheOldOneMoves() throws {
        try FileManager.default.createDirectory(at: new.appendingPathComponent("data/sessions"), withIntermediateDirectories: true)
        try Data("test build".utf8).write(to: new.appendingPathComponent("keep.txt"))
        var pinned: URL?
        let use = DataFolderMove.resolve(parent: parent, log: { self.logs.append($0) }, pin: { pinned = $0 })
        XCTAssertEqual(use.path, new.path)
        XCTAssertEqual(pinned?.path, new.path)
        XCTAssertEqual(try Data(contentsOf: new.appendingPathComponent("data/sessions/s1/mic.wav")), Data("RIFF".utf8))
        XCTAssertFalse(FileManager.default.fileExists(atPath: old.path))
        let asides = try FileManager.default.contentsOfDirectory(atPath: parent.path).filter { $0.hasPrefix("OnCue.unused-") }
        XCTAssertEqual(asides.count, 1)
        XCTAssertNotNil(asides[0].range(of: #"^OnCue\.unused-\d{8}T\d{6}Z$"#, options: .regularExpression))
        XCTAssertEqual(try Data(contentsOf: parent.appendingPathComponent(asides[0]).appendingPathComponent("keep.txt")), Data("test build".utf8))
    }

    func testBothFoldersAreLeftAlone() throws {
        try FileManager.default.createDirectory(at: new.appendingPathComponent("data/sessions/s2"), withIntermediateDirectories: true)
        XCTAssertEqual(resolve().path, new.path)
        XCTAssertTrue(FileManager.default.fileExists(atPath: old.appendingPathComponent("data/sessions/s1/mic.wav").path))
        XCTAssertTrue(logs.joined().contains(old.path) && logs.joined().contains(new.path))
    }

    func testAHeldOldLockBlocksTheMove() throws {
        let lock = try SingleInstanceGuard.lockURL(root: old)
        let fd = try SingleInstanceGuard.acquire(at: lock)
        defer { close(fd) }
        XCTAssertEqual(resolve().path, old.path)
        XCTAssertFalse(FileManager.default.fileExists(atPath: new.path))
    }

    func testAFailedRenameKeepsTheOldFolder() {
        close(open(parent.appendingPathComponent(".oncue-move.lock").path, O_RDWR | O_CREAT, 0o600))
        chmod(parent.path, 0o500)
        XCTAssertEqual(resolve().path, old.path)
        XCTAssertTrue(FileManager.default.fileExists(atPath: old.appendingPathComponent("data/sessions/s1/mic.wav").path))
        XCTAssertTrue(logs.joined().contains("could not move"))
    }

    func testNoLockMeansNoMove() {
        chmod(parent.path, 0o500)  // the lock file cannot be created
        XCTAssertEqual(resolve().path, old.path)
        XCTAssertTrue(logs.joined().contains("cannot take"))
    }

    func testARenameThatLostTheRaceReturnsTheNewFolder() throws {
        let use = DataFolderMove.resolve(parent: parent, log: { self.logs.append($0) }, rename: { from, to in
            _ = Darwin.rename(from, to)  // another launch moved it first
            return Darwin.rename(from, to)
        })
        XCTAssertEqual(use.path, new.path)
        _ = try SingleInstanceGuard.lockURL(root: use)
        XCTAssertFalse(FileManager.default.fileExists(atPath: old.path))
    }

    private func writeRunFile(pid: Int32) throws {
        try FileManager.default.createDirectory(at: old.appendingPathComponent("data/run"), withIntermediateDirectories: true)
        try Data("{\"pid\": \(pid), \"port\": 8799}".utf8).write(to: old.appendingPathComponent("data/run/copilot.json"))
    }

    func testALivePidBlocksTheMove() throws {
        try writeRunFile(pid: getpid())
        XCTAssertEqual(resolve().path, old.path)
        XCTAssertFalse(FileManager.default.fileExists(atPath: new.path))
    }

    func testAMalformedRunFileBlocksTheMove() throws {
        try FileManager.default.createDirectory(at: old.appendingPathComponent("data/run"), withIntermediateDirectories: true)
        try Data("{\"port\": 8799".utf8).write(to: old.appendingPathComponent("data/run/notetaker.json"))
        XCTAssertEqual(resolve().path, old.path)
        XCTAssertFalse(FileManager.default.fileExists(atPath: new.path))
    }

    func testAHeldInUsePinBlocksTheMove() throws {
        try FileManager.default.createDirectory(at: old.appendingPathComponent("run"), withIntermediateDirectories: true)
        let fd = open(old.appendingPathComponent("run/in-use.lock").path, O_RDWR | O_CREAT, 0o600)
        defer { close(fd) }
        XCTAssertEqual(flock(fd, LOCK_SH), 0)
        XCTAssertEqual(resolve().path, old.path)
        XCTAssertFalse(FileManager.default.fileExists(atPath: new.path))
    }

    private func holdShellLock(in folder: URL) throws -> Int32 {
        try FileManager.default.createDirectory(at: folder.appendingPathComponent("run"), withIntermediateDirectories: true)
        let fd = open(folder.appendingPathComponent("run/shell.lock").path, O_RDWR | O_CREAT, 0o600)
        XCTAssertEqual(flock(fd, LOCK_EX), 0)
        return fd
    }

    private func asides() throws -> [String] {
        try FileManager.default.contentsOfDirectory(atPath: parent.path).filter { $0.hasPrefix("OnCue.unused-") }
    }

    func testAShellOnAnEmptyNewFolderKeepsItFromBeingSetAside() throws {
        let fd = try holdShellLock(in: new)
        defer { close(fd) }
        XCTAssertEqual(resolve().path, new.path)
        XCTAssertTrue(FileManager.default.fileExists(atPath: old.appendingPathComponent("data/sessions/s1/mic.wav").path))
        XCTAssertEqual(try asides(), [])
    }

    func testASpareNewFolderNextToAnOldOneInUseUsesTheOldOne() throws {
        try FileManager.default.createDirectory(at: new, withIntermediateDirectories: true)
        let fd = try holdShellLock(in: old)
        defer { close(fd) }
        XCTAssertEqual(resolve().path, old.path)
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: new.path), [])
        XCTAssertEqual(try asides(), [])
    }

    func testANewFolderWithOnlyADSStoreCountsAsEmpty() throws {
        try FileManager.default.createDirectory(at: new.appendingPathComponent("data/sessions"), withIntermediateDirectories: true)
        try Data([0]).write(to: new.appendingPathComponent("data/sessions/.DS_Store"))
        XCTAssertEqual(resolve().path, new.path)
        XCTAssertFalse(FileManager.default.fileExists(atPath: old.path))
        XCTAssertEqual(try asides().count, 1)
    }

    func testADeadPidDoesNotBlockTheMove() throws {
        try writeRunFile(pid: 99_999_999)
        XCTAssertEqual(resolve().path, new.path)
    }

    func testTheMoveWaitsForTheLockAndReleasesIt() throws {
        let lockPath = parent.appendingPathComponent(".oncue-move.lock").path
        let fd = open(lockPath, O_RDWR | O_CREAT, 0o600)
        XCTAssertEqual(flock(fd, LOCK_EX), 0)
        let done = expectation(description: "resolved")
        var use: URL?
        DispatchQueue.global().async {
            use = DataFolderMove.resolve(parent: self.parent, log: { _ in })
            done.fulfill()
        }
        Thread.sleep(forTimeInterval: 0.3)
        XCTAssertTrue(FileManager.default.fileExists(atPath: old.path))  // still waiting
        close(fd)
        wait(for: [done], timeout: 5)
        XCTAssertEqual(use?.path, new.path)
        let again = open(lockPath, O_RDWR)
        defer { close(again) }
        XCTAssertEqual(flock(again, LOCK_EX | LOCK_NB), 0)  // released after the move
        var info = stat()
        XCTAssertEqual(stat(lockPath, &info), 0)
        XCTAssertEqual(info.st_mode & 0o777, 0o600)
    }

    func testPermissionsSurviveTheMove() throws {
        let wav = old.appendingPathComponent("data/sessions/s1/mic.wav")
        chmod(wav.path, 0o600)
        chmod(old.appendingPathComponent("data/sessions").path, 0o700)
        XCTAssertEqual(resolve().path, new.path)
        var info = stat()
        XCTAssertEqual(stat(new.appendingPathComponent("data/sessions/s1/mic.wav").path, &info), 0)
        XCTAssertEqual(info.st_mode & 0o777, 0o600)
        XCTAssertEqual(stat(new.appendingPathComponent("data/sessions").path, &info), 0)
        XCTAssertEqual(info.st_mode & 0o777, 0o700)
    }
}
