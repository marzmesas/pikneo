import SwiftUI

@main
struct PikneoApp: App {
    @NSApplicationDelegateAdaptor(PairingAppDelegate.self) private var delegate
    @StateObject private var settings = AppSettings.shared
    @StateObject private var poller: Poller
    @StateObject private var plug: PlugController

    init() {
        let poller = Poller()
        _poller = StateObject(wrappedValue: poller)
        _plug = StateObject(wrappedValue: PlugController(
            settings: .shared,
            serverAnswered: { poller.answered(since: $0) },
            nudge: { poller.refreshNow() }))
    }

    var body: some Scene {
        MenuBarExtra {
            PopoverView(poller: poller, settings: settings, plug: plug)
        } label: {
            MenuBarLabel(poller: poller, settings: settings)
        }
        .menuBarExtraStyle(.window)
    }
}
