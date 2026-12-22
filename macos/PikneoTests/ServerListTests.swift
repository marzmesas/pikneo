import XCTest
@testable import Pikneo

/// Several servers: migration of the single-server settings, the list, the
/// selection, and the combined figures.
final class ServerListTests: XCTestCase {
    private var suite: String!
    private var defaults: UserDefaults!
    private var store: FakeStore!

    override func setUp() {
        super.setUp()
        suite = "pikneo.servers.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suite)
        store = FakeStore()
    }
    override func tearDown() { defaults.removePersistentDomain(forName: suite); super.tearDown() }

    private func settings() -> AppSettings { AppSettings(defaults: defaults, store: store) }

    // MARK: migration

    func testSingleServerMigratesWithTokenAndPlug() {
        defaults.set("http://gpu-server:8787", forKey: "serverURL")
        defaults.set(true, forKey: "plug.enabled")
        defaults.set(PlugKind.tasmota.rawValue, forKey: "plug.kind")
        defaults.set("http://192.168.1.50", forKey: "plug.url")
        defaults.set("admin", forKey: "plug.username")
        defaults.set(35.0, forKey: "plug.maxDrawW")
        store.items["http://gpu-server:8787"] = "server-token"
        store.items["plug-password:http://192.168.1.50:80"] = "plug-secret"

        let s = settings()
        XCTAssertEqual(s.servers.count, 1)
        XCTAssertEqual(s.servers[0].urlString, "http://gpu-server:8787")
        XCTAssertEqual(s.token, "server-token")                      // no re-entering
        XCTAssertTrue(s.plugEnabled)
        XCTAssertEqual(s.plugKind, .tasmota)
        XCTAssertEqual(s.plugURLString, "http://192.168.1.50")
        XCTAssertEqual(s.plugUsername, "admin")
        XCTAssertEqual(s.plugMaxDrawW, 35)
        XCTAssertEqual(s.plugSecret, "plug-secret")
        XCTAssertFalse(s.isMulti)

        // Once migrated the list is the truth: the same entry, same id, next launch.
        let again = settings()
        XCTAssertEqual(again.servers, s.servers)
    }

    func testLegacyHostKeyedTokenStillAdopted() {
        defaults.set("http://gpu-server:8787", forKey: "serverURL")
        store.items["gpu-server"] = "old"
        XCTAssertEqual(settings().token, "old")
        XCTAssertEqual(store.items["http://gpu-server:8787"], "old")
    }

    func testNothingToMigrateGivesAnEmptyList() {
        let s = settings()
        XCTAssertTrue(s.servers.isEmpty)
        XCTAssertNil(s.serverURL)
    }

    // MARK: list

    func testAddEditAndRemoveServers() {
        defaults.set("http://gpu-server:8787", forKey: "serverURL")
        let s = settings()
        let first = s.servers[0]
        let nas = s.addServer(urlString: "http://nas:8787")
        s.update(nas) { $0.plugEnabled = true; $0.plugURLString = "http://192.168.1.60" }
        s.setToken("nas-token", for: s.server(nas)!)
        s.setPlugSecret("plug-pw", for: s.server(nas)!)
        let plugAccount = s.plugSecretAccount(for: URL(string: "http://192.168.1.60")!, kind: s.server(nas)!.plugKind)!
        XCTAssertEqual(store.items[plugAccount], "plug-pw")

        XCTAssertTrue(s.isMulti)
        XCTAssertEqual(s.token(for: first), nil)
        XCTAssertEqual(s.token(for: s.server(nas)!), "nas-token")
        XCTAssertFalse(s.server(first.id)!.plugEnabled)              // plug is per server
        XCTAssertTrue(s.server(nas)!.plugEnabled)
        XCTAssertEqual(settings().servers.map(\.urlString), ["http://gpu-server:8787", "http://nas:8787"])

        s.removeServer(nas)
        XCTAssertEqual(s.servers.map(\.id), [first.id])
        XCTAssertNil(store.items["http://nas:8787"])                 // its token goes too
        XCTAssertNil(store.items[plugAccount])                       // and its plug's password
        XCTAssertFalse(s.isMulti)
    }

    func testRemovingTheSelectedServerFallsBack() {
        let s = settings()
        let a = s.addServer(urlString: "http://gpu-server:8787")
        let b = s.addServer(urlString: "http://nas:8787")
        s.selection = .server(b)
        s.removeServer(b)
        XCTAssertEqual(s.activeServer?.id, a)
    }

    func testActiveServerFollowsSelectionAndAllUsesTheFirst() {
        let s = settings()
        let a = s.addServer(urlString: "http://gpu-server:8787")
        let b = s.addServer(urlString: "http://nas:8787")
        s.selection = .server(b)
        XCTAssertEqual(s.serverURL?.host, "nas")
        XCTAssertFalse(s.showsAll)
        s.selection = .all
        XCTAssertTrue(s.showsAll)
        XCTAssertEqual(s.activeServer?.id, a)
    }

    func testAllIsMeaninglessWithOneServer() {
        let s = settings()
        s.addServer(urlString: "http://gpu-server:8787")
        s.selection = .all
        XCTAssertFalse(s.showsAll)
    }

    func testSelectionPersistsAcrossLaunches() {
        let s = settings()
        s.addServer(urlString: "http://gpu-server:8787")
        let b = s.addServer(urlString: "http://nas:8787")
        s.selection = .server(b)
        XCTAssertEqual(settings().selection, .server(b))
        s.selection = .all
        XCTAssertEqual(settings().selection, .all)
    }

    func testPairingAddsWhenSeveralServersExist() {
        let s = settings()
        s.addServer(urlString: "http://gpu-server:8787")
        s.addServer(urlString: "http://nas:8787")
        s.pair(urlString: "http://research-gpu-server-with-a-long-name:8787", token: "t")
        XCTAssertEqual(s.servers.count, 3)
        XCTAssertEqual(s.token, "t")
        s.pair(urlString: "http://nas:8787", token: "u")             // same origin: update, not add
        XCTAssertEqual(s.servers.count, 3)
        XCTAssertEqual(s.serverURL?.host, "nas")
        XCTAssertEqual(s.token, "u")
    }

    func testPairingReplacesTheOnlyServer() {
        let s = settings()
        s.addServer(urlString: "http://gpu-server:8787")
        s.pair(urlString: "http://nas:8787", token: nil)
        XCTAssertEqual(s.servers.map(\.urlString), ["http://nas:8787"])
    }

    // MARK: totals

    private func snapshot(host: String, watts: Double, costPerH: Double, today: Double, month: Double,
                          kwh: Double, symbol: String = "€", mode: String = "flat") throws -> Snapshot {
        let url = Bundle(for: Self.self).url(forResource: "sample-now", withExtension: "json")!
        var json = try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as! [String: Any]
        var power = json["power"] as! [String: Any]
        power["total_w"] = watts
        power["cost_per_h"] = costPerH
        json["power"] = power
        var totals = json["totals"] as! [String: Any]
        var t = totals["today"] as! [String: Any]; t["cost"] = today; totals["today"] = t
        var m = totals["month"] as! [String: Any]; m["cost"] = month; m["kwh"] = kwh; totals["month"] = m
        json["totals"] = totals
        var meta = json["meta"] as! [String: Any]
        meta["host"] = host; meta["symbol"] = symbol; meta["mode"] = mode
        json["meta"] = meta
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(Snapshot.self, from: JSONSerialization.data(withJSONObject: json))
    }

    private func entry(_ name: String, _ snapshot: Snapshot?) -> FleetEntry {
        FleetEntry(id: UUID(), name: name, snapshot: snapshot)
    }

    func testTotalsSumAcrossServers() throws {
        let t = FleetTotals([
            entry("gpu-server", try snapshot(host: "gpu-server", watts: 100, costPerH: 0.02, today: 1, month: 10, kwh: 50)),
            entry("nas", try snapshot(host: "nas", watts: 25, costPerH: 0.005, today: 0.5, month: 4, kwh: 20)),
        ])
        XCTAssertEqual(t.powerW, 125)
        XCTAssertEqual(t.costPerH ?? 0, 0.025, accuracy: 1e-9)
        XCTAssertEqual(t.todayCost, 1.5)
        XCTAssertEqual(t.monthCost, 14)
        XCTAssertEqual(t.monthKwh, 70)
        XCTAssertEqual(t.symbol, "€")
        XCTAssertEqual(t.reachableText, "2 of 2 reachable")
    }

    func testUnreachableServerIsCountedNotSummed() throws {
        let t = FleetTotals([
            entry("gpu-server", try snapshot(host: "gpu-server", watts: 100, costPerH: 0.02, today: 1, month: 10, kwh: 50)),
            entry("research-gpu-server-with-a-long-name", nil),
        ])
        XCTAssertEqual(t.powerW, 100)
        XCTAssertEqual(t.reachableText, "1 of 2 reachable")
    }

    func testNobodyReachableIsUnknownNotZero() {
        let t = FleetTotals([entry("gpu-server", nil), entry("nas", nil)])
        XCTAssertNil(t.powerW)
        XCTAssertNil(t.costPerH)
        XCTAssertNil(t.monthKwh)
        XCTAssertEqual(t.reachableText, "0 of 2 reachable")
    }

    func testServerWithoutTariffMakesMoneyUnknown() throws {
        let t = FleetTotals([
            entry("gpu-server", try snapshot(host: "gpu-server", watts: 100, costPerH: 0.02, today: 1, month: 10, kwh: 50)),
            entry("nas", try snapshot(host: "nas", watts: 25, costPerH: 0, today: 0, month: 0, kwh: 20, mode: "none")),
        ])
        XCTAssertEqual(t.powerW, 125)                                 // watts are still known
        XCTAssertNil(t.costPerH)
        XCTAssertNil(t.todayCost)
        XCTAssertNil(t.monthCost)
        XCTAssertFalse(t.mixedCurrencies)
    }

    func testMixedCurrenciesAreNotSummed() throws {
        let t = FleetTotals([
            entry("gpu-server", try snapshot(host: "gpu-server", watts: 100, costPerH: 0.02, today: 1, month: 10, kwh: 50)),
            entry("nas", try snapshot(host: "nas", watts: 25, costPerH: 0.005, today: 0.5, month: 4, kwh: 20, symbol: "$")),
        ])
        XCTAssertTrue(t.mixedCurrencies)
        XCTAssertNil(t.costPerH)
        XCTAssertNil(t.monthCost)
        XCTAssertEqual(t.powerW, 125)
        XCTAssertEqual(t.monthKwh, 70)
    }
}
