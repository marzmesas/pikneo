# Tracking training runs from your code

Pikneo measures the whole machine. A **tracked run** is a stretch of that
measurement a job claims for itself: the training code opens the run when it
starts and closes it when it ends, and the daemon books every interval's energy,
cost and CO2 to it in between. The figures can go next to loss and accuracy in
Weights & Biases, MLflow, TensorBoard, or whatever the training already logs to.

- [Tracked and detected runs](#tracked-and-detected-runs)
- [Installing the module where the training runs](#installing-the-module-where-the-training-runs)
- [The plain API](#the-plain-api)
- [Automatic: `pikneo.autolog()`](#automatic-pikneoautolog)
- [Weights & Biases](#weights--biases)
- [MLflow](#mlflow)
- [TensorBoard](#tensorboard)
- [PyTorch Lightning](#pytorch-lightning)
- [Hugging Face Trainer](#hugging-face-trainer)
- [Keras](#keras)
- [How a run ends](#how-a-run-ends)
- [Anything that is not Python: `pikneo run`](#anything-that-is-not-python-pikneo-run)
- [Reading the numbers](#reading-the-numbers)
- [A daemon on another machine](#a-daemon-on-another-machine)
- [Multi-GPU, DDP and DataLoader workers](#multi-gpu-ddp-and-dataloader-workers)
- [What it does not do](#what-it-does-not-do)

## Tracked and detected runs

Without any code, the daemon already **detects** runs: a stretch during which
the GPU is busy, opened after `activity.run_min_s` of activity and closed after
`activity.run_gap_s` of idleness. A detected run knows only what the machine
did. It splits a job that pauses for long enough, merges two jobs that follow
each other closely, and misses work that does not use the GPU.

A tracked run is declared by the job: it starts and stops exactly when the job
says, has the label, tags and link the job gives it, and records its outcome
(`done` or `failed`). While a tracked run is open the detector opens no run of
its own, so the same energy is never counted twice. Both kinds are listed
together on the dashboard and in `/api/runs`; `/api/runs?source=tracked` lists
only the tracked ones.

## Installing the module where the training runs

The daemon runs from a checkout (see the README). Training code usually lives
in an environment of its own, which needs only the importable module:

```sh
pip install git+https://github.com/marzmesas/pikneo
pip install /path/to/a/checkout          # the same, from a local copy
```

This installs one file, `pikneo.py`, with no dependencies, on Python 3.10 or
later. It does not install or start the daemon, and importing it starts
nothing: no thread, no connection. It finds the daemon at `PIKNEO_URL` if set,
else at `http://127.0.0.1:8787` (from inside a checkout it reads the port from
the `config.toml` beside it). It imports no third-party package, ever: the
integrations below only use libraries the training code has imported itself.

## The plain API

```python
import torch
import pikneo

model = torch.nn.Linear(64, 1)
opt = torch.optim.SGD(model.parameters(), lr=0.01)

with pikneo.track("linear demo", tags=["demo"]) as run:
    for step in range(2000):
        x = torch.randn(32, 64)
        loss = ((model(x) - x[:, :1]) ** 2).mean()
        opt.zero_grad(); loss.backward(); opt.step()
        if step % 500 == 0:
            print(step, loss.item(), run.metrics())
print(run)            # linear demo: 1 h 12 m, 0.410 kWh, €0.120, 0.160 kg CO2
print(run.summary())
```

`pikneo.track(label=None, tags=None, link=None, url=None, token=None,
timeout=2.0, report=True)` returns a `TrackedRun`. The label defaults to the
script's name; `link` is any http(s) page about the run (an experiment page, a
commit). Ways to use it:

- `with pikneo.track("name") as run:` — the run is `failed` if the block raises
  (other than `sys.exit(0)`); see [how a run ends](#how-a-run-ends).
- `@pikneo.track("name")` on a function — every call is a run of its own.
- `run = pikneo.track("name").start()` … `run.stop()` (or `run.stop("failed")`).
- `run.update(label=..., tags=..., link=...)` changes them while it runs.

`run.metrics(prefix="pikneo/")` returns the latest reading as a dict of floats,
ready to merge into a log call: `power_w`, `gpu_w`, `cpu_w`, `cost_per_h` (the
machine now), `energy_kwh`, `cost`, `co2_kg`, `energy_above_idle_kwh` (the run
so far) and `elapsed_s`. It costs microseconds and is safe to call every step:
it returns a cached reading, and at most every 10 s asks a background thread
for a fresh one without waiting for it. A value that is not known is left out
rather than given as 0.

`run.summary(prefix="pikneo/")` gives the final figures once the run has
stopped: `energy_kwh`, `cost`, `co2_kg`, `seconds`, `avg_w`, `peak_w`,
`energy_above_idle_kwh`, `cost_above_idle` and `run_id`. The same are
attributes: `run.kwh`, `run.cost`, `run.co2_kg`, `run.seconds`, `run.avg_w`,
`run.peak_w`, `run.kwh_above_idle`, with `run.symbol` the currency symbol and
`run.id` the run's number on the daemon. Each is `None` until known.

**It never gets in the way.** Nothing it does raises into the training or holds
it up for longer than `timeout` (when the run opens and when it closes). If the
daemon cannot be reached, or an experiment tracker misbehaves, the training
carries on, the figures are simply missing, and Python shows one
`RuntimeWarning`. `run.measured` says whether the daemon answered at all,
`run.error` holds the last failure and `run.note` any caveat on the figures.

## Automatic: `pikneo.autolog()`

For code that already logs to Weights & Biases or MLflow, this is the
recommended way: one line, and nothing else in the training changes.

```python
import pikneo
pikneo.autolog()

import wandb
wandb.init(project="resnet")
for step in range(n):
    wandb.log({"loss": loss}, step=step)
wandb.finish()
```

The same holds for MLflow: `mlflow.start_run()` (or `with mlflow.start_run():`),
`mlflow.log_metric(...)` / `mlflow.log_metrics(...)`, `mlflow.end_run()`.
`autolog()` may be called before or after the tracker is imported; it never
imports a tracker itself.

What it does, for every tracker run begun after the call:

- **One tracked run per tracker run**, with the tracker run's name as the label,
  its W&B tags (those that are valid Pikneo tags) plus any `tags=` given to
  `autolog()`, and its page as the link (none for offline W&B runs or a local
  MLflow store). MLflow's key/value tags are not copied: Pikneo tags are bare
  words. A nested MLflow run is part of its top-level run and gets no run of
  its own.
- **Its outcome becomes the status.** W&B: `finish()` or the `with` block ending
  normally is `done`; an exception in the `with` block or `finish(exit_code=n)`
  with `n` other than 0 is `failed`. MLflow: `end_run("FAILED")` or
  `end_run("KILLED")`, or an exception in the `with` block, is `failed`.
- **The live figures in the training's own rows.** When the training logs, the
  latest `run.metrics()` figures (including `pikneo/elapsed_s`, which can be
  picked as the x-axis in W&B's charts) are added to that same call, in the
  same thread, at the training's own step. Only when a new reading has arrived
  since they were last added, so at most about every 10 s, and once per row:
  a row built from several `commit=False` calls gets them once, and with
  MLflow's `log_metric` called once per key and step they go in once per step,
  with that step and timestamp. A key the training passed itself is never
  replaced. W&B's step metric is left alone.
- **Where to find the run.** At the start, `pikneo/run_id` and `pikneo/host`
  are added to the W&B run's config, or as the tags `pikneo.run_id` and
  `pikneo.host` to the MLflow run.
- **The summary at the end**, as with `pikneo.track()`: `pikneo/final/*` in the
  W&B summary or as MLflow metrics.

**With `pikneo.track()` or a framework callback.** There is never more than one
Pikneo run for the same work. A tracker run that begins while a
`pikneo.track()` run or a callback's run is open joins that run (it takes the
tracker run's name if `track()` was given none). A `pikneo.track()` or callback
run started inside a tracker run takes over the run `autolog()` opened for it:
its label if it has one, its tags added, and its end. When a framework callback
(`hf_callback`, `lightning_callback`, `keras_callback`) owns the run, the
callback logs the live figures and `autolog()` adds none, so they are never in a
row twice.

**How it works, and how to turn it off.** It wraps a few of the tracker's own
functions: `wandb.init`, `wandb.Run.log` (which `wandb.log` is bound to once a
run begins) and `wandb.Run._finish` (where every way of ending a W&B run ends
up); and for MLflow, `MlflowClient.create_run`, `set_terminated`, `log_batch`
and `log_metric`, which `mlflow.start_run`, `end_run`, `log_metric(s)` go
through, as do framework loggers that hold a client of their own, such as
Lightning's `MLFlowLogger` (its run, figures and summary stay in the logger's
own tracking store). A tracker imported after the call is wrapped as soon as
its import completes, through an import hook that stays installed so that
`importlib.reload` is wrapped again. Each wrapper calls the original with the
same arguments (plus the figures, in a log call) and returns its result or
raises its exception unchanged; anything that goes wrong in the wrapper itself
is kept in `run.error` and warned about once. `pikneo.autolog(disable=True)`
puts the original functions back, exactly, and closes the runs it opened.

`autolog(url=..., token=..., timeout=..., tags=..., report=..., min_interval=...)`
passes these to every run. `report=False` keeps the runs but writes nothing
into the tracker: no figures, config, tags or summary.

What it does not do:

- Runs already going when `autolog()` is called are left alone.
- An MLflow run resumed with `mlflow.start_run(run_id=...)` is not created
  again, so it is not tracked; wrap that work in `pikneo.track()`.
- With `WANDB_MODE=disabled` nothing happens at all. If the daemon cannot be
  reached, the tracker data is exactly what it would be without Pikneo, and one
  warning says so.
- In a forked child (a DataLoader worker) the wrappers do nothing.

## Weights & Biases

With W&B, [`pikneo.autolog()`](#automatic-pikneoautolog) is the simplest way.
The explicit alternative:

```python
import torch
import wandb
import pikneo

model = torch.nn.Linear(64, 1)
opt = torch.optim.SGD(model.parameters(), lr=0.01)

with wandb.init(project="demo") as wb, pikneo.track("linear demo") as run:
    for step in range(2000):
        x = torch.randn(32, 64)
        loss = ((model(x) - x[:, :1]) ** 2).mean()
        opt.zero_grad(); loss.backward(); opt.step()
        wb.log({"loss": loss.item(), **run.metrics()}, step=step)
```

With a W&B run active, `pikneo.track()` does two things on its own:

- **Link.** The Pikneo run's link is set to the W&B run's page, unless `link`
  was given. If `wandb.init` comes after `pikneo.track()`, the link is picked
  up later, on the next refresh or at the stop. Offline and disabled runs have
  no page and get no link.
- **Summary.** When the Pikneo run stops, its final figures are written into
  the W&B run's summary as `pikneo/final/energy_kwh`, `pikneo/final/cost` and
  so on (not the live names, which W&B would overwrite with the last logged
  value when it commits the last step). This writes no history row, so it does
  not touch the step counter. Close the Pikneo run before `wandb.finish()`, as
  nesting the `with` blocks above does: a finished W&B run accepts nothing.

The live figures go into the history only when the training code logs them, as
above. Pikneo never logs to W&B from its own background thread: a log call
without a step advances W&B's step counter, after which the training code's own
`wandb.log(..., step=n)` calls for lower steps are dropped.

`pikneo.track(..., report=False)` turns both off.

## MLflow

With MLflow, [`pikneo.autolog()`](#automatic-pikneoautolog) is the simplest
way. The explicit alternative:

```python
import mlflow
import torch
import pikneo

model = torch.nn.Linear(64, 1)
opt = torch.optim.SGD(model.parameters(), lr=0.01)

with mlflow.start_run(), pikneo.track("linear demo") as run:
    for step in range(2000):
        x = torch.randn(32, 64)
        loss = ((model(x) - x[:, :1]) ** 2).mean()
        opt.zero_grad(); loss.backward(); opt.step()
        if step % 100 == 0:
            mlflow.log_metrics({"loss": loss.item(), **run.metrics()}, step=step)
```

With an MLflow run active in the thread that calls `pikneo.track()`:

- **Link.** When the tracking URI is an `http://` or `https://` server, the link
  is the run's page there (`<server>/#/experiments/<id>/runs/<run id>`, without
  any credentials in the URI). A local store (`file:`, `sqlite:`) has no page,
  so no link. A run started after `pikneo.track()` is picked up later, as with
  W&B.
- **Summary.** At the stop the final figures are logged as metrics
  (`pikneo/final/...`) and the Pikneo run's number as the tag `pikneo.run_id`,
  to the MLflow run seen during the Pikneo run, even if it has ended since.

## TensorBoard

```python
import torch
from torch.utils.tensorboard import SummaryWriter
import pikneo

model = torch.nn.Linear(64, 1)
opt = torch.optim.SGD(model.parameters(), lr=0.01)
writer = SummaryWriter("runs/linear-demo")

with pikneo.track("linear demo") as run:
    for step in range(2000):
        x = torch.randn(32, 64)
        loss = ((model(x) - x[:, :1]) ** 2).mean()
        opt.zero_grad(); loss.backward(); opt.step()
        writer.add_scalar("loss", loss.item(), step)
        if step % 100 == 0:
            run.log_to(writer, step)
writer.close()
```

`run.log_to(writer, step)` calls `writer.add_scalar(name, value, step)` for each
value of `run.metrics()`, so it works with any writer that has `add_scalar`
(PyTorch's, tensorboardX). It also accepts a plain function
`fn(metrics, step)`. It returns the dict it logged, and never raises.

## PyTorch Lightning

```python
import torch
import lightning as L
from lightning.pytorch.loggers import CSVLogger
import pikneo


class Linear(L.LightningModule):
    def __init__(self):
        super().__init__()
        self.layer = torch.nn.Linear(64, 1)

    def training_step(self, batch, batch_idx):
        x, y = batch
        loss = ((self.layer(x) - y) ** 2).mean()
        self.log("loss", loss)
        return loss

    def configure_optimizers(self):
        return torch.optim.SGD(self.parameters(), lr=0.01)


x = torch.randn(8192, 64)
data = torch.utils.data.DataLoader(torch.utils.data.TensorDataset(x, x[:, :1]), batch_size=32)
trainer = L.Trainer(max_epochs=2, logger=CSVLogger("logs"),
                    callbacks=[pikneo.lightning_callback("linear demo")])
trainer.fit(Linear(), data)
```

`pikneo.lightning_callback(label=None, **track_kwargs)` (any argument of
`pikneo.track()`) opens a run when `fit` starts and closes it when `fit` ends,
as `failed` if it raises or is interrupted. Each training batch's figures are
logged with Lightning's own `log_dict`, so every logger configured (CSV,
TensorBoard, W&B, MLflow, several at once) receives them at Lightning's step and
at its `log_every_n_steps`. When `fit` ends, the summary goes to every logger
with `log_metrics` at the final step: it is a result, not a hyperparameter. It
works with `lightning.pytorch` and with `pytorch_lightning`, whichever the
training imports.

## Hugging Face Trainer

```python
import torch
from transformers import GPT2Config, GPT2LMHeadModel, Trainer, TrainingArguments
import pikneo

config = GPT2Config(n_layer=2, n_head=2, n_embd=64, vocab_size=1000, n_positions=64,
                    bos_token_id=0, eos_token_id=0)
model = GPT2LMHeadModel(config)          # random weights: nothing is downloaded
data = [{"input_ids": ids, "labels": ids} for ids in torch.randint(0, 1000, (2048, 32))]
args = TrainingArguments(output_dir="out/tiny-gpt2", max_steps=300, logging_steps=20,
                         report_to=["tensorboard", "wandb", "mlflow"])
trainer = Trainer(model=model, args=args, train_dataset=data, callbacks=[pikneo.hf_callback()])
trainer.train()
```

`pikneo.hf_callback(label=None, **track_kwargs)` opens a run when training
begins and closes it when it ends. The label defaults to `args.run_name`, else
the output directory's name.

What reaches which `report_to` target (these three are the ones supported):

| Target | Live figures | Final summary |
|---|---|---|
| `tensorboard` | yes, at `global_step`, as the run `<logging dir>/pikneo` | yes, `pikneo/final/*` at the last step |
| `wandb` | yes, in the Trainer's own rows, against `train/global_step` | yes, `pikneo/final/*` in the run summary |
| `mlflow` | yes, at `global_step` | yes, `pikneo/final/*` and the `pikneo.run_id` tag |
| any other | no | no |

The Trainer hands each log to its reporting callbacks before any callback the
user adds, in a dictionary it has just built, so a callback cannot add values
to it in time. Pikneo's callback therefore sends the figures itself at each step
where the Trainer is about to log:

- to the W&B run without committing, so they join the Trainer's row a moment
  later, with its step;
- to the active MLflow run with `global_step`;
- to TensorBoard through a writer of its own, in a `pikneo` subdirectory of the
  directory the Trainer's TensorBoard writer uses (`TENSORBOARD_LOGGING_DIR`,
  else `<output_dir>/runs/<time>_<host>`). TensorBoard shows it as a run of its
  own next to the Trainer's, with the same steps. It is not written into the
  Trainer's directory itself: TensorBoard's Python loader (`--load_fast=false`,
  or wherever its faster data server is not available) reads only the newest
  event file of a directory while it grows, and the Trainer's own curves would
  stop updating. A `tb_writer` passed to `TensorBoardCallback` by hand, or a
  hyperparameter search, leaves the directory unknown, and then TensorBoard
  gets nothing.

A crash inside `train()` closes the run as `failed` (see
[how a run ends](#how-a-run-ends)).

## Keras

```python
import os
os.environ.setdefault("KERAS_BACKEND", "torch")
import keras
import numpy as np
import pikneo

model = keras.Sequential([keras.Input((64,)), keras.layers.Dense(1)])
model.compile(optimizer="sgd", loss="mse")
x = np.random.randn(65536, 64).astype("float32")
history = model.fit(x, x[:, :1], epochs=5, batch_size=32,
                    callbacks=[pikneo.keras_callback("linear demo"),
                               keras.callbacks.CSVLogger("keras-log.csv")])
print(history.history["pikneo/energy_kwh"])
```

`pikneo.keras_callback(label=None, **track_kwargs)`, for Keras 3, opens a run
when `fit` begins and closes it when `fit` ends. At each epoch's end it adds the
figures to the epoch's `logs`, which Keras passes on to the callbacks after it:
**list it first**, so that `CSVLogger`, `TensorBoard` or W&B's Keras callback
record them. `History` always does.

A value that is not known is left out, as everywhere else, rather than given as
NaN: W&B and TensorBoard would store a NaN as a point (and W&B as the summary
of a figure that may simply not be configured, such as CO2). The callback
fetches a reading when `fit` begins, so the first epoch already carries every
figure the daemon knows. That matters to `CSVLogger`, which takes the names of
the first epoch as its columns for good: a name missing at a later epoch is
written as `NA`, and a name that first appears later is not written at all.
`History` appends per name, so a name missing at some epoch has a shorter list
that no longer lines up with the epochs. In practice the names are stable: once
a figure is known it stays in every later reading. If the daemon never answers,
no names are added.

## How a run ends

| What happens | Status |
|---|---|
| `stop()`, or the `with` block ends normally | `done` |
| an exception leaves the `with` block (Ctrl-C included) | `failed` |
| `sys.exit(0)` or `sys.exit()` inside the `with` block | `done` |
| `sys.exit(n)` with any other code inside the `with` block | `failed` |
| the program ends with the run still open | `done` |
| the program dies of an uncaught exception (Ctrl-C included) with the run open | `failed` |
| `sys.exit(n)` with the run open but outside a `with` block | `done`: the exit code is not visible to the hook that closes it |
| the process is killed, or the machine loses power | `lost`, after `activity.track_timeout_s` |

The framework callbacks close their run when training ends, and on Lightning's
exception hook. Hugging Face and Keras have no such hook, so a crash there
reaches the end of the program as an uncaught exception, and the run is
`failed`.

## Anything that is not Python: `pikneo run`

```sh
pikneo run --label "baseline" --tag vision -- ./train.sh --epochs 10
```

opens a tracked run for the command (with its label and tags), keeps it alive
while the command runs, and closes it as `done` or, if the command exits with a
non-zero code, `failed`. It then prints the duration, energy, cost and, when
known, CO2 and the energy above idle. The command's exit code is passed
through. Against an older server without tracked runs it falls back to the
difference of the daemon's all-time totals before and after; if the daemon
cannot be reached at all, the command still runs.

## Reading the numbers

- **Total.** `energy_kwh`, `cost` and `co2_kg` are the whole machine's, from
  the run's start to its stop, priced at the tariff in force at each moment.
- **Above idle.** `energy_above_idle_kwh` is the energy above the machine's
  learned idle draw: what the job added, given that the machine is on anyway.
  It is the fairer figure for comparing two jobs, and the one that would not
  have been spent without the job. It is known only when the idle level was
  known for the whole run (the daemon learns it from hours without runs), and
  is otherwise missing, never a guess.
- **Shared.** When tracked runs overlap, each interval's energy is split evenly
  between the runs open during it, and each is marked `shared`. The runs never
  add up to more than the machine drew.
- **Lost.** A run whose client stops sending heartbeats for
  `activity.track_timeout_s` (default 300 s) is closed as `lost`, at its last
  heartbeat: the minutes after it are not booked to it. If the client comes
  back, the run resumes, and the time it was lost stays missing.
- **Why a value can be missing.** `co2_kg` needs a carbon intensity in
  `[carbon]`. Above idle needs a learned idle level. Time when the power could
  not be read adds no energy, and `avg_w` is over the time that could be
  measured. If the daemon was unreachable when the run began, it is measured
  from when it answered, and `run.note` says so. And between readings,
  `metrics()` repeats the last one: live figures are at most about 10 s old.

## A daemon on another machine

```sh
export PIKNEO_URL=https://monitor.example.net:8787
export PIKNEO_TOKEN=...          # a key with admin scope
```

`url=` and `token=` on `pikneo.track()` do the same per run. Opening, updating
and closing a run are writes, so a remote client needs a key with **admin**
scope: `./pikneo.py --add-key trainer --scope admin` on the daemon's machine
prints one (see SECURITY.md). A client on the daemon's own machine needs no key.
The token travels in a header, never in the URL, and never appears in a
warning or in `run.error`.

The energy measured is always the daemon's machine. Tracking a job that runs
elsewhere records that machine's draw over the job's time, which is only
meaningful when the job runs there.

If the daemon is unreachable when the run starts, `start()` gives up after
`timeout`, the training goes on, and one warning says so. The background thread
tries again every 30 s; if the daemon answers later, the run is measured from
then on. If the daemon goes away during the run, the live figures stop
changing; if it does not return within `activity.track_timeout_s`, the run is
closed as `lost` at its last heartbeat.

## Multi-GPU, DDP and DataLoader workers

- **One job, one run.** Under DDP each rank is a process; call `pikneo.track()`
  on rank 0 only (or the global main process). Every rank opening its own run
  would split the same machine's energy between them. The Lightning and Hugging
  Face callbacks do this already: they are inert on every rank but the main
  one. The Keras callback does not check.
- **DataLoader workers** and other forked children inherit the run object but
  do nothing with it: in a child `metrics()` returns `{}` and `stop()` is
  ignored, so a worker exiting never closes the parent's run.
- **Several GPUs, one machine.** The figures are the machine's: all its GPUs,
  CPU and the rest. Two jobs on different GPUs at once, each tracked, share the
  machine's energy evenly.

## What it does not do

- **No per-process or per-GPU attribution.** Energy is measured for the whole
  machine and booked to the tracked runs open at the time, split evenly. A
  small job running next to a big one is booked half of the machine.
- **No figures for a machine that is not running the daemon.**
- **No logging to a tracker on its own while training.** Live values reach a
  tracker through your own log calls (added to them by `autolog()`, or merged
  in by hand) or a framework callback; Pikneo writes only the final summary,
  and with `autolog()` its run id and host, itself.
