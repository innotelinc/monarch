#!/bin/sh
# See the comment on this mount in docker-compose.yml.
set -e
mkdir -p /config/tbin
cp -f /usr/bin/transmission-daemon /config/tbin/transmission-daemon
chmod 755 /config/tbin/transmission-daemon
rm -f /usr/bin/transmission-daemon
ln -s /config/tbin/transmission-daemon /usr/bin/transmission-daemon
