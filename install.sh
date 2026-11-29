#!/usr/bin/env bash
# Install powermon as a systemd user service on this Linux machine.
#
#   ./install.sh            reachable from other devices, protected by a token
#   ./install.sh --local    this machine only (127.0.0.1, no token)
#   ./install.sh --rapl     also install the udev rule for measured CPU power (sudo)
#   ./install.sh --update   existing install: back up the db, git pull --ff-only,
#                           check the config against the new code, restart
#
# Or without cloning first:
#   curl -fsSL https://raw.githubusercontent.com/marzmesas/powermon/main/install.sh | bash
#
# Safe to run again: an existing config.toml is never modified.
set -euo pipefail

REPO=https://github.com/marzmesas/powermon.git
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
  Darwin) die "no service installer for macOS yet: on an Apple Silicon Mac run 'python3 powermon.py config.toml' by hand (experimental; see README, Running on a Mac)" ;;
  *) die "powermon runs on Linux, or by hand on an Apple Silicon Mac (the Mac app is a client of it)" ;;
esac
command -v python3 >/dev/null || die "python3 not found"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "python 3.10 or newer is required"
systemctl --user show-environment >/dev/null 2>&1 \
    || die "no systemd user session; log in as a normal user (not sudo/su) and retry"

# Use the checkout this script sits in; piped from curl there is none, so clone.
DIR=$(cd "$(dirname "${BASH_SOURCE[0]:-.}")" && pwd)
if [ ! -f "$DIR/powermon.py" ]; then
    DIR=${POWERMON_DIR:-$HOME/powermon}
    [ -f "$DIR/powermon.py" ] || git clone --depth 1 "$REPO" "$DIR"
fi
cd "$DIR"

# Wait for /api/now on the configured port (sets $host, $port, $token).
wait_up() {
    read -r host port token < <(python3 - <<'EOF'
import powermon
s = powermon.load_config(powermon.HERE / "config.toml")["server"]
print(s["host"], s["port"], s.get("token") or "-")
EOF
)
    local up=0
    for _ in $(seq 15); do
        if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$port/api/now', timeout=2)" 2>/dev/null; then
            up=1; break
        fi
        sleep 1
    done
    [ "$up" = 1 ] || die "the service did not answer on port $port; see: journalctl --user -u powermon -n 30"
}

if [ "$UPDATE" = 1 ]; then
    [ -d .git ] || die "--update needs a git checkout, and $DIR is not one; reinstall from a clone of $REPO"
    [ -f config.toml ] || die "no config.toml in $DIR: not an existing install; run ./install.sh"
    dirty=$(git status --porcelain --untracked-files=no)
    if [ -n "$dirty" ]; then
        echo "$dirty" >&2
        die "tracked files have local changes (listed above); commit, stash or revert them, then retry"
    fi
    old=$(python3 -c 'import powermon; print(powermon.__version__)')

    # Back up the database first; keep the 3 newest backups.
    python3 - <<'EOF'
import glob, os, sqlite3, time
import powermon
os.umask(0o077)   # the backup holds what the database holds: owner only
cfg = powermon.load_config(powermon.HERE / "config.toml")
db = os.path.expanduser(str(cfg["sampling"].get("db") or powermon.HERE / "powermon.db"))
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
import powermon
path = powermon.HERE / "config.toml"
cfg = powermon.load_config(path)
fatal = powermon.validate_server_config(cfg, path)
try:
    powermon.build_policies(cfg, None)
    powermon.peers_config(cfg)
    powermon.mqtt_config(cfg)
    powermon.llm_config(cfg)
except (TypeError, ValueError) as exc:
    fatal = fatal or str(exc)
if fatal:
    print(f"powermon: {fatal}", file=sys.stderr)
    sys.exit(1)
EOF

    sed "s|/home/marzmesas/powermon|$DIR|g" systemd/powermon.service \
        > ~/.config/systemd/user/powermon.service
    systemctl --user daemon-reload
    systemctl --user restart powermon
    wait_up
    echo "powermon updated: $old -> $(python3 -c 'import powermon; print(powermon.__version__)'), running."
    exit 0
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

mkdir -p ~/.config/systemd/user ~/.local/bin
sed "s|/home/marzmesas/powermon|$DIR|g" systemd/powermon.service \
    > ~/.config/systemd/user/powermon.service
ln -sf "$DIR/pwr" ~/.local/bin/pwr

if [ "$RAPL" = 1 ]; then
    sudo cp 90-rapl-readable.rules /etc/udev/rules.d/
    sudo udevadm control --reload-rules
    sudo udevadm trigger --subsystem-match=powercap
fi

systemctl --user daemon-reload
systemctl --user enable powermon >/dev/null 2>&1
systemctl --user restart powermon

# Without linger the service stops at logout and does not start at boot.
loginctl enable-linger "$USER" 2>/dev/null || sudo loginctl enable-linger "$USER" \
    || echo "install: could not enable linger; run: sudo loginctl enable-linger $USER" >&2

# Read back what the service will actually use, so a kept config prints right.
wait_up

echo
echo "powermon is running."
echo "  On this machine:  http://localhost:$port   (or run: pwr)"
if [ "$host" != 127.0.0.1 ] && [ "$token" != - ]; then
    addr=$(tailscale ip -4 2>/dev/null | head -n1 || true)
    [ -n "$addr" ] || addr=$(hostname -I 2>/dev/null | awk '{print $1}')
    echo "  From elsewhere:   http://${addr:-<this-machine>}:$port/?token=$token"
    echo "  Mac menu bar app: Server URL http://${addr:-<this-machine>}:$port, Token $token"
else
    echo "  From elsewhere:   ssh -L $port:localhost:$port $USER@$(hostname), then http://localhost:$port"
fi
echo "Set your electricity price in $DIR/config.toml under [tariff], then:"
echo "  systemctl --user restart powermon"
cat /sys/class/powercap/*rapl*/energy_uj >/dev/null 2>&1 \
    || echo "CPU power is estimated until you rerun with --rapl (needs sudo)."
