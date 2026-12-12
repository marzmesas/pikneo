import Foundation

/// Mirror of `GET /api/now`. Decoded with `.convertFromSnakeCase`.
///
/// Only the fields the UI renders are declared — `Codable` ignores the rest of
/// the payload (disk, net, session, totals.all, the non-`total` sparklines).
/// Adding one back is a single line; see the design doc §4 for the full schema.
///
/// Nullability follows the server exactly: a field is optional here only where
/// the server can send `null`. Those go null when hardware is absent or a sensor
/// read fails, and the UI must render them as "—", never as 0.
struct Snapshot: Codable, Sendable, Equatable {
    let ts: Double
    let power: Power
    let cpu: CPU
    let gpu: GPU
    let mem: Memory
    let busy: Bool
    /// Absent from servers older than the `[alerts]` section.
    let alert: Alert?
    /// Every alert active on the server. Absent from older servers.
    let alerts: [ActiveAlert]?
    /// The training run in progress, null between runs. Absent from older servers.
    let run: Run?
    /// What the owner may do from here. Absent from older servers.
    let control: Control?
    /// The server's temperature / power guard. Absent from older servers.
    let `guard`: Guard?
    let totals: Totals
    let spark: Spark
    let meta: Meta

    /// Everything is optional or a plain string, so an older server or a value
    /// this app has never heard of cannot break decoding.
    struct Control: Codable, Sendable, Equatable {
        let stop: Bool?
        let poweroff: Bool?
        /// "yes", "challenge", "no" or "unknown".
        let poweroffReady: String?

        var canStop: Bool { stop == true }
        var canPowerOff: Bool { poweroff == true }
    }

    struct Guard: Codable, Sendable, Equatable {
        struct Limits: Codable, Sendable, Equatable {
            let gpuTempC: Double?
            let cpuTempC: Double?
            let powerW: Double?
        }
        let limits: Limits?
        /// "notify", "stop" or "poweroff".
        let action: String?
        /// "ok", "warned", "stopped" or "powering_off"; anything else is shown as is.
        let state: String?
        let since: Double?
        /// Seconds until the next step, while the server is counting to it.
        let nextStepInS: Double?
        let reason: String?

        /// Something is, or is about to be, done about a hot or hungry machine.
        var isTripped: Bool { (state ?? "ok") != "ok" || nextStepInS != nil }
    }

    /// True while the guard has acted or is counting towards acting.
    var guardTripped: Bool { `guard`?.isTripped == true }

    /// The server's idle-draw alert: power above `alerts.idle_w` with the GPU idle.
    struct Alert: Codable, Sendable, Equatable {
        let active: Bool
    }

    struct ActiveAlert: Codable, Sendable, Equatable {
        let kind: String
        let message: String
        let since: Double?
    }

    struct Run: Codable, Sendable, Equatable {
        let id: Int
        let start: Double
        let seconds: Double
        let kwh: Double
        let cost: Double
        let name: String?
        let running: Bool
    }

    /// True for the legacy `alert` flag or any entry of `alerts`.
    var isAlerting: Bool { alert?.active == true || !(alerts ?? []).isEmpty || guardTripped }

    struct Power: Codable, Sendable, Equatable {
        let totalW: Double
        let cpuW: Double
        let gpuW: Double
        let costPerH: Double
        /// "rapl" = measured from the CPU's energy counter, "estimated" = a
        /// utilisation model accurate to about ±20 W.
        let source: String

        var isMeasured: Bool { source == "rapl" }

        /// What neither the GPU nor the CPU accounts for.
        var restW: Double { max(0, totalW - cpuW - gpuW) }
    }

    struct CPU: Codable, Sendable, Equatable {
        let temp: Double?
        /// Configured package power limit — the CPU meter's denominator.
        let maxW: Double
    }

    struct GPU: Codable, Sendable, Equatable {
        let present: Bool
        let temp: Double?
        let clockMhz: Double?
        let memUsed: Double?
        let memTotal: Double?
        /// Power limit — the GPU meter's denominator.
        let limitW: Double?
        /// True when this sample's GPU read failed. Distinct from "0 watts".
        let error: Bool
        let procs: [Proc]

        struct Proc: Codable, Sendable, Equatable, Identifiable {
            let pid: String
            let name: String
            let memMib: Double?

            var id: String { pid }
        }
    }

    struct Memory: Codable, Sendable, Equatable {
        let totalGib: Double
        let usedGib: Double
    }

    struct Totals: Codable, Sendable, Equatable {
        let today: Period
        let month: Period
        /// Absent from older servers.
        let all: Period?

        struct Period: Codable, Sendable, Equatable {
            let kwh: Double
            let cost: Double
            /// Present on `month` only.
            ///
            /// Capital D is not a typo: `.convertFromSnakeCase` capitalises each
            /// component, and `"30d".capitalized` is `"30D"`, so
            /// `projected_30d_kwh` becomes `projected30DKwh`.
            let projected30DKwh: Double?
            let projected30DCost: Double?
            /// Cost while powered on but not working. Present on `month` only,
            /// and only from newer servers.
            let idleCost: Double?
            /// Energy while powered on but not working, and the highest draw
            /// seen in the period. Older servers omit them.
            let idleKwh: Double?
            let peakW: Double?
        }
    }

    struct Spark: Codable, Sendable, Equatable {
        /// ~90 points, oldest to newest, roughly the last 3 minutes.
        let total: [Double]
    }

    struct Meta: Codable, Sendable, Equatable {
        let symbol: String
        let host: String
        let uptimeS: Double
        /// Server sample period in seconds — polling faster than this only
        /// returns duplicates.
        let interval: Double
        /// NIC address for Wake-on-LAN. Absent from older servers.
        let mac: String?
        /// Tariff mode; "none" means the server has no price, so no costs.
        let mode: String?

        var hasTariff: Bool { mode != "none" }
    }
}

/// Mirror of `GET /healthz`. `ok` is false when the HTTP server is alive but
/// the sampler has not produced a sample in over 30 s.
struct Health: Codable, Sendable, Equatable {
    let ok: Bool
    let lastSampleAgeS: Double
}

/// Mirror of `GET /api/processes`.
struct ProcessList: Codable, Sendable, Equatable {
    let processes: [Entry]
    let windowS: Double?
    let control: Snapshot.Control?

    struct Entry: Codable, Sendable, Equatable, Identifiable {
        let pid: Int
        /// The server's start token: sent back so a reused pid is never stopped.
        let start: Int
        let user: String?
        let name: String
        let cmd: String?
        let onGpu: Bool?
        let gpuMemMib: Double?
        let cpuPct: Double?
        let stoppable: Bool
        let whyNot: String?

        var id: String { "\(pid)-\(start)" }
    }
}

/// Answer of `POST /api/processes/<pid>/stop`.
struct StopResult: Codable, Sendable, Equatable {
    let pid: Int?
    let signal: String?
    let gone: Bool?
    let demo: Bool?
}

/// Answer of `POST /api/power/off`.
struct PowerOffResult: Codable, Sendable, Equatable {
    let poweringOff: Bool?
    let inS: Double?
    let demo: Bool?
}
