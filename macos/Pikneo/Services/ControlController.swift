import AppKit
import Foundation

/// Emergency controls: list what could be stopped, stop it, power the machine
/// off. Nothing is sent unless the owner confirmed it here. All state is on the
/// main actor; the server's own `error` text is what the owner sees.
@MainActor
final class ControlController: ObservableObject {
    enum ListPhase: Equatable {
        case idle, loading, loaded
        case failed(String)
    }

    /// One line under the list: what happened to the last Stop.
    enum Notice: Equatable {
        case waiting(String)
        case done(String)
        case failed(String)
    }

    enum PowerOffPhase: Equatable {
        case idle
        case sending
        case countdown(host: String, seconds: Int)
        case sent(host: String)
        case failed(String)

        var isBusy: Bool {
            switch self {
            case .sending, .countdown: return true
            default: return false
            }
        }
    }

    @Published private(set) var listPhase: ListPhase = .idle
    @Published private(set) var processes: [ProcessList.Entry] = []
    @Published private(set) var notice: Notice?
    /// Rows with a Stop in flight, and the ones that ignored TERM (Force kill is offered).
    @Published private(set) var busy: Set<Int> = []
    @Published private(set) var forceable: Set<Int> = []
    @Published var powerOffPhase: PowerOffPhase = .idle

    private let settings: AppSettings
    private let session: URLSession
    private let sleep: (TimeInterval) async -> Void
    private let nudge: @MainActor () -> Void
    private let confirm: @MainActor (PlugConfirmation) -> Bool
    private let confirmPowerOff: @MainActor (String) -> Bool
    /// The server kills a process that ignored TERM after 10 s; look again after.
    let followUpDelay: TimeInterval

    init(settings: AppSettings,
         session: URLSession = URLSession(configuration: .ephemeral),
         followUpDelay: TimeInterval = 11,
         sleep: @escaping (TimeInterval) async -> Void = { try? await Task.sleep(nanoseconds: UInt64($0 * 1e9)) },
         nudge: @escaping @MainActor () -> Void = {},
         confirm: @escaping @MainActor (PlugConfirmation) -> Bool = { PlugController.runAlert($0) },
         confirmPowerOff: @escaping @MainActor (String) -> Bool = { ControlController.runPowerOffAlert(host: $0) }) {
        self.settings = settings
        self.session = session
        self.followUpDelay = followUpDelay
        self.sleep = sleep
        self.nudge = nudge
        self.confirm = confirm
        self.confirmPowerOff = confirmPowerOff
    }

    /// Another server was selected: what was listed belongs to the old one.
    func reset() {
        listPhase = .idle
        processes = []
        notice = nil
        busy = []
        forceable = []
        if !powerOffPhase.isBusy { powerOffPhase = .idle }
    }

    private func client() throws -> PikneoClient {
        guard let url = settings.serverURL else { throw ClientError.transport("No server URL set") }
        return PikneoClient(baseURL: url, token: settings.token, session: session)
    }

    private func describe(_ error: Error) -> String {
        (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
    }

    // MARK: - Processes

    func refresh() async {
        listPhase = .loading
        do {
            let list = try await client().fetchProcesses()
            processes = list.processes
            forceable.formIntersection(list.processes.map(\.pid))
            listPhase = .loaded
        } catch {
            listPhase = .failed(describe(error))
        }
    }

    /// Ask first; then send. `force` (SIGKILL at once) is the second step, offered
    /// only after a TERM that did not finish.
    func stop(_ process: ProcessList.Entry, host: String, force: Bool = false) async {
        guard !busy.contains(process.pid) else { return }
        let who = "\(process.name) (pid \(process.pid))"
        let ok = confirm(force
            ? .init(title: "Force kill \(who) on \(host)?",
                    message: "It is killed at once and gets no chance to save anything.",
                    button: "Force kill")
            : .init(title: "Stop \(who) on \(host)?",
                    message: "It is asked to exit (TERM) and killed after 10 s if it does not. Unsaved work in it is lost.",
                    button: "Stop"))
        guard ok else { return }

        busy.insert(process.pid)
        notice = nil
        defer { busy.remove(process.pid) }
        do {
            let result = try await client().stopProcess(pid: process.pid, start: process.start, force: force)
            let demo = result.demo == true ? " (demo: nothing was signalled)" : ""
            if result.gone == true {
                forceable.remove(process.pid)
                notice = .done("Stopped \(who)\(demo)")
                await refresh()
            } else {
                forceable.insert(process.pid)
                notice = .waiting("Asked \(who) to stop; killed in 10 s if it does not exit\(demo)")
                Task { [followUpDelay] in
                    await sleep(followUpDelay)
                    await refresh()
                }
            }
        } catch {
            notice = .failed(describe(error))
        }
    }

    func dismissNotice() { notice = nil }

    // MARK: - Power off

    /// The machine's name must be typed to confirm; the name sent is the server's own.
    func powerOff(host: String) async {
        guard !powerOffPhase.isBusy, confirmPowerOff(host) else { return }
        powerOffPhase = .sending
        do {
            let result = try await client().powerOff(confirm: host)
            guard result.poweringOff != false else {
                powerOffPhase = .failed("The server did not start powering off")
                return
            }
            var left = Int((result.inS ?? 0).rounded(.up))
            while left > 0 {
                powerOffPhase = .countdown(host: host, seconds: left)
                await sleep(1)
                left -= 1
            }
            powerOffPhase = .sent(host: host)
            nudge()
        } catch {
            powerOffPhase = .failed(describe(error))
        }
    }

    func dismissPowerOff() { if !powerOffPhase.isBusy { powerOffPhase = .idle } }

    // MARK: - Alert

    /// Typing the name is the confirmation; the destructive button stays disabled
    /// until it matches exactly.
    nonisolated static func nameMatches(_ typed: String, host: String) -> Bool {
        typed.trimmingCharacters(in: .whitespacesAndNewlines) == host
    }

    static func runPowerOffAlert(host: String) -> Bool {
        let alert = NSAlert()
        alert.alertStyle = .critical
        alert.messageText = "Power off \(host)?"
        alert.informativeText = "Type the machine's name to confirm. Anything running on it stops, and it stays off until Wake-on-LAN or the smart plug turns it on."
        alert.addButton(withTitle: "Cancel")   // first button = default
        alert.addButton(withTitle: "Power off")
        alert.buttons[1].hasDestructiveAction = true
        alert.buttons[1].isEnabled = false

        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24))
        field.placeholderString = host
        let watcher = NameWatcher(host: host, button: alert.buttons[1])
        field.delegate = watcher
        alert.accessoryView = field
        alert.window.initialFirstResponder = field
        let answer = alert.runModal()
        withExtendedLifetime(watcher) {}
        return answer == .alertSecondButtonReturn && nameMatches(field.stringValue, host: host)
    }

    private final class NameWatcher: NSObject, NSTextFieldDelegate {
        let host: String
        let button: NSButton
        init(host: String, button: NSButton) { self.host = host; self.button = button }
        func controlTextDidChange(_ note: Notification) {
            guard let field = note.object as? NSTextField else { return }
            button.isEnabled = ControlController.nameMatches(field.stringValue, host: host)
        }
    }
}
