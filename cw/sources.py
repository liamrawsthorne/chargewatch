"""Where charger data comes from.

Charge point operators publish their chargers as OCPI 2.2.1 "locations": a list of
sites, each with EVSEs (one per socket or cable you can plug into), each with a
live status. The UK Public Charge Point Regulations 2023 make operators publish
this for free.

Every source yields events of the form (kind, feed_id, payload, fetched_ms):
  ("evses", feed, [socket rows], t)     every socket in the feed, with its status now
  ("owners", None, {ref: owner}, t)     who owns each charger, when known
  ("published", None, {...}, t)          ChargePlace Scotland's own monthly reliability figures
  ("error", feed, "message", t)         something went wrong; the source keeps going
"""

import gzip
import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from .geo import in_scotland

PLUGS = {
    "IEC_62196_T2": "Type 2",
    "IEC_62196_T2_COMBO": "CCS",
    "CHADEMO": "CHAdeMO",
    "IEC_62196_T1": "Type 1",
    "IEC_62196_T1_COMBO": "CCS1",
    "DOMESTIC_G": "3-pin",
    "TESLA_S": "Tesla",
}

WORKING = {"AVAILABLE", "CHARGING", "RESERVED", "BLOCKED"}
BROKEN = {"INOPERATIVE", "OUTOFORDER"}
DARK = {"UNKNOWN"}
# PLANNED and REMOVED sockets aren't in service, so they are left out of every figure.


def now_ms():
    return int(time.time() * 1000)


def parse_time_ms(value):
    """OCPI timestamps are UTC. Some feeds leave off the Z, so assume UTC if no zone is given."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def bucket(status):
    if status in WORKING:
        return "working"
    if status in BROKEN:
        return "broken"
    if status in DARK:
        return "dark"
    return None


def _power_kw(connectors):
    best = 0.0
    for c in connectors:
        watts = c.get("max_electric_power")
        if not watts:
            rate = c.get("max_charge_rate")  # some feeds give kW here instead
            if rate:
                watts = float(rate) * 1000
        if not watts and c.get("max_voltage") and c.get("max_amperage"):
            phases = 3 if c.get("power_type") == "AC_3_PHASE" else 1
            watts = float(c["max_voltage"]) * float(c["max_amperage"]) * (1.732 if phases == 3 else 1)
        if watts:
            best = max(best, float(watts) / 1000)
    return round(best, 1) if best else None


def parse_ocpi(payload, feed_id, area="scotland"):
    """Turn an OCPI locations response into one row per socket (EVSE)."""
    data = payload.get("data") if isinstance(payload, dict) else payload
    out = []
    for loc in data or []:
        if loc.get("publish") is False:
            continue
        c = loc.get("coordinates") or {}
        try:
            lat, lon = float(c["latitude"]), float(c["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        if area == "scotland" and not in_scotland(lat, lon):
            continue
        site = (loc.get("name") or loc.get("address") or "Unnamed site").strip()
        for e in loc.get("evses") or []:
            uid = e.get("uid") or e.get("evse_id")
            if not uid:
                continue
            conns = e.get("connectors") or []
            plugs = sorted({PLUGS.get(x.get("standard"), x.get("standard") or "") for x in conns} - {""})
            status = (e.get("status") or "UNKNOWN").upper().replace("_", "")
            out.append({
                "uid": f"{feed_id}:{uid}",
                "feed": feed_id,
                "ref": str(e.get("physical_reference") or e.get("evse_id") or uid),
                "loc": f"{feed_id}:{loc.get('id')}",
                "site": site,
                "address": (loc.get("address") or "").strip() or None,
                "city": (loc.get("city") or "").strip() or None,
                "postcode": (loc.get("postal_code") or "").strip() or None,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "kw": _power_kw(conns),
                "plugs": ", ".join(plugs) or None,
                "status": status,
                "updated_ms": parse_time_ms(e.get("last_updated") or loc.get("last_updated")),
            })
    return out


REFERENCE_KEYS = ("ref", "loc", "site", "address", "city", "postcode", "lat", "lon", "kw", "plugs", "updated_ms")


def reference(row):
    return tuple(row.get(k) for k in REFERENCE_KEYS)


class FeedSource:
    """Polls each configured OCPI feed in turn."""

    name = "live feeds"

    def __init__(self, cfg, recorder=None, owners_loader=None, published_loader=None, once=False):
        self.cfg = cfg
        self.feeds = cfg["feeds"]
        self.poll_s = max(60, int(cfg["poll_minutes"] * 60))
        self.recorder = recorder
        # Slow-changing extras, fetched once a day.
        self.extras = [(k, f) for k, f in (("owners", owners_loader), ("published", published_loader)) if f]
        # once=True polls every feed a single time and stops: for scheduled runs.
        self.once = once

    def get(self, feed):
        headers = {
            "User-Agent": self.cfg["app_name"],
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        }
        headers.update(feed.get("headers") or {})
        last = None
        for attempt in range(3):
            try:
                req = urllib.request.Request(feed["url"], headers=headers)
                with urllib.request.urlopen(req, timeout=120) as resp:
                    body = resp.read()
                    if resp.headers.get("Content-Encoding") == "gzip":
                        body = gzip.decompress(body)
                return json.loads(body)
            except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
                last = e
                time.sleep(2 + attempt * 5)
        raise RuntimeError(f"{feed['name']}: {last}")

    def events(self, stop):
        due = {kind: 0 for kind, _ in self.extras}
        what = {"owners": "charger owners", "published": "ChargePlace Scotland's published figures"}
        while not stop.is_set():
            started = time.time()
            for kind, loader in self.extras:
                if started < due[kind]:
                    continue
                try:
                    data = loader()
                    if data:
                        t = now_ms()
                        if self.recorder:
                            self.recorder.extra(kind, data, t)
                        yield kind, None, data, t
                    due[kind] = started + 24 * 3600
                except Exception as e:  # extras are nice-to-haves; the feeds matter most
                    yield "error", None, f"Couldn't load {what[kind]}: {e}", now_ms()
                    due[kind] = started + 3600
            for feed in self.feeds:
                if stop.is_set():
                    return
                try:
                    payload = self.get(feed)
                    t = now_ms()
                    rows = parse_ocpi(payload, feed["id"], self.cfg.get("area"))
                    if self.recorder:
                        self.recorder.evses(feed["id"], rows, t)
                    yield "evses", feed["id"], rows, t
                except RuntimeError as e:
                    yield "error", feed["id"], str(e), now_ms()
            if self.once:
                return
            stop.wait(max(5, self.poll_s - (time.time() - started)))


class Recorder:
    """Saves what the feeds returned so a session can be replayed.

    The first poll of each feed is written in full. After that only what changed is
    written, plus a full copy every few hours, so a day of polling stays small.
    """

    FULL_EVERY_MS = 6 * 3600 * 1000

    def __init__(self, path):
        opener = gzip.open if path.endswith(".gz") else open
        self.fh = opener(path, "at", encoding="utf-8")
        self.last = {}       # feed -> {uid: row}
        self.last_full = {}  # feed -> t

    def _write(self, rec):
        self.fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
        self.fh.flush()

    def extra(self, kind, data, t):
        self._write({"kind": kind, "t": t, "data": data})

    def owners(self, owners, t):
        self.extra("owners", owners, t)

    def evses(self, feed, rows, t):
        now = {r["uid"]: r for r in rows}
        before = self.last.get(feed)
        if before is None or t - self.last_full.get(feed, 0) >= self.FULL_EVERY_MS:
            self._write({"kind": "full", "feed": feed, "t": t, "rows": rows})
            self.last_full[feed] = t
        else:
            status = {u: r["status"] for u, r in now.items() if u in before and before[u]["status"] != r["status"]}
            ref = [r for u, r in now.items() if u not in before or reference(before[u]) != reference(r)]
            gone = [u for u in before if u not in now]
            self._write({"kind": "diff", "feed": feed, "t": t, "status": status, "ref": ref, "gone": gone})
        self.last[feed] = now


class ReplaySource:
    """Plays back a file made by Recorder. speed=0 means as fast as possible."""

    name = "a recording"

    def __init__(self, path, speed=0.0):
        self.path = path
        self.speed = speed

    def events(self, stop):
        state = {}
        previous = None
        opener = gzip.open if self.path.endswith(".gz") else open
        with opener(self.path, "rt", encoding="utf-8") as fh:
            for line in fh:
                if stop.is_set():
                    return
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                t = rec["t"]
                if self.speed and previous is not None:
                    stop.wait(min(5.0, max(0.0, (t - previous) / 1000 / self.speed)))
                previous = t
                if rec["kind"] in ("owners", "published"):
                    yield rec["kind"], None, rec["data"], t
                    continue
                feed = rec["feed"]
                if rec["kind"] == "full":
                    state[feed] = {r["uid"]: r for r in rec["rows"]}
                else:
                    rows = state.setdefault(feed, {})
                    for u in rec.get("gone", []):
                        rows.pop(u, None)
                    for r in rec.get("ref", []):
                        rows[r["uid"]] = r
                    for u, s in rec.get("status", {}).items():
                        if u in rows:
                            rows[u] = dict(rows[u], status=s)
                yield "evses", feed, list(state[feed].values()), t
