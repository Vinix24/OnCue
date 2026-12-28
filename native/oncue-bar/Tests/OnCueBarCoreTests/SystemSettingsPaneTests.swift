import XCTest
@testable import OnCueBarCore

final class SystemSettingsPaneTests: XCTestCase {
    func testMicrophoneOpensMicrophonePrivacyPane() {
        XCTAssertEqual(
            SystemSettingsPane.url(for: "microphone")?.absoluteString,
            "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"
        )
    }

    func testSystemAudioOpensScreenAndSystemAudioRecordingPrivacyPane() {
        XCTAssertEqual(
            SystemSettingsPane.url(for: "system_audio")?.absoluteString,
            "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
        )
    }

    func testUnknownKeyIsRefused() {
        XCTAssertNil(SystemSettingsPane.url(for: "camera"))
    }

    func testMissingKeyIsRefused() {
        XCTAssertNil(SystemSettingsPane.url(for: nil))
    }

    func testMalformedKeysAndArbitraryURLsAreRefused() {
        for name in [
            "", "Microphone", "System_Audio", " microphone", "system_audio ", "system-audio",
            "https://example.com", "x-apple.systempreferences:com.apple.preference.security?Privacy_Camera"
        ] {
            XCTAssertNil(SystemSettingsPane.url(for: name), "Unexpected settings URL for \(name)")
        }
    }
}
