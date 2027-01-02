"""One reading a minute, kept for seven days, for the graphs page, and a log of changes of verdict."""
import collections
import json
import os
import re
import threading
import time

FIELDS = ("time", "offset_s", "freq_ppm", "cpu_c", "sats", "signal_dbhz", "requests_total", "rms_offset_s",
          "skew_ppm", "pps_jitter_s", "stratum", "noise", "time_accuracy_ns")
KEEP = 7 * 86400
EVERY = 60
BUCKETS = 300          # most points sent to the browser for one graph
PATH = os.path.join(os.environ.get("STATE_DIRECTORY", "/var/lib/gpsstatus"), "history.csv")
EVENTS = os.path.join(os.path.dirname(PATH), "events.jsonl")
MAX_EVENTS = 500
TEMP = "/sys/class/thermal/thermal_zone0/temp"

rows = collections.deque()
lock = threading.Lock()
events = collections.deque(maxlen=MAX_EVENTS)
peak = None            # largest offset seen since the last row, so spikes are not lost
worst = None           # highest stratum seen since the last row, for the same reason
UNSYNCHRONISED = 16    # NTP's stratum for "no time source"
last_row = last_trim = 0.0


def line(row):
    return ",".join("" if v is None else "%.10g" % v for v in row) + "\n"


def load():
    try:
        with open(PATH) as fh:
            for text in fh:
                try:
                    row = tuple(float(v) if v else None for v in text.rstrip("\n").split(","))
                except ValueError:
                    continue
                if 7 <= len(row) < len(FIELDS):      # written by an older version: fewer columns
                    row += (None,) * (len(FIELDS) - len(row))
                if len(row) == len(FIELDS) and row[0] is not None and row[0] > time.time() - KEEP:
                    rows.append(row)
    except OSError:
        pass


def load_events():
    try:
        with open(EVENTS) as fh:
            for text in fh:
                try:
                    e = json.loads(text)
                    events.append({"time": float(e["time"]), "level": str(e["level"]),
                                   "problems": [str(p) for p in e["problems"]]})
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        pass


def shape(problem):
    """A problem without its figures, so "only 3 satellites" and "only 2" are the same one."""
    return re.sub(r"[0-9]+", "#", problem)


def record_event(data):
    """Called after every collection. There is one entry for each change of colour, dated when it
    changed, which gathers every reason seen while the colour lasted."""
    with lock:
        if events and events[-1]["level"] == data["level"]:
            seen = {shape(p) for p in events[-1]["problems"]}
            new = [p for p in data["problems"] if shape(p) not in seen]
            if not new:
                return
            events[-1]["problems"] += new
        else:
            events.append({"time": round(time.time()), "level": data["level"], "problems": list(data["problems"])})
        # changes are rare, so the whole file is rewritten; it is never left half written
        with open(EVENTS + ".tmp", "w") as fh:
            fh.writelines(json.dumps(e) + "\n" for e in events)
        os.replace(EVENTS + ".tmp", EVENTS)


def recent_events(count=20):
    """The latest changes of verdict, newest first."""
    with lock:
        return list(events)[-count:][::-1]


def cpu_temperature():
    try:
        with open(TEMP) as fh:
            return int(fh.read()) / 1000
    except (OSError, ValueError):
        return None


def record(data):
    """Called after every collection; writes a row once a minute."""
    global peak, worst, last_row, last_trim
    tracking = data.get("tracking")
    if tracking:
        unsync = tracking["leap"] == "Not synchronised"
        stratum = UNSYNCHRONISED if unsync else tracking["stratum"]
        worst = stratum if worst is None else max(worst, stratum)
    # an unsynchronised chrony reports an offset of zero, which is not a measurement
    if tracking and tracking["leap"] != "Not synchronised":
        if peak is None or abs(tracking["offset_s"]) > abs(peak):
            peak = tracking["offset_s"]
    if time.monotonic() - last_row < EVERY:
        return
    last_row = time.monotonic()
    fix = data.get("fix")
    sats = data.get("satellites")
    used = [s["CNo"] for s in sats["satellites"] if s["used"]] if sats else []
    row = (round(time.time()),
           peak,
           tracking["freq_ppm"] if tracking else None,
           cpu_temperature(),
           fix["number_of_satellites_used"] if fix else None,
           round(sum(used) / len(used), 1) if used else None,
           data.get("clients", {}).get("requests"),
           # chrony's own long-term average; meaningless while it is unsynchronised
           tracking["rms_offset_s"] if tracking and tracking["leap"] != "Not synchronised" else None,
           tracking.get("skew_ppm") if tracking and tracking["leap"] != "Not synchronised" else None,
           data.get("pps_jitter_s"),
           worst,
           (data.get("hardware") or {}).get("noise_per_ms"),
           # without a fix the receiver reports an enormous figure that would flatten the graph
           fix["time"]["accuracy_ns"] if fix and fix.get("fix", {}).get("valid") else None)
    peak = worst = None
    with lock:
        rows.append(row)
        while rows and rows[0][0] < row[0] - KEEP:
            rows.popleft()
        if time.monotonic() - last_trim > 3600:      # rewrite hourly to drop old rows
            last_trim = time.monotonic()
            with open(PATH + ".tmp", "w") as fh:
                fh.writelines(line(r) for r in rows)
            os.replace(PATH + ".tmp", PATH)
        else:
            with open(PATH, "a") as fh:
                fh.write(line(row))


def series(span, now=None):
    """The last `span` seconds, reduced to at most BUCKETS points."""
    now = now or time.time()
    size = max(EVERY, span / BUCKETS)
    with lock:
        recent = [r for r in rows if r[0] > now - span - EVERY]
    buckets = {}
    previous = None
    for r in recent:
        rate = None
        total = r[6]
        # requests per minute from the counter; it restarts from zero with chrony
        if previous and total is not None and previous[6] is not None and total >= previous[6]:
            gap = r[0] - previous[0]
            if 0 < gap <= 5 * EVERY:
                rate = (total - previous[6]) * 60 / gap
        previous = r
        if r[0] > now - span:
            buckets.setdefault(int(r[0] // size), []).append((r[0], r[1], r[2], r[3], r[4], r[5], rate, r[7], r[8], r[9], r[10], r[11], r[12]))
    names = ("offset_s", "freq_ppm", "cpu_c", "sats", "signal_dbhz", "requests_min", "rms_offset_s",
             "skew_ppm", "pps_jitter_s", "stratum",
             "noise", "time_accuracy_ns")
    out = {"now": round(now), "span": span, "step": size, "t": []}
    out.update((n, []) for n in names)
    for key in sorted(buckets):
        group = buckets[key]
        out["t"].append(round(sum(g[0] for g in group) / len(group)))
        for i, name in enumerate(names, 1):
            values = [g[i] for g in group if g[i] is not None]
            if not values:
                out[name].append(None)
            elif name == "offset_s":
                out[name].append(max(values, key=abs))
            elif name in ("stratum", "time_accuracy_ns"):   # the worst, so a short lapse still shows
                out[name].append(max(values))
            elif name in ("rms_offset_s", "skew_ppm", "pps_jitter_s"):    # tiny: rounding would lose them
                out[name].append(sum(values) / len(values))
            else:
                out[name].append(round(sum(values) / len(values), 4))
    return out
