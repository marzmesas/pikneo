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

/// One Pikneo server and the smart plug that powers its machine. The token is
/// not here: it is in the Keychain, keyed by the URL's origin.
struct ServerEntry: Codable, Equatable, Identifiable {
    var id = UUID()
    var urlString = ""
    var plugEnabled = false
    var plugKind = PlugKind.shellyGen2
    var plugURLString = ""
    var plugSwitchId = 0
    var plugEntity = ""
    var plugSensor = ""
    var plugUsername = ""
    /// "Power on" refuses when the plug reads more than this: a machine that is
    /// off draws a few watts.
    var plugMaxDrawW = 20.0

    var url: URL? {
        let trimmed = urlString.trimmingCharacters(in: .whitespaces)
        guard !trimmed.isEmpty,
              let url = URL(string: trimmed),
              let scheme = url.scheme, scheme == "http" || scheme == "https",
              url.host != nil
        else { return nil }
        return url
    }
}

enum ServerSelection: Equatable {
    case all
    case server(UUID)

    var stored: String {
        switch self {
        case .all: return "all"
        case .server(let id): return id.uuidString
        }
    }
    init(stored: String?) {
        self = stored.flatMap(UUID.init(uuidString:)).map(ServerSelection.server) ?? .all
    }
}

/// Preferences, backed by UserDefaults. Tokens are NOT here — see KeychainStore.
///
/// Several servers: `servers` is the list, `selection` the one the popover shows
/// (or all of them). The older single-server API (`serverURLString`, `token`,
/// `plug*`) is kept and acts on the *active* server, so the poller and the
/// controllers follow the selection without knowing about the list.
final class AppSettings: ObservableObject {
    static let shared = AppSettings()

    @Published var servers: [ServerEntry] {
        didSet {
            if let data = try? JSONEncoder().encode(servers) { defaults.set(data, forKey: "servers") }
            // Only a change of the list itself restarts the poller, not plug edits:
            // those are typed one keystroke at a time.
            if servers.map({ [$0.id.uuidString, $0.urlString] }) != oldValue.map({ [$0.id.uuidString, $0.urlString] }) {
                NotificationCenter.default.post(name: .pikneoSettingsChanged, object: nil)
            }
        }
    }
    @Published var selection: ServerSelection {
        didSet {
            guard selection != oldValue else { return }
            defaults.set(selection.stored, forKey: "selectedServer")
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

    private let defaults: UserDefaults
    private let store: TokenStore

    init(defaults: UserDefaults = .standard, store: TokenStore = SystemKeychain()) {
        self.defaults = defaults
        self.store = store
        format = MenuBarFormat(rawValue: defaults.string(forKey: "menuBarFormat") ?? "") ?? .watts
        notifyOnAlert = defaults.object(forKey: "notifyOnAlert") as? Bool ?? true
        refreshInterval = defaults.double(forKey: "refreshInterval") == 0
            ? 5
            : defaults.double(forKey: "refreshInterval")

        if let data = defaults.data(forKey: "servers"),
           let list = try? JSONDecoder().decode([ServerEntry].self, from: data) {
            servers = list
        } else {
            // First launch with the list: the one server of the single-server
            // versions becomes its first entry, plug settings included. Its
            // token is already in the Keychain under the same origin key.
            var list: [ServerEntry] = []
            if let legacy = defaults.string(forKey: "serverURL"), !legacy.isEmpty {
                var entry = ServerEntry()
                entry.urlString = legacy
                entry.plugEnabled = defaults.bool(forKey: "plug.enabled")
                entry.plugKind = PlugKind(rawValue: defaults.string(forKey: "plug.kind") ?? "") ?? .shellyGen2
                entry.plugURLString = defaults.string(forKey: "plug.url") ?? ""
                entry.plugSwitchId = defaults.integer(forKey: "plug.switchId")
                entry.plugEntity = defaults.string(forKey: "plug.entity") ?? ""
                entry.plugSensor = defaults.string(forKey: "plug.sensor") ?? ""
                entry.plugUsername = defaults.string(forKey: "plug.username") ?? ""
                entry.plugMaxDrawW = defaults.object(forKey: "plug.maxDrawW") as? Double ?? 20
                list = [entry]
                // Before origin-keyed tokens, one entry per host belonged to the
                // one configured server. Remember which origin that was so the
                // token migration hands the old token to it and to nothing else.
                if let url = entry.url, let host = url.host, let origin = Origin.key(url),
                   defaults.string(forKey: "legacyTokenOrigin.\(host)") == nil {
                    defaults.set(origin, forKey: "legacyTokenOrigin.\(host)")
                }
                if let data = try? JSONEncoder().encode(list) { defaults.set(data, forKey: "servers") }
            }
            servers = list
        }
        selection = ServerSelection(stored: defaults.string(forKey: "selectedServer"))
    }

    // MARK: - The list

    /// More than one server: the title is a picker and "All servers" exists.
    var isMulti: Bool { servers.count > 1 }

    /// The popover shows the combined view.
    var showsAll: Bool { isMulti && selection == .all }

    /// The server the popover, poller and controls act on: the selected one, or
    /// the first when the selection is gone, "all", or there is only one.
    var activeServer: ServerEntry? {
        if case .server(let id) = selection, let found = servers.first(where: { $0.id == id }) { return found }
        return servers.first
    }

    func server(_ id: UUID) -> ServerEntry? { servers.first { $0.id == id } }

    func update(_ id: UUID, _ change: (inout ServerEntry) -> Void) {
        guard let index = servers.firstIndex(where: { $0.id == id }) else { return }
        var copy = servers
        change(&copy[index])
        servers = copy
    }

    @discardableResult
    func addServer(urlString: String = "") -> UUID {
        var entry = ServerEntry()
        entry.urlString = urlString
        servers.append(entry)
        return entry.id
    }

    /// Forgets the server, its plug settings and its Keychain token (unless
    /// another entry uses the same origin).
    func removeServer(_ id: UUID) {
        guard let gone = server(id) else { return }
        servers.removeAll { $0.id == id }
        if let account = gone.url.flatMap(Origin.key),
           !servers.contains(where: { $0.url.flatMap(Origin.key) == account }) {
            store.setToken(nil, account: account)
            tokenCache[account] = nil
        }
        // The plug's password or token too, unless another server uses that plug.
        if let url = PlugConfig.validURL(gone.plugURLString),
           let account = plugSecretAccount(for: url, kind: gone.plugKind),
           !servers.contains(where: { entry in PlugConfig.validURL(entry.plugURLString)
               .flatMap { plugSecretAccount(for: $0, kind: entry.plugKind) } == account }) {
            store.setToken(nil, account: account)
        }
        if selection == .server(id) { selection = servers.count > 1 ? .all : (servers.first.map { .server($0.id) } ?? .all) }
    }

    /// Blank entries left behind by "Add server" are dropped, unless that is all there is.
    func pruneBlank() {
        let kept = servers.filter { $0.url != nil }
        if kept.count != servers.count, !kept.isEmpty { servers = kept }
    }

    /// What the picker and the rows call a server: its own host name once the
    /// poller has seen it, else the host of its URL.
    func displayName(_ entry: ServerEntry) -> String {
        defaults.string(forKey: "hostName.\(entry.id.uuidString)")
            ?? entry.url?.host ?? "New server"
    }

    func rememberHostName(_ name: String, for id: UUID) {
        if defaults.string(forKey: "hostName.\(id.uuidString)") != name {
            defaults.set(name, forKey: "hostName.\(id.uuidString)")
        }
    }

    /// Mutates the active server, creating one if the list is empty.
    private func mutateActive(_ change: (inout ServerEntry) -> Void) {
        if servers.isEmpty { selection = .server(addServer()) }
        if let id = activeServer?.id { update(id, change) }
    }

    // MARK: - Single-server API (acts on the active server)

    var serverURLString: String {
        get { activeServer?.urlString ?? "" }
        set { mutateActive { $0.urlString = newValue } }
    }

    var plugEnabled: Bool {
        get { activeServer?.plugEnabled ?? false }
        set { mutateActive { $0.plugEnabled = newValue } }
    }
    var plugKind: PlugKind {
        get { activeServer?.plugKind ?? .shellyGen2 }
        set { mutateActive { $0.plugKind = newValue } }
    }
    var plugURLString: String {
        get { activeServer?.plugURLString ?? "" }
        set { mutateActive { $0.plugURLString = newValue } }
    }
    var plugSwitchId: Int {
        get { activeServer?.plugSwitchId ?? 0 }
        set { mutateActive { $0.plugSwitchId = newValue } }
    }
    var plugEntity: String {
        get { activeServer?.plugEntity ?? "" }
        set { mutateActive { $0.plugEntity = newValue } }
    }
    var plugSensor: String {
        get { activeServer?.plugSensor ?? "" }
        set { mutateActive { $0.plugSensor = newValue } }
    }
    var plugUsername: String {
        get { activeServer?.plugUsername ?? "" }
        set { mutateActive { $0.plugUsername = newValue } }
    }
    var plugMaxDrawW: Double {
        get { activeServer?.plugMaxDrawW ?? 20 }
        set { mutateActive { $0.plugMaxDrawW = newValue } }
    }

    /// The one save path for the active server, shared by pairing links. URL
    /// first: the token is stored under the origin of the current URL. A nil token
    /// leaves the stored one alone.
    func save(urlString: String, token newToken: String?) {
        if serverURLString != urlString { serverURLString = urlString }
        if let newToken, (token ?? "") != newToken { token = newToken }
    }

    /// A pairing link: with several servers it adds one (or updates the one at
    /// that origin) instead of replacing the selected one.
    func pair(urlString: String, token newToken: String?) {
        guard isMulti else { return save(urlString: urlString, token: newToken) }
        let origin = URL(string: urlString).flatMap(Origin.key)
        let id = servers.first(where: { origin != nil && $0.url.flatMap(Origin.key) == origin })?.id
            ?? addServer(urlString: urlString)
        selection = .server(id)
        if let entry = server(id), let newToken, (token(for: entry) ?? "") != newToken {
            setToken(newToken, for: entry)
        }
    }

    var serverURL: URL? { activeServer?.url }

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
    func tokenAccount(for entry: ServerEntry) -> String { entry.url.flatMap(Origin.key) ?? "default" }
    var tokenAccount: String { activeServer.map(tokenAccount) ?? "default" }

    /// Read the Keychain once per origin, not once per poll: every read by an
    /// ad-hoc-signed build can raise the macOS password prompt.
    private var tokenCache: [String: String?] = [:]

    func token(for entry: ServerEntry) -> String? {
        let account = tokenAccount(for: entry)
        if let cached = tokenCache[account] { return cached }
        let value = entry.url.flatMap {
            loadToken(for: $0,
                      legacyOrigin: $0.host.flatMap { defaults.string(forKey: "legacyTokenOrigin.\($0)") },
                      store: store)
        }
        tokenCache[account] = value
        return value
    }

    func setToken(_ newValue: String?, for entry: ServerEntry) {
        let account = tokenAccount(for: entry)
        store.setToken(newValue, account: account)
        tokenCache[account] = newValue
        NotificationCenter.default.post(name: .pikneoSettingsChanged, object: nil)
    }

    var token: String? {
        get { activeServer.flatMap(token(for:)) }
        set {
            if servers.isEmpty { selection = .server(addServer()) }
            if let entry = activeServer { setToken(newValue, for: entry) }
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
    func plugSecret(for entry: ServerEntry) -> String? {
        PlugConfig.validURL(entry.plugURLString)
            .flatMap { plugSecretAccount(for: $0, kind: entry.plugKind) }.flatMap(store.token)
    }

    func setPlugSecret(_ secret: String?, for entry: ServerEntry) {
        if let url = PlugConfig.validURL(entry.plugURLString),
           let account = plugSecretAccount(for: url, kind: entry.plugKind) {
            store.setToken(secret, account: account)
        }
    }

    var plugSecret: String? {
        get { activeServer.flatMap(plugSecret(for:)) }
        set { if let entry = activeServer { setPlugSecret(newValue, for: entry) } }
    }

    /// URL first, then the secret, which is stored under that URL's origin.
    func savePlug(id: UUID, urlString: String, secret: String?) {
        update(id) { $0.plugURLString = urlString }
        if let entry = server(id), let secret, (plugSecret(for: entry) ?? "") != secret {
            setPlugSecret(secret, for: entry)
        }
    }

    func savePlug(urlString: String, secret: String?) {
        if let id = activeServer?.id { savePlug(id: id, urlString: urlString, secret: secret) }
    }

    /// Enabled and complete enough to act on. Does not touch the Keychain.
    func plugIsConfigured(_ entry: ServerEntry) -> Bool {
        entry.plugEnabled && makePlugConfig(entry, urlString: entry.plugURLString, secret: nil) != nil
    }
    var plugIsConfigured: Bool { activeServer.map(plugIsConfigured) ?? false }

    func plugConfig() -> PlugConfig? {
        guard let entry = activeServer, plugIsConfigured(entry) else { return nil }
        return makePlugConfig(entry, urlString: entry.plugURLString, secret: plugSecret(for: entry))
    }

    /// From explicit values, so Test can use what is typed before it is saved.
    func makePlugConfig(_ entry: ServerEntry, urlString: String, secret: String?) -> PlugConfig? {
        guard let url = PlugConfig.validURL(urlString) else { return nil }
        if entry.plugKind == .homeAssistant, !PlugConfig.isEntityID(entry.plugEntity, domain: "switch") { return nil }
        return PlugConfig(kind: entry.plugKind, baseURL: url, switchId: max(0, entry.plugSwitchId),
                          entity: entry.plugEntity, sensor: entry.plugSensor,
                          username: entry.plugUsername, secret: secret)
    }

    func makePlugConfig(urlString: String, secret: String?) -> PlugConfig? {
        makePlugConfig(activeServer ?? ServerEntry(), urlString: urlString, secret: secret)
    }
}
