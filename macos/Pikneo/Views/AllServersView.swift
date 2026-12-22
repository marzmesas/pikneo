import SwiftUI

/// "All servers": the figures summed over the servers that answer, then one
/// compact row per server. A row selects that server.
struct AllServersView: View {
    let entries: [FleetEntry]
    let onSelect: (UUID) -> Void

    var body: some View {
        let totals = FleetTotals(entries)
        VStack(alignment: .leading, spacing: 8) {
            summary(totals)
            VStack(spacing: 0) {
                ForEach(entries) { entry in
                    row(entry)
                    if entry.id != entries.last?.id { Rectangle().fill(Palette.rule).frame(height: 1) }
                }
            }
            .background(Palette.panel, in: RoundedRectangle(cornerRadius: 6))
            .overlay(RoundedRectangle(cornerRadius: 6).stroke(Palette.rule, lineWidth: 1))
        }
    }

    private func summary(_ t: FleetTotals) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 2) {
                Text(t.powerW.map(Format.wattsValue) ?? Format.dash)
                    .font(.system(size: 38, weight: .heavy, design: .monospaced).monospacedDigit())
                    .tracking(-1)
                    .foregroundStyle(Palette.ink)
                    .lineLimit(1)
                Text("W").font(.mono(13, .bold)).foregroundStyle(Palette.power)
                if t.costPerH != nil {
                    Text(Format.costPerHour(t.costPerH, symbol: t.symbol ?? ""))
                        .font(.mono(12, .semibold)).foregroundStyle(Palette.money)
                        .padding(.leading, 8)
                }
                Spacer(minLength: 4)
                Text(t.reachableText)
                    .font(.mono(10, .semibold))
                    .foregroundStyle(t.reachable < t.total ? Palette.warn : Palette.ink3)
            }
            Rectangle().fill(Palette.rule).frame(height: 1)
            HStack(spacing: 14) {
                figure("Today", t.mixedCurrencies ? "mixed currencies" : Format.cost(t.todayCost, symbol: t.symbol ?? ""), money: true)
                figure("This month", t.mixedCurrencies ? "mixed currencies" : Format.cost(t.monthCost, symbol: t.symbol ?? ""), money: true)
                figure("Month energy", Format.kwh(t.monthKwh), money: false)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Palette.panel, in: RoundedRectangle(cornerRadius: 6))
        .overlay(alignment: .top) { Rectangle().fill(Palette.power).frame(height: 3) }
        .clipShape(RoundedRectangle(cornerRadius: 6))
        .overlay(RoundedRectangle(cornerRadius: 6).stroke(Palette.rule, lineWidth: 1))
    }

    private func figure(_ label: String, _ value: String, money: Bool) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(label).monoLabel().lineLimit(1)
            Text(value)
                .font(.mono(12, .semibold))
                .foregroundStyle(money ? Palette.money : Palette.ink)
                .lineLimit(1)
        }
    }

    private func row(_ entry: FleetEntry) -> some View {
        let snapshot = entry.snapshot
        let state = snapshot.map { PopoverState(snapshot: $0, connection: .live) }
        return Button { onSelect(entry.id) } label: {
            HStack(spacing: 8) {
                Text(entry.name)
                    .font(.mono(12, .bold))
                    .foregroundStyle(Palette.ink)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer(minLength: 8)
                Text(state?.word.lowercased() ?? "unreachable")
                    .font(.mono(10, .semibold))
                    .foregroundStyle(state == nil ? Palette.crit : state == .alert ? Palette.warn : Palette.ink2)
                    .lineLimit(1)
                    .fixedSize()
                Text(snapshot.map { Format.watts($0.power.totalW) } ?? Format.dash)
                    .font(.mono(11, .semibold).monospacedDigit())
                    .foregroundStyle(Palette.ink)
                    .frame(width: 64, alignment: .trailing)
                Text(snapshot.flatMap { $0.meta.hasTariff ? Format.costPerHour($0.power.costPerH, symbol: $0.meta.symbol) : nil } ?? Format.dash)
                    .font(.mono(11).monospacedDigit())
                    .foregroundStyle(Palette.money)
                    .frame(width: 76, alignment: .trailing)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .opacity(snapshot == nil ? 0.7 : 1)
        .accessibilityLabel("\(entry.name), \(state?.word ?? "unreachable")")
        .accessibilityHint("Shows this server")
    }
}
