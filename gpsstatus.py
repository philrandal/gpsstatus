#!/usr/bin/env python3
""""Is it healthy now?" page for a chrony + gpsfeed + gpsctl time server.

A background thread collects the state every INTERVAL seconds, and page loads only
read the last result. The one thing a browser can change is to start, stop or
restart gpsfeed or chrony, which needs the password whose hash is in PASSWORD_FILE.
"""
import getpass
import hashlib
import hmac
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import history

VERSION = "1.2.0"
LISTEN = ("0.0.0.0", int(os.environ.get("GPSSTATUS_PORT", "8080")))
# with a certificate (a PEM file, with any intermediates after it) the page is served over HTTPS, otherwise over HTTP.
# The key may be in the same file, or in its own.
CERT = os.environ.get("GPSSTATUS_CERT", "")
KEY = os.environ.get("GPSSTATUS_KEY", "")
# with HTTPS, plain HTTP requests to this port are sent on to it; empty turns that off
REDIRECT_PORT = os.environ.get("GPSSTATUS_REDIRECT_PORT", "80")
# only these client addresses are served: the RFC 1918 private ranges, and the Pi itself
ALLOW = [ipaddress.ip_network(n.strip()) for n in os.environ.get(
    "GPSSTATUS_ALLOW", "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.0/8").split(",")]
INTERVAL = 10
STALE = 30                  # seconds: a reading older than this is not to be trusted (as on the page)
QUERY_PORT = os.environ.get("GPSSTATUS_QUERY_PORT", "/run/gpsfeed.tty")
GPSCTL = os.environ.get("GPSSTATUS_GPSCTL", "/usr/local/bin/gpsctl")
MAX_OFFSET = 10e-6          # seconds: warn above this
MAX_SILENCE = 60            # seconds without a reading before GPS or PPS is "not responding"
MIN_SATS = 4                # warn below this
SERVICES = ("gpsfeed", "chrony")
ACTIONS = ("start", "stop", "restart")
SYSTEMCTL = "/usr/bin/systemctl"      # these two must match the sudoers rules
CHRONYC = "/usr/bin/chronyc"
CLIENT_INTERVAL = 60                  # seconds between client summaries
TOP_CLIENTS = 10
client_cache = [0.0, None]            # when read, what was read
PASSWORD_FILE = os.environ.get("GPSSTATUS_PASSWORD_FILE", "/etc/gpsstatus.password")
guessing = threading.Lock()           # one password check at a time, so guessing is slow
wake = threading.Event()              # collect again now
HERE = os.path.dirname(os.path.abspath(__file__))

latest = {"level": "warn", "problems": ["Collecting first reading"]}
latest_at = time.monotonic()


def run(*cmd, timeout=8):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        lines = (p.stderr or p.stdout).strip().splitlines()
        raise RuntimeError(lines[-1] if lines else "exit %d" % p.returncode)
    return p.stdout


def chrony_tracking():
    f = run("chronyc", "-c", "tracking").strip().split(",")
    return {"reference": f[1], "stratum": int(f[2]), "offset_s": float(f[4]),
            "rms_offset_s": float(f[6]), "freq_ppm": float(f[7]), "skew_ppm": float(f[9]), "leap": f[13]}


def pps_jitter():
    """chrony's standard deviation of the PPS samples, or None if there is no PPS source."""
    for line in run("chronyc", "-c", "sourcestats").strip().splitlines():
        f = line.split(",")
        # name, points, runs, span, frequency, skew, offset, standard deviation
        if f[0] == "PPS" and int(f[1]) > 1:
            return float(f[7])
    return None


def chrony_sources():
    out = []
    for line in run("chronyc", "-c", "sources").strip().splitlines():
        f = line.split(",")
        out.append({"mode": f[0], "state": f[1], "name": f[2],
                    "reach": int(f[5], 8), "last_rx": f[6], "offset_s": float(f[7])})
    return out


def gpsctl(query):
    # -p is always given, so gpsctl can never fall back to the receiver's own port
    if not os.path.exists(QUERY_PORT):
        raise RuntimeError("no query port at %s" % QUERY_PORT)
    return json.loads(run(GPSCTL, "-p", QUERY_PORT, "-Q", query, "-j"))


def uptime():
    with open("/proc/uptime") as fh:
        return float(fh.read().split()[0])


def addresses():
    # IPv4 only, as that is all the page is served on
    return [a for a in run("hostname", "-I").split() if ":" not in a]


def units():
    out = []
    for name in SERVICES:
        text = run("systemctl", "show", name + ".service", "-p", "ActiveState", "-p", "SubState",
                   "-p", "NRestarts", "-p", "ActiveEnterTimestampMonotonic")
        v = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        since = int(v.get("ActiveEnterTimestampMonotonic") or 0) / 1e6
        active = v.get("ActiveState", "unknown")
        out.append({"name": name, "active": active, "sub": v.get("SubState", ""),
                    "restarts": int(v.get("NRestarts") or 0),
                    "for_s": round(uptime() - since) if active == "active" and since else None})
    return out


def cockpit_enabled():
    """True if Cockpit is installed and its socket is enabled; a server without it is not a fault."""
    try:
        return run("systemctl", "show", "cockpit.socket", "-p", "UnitFileState").strip() == "UnitFileState=enabled"
    except Exception:
        return False


def read_clients():
    clients = []
    for line in run("sudo", "-n", CHRONYC, "-n", "-c", "clients").strip().splitlines():
        f = line.split(",")
        # address, NTP requests, NTP dropped, two intervals, seconds since last, ...
        if f[0] in ("127.0.0.1", "::1") or int(f[1]) == 0:
            continue
        clients.append({"address": f[0], "requests": int(f[1]), "dropped": int(f[2]), "last_s": int(f[5])})
    stats = run("sudo", "-n", CHRONYC, "-c", "serverstats").strip().split(",")
    clients.sort(key=lambda c: c["requests"], reverse=True)
    return {"total": len(clients), "last_hour": sum(c["last_s"] <= 3600 for c in clients),
            "requests": int(stats[0]), "dropped": int(stats[1]), "busiest": clients[:TOP_CLIENTS]}


def client_summary():
    if client_cache[1] is None or time.monotonic() - client_cache[0] >= CLIENT_INTERVAL:
        try:
            summary = read_clients()
        except Exception as e:      # shown in its own card: not a health problem
            summary = {"error": str(e)}
        client_cache[:] = [time.monotonic(), summary]
    return client_cache[1]


def certificate_dates(path):
    """When the first certificate in the file starts and expires, as times in seconds."""
    out = run("openssl", "x509", "-in", path, "-noout", "-startdate", "-enddate")
    dates = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    return ssl.cert_time_to_seconds(dates["notBefore"]), ssl.cert_time_to_seconds(dates["notAfter"])


def collect():
    data, bad, warn = {"version": VERSION, "host": socket.gethostname()}, [], []

    def get(key, label, func, *args):
        try:
            data[key] = func(*args)
        except Exception as e:  # shown on the page, never fatal
            warn.append("%s: %s" % (label, e))

    get("addresses", "IP address", addresses)
    get("uptime_s", "uptime", uptime)
    get("units", "systemd", units)
    get("tracking", "chrony", chrony_tracking)
    get("sources", "chrony sources", chrony_sources)
    get("pps_jitter_s", "PPS jitter", pps_jitter)
    data["clients"] = client_summary()
    data["cockpit"] = cockpit_enabled()
    data["controls"] = os.path.exists(PASSWORD_FILE)   # no password, no buttons
    before = len(warn)
    get("fix", "GPS fix", gpsctl, "fix")
    get("satellites", "Satellites", gpsctl, "satellites")
    get("hardware", "Antenna", gpsctl, "hardware")

    # gpsfeed is judged by what it does: it answers on its query port, and chrony hears from it
    answering = any(k in data for k in ("fix", "satellites", "hardware"))
    data["gpsfeed"] = "answering" if answering else "not answering"
    if not answering:
        # one fault, so one line: the stopped service if that is the cause (listed below), otherwise why
        # the first query failed. The other failures and the silent refclocks only follow from it.
        reason = warn[before].partition(": ")[2]
        del warn[before:]
        if not any(u["name"] == "gpsfeed" and u["active"] != "active" for u in data.get("units", [])):
            bad.append("gpsfeed is not answering: " + reason)
    # just after gpsfeed starts, chrony has nothing recent from GPS or PPS yet. Not if systemd has been
    # restarting it, as then it may be failing over and over.
    starting = any(u["name"] == "gpsfeed" and u["active"] == "active" and not u.get("restarts")
                   and u.get("for_s") is not None and u["for_s"] < MAX_SILENCE for u in data.get("units", []))
    waiting = []
    # flag the two local reference clocks: the page shows a flagged line in red
    for s in data.get("sources", []):
        if s["name"] not in ("GPS", "PPS"):
            continue
        last = int(s["last_rx"]) if s["last_rx"].isdigit() else None
        silent = s["reach"] == 0 or last is None or last > MAX_SILENCE
        s["alert"] = silent or (s["name"] == "PPS" and s["state"] != "*")
        if not answering:
            continue                # still shown in red in the list of sources
        if silent and starting:
            waiting.append(s["name"])
        elif silent:
            bad.append("%s is not responding" % s["name"])
        elif s["alert"]:
            warn.append("PPS is not selected")

    if waiting:
        warn.append("waiting for %s after gpsfeed started" % " and ".join(waiting))

    for u in data.get("units", []):
        if u["active"] != "active":
            bad.append("%s service is %s" % (u["name"], u["active"]))

    t = data.get("tracking")
    if t is None:
        bad.append("chrony is not answering")
    else:
        if t["leap"] == "Not synchronised":
            bad.append("chrony is not synchronised")
        elif t["reference"] != "PPS":
            warn.append("chrony is following %s, not PPS" % (t["reference"] or "nothing"))
        if abs(t["offset_s"]) > MAX_OFFSET:
            warn.append("clock offset is above %g µs" % (MAX_OFFSET * 1e6))

    f = data.get("fix")
    if f:
        if not f["fix"]["valid"]:
            bad.append("no GPS fix")
        if f["number_of_satellites_used"] < MIN_SATS:
            warn.append("only %d satellites used" % f["number_of_satellites_used"])

    h = data.get("hardware")
    if h:
        if h["antenna"]["status"] in ("short circuit", "open circuit"):
            bad.append("antenna: " + h["antenna"]["status"])
        if h["jamming"]["state"] in ("warning", "critical"):
            warn.append("jamming: " + h["jamming"]["state"])

    if CERT:
        try:
            start, end = certificate_dates(CERT)
            left = end - time.time()
            when = time.strftime("%Y-%m-%d", time.localtime(end))
            # renewal is normally due with a third of the lifetime left, so a quarter means it has not happened
            if left <= 0:
                bad.append("the certificate expired on " + when)
            elif left < (end - start) / 4:
                warn.append("the certificate expires on " + when + ": has renewal failed?")
        except Exception as e:
            warn.append("certificate: %s" % e)

    # the position is not needed to judge health, so do not publish it
    if f:
        for k in ("latitude_deg", "longitude_deg", "height_above_ellipsoid_mm",
                  "height_above_mean_sea_level_mm"):
            f["fix"].pop(k, None)

    data["level"] = "bad" if bad else "warn" if warn else "ok"
    data["problems"] = bad + warn
    return data


def collector():
    global latest, latest_at
    while True:
        result = collect()
        latest, latest_at = result, time.monotonic()
        try:
            history.record_event(result)
            history.record(result)
        except Exception as e:      # a full disk must not stop the status page
            print("history: %s" % e, flush=True)
        wake.wait(INTERVAL)
        wake.clear()


def hash_password(password, salt=None):
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1)
    return "scrypt$%s$%s" % (salt.hex(), digest.hex())


def matches(given, stored):
    try:
        kind, salt, _ = stored.split("$")
        return kind == "scrypt" and hmac.compare_digest(hash_password(given, bytes.fromhex(salt)), stored)
    except ValueError:
        return False


def set_password():
    """For the installer: hash an old plain-text password file, or ask for a new password."""
    try:
        with open(PASSWORD_FILE) as fh:
            old = fh.read().strip()
    except FileNotFoundError:
        old = ""
    if old.startswith("scrypt$"):
        return
    password = old
    if not password:
        password = getpass.getpass("Choose a password for the buttons (blank for view only): ").strip()
        if not password:
            if os.path.exists(PASSWORD_FILE):       # an empty file would still show buttons
                os.remove(PASSWORD_FILE)
            print("No password: the page will have no buttons")
            return
        if getpass.getpass("Type it again: ").strip() != password:
            sys.exit("Passwords are different, nothing more installed")
    tmp = PASSWORD_FILE + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
        fh.write(hash_password(password) + "\n")
    os.replace(tmp, PASSWORD_FILE)


def password_ok(given):
    try:
        with open(PASSWORD_FILE) as fh:
            stored = fh.read().strip()
    except OSError:
        return False
    with guessing:
        ok = matches(given, stored)
        if not ok:
            time.sleep(2)
    return ok


def allowed(address):
    return any(ipaddress.ip_address(address) in net for net in ALLOW)


def no_passphrase():
    raise ValueError("the key is encrypted, and a service cannot ask for its passphrase")


class Certificate:
    """The TLS context for a certificate and key, read again when either file changes, so a renewal needs no restart."""

    def __init__(self, cert, key=""):
        self.cert, self.key = cert, key or cert
        self.lock = threading.Lock()
        self.stamp = self.files()
        self.current = self.load()      # at startup a bad file is an error: never fall back to plain HTTP

    def files(self):
        stamp = []
        for path in (self.cert, self.key):
            try:
                st = os.stat(path)
                stamp.append((st.st_mtime_ns, st.st_ino, st.st_size))
            except OSError:
                stamp.append(None)
        return stamp

    def load(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(self.cert, self.key, password=no_passphrase)
        return context

    def context(self):
        with self.lock:
            stamp = self.files()
            if stamp != self.stamp:
                self.stamp = stamp
                try:
                    self.current = self.load()
                    print("certificate reloaded", flush=True)
                except (OSError, ValueError) as e:     # half written, perhaps: keep the old one until it changes again
                    print("certificate not reloaded, keeping the old one: %s" % e, flush=True)
            return self.current


class Server(ThreadingHTTPServer):
    certificate = None                  # a Certificate for HTTPS

    def verify_request(self, request, client_address):
        return allowed(client_address[0])     # anyone else is disconnected unanswered

    def finish_request(self, request, client_address):
        if self.certificate is None:
            return super().finish_request(request, client_address)
        # the handshake is done here, in the connection's own thread, so a slow client holds up nobody else
        request.settimeout(Handler.timeout)
        try:
            tls = self.certificate.context().wrap_socket(request, server_side=True)
        except OSError:                 # not TLS, or the browser does not trust the certificate
            return
        try:
            super().finish_request(tls, client_address)
        finally:
            try:
                tls.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            tls.close()


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def do_POST(self):
        # requiring JSON stops another web site submitting a plain form to us
        if self.path != "/action" or self.headers.get_content_type() != "application/json":
            return self.send_error(404)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1000:
                raise ValueError
            req = json.loads(self.rfile.read(length))
            unit, action, password = req["service"], req["action"], str(req["password"])
            if unit not in SERVICES or action not in ACTIONS:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return self.answer(400, "bad request")
        if not password_ok(password):
            return self.answer(403, "wrong password")
        print("%s: %s %s" % (self.client_address[0], action, unit), flush=True)
        try:
            run("sudo", "-n", SYSTEMCTL, action, unit + ".service", timeout=100)
        except Exception as e:
            return self.answer(500, str(e))
        finally:
            try:
                latest["units"] = units()     # so the buttons update at once
            except Exception:
                pass
            wake.set()
        self.answer(200, "done")

    def answer(self, code, message):
        self.reply("application/json", json.dumps({"message": message}).encode(), code)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/graphs"):
            with open(os.path.join(HERE, "index.html" if path == "/" else "graphs.html"), "rb") as fh:
                self.reply("text/html; charset=utf-8", fh.read())
        elif path == "/history.json":
            span = {"span=3600": 3600, "span=604800": 604800}.get(self.path.partition("?")[2], 86400)
            self.reply("application/json", json.dumps(history.series(span)).encode())
        elif path == "/status.json":
            body = dict(latest, age_s=round(time.monotonic() - latest_at), events=history.recent_events())
            self.reply("application/json", json.dumps(body).encode())
        elif path == "/health":
            self.health()
        else:
            self.send_error(404)

    def health(self):
        """For monitors: 200 when healthy or amber, 503 when red or when there is no current reading."""
        data, age = latest, time.monotonic() - latest_at
        if "version" not in data:                  # nothing collected yet
            level, problems = "bad", data["problems"]
        elif age > STALE:
            level, problems = "bad", ["data is stale"]
        else:
            level, problems = data["level"], data["problems"]
        text = "".join(line + "\n" for line in [level] + problems)
        self.reply("text/plain; charset=utf-8", text.encode(), 503 if level == "bad" else 200)

    def do_HEAD(self):
        if self.path.split("?")[0] == "/health":
            self.health()
        else:
            self.send_error(404)

    def reply(self, ctype, body, code=200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_message(self, *args):
        pass


class Redirect(BaseHTTPRequestHandler):
    """Sends a plain HTTP request on to the HTTPS page, by the name or address the browser used."""
    timeout = 10
    https_port = 443

    def do_GET(self):
        name = re.fullmatch(r"([A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(:[0-9]*)?", self.headers.get("Host", ""))
        host = name.group(1) if name else self.connection.getsockname()[0]
        port = "" if self.https_port == 443 else ":%d" % self.https_port
        path = self.path if self.path.startswith("/") else "/"
        # temporary (307), so browsers do not go on doing it if the certificate is later removed
        self.send_response(307)
        self.send_header("Location", "https://%s%s%s" % (host, port, path))
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_HEAD = do_GET

    def log_message(self, *args):
        pass


def redirect_server(address, https_port):
    """The server that redirects to HTTPS, or None if its port cannot be used: the page is more important."""
    handler = type("Redirect", (Redirect,), {"https_port": https_port})
    try:
        return Server(address, handler)
    except (OSError, OverflowError) as e:
        print("no redirect from port %d: %s" % (address[1], e), flush=True)
        return None


if __name__ == "__main__":
    if sys.argv[1:] == ["--set-password"]:
        set_password()
        sys.exit()
    certificate = None
    if KEY and not CERT:
        sys.exit("GPSSTATUS_KEY is set but GPSSTATUS_CERT is not")
    if CERT:
        try:
            certificate = Certificate(CERT, KEY)
        except (OSError, ValueError) as e:
            sys.exit("cannot use the certificate %s%s: %s" % (CERT, " with the key " + KEY if KEY else "", e))
    history.load()
    history.load_events()
    threading.Thread(target=collector, daemon=True).start()
    server = Server(LISTEN, Handler)
    server.certificate = certificate
    print("serving %s on port %d" % ("HTTPS" if certificate else "HTTP", LISTEN[1]), flush=True)
    if certificate and REDIRECT_PORT and int(REDIRECT_PORT) != LISTEN[1]:
        redirect = redirect_server((LISTEN[0], int(REDIRECT_PORT)), LISTEN[1])
        if redirect:
            threading.Thread(target=redirect.serve_forever, daemon=True).start()
            print("redirecting HTTP on port %s to HTTPS" % REDIRECT_PORT, flush=True)
    server.serve_forever()
