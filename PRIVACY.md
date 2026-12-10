# Privacy

Pikneo runs on your own machine and keeps its data there. Nothing leaves the machine unless you turn on a feature that sends something to a destination you choose.

This describes the code in version 0.2.0. It is a description, not a guarantee; the code is MIT-licensed and can be read.

## What is stored, and where

Paths are relative to the checkout (`~/pikneo` after the default install).

| What | Where | Notes |
|---|---|---|
| Power and cost history | `pikneo.db` (SQLite; an install from before the rename to Pikneo keeps `powermon.db`) | `samples`: a reading every 2 s (watts, CPU and RAM use, GPU load, temperatures), kept for `sampling.raw_retention_days` (7). `hourly`: energy and cost per hour, kept indefinitely. `days`: standing charge per day. `runs`: start and end, energy, cost, peak watts, and the name of the GPU process seen most often in the run, with the user, container and command line (secrets masked; not stored when `activity.record_commands = false`) and any label or tags you add. A tracked run (`pikneo.track()`, `pikneo run`) also stores what its client sends: label, tags, a link, the command line (masked as above) and the user name. |
| Settings and access token | `config.toml` | Every setting and the access token, plus any secret you type: `llm.api_key`, `mqtt.password`, peer tokens, `meter.http_headers`, `tariff.dynamic_headers`. Plain text. |
| Dashboard changes | `settings.json` | Written with mode 0600. |
| Named access keys | `server.keys_file` (default `pikneo-keys.json`, or an existing `powermon-keys.json`) | SHA-256 hashes only. The tokens themselves are never stored. |
| Database backups | the file you name with `--backup` | Created with mode 0600. |

File modes, as the code sets them:

- The installer creates `config.toml` with mode 0600. It never changes an existing one. The Docker entrypoint creates it with mode 0600 too.
- The keys file is written to a 0600 temporary file and renamed into place, so it is never readable by others, even for a moment. It holds hashes only.
- The database (and its `-wal` and `-shm` files) is created with mode 0600, and an existing one that others can read is narrowed to 0600 when Pikneo opens it.
- The daemon runs with umask 077 (set by the process and by the systemd unit), so anything else it creates is 0600 as well. Backups made by `install.sh --update` are 0600.

Logs, the journal and stderr:

- Refused requests are logged with the client's address. Each contract analysis is logged with the client's address, the model's host and the text length, never the text. Request logging is off unless `PIKNEO_ACCESS_LOG` (or the old `POWERMON_ACCESS_LOG`) is set.
- Pikneo reads process names and CPU time from the operating system. Only two names are kept or shown: the busiest CPU process, which appears in the idle and CPU alert text, and GPU process names, which appear in run records and `/api/now`.

Browser:

- After you open a `?token=` link, the dashboard sets a cookie, `pikneo_token` (HttpOnly, one year). A `powermon_token` cookie from before the rename is still accepted, and replaced by `pikneo_token`.
- The dashboard uses two browser storage keys: `localStorage["pikneo-theme"]` for the colour theme, and `localStorage["pikneo-plan"]` for the job length and power last entered in the "When to run" card. Nothing else is stored in the browser. Values under the names from before the rename (`powermon-theme`, `powermon-plan`) are moved to the new keys once.

macOS menu bar app:

- The server URL, display options and each server's Mac address (kept for Wake-on-LAN) are in UserDefaults.
- The access token is in the Keychain, service `com.marzmesas.powermon` (the name from before the rename, kept so stored tokens survive it), one entry per server address (scheme, host and port).

Other machines and PDFs:

- Figures read from peer machines are held in memory and not written to disk.
- A contract PDF is read through a temporary file that is deleted when closed. It is not kept.

## What can leave the machine, and only if you enable it

Every feature below is off in the default configuration. The example config sets `tariff.mode = "flat"`, `meter.type = "none"`, empty alert URLs, empty `[peers] hosts`, empty `[mqtt] host` and empty `[llm] base_url`.

| Feature | Config key | What is sent | To whom |
|---|---|---|---|
| Dynamic electricity price | `[tariff] mode = "dynamic"`, `dynamic_source` | A GET for the day's prices. The bidding zone and date are in the URL; no identifiers. Source `http`: a GET to `dynamic_url`, with the headers you set. | `api.energy-charts.info` (`energy-charts`), `apidatos.ree.es` (`pvpc`), or the URL you set (`http`) |
| Live carbon intensity | `[carbon] source = "energy-charts"` or `"http"` | A GET for the grid's current emission factor, every 15 minutes. Only the country code is in the URL; no identifiers. Source `http`: a GET to `carbon.url`, with the headers you set. | `api.energy-charts.info` (`energy-charts`), or the URL you set (`http`) |
| Wall meter | `[meter] type = "http"` or `"nut"` | An HTTP GET of `http_url`, with `http_headers` if set; or a query over TCP to a NUT server. Read on every sample while enabled. | The device or NUT server you name |
| Alerts | `[alerts] ntfy_url`, `webhook_url` | The alert text: host name, watts, idle or busy state, CPU and GPU use, temperatures, disk use, month's cost, and in the idle alert the busiest process name. The webhook also gets a JSON body with `host` and `kind`. Also used for the sleep notice, and for the optional weekly or monthly digest (`alerts.digest`): energy, cost, idle share, run count and hours, the label, command or process name of the most expensive run, peak watts, and CO2 and coverage when relevant. | The ntfy topic or webhook URL you set |
| MQTT | `[mqtt] host` | Readings as JSON every `interval_s` (30 by default): power, energy, costs, temperatures, busy and alert flags. Home Assistant discovery messages, retained, include the host name. | Your MQTT broker |
| Other machines | `[peers] hosts` | A GET of `/api/now` every `poll_s` (15 by default) to each listed peer, with that peer's token in the `X-Pikneo-Token` header, and in `X-Powermon-Token` for a peer not yet updated since the rename. | The peers you list |
| Contract reader | `[llm] base_url`, `api_key`, `model` | The contract text, after redaction and your edits, when you press Analyse. See the next section. | The `base_url` you set |
| Wake button (macOS app) | none; the Mac address comes from the server | A Wake-on-LAN packet: a UDP broadcast on your local network, sent only when you press Wake. | Every device on that network |
| `pikneo --host` (terminal) | command-line flag | Runs `ssh` to the host you name, and runs a short Python command there that reads that machine's `/api/now` on loopback. | The ssh host you name |
| Install and update | not a runtime feature | `install.sh` clones the repository from GitHub; `--update` runs `git pull`. The Homebrew formula and the Tailscale install command, if you run them, also download from the internet. | GitHub; Tailscale, if you use it |

## The contract reader

This is the one feature that can send personal data. It is off unless you add an `[llm]` section to `config.toml`. The setting cannot be changed from the web. Using it needs an admin key.

1. **Text, on the Pikneo machine.** You choose a PDF in the dashboard. The PDF goes to the Pikneo server, which is the machine you set up. If you open the dashboard from another device, the PDF crosses the network, and the token travels in plain HTTP unless you have set up TLS. Pikneo extracts the text with `pdftotext` or the `pypdf` module, then replaces IBANs, BICs that are labelled, e-mail addresses, phone numbers and long digit runs with placeholders. Prices, percentages and dates are kept. You see the result before anything else happens.
2. **Analysis, by the model you configured.** When you press Analyse, the text in the box, as you left it, is sent to `[llm] base_url` with the instructions. Nothing else is sent. The text is limited to 60,000 characters. The model's answer is checked by Pikneo; figures whose quoted words are not in the text are dropped.
3. **You save.** Nothing changes until you check the figures and press Save.

What this does not remove:

- **Names and postal addresses are not removed.** No pattern reliably finds them. Delete them in the preview before pressing Analyse.
- **A hosted model provider may keep what it receives, and may train on it.** Its own terms decide that. A model on your own network, for example Ollama at `127.0.0.1`, keeps the text on your machine.
- The text stays in your browser page while you work with it. Figures you save go to `settings.json`, not `config.toml`.

## What is never collected

- No telemetry, analytics, crash reporting, update check or "phone home". The code makes outbound requests only in the places listed above, and none of them report on Pikneo itself.
- No accounts. Pikneo does not ask for a name, an e-mail address or a sign-in.
- The dashboard page loads nothing from other hosts. It has no external scripts, stylesheets, fonts or images. The only other `http://` and `https://` strings in it are XML namespaces and example text (a form placeholder and a configuration snippet).
- No third-party cookies and no browser storage beyond the items listed above.

## Access to your data

- **The token.** Unless you install with `--local`, the installer generates a random token and writes it to `config.toml`. Anyone who has it can read almost everything the API returns: live and past readings, runs with GPU process names, the host's Mac address, and figures from peers. A `read` key sees the ntfy and webhook URLs blanked and cannot change settings. An `admin` key can change settings and use the contract reader.
- **The default listens on every interface.** Without `--local`, the installer sets `server.host` to `0.0.0.0`, so the machine's whole network can reach the token prompt. With `--local` it listens on `127.0.0.1` only.
- **Loopback needs no token.** Programs on the same machine, when they connect from `127.0.0.1`, are trusted without a token, as long as the `Host` they ask for names this machine (so a web page cannot get in by DNS rebinding). Anyone who can run programs on that machine, as any user, can connect to the port and read the data. The database, `settings.json` and the keys file are created readable by your user only. A reverse proxy on the same machine makes every request look like loopback unless you set `server.trusted_proxies` (see the README).
- **The token travels over plain HTTP.** It is not encrypted on the way. Use a private network such as a tailnet or a trusted LAN, an SSH tunnel (`ssh -L 8787:127.0.0.1:8787 …`), or set `server.tls_cert` and `server.tls_key` for HTTPS. Do not expose the port to the internet without TLS and a reverse proxy.
- The server refuses to start if it listens beyond loopback without any key.
- A link with `?token=` in it may stay in your browser history and in any proxy logs that see it. It is needed once; after that the cookie carries it.

## Removing your data

`~/pikneo/uninstall.sh` stops and removes the systemd service and the `pikneo` and `pik` links (and `powermon.service` and the `pwr` link from before the rename). It deletes nothing else. It then lists what is left: the database, `settings.json`, the keys file, `config.toml`, the checkout, the optional udev rule and lingering.

`~/pikneo/uninstall.sh --purge` also deletes:

- `pikneo.db`, its `-wal` and `-shm` files, its `pikneo.db.bak-*` backups, damaged databases moved aside (`pikneo.db.corrupt-*`) and the copies `--restore` keeps (`pikneo.db.before-restore-*`), and the same files under the name from before the rename (`powermon.db`, `powermon.db.bak-*`, `powermon.db.corrupt-*`, `powermon.db.before-restore-*`, `powermon.db.pre-*`) next to the checkout;
- `settings.json`;
- the keys file.

It keeps `config.toml` (which holds the token and any API key) and the checkout. Remove those by hand with `rm`. Copies you made with `--backup FILE` are wherever you put them; delete them by hand.

Things the uninstall does not reach:

- The macOS app's UserDefaults and Keychain items. Remove the app and delete the Keychain entries `com.marzmesas.powermon` by hand.
- Data already sent to ntfy, a webhook, an MQTT broker, a peer, or a model provider. Pikneo cannot delete it there.
- Docker: the `pikneo-data` volume stays until you run `docker volume rm`.

## Limits

- The statement covers what the software does. It does not cover your network, your router, your OS, or any service you connect Pikneo to.
- Total power is partly modelled rather than metered unless you attach a meter. The README says which parts. This document does not cover accuracy.
