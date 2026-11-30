#!/usr/bin/env bash
# Install Pikneo as a systemd user service on this Linux machine.
#
#   ./install.sh            reachable from other devices, protected by a token
#   ./install.sh --local    this machine only (127.0.0.1, no token)
#   ./install.sh --rapl     also install the udev rule for measured CPU power (sudo)
#   ./install.sh --update   existing install: back up the db, git pull --ff-only,
#                           check the config against the new code, restart.
#                           An install from before the rename to Pikneo is moved
#                           from powermon.service to pikneo.service (see below).
#
# Or without cloning first:
#   curl -fsSL https://raw.githubusercontent.com/marzmesas/pikneo/main/install.sh | bash
#
# Safe to run again: an existing config.toml is never modified.
set -euo pipefail

REPO=https://github.com/marzmesas/pikneo.git
LOCAL=0 RAPL=0 UPDATE=0
for arg in "$@"; do
    case "$arg" in
        --local) LOCAL=1 ;;
        --rapl) RAPL=1 ;;
        --update) UPDATE=1 ;;
        *) echo "usage: install.sh [--local] [--rapl] [--update]" >&2; exit 2 ;;
    esac
done

# USER is unset in some non-login shells (containers, cron, CI steps).
USER=${USER:-$(id -un)}

die() { echo "install: $*" >&2; exit 1; }

case "$(uname -s)" in
  Linux) ;;
  Darwin) die "no service installer for macOS yet: on an Apple Silicon Mac run 'python3 pikneo.py config.toml' by hand (experimental; see README, Running on a Mac)" ;;
  *) die "Pikneo runs on Linux, or by hand on an Apple Silicon Mac (the Mac app is a client of it)" ;;
esac
command -v python3 >/dev/null || die "python3 not found"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "python 3.10 or newer is required"
systemctl --user show-environment >/dev/null 2>&1 \
    || die "no systemd user session; log in as a normal user (not sudo/su) and retry"

# Use the checkout this script sits in; piped from curl there is none, so clone.
DIR=$(cd "$(dirname "${BASH_SOURCE[0]:-.}")" && pwd)
if [ ! -f "$DIR/pikneo.py" ]; then
    DIR=${PIKNEO_DIR:-$HOME/pikneo}
    [ -f "$DIR/pikneo.py" ] || git clone --depth 1 "$REPO" "$DIR"
fi
cd "$DIR"

UNITS=~/.config/systemd/user
OLD_UNIT=$UNITS/powermon.service   # the unit from before the rename to Pikneo

# What the service will use (sets $host, $port, $token).
server_conf() {
    read -r host port token < <(python3 - <<'EOF'
import pikneo
s = pikneo.load_config(pikneo.HERE / "config.toml")["server"]
print(s["host"], s["port"], s.get("token") or "-")
EOF
)
}

# True once /api/now answers on $port, within 15 s.
answers() {
    for _ in $(seq 15); do
        python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$port/api/now', timeout=2)" \
            2>/dev/null && return 0
        sleep 1
    done
    return 1
}

wait_up() {
    server_conf
    answers || die "the service did not answer on port $port; see: journalctl --user -u pikneo -n 30"
}

put_unit() {
    mkdir -p "$UNITS"
    sed "s|/home/marzmesas/pikneo|$DIR|g" systemd/pikneo.service > "$UNITS/pikneo.service"
}

# The client under both its names. A `pwr` link from before the rename goes,
# when it points into this checkout.
link_client() {
    mkdir -p ~/.local/bin
    ln -sf "$DIR/pik" ~/.local/bin/pikneo
    ln -sf "$DIR/pik" ~/.local/bin/pik
    if [ -L ~/.local/bin/pwr ]; then
        case "$(readlink ~/.local/bin/pwr)" in "$DIR"/*) rm -f ~/.local/bin/pwr ;; esac
    fi
}

# MIGRATION from before the rename: swap powermon.service for pikneo.service.
# Both serve the same port, so the old unit is stopped and disabled first and
# the two are never enabled together. If the new one does not answer, the
# checkout goes back to the commit given ($1: where this update started), or
# else to the last one before the rename, and the old unit, whose file is only
# removed after success, is started again: a failed update must not leave the
# machine unmonitored.
migrate_unit() {
    local back="" rev
    for rev in "$1" ORIG_HEAD "$(git rev-list -1 HEAD -- powermon.py 2>/dev/null)^"; do
        if git cat-file -e "$rev:powermon.py" 2>/dev/null; then back=$(git rev-parse "$rev"); break; fi
    done
    [ -n "$back" ] || die "cannot find the version from before the rename to fall back to (a shallow clone?); run: git fetch --unshallow, then retry. The old service was not touched"
    server_conf
    put_unit
    systemctl --user disable --now powermon >/dev/null 2>&1 || true
    systemctl --user daemon-reload
    systemctl --user enable pikneo >/dev/null 2>&1
    systemctl --user restart pikneo || true
    if answers && systemctl --user is-active --quiet pikneo; then
        rm -f "$OLD_UNIT"
        systemctl --user daemon-reload
        echo "update: powermon.service replaced by pikneo.service"
        return 0
    fi
    echo "install: pikneo.service did not come up; going back to powermon.service" >&2
    journalctl --user -u pikneo -n 20 --no-pager >&2 2>/dev/null || true
    systemctl --user disable --now pikneo >/dev/null 2>&1 || true
    rm -f "$UNITS/pikneo.service"
    git reset -q --hard "$back"
    systemctl --user daemon-reload
    systemctl --user enable powermon >/dev/null 2>&1
    systemctl --user restart powermon || true
    if answers; then
        die "update rolled back: the checkout is at $(git rev-parse --short HEAD) and powermon.service is running again. Read the log above, then retry with: git pull && ./install.sh --update"
    fi
    die "update rolled back to $(git rev-parse --short HEAD), but powermon.service is not answering either; see: journalctl --user -u powermon -n 30"
}

if [ "$UPDATE" = 1 ]; then
    [ -d .git ] || die "--update needs a git checkout, and $DIR is not one; reinstall from a clone of $REPO"
    [ -f config.toml ] || die "no config.toml in $DIR: not an existing install; run ./install.sh"
    dirty=$(git status --porcelain --untracked-files=no)
    if [ -n "$dirty" ]; then
        echo "$dirty" >&2
        die "tracked files have local changes (listed above); commit, stash or revert them, then retry"
    fi
    old=$(python3 -c 'import pikneo; print(pikneo.__version__)')
    before=$(git rev-parse HEAD)

    # Back up the database first; keep the 3 newest backups.
    #
    # The database keeps its file name. An install from before the rename has
    # powermon.db, and the daemon uses it where it is (pikneo.database_path),
    # as do --check, --backup, --restore and uninstall.sh. It is deliberately
    # not renamed here: doing that safely takes a checkpoint and three files
    # (-wal, -shm) moved together while nothing has them open, with a partial
    # failure to recover from, and all it would gain is the name. Leaving it
    # has no failure mode. The same goes for powermon-keys.json.
    python3 - <<'EOF'
import glob, os, sqlite3, time
import pikneo
os.umask(0o077)   # the backup holds what the database holds: owner only
cfg = pikneo.load_config(pikneo.HERE / "config.toml")
db = str(pikneo.database_path(cfg))
if not os.path.exists(db):
    print("update: no database yet, nothing to back up")
else:
    dest = f"{db}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
    src, dst = sqlite3.connect(db), sqlite3.connect(dest)
    with dst:
        src.backup(dst)
    src.close(); dst.close()
    print("update: database backed up to", dest)
    for stale in sorted(glob.glob(glob.escape(db) + ".bak-*"))[:-3]:
        os.remove(stale)
EOF

    git pull --ff-only || die "git pull --ff-only failed; the service was not touched"

    # The checks main() runs before binding anything, against the new code.
    python3 - <<'EOF' || die "the config fails the new version's checks (above); fix config.toml, or git checkout the old commit. The old service is still running"
import sys
import pikneo
path = pikneo.HERE / "config.toml"
cfg = pikneo.load_config(path)
fatal = pikneo.validate_server_config(cfg, path)
try:
    pikneo.build_policies(cfg, None)
    pikneo.peers_config(cfg)
    pikneo.mqtt_config(cfg)
    pikneo.llm_config(cfg)
except (TypeError, ValueError) as exc:
    fatal = fatal or str(exc)
if fatal:
    print(f"pikneo: {fatal}", file=sys.stderr)
    sys.exit(1)
EOF

    if [ -f "$OLD_UNIT" ]; then
        migrate_unit "$before"
    else
        put_unit
        systemctl --user daemon-reload
        systemctl --user restart pikneo
        wait_up
    fi
    link_client
    echo "Pikneo updated: $old -> $(python3 -c 'import pikneo; print(pikneo.__version__)'), running."
    exit 0
fi

if [ -f "$OLD_UNIT" ]; then
    die "an install from before the rename to Pikneo is here ($OLD_UNIT); update it instead: ./install.sh --update"
fi

if [ -f config.toml ]; then
    echo "Keeping the existing config.toml"
else
    # 0600 from the start, not chmod-ed after: it holds the token.
    (umask 077 && cp config.example.toml config.toml)
    chmod 600 config.toml   # cp keeps an existing file's mode; this one is new
    if [ "$LOCAL" = 0 ]; then
        token=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')
        # First match only: [server] is the first section of the example.
        sed -i -e '0,/^host = .*/s//host = "0.0.0.0"/' \
               -e "0,/^token = .*/s//token = \"$token\"/" config.toml
    fi
fi

put_unit
link_client

if [ "$RAPL" = 1 ]; then
    sudo cp 90-rapl-readable.rules /etc/udev/rules.d/
    sudo udevadm control --reload-rules
    sudo udevadm trigger --subsystem-match=powercap
fi

systemctl --user daemon-reload
systemctl --user enable pikneo >/dev/null 2>&1
systemctl --user restart pikneo

# Without linger the service stops at logout and does not start at boot.
loginctl enable-linger "$USER" 2>/dev/null || sudo loginctl enable-linger "$USER" \
    || echo "install: could not enable linger; run: sudo loginctl enable-linger $USER" >&2

# Read back what the service will actually use, so a kept config prints right.
wait_up

echo
echo "Pikneo is running."
echo "  On this machine:  http://localhost:$port   (or run: pikneo, or pik)"
if [ "$host" != 127.0.0.1 ] && [ "$token" != - ]; then
    addr=$(tailscale ip -4 2>/dev/null | head -n1 || true)
    [ -n "$addr" ] || addr=$(hostname -I 2>/dev/null | awk '{print $1}')
    echo "  From elsewhere:   http://${addr:-<this-machine>}:$port/?token=$token"
    echo "  Mac menu bar app: Server URL http://${addr:-<this-machine>}:$port, Token $token"
else
    echo "  From elsewhere:   ssh -L $port:localhost:$port $USER@$(hostname), then http://localhost:$port"
fi
echo "Set your electricity price in $DIR/config.toml under [tariff], then:"
echo "  systemctl --user restart pikneo"
cat /sys/class/powercap/*rapl*/energy_uj >/dev/null 2>&1 \
    || echo "CPU power is estimated until you rerun with --rapl (needs sudo)."
