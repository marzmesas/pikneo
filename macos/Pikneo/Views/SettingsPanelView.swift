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
        _plugURLDraft = State(initialValue: settings.plugURLString)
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
        .onAppear {
            urlDraft = settings.serverURLString
            tokenDraft = settings.token ?? ""
            // The Keychain is read only for someone who uses a plug.
            if settings.plugEnabled { plugSecretDraft = settings.plugSecret ?? "" }
        }
        // A pairing link changes settings behind the drafts; pick that up so
        // leaving the panel does not write the old values back.
        .onReceive(NotificationCenter.default.publisher(for: .pikneoSettingsChanged)) { _ in
            urlDraft = settings.serverURLString
            tokenDraft = settings.token ?? ""
        }
        .onDisappear(perform: commit)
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
            Toggle("Smart plug", isOn: $settings.plugEnabled)
                .font(.mono(11))
                .toggleStyle(.switch)
                .controlSize(.mini)
                .onChange(of: settings.plugEnabled) { on in
                    if on { plugSecretDraft = settings.plugSecret ?? "" }
                }
            if settings.plugEnabled {
                HStack {
                    Text("Type").font(.mono(11)).foregroundStyle(Palette.ink2)
                    Spacer()
                    Picker("", selection: $settings.plugKind) {
                        ForEach(PlugKind.allCases) { Text($0.label).tag($0) }
                    }
                    .labelsHidden()
                    .font(.mono(11))
                    .frame(width: 190)
                    .onChange(of: settings.plugKind) { _ in
                        plugSecretDraft = settings.plugSecret ?? ""
                        plugTest = nil
                    }
                }
                field("Address") {
                    TextField(settings.plugKind == .homeAssistant ? "https://ha.local:8123" : "http://192.168.1.50",
                              text: $plugURLDraft)
                        .textFieldStyle(.roundedBorder)
                        .font(.mono(11))
                        .onSubmit(commit)
                }
                if !plugURLDraft.isEmpty, PlugConfig.validURL(plugURLDraft) == nil {
                    note("Needs a full http:// or https:// address with a host, without a login in it.", color: Palette.crit)
                }
                if settings.plugKind == .homeAssistant {
                    field("Switch entity") {
                        TextField("switch.server_plug", text: $settings.plugEntity)
                            .textFieldStyle(.roundedBorder).font(.mono(11))
                    }
                    if !settings.plugEntity.isEmpty, !PlugConfig.isEntityID(settings.plugEntity, domain: "switch") {
                        note("Must look like switch.name.", color: Palette.crit)
                    }
                    field("Power sensor (optional)") {
                        TextField("sensor.server_plug_power", text: $settings.plugSensor)
                            .textFieldStyle(.roundedBorder).font(.mono(11))
                    }
                    field("Long-lived access token") {
                        SecureField("Home Assistant token", text: $plugSecretDraft)
                            .textFieldStyle(.roundedBorder).font(.mono(11))
                            .onSubmit(commit)
                    }
                } else {
                    if settings.plugKind != .tasmota {
                        HStack {
                            Text("Switch id").font(.mono(11)).foregroundStyle(Palette.ink2)
                            Spacer()
                            TextField("0", value: $settings.plugSwitchId, format: .number)
                                .textFieldStyle(.roundedBorder).font(.mono(11))
                                .frame(width: 48)
                        }
                    }
                    HStack(spacing: 6) {
                        field("Username (optional)") {
                            TextField("", text: $settings.plugUsername)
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
                    TextField("20", value: $settings.plugMaxDrawW, format: .number)
                        .textFieldStyle(.roundedBorder).font(.mono(11))
                        .frame(width: 48)
                    Text("W").font(.mono(11)).foregroundStyle(Palette.ink2)
                }
                note("The password or token is stored in your Keychain, under the plug's address.", color: Palette.ink3)

                HStack(spacing: 8) {
                    Button(plugTesting ? "Testing…" : "Test") { testPlug() }
                        .font(.mono(11))
                        .disabled(plugTesting || settings.makePlugConfig(urlString: plugURLDraft, secret: nil) == nil)
                    Button("Force restart…") { Task { await plug.forceRestart() } }
                        .font(.mono(11))
                        .disabled(!settings.plugIsConfigured || plug.phase.isBusy)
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
        if let snapshot, snapshot.control?.canPowerOff == true {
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
            urlString: plugURLDraft,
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
        settings.save(urlString: urlDraft, token: tokenDraft)
        if settings.plugEnabled {
            settings.savePlug(urlString: plugURLDraft, secret: plugSecretDraft)
        } else {
            settings.plugURLString = plugURLDraft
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
