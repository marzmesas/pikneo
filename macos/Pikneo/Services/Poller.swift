import AppKit
import Foundation

/// Owns the polling loop and the only mutable state in the app. Views observe
/// this; the snapshot is replaced wholesale, never partially mutated.
@MainActor
final class Poller: ObservableObject {
    @Published private(set) var snapshot: Snapshot?
    @Published private(set) var state: ConnectionState = .connecting
    /// "All servers": one entry per configured server, in list order.
    @Published private(set) var fleet: [FleetEntry] = []

    /// Poll faster while the user is looking at the popover.
    var popoverIsOpen = false {
        didSet { if popoverIsOpen != oldValue { refreshNow() } }
    }

    private let settings: AppSettings
    private let session: URLSession
    private var task: Task<Void, Never>?
    private(set) var lastSuccess: Date?
    /// Server-side sample timestamp, and when we locally noticed it change.
    /// Comparing the server's clock to itself sidesteps clock skew entirely.
    private var lastServerTs: Double?
    private var lastServerTsChangedAt: Date?
    private var consecutiveFailures = 0
    /// What is being polled: "all", or the one server's id. A change of it drops
    /// everything learned from the previous server.
    private var pollKey: String
    /// Per server, in "All servers": the last answer, and when to try a dead one again.
    private var fleetLast: [UUID: (snapshot: Snapshot, at: Date)] = [:]
    private var fleetFailures: [UUID: Int] = [:]
    private var fleetNextTry: [UUID: Date] = [:]
    private var alertEdge = AlertEdgeDetector()
    private var guardEdge = GuardEdgeDetector()
    /// When the current snapshot arrived: the countdown runs from here.
    @Published private(set) var snapshotReceivedAt = Date()

    /// 5 s → 10 s → 30 s → 60 s. A server that is switched off should not mean a
    /// request every 5 s forever.
    private let backoff: [Double] = [5, 10, 30, 60]
    /// Server-side sampling is considered wedged past this, matching /healthz.
    private let stallThreshold: TimeInterval

    init(
        settings: AppSettings = .shared,
        session: URLSession = .shared,
        stallThreshold: TimeInterval = 30
    ) {
        self.settings = settings
        self.session = session
        self.stallThreshold = stallThreshold
        self.pollKey = Poller.key(settings)
        observeSleepWake()
        observeSettingsChanges()
        start()
    }

    /// True once the server has answered after `date` (used after a power cycle:
    /// an answer from before the cut does not count).
    func answered(since date: Date) -> Bool {
        state == .live && (lastSuccess.map { $0 > date } ?? false)
    }

    // MARK: - Loop

    private static func key(_ settings: AppSettings) -> String {
        settings.showsAll ? "all" : (settings.activeServer?.id.uuidString ?? "none")
    }

    func start() {
        task?.cancel()
        task = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                await self.tick()
                let delay = self.nextDelay()
                try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
            }
        }
    }

    func stop() {
        task?.cancel()
        task = nil
    }

    /// Fetch immediately rather than waiting out the current sleep.
    func refreshNow() {
        start()
    }

    private func nextDelay() -> Double {
        if settings.showsAll {
            let floor = fleetLast.values.map(\.snapshot.meta.interval).min() ?? 2
            return popoverIsOpen ? floor : max(settings.refreshInterval, floor)
        }
        if consecutiveFailures > 0 {
            return backoff[min(consecutiveFailures - 1, backoff.count - 1)]
        }
        // Faster than the server's own sample period only returns duplicates.
        let floor = snapshot?.meta.interval ?? 2
        return popoverIsOpen ? floor : max(settings.refreshInterval, floor)
    }

    private func tick() async {
        if settings.showsAll { return await tickAll() }
        guard let url = settings.serverURL else {
            state = .unreachable("No server URL set")
            return
        }

        let client = PikneoClient(baseURL: url, token: settings.token, session: session)
        do {
            let fresh = try await client.fetchNow()
            apply(fresh)
        } catch {
            fail(with: error)
        }
    }

    /// Every server on its own client and token, fetched concurrently: each request
    /// is bounded by the client's timeout, so a dead server delays only itself. A
    /// server that failed is left alone for a while (the same backoff as one server).
    private func tickAll() async {
        let now = Date()
        let due = settings.servers.compactMap { entry -> (id: UUID, client: PikneoClient)? in
            guard let url = entry.url, (fleetNextTry[entry.id] ?? .distantPast) <= now else { return nil }
            return (entry.id, PikneoClient(baseURL: url, token: settings.token(for: entry), session: session))
        }
        let results = await withTaskGroup(of: (UUID, Snapshot?).self) { group in
            for job in due { group.addTask { (job.id, try? await job.client.fetchNow()) } }
            var all: [(UUID, Snapshot?)] = []
            for await result in group { all.append(result) }
            return all
        }
        let done = Date()
        for (id, fresh) in results {
            if let fresh {
                fleetLast[id] = (fresh, done)
                fleetFailures[id] = 0
                fleetNextTry[id] = nil
                settings.rememberHostName(fresh.meta.host, for: id)
            } else {
                let failures = (fleetFailures[id] ?? 0) + 1
                fleetFailures[id] = failures
                fleetNextTry[id] = done.addingTimeInterval(backoff[min(failures - 1, backoff.count - 1)])
            }
        }
        // One dropped poll keeps the last value; a sustained outage is "unreachable".
        let grace = 3 * max(settings.refreshInterval, 2)
        fleet = settings.servers.filter { $0.url != nil }.map { entry in
            let last = fleetLast[entry.id].flatMap { done.timeIntervalSince($0.at) < grace ? $0.snapshot : nil }
            return FleetEntry(id: entry.id, name: settings.displayName(entry), snapshot: last)
        }
        if fleet.isEmpty {
            state = .unreachable("No server URL set")
        } else if fleet.contains(where: \.isReachable) {
            state = .live
        } else {
            state = .unreachable("No server answers")
        }
    }

    private func apply(_ fresh: Snapshot) {
        let now = Date()
        snapshot = fresh
        settings.rememberMac(fresh.meta.mac, host: settings.serverURL?.host)
        if let id = settings.activeServer?.id { settings.rememberHostName(fresh.meta.host, for: id) }
        lastSuccess = now
        consecutiveFailures = 0

        // Observe even when notifications are off, so turning them on later
        // doesn't announce an alert that has been active for hours.
        if let edge = alertEdge.observe(active: fresh.alert?.active ?? false),
           settings.notifyOnAlert {
            AlertNotifier.post(edge, snapshot: fresh)
        }

        snapshotReceivedAt = now
        if let state = guardEdge.observe(state: fresh.guard?.state), settings.notifyOnAlert {
            AlertNotifier.postGuard(state: state, snapshot: fresh)
        }

        if fresh.ts != lastServerTs {
            lastServerTs = fresh.ts
            lastServerTsChangedAt = now
            state = .live
        } else if let since = lastServerTsChangedAt,
                  now.timeIntervalSince(since) > stallThreshold {
            // Server answers, but it is handing back the same sample: the HTTP
            // thread is alive and the sampler is not.
            state = .samplerStalled
        } else {
            state = .live
        }
    }

    private func fail(with error: Error) {
        consecutiveFailures += 1

        if let clientError = error as? ClientError, clientError == .unauthorized {
            state = .unauthorized
            return
        }

        let reason = (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
        // One dropped poll dims the UI; a sustained outage blanks the number.
        if let last = lastSuccess,
           Date().timeIntervalSince(last) < 3 * max(settings.refreshInterval, 2) {
            state = .stale(since: last)
        } else {
            state = .unreachable(reason)
        }
    }

    /// A corrected URL or token should take effect now, not after the backoff.
    private func observeSettingsChanges() {
        NotificationCenter.default.addObserver(
            forName: .pikneoSettingsChanged, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self else { return }
                let key = Poller.key(self.settings)
                if key != self.pollKey { self.forgetEverything(); self.pollKey = key }
                self.consecutiveFailures = 0
                self.fleetNextTry = [:]
                self.state = .connecting
                self.start()
            }
        }
    }

    /// Another server (or "all") was selected: nothing of the old one may show.
    private func forgetEverything() {
        snapshot = nil
        fleet = []
        lastSuccess = nil
        lastServerTs = nil
        lastServerTsChangedAt = nil
        alertEdge = AlertEdgeDetector()
        guardEdge = GuardEdgeDetector()
        fleetLast = [:]
        fleetFailures = [:]
    }

    // MARK: - Sleep and wake

    private func observeSleepWake() {
        let center = NSWorkspace.shared.notificationCenter
        for name in [NSWorkspace.willSleepNotification, NSWorkspace.screensDidSleepNotification] {
            center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.stop() }
            }
        }
        for name in [NSWorkspace.didWakeNotification, NSWorkspace.screensDidWakeNotification] {
            center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated {
                    guard let self else { return }
                    // Don't show a value from before the lid closed.
                    self.state = .connecting
                    self.consecutiveFailures = 0
                    self.fleetNextTry = [:]
                    self.start()
                }
            }
        }
    }
}
