import SwiftUI

/// The words of the guard banner. Pure, so the wording and the countdown are testable.
enum GuardText {
    /// "0:26", "12:05": the clock of a countdown, never negative.
    static func clock(_ seconds: Double) -> String {
        let total = Int(max(0, seconds).rounded(.up))
        return String(format: "%d:%02d", total / 60, total % 60)
    }

    static func stateWords(_ state: String?) -> String {
        switch state {
        case nil, "ok":      return "Over the limit"
        case "warned":       return "Warned"
        case "stopped":      return "A process was stopped"
        case "powering_off": return "Powering off"
        case let other?:     return other.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }

    /// What the server does when the clock runs out, given where it is now.
    static func nextStep(state: String?, action: String?) -> String {
        switch state {
        case nil, "ok":  return "warn"
        case "warned":   return action == "poweroff" || action == "stop" ? "stop the busiest process" : "act"
        case "stopped":  return "power off"
        default:         return "act"
        }
    }

    /// "Next: power off in 0:26", or nil when the server is not counting.
    static func next(_ guardState: Snapshot.Guard, remaining: Double?) -> String? {
        guard let remaining, guardState.state != "powering_off" else { return nil }
        return "Next: \(nextStep(state: guardState.state, action: guardState.action)) in \(clock(remaining))"
    }
}

/// A red banner for as long as the guard is doing something. The countdown ticks
/// locally between polls, from the moment the snapshot arrived.
struct GuardBanner: View {
    let guardState: Snapshot.Guard
    /// When the snapshot carrying `guardState` arrived.
    let receivedAt: Date

    var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { context in
            let remaining = guardState.nextStepInS.map { $0 - context.date.timeIntervalSince(receivedAt) }
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Image(systemName: "exclamationmark.octagon.fill").font(.system(size: 13))
                VStack(alignment: .leading, spacing: 2) {
                    Text(headline)
                        .font(.system(size: 12, weight: .bold))
                        .fixedSize(horizontal: false, vertical: true)
                    HStack(spacing: 6) {
                        Text(GuardText.stateWords(guardState.state))
                        if let next = GuardText.next(guardState, remaining: remaining) {
                            Text("·")
                            Text(next).monospacedDigit()
                        }
                    }
                    .font(.system(size: 11, weight: .semibold))
                }
                Spacer(minLength: 0)
            }
            .foregroundStyle(Palette.onChip)
            .padding(8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Palette.crit, in: RoundedRectangle(cornerRadius: 6))
            .accessibilityElement(children: .combine)
        }
    }

    private var headline: String {
        guardState.reason.map { $0.prefix(1).uppercased() + $0.dropFirst() } ?? "The guard is acting"
    }
}
