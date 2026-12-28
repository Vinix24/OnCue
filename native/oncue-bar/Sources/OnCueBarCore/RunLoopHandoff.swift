import Foundation

/// Runs `work` from the main run loop, outside any block of the main dispatch queue.
///
/// `NSApp.terminate` with a `.terminateLater` answer waits inside the call for a reply that arrives on
/// the main queue. That queue is serial: called from one of its own blocks, the reply never runs.
public func runFromMainRunLoop(_ work: @escaping () -> Void) {
    RunLoop.main.perform(work)
    // `perform` does not wake a sleeping run loop by itself.
    CFRunLoopWakeUp(CFRunLoopGetMain())
}
