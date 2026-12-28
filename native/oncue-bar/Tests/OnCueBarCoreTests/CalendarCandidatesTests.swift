import XCTest
@testable import OnCueBarCore

final class CalendarCandidatesTests: XCTestCase {
    let now = Date(timeIntervalSince1970: 1_800_000_000)

    func event(_ offset: TimeInterval = 0, title: String = "Sync", location: String? = nil, notes: String? = nil,
               url: String? = nil) -> ShellCalendarEvent {
        ShellCalendarEvent(
            title: title, start: now.addingTimeInterval(offset), end: now.addingTimeInterval(offset + 1800),
            location: location, notes: notes, url: url.flatMap(URL.init(string:))
        )
    }

    func testEachHostInEachFieldGivesCanonicalService() {
        for host in CalendarCandidates.hosts {
            let link = "https://\(host)/j/123"
            for e in [event(location: link), event(notes: "Join: \(link) now"), event(url: link)] {
                XCTAssertEqual(CalendarCandidates.items(from: [e], now: now).map(\.service), [host])
            }
        }
    }

    func testSubdomainGivesCanonicalHost() {
        let e = event(notes: "https://us02web.zoom.us/j/99?pwd=x")
        XCTAssertEqual(CalendarCandidates.items(from: [e], now: now).map(\.service), ["zoom.us"])
    }

    func testLookAlikeHostsGiveNothing() {
        for link in ["https://zoom.us.example.com/j/1", "https://notzoom.us/j/1", "https://example.com/?u=zoom.us"] {
            XCTAssertTrue(CalendarCandidates.items(from: [event(location: link), event(url: link)], now: now).isEmpty, link)
        }
    }

    func testNoLinkGivesNothing() {
        XCTAssertTrue(CalendarCandidates.items(from: [event(location: "Room 4", notes: "bring slides")], now: now).isEmpty)
    }

    func testWindowEdges() {
        let link = "https://meet.google.com/abc"
        let inside = [event(-600, location: link), event(720, location: link)]
        XCTAssertEqual(CalendarCandidates.items(from: inside, now: now).count, 2)
        let outside = [event(-601, location: link), event(721, location: link)]
        XCTAssertTrue(CalendarCandidates.items(from: outside, now: now).isEmpty)
    }

    func testOutputHoldsNoNotesLocationOrUrl() throws {
        let e = event(location: "SECRET-LOC https://zoom.us/j/1", notes: "SECRET-NOTE", url: "https://meet.proton.me/SECRET-URL")
        let item = try XCTUnwrap(CalendarCandidates.items(from: [e], now: now).first)
        XCTAssertEqual(Set(item.json.keys), ["title", "start", "end", "service"])
        let text = String(data: try JSONSerialization.data(withJSONObject: item.json), encoding: .utf8)!
        XCTAssertFalse(text.contains("SECRET"))
    }

    func testCapsAtFiftyClosest() {
        let events = (0..<60).map { event(TimeInterval($0 % 10) * 60 - 300 + TimeInterval($0), title: "e\($0)", location: "https://zoom.us/j/1") }
        let items = CalendarCandidates.items(from: events, now: now)
        XCTAssertEqual(items.count, 50)
        let dropped = Set(events.map(\.title)).subtracting(items.map(\.title))
        let worst = items.map { abs(ISO8601DateFormatter().date(from: $0.start)!.timeIntervalSince(now)) }.max()!
        for title in dropped {
            let e = events.first { $0.title == title }!
            XCTAssertGreaterThanOrEqual(abs(e.start.timeIntervalSince(now)), worst - 1)
        }
    }

    func testLongTitleIsCut() {
        let e = event(title: String(repeating: "a", count: 500), location: "https://zoom.us/j/1")
        XCTAssertEqual(CalendarCandidates.items(from: [e], now: now).first?.title.count, 300)
    }

    func testMultiScalarTitleIsCutByCodePoints() throws {
        let flags = String(repeating: "\u{1F1F3}\u{1F1F1}", count: 200)
        XCTAssertEqual(flags.count, 200)
        XCTAssertEqual(flags.unicodeScalars.count, 400)
        let title = try XCTUnwrap(CalendarCandidates.items(from: [event(title: flags, location: "https://zoom.us/j/1")], now: now).first?.title)
        XCTAssertLessThanOrEqual(title.unicodeScalars.count, 300)
    }

    func testPollActionForEveryCombination() {
        let states: [CalendarAuthorization] = [.fullAccess, .notDetermined, .other]
        for enabled in [nil, false] as [Bool?] {
            for state in states { XCTAssertEqual(CalendarAccess.action(enabled: enabled, authorization: state), .nothing) }
        }
        XCTAssertEqual(CalendarAccess.action(enabled: true, authorization: .fullAccess), .read)
        XCTAssertEqual(CalendarAccess.action(enabled: true, authorization: .notDetermined), .ask)
        XCTAssertEqual(CalendarAccess.action(enabled: true, authorization: .other), .nothing)
    }

    func testDatesCarryOffset() throws {
        let item = try XCTUnwrap(CalendarCandidates.items(from: [event(location: "https://zoom.us/j/1")], now: now).first)
        let pattern = #"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:\d{2})$"#
        XCTAssertNotNil(item.start.range(of: pattern, options: .regularExpression))
        XCTAssertNotNil(item.end.range(of: pattern, options: .regularExpression))
    }
}
