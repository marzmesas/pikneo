# Contributing

## Running the tests

```sh
python3 -m unittest discover -s tests        # daemon, ~640 tests, no dependencies
cd macos && xcodegen generate && \
  xcodebuild -project PowermonMenuBar.xcodeproj -scheme Powermon test
```

CI runs both on every push and pull request, on Python 3.10 and 3.13. The
daemon suite is expected to pass on Linux and on macOS.

## The two constraints worth knowing before you start

**Standard library only, in the daemon.** `powermon.py`, `pwr` and the tests
import nothing that needs installing. The reference box runs the system
`/usr/bin/python3` so a broken conda environment cannot take monitoring down
with it, and the install instructions promise no `pip install`. If something
genuinely needs a dependency, it belongs behind an optional import that
degrades cleanly when it is absent — as the NVML reader does.

**Python 3.10 is the floor.** The reference box runs 3.10, which has no
`tomllib`, so `config.toml` is read by a bundled subset parser on that version
and by `tomllib` on newer ones. Any new config key must parse under both, which
in practice means no arrays and no nested tables — that is why
`trusted_proxies` is a comma-separated string rather than a TOML list. CI runs
3.10 specifically to keep that path honest.

## Working on the dashboard

`python3 powermon.py --demo` serves the real dashboard with synthetic data on
any OS, macOS included, so no Linux box or sensors are needed. The dashboard
tests (`tests/test_dashboard.py`) run against it and use `node` and Chrome or
Chromium when present, skipping those steps otherwise.

`docs/api.md` is generated from the daemon's route table, so a test fails when
it is stale. After changing a route, regenerate it:

```sh
python3 powermon.py --api-docs > docs/api.md
```

## Writing tests

A test must not depend on a sampler thread or on wall-clock timing: several
tests once failed on a second machine for that reason. A test that uses the
demo server calls `monitor.sample_once()` before asserting on live values,
instead of waiting for the background sampler to have run.

## What the tests are for

The daemon reports numbers people use to decide what their electricity costs,
so the tests that matter most are the ones pinning honesty rather than
behaviour:

- **Zero and unknown are different.** A sensor that cannot be read must produce
  `None`, never `0`. A zero is a claim about the world; an unknown is not.
  Anything that turns one into the other is a bug even when the arithmetic
  works.
- **A failure must not make the numbers smaller.** Missing data reduces
  coverage, never consumption. A silently cheaper month is worse than a visible
  gap.
- **Recorded history is immutable.** Changing configuration changes what
  happens next, not what a closed day already cost.

If you change any of those, expect the tests to argue with you.

## Style

Match the surrounding code. Comments explain *why* — the tricky constant, the
trap avoided, the reason the obvious approach is wrong — rather than restating
what the line does. Commit messages say what was wrong and what the change does
about it; the body is the place for the reasoning that would otherwise be lost.
