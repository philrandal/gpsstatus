#!/bin/sh
# run with: sudo sh uninstall.sh              removes everything gpsstatus installed
#           sudo sh uninstall.sh --keep-data  keeps the password, history and gpsstatus user
# gpsctl, gpsfeed and chrony are not touched.
set -e
keep=
case "$*" in
  "") ;;
  --keep-data) keep=yes ;;
  *) echo "usage: sudo sh uninstall.sh [--keep-data]" >&2; exit 2 ;;
esac
if [ "$(id -u)" -ne 0 ]; then echo "Run with sudo" >&2; exit 1; fi

# not an error if it was never installed, or has already gone
systemctl disable --now gpsstatus.service 2>/dev/null || true
rm -f /etc/systemd/system/gpsstatus.service /etc/sudoers.d/gpsstatus
rm -rf /opt/gpsstatus
# only our own file: any other overrides you added stay
rm -f /etc/systemd/system/gpsstatus.service.d/cpu-affinity.conf
rmdir /etc/systemd/system/gpsstatus.service.d 2>/dev/null || true
systemctl daemon-reload

if [ -z "$keep" ]; then
  rm -f /etc/gpsstatus.password /etc/gpsstatus.password.tmp
  rm -rf /var/lib/gpsstatus
  if id gpsstatus >/dev/null 2>&1; then userdel gpsstatus; fi
fi
echo "gpsstatus removed"
