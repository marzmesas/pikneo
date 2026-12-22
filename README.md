<p align="center">
  <img src="macos/Pikneo/Resources/Assets.xcassets/AppIcon.appiconset/icon_128x128@2x.png" width="128" alt="Pikneo icon">
</p>

<h1 align="center">Pikneo</h1>

<p align="center">
  <b>What your GPU box is drawing right now, and what it is costing you.</b><br>
  A tiny power, resource and cost monitor for Linux training machines.
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#electricity-price">Electricity price</a> ·
  <a href="#alerts">Alerts</a> ·
  <a href="#remote-access">Remote access</a> ·
  <a href="#how-accurate-is-it">Accuracy</a> ·
  <a href="#api">API</a>
</p>

<p align="center">
  <img src="docs/dashboard.png" width="820" alt="The Pikneo dashboard in demo mode (synthetic data, not a real machine)">
</p>

## What you get

- **Watts at the wall, live**, split into GPU, CPU and everything else, from
  real sensors where the host has them.
- **Real money**: cost per hour, today, this month and projected, at a flat,
  time-of-day or market price; the idle share (what it cost to leave the
  machine on while not training); CO2 if a grid factor is set.
- **Cost per training run**, with who ran it (user, container, command), and
  `pikneo run -- <command>` to price any single command. A **When to run** view
  shows when it is cheapest to start a job.
- **Alerts** to a phone or a webhook for idle draw (the limit can tune itself),
  GPU and CPU temperature, disk usage and a monthly budget, and a **weekly
  digest** of what the machine cost.
- **Sleep when idle**, and a Wake button in the macOS app.
- **Three ways to look**: a web dashboard, `pikneo` in the terminal and a macOS
  menu bar app, plus a Settings page for price, alerts and sleep-when-idle,
  applied without a restart.
- **Runs on Linux** with NVIDIA or AMD GPUs (AMD is not verified on hardware)
  and, experimentally, on Apple Silicon Macs.
- **Several machines** in one view, Prometheus, MQTT with Home Assistant
  discovery, and CSV export.
- **One Python file, no dependencies**, plus a Docker image. It uses 0.25 % of
  one core and about 35 MB of RAM, and runs at low priority so it never
  competes with a training job. Nothing leaves the machine unless a feature
  that sends something is switched on ([PRIVACY.md](PRIVACY.md)).

## Quick start

> **Renamed from powermon.** An install from before the rename updates with
> `git pull && ./install.sh --update` in its checkout (run the pull first: the
> old updater does not know the new file names; if it was run anyway it stops
> with `No module named 'powermon'`, leaving the old service running, and
> running `./install.sh --update` once more finishes the job). That swaps `powermon.service`
> for `pikneo.service`, links the client as `pikneo` and `pik` (`pwr` goes),
> and keeps everything else: `config.toml`, `settings.json`, the token and keys,
> and the history, which stays in `powermon.db` under its old name. If the new
> service does not come up, the update puts the old one back and says so. For
> this release the old names are still accepted: the `X-Powermon-Token` and
> `X-Powermon-Write` headers, the `powermon_token` cookie, `POWERMON_TOKEN` and
> `POWERMON_ACCESS_LOG`, and `powermon://` pairing links in the Mac app.
> Renamed with no alias: the Prometheus metrics (`powermon_*` is now
> `pikneo_*`), the MQTT topic and Home Assistant ids, and the Docker Compose
> volume (`pikneo-data`; see [Docker](#docker) to keep the old one).

### Try the demo

On any OS with Python 3.10+, `python3 pikneo.py --demo` starts the dashboard
at http://127.0.0.1:8787 (or pass `--port N`) with synthetic data: a machine
called `demo-server` with one GPU, 30 days of history, about 40 past training
runs, and a live loop of 90 s idle then 150 s of training. A "DEMO DATA" badge
marks it. It reads no config, touches no sensors or network, and keeps
everything in a temporary directory that is deleted on exit.

### Install on Linux

On the Linux machine to measure (Python 3.10+, systemd):

```sh
git clone https://github.com/marzmesas/pikneo.git ~/pikneo
~/pikneo/install.sh
```

The installer creates `config.toml` with a fresh access token, starts Pikneo
as a systemd user service that survives logout and reboot, links the client into
`~/.local/bin` as `pikneo` and, shorter, `pik`, and prints the URL and token to use from other devices.

| Flag | Effect |
|---|---|
| `--local` | listen on `127.0.0.1` only, no token |
| `--rapl` | also install the udev rule for [measured CPU power](#measured-cpu-power) (needs sudo) |
| `--update` | existing install: see [Updating and removing](#updating-and-removing) |

Running it again never touches an existing `config.toml`.

Then:

1. **Open the dashboard** at <http://localhost:8787>, or at the URL the
   installer printed from another device.
2. **Follow "Finish setting up"**, the panel at the top of a new dashboard. Its
   three steps each open Settings on the right tab: the
   [electricity price](#electricity-price) (until then costs use a placeholder
   of 0.15 per kWh), an [alert](#alerts) (the suggested one learns what idle
   costs and pushes to an ntfy topic, with a test button), and
   [accuracy](#how-accurate-is-it). **Dismiss** hides it for good; so does
   finishing all three, or configuring everything in `config.toml`.
3. **Connect other devices** with **Connect** in the header: see
   [Connect a device](#ways-to-look-at-it).

It works without a GPU (the GPU panels hide themselves) and without readable
CPU energy counters (CPU power is then estimated).

### Docker

```sh
docker compose up -d
```

On first start the container writes `config.toml` into the `pikneo-data`
volume and prints a generated token to the log: `docker compose logs pikneo`
shows `pikneo: generated access token: ...`. Set `PIKNEO_TOKEN` in the
environment before `up` to choose the token instead. Open
`http://localhost:8787/?token=YOUR_TOKEN` once to set the cookie.

A Compose setup from before the rename to Pikneo kept its data in the volume
`powermon-data`, and the file now names `pikneo-data`. To carry the data over
(Compose prefixes volume names with the project, by default the folder name),
copy it once before the first `up`:

```sh
docker volume create <project>_pikneo-data
docker run --rm -v <project>_powermon-data:/from -v <project>_pikneo-data:/to \
    python:3.12-slim cp -a /from/. /to/
```

The copied `config.toml` still points at `/data/powermon.db`, which is copied too.

Inside a container, CPU and memory come from the kernel's `/proc`, and CPU power
is estimated from utilisation unless `/sys/class/powercap` is mounted (see the
commented lines in `docker-compose.yml`); GPU readings need the NVIDIA runtime.
GPU and RAPL passthrough are documented but untested on real hardware.

### Running on a Mac (experimental)

On an Apple Silicon Mac, run the daemon by hand; there is no service installer
for macOS yet (`install.sh` refuses), so it stops when the terminal does:

```sh
python3 pikneo.py config.toml     # or with no argument: built-in defaults
```

What is measured, without root: CPU and GPU power from the SoC's own energy
counters (Apple's private IOReport API, the one `powermetrics` reads; a macOS
update may break it, and the daemon then reports the power as unknown rather
than guessing), with the neural engine and DRAM folded into the CPU figure; GPU
load; CPU load, memory, disk, network, load average and uptime. Not read: CPU
and GPU temperatures, clocks and fan, and the Wake-on-LAN address. The wall
figure is still (CPU + GPU + baseline) / efficiency, with Mac defaults (6 W
baseline, 0.87 adapter efficiency) unless `config.toml` sets them, so it is an
estimate built from measured SoC power: calibrate it against a plug meter.
`power.on_battery` says when a laptop is running on battery; energy is counted
either way. Intel Macs are not supported (they lack these counters); `--demo`
works on any Mac.

### Updating and removing

```sh
~/pikneo/install.sh --update      # back up the database, git pull --ff-only, check the config, restart
~/pikneo/uninstall.sh             # stop and remove the service and the pikneo and pik links
```

`--update` stops before changing anything if tracked files have local edits, and
leaves the old service running if the config fails the new version's checks.
It keeps the 3 newest database backups (`pikneo.db.bak-<date>`, or
`powermon.db.bak-<date>` for a database from before the rename, which keeps its
name).
`uninstall.sh` deletes no data: it prints what is left (checkout, `config.toml`,
database, `settings.json`, keys file, the udev rule, lingering) and how to remove
each. `uninstall.sh --purge` additionally deletes the database with its
`-wal`/`-shm` files and backups, `settings.json` and the keys file, after
listing them; it keeps `config.toml` and the checkout.

### Homebrew (terminal client only)

`Formula/pikneo.rb` installs just the client, as `pikneo` and `pik`. There is no tap yet, so install it from a
checkout:

```sh
git clone https://github.com/marzmesas/pikneo.git && cd pikneo
brew install --formula ./Formula/pikneo.rb
```

Its checksum is a placeholder until the first tagged release (see the comment in
the file).

## Ways to look at it

| Client | What it is |
|---|---|
| **Web dashboard** | served by Pikneo itself; the full view, including history |
| **`pikneo`** (or `pik`) | terminal readout in the dashboard's colours: `pikneo` (snapshot), `pikneo -w` (live), `pikneo --json`, `pikneo run -- <command>` ([prices one command](#training-runs)), `pikneo prices` and `pikneo run --when-cheap` ([when to run](#when-to-run)). `--no-color` (or `NO_COLOR`, or piping) gives plain text; `--color` forces colour for `less -R`. For a remote instance set `PIKNEO_TOKEN` or pass `--token`. `pikneo --host my-server` reads a server over ssh, as if `pikneo` had been run on it: no token and no open port needed, and it works with `-w`, `--json` and `pikneo run` |
| **On a phone** | the dashboard is a web app: open it in the phone's browser and choose *Add to Home Screen* (Safari: Share, then Add to Home Screen; Chrome: menu, Install app). It opens full screen with the Pikneo icon. The manifest and icons are served without a token, since a browser may fetch them without the cookie; everything else still needs one. There is no offline mode: it needs the daemon to be reachable, as the dashboard does |
| **macOS menu bar app** | wall watts in the menu bar (the icon turns blue while training, yellow while an alert is active, red when the server is unreachable) and a compact panel: a watts dial, the state, one spoken sentence, a cost line (today, month, projected, idle this month), and one collapsible "Where it goes" card with GPU, CPU and rest watts, temperatures, VRAM and RAM. It shows active alerts, sends a notification when the idle alert starts and clears, and has a Wake button while the server is unreachable. See [`macos/`](macos/README.md) |

**Connect a device.** The **Connect** button in the dashboard header (admin
access only) gathers what each client needs: a `pikneo://pair` link that the
menu bar app asks you to confirm, the dashboard address to open on a phone
(from another machine it is that machine's network address; `localhost` will
not do), and the two `pikneo` commands. The token shown there is the one the page
itself is signed in with, read back from `GET /api/pairing`, which never returns
any other credential; it is kept in that dialog only while it is open.

Plain-text output of `pikneo --no-color`:

```
  ϟ   pikneo  my-server  [IDLE]              updated 23:52:19
 (◉)  104 W   €0.016/h
  ‿   Idle at 104 W. That is €0.38 a day for doing nothing.

 GPU  ██░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░   29 W   42 °C
 CPU  ███░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░   30 W   45 °C
 REST ████░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░   45 W
      0                                     500 W

 VRAM 22.6/24 G · RAM 5.5/31 G · DISK 41 %
 TODAY €0.36 · MONTH €2.99 · PROJECTED €11.48
```

The dashboard shows:

- **Hero**: watts at the wall right now, cost per hour, cost if it ran all month.
- **Meters**: GPU power against its power limit, GPU load / memory, CPU power,
  RAM, disk.
- **Tiles**: today, month to date, projected month, **idle share** (what it cost
  to leave it powered on and not training), all time.
- **Charts**: power draw stacked by component, kWh + cost per hour/day,
  temperatures. 24 h / 7 d / 30 d / 90 d. Every chart has a table view and a
  tooltip; arrow keys move the crosshair.
- **Training runs**: the latest runs with their energy and cost.
- **GPU processes**: what is actually on the card.
- **Alerts and the sleep countdown**, when active.

## Configuration

The electricity price, the carbon factor, the alerts, sleep-when-idle and the
two calibration constants can be set from the dashboard: **Settings** in the
header (tabs Price, Alerts, Sleep and Accuracy). Changes apply at once, without
a restart, and are saved to `settings.json` next to `config.toml`
(`server.settings_file` moves it). That file overrides `config.toml` key by key
and is the only file the page ever writes, so `config.toml` and its comments are
left exactly as written. A field changed from the page shows a **reset**
control, which drops the override so the `config.toml` value applies again;
deleting `settings.json` resets everything.

Changing settings needs an admin key, or a browser on the machine itself
(addressed by IP, `localhost` or the machine's name). A `read` key sees the
values with the ntfy and webhook URLs blanked. `server.settings_writable = false`
turns the page's write access off entirely.

Some settings are deliberately file-only, because a web form that could change
them would be a bigger privilege than "change a price":

- `suspend.command`, because it is executed;
- `tariff.dynamic_url`, `dynamic_json_path` and `dynamic_headers`,
  `carbon.url`, `json_path` and `headers` (so the `http` carbon source is not
  offered on the page), and everything in `[meter]`, because the daemon fetches
  those URLs with those headers;
- `[server]` (access control itself) and `[sampling]`;
- `[peers]`, `[mqtt]` and `[llm]`, which hold credentials and name hosts to
  connect to;
- `[cpu]` (the CPU model's constants), `[gpu]` and `[activity]`.

For these, edit `config.toml` and restart:

```sh
systemctl --user restart pikneo
```

[`config.example.toml`](config.example.toml) documents every key.
`./pikneo.py --show-config` prints the effective configuration, overrides
included, with the token and secret URLs redacted.

| Section | What it controls | Settings page |
|---|---|---|
| `[tariff]` | what a kWh costs: see [electricity price](#electricity-price) | yes, except the dynamic URL, path and headers |
| `[carbon]` | grams of CO2 per kWh: see [carbon](#carbon) | yes, except the `http` source and its URL, path and headers |
| `[power]` | the wall-power model's baseline and PSU efficiency, and the date they were calibrated: see [calibrating](#calibrating-against-reality) | yes |
| `[alerts]` | idle draw, temperature, disk and budget pushes, and the digest: see [alerts](#alerts) | yes |
| `[suspend]` | sleep when idle: see [sleeping when idle](#sleeping-when-idle) | yes, except `command` |
| `[ui]` | `setup_done`, whether the first-run panel was finished or dismissed: see [install](#install-on-linux) | yes (the panel's Dismiss sets it) |
| `[activity]` | what counts as "training" rather than idle but powered on: see [training runs](#training-runs) | no |
| `[cpu]` | the CPU power model's constants: see [how accurate is it](#how-accurate-is-it) | no |
| `[gpu]` | `enabled`: set to `false` to ignore GPUs; see [how accurate is it](#how-accurate-is-it) | no |
| `[meter]` | a real wall meter: see [using a real meter](#using-a-real-meter) | no |
| `[sampling]` | interval, how long raw samples are kept, the longest gap still counted: see [storage](#reference) | no |
| `[peers]` | other Pikneo machines to show: see [several machines](#several-machines) | no |
| `[mqtt]` | MQTT publishing and Home Assistant discovery: see [Home Assistant and MQTT](#home-assistant-and-mqtt) | no |
| `[llm]` | the model that reads prices from a contract: see [from a contract](#from-a-contract) | no |
| `[server]` | address, port, token, keys, TLS: see [remote access](#remote-access) | no |

## Electricity price

`[tariff]` covers the three ways electricity is sold; pick the one on the bill.

| `mode` | Contract | Set |
|---|---|---|
| `flat` | one price all day | `rate` |
| `tou` | fixed prices by time of day | `tou_weekday`, optionally `tou_weekend` and `tou_holidays` |
| `dynamic` | the price follows the market | `dynamic_source`, and usually `dynamic_surcharge` |
| `none` | cost is not tracked | nothing |

A dynamic price can come from three places:

| `dynamic_source` | Covers | Needs |
|---|---|---|
| `energy-charts` | day-ahead spot prices for European bidding zones (Fraunhofer ISE, CC BY 4.0) | `dynamic_zone`, e.g. `DE-LU` |
| `pvpc` | Spain's regulated consumer price (Red Eléctrica) | nothing |
| `http` | anywhere: the current price from any JSON endpoint, such as a Home Assistant sensor from the supplier's integration | `dynamic_url`, `dynamic_json_path` |

A spot price is not what is paid: contracts add grid fees, levies and a margin
per kWh. Put that sum in `dynamic_surcharge`. `tax_pct` is then added to every
price in the section, so leave it at 0 if the figures typed already include
tax.

`standing_charge_per_day` adds a fixed daily fee, and `dynamic_scale` multiplies
a source that reports in other units (`0.01` for cents). `rate` is also the
fallback in `tou` and `dynamic` modes.

Dynamic mode needs outbound HTTP(S). While a price cannot be fetched the daemon
bills at `rate` and says so in the health banner. Each hour is stored with the
price it was billed at, so changing the tariff changes what is paid from then
on, never what a past hour cost.

### From a bill

Settings, Price, "Work it out from a bill" computes the price from a bill: enter
the kWh used in the period and the energy charge for it, and optionally the
fixed charge per month, and **Fill in** sets `rate` (charge divided by kWh) and
the standing charge per day (monthly charge x 12 / 365). Nothing is saved until
**Save**. Use amounts with taxes included, or leave taxes out and set `tax_pct`
instead, not both.

### From a contract

The Settings page (Price tab, "Read it from your contract") can fill in the
price from an electricity contract, using a language model that is configured
for it. It works in three steps, and each one stops so the result can be
checked:

1. **Text, on the Pikneo machine.** Pick the PDF. The browser uploads it
   to the Pikneo server (when the dashboard is open on another device, it
   crosses the network, in plain HTTP unless TLS is set up). Pikneo pulls
   the text out there (`pdftotext` from poppler-utils, or the `pypdf` module if
   that is installed instead), removes what it recognises as personal data,
   and shows the result. The PDF is not stored, and never goes to the
   model or anywhere else. A scanned PDF has no text to pull out: paste the
   price section instead.
2. **Analysis, by the configured model.** When Analyse is pressed, the text in
   the box, exactly as left after any edits, is sent to the endpoint in `[llm]`.
   Nothing else is sent. The model is asked for the figures as written, each
   with the words it took them from. Pikneo then does the arithmetic itself
   (cents to whole units, per month to per day, VAT). It drops any figure
   whose quoted words are not in the text, and any figure outside a
   plausible range.
3. **Save.** The figures are filled into the form and listed with their
   quotes. Nothing changes until they are checked and Save is pressed.

Redaction replaces IBANs, BICs that are labelled as such, e-mail addresses,
phone numbers and long digit runs (customer, contract and meter numbers) with
`[IBAN]`, `[EMAIL]`, `[PHONE]` and `[NUMBER]`. Prices, percentages, dates and
times are kept. **Names and postal addresses are not removed**, because no
pattern can tell them from other words, so delete them in the preview before
pressing Analyse.

Free hosted models may keep what they receive, or train on it. A model
running on the local network is the private choice. Any OpenAI-compatible
chat-completions endpoint works. These `base_url` values are only examples;
take the model id from the provider's own catalogue:

```toml
[llm]
base_url = "https://integrate.api.nvidia.com/v1"   # NVIDIA
# base_url = "https://openrouter.ai/api/v1"        # OpenRouter
# base_url = "http://127.0.0.1:11434/v1"           # Ollama on this machine
api_key = ""       # empty for local servers that need none
model = ""         # the provider's model id
timeout = 60.0
```

Some hosted models reason at length before answering, which is slow and can
use up the whole reply. `extra_body` adds fields to the request as one JSON
object; on NVIDIA's endpoint this switches the reasoning off:

```toml
extra_body = '{"chat_template_kwargs": {"enable_thinking": false}}'
```

The setting is specific to the provider, so leave it out unless the analysis
is slow or fails with "used its whole reply budget".

`[llm]` can only be set in `config.toml`, never from the web, because it
holds a key and names a host the daemon sends data to. `--show-config` hides
the key. An admin key is needed to use the feature, and Pikneo runs one
analysis at a time and at most six a minute, because each one may use up the
operator's quota. The Docker image includes poppler-utils.

### Carbon

CO2 is recorded with the energy, hour by hour, the way the price is: each hour
stores the grams emitted at the intensity in force then, so a later change of
setting never rewrites a closed hour. `[carbon] source` chooses where the
intensity comes from:

- `fixed` (the default when `g_per_kwh` is set): one grams-per-kWh figure
  supplied by the electricity supplier or grid operator.
- `energy-charts`: the live emission factor of a country's grid (`zone = "de"`),
  from Fraunhofer ISE's [Energy-Charts](https://energy-charts.info) `co2eq`
  series, in 15-minute steps. It is published about two hours behind real time,
  so the newest measured value stands in for the present for at most three
  hours; past that the intensity is unknown. The data is CC BY 4.0: attribution
  to Energy-Charts.info is required. The endpoint is not listed in the
  service's OpenAPI document, so it may change without notice.
- `http`: any JSON endpoint returning the current g/kWh (`url`, `json_path`,
  `headers`, read every 15 minutes). File-only, like other URLs the daemon
  fetches.
- `none`: no CO2 figure.

While a live source has no value, energy is still recorded but no grams are, and
the period reports `co2_coverage`, the share of its energy that has a figure.
Below 99 % the dashboard shows "at least" with the share, for example
"≥ 12.3 kg CO2 (87 % of the energy)", and the digest says "at least": a partial
figure is a floor, never a complete number. Hours recorded before this existed
have no stored grams and keep being read at `g_per_kwh`, so existing figures do
not change. `0` with no source reports no CO2 at all, because an unknown factor
is not a zero. There is no fallback to `g_per_kwh` for hours a live source
misses: marking them as estimates would need its own record.

## Training runs

A run is a continuous busy stretch (see `[activity]`): it starts once the GPU
has been busy for `run_min_s`, so a blip is not a run, and ends once it has been
idle for `run_gap_s`, so a pause between epochs does not split it. Each run
records its start, end, energy, cost at the price in force at the time, peak
and average draw, and the GPU process, user, container and command line seen
most often. Intervals where the GPU could not be read add no energy. The
dashboard lists the latest runs, and `/api/runs?format=csv` exports them. A run
still open when the daemon stops is closed at its last recorded update.

**Who and what.** For each GPU compute process the daemon reads `/proc` (never a
daemon socket, never `docker`): the owning user, the container (a Docker,
containerd, podman or Kubernetes id from the cgroup), and the command line, with
values after `--token`, `--password`, `--api-key`, `--key` and `KEY=value`
arguments whose key contains TOKEN, SECRET, PASSWORD or KEY masked, cut to 120
characters. Each field is blank when it cannot be read: the process may have
exited, or `/proc` may hide other users' processes (`hidepid`). A container is
shown by its short id (12 characters); its name appears only when the daemon can
read Docker's `/var/lib/docker/containers/<id>/config.v2.json`, which usually
needs privileges. Command lines are stored in the database unless
`activity.record_commands = false`, which stores and returns none; the masking is
always on. `/api/runs/summary` groups the last N days by user, container or
process, and the dashboard shows it for 30 days.

**Names and tags.** A run can be labelled and tagged while it runs or afterwards,
from the dashboard ("label…" on a row, admin only) or
`POST /api/runs/<id>` with `{"label": "resnet baseline", "tags": "vision, lr-sweep"}`
(label up to 80 characters; up to 8 tags of letters, digits, `-_.`, each up to
24; an empty string clears). History is never deleted from here. Filter with the
box or tag chips above the table (`/api/runs?tag=` and `?q=`), and tick two or
three runs to compare duration, energy, cost, draw and cost per hour against the
first.

To price a single command, whether or not the GPU is involved:

```sh
pikneo run -- python train.py     # prints duration, kWh and cost afterwards
pikneo run --label "baseline" --tag vision -- python train.py
```

It opens a [tracked run](docs/tracking.md) for the command, with the label and
tags given, keeps it alive while the command runs, closes it as `done` or (on a
non-zero exit) `failed`, and prints the duration, energy, cost and, when known,
CO2 and the energy above idle. The figure is the whole machine over the
command's time, so it includes anything else running meanwhile (runs open at the
same time share it). The command's exit code is passed through. Against an older
server without tracked runs it falls back to the difference of the all-time
totals before and after, and labels the detected run that overlaps the command
most; if the daemon cannot be reached the command still runs and `pikneo` says
the cost could not be measured. It needs an admin token when the server is
remote; over `--host` the requests go to the server's loopback.

### From your training code

With Weights & Biases or MLflow, one added line is enough:

```python
import pikneo
pikneo.autolog()      # every W&B / MLflow run becomes a tracked run

import wandb
wandb.init(project="resnet")
for step in range(n):
    wandb.log({"loss": loss}, step=step)     # pikneo/* figures added to these rows
wandb.finish()
```

Without a tracker, or to choose the run's bounds yourself:

```python
import pikneo

with pikneo.track("resnet50 baseline", tags=["vision"]) as run:
    for step, batch in enumerate(loader):
        loss = train_step(batch)
        log({"loss": loss, **run.metrics()})     # cheap; safe to call every step
print(run)    # resnet50 baseline: 1 h 12 m, 0.410 kWh, €0.120, 0.160 kg CO2
```

A tracked run is one the job declares itself: the daemon books the machine's
energy, cost and CO2 to it from start to stop, whether the GPU is busy or not,
and lists it with the detected runs. It never interferes with training: if the
daemon is slow or unreachable the code carries on, the figures are simply
missing, and you get one warning. In a training environment of its own,
`pip install git+https://github.com/marzmesas/pikneo` installs just the module.

| With | One line | What it records |
|---|---|---|
| W&B, MLflow | `pikneo.autolog()` | a tracked run per tracker run, with its name, tags, link and outcome; live figures in its rows at its steps; run id in its config / tags; final figures in its summary / metrics |
| W&B, MLflow, by hand | `pikneo.track()` while their run is active | link to the run's page; final figures in its summary / metrics |
| TensorBoard | `run.log_to(writer, step)` | the live figures, as scalars |
| PyTorch Lightning | `callbacks=[pikneo.lightning_callback()]` | live figures in every logger, at Lightning's step; summary at the end |
| Hugging Face Trainer | `callbacks=[pikneo.hf_callback()]` | live figures and summary to the `tensorboard`, `wandb` and `mlflow` targets at `global_step` |
| Keras 3 | `callbacks=[pikneo.keras_callback(), ...]` (first) | the figures in each epoch's `logs` |

[docs/tracking.md](docs/tracking.md) is the full guide: every integration with an
example, what "above idle", "shared" and "lost" mean, a daemon on another
machine, and multi-GPU jobs.

## When to run

With a time-of-use or market price, the dashboard has a **When to run** card and
`pikneo` can wait for the cheapest time to start a job. Enter how long the job runs
and what it draws at the wall (pre-filled with the median of recent runs); it
shows the price over the coming hours, shades the cheapest window and says what
starting now costs against starting then.

It only knows prices as far as they are actually known: a schedule
indefinitely, a day-ahead market until what it has published (tomorrow's prices
usually appear around midday, and Pikneo fetches them once they do), an
`http` source that only reports the current price not at all. Nothing is
extrapolated, and while a dynamic source is unreachable it says so instead of
planning on the fallback `rate`. The plan assumes one continuous run at a
constant draw, and the figures are energy cost only: the standing charge is the
same whenever a job starts. With a flat tariff the card is not shown.

```sh
pikneo prices                                   # the outlook, cheapest and dearest marked
pikneo prices --full                            # every 15-minute price, not hourly rows
pikneo run --when-cheap -- python train.py      # wait for the cheapest start, then run
pikneo run --when-cheap --hours 6 --watts 450 --within 24 --max-wait 12 -- make
```

`--hours` and `--watts` default to a typical run (2 h and 300 W without
one), `--within` limits the search to the next N hours and `--max-wait`
(default 24) caps the wait. While waiting it re-checks the plan every 15
minutes. If the price does not vary, the server cannot be reached or the plan
says now, the command starts at once: the scheduler is never the reason a job
did not run. Ctrl-C while waiting exits without running it. Once started, it
behaves exactly like `pikneo run`.

## Alerts

All off until a limit is set, from **Settings** or `[alerts]`. Each alert sends
one push when it trips and one when it clears (back under for 60 s); nothing in
between, so a stuck condition cannot turn into a stream of notifications. A
sensor that cannot be read neither trips nor clears an alert.

| Alert | Keys | Trips when |
|---|---|---|
| `idle` | `idle_w`, `after_min` (10), `remind_min` (60) | wall draw is above `idle_w` watts **while the GPU is idle** for `after_min`; one urgent reminder at `remind_min` if it is still going |
| `gpu_temp` | `gpu_temp_c`, `temp_after_min` (5) | the hottest GPU is above `gpu_temp_c` for `temp_after_min` |
| `cpu_temp` | `cpu_temp_c`, `temp_after_min` (5) | the CPU is above `cpu_temp_c` for `temp_after_min` |
| `disk` | `disk_pct` | disk usage is above `disk_pct` percent, immediately |
| `budget` | `month_budget` | this calendar month's cost so far first exceeds `month_budget` (tariff currency); once per month, and a restart does not repeat it |

The `idle` limit can learn itself: tick *Learn the idle level automatically*
in Settings (or `idle_auto = true`) and the limit becomes the median wall draw
of the hours in which the GPU was idle for the whole hour, over the last 14
days, plus `idle_margin_pct` (25 by default). It needs 24 such hours and stays
off until then (`/api/now` reports `alert.learning`, for example 9 of 24). The
median is not moved by a few spiky hours, and hours spent above the limit are
left out, so a long episode cannot become the new normal. The level is
recomputed hourly. A slow drift upward that stays within the margin is learned
as normal.

Pushes go to an [ntfy](https://ntfy.sh) topic: install the app, subscribe to a
long random topic name, and put its URL in `alerts.ntfy_url`. Set
`alerts.webhook_url` as well (or instead) and every alert is also sent there as
an HTTP POST with `Content-Type: application/json` and the body
`{"title", "message", "priority", "tags", "host", "kind"}`, where `kind` is the
alert column above. It is a plain JSON POST: no service-specific formatting, so
a receiver that wants its own shape needs a small adapter in between. Only
`http://` and `https://` URLs are used, and a failed delivery is logged and
dropped. Without either URL the alerts are still reported in `/api/now`
(`alert` for the idle alert, `alerts` for every active one), shown on the
dashboard, and the menu bar app's icon turns yellow. The idle alert also
raises a macOS notification in the menu bar app (a setting there turns it off).

```sh
curl -d "pikneo test" https://ntfy.sh/<your-topic>     # check delivery
```

### Weekly digest

`alerts.digest = "weekly"` (or `"monthly"`) sends one low-priority push saying
what the machine cost: energy and cost, the idle share, the number of runs and
their hours, the most expensive run, the peak draw, the change on the period
before, CO2 when `carbon.g_per_kwh` is set, and the coverage when it fell below
99 %. Without a tariff it reports energy only. `digest_weekday` (0 = Monday)
and `digest_hour` (local, 8 by default) say when; a week is the seven days
before that day, a month is the calendar month before the 1st. It goes out once
per period, and a restart does not repeat it. If the daemon was off at the
hour, it is sent at the next start within the following 24 hours and skipped
after that. `GET /api/digest` shows the last completed period without waiting,
and Settings, Alerts has a button that pushes it marked "(test)" (once a
minute at most, and without affecting the schedule). The demo never sends.

## Sleeping when idle

Off by default. Set `suspend.after_idle_min` (minutes, `0` = off) and the box
suspends itself once **all four** of these have held continuously for that long:

1. the GPU is idle,
2. CPU utilisation is below `suspend.max_cpu_pct` (20), so a CPU-only job
   counts as work,
3. no training run is open,
4. nobody has an interactive session (no `pts`/`tty` line in `who`; SSH sessions
   count). `suspend.skip_if_logged_in = false` drops this condition.

Any violation restarts the countdown, as does a gap of over 60 s between samples,
so a machine that has just woken is not put straight back to sleep. A low-priority
notification (kind `suspend`) goes out first, then `suspend.command` runs
(`systemctl suspend` by default). If the command fails, the error is logged and
nothing is retried for another full window. `/api/now` reports
`suspend: {enabled, in_s}` and the dashboard shows a banner during the last 10
minutes. The notification is sent in the background and may not arrive before the
machine is asleep. A negative value, or an empty command while enabled, stops the
daemon at startup. A real suspend and wake have not been tested on hardware.

A systemd user service may not be allowed to suspend when no one is logged in at
the console; polkit can refuse. Try `systemctl suspend` once by hand over SSH
to see whether it is permitted (the machine will sleep if it is). If it asks for
authentication or is denied, a polkit rule for `org.freedesktop.login1.suspend`
is needed.

The macOS app's Wake button sends a Wake-on-LAN packet to `meta.mac` (shown
while the server is unreachable). That needs Wake-on-LAN enabled in firmware and
in the OS (`ethtool <iface> | grep Wake-on` should show `g`), and works only
from the same local network. A real wake has not been tested.

## Emergency controls

For a machine left unattended: stop a process that draws too much, power the
machine off, and a guard that does either on its own. **All three are off by
default**; each is turned on in `config.toml`:

```toml
[control]
stop_processes = true                 # also editable in Settings
poweroff_command = "systemctl poweroff"   # file only: it is executed

[guard]                               # editable in Settings; each limit 0 = off
gpu_temp_c = 88
cpu_temp_c = 0
power_w = 0                           # watts at the wall
after_min = 3                         # each step needs the limit to hold this long
action = "stop"                       # "notify" | "stop" | "poweroff"
```

Each needs an admin key (or a request from the machine itself), and every act
writes a line to the journal naming who asked, and pushes a notification.

**Stopping a process.** `GET /api/processes` lists every GPU compute process
and the five busiest others, each with a `start` token and whether it may be
stopped. `POST /api/processes/<pid>/stop` with `{"start": <token>}` sends
SIGTERM, then SIGKILL 10 s later if the same process is still there
(`"force": true` sends SIGKILL at once). The token is the process's start
time, so a number reused by a new process is refused. Only processes of the
user Pikneo runs as can be stopped, never Pikneo itself or anything it runs
under (its parents up to the systemd user manager), and nothing when Pikneo
runs as root. Only that process is signalled, not its process group.

**Powering off.** `POST /api/power/off` with `{"confirm": "<name>"}`, where the
name is the one `/api/now` shows as `meta.host`, runs `poweroff_command` a few
seconds after answering. **It is one way.** Nothing on the machine turns it
back on: that takes something on its local network sending Wake-on-LAN, or a
smart plug switched off and on with the firmware set to restore power after a
power loss. Set that up and try it before relying on it. `/api/processes` and
`/api/now` report `control.poweroff_ready`, logind's answer to whether the
daemon may power off without a password: `yes` only while its user has an
active session, often `challenge` otherwise, in which case the command fails
and the failure is pushed.

**The guard.** Once a limit has held for `after_min`: an urgent push saying
what happens next; after another `after_min`, for `stop`, the process most
likely to blame is stopped (the one holding the most GPU memory for GPU heat or
power, the busiest for CPU heat); after another, for `poweroff`, the machine
powers off. If nothing can be stopped it says so and goes on to the next step.
`notify` repeats its warning at most hourly. Below the limit by 5 °C (10 % for
power) for `after_min` ends it, with a push. Only readings it can make count:
an unreadable sensor is never "over", so **a dead sensor turns its limit
off**. Without a `[meter]`, `power_w` is compared with the estimated wall draw.
A gap of over 60 s between samples restarts the clock. `/api/now` shows
`guard` (`state`, `since`, `next_step_in_s`, `reason`) and `control`.

## Several machines

Every machine keeps running its own Pikneo. One of them can additionally
list the others and show them together: it polls each peer's `GET /api/now`
(sending the peer's token in the `X-Pikneo-Token` header) and the dashboard
gains an "All machines" card with a row per machine and a total.

```toml
[peers]
hosts = "nas=http://nas.lan:8787|abc123, lab=https://lab:8787"
poll_s = 15      # seconds between polls
timeout = 4      # per peer; a dead peer delays the others by at most this
```

Each entry is `name=URL`, optionally followed by `|TOKEN` (a read key from the
peer's `--add-key`). The peer's token is stored in this machine's `config.toml`,
so keep that file private (`--show-config` redacts it, and the Settings dialog
cannot change it). A peer that has not answered for three poll intervals shows
as unreachable with its last figures and how long ago they were read. Costs and
the cost total are only summed when every reachable machine uses the same
currency symbol; otherwise they show as unknown rather than a wrong sum.

A peer's own dashboard can also be read through this machine:
`GET /api/peers/<name>/<endpoint>` fetches one of the peer's read-only routes
(`now`, `history`, `runs`, `runs/summary`, `prices`, `prices/plan`, `settings`,
`processes`) with the peer's token, so a browser holds only this machine's key.
It is read-only: nothing else on the peer can be reached, secret settings come
back blank, and the peer's key needs only read scope. A peer that does not
answer, or answers with anything but JSON, gives a 502 naming it as unreachable.

With two or more machines listed, the dashboard's title becomes a menu: All
machines, this machine, then each peer. The choice is kept in the address
(`#machine=nas`, `#machine=all`), so reload and the back button keep it, and an
unknown name shows this machine. Choosing a peer shows that peer's whole
dashboard, read through this machine and read-only: settings, run editing,
stopping processes, power off, the pairing link and CSV downloads are hidden,
and a note links to the peer's own page when its `url` is known. All machines
shows the combined power, cost per hour, today and month, the per-machine table
and a stacked chart of power per machine for the chosen range. A machine whose
history cannot be read is left out of the chart and named, never drawn as zero,
and costs are not added across currencies.

## Remote access

The installer already sets a token and listens on every interface, so the URL
it prints works from any device that can reach the machine. With `--local`,
Pikneo listens on `127.0.0.1` only and an SSH tunnel is used instead.

**The rule:** clients on the machine itself (`127.0.0.1`) never need the token,
so `pikneo` keeps working unconfigured. Every other client must present it, as
`?token=…`, an `X-Pikneo-Token` header, or the `pikneo_token` cookie (for
this release also the names from before the rename, `X-Powermon-Token` and
`powermon_token`; the old cookie is replaced by the new one). Open
the URL with `?token=…` once and the cookie is set for a year. Listening beyond
loopback without a token is refused at startup. The loopback exemption holds
only when the address in the browser names this machine (`127.0.0.1`,
`localhost`, an IP address or its host name): under any other name, such as
a domain pointed at `127.0.0.1`, a token is needed there too. That is
what stops a web page from reaching the dashboard by DNS rebinding.
[SECURITY.md](SECURITY.md) sets out the whole model.

The token travels over **plain HTTP**: fine on a tailnet or a trusted LAN, not
something to expose to the internet. For that, serve HTTPS (below) or put a
reverse proxy with TLS and real authentication in front.

### Tailscale (recommended)

Puts the dashboard on a private network reachable from anywhere, with nothing
exposed to the public internet:

```sh
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
```

Then from a laptop or phone, both on the tailnet, open
`http://<your-server>:8787/?token=<your token>`. Add it to the phone's home
screen and it behaves like an app.

### SSH tunnel

Needs no token and nothing listening remotely, so it works with `--local`:

```sh
ssh -L 8787:127.0.0.1:8787 <user>@<your-server>
```

Then open <http://localhost:8787> on the laptop.

<details>
<summary><b>Choosing a bind address</b></summary>

| `server.host` | Who can reach it |
|---|---|
| `127.0.0.1` (what `--local` sets) | this machine only — SSH tunnel for anything else |
| the Tailscale IP | the tailnet only, not the LAN |
| `0.0.0.0` | tailnet **and** LAN (token still required) |

</details>

<details>
<summary><b>Named keys: one per client, revocable</b></summary>

One shared token cannot be withdrawn from a single client. Add
keys instead, and revoke them one at a time:

```sh
./pikneo.py --add-key grafana --scope read    # prints the token once
./pikneo.py --add-key laptop  --scope admin
./pikneo.py --revoke-key grafana
systemctl --user restart pikneo               # keys load at startup
```

They are stored hashed in `server.keys_file`, so that file is not itself a
credential, and the token is shown once because it is never kept. `server.token`
still works alongside them as a one-key shorthand. A `read` key can read
everything except the ntfy and webhook URLs; changing settings from the page
needs an `admin` key (see [Configuration](#configuration)).

Repeated wrong keys from one address are slowed: five free attempts, then a
delay doubling to 30 s. A correct key is never delayed, even from an address
that has been guessing, so one bad client cannot lock out the rest.

</details>

<details>
<summary><b>HTTPS</b></summary>

Set `server.tls_cert` and `server.tls_key` to serve HTTPS directly. A
self-signed certificate is fine on a tailnet:

```sh
openssl req -x509 -newkey rsa:2048 -nodes -days 825 \
  -keyout key.pem -out cert.pem -subj "/CN=$(hostname)"
```

</details>

<details>
<summary><b>Behind a reverse proxy (Caddy, nginx, Traefik)</b></summary>

Caddy, nginx and Traefik connect from this machine,
so without configuration every request they forward would look like loopback and
skip the token. Set `server.trusted_proxies` to the proxy's address and its
`X-Forwarded-For` header is used instead — from anything not listed there, the
header is ignored, so it cannot be spoofed. `server.require_token_always = true`
removes the loopback exemption entirely.

With `trusted_proxies = "127.0.0.1"` set, and Pikneo left on loopback:

```caddyfile
# Caddy: real certificate, Pikneo never exposed directly
pikneo.example.com {
    reverse_proxy 127.0.0.1:8787
}
```

```nginx
# nginx: X-Forwarded-For is what Pikneo reads, so it must be set
location / {
    proxy_pass http://127.0.0.1:8787;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
}
```

Caddy sets `X-Forwarded-For` by default; nginx does not, so the line above is
required. Without it every proxied request arrives as bare loopback and skips
the token.

</details>

## How accurate is it

```
wall_watts = (cpu_watts + gpu_watts + baseline_watts) / psu_efficiency
```

…unless a real meter is configured, in which case the wall figure is measured
directly and the table below only decides how it is attributed. See
[using a real meter](#using-a-real-meter).

| Component | Source | Trust |
|---|---|---|
| GPU watts | every card's own sensor, summed, via NVML (`nvidia-smi` if the library is missing); AMD cards from the `amdgpu` sysfs power file | **measured**, accurate |
| CPU watts | RAPL package energy counters, all sockets, if readable | **measured** (see below) |
| CPU watts | otherwise: utilisation curve `idle_w → max_w` | **estimated**, ±20 W |
| Baseline | configured constant (board, RAM, NVMe, fans) | assumption |
| PSU loss | configured efficiency | assumption |

So the total is a **good estimate, not a metered reading**. The GPU term — the
one that actually moves during training — is real; the constant terms are where
the error lives, and they mostly cancel out when one run is compared to another.
The dashboard states which CPU source is live in the header.

### Measured CPU power

Without it the CPU term is estimated to about ±20 W. To read the real energy
counters:

```sh
~/pikneo/install.sh --rapl
```

This installs `90-rapl-readable.rules`, which makes the counters readable
without root. Read the security note in that file first. Short version: the
counters were restricted because a *very* high-frequency reader can mount a
power side-channel attack against crypto on the same machine; sampling every
2 s is orders of magnitude too slow for that. Skip it on a shared host and the
estimate stays in place.

### Using a real meter

Everything above is a model. If a UPS, smart plug or metered PDU already
measures this machine, point Pikneo at it and the headline number becomes a
**measurement** — the model then only decides how to split that total between
CPU, GPU and the rest.

```toml
[meter]
type = "http"
http_url = "http://plug/cm?cmnd=Status%2010"
http_json_path = "StatusSNS.ENERGY.Power"
```

| Device | `http_url` | `http_json_path` |
|---|---|---|
| Tasmota | `http://plug/cm?cmnd=Status%2010` | `StatusSNS.ENERGY.Power` |
| Shelly gen1 | `http://plug/status` | `meters.0.power` |
| Shelly gen2 | `http://plug/rpc/Switch.GetStatus?id=0` | `apower` |
| Home Assistant | `http://ha:8123/api/states/sensor.rack_power` | `state` |
| UPS via NUT | `type = "nut"` | `ups.realpower`, else load × nominal |

Home Assistant needs `http_headers = "Authorization: Bearer YOUR_TOKEN"`, which
makes any energy entity it already knows about usable here — including meters
Pikneo has no driver for.

`power.residual_w` then reports meter minus model, in watts. That is exactly
what `baseline_w` and `psu_efficiency` are getting wrong, so they can be tuned
until it approaches zero without owning a second meter.

**One caveat:** the meter measures whatever is plugged into it. If a UPS
feeds the whole rack, Pikneo will report the whole rack as this machine.
Use a per-outlet reading, or a plug that only this machine is on.

If the meter stops answering, Pikneo falls back to the model and says so
rather than reporting a gap — `power.wall_source` flips to `model` and a
warning appears on the dashboard. A dead meter is retried occasionally rather
than on every sample, so it costs nothing while it is down.

### Calibrating against reality

Without a wall meter the wall figure is a model with two constants, the
baseline and the PSU efficiency. With a plug-in meter (a €15 one is plenty) the
dashboard fits both: **Settings, Accuracy**.

1. Let the machine sit idle for a minute, type what the plug meter shows and
   press *Take reading*. The daemon pairs it with its own CPU and GPU watts,
   averaged over the last 30 seconds.
2. Optional, and more accurate: start a heavy job, wait until the draw is
   steady, and take a second reading.
3. Press *Apply*, then *Save*. Both constants, and the date, are ordinary
   settings; they apply from the next sample.

One reading keeps the efficiency and solves the baseline. Two readings solve
both. The result is refused, with the reason, and the one-reading answer used
instead, when the two readings are under 50 W apart (too close to tell the
unknowns apart), when the efficiency comes out outside 0.60 to 0.99, or when
the baseline would be negative or above 500 W. Those almost always mean a
mistyped reading, or a CPU figure that is only estimated: without RAPL the CPU
term is off by up to ±20 W and the result inherits that, so run
`install.sh --rapl` first if possible. With a `[meter]` configured the wall
figure is already measured, and the helper tunes the constants from the meter's
own value. Past hours are **not** rewritten: each hour keeps the watts and the
price it was recorded with.

<details><summary>The same thing by hand</summary>

Idle, nothing running: read the meter, then `pikneo`, and set
`baseline_w = meter_watts * psu_efficiency - cpu_w - gpu_w`. Under full load,
`psu_efficiency = (change in cpu_w + gpu_w) / (change at the meter)`. If CPU
power still disagrees, adjust `cpu.rapl_scale` (RAPL slightly under-reads
socket draw on Zen 2). Edit `config.toml` and restart
(`systemctl --user restart pikneo`).

</details>

### Supported hosts

Only the rows marked **yes** have been run on real hardware; the rest is what
the code paths imply, marked as such rather than claimed.

| Host | Wall power | Verified |
|---|---|---|
| Linux + NVIDIA + readable RAPL | measured GPU, measured CPU, modelled rest | **yes** — Ryzen 9 3900X + RTX 3090, Ubuntu 22.04 |
| Linux + NVIDIA, no RAPL | measured GPU, **estimated** CPU (±20 W), modelled rest | **yes** — same box without the udev rule |
| Linux, no GPU | estimated or measured CPU, modelled rest | **yes** — same box with `nvidia-smi` hidden |
| Any host with a `[meter]` | **measured at the wall**, model only attributes it | **yes** — against a simulated plug |
| Multi-GPU / multi-socket Linux | summed across devices | code paths tested, no such hardware to hand |
| AMD GPU (`amdgpu` driver) | read from the driver's sysfs files: power, load, memory, temperature; **not verified on hardware**, fixture-tested only | no AMD hardware to hand |
| Intel GPU | not read; treated as no GPU | not implemented |
| NVIDIA MIG | reports the physical card; per-instance not attributed | untested, no MIG card to hand |
| macOS on Apple Silicon | **experimental**: CPU and GPU power measured through IOReport (a private API, may break with a macOS update); wall power is an estimate | **yes** — M1 Pro, macOS 15 |
| Intel Mac, Windows, *BSD | not supported as a *host* (the menu bar app is a client) | — |

`nvidia-smi` is optional: NVML is used when present and is what the daemon
prefers. On a host with no GPU and no readable RAPL, every term is modelled.

## API

The full list, with parameters and example responses, is in
[docs/api.md](docs/api.md). It is generated from the daemon's own route table
(`python3 pikneo.py --api-docs`), and `GET /api` returns the same table as
JSON. Every response carries `X-Pikneo-Api: 1`. Within an API version fields
are only added, never removed or retyped; a breaking change bumps the number.

The routes most used:

| Endpoint | Returns |
|---|---|
| `GET /api/now` | current sample, period totals, sparklines, metadata |
| `GET /api/history?range=24h\|7d\|30d\|90d` | time series for charts (`&format=csv` for CSV) |
| `GET /api/runs` | training runs with energy and cost (`&format=csv`, `&tag=`, `&q=`) |
| `GET /api/prices`, `GET /api/prices/plan` | the price over the coming hours, and the cheapest start for a job |
| `GET /api/digest?period=week\|month` | the digest for the last completed period, as it would be pushed |
| `GET /healthz` | whether the sampler runs and every meter reads |
| `GET /api/settings`, `POST /api/settings` | read and change the settings the dashboard can change (admin, write guards) |
| `GET /metrics` | Prometheus text format |

To log a run's energy cost from a training script, or use
[`pikneo run`](#training-runs):

```python
import urllib.request, json
def wall_watts():
    with urllib.request.urlopen("http://127.0.0.1:8787/api/now") as r:
        return json.load(r)["power"]["total_w"]

# or bracket a run and diff all-time kWh:
def kwh():
    with urllib.request.urlopen("http://127.0.0.1:8787/api/now") as r:
        return json.load(r)["totals"]["all"]["kwh"]
```

### Prometheus

Prometheus cannot send custom headers, so this documents scraping from the same
machine over loopback, which needs no token:

```yaml
scrape_configs:
  - job_name: pikneo
    metrics_path: /metrics
    static_configs:
      - targets: ["127.0.0.1:8787"]
```

### Home Assistant and MQTT

Pikneo can publish its readings to an MQTT broker, so Home Assistant (or
anything else on the broker) can use them. It is off until `host` is set:

```toml
[mqtt]
host = "broker.lan"
port = 1883           # 8883 with tls = true
username = ""
password = ""
tls = false
topic = "pikneo"
discovery_prefix = "homeassistant"
interval_s = 30
```

Topics, with `<host>` the hostname reduced to `A-Za-z0-9_-`:

- `<topic>/<host>/availability`: `online` (retained); the broker sets `offline`
  if Pikneo disappears.
- `<topic>/<host>/state`: one JSON object every `interval_s`, not retained. A
  value that is unknown (a GPU that cannot be read, say) is left out, so Home
  Assistant shows "unknown" instead of 0.
- `<discovery_prefix>/sensor/<host>/<name>/config` (and `binary_sensor` for busy
  and alert): retained discovery documents, sent each time Pikneo connects.

Home Assistant then lists one device, "Pikneo `<host>`", with sensors for
power, CPU and GPU power, energy, total cost, cost per hour, cost today and this
month, CPU and GPU temperature and GPU utilisation, plus busy and alert. Add the
**Energy** sensor (kWh, all-time total) to the Energy dashboard as the
consumption source. The currency of the cost sensors is read when Pikneo
connects, so restart it after changing the tariff currency.

This section is not editable from the Settings dialog, and `--show-config`
hides the password. If the broker is down, Pikneo retries in the background
(5 s, doubling to 5 min) and `/api/now` `health` carries a `mqtt_disconnected`
warning meanwhile. There is no QoS 1/2 and no subscribing.

Verification: this has been run against a real Mosquitto 2 broker (connect,
retained availability and discovery documents, state messages, disconnect). It
has **not** been tried against a Home Assistant instance, and the TLS path was
not run.

## Reference

<details>
<summary><b>Storage, and why history is never rewritten</b></summary>

Two tables in `pikneo.db`:

- `samples` — every 2 s reading, pruned after `raw_retention_days` (7 → ~30 MB).
- `hourly` — Wh, cost, busy/idle split, peak watts per hour. **Kept forever**,
  about 1 MB per year. This is what the long-range views and lifetime totals
  read, so deleting raw samples never loses the cost history.

Energy is integrated with the actual gap between samples, and gaps longer than
`gap_max_s` (60 s) are skipped — so time when the service was down is not
silently billed as if the machine had been drawing its last known power.

**Editing the tariff does not rewrite history.** Each hour stores the energy
rate it was billed at, and each day stores the standing charge in effect that
day, in a third `days` table. Changing `config.toml` changes what is paid from
then on, not what a closed day already cost. Today, month and all time apply the
same rule — the charge for every day actually recorded — so "all time" now means
all electricity, which it previously did not. Days the service was not running
are not charged, matching `hours` being recorded rather than elapsed time.
`cost` is split into `energy_cost` and `standing_cost` in the API. Standing
charges accrue from this version onward; days recorded before it have no stored
charge and contribute nothing.

**Sensor failures reduce coverage, never consumption.** If a GPU read fails —
a driver hiccup, a timeout — that interval contributes no energy at all and is
recorded as missing time in `secs_missing` instead. The sample stores NULL
rather than 0 W, so history shows a gap instead of a dip, and `/api/now`
reports `power.partial` for the live reading plus a `coverage` figure on every
totals period. A silently cheaper month would be worse than a visible hole. A
machine with no GPU is not a failure: that is a known zero and is billed
normally.

**When storage fails.** If writes fail (disk full, read-only filesystem, a
locked or failing disk), sampling carries on and the live reading stays
current. Each write is one transaction, committed whole or rolled back whole,
so an interval split across an hour boundary is never half-recorded. Energy for
intervals that could not be written is held in memory, up to `gap_max_s` worth,
and written once storage recovers; time beyond that is recorded as missing
(`secs_missing`), not as consumption. `/api/now` and `/healthz` report a
`storage_failing` error with the first error message and its duration, and
stderr gets one line when it starts and one when it ends.

**A damaged database.** At startup the file gets `PRAGMA quick_check`. A file
that is not a database, or fails the check, is never deleted and never silently
replaced: it is moved to `pikneo.db.corrupt-YYYYmmdd-HHMMSS` (with its `-wal`
and `-shm`), a new database is started, stderr names both paths, and a
`database_replaced` error stays in the health block until the moved file is
removed. If it cannot be moved, the daemon refuses to start rather than run
without storage. On SIGTERM or Ctrl-C the WAL is checkpointed into the
database and the file closed.

```sh
./pikneo.py --check [config.toml]   # validate config and database; opens no socket, creates nothing
./pikneo.py --backup FILE           # consistent online copy, safe while running; never overwrites FILE
./pikneo.py --restore FILE          # service stopped: verifies FILE, keeps the current
                                      # database as pikneo.db.before-restore-<stamp>
```

`--restore` refuses while any process has the database open, detected by
asking SQLite for an exclusive lock (a running daemon holds a lock on its WAL
database even when idle), which also catches a daemon started on another port.

**Time.** Energy is bucketed by local clock hour, keyed by the hour's start in
epoch seconds; "today" and "this month" run from local midnight. In zones with
a whole-hour UTC offset a local hour is a UTC hour. In half-hour zones (India,
parts of Australia) the buckets start at :30 UTC, so local midnight is always a
bucket edge and no half hour lands on the wrong day; rows written before this
version are UTC hours, which totals still count exactly once, but which can put
up to 30 minutes on the neighbouring day. On daylight-saving days "today" has 23
or 25 hours and each is counted once, the standing charge is applied once per
local day, and time-of-use prices follow the local wall clock: on the fall-back
day both occurrences of 02:00–03:00 are billed at that hour's price, and on the
spring-forward day nothing is billed at the skipped hour's price. Durations come
from a clock the wall clock cannot step (`CLOCK_BOOTTIME` on Linux), so an NTP
correction or a manual clock change neither adds nor removes energy, and alert,
run and suspend timers keep counting real time; waking from suspend is a gap,
as a stopped service is.

</details>

<details>
<summary><b>Operating the service</b></summary>

```sh
systemctl --user status pikneo
systemctl --user restart pikneo
journalctl --user -u pikneo -f
```

The sampler catches per-sample failures and keeps running: an `nvidia-smi`
hiccup records the GPU as unavailable for that sample instead of killing the
service, and systemd restarts the process if it ever does die.

</details>

<details>
<summary><b>Files in this repository</b></summary>

| File | Purpose |
|---|---|
| `pikneo.py` | sampler, HTTP API and static server; standard library only, no pip installs, runs on the system `python3` so conda environments cannot break it |
| `dashboard.html` | the web UI, self-contained, no external requests |
| `pik` | terminal client (symlinked into `~/.local/bin` as `pikneo` and `pik` by the installer) |
| `config.example.toml` | every setting with comments; the installer copies it to `config.toml`, which is not in the repository |
| `90-rapl-readable.rules` | optional udev rule for measured CPU power |
| `install.sh` | sets everything up as a systemd user service |
| `pyproject.toml` | packages `pikneo.py` alone, for `pip install` into a training environment (the daemon runs from the checkout) |
| `uninstall.sh` | removes the service and the `pikneo` and `pik` links; `--purge` also deletes the data files |
| `systemd/` | `pikneo.service`, the unit installed to `~/.config/systemd/user/` |
| `Dockerfile` | container image: `python:3.12-slim`, no pip installs |
| `docker-compose.yml` | one-service compose setup with a data volume, see [Docker](#docker) |
| `docker-entrypoint.sh` | writes `config.toml` and a token into the volume on the container's first start |
| `.dockerignore` | keeps the checkout's data and tests out of the image build |
| `.gitignore` | files git leaves out (`config.toml`, databases, generated Xcode project) |
| `Formula/pikneo.rb` | Homebrew formula for the `pikneo` client, see [Homebrew](#homebrew-terminal-client-only) |
| `.github/workflows/` | `ci.yml` (tests, install/update/uninstall on a clean runner, macOS build) and `release.yml` (tagged release: Docker image and unsigned macOS zip) |
| `dev.py` | serves the local `dashboard.html` against a running Pikneo and reloads on save, for working on the UI |
| `macos/` | the macOS menu bar app, see [`macos/README.md`](macos/README.md) |
| `tests/` | regression tests: `python3 -m unittest discover -s tests`, standard library only |
| `docs/` | `api.md` (the generated API reference), `tracking.md` (tracked runs from training code), `dashboard.png` (the screenshot above) and `macos-menubar-app.md` (the menu bar app spec) |
| `README.md` | this file |
| `CHANGELOG.md` | what changed per release |
| `CONTRIBUTING.md` | how to run the tests, and the two constraints to know first |
| `PRIVACY.md` | what the software stores and what can leave the machine |
| `SECURITY.md` | the security model, deployment advice, and how to report a vulnerability |
| `LICENSE` | MIT |

</details>

## License

[MIT](LICENSE). See [CONTRIBUTING.md](CONTRIBUTING.md) for running the tests,
[CHANGELOG.md](CHANGELOG.md) for what changed, [PRIVACY.md](PRIVACY.md) for what
the software stores and what can leave the machine, and
[SECURITY.md](SECURITY.md) for the security model and how to report a
vulnerability.
