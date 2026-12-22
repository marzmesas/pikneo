import SwiftUI
import XCTest
@testable import Pikneo

/// Renders the panel for the awkward fixtures in both appearances. Asserts it
/// is not blank, and writes PNGs so the result can actually be looked at —
/// "it compiled" says nothing about whether a GPU-less box renders empty rows.
@MainActor
final class PopoverRenderTests: XCTestCase {
    private var suite: String!
    private var defaults: UserDefaults!

    override func setUp() {
        super.setUp()
        suite = "pikneo.render.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suite)
        defaults.set("http://stub.invalid:8787", forKey: "serverURL")
        defaults.set(2.0, forKey: "refreshInterval")
    }

    override func tearDown() {
        defaults.removePersistentDomain(forName: suite)
        super.tearDown()
    }

    func testRendersEveryInterestingFixtureInBothAppearances() async throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("pikneo-snapshots", isDirectory: true)
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)

        for fixture in ["sample-now", "gpu-absent", "gpu-error", "no-sensors", "fresh-install"] {
            let poller = try await livePoller(serving: fixture)
            let settings = AppSettings(defaults: defaults)

            for (name, appearance) in [("light", NSAppearance.Name.aqua),
                                       ("dark", NSAppearance.Name.darkAqua)] {
                let image = render(
                    PopoverView(poller: poller, settings: settings),
                    appearance: appearance
                )
                XCTAssertGreaterThan(image.size.width, 0, "\(fixture)/\(name) has no width")
                XCTAssertGreaterThan(
                    distinctColours(in: image), 8,
                    "\(fixture)/\(name) rendered essentially blank"
                )
                let url = directory.appendingPathComponent("\(fixture)-\(name).png")
                try png(from: image).write(to: url)
            }
        }
        print("SNAPSHOTS: \(directory.path)")
    }

    /// The states the redesign has to get right, as 2x PNGs in /tmp so they can
    /// be looked at. Write failures are ignored: the snapshots are a convenience.
    func testWritesStateSnapshots() async throws {
        let directory = URL(fileURLWithPath: "/tmp/claude-popover", isDirectory: true)
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let settings = AppSettings(defaults: defaults)

        func write(_ name: String, _ poller: Poller, expanded: Bool = false) {
            for (mode, appearance) in [("light", NSAppearance.Name.aqua), ("dark", NSAppearance.Name.darkAqua)] {
                let view = PopoverView(poller: poller, settings: settings, expanded: expanded)
                let image = render(view, appearance: appearance, scale: 2)
                let label = "\(name)-\(mode)"
                XCTAssertGreaterThan(distinctColours(in: image), 8, "\(label) rendered blank")
                print("SIZE \(label): \(Int(image.size.width)) x \(Int(image.size.height))")
                // Collapsed is short; expanded is the most it may grow to. An alert line
                // or the unreachable banner adds a little more room.
                let extra: CGFloat = name == "unreachable" || name == "not-authorised" ? 80 : name == "idle-alert" ? 40 : 0
                let ceiling: CGFloat = (expanded ? 330 : 230) + extra
                XCTAssertLessThanOrEqual(image.size.height, ceiling, "\(label) is too tall")
                try? png(from: image).write(to: directory.appendingPathComponent("\(label).png"))
            }
        }

        let now = Date().timeIntervalSince1970
        let working = try await livePoller(body: payload("sample-now") { json in
            json["busy"] = true
            json["power"] = ["total_w": 475.0, "cpu_w": 74.0, "gpu_w": 319.0, "other_w": 82.0,
                             "cost_per_h": 0.1425, "source": "rapl"]
            var gpu = json["gpu"] as! [String: Any]
            gpu["temp"] = 71.0
            gpu["mem_used"] = 18_227.0
            json["gpu"] = gpu
            json["run"] = ["id": 7, "start": now - 4_000, "seconds": 4_000.0, "kwh": 0.9,
                           "cost": 0.80, "name": "train.py", "running": true]
            json["ts"] = now
            monthly(&json, idleCost: 10.41)
        }, label: "working")
        write("working", working)
        write("working-expanded", working, expanded: true)

        let idle = try await livePoller(body: payload("sample-now") { json in
            var gpu = json["gpu"] as! [String: Any]
            gpu["mem_used"] = 12_000.0   // comfortably under the warn level
            json["gpu"] = gpu
            monthly(&json, idleCost: 10.41)
        }, label: "idle")
        write("idle", idle)
        write("idle-expanded", idle, expanded: true)

        // Worst case for the collapsed row: three-digit watts and a problem marker.
        write("idle-alert", try await livePoller(body: payload("sample-now") { json in
            json["power"] = ["total_w": 160.0, "cpu_w": 40.0, "gpu_w": 60.0, "other_w": 60.0,
                             "cost_per_h": 0.024, "source": "estimated"]
            json["alerts"] = [["kind": "idle", "message": "Idle but drawing 160 W", "since": now - 720],
                              ["kind": "gpu_hot", "message": "GPU at 88 °C"]]
            json["ts"] = now
            monthly(&json, idleCost: 10.41)
        }, label: "idle-alert"))

        // sample-now's VRAM is 94 % full: the warning must show on the folded card.
        write("vram-full", try await livePoller(body: payload("sample-now") { json in
            json["power"] = ["total_w": 319.0, "cpu_w": 74.0, "gpu_w": 319.0, "other_w": 0.0,
                             "cost_per_h": 0.05, "source": "rapl"]
            monthly(&json, idleCost: 10.41)
        }, label: "vram-full"))

        let noGPU = try await livePoller(body: payload("gpu-absent") { monthly(&$0, idleCost: 4.2) }, label: "no-gpu")
        write("no-gpu", noGPU)

        let noTariff = try await livePoller(body: payload("sample-now") { json in
            var meta = json["meta"] as! [String: Any]
            meta["mode"] = "none"
            json["meta"] = meta
            monthly(&json, idleCost: nil)
        }, label: "no-tariff")
        write("no-tariff", noTariff)
        
        // The widest chip with a host name far longer than the fixtures': the actions
        // must not wrap and only the name may truncate.
        let longHost = try await livePoller(body: payload("sample-now") { json in
            json["busy"] = true
            json["ts"] = now
            var meta = json["meta"] as! [String: Any]
            meta["host"] = "research-gpu-server-with-a-long-name"
            json["meta"] = meta
            monthly(&json, idleCost: 10.41)
        }, label: "long-host")
        write("long-host", longHost)
        write("gpu-server", try await livePoller(body: payload("sample-now") { json in
            json["busy"] = true
            json["ts"] = now
            var meta = json["meta"] as! [String: Any]
            meta["host"] = "gpu-server"
            json["meta"] = meta
            monthly(&json, idleCost: 10.41)
        }, label: "gpu-server"))

        // "NOT AUTHORISED", the longest chip: the server starts refusing the token.
        let refused = try await livePoller(body: payload("sample-now") { json in
            var meta = json["meta"] as! [String: Any]
            meta["host"] = "gpu-server"
            json["meta"] = meta
        }, label: "not-authorised")
        StubURLProtocol.status = 401
        StubURLProtocol.body = Data(#"{"error": "unauthorized"}"#.utf8)
        refused.start()
        let refusedBy = Date().addingTimeInterval(10)
        while Date() < refusedBy, refused.state != .unauthorized {
            try await Task.sleep(nanoseconds: 100_000_000)
        }
        refused.stop()
        write("not-authorised", refused)

        // Unreachable with a remembered MAC: serve once, then fail until it gives up.
        defaults.set("aa:bb:cc:dd:ee:ff", forKey: "mac.stub.invalid")
        let down = try await livePoller(body: payload("sample-now") { monthly(&$0, idleCost: 10.41) }, label: "unreachable")
        StubURLProtocol.status = 500
        StubURLProtocol.body = Data(#"{"error": "boom"}"#.utf8)
        down.start()
        let deadline = Date().addingTimeInterval(25)
        while Date() < deadline {
            if case .unreachable = down.state { break }
            try await Task.sleep(nanoseconds: 100_000_000)
        }
        down.stop()
        write("unreachable", down)

        let settingsImage = render(SettingsPanelView(settings: settings, plug: PlugController(settings: settings)) {}.frame(width: 336).padding(12)
            .background(Palette.ground), appearance: .darkAqua, scale: 2)
        try? png(from: settingsImage).write(to: directory.appendingPathComponent("settings-dark.png"))
    }

    /// The plug controls: the banner in each phase and the Smart plug settings.
    func testWritesPlugSnapshots() throws {
        let directory = URL(fileURLWithPath: "/tmp/claude-popover", isDirectory: true)
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defaults.set(true, forKey: "plug.enabled")
        defaults.set("http://192.168.1.50", forKey: "plug.url")
        defaults.set("admin", forKey: "plug.username")
        let settings = AppSettings(defaults: defaults, store: FakeStore())
        let host = "gpu-server"
        defaults.set("http://\(host):8787", forKey: "serverURL")
        defaults.removeObject(forKey: "servers")   // migrate again from the key just set
        let withHost = AppSettings(defaults: defaults, store: FakeStore())

        let phases: [(String, ConnectionState, PlugController.Phase)] = [
            ("idle", .unreachable("The request timed out."), .idle),
            ("cutting", .unreachable("The request timed out."), .restoring),
            ("waiting", .unreachable("The request timed out."), .waiting(host: host)),
            ("back", .live, .back(host: host)),
            ("refused", .unreachable("The request timed out."),
             .refused("The plug reports 87 W: the machine looks on. Use Force restart if it has frozen.")),
            ("stuck-off", .unreachable("The request timed out."),
             .stuckOff("THE PLUG IS STILL OFF. Switching it on failed 4 times (The request timed out.). Switch it on from the plug's own app or button.")),
            ("no-answer", .unreachable("The request timed out."), .noAnswer),
        ]
        for (name, state, phase) in phases {
            let plug = PlugController(settings: withHost)
            plug.phase = phase
            for (mode, appearance) in [("light", NSAppearance.Name.aqua), ("dark", NSAppearance.Name.darkAqua)] {
                let view = StatusBanner(plug: plug, state: state, host: host, mac: "aa:bb:cc:dd:ee:ff",
                                        onRetry: {}, onSettings: {})
                    .frame(width: 464).padding(12).background(Palette.ground)
                let image = render(view, appearance: appearance, scale: 2)
                XCTAssertGreaterThan(distinctColours(in: image), 8)
                try png(from: image).write(to: directory.appendingPathComponent("plug-banner-\(name)-\(mode).png"))
            }
        }

        for (mode, appearance) in [("light", NSAppearance.Name.aqua), ("dark", NSAppearance.Name.darkAqua)] {
            let plug = PlugController(settings: settings)
            let view = SettingsPanelView(settings: settings, plug: plug) {}.frame(width: 336).padding(12)
                .background(Palette.ground)
            let image = render(view, appearance: appearance, scale: 2)
            XCTAssertGreaterThan(distinctColours(in: image), 8)
            try png(from: image).write(to: directory.appendingPathComponent("plug-settings-\(mode).png"))
        }
    }

    /// Emergency controls: the guard banner in each state, the processes list and the
    /// power-off section of Settings.
    func testWritesControlSnapshots() async throws {
        let directory = URL(fileURLWithPath: "/tmp/claude-popover", isDirectory: true)
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defaults.set("http://gpu-server:8787", forKey: "serverURL")
        let settings = AppSettings(defaults: defaults, store: FakeStore())
        let now = Date().timeIntervalSince1970
        let reason = "the wall draw at 457 W for 66 s (limit 150 W)"

        func guardBlock(_ state: String, next: Double?, reason: String?) -> [String: Any] {
            ["limits": ["gpu_temp_c": NSNull(), "cpu_temp_c": NSNull(), "power_w": 150.0],
             "action": "poweroff", "state": state, "since": now - 30,
             "next_step_in_s": next ?? NSNull(), "reason": reason ?? NSNull()]
        }
        func controlled(ready: String = "yes", _ block: [String: Any]) throws -> Data {
            try payload("sample-now") { json in
                json["busy"] = true
                json["ts"] = now
                var meta = json["meta"] as! [String: Any]
                meta["host"] = "gpu-server"
                json["meta"] = meta
                monthly(&json, idleCost: 10.41)
                json["control"] = ["stop": true, "poweroff": true, "poweroff_ready": ready]
                json["guard"] = block
            }
        }
        func write(_ name: String, _ view: some View, width: CGFloat = 464) {
            for (mode, appearance) in [("light", NSAppearance.Name.aqua), ("dark", NSAppearance.Name.darkAqua)] {
                let framed = view.frame(width: width).padding(12).background(Palette.ground)
                let image = render(framed, appearance: appearance, scale: 2)
                XCTAssertGreaterThan(distinctColours(in: image), 8, "\(name)-\(mode) blank")
                try? png(from: image).write(to: directory.appendingPathComponent("control-\(name)-\(mode).png"))
            }
        }

        // Normal state: the Processes entry must not crowd the header.
        let normal = try await livePoller(body: controlled(guardBlock("ok", next: nil, reason: nil)), label: "ctl-normal")
        write("normal", PopoverView(poller: normal, settings: settings))

        let states: [(String, [String: Any])] = [
            ("counting", guardBlock("ok", next: 26, reason: reason)),
            ("warned", guardBlock("warned", next: 90, reason: reason)),
            ("stopped", guardBlock("stopped", next: 26, reason: reason)),
            ("powering-off", guardBlock("powering_off", next: nil, reason: reason)),
            ("no-reason", guardBlock("stopped", next: nil, reason: nil)),
        ]
        for (name, block) in states {
            let poller = try await livePoller(body: controlled(block), label: name)
            write("guard-\(name)", PopoverView(poller: poller, settings: settings))
        }

        // Processes
        let listBody = #"""
        {"processes":[
         {"pid":662457,"start":1,"user":"u","name":"python","cmd":"python train.py","on_gpu":true,"gpu_mem_mib":18227.0,"cpu_pct":102.0,"stoppable":true,"why_not":null},
         {"pid":4021,"start":2,"user":"u","name":"python","cmd":null,"on_gpu":true,"gpu_mem_mib":1056.0,"cpu_pct":3.0,"stoppable":true,"why_not":null},
         {"pid":812,"start":3,"user":"root","name":"Xorg","cmd":null,"on_gpu":false,"gpu_mem_mib":null,"cpu_pct":4.5,"stoppable":false,"why_not":"it belongs to another user"}],
         "window_s":0.5,"control":{"stop":true}}
        """#
        PlugStub.reset()
        PlugStub.handler = { _ in (200, listBody) }
        let ctl = ControlController(settings: settings, session: PlugStub.session())
        await ctl.refresh()
        XCTAssertEqual(ctl.processes.count, 3)
        write("processes", ProcessesView(control: ctl, host: "gpu-server") {})

        PlugStub.handler = { r in
            r.httpMethod == "POST" ? (200, #"{"pid":662457,"signal":"TERM","gone":false}"#) : (200, listBody)
        }
        let slow = ControlController(settings: settings, session: PlugStub.session(),
                                     sleep: { _ in try? await Task.sleep(nanoseconds: 30_000_000_000) },
                                     confirm: { _ in true })
        await slow.refresh()
        await slow.stop(slow.processes[0], host: "gpu-server")
        write("processes-force", ProcessesView(control: slow, host: "gpu-server") {})

        // Settings
        func settingsView(ready: String, phase: ControlController.PowerOffPhase = .idle) throws -> some View {
            let decoder = JSONDecoder()
            decoder.keyDecodingStrategy = .convertFromSnakeCase
            let snap = try decoder.decode(Snapshot.self, from: controlled(ready: ready, guardBlock("ok", next: nil, reason: nil)))
            let c = ControlController(settings: settings, session: PlugStub.session())
            c.powerOffPhase = phase
            return SettingsPanelView(settings: settings, plug: PlugController(settings: settings), control: c, snapshot: snap) {}
        }
        write("settings-ready", try settingsView(ready: "yes"), width: 336)
        write("settings-challenge", try settingsView(ready: "challenge"), width: 336)
        write("settings-countdown", try settingsView(ready: "yes", phase: .countdown(host: "gpu-server", seconds: 4)), width: 336)
        write("settings-failed", try settingsView(ready: "yes", phase: .failed("power off is not configured")), width: 336)
    }

    // MARK: - Helpers

    /// A fixture's JSON after `edit`, as the body the stub server returns.
    private func payload(_ fixture: String, edit: (inout [String: Any]) -> Void) throws -> Data {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: fixture, withExtension: "json"))
        var json = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        edit(&json)
        return try JSONSerialization.data(withJSONObject: json)
    }

    private func monthly(_ json: inout [String: Any], idleCost: Double?) {
        var totals = json["totals"] as! [String: Any]
        var month = totals["month"] as! [String: Any]
        if let idleCost { month["idle_cost"] = idleCost }
        totals["month"] = month
        json["totals"] = totals
    }

    private func livePoller(serving fixture: String) async throws -> Poller {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: fixture, withExtension: "json"))
        return try await livePoller(body: Data(contentsOf: url), label: fixture)
    }

    private func livePoller(body: Data, label: String) async throws -> Poller {
        StubURLProtocol.status = 200
        StubURLProtocol.body = body

        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [StubURLProtocol.self]
        let poller = Poller(
            settings: AppSettings(defaults: defaults),
            session: URLSession(configuration: config)
        )

        let deadline = Date().addingTimeInterval(5)
        while Date() < deadline, poller.snapshot == nil {
            try await Task.sleep(nanoseconds: 50_000_000)
        }
        XCTAssertNotNil(poller.snapshot, "\(label) never produced a snapshot")
        poller.stop()
        return poller
    }

    private func render(_ view: some View, appearance: NSAppearance.Name, scale: Int = 1) -> NSImage {
        // The panel paints its own ground, so nothing sits behind it here.
        let hosting = NSHostingView(rootView: view)
        hosting.appearance = NSAppearance(named: appearance)
        hosting.frame = NSRect(origin: .zero, size: hosting.fittingSize)
        hosting.layoutSubtreeIfNeeded()

        let image = NSImage(size: hosting.bounds.size)
        let pixels = (Int(hosting.bounds.width) * scale, Int(hosting.bounds.height) * scale)
        if let rep = NSBitmapImageRep(
            bitmapDataPlanes: nil, pixelsWide: pixels.0, pixelsHigh: pixels.1,
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0
        ) {
            rep.size = hosting.bounds.size
            hosting.cacheDisplay(in: hosting.bounds, to: rep)
            image.addRepresentation(rep)
        }
        return image
    }

    private func png(from image: NSImage) throws -> Data {
        let rep = try XCTUnwrap(image.representations.first as? NSBitmapImageRep)
        return try XCTUnwrap(rep.representation(using: .png, properties: [:]))
    }

    /// A blank render collapses to one or two colours; a real one has many.
    private func distinctColours(in image: NSImage) -> Int {
        guard let rep = image.representations.first as? NSBitmapImageRep else { return 0 }
        var seen = Set<UInt32>()
        for x in stride(from: 0, to: rep.pixelsWide, by: 4) {
            for y in stride(from: 0, to: rep.pixelsHigh, by: 4) {
                guard let colour = rep.colorAt(x: x, y: y) else { continue }
                let packed = UInt32(colour.redComponent * 255) << 16
                    | UInt32(colour.greenComponent * 255) << 8
                    | UInt32(colour.blueComponent * 255)
                seen.insert(packed)
            }
        }
        return seen.count
    }
}
