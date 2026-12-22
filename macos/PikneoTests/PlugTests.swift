import XCTest
@testable import Pikneo

/// Per-request responses and a log, unlike StubURLProtocol's single canned reply.
final class PlugStub: URLProtocol {
    nonisolated(unsafe) static var handler: (URLRequest) -> (Int, String) = { _ in (200, "{}") }
    nonisolated(unsafe) static var redirectTo: URL?
    nonisolated(unsafe) static var log: [URLRequest] = []

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        Self.log.append(request)
        if let target = Self.redirectTo, request.url?.host != target.host {
            let moved = HTTPURLResponse(url: request.url!, statusCode: 302, httpVersion: nil,
                                        headerFields: ["Location": target.absoluteString])!
            client?.urlProtocol(self, wasRedirectedTo: URLRequest(url: target), redirectResponse: moved)
            // A refused redirect ends with the 3xx itself as the response.
            client?.urlProtocol(self, didReceive: moved, cacheStoragePolicy: .notAllowed)
            client?.urlProtocolDidFinishLoading(self)
            return
        }
        let (status, body) = Self.handler(request)
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    static func session() -> URLSession {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [PlugStub.self]
        return URLSession(configuration: config)
    }

    static func reset() { handler = { _ in (200, "{}") }; redirectTo = nil; log = [] }
}

final class PlugClientTests: XCTestCase {
    override func setUp() { super.setUp(); PlugStub.reset() }

    private func config(_ kind: PlugKind, url: String = "http://192.168.1.50", secret: String? = nil,
                        user: String = "", id: Int = 0) -> PlugConfig {
        PlugConfig(kind: kind, baseURL: URL(string: url)!, switchId: id,
                   entity: "switch.server_plug", sensor: "sensor.server_plug_power",
                   username: user, secret: secret)
    }

    private func urls(_ c: PlugConfig) throws -> [String] {
        try [PlugOp.on, .off, .readDraw].map { try PlugClient(config: c).request($0).url!.absoluteString }
    }

    // MARK: requests

    func testShellyGen2Requests() throws {
        XCTAssertEqual(try urls(config(.shellyGen2, id: 1)), [
            "http://192.168.1.50/rpc/Switch.Set?id=1&on=true",
            "http://192.168.1.50/rpc/Switch.Set?id=1&on=false",
            "http://192.168.1.50/rpc/Switch.GetStatus?id=1"])
    }

    func testShellyGen1Requests() throws {
        XCTAssertEqual(try urls(config(.shellyGen1)), [
            "http://192.168.1.50/relay/0?turn=on",
            "http://192.168.1.50/relay/0?turn=off",
            "http://192.168.1.50/status"])
    }

    func testTasmotaRequests() throws {
        XCTAssertEqual(try urls(config(.tasmota)), [
            "http://192.168.1.50/cm?cmnd=Power%20On",
            "http://192.168.1.50/cm?cmnd=Power%20Off",
            "http://192.168.1.50/cm?cmnd=Status%2010"])
    }

    func testHomeAssistantRequests() throws {
        let c = config(.homeAssistant, url: "https://ha.example:8123/", secret: "llat-123")
        let client = PlugClient(config: c)
        let on = try client.request(.on)
        XCTAssertEqual(on.httpMethod, "POST")
        XCTAssertEqual(on.url?.absoluteString, "https://ha.example:8123/api/services/switch/turn_on")
        XCTAssertEqual(on.value(forHTTPHeaderField: "Content-Type"), "application/json")
        XCTAssertEqual(try JSONSerialization.jsonObject(with: XCTUnwrap(on.httpBody)) as? [String: String],
                       ["entity_id": "switch.server_plug"])
        XCTAssertEqual(try client.request(.off).url?.path, "/api/services/switch/turn_off")
        let read = try client.request(.readDraw)
        XCTAssertEqual(read.httpMethod, "GET")
        XCTAssertEqual(read.url?.absoluteString, "https://ha.example:8123/api/states/sensor.server_plug_power")
    }

    func testBasePathPrefixIsKept() throws {
        let c = config(.homeAssistant, url: "https://example.org/ha/")
        XCTAssertEqual(try PlugClient(config: c).request(.off).url?.path, "/ha/api/services/switch/turn_off")
    }

    func testEntityIdsCannotSteerThePath() {
        var c = config(.homeAssistant)
        c.sensor = "../../config"
        XCTAssertThrowsError(try PlugClient(config: c).request(.readDraw))
        c.entity = "light.x"
        XCTAssertThrowsError(try PlugClient(config: c).request(.on))
        XCTAssertTrue(PlugConfig.isEntityID("switch.a_1", domain: "switch"))
        XCTAssertFalse(PlugConfig.isEntityID("switch.a/b", domain: "switch"))
    }

    // MARK: auth

    func testBasicAuthAndBearerHeaders() throws {
        let basic = try PlugClient(config: config(.tasmota, secret: "pw", user: "admin")).request(.readDraw)
        XCTAssertEqual(basic.value(forHTTPHeaderField: "Authorization"),
                       "Basic " + Data("admin:pw".utf8).base64EncodedString())
        XCTAssertFalse(basic.url!.absoluteString.contains("pw"))
        XCTAssertNil(try PlugClient(config: config(.tasmota)).request(.readDraw).value(forHTTPHeaderField: "Authorization"))

        let ha = try PlugClient(config: config(.homeAssistant, secret: "tok")).request(.on)
        XCTAssertEqual(ha.value(forHTTPHeaderField: "Authorization"), "Bearer tok")
        XCTAssertFalse(ha.url!.absoluteString.contains("tok"))
        XCTAssertEqual(ha.timeoutInterval, 5)
    }

    func testUrlValidation() {
        XCTAssertNotNil(PlugConfig.validURL("http://192.168.1.50"))
        XCTAssertNotNil(PlugConfig.validURL(" https://ha.local:8123 "))
        XCTAssertNil(PlugConfig.validURL("ftp://plug"))
        XCTAssertNil(PlugConfig.validURL("192.168.1.50"))
        XCTAssertNil(PlugConfig.validURL("http://"))
        XCTAssertNil(PlugConfig.validURL("http://admin:pw@192.168.1.50"))
    }

    // MARK: draw parsing

    private func watts(_ c: PlugConfig, _ body: String, status: Int = 200) async throws -> Double {
        PlugStub.handler = { _ in (status, body) }
        return try await PlugClient(config: c, session: PlugStub.session()).readWatts()
    }

    func testParsesShellyGen2() async throws {
        let body = #"{"id":0,"source":"timer","output":true,"apower":4.2,"voltage":231.2,"current":0.03,"aenergy":{"total":1203.5,"by_minute":[0,0,0],"minute_ts":1700000000},"temperature":{"tC":38.1,"tF":100.6}}"#
        let w = try await watts(config(.shellyGen2), body)
        XCTAssertEqual(w, 4.2, accuracy: 0.001)
        XCTAssertEqual(PlugStub.log.last?.url?.path, "/rpc/Switch.GetStatus")
    }

    func testParsesShellyGen1MeterByIndex() async throws {
        let body = #"{"wifi_sta":{"connected":true},"relays":[{"ison":false},{"ison":true}],"meters":[{"power":0.0,"is_valid":true},{"power":87.35,"is_valid":true,"total":1234}],"uptime":9000}"#
        let w = try await watts(config(.shellyGen1, id: 1), body)
        XCTAssertEqual(w, 87.35, accuracy: 0.001)
    }

    func testParsesTasmota() async throws {
        let body = #"{"StatusSNS":{"Time":"2026-12-12T10:00:00","ENERGY":{"TotalStartTime":"2026-01-01T00:00:00","Total":12.3,"Yesterday":0.4,"Today":0.1,"Period":0,"Power":3,"ApparentPower":9,"Factor":0.33,"Voltage":230,"Current":0.04}}}"#
        let w = try await watts(config(.tasmota), body)
        XCTAssertEqual(w, 3, accuracy: 0.001)
    }

    func testParsesHomeAssistantStateString() async throws {
        let body = #"{"entity_id":"sensor.server_plug_power","state":"312.5","attributes":{"unit_of_measurement":"W","device_class":"power"},"last_changed":"2026-12-12T09:00:00+00:00"}"#
        let w = try await watts(config(.homeAssistant, secret: "t"), body)
        XCTAssertEqual(w, 312.5, accuracy: 0.001)
    }

    func testUnreadableDrawIsAnError() async {
        for (c, body) in [(config(.shellyGen2), #"{"id":0,"output":true}"#),                  // no metering
                          (config(.shellyGen1), #"{"relays":[{"ison":true}]}"#),
                          (config(.tasmota), #"{"StatusSNS":{"Time":"x"}}"#),
                          (config(.homeAssistant), #"{"state":"unavailable"}"#),
                          (config(.shellyGen2), "not json")] {
            do { _ = try await watts(c, body); XCTFail("expected an error for \(c.kind)") } catch {
                XCTAssertTrue(error is PlugError)
            }
        }
    }

    func testStatusMapping() async {
        for (status, expected) in [(401, PlugError.unauthorized), (500, .badStatus(500))] {
            do { _ = try await watts(config(.shellyGen2), "{}", status: status); XCTFail() } catch {
                XCTAssertEqual(error as? PlugError, expected)
            }
        }
        // Tasmota answers 200 with a warning when it wants a login.
        do { _ = try await watts(config(.tasmota), #"{"WARNING":"Need user=<username>&password=<password>"}"#); XCTFail() }
        catch { XCTAssertEqual(error as? PlugError, .unauthorized) }
    }

    func testCrossOriginRedirectIsRefusedAndNeverFollowed() async {
        PlugStub.redirectTo = URL(string: "http://evil.example/steal")
        do {
            _ = try await PlugClient(config: config(.tasmota, secret: "pw", user: "admin"),
                                     session: PlugStub.session()).readWatts()
            XCTFail("expected an error")
        } catch {
            XCTAssertEqual(error as? PlugError, .redirected)
        }
        XCTAssertFalse(PlugStub.log.contains { $0.url?.host == "evil.example" })
    }

    func testErrorsNeverContainTheSecret() async {
        PlugStub.handler = { _ in (500, "boom") }
        do {
            _ = try await PlugClient(config: config(.homeAssistant, secret: "SECRET-TOKEN"),
                                     session: PlugStub.session()).readWatts()
        } catch {
            XCTAssertFalse((error as? LocalizedError)?.errorDescription?.contains("SECRET-TOKEN") ?? false)
        }
    }

    func testWattsText() {
        XCTAssertEqual(plugWattsText(4.0), "4 W")
        XCTAssertEqual(plugWattsText(4.2), "4.2 W")
        XCTAssertEqual(plugWattsText(87.35), "87 W")
    }
}

@MainActor
final class PlugControllerTests: XCTestCase {
    private var defaults: UserDefaults!
    private var suite: String!
    private var store: FakeStore!
    private var settings: AppSettings!
    private var confirmations: [PlugConfirmation] = []

    override func setUp() {
        super.setUp()
        PlugStub.reset()
        confirmations = []
        suite = "pikneo.plug.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suite)
        store = FakeStore()
        settings = AppSettings(defaults: defaults, store: store)
        settings.serverURLString = "http://gpu-server:8787"
        settings.plugEnabled = true
        settings.plugKind = .shellyGen2
        settings.plugURLString = "http://192.168.1.50"
    }

    override func tearDown() { defaults.removePersistentDomain(forName: suite); super.tearDown() }

    private func controller(answer: Bool = true, serverAnswers: Bool = true,
                            sleeps: SleepLog = SleepLog()) -> PlugController {
        PlugController(settings: settings, session: PlugStub.session(), timing: .init(),
                       sleep: { await sleeps.add($0) },
                       serverAnswered: { _ in serverAnswers },
                       nudge: {},
                       confirm: { [unowned self] c in self.confirmations.append(c); return answer })
    }

    /// A plug at `watts` that accepts every switch request.
    private func plug(watts: Double?, onFails: Bool = false, offFails: Bool = false) {
        PlugStub.handler = { request in
            let query = request.url?.query ?? ""
            if request.url?.path == "/rpc/Switch.GetStatus" {
                return watts.map { (200, "{\"id\":0,\"apower\":\($0)}") } ?? (500, "")
            }
            if query.contains("on=true") && onFails { return (500, "") }
            if query.contains("on=false") && offFails { return (500, "") }
            return (200, "{\"was_on\":true}")
        }
    }

    private var switches: [String] {
        PlugStub.log.compactMap { $0.url?.path == "/rpc/Switch.Set" ? $0.url?.query : nil }
    }

    func testPowerOnCyclesAnOffMachine() async {
        plug(watts: 4)
        let sleeps = SleepLog()
        let c = controller(sleeps: sleeps)
        await c.powerOn()
        XCTAssertEqual(switches, ["id=0&on=false", "id=0&on=true"])
        XCTAssertEqual(c.phase, .back(host: "gpu-server"))
        XCTAssertTrue(confirmations.isEmpty)
        let slept = await sleeps.values
        XCTAssertEqual(slept.first, 10, "waits 10 s between off and on")
    }

    func testPowerOnRefusedWhenTheMachineDrawsPower() async {
        plug(watts: 87)
        let c = controller()
        await c.powerOn()
        XCTAssertTrue(switches.isEmpty, "nothing may be switched")
        XCTAssertEqual(c.phase, .refused("The plug reports 87 W: the machine looks on. Use Force restart if it has frozen."))
    }

    func testThresholdIsASetting() async {
        plug(watts: 87)
        settings.plugMaxDrawW = 100
        await controller().powerOn()
        XCTAssertEqual(switches.count, 2)
    }

    func testUnreadableDrawAsksForConfirmation() async {
        plug(watts: nil)
        let declined = controller(answer: false)
        await declined.powerOn()
        XCTAssertEqual(confirmations.count, 1)
        XCTAssertTrue(confirmations[0].message.contains("Can't") || confirmations[0].title.contains("Can't read"))
        XCTAssertTrue(switches.isEmpty)
        XCTAssertEqual(declined.phase, .idle)

        await controller(answer: true).powerOn()
        XCTAssertEqual(switches, ["id=0&on=false", "id=0&on=true"])
    }

    func testForceRestartNeedsConfirmationAndSkipsTheDrawCheck() async {
        plug(watts: 300)
        await controller(answer: false).forceRestart()
        XCTAssertTrue(PlugStub.log.isEmpty, "declined: not even a read")
        XCTAssertEqual(confirmations[0].message,
                       "This cuts the power to gpu-server. Anything unsaved on it is lost, and the disk is not shut down cleanly.")

        await controller(answer: true).forceRestart()
        XCTAssertEqual(switches, ["id=0&on=false", "id=0&on=true"])
        XCTAssertFalse(PlugStub.log.contains { $0.url?.path == "/rpc/Switch.GetStatus" })
    }

    func testOnFailingAfterOffRetriesThenShoutsThatThePlugIsOff() async {
        plug(watts: 4, onFails: true)
        let sleeps = SleepLog()
        let c = controller(sleeps: sleeps)
        await c.powerOn()
        XCTAssertEqual(switches.filter { $0.contains("on=true") }.count, 4, "1 try + 3 retries")
        guard case .stuckOff(let text) = c.phase else { return XCTFail("phase \(c.phase)") }
        XCTAssertTrue(text.hasPrefix("THE PLUG IS STILL OFF"))
    }

    func testOnRecoversOnARetry() async {
        var ons = 0
        PlugStub.handler = { request in
            let q = request.url?.query ?? ""
            if request.url?.path == "/rpc/Switch.GetStatus" { return (200, #"{"apower":2}"#) }
            if q.contains("on=true") { ons += 1; return ons < 3 ? (500, "") : (200, "{}") }
            return (200, "{}")
        }
        let c = controller()
        await c.powerOn()
        XCTAssertEqual(ons, 3)
        XCTAssertEqual(c.phase, .back(host: "gpu-server"))
    }

    func testOffFailingLeavesNothingToRestore() async {
        plug(watts: 4, offFails: true)
        let c = controller()
        await c.powerOn()
        XCTAssertEqual(switches, ["id=0&on=false"])
        guard case .failed = c.phase else { return XCTFail("phase \(c.phase)") }
    }

    func testNoAnswerAfterFiveMinutes() async {
        plug(watts: 4)
        let c = controller(serverAnswers: false)
        await c.powerOn()
        XCTAssertEqual(c.phase, .noAnswer)
    }

    func testNotConfiguredDoesNothing() async {
        settings.plugEnabled = false
        let c = controller()
        await c.forceRestart()
        XCTAssertTrue(PlugStub.log.isEmpty)
        XCTAssertFalse(c.isConfigured)
    }

    // MARK: secrets

    func testSecretsStayOutOfUserDefaults() {
        settings.plugUsername = "admin"
        settings.savePlug(urlString: "http://192.168.1.50", secret: "hunter2-secret")
        XCTAssertEqual(settings.plugSecret, "hunter2-secret")
        XCTAssertEqual(store.items, ["plug-password:http://192.168.1.50:80": "hunter2-secret"])

        settings.plugKind = .homeAssistant
        settings.savePlug(urlString: "https://ha.local:8123", secret: "llat-secret")
        XCTAssertEqual(store.items["plug-token:https://ha.local:8123"], "llat-secret")

        // The server list is stored as JSON data; read it as text too.
        let all = defaults.dictionaryRepresentation().description
            + String(decoding: defaults.data(forKey: "servers") ?? Data(), as: UTF8.self)
        XCTAssertFalse(all.contains("hunter2-secret"))
        XCTAssertFalse(all.contains("llat-secret"))
        XCTAssertTrue(all.contains("ha.local"), "the address itself is not a secret")
    }

    func testPlugConfigNeedsAValidUrlAndHomeAssistantEntity() {
        XCTAssertTrue(settings.plugIsConfigured)
        settings.plugURLString = "not a url"
        XCTAssertFalse(settings.plugIsConfigured)
        settings.plugURLString = "https://ha.local:8123"
        settings.plugKind = .homeAssistant
        XCTAssertFalse(settings.plugIsConfigured)
        settings.plugEntity = "switch.server_plug"
        XCTAssertTrue(settings.plugIsConfigured)
    }

    func testOffByDefault() {
        let fresh = AppSettings(defaults: UserDefaults(suiteName: "pikneo.fresh.\(UUID().uuidString)")!, store: FakeStore())
        XCTAssertFalse(fresh.plugEnabled)
        XCTAssertFalse(fresh.plugIsConfigured)
        XCTAssertEqual(fresh.plugMaxDrawW, 20)
    }
}

actor SleepLog {
    private(set) var values: [TimeInterval] = []
    func add(_ v: TimeInterval) { values.append(v) }
}
