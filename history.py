"""One reading a minute, kept for seven days, for the graphs page."""
import collections
import os
import threading
import time

FIELDS = ("time", "offset_s", "freq_ppm", "cpu_c", "sats", "signal_dbhz", "requests_total", "rms_offset_s")
KEEP = 7 * 86400
EVERY = 60
BUCKETS = 300          # most points sent to the browser for one graph
PATH = os.path.join(os.environ.get("STATE_DIRECTORY", "/var/lib/gpsstatus"), "history.csv")
TEMP = "/sys/class/thermal/thermal_zone0/temp"

rows = collections.deque()
lock = threading.Lock()
peak = None            # largest offset seen since the last row, so spikes are not lost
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
                if len(row) == len(FIELDS) - 1:      # written before the RMS offset was kept
                    row += (None,)
                if len(row) == len(FIELDS) and row[0] is not None and row[0] > time.time() - KEEP:
                    rows.append(row)
    except OSError:
        pass


def cpu_temperature():
    try:
        with open(TEMP) as fh:
            return int(fh.read()) / 1000
    except (OSError, ValueError):
        return None


def record(data):
    """Called after every collection; writes a row once a minute."""
    global peak, last_row, last_trim
    tracking = data.get("tracking")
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
           tracking["rms_offset_s"] if tracking and tracking["leap"] != "Not synchronised" else None)
    peak = None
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
            buckets.setdefault(int(r[0] // size), []).append((r[0], r[1], r[2], r[3], r[4], r[5], rate, r[7]))
    names = ("offset_s", "freq_ppm", "cpu_c", "sats", "signal_dbhz", "requests_min", "rms_offset_s")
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
            elif name == "rms_offset_s":      # nanoseconds: rounding would lose them
                out[name].append(sum(values) / len(values))
            else:
                out[name].append(round(sum(values) / len(values), 4))
    return out
