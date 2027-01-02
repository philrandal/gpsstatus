"""Run from the repository root:  python3 -m unittest discover tests

No receiver, chrony, systemd or root needed: every external command is faked.
"""
import http.client
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

import gpsstatus  # noqa: E402
import history    # noqa: E402

HOUR = 3600


class Fake:
    """Stands in for gpsstatus.run(); the attributes are what the "system" reports."""

    def __init__(self):
        self.reference, self.offset, self.leap = "PPS", 2e-7, "Normal"
        self.gps, self.pps = ("?", "377", "12"), ("*", "377", "3")   # state, reach, last rx
        self.active = {"gpsfeed": "active", "chrony": "active"}
        self.valid, self.used, self.antenna, self.jamming = True, 11, "OK", "OK"
        self.failing = set()
        self.cockpit = "enabled"
        self.commands = []

    def __call__(self, *cmd, timeout=8):
        self.commands.append(cmd)
        name = os.path.basename(cmd[0])
        if name in self.failing:
            raise RuntimeError(name + " failed")
        if name == "sudo":
            if "clients" in cmd:
                return ("127.0.0.1,9,0,6,-6,1,0,0,0,1\n"
                        "192.168.1.20,50,0,6,-6,12,0,0,0,1\n"
                        "192.168.1.30,70,2,6,-6,7200,0,0,0,1\n"
                        "192.168.1.40,0,0,6,-6,5,3,0,0,1\n")
            if "serverstats" in cmd:
                return "120,2,0,0,0\n"
            return ""                                                # systemctl start etc.
        if name == "hostname":
            return "192.168.1.10 fd00::1 \n"
        if name == "systemctl":
            if "cockpit.socket" in cmd:
                return "UnitFileState=%s\n" % self.cockpit
            unit = cmd[2].split(".")[0]
            return ("ActiveState=%s\nSubState=x\nNRestarts=0\n"
                    "ActiveEnterTimestampMonotonic=1000000\n" % self.active[unit])
        if name == "chronyc" and "tracking" in cmd:
            return "50505300,%s,1,1.0,%r,0,4e-7,-3.1,0,0,0,0,4,%s\n" % (self.reference, self.offset, self.leap)
        if name == "chronyc" and "sourcestats" in cmd:
            return "GPS,20,9,300,0.1,0.2,0.003,0.0004\nPPS,16,8,60,0.01,0.02,1e-9,2.5e-7\n"
        if name == "chronyc":
            return "".join("#,%s,%s,0,4,%s,%s,0.001,0.001,0.1\n" % (s[0], n, s[1], s[2])
                           for n, s in (("GPS", self.gps), ("PPS", self.pps)))
        query = cmd[cmd.index("-Q") + 1]
        return json.dumps({
            "fix": {"fix": {"valid": self.valid, "3d": True, "latitude_deg": 52.0, "longitude_deg": -2.0},
                    "number_of_satellites_used": self.used, "time": {"accuracy_ns": 20}},
            "satellites": {"satellites": [{"gnssID": "GPS", "satelliteID": 1, "CNo": 40, "used": True,
                                           "elevation": 50, "azimuth": 90}]},
            "hardware": {"antenna": {"status": self.antenna}, "jamming": {"state": self.jamming}},
        }[query])


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        port = os.path.join(self.tmp.name, "tty")
        open(port, "w").close()
        self.fake = Fake()
        for target, name, value in ((gpsstatus, "run", self.fake),
                                    (gpsstatus, "uptime", lambda: 86400),   # so services are long started
                                    (gpsstatus, "QUERY_PORT", port),
                                    (gpsstatus, "PASSWORD_FILE", os.path.join(self.tmp.name, "pw")),
                                    (gpsstatus, "client_cache", [0.0, None]),
                                    (history, "PATH", os.path.join(self.tmp.name, "history.csv")),
                                    (history, "EVENTS", os.path.join(self.tmp.name, "events.jsonl"))):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        history.rows.clear()
        history.events.clear()
        history.peak, history.worst, history.last_row, history.last_trim = None, None, -1e9, -1e9


class Verdict(Base):
    def check(self, level, *problems, **state):
        self.fake.__dict__.update(state)
        data = gpsstatus.collect()
        self.assertEqual(data["level"], level, data["problems"])
        for text in problems:
            self.assertIn(text, data["problems"])
        return data

    def test_certificate_expiry(self):
        day, now = 86400, time.time()
        for left, level, text in ((60, "ok", None), (23, "ok", None), (22, "warn", "expires on"),
                                  (-1, "bad", "expired on")):
            dates = (now - (90 - left) * day, now + left * day)
            with mock.patch.object(gpsstatus, "CERT", "c.pem"), \
                    mock.patch.object(gpsstatus, "certificate_dates", return_value=dates):
                data = gpsstatus.collect()
            self.assertEqual(data["level"], level, (left, data["problems"]))
            if text:
                self.assertIn(text, data["problems"][0])

    def test_unreadable_certificate_is_reported(self):
        with mock.patch.object(gpsstatus, "CERT", "missing.pem"), \
                mock.patch.object(gpsstatus, "certificate_dates", side_effect=OSError("no such file")):
            self.check("warn", "certificate: no such file")

    def test_healthy(self):
        data = self.check("ok")
        self.assertEqual(data["problems"], [])
        self.assertEqual(data["addresses"], ["192.168.1.10"])

    def test_cockpit_button_needs_an_enabled_socket(self):
        for state, shown in (("enabled", True), ("disabled", False), ("", False)):
            self.fake.cockpit = state
            self.assertEqual(gpsstatus.collect()["cockpit"], shown, state)

    def test_version_is_published_and_matches_the_readme(self):
        self.assertEqual(gpsstatus.collect()["version"], gpsstatus.VERSION)
        with open(os.path.join(ROOT, "README.md")) as fh:
            self.assertEqual(fh.readline().strip(), "# gpsstatus " + gpsstatus.VERSION)

    def test_buttons_are_offered_only_with_a_password_file(self):
        self.assertFalse(gpsstatus.collect()["controls"])
        open(gpsstatus.PASSWORD_FILE, "w").close()
        self.assertTrue(gpsstatus.collect()["controls"])

    def test_position_is_never_published(self):
        self.assertNotIn("latitude", json.dumps(gpsstatus.collect()))

    def test_queries_only_use_the_query_port(self):
        gpsstatus.collect()
        for cmd in self.fake.commands:
            if "-Q" in cmd:
                self.assertEqual(cmd[1:3], ("-p", gpsstatus.QUERY_PORT))

    def test_missing_query_port(self):
        os.remove(gpsstatus.QUERY_PORT)
        self.check("bad", "gpsfeed is not answering: no query port at " + gpsstatus.QUERY_PORT)
        self.assertFalse([c for c in self.fake.commands if "-Q" in c])

    def test_gpsfeed_stopped_gives_one_reason(self):
        os.remove(gpsstatus.QUERY_PORT)
        data = self.check("bad", active={"gpsfeed": "inactive", "chrony": "active"},
                          gps=("?", "0", "900"), pps=("?", "0", "900"))
        self.assertEqual(data["problems"], ["gpsfeed service is inactive"])
        self.assertTrue(all(s["alert"] for s in data["sources"]))

    def test_gpsfeed_running_but_silent_gives_one_reason(self):
        os.remove(gpsstatus.QUERY_PORT)
        data = self.check("bad", gps=("?", "0", "900"), pps=("?", "0", "900"))
        self.assertEqual(data["problems"], ["gpsfeed is not answering: no query port at " + gpsstatus.QUERY_PORT])

    def test_gpsfeed_just_started_is_amber(self):
        silent = {"gps": ("?", "0", "900"), "pps": ("?", "0", "900")}
        unit = {"name": "gpsfeed", "active": "active", "sub": "running", "restarts": 0, "for_s": 10}
        for change, level, text in (({}, "warn", "waiting for GPS and PPS after gpsfeed started"),
                                    ({"for_s": 61}, "bad", "PPS is not responding"),
                                    ({"restarts": 3}, "bad", "PPS is not responding")):
            with mock.patch.object(gpsstatus, "units", return_value=[dict(unit, **change)]):
                self.check(level, text, **silent)

    def test_stopped_service(self):
        self.check("bad", "chrony service is inactive", active={"gpsfeed": "active", "chrony": "inactive"})

    def test_not_synchronised(self):
        self.check("bad", "chrony is not synchronised", leap="Not synchronised")

    def test_other_reference(self):
        self.check("warn", "chrony is following GPS, not PPS", reference="GPS")

    def test_offset(self):
        self.check("warn", offset=-5e-5)

    def test_no_fix(self):
        self.check("bad", "no GPS fix", valid=False)

    def test_few_satellites(self):
        self.check("warn", "only 3 satellites used", used=3)

    def test_antenna_and_jamming(self):
        self.check("bad", "antenna: open circuit", "jamming: critical", antenna="open circuit", jamming="critical")

    def test_silent_sources(self):
        data = self.check("bad", "GPS is not responding", "PPS is not responding",
                          gps=("?", "0", "12"), pps=("*", "377", "61"))
        self.assertEqual([s["alert"] for s in data["sources"]], [True, True])

    def test_pps_not_selected(self):
        data = self.check("warn", "PPS is not selected", pps=("-", "377", "3"))
        self.assertEqual([s["alert"] for s in data["sources"]], [False, True])

    def test_pps_jitter(self):
        self.assertEqual(gpsstatus.collect()["pps_jitter_s"], 2.5e-7)

    def test_client_summary(self):
        clients = gpsstatus.collect()["clients"]
        self.assertEqual((clients["total"], clients["last_hour"], clients["requests"], clients["dropped"]),
                         (2, 1, 120, 2))
        self.assertEqual(clients["busiest"][0]["address"], "192.168.1.30")

    def test_client_failure_does_not_change_the_verdict(self):
        self.fake.failing = {"sudo"}
        data = self.check("ok")
        self.assertIn("error", data["clients"])


class Access(unittest.TestCase):
    def test_private_ranges_only(self):
        for address in ("10.1.2.3", "172.16.0.1", "172.31.255.255", "192.168.1.5", "127.0.0.1"):
            self.assertTrue(gpsstatus.allowed(address), address)
        for address in ("8.8.8.8", "172.32.0.1", "192.169.0.1", "100.64.0.1", "169.254.1.1"):
            self.assertFalse(gpsstatus.allowed(address), address)


class Password(Base):
    def test_hash(self):
        stored = gpsstatus.hash_password("secret")
        self.assertNotIn("secret", stored)
        self.assertNotEqual(stored, gpsstatus.hash_password("secret"))    # salted
        self.assertTrue(gpsstatus.matches("secret", stored))
        self.assertFalse(gpsstatus.matches("Secret", stored))
        for junk in ("", "secret", "scrypt$zz$00"):
            self.assertFalse(gpsstatus.matches("secret", junk), junk)

    def test_old_plain_file_is_converted_once(self):
        with open(gpsstatus.PASSWORD_FILE, "w") as fh:
            fh.write("secret\n")
        gpsstatus.set_password()
        with open(gpsstatus.PASSWORD_FILE) as fh:
            first = fh.read()
        self.assertTrue(first.startswith("scrypt$"))
        self.assertTrue(gpsstatus.password_ok("secret"))
        gpsstatus.set_password()
        with open(gpsstatus.PASSWORD_FILE) as fh:
            self.assertEqual(fh.read(), first)


    def test_blank_password_means_view_only(self):
        open(gpsstatus.PASSWORD_FILE, "w").close()
        with mock.patch.object(gpsstatus.getpass, "getpass", return_value=""), mock.patch("builtins.print"):
            gpsstatus.set_password()
        self.assertFalse(os.path.exists(gpsstatus.PASSWORD_FILE))


class Web(Base):
    def setUp(self):
        super().setUp()
        with open(gpsstatus.PASSWORD_FILE, "w") as fh:
            fh.write(gpsstatus.hash_password("secret"))
        patcher = mock.patch.object(gpsstatus.time, "sleep")     # no delay after a wrong password
        patcher.start()
        self.addCleanup(patcher.stop)
        server = gpsstatus.Server(("127.0.0.1", 0), gpsstatus.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = "http://127.0.0.1:%d" % server.server_address[1]
        self.open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open

    def post(self, body, content_type="application/json"):
        request = urllib.request.Request(self.url + "/action", json.dumps(body).encode(),
                                         {"Content-Type": content_type})
        try:
            with self.open(request, timeout=5) as reply:
                return reply.status
        except urllib.error.HTTPError as e:
            e.close()
            return e.code

    def actions(self):
        return [c for c in self.fake.commands if c[0] == "sudo"]

    def test_pages(self):
        for path in ("/", "/graphs", "/status.json", "/history.json?span=3600"):
            with self.open(self.url + path, timeout=5) as reply:
                self.assertEqual(reply.status, 200, path)

    def health(self, data, age=0, method="GET"):
        with mock.patch.object(gpsstatus, "latest", data), \
                mock.patch.object(gpsstatus, "latest_at", time.monotonic() - age):
            request = urllib.request.Request(self.url + "/health", method=method)
            try:
                with self.open(request, timeout=5) as reply:
                    return reply.status, reply.read().decode()
            except urllib.error.HTTPError as e:
                with e:
                    return e.code, e.read().decode()

    def test_health(self):
        reading = lambda level, *problems: {"version": "1", "level": level, "problems": list(problems)}
        self.assertEqual(self.health(reading("ok")), (200, "ok\n"))
        self.assertEqual(self.health(reading("warn", "a")), (200, "warn\na\n"))
        self.assertEqual(self.health(reading("bad", "b")), (503, "bad\nb\n"))
        self.assertEqual(self.health(reading("ok"), age=60), (503, "bad\ndata is stale\n"))
        self.assertEqual(self.health({"level": "warn", "problems": ["Collecting"]}), (503, "bad\nCollecting\n"))
        self.assertEqual(self.health(reading("ok"), method="HEAD"), (200, ""))
        self.assertEqual(self.health(reading("bad"), method="HEAD"), (503, ""))

    def test_events_are_published(self):
        history.record_event({"level": "warn", "problems": ["a"]})
        with self.open(self.url + "/status.json", timeout=5) as reply:
            self.assertEqual(json.load(reply)["events"][0]["problems"], ["a"])

    def test_right_password(self):
        self.assertEqual(self.post({"service": "chrony", "action": "restart", "password": "secret"}), 200)
        self.assertEqual(self.actions(), [("sudo", "-n", "/usr/bin/systemctl", "restart", "chrony.service")])

    def test_refused(self):
        good = {"service": "chrony", "action": "stop", "password": "secret"}
        self.assertEqual(self.post(dict(good, password="no")), 403)
        self.assertEqual(self.post(dict(good, service="ssh")), 400)
        self.assertEqual(self.post(dict(good, action="disable")), 400)
        self.assertEqual(self.post(good, "text/plain"), 404)
        self.assertEqual(self.actions(), [])


class History(Base):
    def reading(self, offset, total, leap="Normal", stratum=1, valid=True):
        return {"tracking": {"leap": leap, "stratum": stratum, "offset_s": offset, "freq_ppm": -3.0, "rms_offset_s": 8e-8, "skew_ppm": 0.006},
                "fix": {"fix": {"valid": valid}, "number_of_satellites_used": 10, "time": {"accuracy_ns": 6}},
                "satellites": {"satellites": [{"CNo": 40, "used": True}, {"CNo": 10, "used": False}]},
                "clients": {"requests": total}, "pps_jitter_s": 2.5e-7,
                "hardware": {"noise_per_ms": 98}}

    def test_keeps_the_largest_offset_of_each_minute(self):
        history.record(self.reading(1e-7, 100))        # writes the first row
        history.record(self.reading(-9e-7, 100))       # less than a minute later: no row
        history.last_row = -1e9
        history.record(self.reading(2e-7, 100))
        self.assertEqual([r[1] for r in history.rows], [1e-7, -9e-7])
        self.assertEqual(history.rows[-1][5], 40)      # unused satellites are not averaged

    def test_unsynchronised_offset_is_ignored(self):
        history.record(self.reading(0.0, 100, "Not synchronised"))
        self.assertIsNone(history.rows[0][1])

    def test_survives_a_restart_and_skips_bad_lines(self):
        history.record(self.reading(1e-7, 100))
        with open(history.PATH, "a") as fh:
            fh.write("rubbish\n1,2\n")
        history.rows.clear()
        history.load()
        self.assertEqual(len(history.rows), 1)

    def test_request_rate_and_counter_reset(self):
        now = 1_000_000
        for i, total in enumerate((100, 130, 5)):
            history.rows.append((now - 120 + i * 60, None, None, None, None, None, total, None, None, None, None, None, None))
        out = history.series(HOUR, now)
        self.assertEqual(out["requests_min"], [None, 30, None])

    def test_rms_offset_keeps_nanoseconds(self):
        history.record(self.reading(1e-7, 100))
        out = history.series(HOUR)
        self.assertEqual(out["rms_offset_s"], [8e-8])

    def test_receiver_noise_and_time_accuracy(self):
        history.record(self.reading(1e-7, 100))
        history.last_row = -1e9
        history.record(self.reading(1e-7, 100, valid=False))
        self.assertEqual([(r[-2], r[-1]) for r in history.rows], [(98, 6), (98, None)])

    def test_keeps_the_worst_stratum_of_each_minute(self):
        history.record(self.reading(1e-7, 100))
        history.record(self.reading(1e-7, 100, stratum=3))     # between rows
        history.record(self.reading(1e-7, 100))
        history.last_row = -1e9
        history.record(self.reading(1e-7, 100))
        history.last_row = -1e9
        history.record(self.reading(0.0, 100, "Not synchronised", 0))
        self.assertEqual([r[10] for r in history.rows], [1, 3, 16])
        self.assertEqual(history.series(7 * 86400)["stratum"][-1], 16)

    def test_jitter_and_skew_are_recorded(self):
        history.record(self.reading(1e-7, 100))
        out = history.series(HOUR)
        self.assertEqual((out["pps_jitter_s"], out["skew_ppm"]), ([2.5e-7], [0.006]))

    def test_history_from_an_older_version_is_kept(self):
        with open(history.PATH, "w") as fh:
            fh.write("%d,1e-07,-3,50,10,40,100\n" % (time.time() - 60))       # 1.0.x
            fh.write("%d,1e-07,-3,50,10,40,100,8e-08\n" % time.time())        # with RMS offset
        history.load()
        self.assertEqual([len(r) for r in history.rows], [len(history.FIELDS)] * 2)
        self.assertIsNone(history.series(HOUR)["rms_offset_s"][0])

    def test_long_spans_are_reduced(self):
        now = 1_000_000
        for i in range(2000):
            history.rows.append((now - 2000 * 60 + i * 60, 1e-7, -3, 50, 10, 40, i, 8e-8, 0.006, 2.5e-7, 1, 98, 6))
        self.assertLessEqual(len(history.series(7 * 86400, now)["t"]), history.BUCKETS + 1)


class Events(Base):
    def log(self, level, *problems):
        history.record_event({"level": level, "problems": list(problems)})

    def levels(self):
        return [e["level"] for e in history.recent_events()]

    def test_only_changes_are_logged_newest_first(self):
        self.log("ok")
        self.log("ok")
        self.log("warn", "only 3 satellites used")
        self.log("warn", "only 2 satellites used")        # only the figure differs
        self.log("warn", "PPS is not selected")
        self.log("ok")
        self.assertEqual(self.levels(), ["ok", "warn", "ok"])
        self.assertEqual(history.recent_events()[1]["problems"],
                         ["only 3 satellites used", "PPS is not selected"])

    def test_survives_a_restart_and_skips_bad_lines(self):
        self.log("bad", "no GPS fix")
        with open(history.EVENTS, "a") as fh:
            fh.write("rubbish\n[1]\n{}\n")
        history.events.clear()
        history.load_events()
        self.log("bad", "no GPS fix")                     # unchanged by the restart
        self.assertEqual(self.levels(), ["bad"])

    def test_the_log_is_limited(self):
        for i in range(history.MAX_EVENTS + 5):
            self.log("warn" if i % 2 else "ok")
        self.assertEqual(len(history.events), history.MAX_EVENTS)
        self.assertEqual(len(history.recent_events()), 20)
        with open(history.EVENTS) as fh:
            self.assertEqual(len(fh.readlines()), history.MAX_EVENTS)


class Installer(unittest.TestCase):
    def test_script_parses(self):
        subprocess.run(["sh", "-n", os.path.join(ROOT, "install.sh")], check=True)

    def test_uninstaller_removes_what_is_installed(self):
        path = os.path.join(ROOT, "uninstall.sh")
        subprocess.run(["sh", "-n", path], check=True)
        with open(path) as fh:
            script = fh.read()
        for installed in ("/opt/gpsstatus", "/etc/systemd/system/gpsstatus.service",
                          "gpsstatus.service.d/cpu-affinity.conf",
                          "/etc/sudoers.d/gpsstatus", "/etc/gpsstatus.password", "/var/lib/gpsstatus"):
            self.assertIn(installed, script)

    def test_certificate_scripts_parse(self):
        for name in ("le-cert.sh", "le-cockpit.sh"):
            subprocess.run(["sh", "-n", os.path.join(ROOT, name)], check=True)

    def test_installs_every_program_file(self):
        with open(os.path.join(ROOT, "install.sh")) as fh:
            script = fh.read()
        for name in os.listdir(ROOT):
            if name.endswith((".py", ".html", ".service")):
                self.assertIn(name, script)


def openssl(*args, cwd):
    subprocess.run(("openssl",) + args, cwd=cwd, check=True, capture_output=True)


def make_chain(folder, name):
    """A root, an intermediate and a server certificate: NAME.pem holds the server's then the intermediate's."""
    p = lambda f: os.path.join(folder, f)
    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=root",
            "-addext", "keyUsage=critical,keyCertSign",
            "-keyout", name + "-root.key", "-out", name + "-root.pem", cwd=folder)
    for cert, issuer, ext in (("int", "root", "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign\n"),
                              ("leaf", "int", "subjectAltName=IP:127.0.0.1\nbasicConstraints=CA:FALSE\n")):
        with open(p(name + "-" + cert + ".ext"), "w") as fh:
            fh.write(ext)
        openssl("req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=" + cert, "-keyout", name + "-" + cert + ".key",
                "-out", name + "-" + cert + ".csr", cwd=folder)
        openssl("x509", "-req", "-days", "2", "-in", name + "-" + cert + ".csr", "-CA", name + "-" + issuer + ".pem",
                "-CAkey", name + "-" + issuer + ".key", "-CAcreateserial", "-extfile", name + "-" + cert + ".ext",
                "-out", name + "-" + cert + ".pem", cwd=folder)
    with open(p(name + ".pem"), "w") as out:
        for cert in ("leaf", "int"):
            with open(p(name + "-" + cert + ".pem")) as fh:
                out.write(fh.read())
    return p(name + ".pem"), p(name + "-leaf.key"), p(name + "-root.pem")


@unittest.skipUnless(shutil.which("openssl"), "openssl makes the test certificates")
class Https(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.cert, cls.key, cls.root = make_chain(cls.dir.name, "one")

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def serve(self, certificate):
        server = gpsstatus.Server(("127.0.0.1", 0), gpsstatus.Handler)
        server.certificate = certificate
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def get(self, url, root=None):
        context = ssl.create_default_context(cafile=root) if root else None
        with urllib.request.urlopen(url, context=context, timeout=5) as reply:
            return reply.status

    def test_chain_is_sent_so_the_root_is_all_a_client_needs(self):
        port = self.serve(gpsstatus.Certificate(self.cert, self.key))
        self.assertEqual(self.get("https://127.0.0.1:%d/" % port, self.root), 200)
        with self.assertRaises(OSError):
            self.get("http://127.0.0.1:%d/" % port)

    def test_key_in_the_certificate_file(self):
        both = os.path.join(self.dir.name, "both.pem")
        with open(both, "w") as out:
            for path in (self.cert, self.key):
                with open(path) as fh:
                    out.write(fh.read())
        port = self.serve(gpsstatus.Certificate(both))
        self.assertEqual(self.get("https://127.0.0.1:%d/" % port, self.root), 200)

    def redirected(self, https_port, host, path="/graphs?span=3600"):
        server = gpsstatus.redirect_server(("127.0.0.1", 0), https_port)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        self.addCleanup(connection.close)
        connection.request("GET", path, headers={"Host": host})
        reply = connection.getresponse()
        self.assertEqual(reply.status, 307)
        return reply.getheader("Location")

    def test_http_is_redirected_by_the_name_used(self):
        self.assertEqual(self.redirected(443, "ntp2.example.org"), "https://ntp2.example.org/graphs?span=3600")
        self.assertEqual(self.redirected(8080, "192.168.1.10:80", "/"), "https://192.168.1.10:8080/")
        self.assertEqual(self.redirected(443, "evil.example/@x", "/"), "https://127.0.0.1/")

    def test_a_port_in_use_only_loses_the_redirect(self):
        port = self.serve(None)
        with mock.patch("builtins.print"):
            self.assertIsNone(gpsstatus.redirect_server(("127.0.0.1", port), 443))

    def test_dates_are_read_from_the_certificate(self):
        start, end = gpsstatus.certificate_dates(self.cert)
        self.assertAlmostEqual(end - start, 2 * 86400, delta=5)

    def test_without_a_certificate_it_is_http(self):
        port = self.serve(None)
        self.assertEqual(self.get("http://127.0.0.1:%d/" % port), 200)

    def test_a_renewed_certificate_is_picked_up_and_a_broken_one_is_not(self):
        cert, key = os.path.join(self.dir.name, "live.pem"), os.path.join(self.dir.name, "live.key")
        shutil.copy(self.cert, cert)
        shutil.copy(self.key, key)
        port = self.serve(gpsstatus.Certificate(cert, key))
        url = "https://127.0.0.1:%d/" % port
        with open(cert, "w") as fh:
            fh.write("half written")
        with mock.patch("builtins.print"):
            self.assertEqual(self.get(url, self.root), 200)
        new_cert, new_key, new_root = make_chain(self.dir.name, "two")
        shutil.copy(new_cert, cert)
        shutil.copy(new_key, key)
        with mock.patch("builtins.print"):
            self.assertEqual(self.get(url, new_root), 200)

    def test_encrypted_or_missing_key_is_refused(self):
        locked = os.path.join(self.dir.name, "locked.key")
        openssl("pkey", "-in", self.key, "-aes256", "-passout", "pass:secret", "-out", locked, cwd=self.dir.name)
        with self.assertRaisesRegex(ValueError, "passphrase"):
            gpsstatus.Certificate(self.cert, locked)
        with self.assertRaises(OSError):
            gpsstatus.Certificate(self.cert, locked + ".missing")


if __name__ == "__main__":
    unittest.main()
