import AppKit
import Foundation

/// `pikneo://pair?url=<server base URL>&token=<token>` — the link the server's
/// dashboard offers. `powermon://pair?...`, from a server not yet updated since
/// the rename to Pikneo, is accepted too (compatibility; can go in a later release). Parsing and the confirmation text are pure so they can be
/// tested; only `PairingHandler` touches AppKit.
struct PairingLink: Equatable {
    let serverURL: String   // normalised: no trailing slash
    let token: String?
}

enum PairingError: Error, Equatable {
    case wrongScheme, wrongHost, missingURL, badURL(String), badToken(String)

    var reason: String {
        switch self {
        case .wrongScheme: return "This is not a pikneo:// link."
        case .wrongHost: return "This link is not a pairing link."
        case .missingURL: return "The link has no server URL."
        case .badURL(let why): return "The server URL is not acceptable: \(why)."
        case .badToken(let why): return "The token is not acceptable: \(why)."
        }
    }
}

enum PairingParser {
    static func parse(_ link: URL) -> Result<PairingLink, PairingError> {
        guard ["pikneo", "powermon"].contains(link.scheme?.lowercased() ?? "") else { return .failure(.wrongScheme) }
        guard link.host?.lowercased() == "pair" else { return .failure(.wrongHost) }
        let items = URLComponents(url: link, resolvingAgainstBaseURL: false)?.queryItems ?? []
        guard let raw = items.first(where: { $0.name == "url" })?.value, !raw.isEmpty else {
            return .failure(.missingURL)
        }

        // URLComponents percent-decodes queryItems already.
        guard let parts = URLComponents(string: raw), let scheme = parts.scheme?.lowercased(),
              scheme == "http" || scheme == "https" else {
            return .failure(.badURL("only http and https are allowed"))
        }
        guard let host = parts.host, !host.isEmpty else { return .failure(.badURL("no host")) }
        guard parts.user == nil, parts.password == nil else {
            return .failure(.badURL("credentials are not allowed"))
        }
        guard parts.fragment == nil else { return .failure(.badURL("no fragment allowed")) }

        var normalised = "\(scheme)://\(host.contains(":") ? "[\(host)]" : host)"
        if let port = parts.port { normalised += ":\(port)" }
        normalised += parts.percentEncodedPath
        while normalised.hasSuffix("/") { normalised.removeLast() }

        var token: String?
        if let value = items.first(where: { $0.name == "token" })?.value {
            if value.isEmpty { return .failure(.badToken("empty")) }
            if value.count > 256 { return .failure(.badToken("longer than 256 characters")) }
            let bad = CharacterSet.whitespacesAndNewlines.union(.controlCharacters)
            if value.unicodeScalars.contains(where: bad.contains) {
                return .failure(.badToken("contains whitespace or control characters"))
            }
            token = value
        }
        return .success(PairingLink(serverURL: normalised, token: token))
    }
}

struct PairingPrompt: Equatable {
    let title: String
    let message: String
}

/// What the confirmation says. Shows the server in full, whether a token comes
/// with it (never the token), and which server is being replaced.
func pairingPrompt(for link: PairingLink, current: URL?) -> PairingPrompt {
    var message = "Server: \(link.serverURL)\n"
    message += link.token == nil ? "No token is included." : "A token is included."
    if let current {
        var existing = current.absoluteString
        while existing.hasSuffix("/") { existing.removeLast() }
        message += existing == link.serverURL
            ? "\n\nThe app already uses this server."
            : "\n\nThis replaces the server the app uses now: \(existing)"
    }
    message += "\n\nOnly connect if you started this from your own server's dashboard."
    return PairingPrompt(title: "Connect Pikneo to this server?", message: message)
}

/// Thin AppKit layer. A menu-bar-only app has no scene that reliably receives
/// URL opens, so this is wired through NSApplicationDelegate.
final class PairingAppDelegate: NSObject, NSApplicationDelegate {
    private var presenting = false

    func application(_ application: NSApplication, open urls: [URL]) {
        guard !presenting, let url = urls.first else { return }
        presenting = true
        defer { presenting = false }
        NSApp.activate(ignoringOtherApps: true)

        let alert = NSAlert()
        switch PairingParser.parse(url) {
        case .failure(let error):
            alert.messageText = "Can't use this link"
            alert.informativeText = error.reason
            alert.addButton(withTitle: "OK")
            alert.runModal()
        case .success(let link):
            let settings = AppSettings.shared
            let prompt = pairingPrompt(for: link, current: settings.isMulti ? nil : settings.serverURL)
            alert.messageText = prompt.title
            alert.informativeText = prompt.message
            alert.addButton(withTitle: "Cancel")   // first button = default
            alert.addButton(withTitle: "Connect")
            guard alert.runModal() == .alertSecondButtonReturn else { return }
            // The settings change notification restarts the poller at once.
            settings.pair(urlString: link.serverURL, token: link.token)
        }
    }
}
