import Foundation

enum ClientError: LocalizedError, Equatable {
    case unauthorized
    case badStatus(Int)
    case transport(String)
    case decoding(String)
    case redirected

    var errorDescription: String? {
        switch self {
        case .unauthorized:        return "Token rejected"
        case .badStatus(let code): return "Server returned HTTP \(code)"
        case .transport(let why):  return why
        case .decoding(let why):   return "Unexpected response: \(why)"
        case .redirected:          return "The server redirected to another address"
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

private final class RedirectGuard: NSObject, URLSessionTaskDelegate {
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

    private func get<T: Decodable>(_ path: String) async throws -> T {
        var request = URLRequest(url: baseURL.appendingPathComponent(path))
        request.timeoutInterval = 5
        request.cachePolicy = .reloadIgnoringLocalCacheData
        if let token, !token.isEmpty {
            request.setValue(token, forHTTPHeaderField: "X-Pikneo-Token")
            // The name from before the rename, so a server not yet updated
            // accepts it too (compatibility; can go in a later release).
            request.setValue(token, forHTTPHeaderField: "X-Powermon-Token")
        }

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
        // Map 401 before decoding: the body is {"error": …}, not a Snapshot.
        guard http.statusCode != 401 else { throw ClientError.unauthorized }
        guard (200..<300).contains(http.statusCode) else {
            throw ClientError.badStatus(http.statusCode)
        }

        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        do {
            return try decoder.decode(T.self, from: data)
        } catch {
            throw ClientError.decoding(error.localizedDescription)
        }
    }
}
