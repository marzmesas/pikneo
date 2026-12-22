import Foundation

/// One server in the "All servers" view. `snapshot` is nil while the server does
/// not answer (or has not answered yet), which is what "unreachable" means here.
struct FleetEntry: Equatable, Identifiable {
    let id: UUID
    let name: String
    let snapshot: Snapshot?

    var isReachable: Bool { snapshot != nil }
}

/// Figures summed across the reachable servers. A figure is nil when it cannot be
/// stated: nothing answered, a reachable server has no tariff (its cost is
/// unknown, and a sum without it would be too small), or the currencies differ.
/// Unreachable servers are not summed; `reachable` of `total` says so.
struct FleetTotals: Equatable {
    var reachable = 0
    var total = 0
    var powerW: Double?
    var costPerH: Double?
    var todayCost: Double?
    var monthCost: Double?
    var monthKwh: Double?
    var symbol: String?
    var mixedCurrencies = false

    init(_ entries: [FleetEntry]) {
        total = entries.count
        let live = entries.compactMap(\.snapshot)
        reachable = live.count
        guard !live.isEmpty else { return }

        powerW = live.map(\.power.totalW).reduce(0, +)
        monthKwh = live.map(\.totals.month.kwh).reduce(0, +)

        // No price, no money: and the symbol of a server without one means nothing.
        guard live.allSatisfy(\.meta.hasTariff) else { return }
        let symbols = Set(live.map(\.meta.symbol))
        guard symbols.count == 1 else { mixedCurrencies = true; return }
        symbol = symbols.first
        costPerH = live.map(\.power.costPerH).reduce(0, +)
        todayCost = live.map(\.totals.today.cost).reduce(0, +)
        monthCost = live.map(\.totals.month.cost).reduce(0, +)
    }

    var reachableText: String { "\(reachable) of \(total) reachable" }
}
