import AppKit
import Foundation

struct PlugConfirmation: Equatable {
    let title: String
    let message: String
    let button: String
}

/// Drives the plug from the UI: the safety check, the off / wait / on cycle, and
/// the wait for the server afterwards. All state is on the main actor. Nothing is
/// ever sent to the plug unless the owner pressed a button here.
@MainActor
final class PlugController: ObservableObject {
    enum Phase: Equatable {
        case idle
        case checking
        case cutting
        case restoring
        case waiting(host: String)
        case back(host: String)
        /// Nothing was switched.
        case refused(String)
        case failed(String)
        /// Off worked, on did not: the worst outcome.
        case stuckOff(String)
        case noAnswer

        var isBusy: Bool {
            switch self {
            case .checking, .cutting, .restoring, .waiting: return true
            default: return false
            }
        }
    }

    struct Timing {
        var offSeconds = 10.0
        var onRetries = 3
        var retryDelay = 3.0
        var waitLimit = 300.0
        var pollEvery = 5.0
    }

    @Published var phase: Phase = .idle

    private let settings: AppSettings
    private let session: URLSession
    private let timing: Timing
    private let sleep: (TimeInterval) async -> Void
    private let serverAnswered: @MainActor (Date) -> Bool
    private let nudge: @MainActor () -> Void
    private let confirm: @MainActor (PlugConfirmation) -> Bool

    init(settings: AppSettings,
         session: URLSession = URLSession(configuration: .ephemeral),
         timing: Timing = Timing(),
         sleep: @escaping (TimeInterval) async -> Void = { try? await Task.sleep(nanoseconds: UInt64($0 * 1e9)) },
         serverAnswered: @escaping @MainActor (Date) -> Bool = { _ in false },
         nudge: @escaping @MainActor () -> Void = {},
         confirm: @escaping @MainActor (PlugConfirmation) -> Bool = { PlugController.runAlert($0) }) {
        self.settings = settings
        self.session = session
        self.timing = timing
        self.sleep = sleep
        self.serverAnswered = serverAnswered
        self.nudge = nudge
        self.confirm = confirm
    }

    var isConfigured: Bool { settings.plugIsConfigured }
    private var hostName: String { settings.serverURL?.host ?? "the server" }

    func dismiss() { if !phase.isBusy { phase = .idle } }

    // MARK: - Actions

    /// Power-cycle only a machine that looks off: it must not be drawing power.
    func powerOn() async {
        guard !phase.isBusy, let config = settings.plugConfig() else { return }
        phase = .checking
        let client = PlugClient(config: config, session: session)
        do {
            let watts = try await client.readWatts()
            if watts > settings.plugMaxDrawW {
                phase = .refused("The plug reports \(plugWattsText(watts)): the machine looks on. Use Force restart if it has frozen.")
                return
            }
        } catch {
            let ok = confirm(.init(
                title: "Can't read the plug's draw",
                message: "\(describe(error)). If \(hostName) is on, this cuts its power. Power-cycle the plug anyway?",
                button: "Power cycle"))
            guard ok else { phase = .idle; return }
        }
        await cycle(client)
    }

    /// Hard reset of a frozen machine: no draw check, but always confirmed.
    func forceRestart() async {
        guard !phase.isBusy, let config = settings.plugConfig() else { return }
        let ok = confirm(.init(
            title: "Force restart \(hostName)?",
            message: "This cuts the power to \(hostName). Anything unsaved on it is lost, and the disk is not shut down cleanly.",
            button: "Cut power"))
        guard ok else { return }
        await cycle(PlugClient(config: config, session: session))
    }

    // MARK: - The cycle

    private func cycle(_ client: PlugClient) async {
        phase = .cutting
        do {
            try await client.setOn(false)
        } catch {
            phase = .failed("The plug did not confirm \"off\" (\(describe(error))). Check its state before trying again.")
            return
        }
        await sleep(timing.offSeconds)

        phase = .restoring
        var last: Error?
        for attempt in 0...timing.onRetries {
            if attempt > 0 { await sleep(timing.retryDelay) }
            do { try await client.setOn(true); last = nil; break } catch { last = error }
        }
        if let last {
            phase = .stuckOff("THE PLUG IS STILL OFF. Switching it on failed \(timing.onRetries + 1) times (\(describe(last))). Switch it on from the plug's own app or button.")
            return
        }

        let restoredAt = Date()
        phase = .waiting(host: hostName)
        var waited = 0.0
        while waited < timing.waitLimit {
            nudge()
            await sleep(timing.pollEvery)
            waited += timing.pollEvery
            if serverAnswered(restoredAt) { phase = .back(host: hostName); return }
        }
        phase = .noAnswer
    }

    /// Error text for the user. PlugError and URLError descriptions carry no
    /// credentials; the secret is only ever in a header.
    private func describe(_ error: Error) -> String {
        (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
    }

    // MARK: - Alert

    static func runAlert(_ c: PlugConfirmation) -> Bool {
        let alert = NSAlert()
        alert.alertStyle = .critical
        alert.messageText = c.title
        alert.informativeText = c.message
        alert.addButton(withTitle: "Cancel")   // first button = default
        alert.addButton(withTitle: c.button)
        alert.buttons[1].hasDestructiveAction = true
        return alert.runModal() == .alertSecondButtonReturn
    }
}
