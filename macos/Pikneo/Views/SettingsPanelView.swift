import ServiceManagement
import SwiftUI

/// Settings live inside the panel rather than in a window of their own: a menu
/// bar app has one surface, and a separate window either overlaps the panel or
/// opens somewhere unrelated to where you clicked.
struct SettingsPanelView: View {
    @ObservedObject var settings: AppSettings
    @ObservedObject var plug: PlugController
    @ObservedObject var control: ControlController
    /// Where the power-off button, the host name and the readiness come from.
    let snapshot: Snapshot?
    let onBack: () -> Void

    init(settings: AppSettings, plug: PlugController, control: ControlController? = nil,
         snapshot: Snapshot? = nil, onBack: @escaping () -> Void) {
        self.settings = settings
        self.plug = plug
        self.control = control ?? ControlController(settings: settings)
        self.snapshot = snapshot
        self.onBack = onBack
        let first = settings.activeServer
        _editingID = State(initialValue: first?.id)
        _plugURLDraft = State(initialValue: first?.plugURLString ?? "")
    }

    /// The server whose fields are shown: not necessarily the one the popover shows.
    @State private var editingID: UUID?
    private var entry: ServerEntry { editingID.flatMap(settings.server) ?? ServerEntry() }

    private func bind<T>(_ keyPath: WritableKeyPath<ServerEntry, T>) -> Binding<T> {
        Binding(get: { entry[keyPath: keyPath] },
                set: { value in if let id = editingID { settings.update(id) { $0[keyPath: keyPath] = value } } })
    }

    // Edited locally and committed on submit or on the way out. Writing on
    // every keystroke would restart the poller once per character.
    @State private var urlDraft = ""
    @State private var tokenDraft = ""

    @State private var plugURLDraft: String
    @State private var plugSecretDraft = ""
    @State private var plugTest: TestResult?
    @State private var plugTesting = false

    @State private var testResult: TestResult?
    @State private var testing = false
    @State private var launchAtLogin = SMAppService.mainApp.status == .enabled
    @State private var launchError: String?

    private enum TestResult: Equatable {
        case success(String)
        case failure(String)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            header
            Rectangle().fill(Palette.rule).frame(height: 1)

            serverList

            field("Server URL") {
                TextField("http://my-server:8787", text: $urlDraft)
                    .textFieldStyle(.roundedBorder)
                    .font(.mono(11))
                    .onSubmit(commit)
            }
            if !urlDraft.isEmpty, parsedURL == nil {
                note("Needs a full http:// URL with a host.", color: Palette.crit)
            }
            note("Or open the Connect link from the server's dashboard.", color: Palette.ink3)

            field("Token") {
                HStack(spacing: 4) {
                    SecureField("Only needed off-loopback", text: $tokenDraft)
                        .textFieldStyle(.roundedBorder)
                        .font(.mono(11))
                        .onSubmit(commit)
                    // Tokens get pasted, not typed — and this keeps working
                    // even if the panel is awkward about keyboard focus.
                    Button("Paste") {
                        if let clipboard = NSPasteboard.general.string(forType: .string) {
                            tokenDraft = clipboard.trimmingCharacters(in: .whitespacesAndNewlines)
                            commit()
                        }
                    }
                    .font(.mono(10))
                }
            }
            note("Stored in your Keychain.", color: Palette.ink3)

            testRow
            Rectangle().fill(Palette.rule).frame(height: 1)

            pickerRow("Menu bar") {
                Picker("", selection: $settings.format) {
                    ForEach(MenuBarFormat.allCases) { Text($0.label).tag($0) }
                }
            }
            pickerRow("Refresh") {
                Picker("", selection: $settings.refreshInterval) {
                    Text("2 s").tag(2.0)
                    Text("5 s").tag(5.0)
                    Text("10 s").tag(10.0)
                }
            }

            Toggle("Notify me about alerts", isOn: $settings.notifyOnAlert)
                .font(.mono(11))
                .toggleStyle(.switch)
                .controlSize(.mini)

            Toggle("Launch at login", isOn: $launchAtLogin)
                .font(.mono(11))
                .toggleStyle(.switch)
                .controlSize(.mini)
                .onChange(of: launchAtLogin) { setLaunchAtLogin($0) }
            if let launchError {
                note(launchError, color: Palette.crit)
            }

            Rectangle().fill(Palette.rule).frame(height: 1)
            plugSection
            powerOffSection
        }
        .onAppear { loadDrafts() }
        // A pairing link changes settings behind the drafts; pick that up so
        // leaving the panel does not write the old values back.
        .onReceive(NotificationCenter.default.publisher(for: .pikneoSettingsChanged)) { _ in
            if editingID.map({ settings.server($0) == nil }) ?? true { editingID = settings.activeServer?.id }
            urlDraft = entry.urlString
            tokenDraft = editingID == nil ? "" : (settings.token(for: entry) ?? "")
        }
        .onDisappear { commit(); settings.pruneBlank() }
    }

    private func loadDrafts() {
        urlDraft = entry.urlString
        tokenDraft = editingID == nil ? "" : (settings.token(for: entry) ?? "")
        plugURLDraft = entry.plugURLString
        // The Keychain is read only for someone who uses a plug.
        plugSecretDraft = entry.plugEnabled ? (settings.plugSecret(for: entry) ?? "") : ""
        testResult = nil
        plugTest = nil
    }

    private func edit(_ id: UUID?) {
        commit()
        editingID = id
        loadDrafts()
    }

    // MARK: - Servers

    private var serverList: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Servers").monoLabel()
            ForEach(settings.servers) { server in
                HStack(spacing: 6) {
                    Button { edit(server.id) } label: {
                        HStack(spacing: 6) {
                            Image(systemName: server.id == editingID ? "largecircle.fill.circle" : "circle")
                                .font(.system(size: 10))
                            Text(settings.displayName(server))
                                .font(.mono(11, server.id == editingID ? .bold : .regular))
                                .lineLimit(1)
                                .truncationMode(.middle)
                            Spacer(minLength: 0)
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(Palette.ink)
                    Button {
                        let wasEditing = server.id == editingID
                        settings.removeServer(server.id)
                        if wasEditing { editingID = settings.activeServer?.id; loadDrafts() }
                    } label: { Image(systemName: "trash").font(.system(size: 10)) }
                        .buttonStyle(.plain)
                        .foregroundStyle(Palette.ink3)
                        .help("Remove this server and its token")
                        .accessibilityLabel("Remove \(settings.displayName(server))")
                }
            }
            Button {
                commit()
                editingID = settings.addServer()
                loadDrafts()
            } label: {
                Label("Add server", systemImage: "plus").font(.mono(11))
            }
            .buttonStyle(TextButtonStyle())
        }
    }

    // MARK: - Pieces

    private var header: some View {
        HStack(spacing: 6) {
            Button {
                commit()
                onBack()
            } label: {
                HStack(spacing: 2) {
                    Image(systemName: "chevron.left")
                    Text("Back")
                }
                .font(.mono(11))
            }
            .buttonStyle(TextButtonStyle())
            .keyboardShortcut(.escape, modifiers: [])

            Spacer()
            Text("Settings")
                .font(.mono(13, .bold))
                .foregroundStyle(Palette.ink)
            Spacer()
            // Balances the back button so the title sits centred.
            Text("Back").font(.mono(11)).opacity(0)
        }
    }

    private func field(_ label: String, @ViewBuilder content: () -> some View) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(label)
                .monoLabel()
            content()
        }
    }

    private func note(_ text: String, color: Color) -> some View {
        Text(text)
            .font(.mono(10))
            .foregroundStyle(color)
            .fixedSize(horizontal: false, vertical: true)
    }

    private func pickerRow(_ label: String, @ViewBuilder content: () -> some View) -> some View {
        HStack {
            Text(label)
                .font(.mono(11))
                .foregroundStyle(Palette.ink2)
            Spacer()
            content()
                .labelsHidden()
                .font(.mono(11))
                .frame(width: 110)
        }
    }

    private var testRow: some View {
        HStack(spacing: 8) {
            Button(testing ? "Testing…" : "Test connection") { test() }
                .font(.mono(11))
                .disabled(testing || parsedURL == nil)

            switch testResult {
            case .success(let message):
                Label(message, systemImage: "checkmark.circle.fill")
                    .font(.mono(10))
                    .foregroundStyle(Palette.power)
                    .lineLimit(1)
            case .failure(let message):
                Label(message, systemImage: "xmark.circle.fill")
                    .font(.mono(10))
                    .foregroundStyle(Palette.crit)
                    .lineLimit(2)
            case nil:
                EmptyView()
            }
        }
    }

    // MARK: - Smart plug

    private var plugSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            Toggle("Smart plug", isOn: bind(\.plugEnabled))
                .font(.mono(11))
                .toggleStyle(.switch)
                .controlSize(.mini)
                .onChange(of: entry.plugEnabled) { on in
                    if on { plugSecretDraft = settings.plugSecret(for: entry) ?? "" }
                }
            if entry.plugEnabled {
                HStack {
                    Text("Type").font(.mono(11)).foregroundStyle(Palette.ink2)
                    Spacer()
                    Picker("", selection: bind(\.plugKind)) {
                        ForEach(PlugKind.allCases) { Text($0.label).tag($0) }
                    }
                    .labelsHidden()
                    .font(.mono(11))
                    .frame(width: 190)
                    .onChange(of: entry.plugKind) { _ in
                        plugSecretDraft = settings.plugSecret(for: entry) ?? ""
                        plugTest = nil
                    }
                }
                field("Address") {
                    TextField(entry.plugKind == .homeAssistant ? "https://ha.local:8123" : "http://192.168.1.50",
                              text: $plugURLDraft)
                        .textFieldStyle(.roundedBorder)
                        .font(.mono(11))
                        .onSubmit(commit)
                }
                if !plugURLDraft.isEmpty, PlugConfig.validURL(plugURLDraft) == nil {
                    note("Needs a full http:// or https:// address with a host, without a login in it.", color: Palette.crit)
                }
                if entry.plugKind == .homeAssistant {
                    field("Switch entity") {
                        TextField("switch.server_plug", text: bind(\.plugEntity))
                            .textFieldStyle(.roundedBorder).font(.mono(11))
                    }
                    if !entry.plugEntity.isEmpty, !PlugConfig.isEntityID(entry.plugEntity, domain: "switch") {
                        note("Must look like switch.name.", color: Palette.crit)
                    }
                    field("Power sensor (optional)") {
                        TextField("sensor.server_plug_power", text: bind(\.plugSensor))
                            .textFieldStyle(.roundedBorder).font(.mono(11))
                    }
                    field("Long-lived access token") {
                        SecureField("Home Assistant token", text: $plugSecretDraft)
                            .textFieldStyle(.roundedBorder).font(.mono(11))
                            .onSubmit(commit)
                    }
                } else {
                    if entry.plugKind != .tasmota {
                        HStack {
                            Text("Switch id").font(.mono(11)).foregroundStyle(Palette.ink2)
                            Spacer()
                            TextField("0", value: bind(\.plugSwitchId), format: .number)
                                .textFieldStyle(.roundedBorder).font(.mono(11))
                                .frame(width: 48)
                        }
                    }
                    HStack(spacing: 6) {
                        field("Username (optional)") {
                            TextField("", text: bind(\.plugUsername))
                                .textFieldStyle(.roundedBorder).font(.mono(11))
                        }
                        field("Password") {
                            SecureField("", text: $plugSecretDraft)
                                .textFieldStyle(.roundedBorder).font(.mono(11))
                                .onSubmit(commit)
                        }
                    }
                }
                HStack {
                    Text("Power on only below").font(.mono(11)).foregroundStyle(Palette.ink2)
                    Spacer()
                    TextField("20", value: bind(\.plugMaxDrawW), format: .number)
                        .textFieldStyle(.roundedBorder).font(.mono(11))
                        .frame(width: 48)
                    Text("W").font(.mono(11)).foregroundStyle(Palette.ink2)
                }
                note("The password or token is stored in your Keychain, under the plug's address.", color: Palette.ink3)

                HStack(spacing: 8) {
                    Button(plugTesting ? "Testing…" : "Test") { testPlug() }
                        .font(.mono(11))
                        .disabled(plugTesting || settings.makePlugConfig(entry, urlString: plugURLDraft, secret: nil) == nil)
                    // The plug controller acts on the server the popover shows.
                    Button("Force restart…") { Task { await plug.forceRestart() } }
                        .font(.mono(11))
                        .disabled(!settings.plugIsConfigured || plug.phase.isBusy
                                  || settings.showsAll || settings.activeServer?.id != editingID)
                    switch plugTest {
                    case .success(let message):
                        Label(message, systemImage: "checkmark.circle.fill")
                            .font(.mono(10)).foregroundStyle(Palette.power).lineLimit(1)
                    case .failure(let message):
                        Label(message, systemImage: "xmark.circle.fill")
                            .font(.mono(10)).foregroundStyle(Palette.crit).lineLimit(2)
                    case nil:
                        EmptyView()
                    }
                }
                if settings.showsAll || settings.activeServer?.id != editingID {
                    note("Force restart works on the server selected in the panel.", color: Palette.ink3)
                }
                PlugPhaseLine(plug: plug)
                note("Test only reads the plug's draw. Force restart cuts the power and restores it.", color: Palette.ink3)
                note("The Mac must be able to reach the plug's address. At home that is direct; away from home it needs a route to the home network that does not go through the server (another always-on device at home as a Tailscale subnet router, or a Home Assistant reachable remotely). The plug's own app is the fallback.",
                     color: Palette.ink3)
            }
        }
    }

    // MARK: - Power off

    @ViewBuilder
    private var powerOffSection: some View {
        if let snapshot, !settings.showsAll, snapshot.control?.canPowerOff == true {
            let host = snapshot.meta.host
            Rectangle().fill(Palette.rule).frame(height: 1)
            VStack(alignment: .leading, spacing: 6) {
                Button("Power off \(host)…") { Task { await control.powerOff(host: host) } }
                    .font(.mono(11))
                    .foregroundStyle(Palette.crit)
                    .disabled(control.powerOffPhase.isBusy)
                if let warning = PowerOffText.warning(snapshot.control?.poweroffReady) {
                    note(warning, color: Palette.warn)
                }
                PowerOffPhaseLine(control: control)
                note(PowerOffText.oneWay(wake: snapshot.meta.mac != nil, plug: settings.plugIsConfigured),
                     color: Palette.ink3)
            }
        }
    }

    private func testPlug() {
        guard let config = settings.makePlugConfig(
            entry, urlString: plugURLDraft,
            secret: plugSecretDraft.isEmpty ? nil : plugSecretDraft) else { return }
        plugTesting = true
        plugTest = nil
        Task {
            do {
                let watts = try await PlugClient(config: config).readWatts()
                plugTest = .success("Plug answers: \(plugWattsText(watts))")
            } catch {
                plugTest = .failure((error as? LocalizedError)?.errorDescription ?? error.localizedDescription)
            }
            plugTesting = false
        }
    }

    // MARK: - Actions

    /// Mirrors AppSettings.serverURL, but on the draft the user is editing.
    private var parsedURL: URL? {
        let trimmed = urlDraft.trimmingCharacters(in: .whitespaces)
        guard !trimmed.isEmpty,
              let url = URL(string: trimmed),
              let scheme = url.scheme, scheme == "http" || scheme == "https",
              url.host != nil
        else { return nil }
        return url
    }

    private func commit() {
        guard let id = editingID, settings.server(id) != nil else { return }
        // URL first: the token is stored under the origin of the current URL.
        settings.update(id) { $0.urlString = urlDraft }
        if let saved = settings.server(id), (settings.token(for: saved) ?? "") != tokenDraft {
            settings.setToken(tokenDraft, for: saved)
        }
        if entry.plugEnabled {
            settings.savePlug(id: id, urlString: plugURLDraft, secret: plugSecretDraft)
        } else {
            settings.update(id) { $0.plugURLString = plugURLDraft }
        }
    }

    private func test() {
        commit()
        guard let url = parsedURL else { return }
        testing = true
        testResult = nil

        Task {
            let client = PikneoClient(baseURL: url, token: tokenDraft.isEmpty ? nil : tokenDraft)
            do {
                let snapshot = try await client.fetchNow()
                testResult = .success("Connected to \(snapshot.meta.host)")
            } catch let error as ClientError {
                testResult = .failure(error.errorDescription ?? "Failed")
            } catch {
                testResult = .failure(error.localizedDescription)
            }
            testing = false
        }
    }

    private func setLaunchAtLogin(_ enabled: Bool) {
        launchError = nil
        do {
            if enabled {
                try SMAppService.mainApp.register()
            } else {
                try SMAppService.mainApp.unregister()
            }
        } catch {
            // Unsigned builds cannot register; say so instead of silently
            // leaving the toggle on.
            launchError = "Couldn't change this: \(error.localizedDescription)"
            launchAtLogin = SMAppService.mainApp.status == .enabled
        }
    }
}
