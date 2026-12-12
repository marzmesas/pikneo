import SwiftUI

/// What could be stopped on the server, GPU processes first. Opened from the
/// popover only when the server allows stopping; fetched on demand.
struct ProcessesView: View {
    @ObservedObject var control: ControlController
    let host: String
    let onBack: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Button { onBack() } label: {
                    HStack(spacing: 2) { Image(systemName: "chevron.left"); Text("Back") }.font(.mono(11))
                }
                .buttonStyle(TextButtonStyle())
                .keyboardShortcut(.escape, modifiers: [])
                Spacer()
                Text("Processes").font(.mono(13, .bold)).foregroundStyle(Palette.ink)
                Spacer()
                Button("Refresh") { Task { await control.refresh() } }
                    .buttonStyle(TextButtonStyle())
                    .disabled(control.listPhase == .loading)
            }
            Rectangle().fill(Palette.rule).frame(height: 1)

            switch control.listPhase {
            case .idle, .loading where control.processes.isEmpty:
                HStack(spacing: 6) {
                    ProgressView().controlSize(.mini)
                    Text("Reading the process list…").font(.system(size: 11)).foregroundStyle(Palette.ink2)
                }
            case .failed(let why):
                Text(why).font(.system(size: 11)).foregroundStyle(Palette.crit)
            default:
                if control.processes.isEmpty {
                    Text("Nothing to show.").font(.system(size: 11)).foregroundStyle(Palette.ink2)
                }
                ForEach(control.processes) { row($0) }
            }
            if let notice = control.notice { noticeLine(notice) }
        }
        .task { await control.refresh() }
    }

    private func row(_ p: ProcessList.Entry) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            VStack(alignment: .leading, spacing: 1) {
                HStack(spacing: 5) {
                    Text(p.name).font(.mono(12, .bold)).foregroundStyle(Palette.ink).lineLimit(1)
                    if p.onGpu == true {
                        Text("GPU").font(.mono(9, .bold)).foregroundStyle(Palette.gpu)
                    }
                }
                Text(detail(p)).font(.mono(10)).foregroundStyle(Palette.ink3).lineLimit(1)
                if !p.stoppable, let why = p.whyNot {
                    Text(why).font(.system(size: 10)).foregroundStyle(Palette.ink3)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 6)
            if control.forceable.contains(p.pid) {
                Button("Force kill") { Task { await control.stop(p, host: host, force: true) } }
                    .buttonStyle(TextButtonStyle())
                    .foregroundStyle(Palette.crit)
                    .disabled(control.busy.contains(p.pid))
            }
            if p.stoppable {
                Button("Stop") { Task { await control.stop(p, host: host) } }
                    .buttonStyle(TextButtonStyle())
                    .disabled(control.busy.contains(p.pid))
            }
        }
        .padding(8)
        .background(Palette.panel, in: RoundedRectangle(cornerRadius: 6))
        .overlay(RoundedRectangle(cornerRadius: 6).stroke(Palette.rule, lineWidth: 1))
        .opacity(p.stoppable ? 1 : 0.75)
        .help(p.cmd ?? p.name)
    }

    private func detail(_ p: ProcessList.Entry) -> String {
        var parts = ["pid \(p.pid)"]
        if let user = p.user { parts.append(user) }
        if let mem = p.gpuMemMib { parts.append("VRAM " + Format.mib(mem)) }
        if let cpu = p.cpuPct { parts.append("CPU \(Int(cpu.rounded())) %") }
        return parts.joined(separator: " · ")
    }

    private func noticeLine(_ notice: ControlController.Notice) -> some View {
        let (text, color, symbol): (String, Color, String) = {
            switch notice {
            case .waiting(let t): return (t, Palette.warn, "clock.fill")
            case .done(let t):    return (t, Palette.power, "checkmark.circle.fill")
            case .failed(let t):  return (t, Palette.crit, "xmark.circle.fill")
            }
        }()
        return HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: symbol).font(.system(size: 10)).foregroundStyle(color)
            Text(text).font(.system(size: 11)).foregroundStyle(Palette.ink2)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 4)
            Button("Dismiss") { control.dismissNotice() }.buttonStyle(TextButtonStyle())
        }
    }
}

/// Progress and outcome of a power off, in Settings.
struct PowerOffPhaseLine: View {
    @ObservedObject var control: ControlController

    var body: some View {
        switch control.powerOffPhase {
        case .idle: EmptyView()
        case .sending: progress("Asking the server to power off…")
        case .countdown(let host, let s): progress("Powering off \(host) in \(s) s…")
        case .sent(let host):
            line("\(host) is powering off. When it stops answering, the banner offers Wake or the smart plug's Power on.",
                 symbol: "checkmark.circle.fill", color: Palette.power)
        case .failed(let text):
            line(text, symbol: "xmark.circle.fill", color: Palette.crit)
        }
    }

    private func progress(_ text: String) -> some View {
        HStack(spacing: 6) {
            ProgressView().controlSize(.mini)
            Text(text).font(.system(size: 11)).foregroundStyle(Palette.ink2)
        }
    }

    private func line(_ text: String, symbol: String, color: Color) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: symbol).font(.system(size: 10)).foregroundStyle(color)
            Text(text).font(.system(size: 11)).foregroundStyle(Palette.ink2)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 4)
            Button("Dismiss") { control.dismissPowerOff() }.buttonStyle(TextButtonStyle())
        }
    }
}

enum PowerOffText {
    /// The warning for a `poweroff_ready` the system will refuse, else nil.
    static func warning(_ ready: String?) -> String? {
        switch ready {
        case "challenge", "no":
            return "The system will refuse: power off needs a password from where Pikneo runs (usually because no one is logged in on its desktop)."
        default:
            return nil
        }
    }

    static func oneWay(wake: Bool, plug: Bool) -> String {
        switch (wake, plug) {
        case (true, true):  return "Wake-on-LAN (same network only) or the smart plug can turn it back on."
        case (true, false): return "Only Wake-on-LAN (same network only) can turn it back on."
        case (false, true): return "Only the smart plug can turn it back on."
        default:            return "This is one-way: nothing Pikneo knows of can turn it back on. You would need to be at the machine."
        }
    }
}
