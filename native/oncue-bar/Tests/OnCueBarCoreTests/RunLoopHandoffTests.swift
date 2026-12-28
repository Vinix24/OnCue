import Foundation
import OnCueBarCore
import XCTest

final class RunLoopHandoffTests: XCTestCase {
    /// The shape of the quit path: a main-queue block hands over work that, like `NSApp.terminate`
    /// after `.terminateLater`, runs the run loop until a reply arrives on the main queue.
    func testAReplyOnTheMainQueueRunsWhileTheHandedOverWorkWaits() {
        let done = expectation(description: "handed over work ran")
        var replied = false
        DispatchQueue.main.async {
            runFromMainRunLoop {
                DispatchQueue.main.async { replied = true }
                let deadline = Date().addingTimeInterval(2)
                while !replied && Date() < deadline {
                    RunLoop.current.run(mode: .default, before: Date().addingTimeInterval(0.05))
                }
                XCTAssertTrue(replied, "the main queue was still busy")
                done.fulfill()
            }
        }
        wait(for: [done], timeout: 5)
    }
}
