import SwiftUI

/// The contested real estate: one value, never a dashboard.
struct MenuBarLabel: View {
    @ObservedObject var poller: Poller
    @ObservedObject var settings: AppSettings

    var body: some View {
        HStack(spacing: 4) {
            Image(nsImage: glyph)
            Text(title)
                // Mandatory: without monospaced digits the item changes width on
                // every update and shoves neighbouring menu bar items around.
                .font(.system(size: 13).monospacedDigit())
        }
    }

    /// The mascot. Idle is the menu bar's own text colour; a colour means
    /// something is happening: blue training, yellow alert, red unreachable.
    private var glyph: NSImage {
        if settings.showsAll { return allGlyph }
        switch poller.state {
        case .live:
            // The guard acting is worse than an alert: red, not yellow.
            if poller.snapshot?.guardTripped == true { return tinted(Palette.crit) }
            if poller.snapshot?.isAlerting == true { return tinted(Palette.warn) }
            return poller.snapshot?.busy == true ? tinted(Palette.gpu) : WatcherGlyph.image(color: nil)
        case .stale, .connecting:
            return WatcherGlyph.image(color: nil, opacity: 0.5)
        case .samplerStalled:
            return tinted(Palette.warn)
        case .unreachable, .unauthorized:
            return tinted(Palette.crit)
        }
    }

    /// Several servers: the worst thing any of them shows.
    private var allGlyph: NSImage {
        let live = poller.fleet.compactMap(\.snapshot)
        if poller.fleet.isEmpty { return WatcherGlyph.image(color: nil, opacity: 0.5) }
        if live.isEmpty { return tinted(Palette.crit) }
        if live.contains(where: \.guardTripped) { return tinted(Palette.crit) }
        if live.contains(where: \.isAlerting) || live.count < poller.fleet.count { return tinted(Palette.warn) }
        return live.contains(where: \.busy) ? tinted(Palette.gpu) : WatcherGlyph.image(color: nil)
    }

    private func tinted(_ color: Color) -> NSImage {
        WatcherGlyph.image(color: NSColor(color))
    }

    private var title: String {
        if settings.showsAll { return allTitle }
        guard poller.state.showsLastValue, let snapshot = poller.snapshot else {
            return poller.state == .connecting ? "…" : Format.dash
        }
        let symbol = snapshot.meta.symbol
        switch settings.format {
        case .watts: return Format.watts(snapshot.power.totalW)
        case .cost:  return Format.costPerHour(snapshot.power.costPerH, symbol: symbol)
        case .both:
            return "\(Format.watts(snapshot.power.totalW)) · "
                + String(format: "%@%.2f/h", symbol, snapshot.power.costPerH)
        }
    }
}

extension MenuBarLabel {
    /// The combined figures of the servers that answer; "—" while none does.
    var allTitle: String {
        let totals = FleetTotals(poller.fleet)
        guard let watts = totals.powerW else { return poller.fleet.isEmpty ? "…" : Format.dash }
        let cost = Format.costPerHour(totals.costPerH, symbol: totals.symbol ?? "")
        switch settings.format {
        case .watts: return Format.watts(watts)
        case .cost:  return cost
        case .both:  return totals.costPerH == nil ? Format.watts(watts) : "\(Format.watts(watts)) · \(cost)"
        }
    }
}
