import Foundation

enum PlugKind: String, Codable, CaseIterable, Identifiable {
    case shellyGen2, shellyGen1, tasmota, homeAssistant

    var id: String { rawValue }

    var label: String {
        switch self {
        case .shellyGen2:     return "Shelly (Gen2 and later)"
        case .shellyGen1:     return "Shelly (Gen1)"
        case .tasmota:        return "Tasmota"
        case .homeAssistant:  return "Home Assistant"
        }
    }
}

/// Everything needed to talk to one plug. `secret` is the Home Assistant access
/// token or the basic-auth password; it only ever goes into a request header and
/// is never part of a URL, a log line or an error message.
struct PlugConfig {
    var kind: PlugKind
    var baseURL: URL
    var switchId = 0
    /// Home Assistant: the switch entity (`switch.xxx`) and the optional power sensor.
    var entity = ""
    var sensor = ""
    var username = ""
    var secret: String?

    /// http or https, a host, no credentials in the URL (those belong in the fields).
    static func validURL(_ string: String) -> URL? {
        let trimmed = string.trimmingCharacters(in: .whitespaces)
        guard let url = URL(string: trimmed), let scheme = url.scheme?.lowercased(),
              scheme == "http" || scheme == "https",
              let host = url.host, !host.isEmpty, url.user == nil, url.password == nil
        else { return nil }
        return url
    }

    /// `domain.object_id`: also keeps a hand-typed id from steering the request path.
    static func isEntityID(_ id: String, domain: String) -> Bool {
        id.range(of: "^\(domain)\\.[a-z0-9_]+$", options: .regularExpression) != nil
    }
}

enum PlugError: LocalizedError, Equatable {
    case unauthorized
    case badStatus(Int)
    case transport(String)
    case redirected
    case noReading(String)

    var errorDescription: String? {
        switch self {
        case .unauthorized:        return "The plug rejected the login"
        case .badStatus(let code): return "The plug returned HTTP \(code)"
        case .transport(let why):  return why
        case .redirected:          return "The plug redirected to another address"
        case .noReading(let why):  return why
        }
    }
}

enum PlugOp { case on, off, readDraw }

/// One small request per call to the configured plug origin and nowhere else:
/// a redirect that leaves the origin is refused, like the server client does.
struct PlugClient {
    let config: PlugConfig
    let session: URLSession

    init(config: PlugConfig, session: URLSession = URLSession(configuration: .ephemeral)) {
        self.config = config
        self.session = session
    }

    func setOn(_ on: Bool) async throws { _ = try await send(on ? .on : .off) }

    /// Watts the plug reports.
    func readWatts() async throws -> Double {
        let data = try await send(.readDraw)
        guard let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw PlugError.noReading("The plug's answer was not understood")
        }
        let value: Any?
        switch config.kind {
        case .shellyGen2: value = json["apower"]
        case .shellyGen1:
            let meters = json["meters"] as? [[String: Any]] ?? []
            value = meters.indices.contains(config.switchId) ? meters[config.switchId]["power"] : nil
        case .tasmota:
            value = ((json["StatusSNS"] as? [String: Any])?["ENERGY"] as? [String: Any])?["Power"]
        case .homeAssistant: value = json["state"]
        }
        let watts = (value as? NSNumber)?.doubleValue ?? (value as? String).flatMap(Double.init)
        guard let watts, watts.isFinite, watts >= 0 else {
            throw PlugError.noReading("The plug reports no power reading")
        }
        return watts
    }

    // MARK: - Requests

    func request(_ op: PlugOp) throws -> URLRequest {
        let id = String(config.switchId)
        var method = "GET"
        var body: Data?
        let path: String
        var query: [URLQueryItem] = []
        let isOn = op == .on

        switch (config.kind, op) {
        case (.shellyGen2, .readDraw):
            path = "/rpc/Switch.GetStatus"; query = [.init(name: "id", value: id)]
        case (.shellyGen2, _):
            path = "/rpc/Switch.Set"
            query = [.init(name: "id", value: id), .init(name: "on", value: isOn ? "true" : "false")]
        case (.shellyGen1, .readDraw):
            path = "/status"
        case (.shellyGen1, _):
            path = "/relay/\(id)"; query = [.init(name: "turn", value: isOn ? "on" : "off")]
        case (.tasmota, .readDraw):
            path = "/cm"; query = [.init(name: "cmnd", value: "Status 10")]
        case (.tasmota, _):
            path = "/cm"; query = [.init(name: "cmnd", value: isOn ? "Power On" : "Power Off")]
        case (.homeAssistant, .readDraw):
            guard PlugConfig.isEntityID(config.sensor, domain: "sensor") else {
                throw PlugError.noReading("No power sensor is set for this plug")
            }
            path = "/api/states/\(config.sensor)"
        case (.homeAssistant, _):
            guard PlugConfig.isEntityID(config.entity, domain: "switch") else {
                throw PlugError.noReading("The switch entity must look like switch.name")
            }
            method = "POST"
            path = "/api/services/switch/turn_\(isOn ? "on" : "off")"
            body = try? JSONSerialization.data(withJSONObject: ["entity_id": config.entity])
        }

        guard var parts = URLComponents(url: config.baseURL, resolvingAgainstBaseURL: false) else {
            throw PlugError.transport("Invalid plug address")
        }
        parts.path = parts.path.trimmingCharacters(in: CharacterSet(charactersIn: "/")).isEmpty
            ? path : "/" + parts.path.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + path
        parts.queryItems = query.isEmpty ? nil : query
        guard let url = parts.url else { throw PlugError.transport("Invalid plug address") }

        var request = URLRequest(url: url)
        request.httpMethod = method
        request.timeoutInterval = 5
        request.cachePolicy = .reloadIgnoringLocalCacheData
        if let body {
            request.httpBody = body
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let secret = config.secret ?? ""
        if config.kind == .homeAssistant {
            if !secret.isEmpty { request.setValue("Bearer \(secret)", forHTTPHeaderField: "Authorization") }
        } else if !config.username.isEmpty {
            let login = Data("\(config.username):\(secret)".utf8).base64EncodedString()
            request.setValue("Basic \(login)", forHTTPHeaderField: "Authorization")
        }
        return request
    }

    private func send(_ op: PlugOp) async throws -> Data {
        let request = try request(op)
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request, delegate: RedirectGuard())
        } catch {
            throw PlugError.transport(error.localizedDescription)
        }
        guard let http = response as? HTTPURLResponse else {
            throw PlugError.transport("Not an HTTP response")
        }
        guard !(300..<400).contains(http.statusCode) else { throw PlugError.redirected }
        guard http.statusCode != 401, http.statusCode != 403 else { throw PlugError.unauthorized }
        guard (200..<300).contains(http.statusCode) else { throw PlugError.badStatus(http.statusCode) }
        // Tasmota answers 200 with a warning when it wants a login.
        if config.kind == .tasmota, String(decoding: data, as: UTF8.self).contains("\"WARNING\"") {
            throw PlugError.unauthorized
        }
        return data
    }
}

/// "4 W", "4.2 W", "312 W".
func plugWattsText(_ watts: Double) -> String {
    let text = watts < 10 ? String(format: "%.1f", watts) : String(format: "%.0f", watts)
    return (text.hasSuffix(".0") ? String(text.dropLast(2)) : text) + " W"
}
