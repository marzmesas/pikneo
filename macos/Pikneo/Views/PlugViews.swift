import SwiftUI

/// Progress and outcome of a plug action, shared by the banner and Settings.
struct PlugPhaseLine: View {
    @ObservedObject var plug: PlugController

    var body: some View {
        switch plug.phase {
        case .idle:
            EmptyView()
        case .checking:       progress("Reading the plug…")
        case .cutting:        progress("Cutting power…")
        case .restoring:      progress("Cutting power… restoring power…")
        case .waiting(let host): progress("Power restored. Waiting for \(host)…")
        case .back(let host):
            line("\(host) answers again.", symbol: "checkmark.circle.fill", color: Palette.power)
        case .refused(let text), .failed(let text):
            line(text, symbol: "xmark.circle.fill", color: Palette.crit)
        case .stuckOff(let text):
            line(text, symbol: "exclamationmark.triangle.fill", color: Palette.crit, bold: true)
        case .noAnswer:
            line("No answer after 5 min: check the firmware setting 'restore on AC power loss'.",
                 symbol: "exclamationmark.triangle.fill", color: Palette.warn)
        }
    }

    private func progress(_ text: String) -> some View {
        HStack(spacing: 6) {
            ProgressView().controlSize(.mini)
            Text(text).font(.system(size: 11)).foregroundStyle(Palette.ink2)
        }
    }

    private func line(_ text: String, symbol: String, color: Color, bold: Bool = false) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: symbol).font(.system(size: 10)).foregroundStyle(color)
            Text(text)
                .font(.system(size: 11, weight: bold ? .bold : .regular))
                .foregroundStyle(bold ? color : Palette.ink2)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 4)
            Button("Dismiss") { plug.dismiss() }
                .buttonStyle(TextButtonStyle())
        }
    }
}
