#!/bin/sh
# Get a Let's Encrypt certificate for gpsstatus, proving the name through DNS
# (cPanel, Cloudflare or DuckDNS).
# Run with: sudo sh le-cert.sh
# Needs gpsstatus 1.1.0 or later. Renewal is automatic (acme.sh adds a cron job for root).
set -e
die() { echo "$*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || die "Run with sudo"
grep -q GPSSTATUS_CERT /opt/gpsstatus/gpsstatus.py 2>/dev/null || die "Install gpsstatus 1.1.0 or later first"

# reads a secret into $token without showing it
ask_token() {
  printf '%s (not shown): ' "$1"
  stty -echo 2>/dev/null || true
  read -r token
  stty echo 2>/dev/null || true
  echo
}

echo "Where is the DNS for the page's name?"
echo "  1) cPanel"
echo "  2) Cloudflare"
echo "  3) DuckDNS"
printf 'Type 1, 2 or 3: '
read -r choice
case "$choice" in
  1) dns=dns_cpanel ;;
  2) dns=dns_cf ;;
  3) dns=dns_duckdns ;;
  *) die "Type 1, 2 or 3" ;;
esac
printf 'Full name for the page (e.g. ntp2.example.co.uk): '
read -r name
[ -n "$name" ] || die "A name is needed"

case $dns in
  dns_cpanel)
    printf 'cPanel user name: '
    read -r user
    printf 'cPanel server (as in its address bar, e.g. server1.hostpapa.co.uk): '
    read -r server
    ask_token 'cPanel API token'
    [ -n "$user" ] && [ -n "$server" ] && [ -n "$token" ] || die "All of these are needed"
    # keep only the host from whatever was typed, and use cPanel's https port
    server=${server#*://}
    server=${server%%/*}
    server=${server%%:*}
    export cPanel_Username="$user" cPanel_Apitoken="$token" cPanel_Hostname="https://$server:2083"
    ;;
  dns_cf)
    ask_token 'Cloudflare API token'
    [ -n "$token" ] || die "The token is needed"
    export CF_Token="$token"
    ;;
  dns_duckdns)
    case $name in *.duckdns.org) ;; *) die "A DuckDNS name ends in .duckdns.org" ;; esac
    ask_token 'DuckDNS token'
    [ -n "$token" ] || die "The token is needed"
    export DuckDNS_Token="$token"
    ;;
esac

for tool in git crontab openssl curl; do
  if ! command -v $tool >/dev/null; then
    case $tool in crontab) pkg=cron ;; *) pkg=$tool ;; esac
    apt-get install -y "$pkg"
  fi
done

# acme.sh refuses to run if it can see it was started with sudo
unset SUDO_COMMAND SUDO_USER SUDO_UID SUDO_GID
export HOME=/root
home=/root/.acme.sh
acme="$home/acme.sh"
if [ ! -x "$acme" ]; then
  tmp=$(mktemp -d)
  git clone -q --depth 1 https://github.com/acmesh-official/acme.sh "$tmp/src"
  (cd "$tmp/src" && ./acme.sh --install --home "$home")
  rm -rf "$tmp"
fi

# a certificate got another way is replaced, so that renewals use the provider chosen now
force=
saved="$home/${name}_ecc/$name.conf"
[ ! -f "$saved" ] || grep -q "^Le_Webroot='$dns'" "$saved" || force=--force
rc=0
"$acme" --home "$home" --issue --server letsencrypt --dns $dns -d "$name" --keylength ec-384 $force || rc=$?
# 2 means there is already a certificate which is not yet due for renewal
[ $rc -eq 0 ] || [ $rc -eq 2 ] || die "No certificate: see the messages above. Nothing in gpsstatus has changed."

dir=/etc/gpsstatus
install -d -m 755 $dir
# made first, so that acme.sh writes into a file gpsstatus can read and others cannot
[ -f $dir/privkey.pem ] || install -m 640 -g gpsstatus /dev/null $dir/privkey.pem
# run after each renewal; if le-cockpit.sh has been used, keep Cockpit up to date too
reload="chgrp gpsstatus $dir/privkey.pem && chmod 640 $dir/privkey.pem"
hook=/usr/local/sbin/gpsstatus-cert-hook
[ ! -x $hook ] || reload=$hook
"$acme" --home "$home" --install-cert -d "$name" --ecc \
  --fullchain-file $dir/fullchain.pem --key-file $dir/privkey.pem \
  --reloadcmd "$reload"

conf=/etc/default/gpsstatus
touch $conf
sed -i '/^GPSSTATUS_CERT=/d; /^GPSSTATUS_KEY=/d' $conf
# a file without a final newline would join the next line on to its last one
[ -z "$(tail -c 1 $conf)" ] || echo >> $conf
printf 'GPSSTATUS_CERT=%s/fullchain.pem\nGPSSTATUS_KEY=%s/privkey.pem\n' $dir $dir >> $conf
systemctl restart gpsstatus.service
sleep 2
systemctl is-active --quiet gpsstatus.service || die "gpsstatus did not start: journalctl -u gpsstatus"
port=$(sed -n 's/^GPSSTATUS_PORT=//p' $conf | tail -n 1)
port=${port:-8080}
[ "$port" != 443 ] || port=
echo "Now open https://$name${port:+:$port}/"
