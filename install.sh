#!/bin/sh
# run with: sudo sh install.sh
set -e
cd "$(dirname "$0")"
id gpsstatus >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin gpsstatus
# only a salted hash is stored; a plain-text file from an older version is converted
python3 -B gpsstatus.py --set-password
if [ -f /etc/gpsstatus.password ]; then
  chgrp gpsstatus /etc/gpsstatus.password
  chmod 640 /etc/gpsstatus.password
fi

command -v sudo >/dev/null
rules=$(mktemp)
# with no password there are no buttons, so systemctl is not allowed at all
if [ -f /etc/gpsstatus.password ]; then
  for s in gpsfeed chrony; do
    for a in start stop restart; do
      echo "gpsstatus ALL=(root) NOPASSWD: /usr/bin/systemctl $a $s.service"
    done
  done
fi > "$rules"
# read-only, run once a minute, so left out of the logs
cat >> "$rules" <<'RULES'
Cmnd_Alias GPSSTATUS_READ = /usr/bin/chronyc -n -c clients, /usr/bin/chronyc -c serverstats
Defaults!GPSSTATUS_READ !syslog, !pam_session
gpsstatus ALL=(root) NOPASSWD: GPSSTATUS_READ
RULES
visudo -cf "$rules" >/dev/null
install -m 440 "$rules" /etc/sudoers.d/gpsstatus
rm -f "$rules"

install -d /opt/gpsstatus
install -m 644 gpsstatus.py history.py index.html graphs.html /opt/gpsstatus/
install -m 644 gpsstatus.service /etc/systemd/system/
# keep this service and the programs it starts off CPU0, which handles the PPS interrupt;
# doing so lowered the PPS jitter on a Pi 5
dropin=/etc/systemd/system/gpsstatus.service.d
if [ "$(getconf _NPROCESSORS_ONLN)" -ge 4 ]; then
  install -d "$dropin"
  printf '[Service]\nCPUAffinity=1 2 3\n' > "$dropin/cpu-affinity.conf"
else
  rm -f "$dropin/cpu-affinity.conf"
fi
systemctl daemon-reload
systemctl enable gpsstatus.service
systemctl restart gpsstatus.service
scheme=http
if grep -Eqs '^GPSSTATUS_CERT=.' /etc/default/gpsstatus; then scheme=https; fi
port=$(sed -n 's/^GPSSTATUS_PORT=//p' /etc/default/gpsstatus 2>/dev/null | tail -n 1)
port=${port:-8080}
case "$scheme:$port" in
  http:80|https:443) port= ;;
esac
echo "Now open $scheme://$(hostname)${port:+:$port}/"
