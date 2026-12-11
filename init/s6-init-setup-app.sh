#!/command/with-contenv bash
# shellcheck shell=bash

# Replaces hotio's init-setup-app (mounted over
# /etc/s6-overlay/s6-rc.d/init-setup-app/run in docker-compose.yml).
#
# The image's own script chowns every file under /usr/share/jellyfin before
# Jellyfin starts. Those files come from the image layers, so each chown copies
# the file up into the container's writable layer first: measured at 1.1-2.3 s
# per file on this host, 29 minutes for the 2 348 files, on every recreate - long
# enough that the updater's 900 s health gate rolled a good image back twice
# (2026-12-11) and the healthcheck needed a 1200 s start period.
#
# The tree is read-only content. The image ships it world-readable, Jellyfin only
# reads it as hotio, and every write goes to /config (plugins, metadata,
# transcodes). So the pass runs only if hotio genuinely cannot read the web
# client: one stat per start instead of 2 348 copy-ups, and the ownership is
# still fixed if a future image changes the modes.
if ! s6-setuidgid hotio test -r "${JELLYFIN_WEB_DIR:-/usr/share/jellyfin/web}/index.html"; then
    find /usr/share/jellyfin \( ! -user hotio -or ! -group hotio \) -exec chown hotio:hotio {} +
fi
