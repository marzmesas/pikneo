# Pikneo — macOS menu bar app

A client of the Pikneo service running on a Linux server. Shows what the machine
is drawing right now in the menu bar; clicking opens a panel with live detail.
It collects nothing itself. Full spec: [`../docs/macos-menubar-app.md`](../docs/macos-menubar-app.md).

## Build

`project.yml` is the source of truth — the `.xcodeproj` is generated and
gitignored.

```sh
brew install xcodegen        # once
cd macos
xcodegen generate
open Pikneo.xcodeproj      # or build from the CLI:
xcodebuild -project Pikneo.xcodeproj -scheme Pikneo -configuration Debug build
xcodebuild -project Pikneo.xcodeproj -scheme Pikneo test
```

The built app lands in DerivedData; `Pikneo.app` can be copied to
`/Applications`.

## First run

The app starts with no configuration. Open **Settings** (⌘,) from the panel and set:

- **Server URL** — `http://<your-server>:8787` over Tailscale, or
  `http://localhost:8787` through an SSH tunnel.
- **Token** — the `server.token` from the server's `config.toml`. Stored in the
  Keychain under the server's address (scheme, host and port), so it is never
  offered to another address. Not needed for a tunnel, because that arrives as
  loopback.

**Test connection** reports which of the three outcomes you got: connected,
token rejected, or unreachable.

Instead of typing them, open the dashboard and press **Connect** in its header
(admin access): **Open in the Pikneo app** hands both values over as a
pairing link, described below. The app asks you to confirm.

## Several servers

**Settings** lists the servers: add, edit or remove them, each with its own URL,
Keychain token (keyed by the server's address) and smart plug. The server from
before this existed becomes the first entry on its own, token and plug included.
With more than one server the title in the panel is a menu: **All servers** or one
server by name (its host name once known). The choice is remembered. The
poller, the processes list, power off, the plug and **Dashboard** follow it.

**All servers** sums power now, cost per hour, today, this month and month kWh
over the servers that answer, each polled concurrently with its own token (a dead
server does not hold up the others), with a row per server; clicking a row selects
it. Unreachable servers are marked and the totals say "N of M reachable". A figure
that is unknown on a reachable server (no tariff) is shown as "—", not summed
short, and money is not added across currencies ("mixed currencies"). The menu bar
shows the combined figure. Alert notifications come only from the selected server.
A pairing link adds a server when several exist.

## Pairing by link

The server's dashboard can offer a link of the form

    pikneo://pair?url=<percent-encoded server URL>&token=<percent-encoded token>

`token` is optional; other parameters are ignored. The URL must be `http` or
`https` with a host, no credentials and no fragment (a trailing slash is
dropped); the token is at most 256 characters with no whitespace or control
characters. Anything else is refused with an alert and changes nothing. A
`powermon://pair?...` link, from a server not yet updated since the rename to
Pikneo, is accepted the same way.

A valid link is never applied silently: the app shows the server in full, whether
a token is included (never the token) and, if it is already set up for another
server, which one it will replace. **Cancel** is the default button; only
**Connect** saves the URL and Keychain token, the same way Settings does, and
polls at once. Links are received by an `NSApplicationDelegate`
(`Services/PairingLink.swift`), since a menu-bar-only app has no scene that
reliably gets URL opens.

## Emergency controls

When the server enables them (`control` in `/api/now`): a red guard banner with a live countdown, a Processes list with Stop and Force kill, and Power off in Settings (type the host name to confirm). Writes need an admin key. Details in `Services/ControlController.swift`.

## What the panel shows

The panel is compact (464 pt wide) and uses the dashboard's palette in light and
dark.

- Wall watts in the menu bar, with the icon tinted blue while training, yellow
  while an alert is active and red when the server is unreachable.
- A state chip, a watts dial with the watts and the cost per hour, and the same
  one-sentence status line as the dashboard, which includes the run in progress
  (what it has cost or used, and since when).
- A **cost line**: today, month, projected and **idle this month** (the cost of
  leaving the machine on while not training); with no tariff it shows energy.
  It drops projected, then idle, when the panel is too narrow.
- One collapsible **Where it goes** card, folded by default and remembered. Its
  one-line summary shows GPU, CPU and rest watts and the worst warning (a
  capacity at 75 % or more, or a temperature alert), so folding hides nothing;
  unfolded it shows the watt bars on the dial's scale plus GPU and CPU
  temperature, VRAM and RAM.
- Every active alert, not only the idle-draw one.
- A notification when the idle-draw alert starts and when it clears, on by
  default; **Notify me about alerts** in Settings turns it off.
- A **Wake** button when the server is unreachable (see below).

The panel no longer shows sparklines or the GPU process list; the dashboard
does.

## Where the token goes

The app sends the token only to the exact origin (scheme, host and port) it is
set up for. It refuses any redirect that leaves that origin, which would carry
the token along, and reports "The server redirected to another address". The
Keychain entry is keyed by origin rather than host, and an entry saved by an
older version under the host is moved over automatically for the configured
server. The token travels as `X-Pikneo-Token` and, for a server not yet updated
since the rename, also as `X-Powermon-Token`.

The bundle identifier (`com.marzmesas.powermon`) and the Keychain service name
keep the name from before the rename on purpose: changing them would make macOS
treat the app as a new one and lose the stored token, the settings and launch at
login.

## Waking a sleeping server

When the server is unreachable and the app has seen its MAC address before
(newer servers report it in `/api/now`), the panel shows a **Wake** button. It
broadcasts a Wake-on-LAN packet over UDP three times. This works only when the
Mac is on the same local network as the server: a broadcast does not cross a VPN
such as Tailscale. The server also needs Wake-on-LAN enabled in its firmware and
network settings.

## Smart plug

Off by default. **Settings → Smart plug** takes a Shelly (Gen2 or Gen1), Tasmota
or Home Assistant plug. When the server is unreachable the banner then offers
**Power on** (power-cycles the plug, only if the plug reads under 20 W, or after
you confirm when it cannot be read) and **Force restart…** (hard reset of a frozen
machine, always confirmed). The plug's password or token is kept in the Keychain,
and requests go only to the plug's own address. The Mac must be able to reach
that address, so away from home it needs a route that does not go through the
server. The plug needs "restore on AC power loss = power on" set in its firmware.

## State of the build

Milestones from the spec, §13:

| | |
|---|---|
| M1 talks to the server | done — 15 tests over a live payload and six hand-edited variants |
| M2 menu bar number | done |
| M3 popover | done — dial, status line, cost line, a collapsible "Where it goes" card |
| M4 settings + Keychain | done |
| M5 robustness | done — every §5.3 state covered by `PollerTests`, plus unreachable and 401 exercised against the real server |
| M6 polish | app icon done; light/dark verified by rendered snapshots. Launch at login is implemented but cannot be verified without a signing identity |

## Tests

`xcodebuild -project Pikneo.xcodeproj -scheme Pikneo test` — 93 tests
(the poller tests wait on real timers).

- `SnapshotDecodingTests` — the live payload and the six §15 variants.
- `PikneoClientTests` — 401 mapped before decoding, token sent as a header (under
  both names) and never in the URL.
- `PollerTests` — the §5.3 state machine: live, 401, stale after one failure,
  unreachable after a sustained outage, wedged sampler, recovery without a
  relaunch, and immediate retry on a settings change.
- `OriginSecurityTests` — the token is only used for its own origin: redirects
  to another scheme, host or port are refused, and the Keychain entry is keyed by
  origin and migrated from the host.
- `PairingLinkTests`, `WakeOnLANTests`, `AlertEdgeDetectorTests`, `SpeechTests`
  — the pairing link rules, the Wake-on-LAN packet, the alert notification edges
  and the status sentence.
- `PopoverRenderTests` — renders the panel for five fixtures in both appearances,
  asserts it is not blank, and writes PNGs to a temp directory (the path is
  printed) so the layout can be eyeballed without launching anything.

The app icon is generated, not hand-drawn: `swift Tools/make-icon.swift`.

### Known deviations from the spec

- **`ObservableObject`, not `@Observable`.** §7 asks for `@Observable`, which is
  macOS 14+, while the stated target is macOS 13. The deployment target won.
- **Palette in code, not an asset catalog.** §6 prefers an asset catalog; a
  dynamic `NSColor` provider (`Views/Palette.swift`) resolves per appearance the
  same way without ~30 JSON files, and still keeps `colorScheme` out of view code.
- **Settings are a screen inside the panel, not a window.** §5.4 asks for the
  standard `Settings` scene. That scene does not work in this app at all:
  `showSettingsWindow:` reports the action as handled and no window is ever
  created, with the app as either `.accessory` or `.regular`. A hand-rolled
  `NSWindow` did work, but opened on top of the panel it was launched from.
  `Views/SettingsPanelView.swift` is now a second screen in the same panel
  (336 pt wide), reached by the Settings button and left by Back or Escape.
  Consequence: ⌘, only works while the panel is open, not globally.
- **App Sandbox is off.** §10 asks for the sandbox with
  `com.apple.security.network.client`. There is no Developer ID on this machine,
  and a sandboxed app with no team ID cannot reach the Keychain
  (`errSecMissingEntitlement`, -34018). Turn both on together once there is a team.
- **The model decodes only rendered fields.** `disk`, `net`, `session`,
  `totals.all` and the non-`total` sparklines are ignored; `Codable` skips them.
  Adding one back is a single line.
- **`/healthz` is not polled.** "Up but not sampling" is detected by noticing the
  server's own `ts` stop advancing, which is the same signal without a second
  request per tick and without comparing clocks.

### The snake_case trap

`.convertFromSnakeCase` maps `projected_30d_kwh` to **`projected30DKwh`** —
capital D, because `"30d".capitalized` is `"30D"`. `cost_per_h`, `clock_mhz`,
`mem_mib` and `last_sample_age_s` all convert the obvious way. There is a test
pinning this.
