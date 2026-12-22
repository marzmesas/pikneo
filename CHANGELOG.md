# Changelog

Notable changes per release. Dates are the release date; the project follows
[semantic versioning](https://semver.org), with 0.x meaning the JSON API may
still change shape between minor versions.

## 0.2.0 (not yet tagged)

- **Mac app: several servers.** Settings keeps a list of servers, each with its
  own token and smart plug; the existing server migrates as the first entry. With
  more than one, the panel title picks "All servers" or one server, and the
  poller, emergency controls, plug and dashboard link follow it. "All servers"
  shows combined power and cost (unreachable servers counted, mixed currencies
  not summed) and drives the menu bar item.
- **A peer's dashboard through this machine.** `GET /api/peers/<name>/<endpoint>`
  relays one of a peer's read-only routes (`now`, `history`, `runs`,
  `runs/summary`, `prices`, `prices/plan`, `settings`, `processes`) using the
  peer's token from `[peers] hosts`, so a browser needs only this machine's key.
  Nothing from the browser's request but the query reaches the peer, a
  redirect is not followed, CSV downloads and secret settings are not passed
  on, and a peer that does not answer is a 502.
- **Dashboard: machine switcher and All machines view.** With two or more
  machines in `[peers]`, the title is a menu (All machines, this machine, each
  peer), kept in the URL hash. A peer is shown through the relay with every
  write control hidden and a "read-only" note; All machines adds combined
  totals and a stacked power chart per machine (a machine without history is
  named, not drawn as zero; money is not summed across currencies).
- **Renamed to Pikneo.** The project was called powermon. The daemon is now
  `pikneo.py`, the terminal client is installed as `pikneo` with `pik` as a
  short alias (the `pwr` command is gone), and the service is `pikneo.service`.
  `git pull && ./install.sh --update` migrates an existing install: it stops,
  disables and removes `powermon.service`, starts `pikneo.service`, replaces the
  `pwr` link, and if the new service does not answer it puts the old one back
  and fails. Data keeps its file names: an existing `powermon.db` (and
  `powermon-keys.json`) is used where it is, and nothing is moved. Accepted for
  this release under the old names, to be removed later: the `X-Powermon-Token`
  and `X-Powermon-Write` headers, the `powermon_token` cookie (replaced by
  `pikneo_token` on first use), `POWERMON_TOKEN` (client and Docker) and
  `POWERMON_ACCESS_LOG`, the `X-Powermon-Api` response header (still sent), the
  `powermon-theme` and `powermon-plan` browser keys (moved once), and
  `powermon://` pairing links in the Mac app, which keeps its bundle identifier
  and Keychain entries. Renamed with no alias: the Prometheus metrics
  (`powermon_*` is now `pikneo_*`), the MQTT default topic (`pikneo`), the Home
  Assistant discovery ids (`pikneo_<host>_…`) and device name, notification
  titles, the Docker image, service and volume (`pikneo-data`), and the
  Homebrew formula (`Formula/pikneo.rb`).

### Cost and price

- **Time-of-day and dynamic tariffs.** `tariff.mode` gains `tou` (fixed prices
  by hour range, with a weekend schedule and holidays) and `dynamic` (a market
  price from energy-charts.info for European zones, Spain's PVPC, or any JSON
  endpoint), next to `flat`. `tariff.tax_pct` adds taxes to every price.
- **Dynamic prices bill without gaps.** Each dynamic price keeps its own
  validity, so an hourly day next to a 15-minute day leaves no gap billed at
  the fallback; a "now"-only `http` price holds two poll intervals rather than
  an hour; a next-day fetch before publication no longer logs a failure every
  30 minutes.
- **Cost per training run.** Each busy stretch is recorded as a run with its
  energy, cost, peak and average draw and the process on the card
  (`activity.run_min_s`, `activity.run_gap_s`). New `/api/runs` (JSON or
  `?format=csv`), `run` in `/api/now`, a "Training runs" card on the dashboard,
  and `pikneo run -- <command>` to price one command.
- **Who ran it, and runs you can name.** A run records the user, container and
  command line seen most often on the GPU (read from `/proc`, best effort,
  secrets masked; `activity.record_commands = false` stores no command lines).
  They show on the live process list, in `/api/runs`, the CSV and the new
  `GET /api/runs/summary?by=user|container|name`. Runs can be labelled and
  tagged (`POST /api/runs/<id>`, admin scope; `?tag=` and `?q=` filters) and
  compared side by side on the dashboard, and `pikneo run --label --tag` names the
  run it measured. New nullable `runs` columns are added to existing databases.
- **Idle cost.** Totals carry `idle_cost`, and the dashboard leads with what
  the month cost while the machine was on and not working.
- **When to run.** `GET /api/prices` gives the price per kWh over the coming
  hours as far as it is known (a schedule expanded across weekends, holidays
  and daylight-saving changes; a day-ahead market up to what it has published,
  never extrapolated), using the same function that bills. `GET
  /api/prices/plan` finds the exact cheapest start for a continuous job of
  given hours and watts. The dashboard gains a "When to run" card when the
  price varies, and `pikneo` gains `pikneo prices` (hourly rows on a 15-minute
  market, `--full` for every price) and `pikneo run --when-cheap`. A day-ahead
  tariff fetches tomorrow's prices once published instead of on the first miss
  after midnight.
- **CO2 beside cost, with a live grid source.** `[carbon] g_per_kwh` adds CO2
  to totals, runs, the live reading and `/metrics`; at 0, the default, nothing
  is reported. CO2 is recorded with the energy, per hour at the intensity in
  force then (`hourly.co2_g`, `runs.co2_g`), so changing `g_per_kwh` no longer
  rewrites history; rows from before keep being read at the configured factor.
  `[carbon] source` is `fixed`, `energy-charts` (live, by country `zone`, from
  Energy-Charts' `co2eq` series, CC BY 4.0), `http` (any JSON endpoint) or
  `none`. While a live source has no value, energy is recorded without grams
  and each period reports `co2_coverage`; the dashboard and digest show "at
  least" with the share instead of a smaller number presented as complete.
  `/api/now` gains `meta.co2_source` and `totals.*.co2_coverage`;
  `meta.co2_g_per_kwh` is the intensity now (null when unknown).
- **Calibration helper.** Settings gains an Accuracy tab: type what a plug
  meter shows at idle (and optionally under load) and the daemon fits
  `power.baseline_w` and `power.psu_efficiency`, refusing readings too close
  together or implausible and saying why; with a real `[meter]` it tunes them
  from the meter instead. Both constants (bounded) and a new `power.calibrated`
  date are editable from the web and apply to the next sample; recorded history
  is unchanged. New `GET /api/calibration` (30 s averages) and
  `POST /api/calibration` (computes, saves nothing; admin scope).
- **Fixed:** the since-start cost used the current price for all energy, which
  was wrong under a time-of-day or dynamic tariff.

### From your training code

- **Tracked runs.** Training code can declare its own run: `with
  pikneo.track("name") as run:` (also a decorator, or `start()`/`stop()`) opens
  it on the daemon (`POST /api/track`), which books every interval's energy,
  cost and CO2 to it, split evenly between runs open at once, until it stops or
  its client goes silent for `activity.track_timeout_s` (then `lost`, at its
  last heartbeat). `run.metrics()` is cheap enough for every step and leaves
  unknowns out; `run.summary()` gives the final figures; nothing it does can
  raise into or hold up the training. Runs gain `source`, `status`, `link`,
  `shared` and `kwh_above_idle`/`cost_above_idle` (above the learned idle draw),
  and `/api/runs?source=` filters. The detector opens no run while a tracked one
  is open. `pikneo run` now uses a tracked run when the server has them.
- **Experiment trackers.** With a W&B or MLflow run active, `pikneo.track()`
  sets its link to that run's page (picked up later if the tracker starts
  after it; none for offline, disabled or local-file runs) and, at the stop,
  writes the final figures into it as `pikneo/final/*` (W&B summary, MLflow
  metrics plus a `pikneo.run_id` tag). It never logs to a tracker from its
  background thread, which in W&B would make the training's own stepped logs be
  dropped. `report=False` turns this off.
- **`pikneo.autolog()`**: one line, before or after importing the tracker, and
  every W&B or MLflow run is a tracked run, with the tracker run's name, W&B
  tags, link and outcome (`failed` on a non-zero `exit_code`, an exception in
  the `with` block, or MLflow `FAILED`/`KILLED`). The live figures are added
  to the training's own log calls, at its own steps, when a new reading has
  arrived: once per row with W&B's `commit=False`, once per step with MLflow's
  `log_metric`, never replacing a key the training passed. The Pikneo run id
  and host go into the W&B config or MLflow tags; the summary goes in as with
  `track()`. It wraps `wandb.init`, `Run.log`, `Run._finish`, and MLflow's
  `MlflowClient.create_run`/`set_terminated`/`log_batch`/`log_metric`, under
  both `mlflow.start_run` and loggers holding their own client such as
  Lightning's `MLFlowLogger` (a tracker imported
  later through an import hook, which also survives `importlib.reload`), and
  `autolog(disable=True)` puts them back exactly. One Pikneo run per tracker
  run: a tracker run inside a `track()` or callback run joins it, a `track()`
  or callback inside a tracker run takes over autolog's run, and with a
  callback only the callback logs the figures. Nested MLflow runs, W&B disabled
  mode and forked children add nothing.
- **`run.log_to(writer, step)`** logs the live figures to a TensorBoard-style
  writer, or to a function `fn(metrics, step)`.
- **Framework callbacks**: `pikneo.lightning_callback()` (live figures through
  `log_dict` to every Lightning logger, summary at fit end, `failed` on an
  exception), `pikneo.hf_callback()` (live figures and summary to the
  Trainer's TensorBoard, W&B and MLflow targets at `global_step`; TensorBoard
  through a `pikneo` run beside the Trainer's) and `pikneo.keras_callback()`
  (figures in each epoch's `logs`, unknown ones left out).
  Each opens one run per training, on the main process only, and imports its
  framework only when called.
- **`pip install`** of the module alone into a training environment, from a
  new `pyproject.toml`; the daemon still runs from the checkout. User guide:
  `docs/tracking.md`.
- **Fixed:** an `update()` made just before `stop()` could be lost.
- **A run left open when the program dies of an uncaught exception** (Ctrl-C
  included) is closed as `failed`, not `done`; `sys.exit(0)` inside
  `with pikneo.track()` is `done`, any other exit code `failed`.
- **The summary line** (`print(run)`) writes small figures out, as `pikneo run`
  does: `0.000064`, never `6.4e-05`.

### Alerts and power saving

- **Idle-draw alerts.** `[alerts]` pushes to an ntfy topic when the machine
  stays above `idle_w` with the GPU idle, reminds once, and reports when it
  clears. The message names the process using the most CPU.
- **A self-tuning idle limit.** `alerts.idle_auto` and `alerts.idle_margin_pct`
  learn the idle alert's limit from the median of fully idle hours (24 needed,
  last 14 days, hours under an active alert excluded); `/api/now` `alert` gains
  `threshold_w`, `auto` and `learning`.
- **More alerts.** GPU and CPU temperature, disk usage and a monthly budget,
  plus a generic JSON `alerts.webhook_url` beside ntfy. `/api/now` gains
  `alerts[]`, and the dashboard shows active alerts as banners.
- **Weekly digest.** `alerts.digest = "weekly"|"monthly"` (with
  `digest_weekday` and `digest_hour`, all editable in Settings, Alerts) pushes
  one summary of the period just ended (energy, cost, idle share, runs, most
  expensive run, peak, change on the period before, CO2 and coverage when
  relevant), once per period with the marker kept in the database (new
  `digest_sent` table, added to existing databases). `GET /api/digest` shows it
  and `POST /api/digest/test` pushes a test.
- **Sleep when idle (opt-in).** `[suspend] after_idle_min` suspends the machine
  once the GPU is idle, the CPU is quiet, no run is open and nobody is logged
  in. A real suspend and wake have not been tested.

### Emergency controls

- **Stop a process remotely (opt-in).** `control.stop_processes` enables
  `GET /api/processes` (GPU processes and the five busiest, with a start token
  each) and `POST /api/processes/<pid>/stop`: SIGTERM, then SIGKILL after 10 s.
  Only the service user's own processes, never the daemon or its parents, and
  nothing when it runs as root; a reused process number is refused.
- **Power off remotely (opt-in).** `control.poweroff_command` (config file
  only) enables `POST /api/power/off`, confirmed with the host name. Nothing
  powers the machine back on.
- **Guard.** `[guard]` limits on GPU and CPU temperature and wall power, held
  for `after_min`, step through an urgent push, stopping the likeliest process
  and powering off, as far as `action` allows. Unknown readings never count.
  `/api/now` gains `control` and `guard`; health notes a guard that could not
  power off, and stopping turned on under root.
- **Smart plug in the Mac app (opt-in).** Settings gains a Smart plug section
  (Shelly Gen2 and Gen1, Tasmota, Home Assistant). When the server is
  unreachable the banner offers Power on (off, 10 s, on; refused above a
  draw threshold, 20 W by default) and Force restart (confirmed), and retries
  a failed "on" so the plug is not left off. Credentials are in the Keychain.

### Setup

- **Installer.** `install.sh` sets up the config, an access token, the systemd
  user service and `pikneo` in one command, and prints the URL to connect to.
- **Update and uninstall.** `install.sh --update` (database backup,
  fast-forward pull, config check before the restart) and `uninstall.sh` (with
  `--purge`); `uninstall.sh --purge` also removes damaged and pre-restore
  database copies. A CI job installs, updates and uninstalls on a clean
  runner, a tag-triggered release workflow builds a multi-arch Docker image
  and an unsigned macOS zip, and a Homebrew formula installs `pikneo`.
- **Settings page.** Price, alerts and the sleep timer can be set from the
  dashboard and apply without a restart. Changes are stored in `settings.json`,
  which overrides `config.toml`. New `/api/settings` (GET, POST, DELETE), admin
  scope, limited to a whitelist of keys. A helper works a rate out from a bill.
- **First-run setup.** An admin who opens a dashboard that has not been set up
  sees a dismissible "Finish setting up" panel (price, alerts, accuracy), each
  step opening Settings on its tab, with a short lead-in on the Price and
  Alerts tabs while those are untouched. `GET /api/settings` gains `setup`
  (admin only: `done` and per-step `steps`, decided from `settings.json` and
  from differences against the built-in defaults) and a new web-editable
  `ui.setup_done`, set by Dismiss.
- **Connect a device.** A "Connect" button gathers the Mac app pairing link,
  the phone address and the `pikneo` commands, backed by `GET /api/pairing`
  (admin scope; returns only the token the request itself presented, `null` for
  a credential-less loopback request) and `POST /api/alerts/test` (a plain test
  notification, once a minute, 409 without a channel).
- **Price from a contract.** The Settings page can read the price out of a
  contract PDF. The text is extracted and redacted on the machine
  (`POST /api/contract/text`, using `pdftotext` or optional `pypdf`). The
  person reviews it, and only that text goes to an OpenAI-compatible model
  configured in a new file-only `[llm]` section
  (`POST /api/contract/analyse`). Pikneo converts the model's raw figures
  itself, keeps only figures whose quotes appear in the text, and fills in
  the form without saving. `GET /api/settings` gains `contract` (admins only).
- **Docker.** A `Dockerfile` and `docker-compose.yml`. The entrypoint writes a
  config on first start with a token from `PIKNEO_TOKEN` or a generated one.
  The image includes poppler-utils for the contract reader. GPU and RAPL
  passthrough are documented but untested.
- **Demo mode.** `python3 pikneo.py --demo [--port N]` runs the daemon and
  dashboard on any OS with synthetic data (with a time-of-use tariff) and
  nothing written outside a temp directory. `tests/test_dashboard.py` uses it
  to smoke-test every route, the page script (node) and a headless-Chrome
  render. `--port` is new for normal runs too.
- **Privacy statement.** `PRIVACY.md` sets out what is stored and where, every
  outbound request and the setting that enables it, the contract reader's data
  path, and how to remove data.

### Integrations

- **Exports.** `/api/history?format=csv`, and `GET /metrics` in Prometheus
  text format behind the same token rule as the API.
- **MQTT and Home Assistant (opt-in).** `[mqtt] host` publishes the readings
  with Home Assistant discovery, using a small built-in MQTT 3.1.1 client.
  Checked against a Mosquitto 2 broker, not against a Home Assistant instance.
- **Several machines in one view.** `[peers] hosts` makes one instance poll
  its peers; new `/api/peers` and an "All machines" card on the dashboard.
- **AMD GPUs.** Cards driven by `amdgpu` are read from sysfs next to any NVIDIA
  cards. Tested against a fake sysfs tree only, not on hardware.
- **A versioned API.** Every `/api/*`, `/healthz` and `/metrics` response
  carries `X-Pikneo-Api: 1` (and `/api/now` has `meta.api`). `GET /api`
  lists every route from one table that a test checks against the handler, and
  `docs/api.md` is generated from it (`--api-docs`).

### Dashboard

- A 90-day range, meter bars that line up, and no overlapping chart labels.
- **Install on a phone.** A web app manifest and icons (`/manifest.webmanifest`,
  `/icon.svg`, `/icon-192.png`, `/icon-512.png`, `/apple-touch-icon.png`, the
  only routes served without a token) let a phone add the dashboard to its home
  screen.
- `dev.py` serves the local `dashboard.html` against a running Pikneo and
  reloads on save.

### Terminal client

- **`pikneo --host`.** `pikneo --host my-server` (or `my-server:PORT`) reads a
  server over ssh, the same as running `pikneo` on it. It needs no token and no
  exposed port, works with `-w`, `--json` and `pikneo run`, and reuses one ssh
  connection between refreshes.
- **A new look.** A mascot, a state chip, the same spoken sentence as the
  dashboard, GPU/CPU/REST bars on one shared watt scale, readouts and a
  one-line cost summary, in the dashboard's colours (24-bit when `COLORTERM`
  allows, else 256-colour). New `--no-color` and `--color`; `NO_COLOR` and
  piping give plain text.

### Menu bar app

- A mascot for an icon, shown in the menu bar and tinted by state.
- **A popover in the dashboard's style.** The same palette in light and dark,
  a state chip, a watts dial, the same one-sentence status line (including the
  run in progress), a one-line cost summary under it (today, month, projected,
  idle this month), every active alert, and one collapsible "Where it goes"
  card that starts folded but still shows a one-line summary and any warning.
  The menu bar icon stays one colour per state.
- A macOS notification when the server raises its idle alert and when it
  clears, with a setting to turn it off.
- A Wake button (Wake-on-LAN, same local network only) while the server is
  unreachable. A real wake has not been tested.
- **Pair by link.** The app registers `pikneo://pair?url=…&token=…` and,
  after a Connect/Cancel confirmation (never silent), stores the server and
  token as Settings does.
- **The token stays with its server.** The app refuses any redirect that leaves
  the exact origin (scheme, host and port) and reports "The server redirected
  to another address". The Keychain entry is keyed by origin rather than host,
  and an existing entry is moved over automatically for the configured server.
  The Keychain is read once per launch, not once per poll.

### Platforms

- **Experimental: monitoring an Apple Silicon Mac.** `python3 pikneo.py` runs
  on macOS (arm64) by hand: CPU and GPU power come from the SoC's IOReport
  energy counters without root (`power.source` `"ioreport"`, neural engine and
  DRAM folded into the CPU term, described in `power.source_detail`), GPU load
  from IOKit, CPU load, memory and uptime from mach and sysctl, network from
  `netstat`. The wall figure keeps its formula with Mac defaults (6 W baseline,
  0.87 efficiency) and an `info` health note that it is an estimate;
  `power.on_battery` reports a laptop on battery (macOS only). A failed IOReport
  read makes that interval's total unknown, never smaller. The dashboard hides
  GPU temperature and memory panels that have no reading instead of showing
  zeros. Intel Macs are refused with a clear message, and `install.sh` points
  macOS users at the manual run. Verified on an M1 Pro, macOS 15.7 only.

### Robustness and security

- **Storage, clocks and recovery.** Failed database writes are rolled back
  whole, held in memory up to `gap_max_s` and written on recovery
  (`storage_failing` in health); a damaged database is moved aside, never
  deleted (`database_replaced`); SIGTERM checkpoints and closes the database.
  New `--check`, `--backup FILE` and `--restore FILE`.
- **Clocks and time zones.** Durations follow a steady clock, so clock steps
  neither invent nor drop energy or trip timers; half-hour time zones bucket by
  local hour.
- **Fixed:** the 24 h history failed on a sample with an unreadable meter.
- **Security review before the first public release.** See `SECURITY.md` for
  the model. Fixed: a web page could read every reading, run and command line
  through the loopback exemption by DNS rebinding (a keyless loopback request
  now needs a `Host` that names this machine, else `403`); with TLS on, one
  client that connected and sent nothing stopped the accept loop for everyone
  (the handshake now runs in the connection's thread); requests have a 30 s
  socket timeout and at most 64 run at once; the contract redactor was
  quadratic on long digit or letter runs (a crafted PDF could hold a CPU for
  days) and `pdftotext` reads at most 100 pages; a meter or price source
  sending `NaN` or `Infinity` poisoned the stored totals; responses from
  configured endpoints are capped at 1 MB and a redirect to another host (which
  would carry a peer token or meter header along) is refused; run CSV cells
  starting with `=`, `+`, `-` or `@` are defused; a `?token=` is never logged
  and a 500 no longer returns the exception; the page sends a hash-based
  Content-Security-Policy, `X-Frame-Options: DENY`, `nosniff` and
  `Referrer-Policy: no-referrer`; the database, keys file, Docker config and
  update backups are created 0600 (`UMask=0077` in the unit); `pikneo` strips
  terminal control sequences from server text.
- **Fixed:** the README said the contract PDF is "never sent anywhere"; the
  browser uploads it to the Pikneo server, and never to the model.

## 0.1.0 — 2026-09-07

First versioned release. Everything before this was unversioned development.

### Security

- **An empty `server.token` no longer authorises every client.** The check
  returned success before comparing anything, so binding to `0.0.0.0` without a
  token served all data to anyone who could reach the port — the opposite of
  what the config comment promised. An unset token now denies remote requests,
  and that combination refuses to start at all, exiting before the socket opens.
- **A reverse proxy on the same host no longer disables authentication.**
  Proxied requests arrive from `127.0.0.1` and so satisfied the loopback
  exemption, meaning following the README's own TLS advice removed
  authentication entirely. Forwarding headers are now believed only from
  addresses in `server.trusted_proxies`.
- Named API keys in `server.keys_file`, stored hashed and revocable one at a
  time, via `--add-key` and `--revoke-key`. `server.token` still works as a
  one-key shorthand.
- Optional TLS via `server.tls_cert` and `server.tls_key`, validated at startup.
- Repeated wrong keys from one address are slowed. A correct key is never
  delayed, so one bad client cannot lock out the rest.
- `?token=` still works but warns: it reaches browser history and proxy logs.

### Correctness

- **A failed sensor read is no longer recorded as zero consumption.** A driver
  hiccup used to lower recorded energy and cost silently. Incomplete intervals
  now contribute no energy and are counted as missing time, with `coverage`
  reported per period.
- **Every GPU and every CPU package is read**, not just the first. A multi-GPU
  or multi-socket host previously reported one device's draw as the whole
  machine's.
- **Editing the tariff no longer rewrites history.** Standing charges are
  recorded per day as they are sampled; all three periods now apply the same
  rule, so "all time" means all electricity.
- Period windows are half-open and normalised to local midnight, so a
  daylight-saving day ends where the calendar says.

### Added

- **Wall meters.** `[meter]` reads a real meter over HTTP (Tasmota, Shelly,
  Home Assistant) or NUT (UPS), making the headline number a measurement rather
  than a model, and reporting `residual_w` so `baseline_w` and
  `psu_efficiency` can be calibrated.
- A `health` block on `/api/now` and `/healthz`: sampler state, meter and
  sensor availability, coverage, and the live CPU/GPU sources.
- `gpu.devices[]` for per-card detail alongside the host aggregate.
- A macOS menu bar client, in `macos/`.
- `pwr` reads `POWERMON_TOKEN`, so it can reach a remote instance, and
  distinguishes a rejected token from an unreachable server.
- MIT licence and CI running the Python and macOS suites.

### Changed

- **GPU telemetry comes from NVML rather than forking `nvidia-smi`**, cutting
  daemon CPU from 2.35 % of a core to 0.25 % (47 ms per sample to 5 ms) on the
  reference box. `nvidia-smi` remains the fallback.
- The published overhead figure was corrected: it had claimed 0.2 % of a core
  and 22 MB, against a measured 2.55 % and 35 MB, before the NVML change fixed
  the underlying cost.
- The dashboard reports failed requests instead of silently holding stale
  numbers, and shows health, coverage and per-GPU rows.
