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
    static let pikneoSettingsChanged = Notification.Name("pikneoSettingsChanged")
}

/// Preferences, backed by UserDefaults. The token is NOT here — see KeychainStore.
final class AppSettings: ObservableObject {
    static let shared = AppSettings()

    @Published var serverURLString: String {
        didSet {
            defaults.set(serverURLString, forKey: "serverURL")
            NotificationCenter.default.post(name: .pikneoSettingsChanged, object: nil)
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

    // Smart plug (see PlugClient). Non-secret values only: the plug's password or
    // access token is in the Keychain, keyed by the plug's origin.
    @Published var plugEnabled: Bool {
        didSet { defaults.set(plugEnabled, forKey: "plug.enabled") }
    }
    @Published var plugKind: PlugKind {
        didSet { defaults.set(plugKind.rawValue, forKey: "plug.kind") }
    }
    @Published var plugURLString: String {
        didSet { defaults.set(plugURLString, forKey: "plug.url") }
    }
    @Published var plugSwitchId: Int {
        didSet { defaults.set(plugSwitchId, forKey: "plug.switchId") }
    }
    @Published var plugEntity: String {
        didSet { defaults.set(plugEntity, forKey: "plug.entity") }
    }
    @Published var plugSensor: String {
        didSet { defaults.set(plugSensor, forKey: "plug.sensor") }
    }
    @Published var plugUsername: String {
        didSet { defaults.set(plugUsername, forKey: "plug.username") }
    }
    /// "Power on" refuses when the plug reads more than this: a machine that is
    /// off draws a few watts.
    @Published var plugMaxDrawW: Double {
        didSet { defaults.set(plugMaxDrawW, forKey: "plug.maxDrawW") }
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
        plugEnabled = defaults.bool(forKey: "plug.enabled")
        plugKind = PlugKind(rawValue: defaults.string(forKey: "plug.kind") ?? "") ?? .shellyGen2
        plugURLString = defaults.string(forKey: "plug.url") ?? ""
        plugSwitchId = defaults.integer(forKey: "plug.switchId")
        plugEntity = defaults.string(forKey: "plug.entity") ?? ""
        plugSensor = defaults.string(forKey: "plug.sensor") ?? ""
        plugUsername = defaults.string(forKey: "plug.username") ?? ""
        plugMaxDrawW = defaults.object(forKey: "plug.maxDrawW") as? Double ?? 20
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
            NotificationCenter.default.post(name: .pikneoSettingsChanged, object: nil)
        }
    }

    // MARK: - Smart plug

    var plugURL: URL? { PlugConfig.validURL(plugURLString) }

    /// Keychain account of the plug's secret: its origin, with a prefix so it can
    /// never be mistaken for the server token of the same origin.
    func plugSecretAccount(for url: URL, kind: PlugKind) -> String? {
        Origin.key(url).map { (kind == .homeAssistant ? "plug-token:" : "plug-password:") + $0 }
    }

    /// Read from the Keychain only when asked, never at launch.
    var plugSecret: String? {
        get { plugURL.flatMap { plugSecretAccount(for: $0, kind: plugKind) }.flatMap(store.token) }
        set { if let account = plugURL.flatMap({ plugSecretAccount(for: $0, kind: plugKind) }) {
            store.setToken(newValue, account: account) } }
    }

    /// URL first, then the secret, which is stored under that URL's origin.
    func savePlug(urlString: String, secret: String?) {
        if plugURLString != urlString { plugURLString = urlString }
        if let secret, (plugSecret ?? "") != secret { plugSecret = secret }
    }

    /// Enabled and complete enough to act on. Does not touch the Keychain.
    var plugIsConfigured: Bool { plugEnabled && makePlugConfig(urlString: plugURLString, secret: nil) != nil }

    func plugConfig() -> PlugConfig? {
        plugIsConfigured ? makePlugConfig(urlString: plugURLString, secret: plugSecret) : nil
    }

    /// From explicit values, so Test can use what is typed before it is saved.
    func makePlugConfig(urlString: String, secret: String?) -> PlugConfig? {
        guard let url = PlugConfig.validURL(urlString) else { return nil }
        if plugKind == .homeAssistant, !PlugConfig.isEntityID(plugEntity, domain: "switch") { return nil }
        return PlugConfig(kind: plugKind, baseURL: url, switchId: max(0, plugSwitchId),
                          entity: plugEntity, sensor: plugSensor,
                          username: plugUsername, secret: secret)
    }
}
