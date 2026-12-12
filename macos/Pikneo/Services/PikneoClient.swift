import Foundation

enum ClientError: LocalizedError, Equatable {
    case unauthorized
    case badStatus(Int)
    case transport(String)
    case decoding(String)
    case redirected
    /// A write the server refused, with its own `error` text (400/401/403/409).
    case rejected(status: Int, message: String)

    var errorDescription: String? {
        switch self {
        case .unauthorized:        return "Token rejected"
        case .badStatus(let code): return "Server returned HTTP \(code)"
        case .transport(let why):  return why
        case .decoding(let why):   return "Unexpected response: \(why)"
        case .redirected:          return "The server redirected to another address"
        case .rejected(_, let m):  return m
        }
    }
}

/// Never follow a redirect that leaves the origin (scheme + host + port): the
/// request carries the token in a header and URLSession would re-send it. Only
/// an identical origin passes, so http -> https and a port change are refused
/// too; the 3xx itself is then returned and reported as `.redirected`.
func redirectAllowed(from: URL, to: URL) -> Bool {
    guard let origin = Origin.key(from) else { return false }
    return origin == Origin.key(to)
}

final class RedirectGuard: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        guard let from = task.originalRequest?.url, let to = request.url,
              redirectAllowed(from: from, to: to)
        else { return completionHandler(nil) }
        completionHandler(request)
    }
}

/// One `URLSession` request per call, no shared mutable state.
final class PikneoClient {
    let baseURL: URL
    private let token: String?
    private let session: URLSession

    init(baseURL: URL, token: String?, session: URLSession = .shared) {
        self.baseURL = baseURL
        self.token = token
        self.session = session
    }

    func fetchNow() async throws -> Snapshot { try await get("api/now") }
    func fetchHealth() async throws -> Health { try await get("healthz") }
    func fetchProcesses() async throws -> ProcessList { try await get("api/processes") }

    func stopProcess(pid: Int, start: Int, force: Bool) async throws -> StopResult {
        try await post("api/processes/\(pid)/stop", StopBody(start: start, force: force))
    }

    /// `confirm` must be the machine's name exactly as `meta.host` reports it.
    func powerOff(confirm host: String) async throws -> PowerOffResult {
        try await post("api/power/off", PowerOffBody(confirm: host))
    }

    private struct Failure: Decodable { let error: String? }
    private struct StopBody: Encodable { let start: Int; let force: Bool }
    private struct PowerOffBody: Encodable { let confirm: String }

    private func authorised(_ path: String, timeout: TimeInterval) -> URLRequest {
        var request = URLRequest(url: baseURL.appendingPathComponent(path))
        request.timeoutInterval = timeout
        request.cachePolicy = .reloadIgnoringLocalCacheData
        if let token, !token.isEmpty {
            request.setValue(token, forHTTPHeaderField: "X-Pikneo-Token")
            // The name from before the rename, so a server not yet updated
            // accepts it too (compatibility; can go in a later release).
            request.setValue(token, forHTTPHeaderField: "X-Powermon-Token")
        }
        return request
    }

    /// Same origin and redirect rules as every request: the token is a header.
    private func perform(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request, delegate: RedirectGuard())
        } catch {
            throw ClientError.transport(error.localizedDescription)
        }
        guard let http = response as? HTTPURLResponse else {
            throw ClientError.transport("Not an HTTP response")
        }
        guard !(300..<400).contains(http.statusCode) else { throw ClientError.redirected }
        return (data, http)
    }

    private func decode<T: Decodable>(_ data: Data) throws -> T {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        do {
            return try decoder.decode(T.self, from: data)
        } catch {
            throw ClientError.decoding(error.localizedDescription)
        }
    }

    private func get<T: Decodable>(_ path: String) async throws -> T {
        let (data, http) = try await perform(authorised(path, timeout: 5))
        // Map 401 before decoding: the body is {"error": …}, not a Snapshot.
        guard http.statusCode != 401 else { throw ClientError.unauthorized }
        guard (200..<300).contains(http.statusCode) else {
            throw ClientError.badStatus(http.statusCode)
        }
        return try decode(data)
    }

    /// A write: the server's write guard wants exactly `application/json`, the
    /// write header and the token. Any refusal carries the server's own words.
    private func post<T: Decodable>(_ path: String, _ body: some Encodable) async throws -> T {
        var request = authorised(path, timeout: 8)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("1", forHTTPHeaderField: "X-Pikneo-Write")
        request.setValue("1", forHTTPHeaderField: "X-Powermon-Write")
        request.httpBody = try? JSONEncoder().encode(body)

        let (data, http) = try await perform(request)
        guard (200..<300).contains(http.statusCode) else {
            let said = (try? JSONDecoder().decode(Failure.self, from: data))?.error
            let fallback = http.statusCode == 401 ? "This needs an admin key" : "Server returned HTTP \(http.statusCode)"
            throw ClientError.rejected(status: http.statusCode, message: said ?? fallback)
        }
        return try decode(data)
    }
}
