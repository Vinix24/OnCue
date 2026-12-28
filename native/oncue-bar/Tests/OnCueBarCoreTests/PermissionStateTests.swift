import AVFoundation
import XCTest
@testable import OnCueBarCore
final class PermissionStateTests: XCTestCase {
    func testAuthorizationRequiresAttributionAndPositiveEvidence() {
        for (raw, expected): (AVAuthorizationStatus?, PermissionState) in [
            (.notDetermined, .notDetermined), (.denied, .denied), (.restricted, .restricted),
            (.authorized, .granted), (nil, .unknown), (AVAuthorizationStatus(rawValue: 99), .unknown)
        ] { XCTAssertEqual(PermissionState(raw, attributionPassed: true), expected) }
        XCTAssertEqual(PermissionState(.authorized, attributionPassed: false), .unknown)
    }
    func testStartAndChangeInvalidateThenRecheckExactlyOnce() {
        var permission = MicrophonePermission(), reads = 0
        var status: AVAuthorizationStatus? = .authorized
        var published: [PermissionState] = []
        func refresh() -> PermissionState {
            permission.refresh(read: { reads += 1; return status }, publish: { published.append($0) })
        }
        XCTAssertEqual(refresh(), .granted); XCTAssertEqual(reads, 2)
        XCTAssertEqual(published, [.unknown, .granted])
        published = []; XCTAssertEqual(refresh(), .granted); XCTAssertEqual(reads, 3)
        XCTAssertEqual(published, [.granted])
        status = .denied; published = []; XCTAssertEqual(refresh(), .denied)
        XCTAssertEqual(reads, 5); XCTAssertEqual(published, [.unknown, .denied])
        status = nil; XCTAssertEqual(refresh(), .unknown)
        status = .authorized; published = []; XCTAssertEqual(refresh(), .granted)
        XCTAssertEqual(published, [.unknown, .granted])
        permission = MicrophonePermission(); status = .authorized; published = []
        XCTAssertEqual(refresh(), .granted); XCTAssertEqual(published, [.unknown, .granted])
    }
}
