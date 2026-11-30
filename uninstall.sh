#!/usr/bin/env bash
# Remove the Pikneo systemd user service and the pikneo and pik links, and
# what an install from before the rename to Pikneo left: powermon.service and
# the pwr link.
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
UNITS=~/.config/systemd/user

# Where the data lives, read the way the installer reads it. If the config is
# unreadable, fall back to the defaults next to the checkout.
read -r DB SETTINGS KEYS < <(cd "$DIR" && python3 - 2>/dev/null <<'EOF' || echo "$DIR/pikneo.db $DIR/settings.json -"
import os
import pikneo
path = pikneo.HERE / "config.toml"
cfg = pikneo.load_config(path, overrides=False)
db = pikneo.database_path(cfg)
print(db, pikneo.settings_path(cfg, path), end=" ")
k = str(cfg["server"].get("keys_file") or "")
print(os.path.join(str(path.parent), os.path.expanduser(k)) if k else "-")
EOF
)

# powermon: the unit and link names from before the rename.
if systemctl --user show-environment >/dev/null 2>&1; then
    systemctl --user disable --now pikneo powermon >/dev/null 2>&1 || true
else
    echo "uninstall: no systemd user session; the unit file is removed but a running service is not stopped" >&2
fi
rm -f "$UNITS/pikneo.service" "$UNITS/powermon.service"
for LINK in ~/.local/bin/pikneo ~/.local/bin/pik ~/.local/bin/pwr; do
    [ -L "$LINK" ] || continue
    case "$(readlink "$LINK")" in
        "$DIR"/*) rm -f "$LINK" ;;
        *) echo "Left $LINK: it points outside this checkout." ;;
    esac
done
systemctl --user daemon-reload 2>/dev/null || true
echo "Stopped and removed the Pikneo service and the pikneo and pik links."

# Everything --purge owns: files that exist right now.
purge=()
# .corrupt-* (a damaged database moved aside) and .before-restore-* (what
# --restore replaced) are copies of the same data, with their own -wal/-shm.
# Files under the names from before the rename to Pikneo, next to the
# checkout, belong to this install too, whichever database is in use now.
OLD="$DIR/powermon.db"
for f in "$DB" "$DB-wal" "$DB-shm" "$DB".bak-* "$DB".corrupt-* "$DB".before-restore-* \
         "$DB".restoring "$SETTINGS" "$KEYS" \
         "$OLD" "$OLD-wal" "$OLD-shm" "$OLD".bak-* "$OLD".corrupt-* "$OLD".before-restore-* \
         "$OLD".pre-* "$OLD".restoring "$DIR/powermon-keys.json"; do
    [ "$f" != - ] && [ -e "$f" ] || continue
    case " ${purge[*]+"${purge[*]}"} " in *" $f "*) continue ;; esac   # listed already
    purge+=("$f")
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
