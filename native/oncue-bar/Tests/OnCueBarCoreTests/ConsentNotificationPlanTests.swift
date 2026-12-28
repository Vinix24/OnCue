import XCTest
@testable import OnCueBarCore

final class ConsentNotificationPlanTests: XCTestCase {
    private let both = ["notes", "notes_plus_assist"]

    private func required(_ id: String, offered: Any = ["notes"]) -> [String: Any] {
        ["type": "consent_required", "prompt_id": id, "app": "zoom.us", "source": "mic", "offered_layers": offered]
    }
    private func state(_ pending: Any) -> [String: Any] { ["type": "state", "phase": "idle", "pending_consent": pending] }
    private func opened(_ id: String = "p1", offered: Any = ["notes"]) -> ConsentNotificationPlan {
        var plan = ConsentNotificationPlan(); _ = plan.apply(required(id, offered: offered)); return plan
    }

    func testOneNotificationPerPromptIdAndARepeatReplacesIt() {
        var plan = ConsentNotificationPlan()
        let prompt = ConsentPrompt(required("p1"))!
        XCTAssertEqual(plan.apply(required("p1")), [.post(prompt)])
        XCTAssertEqual(plan.apply(required("p1")), [.post(prompt)], "same identifier: macOS replaces, never stacks")
        XCTAssertEqual(plan.apply(state(["prompt_id": "p1", "app": "zoom.us", "offered_layers": ["notes"]])), [])
        XCTAssertEqual(plan.apply(required("p2")), [.remove("p1"), .post(ConsentPrompt(required("p2"))!)])
        let pending: [String: Any] = ["prompt_id": "p3", "app": "Teams", "offered_layers": both]
        XCTAssertEqual(plan.apply(state(pending)), [.remove("p2"), .post(ConsentPrompt(pending)!)])
        XCTAssertEqual(plan.apply(state(pending)), [])
    }

    func testRemovedOnResolvedExpiryNullAndDisconnect() {
        for outcome in ["accepted", "declined", "expired"] {
            var plan = opened()
            XCTAssertEqual(plan.apply(["type": "consent_resolved", "prompt_id": "p1", "outcome": outcome]), [.remove("p1")])
            XCTAssertNil(plan.shown)
        }
        var plan = opened()
        XCTAssertEqual(plan.apply(state(NSNull())), [.remove("p1")])
        XCTAssertEqual(plan.apply(state(NSNull())), [])
        plan = opened()
        XCTAssertEqual(plan.disconnected(), [.remove("p1")])
        plan = opened("p2")
        XCTAssertEqual(plan.apply(["type": "consent_resolved", "prompt_id": "p1", "outcome": "expired"]), [])
        XCTAssertEqual(plan.shown?.promptId, "p2")
    }

    func testNoPostForAResolvedPrompt() {
        var plan = opened()
        XCTAssertNotNil(plan.answer(promptId: "p1", actionIdentifier: "no"))
        XCTAssertEqual(plan.apply(required("p1")), [], "pressed: no repost while the answer is on its way")
        XCTAssertEqual(plan.apply(["type": "consent_resolved", "prompt_id": "p1", "outcome": "declined"]), [.remove("p1")])
        XCTAssertEqual(plan.apply(required("p1")), [])
        XCTAssertEqual(plan.apply(state(["prompt_id": "p1", "app": "zoom.us"])), [])
        _ = plan.apply(["type": "consent_resolved", "prompt_id": "p2", "outcome": "declined"])
        XCTAssertEqual(plan.apply(required("p2")), [])
    }

    func testAPressIsNotAnAnswerUntilTheServerResolvesIt() {
        let prompt = ConsentPrompt(required("p1"))!
        var plan = opened()
        _ = plan.answer(promptId: "p1", actionIdentifier: "notes")
        XCTAssertEqual(plan.shown, prompt, "a failed send leaves the prompt showable")
        XCTAssertEqual(plan.answerLost(promptId: "p1"), [.post(prompt)])
        XCTAssertNotNil(plan.answer(promptId: "p1", actionIdentifier: "notes"), "asked again, answerable again")
        XCTAssertEqual(plan.apply(["type": "consent_failed", "prompt_id": "p2", "reason": "no_pending_prompt"]), [])
        XCTAssertEqual(plan.apply(["type": "consent_failed", "prompt_id": "p1", "reason": "refused"]), [.post(prompt)])
        _ = plan.answer(promptId: "p1", actionIdentifier: "notes")
        XCTAssertEqual(plan.disconnected(), [.remove("p1")])
        XCTAssertEqual(plan.apply(state(["prompt_id": "p1", "app": "zoom.us"])), [.post(prompt)], "a reconnect asks again")
        _ = plan.answer(promptId: "p1", actionIdentifier: "no")
        XCTAssertEqual(plan.apply(state(NSNull())), [.remove("p1")], "a state without the prompt closes it")
        XCTAssertEqual(plan.apply(state(["prompt_id": "p1", "app": "zoom.us"])), [])
        XCTAssertEqual(plan.answerLost(promptId: "p1"), [])
    }

    func testInvalidMessagesChangeNothing() {
        var plan = opened()
        let invalid: [Any] = [NSNull(), "state", [:], ["type": "state"], state(["prompt_id": ""]), state("p2"),
                              ["type": "consent_required"], ["type": "consent_required", "prompt_id": 7],
                              ["type": "consent_resolved"], ["type": "level"]]
        for body in invalid { XCTAssertEqual(plan.apply(body), []) }
        XCTAssertEqual(plan.shown?.promptId, "p1")
    }

    func testNeverOffersOrSendsNotesPlusAssistEvenWhenOffered() {
        XCTAssertEqual(ConsentButton.allCases, [.notes, .no])
        XCTAssertNil(ConsentButton(rawValue: "notes_plus_assist"))
        let expected: [(String, [String: String])] = [
            ("notes", ["action": "consent", "prompt_id": "p1", "answer": "yes"]),
            ("no", ["action": "consent", "prompt_id": "p1", "answer": "no"]),
        ]
        for (button, message) in expected {
            var plan = opened(offered: both)
            XCTAssertNil(plan.answer(promptId: "p1", actionIdentifier: "notes_plus_assist"))
            XCTAssertEqual(plan.answer(promptId: "p1", actionIdentifier: button), message, "no layer: the server reads notes")
            XCTAssertNil(plan.answer(promptId: "p1", actionIdentifier: button), "a second press must not answer twice")
        }
    }

    func testStaleButtonPressForAnOldPromptIsIgnored() {
        var plan = opened()
        XCTAssertNil(plan.answer(promptId: "p1", actionIdentifier: "coach"), "unknown button")
        XCTAssertNil(plan.answer(promptId: "p1", actionIdentifier: "com.apple.UNNotificationDefaultActionIdentifier"))
        _ = plan.apply(required("p2"))
        XCTAssertNil(plan.answer(promptId: "p1", actionIdentifier: "notes"))
        XCTAssertEqual(plan.shown?.promptId, "p2")
        XCTAssertEqual(plan.answer(promptId: "p2", actionIdentifier: "no")?["prompt_id"], "p2")
    }
}
