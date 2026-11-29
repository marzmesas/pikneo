#!/usr/bin/env bash
# Remove the powermon systemd user service and the pwr link.
#
#   ./uninstall.sh           stop and unlink; print what is left and how to remove it
#   ./uninstall.sh --purge   also delete the database (and -wal/-shm, backups,
#                            damaged and pre-restore copies), settings.json and
#                            the keys file
#
# Never deletes config.toml, the checkout, or anything that needs sudo.
# Safe to run again.
set -euo pipefail

USER=${USER:-$(id -un)}
PURGE=0
for arg in "$@"; do
    case "$arg" in
        --purge) PURGE=1 ;;
        *) echo "usage: uninstall.sh [--purge]" >&2; exit 2 ;;
    esac
done

DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
UNIT=~/.config/systemd/user/powermon.service
LINK=~/.local/bin/pwr

# Where the data lives, read the way the installer reads it. If the config is
# unreadable, fall back to the defaults next to the checkout.
read -r DB SETTINGS KEYS < <(cd "$DIR" && python3 - 2>/dev/null <<'EOF' || echo "$DIR/powermon.db $DIR/settings.json -"
import os
import powermon
path = powermon.HERE / "config.toml"
cfg = powermon.load_config(path, overrides=False)
db = os.path.expanduser(str(cfg["sampling"].get("db") or powermon.HERE / "powermon.db"))
print(db, powermon.settings_path(cfg, path), end=" ")
k = str(cfg["server"].get("keys_file") or "")
print(os.path.join(str(path.parent), os.path.expanduser(k)) if k else "-")
EOF
)

if systemctl --user show-environment >/dev/null 2>&1; then
    systemctl --user disable --now powermon >/dev/null 2>&1 || true
else
    echo "uninstall: no systemd user session; the unit file is removed but a running service is not stopped" >&2
fi
rm -f "$UNIT"
if [ -L "$LINK" ]; then
    case "$(readlink "$LINK")" in
        "$DIR"/*) rm -f "$LINK" ;;
        *) echo "Left $LINK: it points outside this checkout." ;;
    esac
fi
systemctl --user daemon-reload 2>/dev/null || true
echo "Stopped and removed the powermon service and the pwr link."

# Everything --purge owns: files that exist right now.
purge=()
# .corrupt-* (a damaged database moved aside) and .before-restore-* (what
# --restore replaced) are copies of the same data, with their own -wal/-shm.
for f in "$DB" "$DB-wal" "$DB-shm" "$DB".bak-* "$DB".corrupt-* "$DB".before-restore-* \
         "$DB".restoring "$SETTINGS" "$KEYS"; do
    [ "$f" != - ] && [ -e "$f" ] && purge+=("$f")
done

if [ "$PURGE" = 1 ]; then
    if [ ${#purge[@]} -eq 0 ]; then
        echo "Nothing to purge."
    else
        echo "Deleting:"
        printf '  %s\n' "${purge[@]}"
        rm -f -- "${purge[@]}"
    fi
    echo
    echo "Left in place (remove by hand if wanted):"
else
    echo
    echo "Left behind (nothing was deleted):"
    for f in "${purge[@]+"${purge[@]}"}"; do echo "  $f"; done
    echo "  (rerun with --purge to delete the data files listed above)"
fi
echo "  $DIR/config.toml   holds the access token"
echo "  $DIR   the checkout: rm -rf '$DIR'"
if [ -e /etc/udev/rules.d/90-rapl-readable.rules ]; then
    echo "  /etc/udev/rules.d/90-rapl-readable.rules   sudo rm /etc/udev/rules.d/90-rapl-readable.rules && sudo udevadm control --reload-rules"
fi
if [ -e "/var/lib/systemd/linger/$USER" ]; then
    echo "  lingering is enabled for $USER (the installer set it; it may serve other services): sudo loginctl disable-linger $USER"
fi
