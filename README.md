# gpsstatus 1.1.1

A small "is it healthy now?" web page for a Raspberry Pi time server running
[chrony](https://chrony-project.org/) with
[gpsfeed and gpsctl](https://github.com/philrandal/gpsctl).

It shows an overall green, amber or red verdict, the server name and uptime, the
gpsfeed and chrony services, the clock, the receiver, chrony's sources and the
a sky view, satellite signal levels, and a summary of NTP clients (counts, dropped requests
and the ten busiest addresses). gpsfeed and chrony can be started, stopped and
restarted from the page.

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
* If the files cannot be used when the service starts, it stops with the reason in `journalctl -u gpsstatus`; it does not
  fall back to HTTP.

## Tests

    python3 -m unittest discover tests

The tests fake `chronyc`, `gpsctl`, `systemctl` and `sudo`, so they need no
receiver and no root. They do not exercise the pages' JavaScript.

## Verdict

| Colour | Cause |
|---|---|
| Red | gpsfeed not answering, a service not active, chrony not answering or not synchronised, no GPS fix, antenna open or short, GPS or PPS silent for over 60 seconds |
| Amber | chrony following something other than PPS, PPS not selected, offset over 10 µs, fewer than 4 satellites used, jamming, or a reading that failed |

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

Running `gpsctl -Q` by hand while the page is collecting can mix up the two
replies; run it again.

## Screenshots

<img width="863" height="1146" alt="image" src="https://github.com/user-attachments/assets/22cf1e7c-04e8-477f-b4e1-d1eab5dca5a3" />

<img width="873" height="1269" alt="image" src="https://github.com/user-attachments/assets/c6e1a3bb-7118-46d6-b750-c4de2d7637f2" />

<img width="866" height="997" alt="image" src="https://github.com/user-attachments/assets/38181a26-8576-4eeb-8fd2-7bbd481a1d51" />

<img width="873" height="1075" alt="image" src="https://github.com/user-attachments/assets/59f8e23b-24e9-4ee8-b992-81f5aebbcf33" />

<img width="888" height="2774" alt="image" src="https://github.com/user-attachments/assets/507c050b-b96b-4764-8688-b9cfe31466bd" />

