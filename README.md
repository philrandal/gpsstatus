# gpsstatus 1.2.0

A small "is it healthy now?" web page for a Raspberry Pi time server running
[chrony](https://chrony-project.org/) with
[gpsfeed and gpsctl](https://github.com/philrandal/gpsctl).

It shows an overall green, amber or red verdict, the server name and uptime, the
gpsfeed and chrony services, the clock, the receiver, chrony's sources, recent
changes of verdict, a sky view, satellite signal levels, and a summary of NTP clients (counts, dropped requests
and the ten busiest addresses). gpsfeed and chrony can be started, stopped and
restarted from the page.

## Recent changes

The status page lists the last 20 changes of colour, with the time of each and the reasons seen while it lasted, so you
can see what happened while you were not looking. The last 500 are
kept in `/var/lib/gpsstatus/events.jsonl`. Nothing is recorded while gpsstatus is not running.

## Monitoring

`/health` is for a monitor such as Uptime Kuma running on another machine, which can also tell you that the Pi has
stopped. It answers `200` when the verdict is green or amber, and `503` when it is red, when the reading is more than
30 seconds old or before the first reading. The text is `ok`, `warn` or `bad`, then the reasons, one to a line:

    curl -i http://<server>:8080/health

The monitor must be in the addresses allowed (see Security). To be told about amber too, have it expect the word `ok`.

## CPU affinity

On a machine with four or more cores the installer keeps gpsstatus, and the
programs it starts, on cores 1 to 3, leaving core 0 to the PPS interrupt. This
lowered PPS jitter on a Raspberry Pi 5.

## Uninstall

    sudo sh uninstall.sh

This removes the service, program files, `sudo` rule, password, history and the
`gpsstatus` user. Add `--keep-data` to keep the password, history and user for a
later reinstall. gpsctl, gpsfeed and chrony are not touched.

## Graphs

`/graphs` (linked from the status page) has two tabs of graphs. **chrony:**
stratum, clock offset, RMS offset, PPS jitter, frequency error, skew, CPU
temperature and NTP requests per minute. **GPS receiver:** time accuracy, noise,
satellites used and average signal. Each can show 1 hour, 24 hours or 7 days.
One reading a minute is kept for 7 days in
`/var/lib/gpsstatus/history.csv`. The offset is the largest seen in each minute.

If Cockpit is installed and `cockpit.socket` is enabled, the status page has a
button at the top right that opens `https://<server>:9090/`, using the same name
or address as the status page.

For a view-only page, leave the password blank when the installer asks. If
`/etc/gpsstatus.password` does not exist, the page shows the services' state but
no password field or buttons.

## Requirements

* Python 3, `sudo` and systemd
* `gpsctl` in `/usr/local/bin`, and `chronyc`
* gpsfeed's query port, set in `/etc/gpsctl.conf`:

        [gpsfeed]
        query port = /run/gpsfeed.tty

* chrony refclocks with refids `GPS` and `PPS`
* a `dialout` group that can open the query port

## Install

    sudo sh install.sh

The installer asks for a password for the buttons. Then open
`http://<server>:8080/`, or `https://` if you have set up a certificate (below).

Only a salted scrypt hash of the password is stored. To change the password, delete `/etc/gpsstatus.password` and run the installer
again. To update, run the installer again from the new files.

## Port

The page is on port 8080. To use another, such as 80 for HTTP or 443 for HTTPS, set it in `/etc/default/gpsstatus`:

    GPSSTATUS_PORT=443

Then run the installer (again), or if it has already been run since version 1.1.1,
`sudo systemctl restart gpsstatus`. With 80 for HTTP or 443 for HTTPS the port can be left out of the address. Nothing
else may be using the port.

## HTTPS

With no certificate set, the page is plain HTTP. To serve it over HTTPS, put your certificate and key where the
`gpsstatus` user can read them (not under `/home`, which the service cannot see):

    sudo install -d /etc/gpsstatus
    sudo install -m 644 fullchain.pem /etc/gpsstatus/
    sudo install -m 640 -g gpsstatus privkey.pem /etc/gpsstatus/

and name them in `/etc/default/gpsstatus`:

    GPSSTATUS_CERT=/etc/gpsstatus/fullchain.pem
    GPSSTATUS_KEY=/etc/gpsstatus/privkey.pem

Then `sudo systemctl restart gpsstatus`, or run the installer (again), and open `https://<server>:8080/`. The port then
answers HTTPS only.

With a certificate, `http://<server>/` (port 80) redirects to the HTTPS page. If something else is using port 80, the
redirect is left off and the page is served as usual. To redirect from another port, set `GPSSTATUS_REDIRECT_PORT`;
set it to nothing to turn the redirect off.

* `GPSSTATUS_CERT` is a PEM file: the server's certificate first, then any intermediates. If the key is in the same file,
  leave `GPSSTATUS_KEY` out. The key must not have a passphrase.
* The certificate has to cover the name or address you type in the browser, and your devices have to trust whoever
  signed it.
* Renewing is up to whatever issued the certificate. New files are picked up without a restart.
* The page warns when less than a quarter of the certificate's lifetime is left, which normally means that renewal has
  failed, and reports it as not healthy once it has expired. This uses the `openssl` command.
* If the files cannot be used when the service starts, it stops with the reason in `journalctl -u gpsstatus`; it does not
  fall back to HTTP.

### Let's Encrypt

`le-cert.sh` gets a certificate for a Pi that cannot be reached from the internet, by proving the name through DNS, so no
port has to be opened. The name must point at the Pi's LAN address, and the DNS for it must be with one of:

| Provider   | Name                                      | What the script asks for                                   |
|------------|-------------------------------------------|------------------------------------------------------------|
| cPanel     | in a domain whose DNS is managed in cPanel | user name, server name and an API token                    |
| Cloudflare | in a domain on Cloudflare                  | an API token with Zone:Read and DNS:Edit for that domain |
| DuckDNS    | a free `something.duckdns.org` name        | the token shown on the DuckDNS page                        |

For Cloudflare, make the DNS record "DNS only", not proxied. Some routers refuse to resolve a public name to a LAN
address (DNS rebinding protection); if the name does not resolve at home, allow it in the router.

With gpsstatus installed:

    sudo sh le-cert.sh

It installs [acme.sh](https://github.com/acmesh-official/acme.sh) for root, which renews the certificate from cron. acme.sh
keeps the token in `/root/.acme.sh/account.conf`; if you replace the token, change it there. Treat it like a password, and
revoke it if the Pi is lost (a cPanel token can do whatever your account can).

#### Without cPanel, Cloudflare or DuckDNS

Run acme.sh yourself. These commands are for a root shell (`sudo su -`), with gpsstatus installed and `git` and `cron`
present. Replace `NAME` with the Pi's full name.

1. Install acme.sh:

        git clone --depth 1 https://github.com/acmesh-official/acme.sh
        cd acme.sh
        ./acme.sh --install
        cd /root/.acme.sh

2. Get the certificate, by **one** of these methods.

   **Another DNS provider that acme.sh supports.** Find it in the
   [dnsapi list](https://github.com/acmesh-official/acme.sh/wiki/dnsapi), `export` the settings it names, and use its
   plugin name in place of `dns_xxx`. Renewal is automatic.

        ./acme.sh --issue --server letsencrypt --keylength ec-384 -d NAME --dns dns_xxx

   **DNS alias**, if your provider has no API but you have a second domain with one of the providers above. In your own
   DNS, add a CNAME from `_acme-challenge.NAME` to `_acme-challenge.OTHERDOMAIN`, then give acme.sh the settings for the
   second domain's provider. Renewal is automatic.

        ./acme.sh --issue --server letsencrypt --keylength ec-384 -d NAME --dns dns_xxx --challenge-alias OTHERDOMAIN

   **HTTP on port 80**, only if the name resolves to your public address and your router forwards port 80 to the Pi. This
   exposes port 80 to the internet. It needs `socat` (`apt install socat`). Renewal is automatic, but port 80 must be
   free, so add `GPSSTATUS_REDIRECT_PORT=` to `/etc/default/gpsstatus` to turn off the redirect, and restart gpsstatus.
   The name must also work from your LAN, which needs a router that supports this (NAT loopback) or a local DNS entry.

        ./acme.sh --issue --server letsencrypt --keylength ec-384 -d NAME --standalone

   **DNS by hand**, with any DNS host. It does **not** renew itself. The first command shows a TXT record to add to your
   DNS; when it has appeared there, run the second.

        ./acme.sh --issue --server letsencrypt --keylength ec-384 -d NAME --dns --yes-I-know-dns-manual-mode-enough-go-ahead-please
        ./acme.sh --renew -d NAME --ecc --yes-I-know-dns-manual-mode-enough-go-ahead-please

   To renew, well before the certificate expires, run both again with `--force` added to the first, and update the TXT
   record.

3. Give the certificate to gpsstatus (once; acme.sh repeats the copy at each renewal):

        mkdir -p /etc/gpsstatus
        touch /etc/gpsstatus/privkey.pem
        chgrp gpsstatus /etc/gpsstatus/privkey.pem
        chmod 640 /etc/gpsstatus/privkey.pem
        ./acme.sh --install-cert -d NAME --ecc --fullchain-file /etc/gpsstatus/fullchain.pem --key-file /etc/gpsstatus/privkey.pem
        echo GPSSTATUS_CERT=/etc/gpsstatus/fullchain.pem >> /etc/default/gpsstatus
        echo GPSSTATUS_KEY=/etc/gpsstatus/privkey.pem >> /etc/default/gpsstatus
        systemctl restart gpsstatus

`le-cockpit.sh` works with a certificate got any of these ways.

To give Cockpit the same certificate, now and at each renewal, then run:

    sudo sh le-cockpit.sh

Open both pages by the full name, as the certificate covers nothing else. `uninstall.sh` leaves acme.sh, the certificate
and Cockpit's copy in place.

## Tests

    python3 -m unittest discover tests

The tests fake `chronyc`, `gpsctl`, `systemctl` and `sudo`, so they need no
receiver and no root. They do not exercise the pages' JavaScript.

## Verdict

| Colour | Cause |
|---|---|
| Red | gpsfeed not answering, a service not active, chrony not answering or not synchronised, no GPS fix, antenna open or short, GPS or PPS silent for over 60 seconds |
| Amber | GPS or PPS still silent in the first minute after gpsfeed starts, chrony following something other than PPS, PPS not selected, offset over 10 µs, fewer than 4 satellites used, jamming, or a reading that failed |

The thresholds are constants at the top of `gpsstatus.py`.

## Security

* Only clients on the RFC 1918 private ranges (10.0.0.0/8, 172.16.0.0/12,
  192.168.0.0/16) and the Pi itself are served; others are disconnected. To change
  the list, set `GPSSTATUS_ALLOW` (comma-separated networks) in `/etc/default/gpsstatus`.
* Anyone who can reach the page can read it. Without a certificate it is plain
  HTTP and the button password is sent unencrypted. Use it on a trusted LAN only,
  and do not expose its port to the internet.
* The page runs as the `gpsstatus` system user. `sudo` lets that user run only
  `systemctl start|stop|restart` for `gpsfeed.service` and `chrony.service`,
  `chronyc -n -c clients` and `chronyc -c serverstats`.
* Anyone who can read the page can see client IP addresses.
* It always queries through gpsfeed's query port, never the receiver's own port,
  and does not publish latitude, longitude or altitude.

With gpsctl 3.1.3 or later, `gpsctl -Q` can be run by hand while the page is collecting: the two take turns. Older
versions can mix up the replies; if so, run the command again.

## Screenshots

<img width="863" height="1146" alt="image" src="https://github.com/user-attachments/assets/22cf1e7c-04e8-477f-b4e1-d1eab5dca5a3" />

<img width="873" height="1269" alt="image" src="https://github.com/user-attachments/assets/c6e1a3bb-7118-46d6-b750-c4de2d7637f2" />

<img width="866" height="997" alt="image" src="https://github.com/user-attachments/assets/38181a26-8576-4eeb-8fd2-7bbd481a1d51" />

<img width="873" height="1075" alt="image" src="https://github.com/user-attachments/assets/59f8e23b-24e9-4ee8-b992-81f5aebbcf33" />

<img width="888" height="2774" alt="image" src="https://github.com/user-attachments/assets/507c050b-b96b-4764-8688-b9cfe31466bd" />

