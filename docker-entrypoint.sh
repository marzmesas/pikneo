#!/bin/sh
# First start: write /data/config.toml from the example, bound to all interfaces,
# with an access token. Later starts leave an existing config.toml untouched.
set -eu
# config.toml (the token), the database and its backups: owner only.
umask 077

CONFIG=/data/config.toml

if [ ! -e "$CONFIG" ]; then
    # POWERMON_TOKEN: the name from before the rename to Pikneo, still honoured
    # (compatibility; can be removed in a later release).
    if [ -n "${PIKNEO_TOKEN:-${POWERMON_TOKEN:-}}" ]; then
        token="${PIKNEO_TOKEN:-$POWERMON_TOKEN}"
    else
        token=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')
        # Printed once, on the first start only, so the operator can find it.
        # Whoever can read this container's log can run commands in it too,
        # so this adds nobody; but a log shipped elsewhere carries it: set
        # PIKNEO_TOKEN instead if logs leave the host. See SECURITY.md.
        echo "pikneo: generated access token: $token"
    fi

    # Escape backslash and double quote so the value is a valid TOML string.
    # It travels through the environment, so awk does not reinterpret escapes.
    token_toml=$(printf '%s' "$token" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')

    # Only the first "host =" and first "token =" lines are the [server] keys
    # (the example has other token-like keys later). The db key goes under [sampling].
    PIKNEO_TOKEN_TOML="$token_toml" awk '
        BEGIN { hd = 0; td = 0 }
        !hd && /^host = /  { print "host = \"0.0.0.0\""; hd = 1; next }
        !td && /^token = / { print "token = \"" ENVIRON["PIKNEO_TOKEN_TOML"] "\""; td = 1; next }
        /^\[sampling\][ \t]*$/ { print; print "db = \"/data/pikneo.db\""; next }
        { print }
    ' /app/config.example.toml > "$CONFIG.tmp"
    mv "$CONFIG.tmp" "$CONFIG"
fi

exec python3 /app/pikneo.py /data/config.toml
