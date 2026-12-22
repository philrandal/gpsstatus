#!/bin/sh
# run with: sudo sh install.sh
set -e
cd "$(dirname "$0")"
id gpsstatus >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin gpsstatus
command -v sudo >/dev/null
rules=$(mktemp)
for s in gpsfeed chrony; do
  for a in start stop restart; do
    echo "gpsstatus ALL=(root) NOPASSWD: /usr/bin/systemctl $a $s.service"
  done
done > "$rules"
# read-only, run once a minute, so left out of the logs
cat >> "$rules" <<'RULES'
Cmnd_Alias GPSSTATUS_READ = /usr/bin/chronyc -n -c clients, /usr/bin/chronyc -c serverstats
Defaults!GPSSTATUS_READ !syslog, !pam_session
gpsstatus ALL=(root) NOPASSWD: GPSSTATUS_READ
RULES
visudo -cf "$rules" >/dev/null
install -m 440 "$rules" /etc/sudoers.d/gpsstatus
rm -f "$rules"

if [ ! -s /etc/gpsstatus.password ]; then
  printf 'Choose a password for the buttons: '
  stty -echo; read -r pw; stty echo; echo
  if [ -z "$pw" ]; then echo "No password given, nothing more installed"; exit 1; fi
  (umask 027; printf '%s\n' "$pw" > /etc/gpsstatus.password)
  chgrp gpsstatus /etc/gpsstatus.password
fi

install -d /opt/gpsstatus
install -m 644 gpsstatus.py history.py index.html graphs.html /opt/gpsstatus/
install -m 644 gpsstatus.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable gpsstatus.service
systemctl restart gpsstatus.service
echo "Now open http://$(hostname):8080/"
