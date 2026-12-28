import Foundation

public enum SystemSettingsPane {
    public static func url(for name: String?) -> URL? {
        switch name {
        case "microphone":
            return URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone")
        case "system_audio":
            return URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture")
        default:
            return nil
        }
    }
}
