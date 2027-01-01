#!/bin/sh
# Give Cockpit the certificate that le-cert.sh got for gpsstatus, now and at every renewal.
# Run with: sudo sh le-cockpit.sh
set -e
die() { echo "$*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || die "Run with sudo"
unset SUDO_COMMAND SUDO_USER SUDO_UID SUDO_GID
export HOME=/root
home=/root/.acme.sh
dir=/etc/gpsstatus
[ -x $home/acme.sh ] && [ -f $dir/fullchain.pem ] || die "Run le-cert.sh first"
[ -d /etc/cockpit/ws-certs.d ] || die "Cockpit is not installed"

printf 'Full name on the certificate (e.g. ntp2.example.co.uk): '
read -r name
[ -d "$home/${name}_ecc" ] || die "acme.sh has no certificate for '$name'"

# run by acme.sh after each renewal.  Cockpit uses the last .crt in alphabetical order, with the .key of the same name.
hook=/usr/local/sbin/gpsstatus-cert-hook
cat > $hook <<'HOOK'
#!/bin/sh
set -e
dir=/etc/gpsstatus
# the group is gone if gpsstatus has been uninstalled; Cockpit still needs the new certificate
if getent group gpsstatus >/dev/null; then
  chgrp gpsstatus $dir/privkey.pem
  chmod 640 $dir/privkey.pem
fi
install -m 644 $dir/fullchain.pem /etc/cockpit/ws-certs.d/99-letsencrypt.crt
install -m 600 $dir/privkey.pem /etc/cockpit/ws-certs.d/99-letsencrypt.key
systemctl try-restart cockpit.service
HOOK
chmod 755 $hook

# this runs the hook straight away as well
$home/acme.sh --home $home --install-cert -d "$name" --ecc \
  --fullchain-file $dir/fullchain.pem --key-file $dir/privkey.pem --reloadcmd $hook
echo "Now open https://$name:9090/"
