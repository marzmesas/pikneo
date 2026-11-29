import Foundation

enum MenuBarFormat: String, CaseIterable, Identifiable {
    case watts, cost, both

    var id: String { rawValue }

    var label: String {
        switch self {
        case .watts: return "Watts"
        case .cost:  return "Cost per hour"
        case .both:  return "Both"
        }
    }
}

extension Notification.Name {
    /// Posted when the server URL or token changes, so the poller can retry at
    /// once instead of sitting out a backoff of up to 60 s.
    static let powermonSettingsChanged = Notification.Name("powermonSettingsChanged")
}

/// Preferences, backed by UserDefaults. The token is NOT here — see KeychainStore.
final class AppSettings: ObservableObject {
    static let shared = AppSettings()

    @Published var serverURLString: String {
        didSet {
            defaults.set(serverURLString, forKey: "serverURL")
            NotificationCenter.default.post(name: .powermonSettingsChanged, object: nil)
        }
    }
    @Published var format: MenuBarFormat {
        didSet { defaults.set(format.rawValue, forKey: "menuBarFormat") }
    }
    /// Seconds between polls while the popover is closed.
    @Published var refreshInterval: Double {
        didSet { defaults.set(refreshInterval, forKey: "refreshInterval") }
    }
    @Published var notifyOnAlert: Bool {
        didSet { defaults.set(notifyOnAlert, forKey: "notifyOnAlert") }
    }

    private let defaults: UserDefaults
    private let store: TokenStore

    init(defaults: UserDefaults = .standard, store: TokenStore = SystemKeychain()) {
        self.defaults = defaults
        self.store = store
        serverURLString = defaults.string(forKey: "serverURL") ?? ""
        format = MenuBarFormat(rawValue: defaults.string(forKey: "menuBarFormat") ?? "") ?? .watts
        notifyOnAlert = defaults.object(forKey: "notifyOnAlert") as? Bool ?? true
        refreshInterval = defaults.double(forKey: "refreshInterval") == 0
            ? 5
            : defaults.double(forKey: "refreshInterval")
        // Before origin-keyed tokens, one entry per host belonged to the one
        // configured server. Remember which origin that was (first launch only)
        // so the migration hands the old token to it and to nothing else.
        if let url = serverURL, let host = url.host, let origin = Origin.key(url),
           defaults.string(forKey: "legacyTokenOrigin.\(host)") == nil {
            defaults.set(origin, forKey: "legacyTokenOrigin.\(host)")
        }
    }

    /// The one save path, shared by the Settings panel and pairing links. URL
    /// first: the token is stored under the origin of the current URL. A nil token
    /// leaves the stored one alone.
    func save(urlString: String, token newToken: String?) {
        if serverURLString != urlString { serverURLString = urlString }
        if let newToken, (token ?? "") != newToken { token = newToken }
    }

    var serverURL: URL? {
        let trimmed = serverURLString.trimmingCharacters(in: .whitespaces)
        guard !trimmed.isEmpty,
              let url = URL(string: trimmed),
              let scheme = url.scheme, scheme == "http" || scheme == "https",
              url.host != nil
        else { return nil }
        return url
    }

    /// The server's MAC, remembered per host: when it is asleep there is no
    /// snapshot to read it from.
    func rememberMac(_ mac: String?, host: String?) {
        guard let mac, let host else { return }
        defaults.set(mac, forKey: "mac.\(host)")
    }

    var knownMac: String? {
        serverURL?.host.flatMap { defaults.string(forKey: "mac.\($0)") }
    }

    /// Keychain account key: the origin the token belongs to.
    var tokenAccount: String { serverURL.flatMap(Origin.key) ?? "default" }

    /// Read the Keychain once per origin, not once per poll: every read by an
    /// ad-hoc-signed build can raise the macOS password prompt.
    private var tokenCache: (account: String, value: String?)?

    var token: String? {
        get {
            let account = tokenAccount
            if let tokenCache, tokenCache.account == account { return tokenCache.value }
            let value = serverURL.flatMap {
                loadToken(for: $0,
                          legacyOrigin: $0.host.flatMap { defaults.string(forKey: "legacyTokenOrigin.\($0)") },
                          store: store)
            }
            tokenCache = (account, value)
            return value
        }
        set {
            store.setToken(newValue, account: tokenAccount)
            tokenCache = (tokenAccount, newValue)
            NotificationCenter.default.post(name: .powermonSettingsChanged, object: nil)
        }
    }
}
