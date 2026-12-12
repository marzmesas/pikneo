import Foundation
import UserNotifications

/// Edge detector for the server's idle-draw alert. Pure, so it can be tested
/// without the notification centre.
struct AlertEdgeDetector {
    enum Transition: Equatable {
        case raised, cleared
    }

    /// Absent until the first snapshot, so an alert already active at launch
    /// counts as raised, once.
    private var last: Bool?

    mutating func observe(active: Bool) -> Transition? {
        defer { last = active }
        switch (last, active) {
        case (nil, true), (false, true): return .raised
        case (true, false):              return .cleared
        default:                         return nil
        }
    }
}

/// One notification per guard state change: the first sighting of a state in
/// warned / stopped / powering_off (even at launch), and again only when the
/// state changes. Back to ok re-arms it. Unknown states are tracked, not announced.
struct GuardEdgeDetector {
    private var last: String?

    mutating func observe(state: String?) -> String? {
        let now = state ?? "ok"
        defer { last = now }
        guard now != last, ["warned", "stopped", "powering_off"].contains(now) else { return nil }
        return now
    }
}

/// Thin wrapper over UNUserNotificationCenter. Authorization is requested the
/// first time something is about to be posted; if denied, nothing happens.
enum AlertNotifier {
    static func postGuard(state: String, snapshot: Snapshot) {
        guard canPost else { return }
        let content = UNMutableNotificationContent()
        content.title = "Pikneo: \(GuardText.stateWords(state).lowercased()) on \(snapshot.meta.host)"
        content.body = snapshot.guard?.reason.map { $0.prefix(1).uppercased() + $0.dropFirst() + "." } ?? "The guard is acting."
        content.sound = .default
        send(content)
    }

    /// current() crashes without a bundle, and tests must not pop banners.
    private static var canPost: Bool {
        Bundle.main.bundleIdentifier != nil && NSClassFromString("XCTestCase") == nil
    }

    private static func send(_ content: UNMutableNotificationContent) {
        let center = UNUserNotificationCenter.current()
        center.requestAuthorization(options: [.alert, .sound]) { granted, _ in
            guard granted else { return }
            center.add(UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil))
        }
    }

    static func post(_ transition: AlertEdgeDetector.Transition, snapshot: Snapshot) {
        guard canPost else { return }

        let content = UNMutableNotificationContent()
        let watts = Int(snapshot.power.totalW.rounded())
        switch transition {
        case .raised:
            content.title = "Pikneo: idle but drawing power"
            content.body = "\(snapshot.meta.host) is drawing \(watts) W at the wall."
        case .cleared:
            content.title = "Pikneo: back to normal"
            content.body = "\(snapshot.meta.host) is at \(watts) W."
        }
        content.sound = .default
        send(content)
    }
}
