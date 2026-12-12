# Security

Pikneo is a monitor you run on your own machine. This page says what it
protects, what it trusts, what it can execute or send, and how to deploy it so
those assumptions hold. [PRIVACY.md](PRIVACY.md) covers what data it stores.

## Reporting a vulnerability

Please report it privately through GitHub: on the repository page, open
**Security → Report a vulnerability**. That opens a private advisory only the
maintainer can see. Do not open a public issue for a security problem.

Include what you did, what happened, and the version (`meta.version` in
`/api/now`, or the commit). You will get an answer as soon as the maintainer
can; this is a one-person project, so there is no fixed response time.

## The model in plain words

**Who can read.** One HTTP port (8787 by default) serves the dashboard and the
JSON API.

- A client on the machine itself (`127.0.0.1` or `::1`) needs no key, so `pikneo`
  and an SSH tunnel work without configuration. This exemption holds only when
  the request's `Host` names this machine (an IP address, `localhost` or the
  machine's own name). A web page that re-points its own domain at `127.0.0.1`
  (DNS rebinding) therefore gets `403`, not your data.
- Every other client must present a key: `server.token` from `config.toml`, or
  a named key from `--add-key`. It travels as the `X-Pikneo-Token` header,
  the `pikneo_token` cookie (HttpOnly, SameSite=Lax, Secure under TLS) or,
  once, `?token=` in the URL, which sets the cookie. For this release the
  names from before the rename to Pikneo are accepted too: the
  `X-Powermon-Token` header and the `powermon_token` cookie (which is then
  replaced by `pikneo_token`). They grant exactly what the new names grant.
- `server.require_token_always = true` removes the loopback exemption.
- Behind a reverse proxy on the same machine every request arrives from
  loopback. Set `server.trusted_proxies` to the proxy's address and its
  `X-Forwarded-For` decides who the client is; from anyone else that header is
  ignored.
- Pikneo refuses to start if it listens beyond loopback with no key
  configured.
- Wrong keys from one address are slowed down: five free attempts, then a delay
  that doubles up to 30 s. A correct key is never delayed.

**Scopes.** A `read` key sees everything the API returns except the ntfy and
webhook URLs (each is a credential for its channel), and changes nothing. An
`admin` key can also change the settings the dashboard offers, label runs, use
the contract reader, send test notifications, and see its own credential in
`GET /api/pairing`. `server.token` is an admin key. A keyless loopback request
counts as admin. When the emergency controls are turned on in `config.toml`
(all off by default), an admin key can also stop processes of the user Pikneo
runs as (`control.stop_processes`) and power the machine off
(`control.poweroff_command`), and can change the guard's limits and action; a
`read` key sees the process list with command lines.

**What is public.** Five static files need no key: `/manifest.webmanifest`,
`/icon.svg`, `/icon-192.png`, `/icon-512.png` and `/apple-touch-icon.png`.
They hold nothing about your machine.

**What a key protects.** Live and past power, cost and temperatures; the
host name and Mac address; training runs with the GPU process name, the user,
the container and the command line (with arguments that look like secrets
masked); figures from peers. With admin: settings, including alert URLs.

**What the web can change.** Only the settings listed in `EDITABLE` in
`pikneo.py`: prices, carbon factor, alert thresholds and URLs, the two
calibration constants, and the idle-suspend thresholds. Every value is type-
and range-checked, and the whole resulting configuration is validated before
it is saved to `settings.json`. Nothing that Pikneo executes or connects to
can be changed from the web: `suspend.command`, `control.poweroff_command`, `tariff.dynamic_url` and its
headers, `carbon.url` and its headers, `[meter]`, `[peers]`, `[mqtt]`, `[llm]`, `[server]` and `[sampling]`
are file-only. `server.settings_writable = false` turns web changes off.

**Writes are guarded** against cross-site requests: a write needs the exact
`Content-Type`, the header `X-Pikneo-Write: 1` (or, for this release, the old
`X-Powermon-Write: 1`; no HTML form can send either,
and which makes a cross-origin `fetch` preflight; the server never answers the
preflight), a matching `Origin` when the browser sends one, a `Host` that
names this machine when no key was used, and a body under the route's cap.

## What the daemon can execute or send

Each of these happens only when you configure it in `config.toml`:

| What | When | Runs as / goes to |
|---|---|---|
| `suspend.command` (for example `systemctl suspend`) | `[suspend] after_idle_min` set and the machine idle long enough | the service user, split with `shlex`, no shell |
| `pdftotext` on an uploaded PDF | an admin uses the contract reader | the service user, from a 0600 temp file, 30 s timeout, first 100 pages |
| `control.poweroff_command` | an admin asks (confirming the host name) or the guard's `poweroff` step | the service user, split with `shlex`, no shell |
| SIGTERM / SIGKILL to one process | an admin asks or the guard's `stop` step, with `control.stop_processes` | only the service user's own processes, never Pikneo or its parents; refused when running as root |
| `busctl call … CanPowerOff` | `poweroff_command` goes through systemctl or loginctl; at most once a minute | the service user; a read-only question |
| `who`, `nvidia-smi` | `who` before an idle suspend (`suspend.skip_if_logged_in`); `nvidia-smi` for sampling when NVML is not loadable | the service user |
| Contract text to a language model | `[llm]` set and an admin presses Analyse | `llm.base_url`, with `llm.api_key` |
| Alert, digest and test pushes | `alerts.ntfy_url` / `alerts.webhook_url` set | those URLs (POST) |
| MQTT readings | `[mqtt] host` set | your broker, publish only |
| Peer polling | `[peers] hosts` set | each peer's `/api/now`, with its token |
| Meter reads | `[meter]` set | the meter URL or NUT server |
| Price fetches | `tariff.mode = "dynamic"` | energy-charts.info, ree.es or `tariff.dynamic_url` |
| Live carbon intensity | `carbon.source = "energy-charts"` or `"http"` | energy-charts.info or `carbon.url` |

Outbound requests refuse a redirect to another host or from https to http (so
a token or bearer header is never carried elsewhere), read at most 1 MB, use
TLS certificate verification for https, and time out. Replies are treated as
untrusted: only finite numbers are taken from a meter, a price source or a
peer, and the model's answer only ever becomes numbers that are checked
against the text they claim to quote and then go through the same validation
as a typed setting.

## Deploying it

- **Simplest and safest:** install with `--local` (listen on `127.0.0.1`) and
  reach it with `ssh -L 8787:127.0.0.1:8787 you@server`, or with
  `pikneo --host server`. Nothing is exposed and no token travels.
- **From your other devices:** a private network such as a Tailscale tailnet.
  Bind to the tailnet address (`server.host = "100.x.y.z"`) rather than
  `0.0.0.0` if the LAN should not see the port.
- **The default install listens on every interface with a token.** That is fine
  on a trusted home LAN. The token is sent in plain HTTP unless you enable TLS.
- **TLS:** set `server.tls_cert` and `server.tls_key` (a self-signed
  certificate is fine on a tailnet), or put Caddy, nginx or Traefik in front
  and set `server.trusted_proxies`. With nginx, `proxy_set_header
  X-Forwarded-For` is required.
- **Never expose port 8787 to the internet directly.** If you must reach it
  from outside, use a VPN or a reverse proxy with TLS and its own
  authentication in front.
- Use one named key per client (`--add-key NAME --scope read`) so you can revoke
  one without changing the rest; give `admin` only to clients that change
  settings.

## Hardening in place

- Constant-time key comparison over SHA-256 hashes; keys stored hashed.
- The loopback exemption is tied to a local `Host` (DNS rebinding).
- Write guards and the settings whitelist described above.
- Request handling: 30 s socket timeout, at most 64 connections in flight, the
  TLS handshake in the connection's own thread, request bodies capped per
  route (16 KB for settings, 10 MB for a PDF).
- The page sends a Content-Security-Policy that allows only its own inline
  script, by hash (`script-src 'sha256-…'`), no framing (`frame-ancestors
  'none'`, `X-Frame-Options: DENY`), `X-Content-Type-Options: nosniff` and
  `Referrer-Policy: no-referrer`; API responses are `Cache-Control: no-store`.
  The dashboard builds its page with `textContent`, never `innerHTML`.
- Files the daemon creates are 0600 (process umask 077, `UMask=0077` in the
  systemd unit); the keys file is written atomically at 0600.
- A `?token=` in a URL is never written to the log; a server error returns no
  internal detail to the client.
- CSV exports defuse cells that a spreadsheet would run as a formula.
- `pikneo` strips terminal control sequences from anything the server sends.

The systemd unit sets only `UMask=0077`. If your system allows unprivileged
user namespaces and your `suspend.command` does not use `sudo`, you can add, in
a drop-in (`systemctl --user edit pikneo`):

```ini
[Service]
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ReadWritePaths=%h/pikneo
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
```

These were not tested on a real unit; check `journalctl --user -u pikneo`
after a restart, and that the dashboard still shows GPU and CPU readings.

**Docker.** The entrypoint creates `/data/config.toml` with mode 0600 and, if
`PIKNEO_TOKEN` (or the old `POWERMON_TOKEN`) is not set, prints the generated token once to the container
log so you can find it. Anyone who can read that log can also run commands in
the container, so this exposes it to nobody new, but logs shipped to another
system carry it: set `PIKNEO_TOKEN` yourself if your logs leave the host.
The container runs as root inside the container, with `pid: host` so it can see
the host's processes.

## Known limitations

- **The token travels in plain HTTP by default.** Anyone who can watch the
  network between a client and the server can read it. Use TLS, a tailnet or
  an SSH tunnel.
- **A `read` key sees a lot**: GPU process command lines (secret-looking
  arguments are masked, by name, which is best effort), user and container
  names, the host name and its Mac address.
- **Anyone who can run a program on the machine can read the API** through
  the loopback exemption, whichever user they are. Set
  `server.require_token_always = true` on a shared machine.
- **`suspend.command` runs as the service user** with that user's rights. It
  is file-only for that reason.
- **Contract redaction is best effort.** IBANs, labelled BICs, e-mail
  addresses, phone numbers and long digit runs are replaced; names and postal
  addresses are not. You see the text before it is sent and can edit it.
- **An admin can point the ntfy or webhook URL at any http(s) address**,
  including ones on your network (self-hosted ntfy is a real use). The daemon
  only POSTs the alert text there and never returns the response.
- **The web side can be kept busy.** Someone on the network can hold the 64
  connection slots open, or make the failure throttle hold them for up to
  30 s each; the dashboard is then unavailable to others until they let go.
  Sampling and recording continue, as they run on their own thread.
- **The Mac app allows plain-HTTP connections to any host** (App Transport
  Security is off), because the server's address is yours to choose and is
  usually a LAN or tailnet address without a certificate. Its token is kept
  in the Keychain only, in an entry keyed by the server's address (scheme,
  host and port), and the app does not follow a redirect to another address,
  so the token is never sent anywhere but the address it was set up for.
