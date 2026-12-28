import XCTest
@testable import OnCueBarCore

final class ShellDownloadPolicyTests: XCTestCase {
    private let local = URL(string: "http://127.0.0.1:8760/api/sessions/1/transcript.txt")!

    func testAttachmentFromLocalOriginIsDownload() {
        XCTAssertTrue(shellResponseIsDownload(url: local, port: 8760,
            contentDisposition: "attachment; filename=\"a.txt\"", canShowMIMEType: true))
        XCTAssertTrue(shellResponseIsDownload(url: local, port: 8760,
            contentDisposition: "Attachment", canShowMIMEType: true))
    }

    func testOtherOriginOrPortIsNotDownload() {
        let otherPort = URL(string: "http://127.0.0.1:9999/x.txt")!
        let otherHost = URL(string: "http://example.com:8760/x.txt")!
        let https = URL(string: "https://127.0.0.1:8760/x.txt")!
        for url in [otherPort, otherHost, https] {
            XCTAssertFalse(shellResponseIsDownload(url: url, port: 8760,
                contentDisposition: "attachment", canShowMIMEType: false))
        }
    }

    func testNonDisplayableMimeFromLocalOriginIsDownload() {
        XCTAssertTrue(shellResponseIsDownload(url: local, port: 8760,
            contentDisposition: nil, canShowMIMEType: false))
    }

    func testHtmlWithoutHeaderIsNotDownload() {
        XCTAssertFalse(shellResponseIsDownload(url: local, port: 8760,
            contentDisposition: nil, canShowMIMEType: true))
        XCTAssertFalse(shellResponseIsDownload(url: local, port: 8760,
            contentDisposition: "inline", canShowMIMEType: true))
    }

    func testFilenameSanitising() {
        XCTAssertEqual(safeSuggestedFilename("report.txt"), "report.txt")
        XCTAssertEqual(safeSuggestedFilename("a/b\\c.md"), "a_b_c.md")
        XCTAssertEqual(safeSuggestedFilename("../../etc/passwd"), "etc_passwd")
        XCTAssertEqual(safeSuggestedFilename("sum\u{0}ma\nry.md"), "summary.md")
        XCTAssertEqual(safeSuggestedFilename(".."), "download")
        XCTAssertEqual(safeSuggestedFilename(""), "download")
        XCTAssertEqual(safeSuggestedFilename("  \u{7} "), "download")
    }

    func testActionDownloadFromLocalHttpIsAllowed() {
        XCTAssertTrue(shellActionIsAllowedDownload(url: local, port: 8760, sourceFrameURL: nil))
    }

    func testActionDownloadFromOtherHttpIsRefused() {
        for text in ["http://127.0.0.1:9999/x", "http://example.com:8760/x", "https://127.0.0.1:8760/x",
                     "http://127.0.0.1/x", "ftp://127.0.0.1:8760/x"] {
            XCTAssertFalse(shellActionIsAllowedDownload(
                url: URL(string: text)!, port: 8760, sourceFrameURL: local), text)
        }
        XCTAssertFalse(shellActionIsAllowedDownload(url: nil, port: 8760, sourceFrameURL: local))
    }

    func testActionDownloadFromLocalBlobIsAllowed() {
        let blob = URL(string: "blob:http://127.0.0.1:8760/3f2c1a7e-0000-4000-8000-000000000000")!
        XCTAssertTrue(shellActionIsAllowedDownload(url: blob, port: 8760, sourceFrameURL: nil))
    }

    func testActionDownloadFromForeignBlobIsRefused() {
        for text in ["blob:http://127.0.0.1:9999/abc", "blob:http://example.com:8760/abc",
                     "blob:https://127.0.0.1:8760/abc", "blob:null/abc", "blob:"] {
            XCTAssertFalse(shellActionIsAllowedDownload(
                url: URL(string: text)!, port: 8760, sourceFrameURL: local), text)
        }
    }

    func testActionDownloadFromDataNeedsLocalSourceFrame() {
        let data = URL(string: "data:text/plain;base64,aGk=")!
        XCTAssertTrue(shellActionIsAllowedDownload(url: data, port: 8760, sourceFrameURL: local))
        XCTAssertFalse(shellActionIsAllowedDownload(
            url: data, port: 8760, sourceFrameURL: URL(string: "https://example.com/")!))
        XCTAssertFalse(shellActionIsAllowedDownload(
            url: data, port: 8760, sourceFrameURL: URL(string: "http://127.0.0.1:9999/")!))
        XCTAssertFalse(shellActionIsAllowedDownload(url: data, port: 8760, sourceFrameURL: nil))
    }
}
