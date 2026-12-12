import XCTest
@testable import Pikneo

private func bodyData(_ request: URLRequest) -> Data {
    if let body = request.httpBody { return body }
    guard let stream = request.httpBodyStream else { return Data() }
    stream.open(); defer { stream.close() }
    var out = Data()
    var buffer = [UInt8](repeating: 0, count: 1024)
    while stream.hasBytesAvailable {
        let n = stream.read(&buffer, maxLength: buffer.count)
        if n <= 0 { break }
        out.append(buffer, count: n)
    }
    return out
}

private func json(_ request: URLRequest) -> [String: Any] {
    (try? JSONSerialization.jsonObject(with: bodyData(request))) as? [String: Any] ?? [:]
}

private let nowJSON = """
{"ts":1,"busy":false,"power":{"total_w":50,"cpu_w":10,"gpu_w":10,"cost_per_h":0.01,"source":"rapl"},
 "cpu":{"temp":40,"max_w":100},"gpu":{"present":false,"error":false,"procs":[]},
 "mem":{"total_gib":64,"used_gib":8},
 "totals":{"today":{"kwh":1,"cost":1},"month":{"kwh":1,"cost":1}},
 "spark":{"total":[1]},"meta":{"symbol":"$","host":"gpu-server","uptime_s":5,"interval":2}
"""

final class ControlDecodingTests: XCTestCase {
    private func decode(_ extra: String) throws -> Snapshot {
        let d = JSONDecoder(); d.keyDecodingStrategy = .convertFromSnakeCase
        return try d.decode(Snapshot.self, from: Data((nowJSON + extra + "}").utf8))
    }

    func testPresent() throws {
        let s = try decode(#","control":{"stop":true,"poweroff":true,"poweroff_ready":"yes"},"guard":{"limits":{"gpu_temp_c":null,"cpu_temp_c":null,"power_w":150.0},"action":"poweroff","state":"stopped","since":1765577331.2,"next_step_in_s":26.0,"reason":"the wall draw at 457 W"}"#)
        XCTAssertTrue(s.control?.canStop == true)
        XCTAssertTrue(s.control?.canPowerOff == true)
        XCTAssertEqual(s.control?.poweroffReady, "yes")
        XCTAssertEqual(s.guard?.limits?.powerW, 150)
        XCTAssertNil(s.guard?.limits?.gpuTempC)
        XCTAssertEqual(s.guard?.nextStepInS, 26)
        XCTAssertTrue(s.guardTripped)
        XCTAssertTrue(s.isAlerting)
    }

    func testAbsentOnOlderServers() throws {
        let s = try decode("")
        XCTAssertNil(s.control)
        XCTAssertNil(s.guard)
        XCTAssertFalse(s.guardTripped)
    }

    func testOkWithoutCountdownIsNotTripped() throws {
        let s = try decode(#","guard":{"state":"ok","next_step_in_s":null,"reason":null}"#)
        XCTAssertFalse(s.guardTripped)
        let counting = try decode(#","guard":{"state":"ok","next_step_in_s":30.0,"reason":"hot"}"#)
        XCTAssertTrue(counting.guardTripped)
    }

    func testUnknownStateAndMissingFieldsDoNotBreakDecoding() throws {
        let s = try decode(#","control":{"stop":false,"newthing":1},"guard":{"state":"melting_down","extra":[1]}"#)
        XCTAssertEqual(s.guard?.state, "melting_down")
        XCTAssertTrue(s.guardTripped)
        XCTAssertFalse(s.control?.canStop == true)
        XCTAssertEqual(GuardText.stateWords("melting_down"), "Melting Down")
    }

    func testProcessList() throws {
        let body = #"{"processes":[{"pid":662457,"start":328708690,"user":"u","name":"python","cmd":null,"on_gpu":true,"gpu_mem_mib":1056.0,"cpu_pct":102.0,"stoppable":true,"why_not":null},{"pid":1,"start":1,"name":"systemd","stoppable":false,"why_not":"not yours"}],"window_s":0.5,"control":{"stop":true}}"#
        let d = JSONDecoder(); d.keyDecodingStrategy = .convertFromSnakeCase
        let list = try d.decode(ProcessList.self, from: Data(body.utf8))
        XCTAssertEqual(list.processes.count, 2)
        XCTAssertEqual(list.processes[0].gpuMemMib, 1056)
        XCTAssertEqual(list.processes[1].whyNot, "not yours")
        XCTAssertNil(list.processes[1].user)
    }
}

final class ControlClientTests: XCTestCase {
    override func setUp() { super.setUp(); PlugStub.reset() }
    private let base = URL(string: "http://gpu-server:8787")!
    private func client() -> PikneoClient { PikneoClient(baseURL: base, token: "tok", session: PlugStub.session()) }

    func testStopRequestShape() async throws {
        PlugStub.handler = { _ in (200, #"{"pid":662457,"signal":"TERM","gone":false}"#) }
        let r = try await client().stopProcess(pid: 662457, start: 328708690, force: false)
        XCTAssertEqual(r.signal, "TERM"); XCTAssertEqual(r.gone, false)
        let req = try XCTUnwrap(PlugStub.log.first)
        XCTAssertEqual(req.httpMethod, "POST")
        XCTAssertEqual(req.url?.absoluteString, "http://gpu-server:8787/api/processes/662457/stop")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Content-Type"), "application/json")
        XCTAssertEqual(req.value(forHTTPHeaderField: "X-Pikneo-Write"), "1")
        XCTAssertEqual(req.value(forHTTPHeaderField: "X-Pikneo-Token"), "tok")
        let b = json(req)
        XCTAssertEqual(b["start"] as? Int, 328708690)
        XCTAssertEqual(b["force"] as? Bool, false)
        XCTAssertEqual(req.timeoutInterval, 8)
    }

    func testPowerOffRequestShape() async throws {
        PlugStub.handler = { _ in (202, #"{"powering_off":true,"in_s":4.0,"demo":true}"#) }
        let r = try await client().powerOff(confirm: "gpu-server")
        XCTAssertEqual(r.inS, 4); XCTAssertEqual(r.demo, true)
        let req = try XCTUnwrap(PlugStub.log.first)
        XCTAssertEqual(req.httpMethod, "POST")
        XCTAssertEqual(req.url?.path, "/api/power/off")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Content-Type"), "application/json")
        XCTAssertEqual(req.value(forHTTPHeaderField: "X-Pikneo-Write"), "1")
        XCTAssertEqual(req.value(forHTTPHeaderField: "X-Pikneo-Token"), "tok")
        XCTAssertEqual(json(req)["confirm"] as? String, "gpu-server")
    }

    func testProcessesIsAPlainGet() async throws {
        PlugStub.handler = { _ in (200, #"{"processes":[]}"#) }
        _ = try await client().fetchProcesses()
        let req = try XCTUnwrap(PlugStub.log.first)
        XCTAssertEqual(req.httpMethod, "GET")
        XCTAssertNil(req.value(forHTTPHeaderField: "X-Pikneo-Write"))
    }

    func testServerErrorsAreShownVerbatim() async {
        for (status, text) in [(400, "type the machine's name to confirm"), (401, "needs an admin key"),
                               (403, "that process may not be stopped"), (409, "that process has ended or its number was reused")] {
            PlugStub.handler = { _ in (status, #"{"error":"\#(text)"}"#) }
            do { _ = try await client().stopProcess(pid: 1, start: 1, force: false); XCTFail() }
            catch { XCTAssertEqual((error as? ClientError)?.errorDescription, text, "\(status)") }
        }
    }

    func testErrorWithoutBodyFallsBack() async {
        PlugStub.handler = { _ in (401, "") }
        do { _ = try await client().powerOff(confirm: "x"); XCTFail() }
        catch { XCTAssertEqual((error as? ClientError)?.errorDescription, "This needs an admin key") }
    }

    func testPostDoesNotFollowARedirectToAnotherOrigin() async {
        PlugStub.redirectTo = URL(string: "http://elsewhere.invalid/api/power/off")
        do { _ = try await client().powerOff(confirm: "gpu-server"); XCTFail() }
        catch { XCTAssertEqual(error as? ClientError, .redirected) }
        XCTAssertFalse(PlugStub.log.contains { $0.url?.host == "elsewhere.invalid" })
    }
}

@MainActor
final class ControlControllerTests: XCTestCase {
    private var suite: String!
    private var defaults: UserDefaults!

    override func setUp() {
        super.setUp()
        PlugStub.reset()
        suite = "pikneo.control.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suite)
        defaults.set("http://gpu-server:8787", forKey: "serverURL")
    }
    override func tearDown() { defaults.removePersistentDomain(forName: suite); super.tearDown() }

    private let entry = ProcessList.Entry(pid: 662457, start: 99, user: "u", name: "python", cmd: nil,
                                          onGpu: true, gpuMemMib: 1056, cpuPct: 102, stoppable: true, whyNot: nil)

    private func make(confirm: @escaping @MainActor (PlugConfirmation) -> Bool = { _ in true },
                      confirmPowerOff: @escaping @MainActor (String) -> Bool = { _ in true },
                      sleeps: Sleeps = Sleeps()) -> ControlController {
        ControlController(settings: AppSettings(defaults: defaults, store: FakeStore()),
                          session: PlugStub.session(), followUpDelay: 11,
                          sleep: { await sleeps.record($0) }, confirm: confirm, confirmPowerOff: confirmPowerOff)
    }

    actor Sleeps {
        var values: [TimeInterval] = []
        func record(_ v: TimeInterval) { values.append(v) }
    }

    func testStopAsksFirstAndSendsNothingWhenDeclined() async {
        var asked: PlugConfirmation?
        let c = make(confirm: { asked = $0; return false })
        await c.stop(entry, host: "gpu-server")
        XCTAssertEqual(asked?.title, "Stop python (pid 662457) on gpu-server?")
        XCTAssertEqual(asked?.button, "Stop")
        XCTAssertTrue(PlugStub.log.isEmpty)
    }

    func testStopThatFinishedRefreshesTheList() async {
        PlugStub.handler = { r in
            r.httpMethod == "POST" ? (200, #"{"pid":662457,"signal":"TERM","gone":true}"#) : (200, #"{"processes":[]}"#)
        }
        let c = make()
        await c.stop(entry, host: "gpu-server")
        XCTAssertEqual(c.notice, .done("Stopped python (pid 662457)"))
        XCTAssertTrue(c.forceable.isEmpty)
        XCTAssertEqual(c.listPhase, .loaded)
        XCTAssertEqual(PlugStub.log.filter { $0.httpMethod == "POST" }.count, 1)
        XCTAssertTrue(PlugStub.log.contains { $0.url?.path == "/api/processes" })
    }

    func testStopThatDidNotFinishOffersForceKillAndLooksAgain() async throws {
        PlugStub.handler = { r in
            r.httpMethod == "POST" ? (200, #"{"pid":662457,"signal":"TERM","gone":false}"#)
                : (200, #"{"processes":[{"pid":662457,"start":99,"name":"python","stoppable":true}]}"#)
        }
        let sleeps = Sleeps()
        let c = make(sleeps: sleeps)
        await c.stop(entry, host: "gpu-server")
        guard case .waiting(let text) = c.notice else { return XCTFail("\(String(describing: c.notice))") }
        XCTAssertTrue(text.contains("killed in 10 s if it does not exit"))
        XCTAssertEqual(c.forceable, [662457])
        // The follow-up waits ~11 s, then fetches the list.
        for _ in 0..<50 where PlugStub.log.count < 2 { try await Task.sleep(nanoseconds: 50_000_000) }
        let waited = await sleeps.values
        XCTAssertEqual(waited, [11])
        XCTAssertEqual(PlugStub.log.last?.httpMethod, "GET")

        // Force kill: its own confirmation, and force:true on the wire.
        var asked: PlugConfirmation?
        let c2 = make(confirm: { asked = $0; return true })
        await c2.stop(entry, host: "gpu-server", force: true)
        XCTAssertEqual(asked?.button, "Force kill")
        let post = try XCTUnwrap(PlugStub.log.last { $0.httpMethod == "POST" })
        XCTAssertEqual(json(post)["force"] as? Bool, true)
    }

    func testStopRefusedShowsServerError() async {
        PlugStub.handler = { _ in (409, #"{"error":"that process has ended or its number was reused"}"#) }
        let c = make()
        await c.stop(entry, host: "gpu-server")
        XCTAssertEqual(c.notice, .failed("that process has ended or its number was reused"))
    }

    func testPowerOffDeclinedSendsNothing() async {
        let c = make(confirmPowerOff: { _ in false })
        await c.powerOff(host: "gpu-server")
        XCTAssertTrue(PlugStub.log.isEmpty)
        XCTAssertEqual(c.powerOffPhase, .idle)
    }

    func testPowerOffCountsDownThenSent() async {
        PlugStub.handler = { _ in (202, #"{"powering_off":true,"in_s":4.0}"#) }
        var asked: String?
        var seen: [ControlController.PowerOffPhase] = []
        let box = PhaseBox()
        let c = ControlController(settings: AppSettings(defaults: defaults, store: FakeStore()),
                                  session: PlugStub.session(),
                                  sleep: { _ in await box.tick() },
                                  confirmPowerOff: { asked = $0; return true })
        box.controller = c
        await c.powerOff(host: "gpu-server")
        seen = box.seen
        XCTAssertEqual(asked, "gpu-server")
        XCTAssertEqual(seen, [.countdown(host: "gpu-server", seconds: 4), .countdown(host: "gpu-server", seconds: 3),
                              .countdown(host: "gpu-server", seconds: 2), .countdown(host: "gpu-server", seconds: 1)])
        XCTAssertEqual(c.powerOffPhase, .sent(host: "gpu-server"))
        XCTAssertEqual(json(PlugStub.log[0])["confirm"] as? String, "gpu-server")
    }

    func testPowerOffErrorsShowServerText() async {
        PlugStub.handler = { _ in (409, #"{"error":"power off is not configured"}"#) }
        let c = make()
        await c.powerOff(host: "gpu-server")
        XCTAssertEqual(c.powerOffPhase, .failed("power off is not configured"))
    }

    func testTypedNameMustMatchExactly() {
        XCTAssertTrue(ControlController.nameMatches("gpu-server", host: "gpu-server"))
        XCTAssertTrue(ControlController.nameMatches(" gpu-server\n", host: "gpu-server"))
        XCTAssertFalse(ControlController.nameMatches("GPU-server", host: "gpu-server"))
        XCTAssertFalse(ControlController.nameMatches("gpu-serve", host: "gpu-server"))
        XCTAssertFalse(ControlController.nameMatches("", host: "gpu-server"))
    }
}

@MainActor
private final class PhaseBox {
    var controller: ControlController?
    var seen: [ControlController.PowerOffPhase] = []
    func tick() { if let p = controller?.powerOffPhase { seen.append(p) } }
}

final class GuardTextTests: XCTestCase {
    private func g(_ state: String, action: String = "poweroff", next: Double? = 26) -> Snapshot.Guard {
        Snapshot.Guard(limits: nil, action: action, state: state, since: nil, nextStepInS: next, reason: "hot")
    }

    func testClock() {
        XCTAssertEqual(GuardText.clock(26), "0:26")
        XCTAssertEqual(GuardText.clock(25.2), "0:26")
        XCTAssertEqual(GuardText.clock(605), "10:05")
        XCTAssertEqual(GuardText.clock(-3), "0:00")
    }

    func testNextLine() {
        XCTAssertEqual(GuardText.next(g("stopped"), remaining: 26), "Next: power off in 0:26")
        XCTAssertEqual(GuardText.next(g("warned"), remaining: 90), "Next: stop the busiest process in 1:30")
        XCTAssertEqual(GuardText.next(g("ok"), remaining: 10), "Next: warn in 0:10")
        XCTAssertNil(GuardText.next(g("stopped", next: nil), remaining: nil))
        XCTAssertNil(GuardText.next(g("powering_off"), remaining: 3))
    }

    func testOneNotificationPerStateChange() {
        var d = GuardEdgeDetector()
        XCTAssertNil(d.observe(state: "ok"))
        XCTAssertNil(d.observe(state: nil))
        XCTAssertEqual(d.observe(state: "warned"), "warned")
        XCTAssertNil(d.observe(state: "warned"))
        XCTAssertNil(d.observe(state: "warned"))
        XCTAssertEqual(d.observe(state: "stopped"), "stopped")
        XCTAssertEqual(d.observe(state: "powering_off"), "powering_off")
        XCTAssertNil(d.observe(state: "ok"))
        XCTAssertEqual(d.observe(state: "warned"), "warned")   // re-armed
        XCTAssertNil(d.observe(state: "something_new"))        // unknown: silent
    }

    func testAlreadyTrippedAtLaunchNotifiesOnce() {
        var d = GuardEdgeDetector()
        XCTAssertEqual(d.observe(state: "stopped"), "stopped")
        XCTAssertNil(d.observe(state: "stopped"))
    }
}
