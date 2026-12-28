/// The executable starts the shell unless the caller asks for the bar: `--bar-only` or `ONCUE_BAR_ONLY=1`
/// (app-schil.md 2.1, ADR-011 point 4). An extra `--shell` is ignored.
public func wantsShellMode(arguments: [String], environment: [String: String]) -> Bool {
    !(arguments.contains("--bar-only") || environment["ONCUE_BAR_ONLY"] == "1")
}

/// ServiceManagement marks login launches with an Apple event; `--login` remains supported.
/// The engine and the bar come up at login, but no window opens.
/// A manual launch (Finder, Dock, `open`) opens the library (app-schil.md 2.1, 2.9).
public func opensLibraryAtLaunch(arguments: [String], isLoginItemLaunch: Bool = false) -> Bool {
    !isLoginItemLaunch && !arguments.contains("--login")
}
