"""Everything about one charger, for its own page and feed.

Built for every charger at once (for the static export) or for a chosen few (for
the local server). All of it comes from the status runs: an hour-by-hour strip
for the last 7 days, reliability over three periods, busy times by hour of day,
and the charger's own state changes.
"""

from collections import Counter, defaultdict
from datetime import datetime, timezone

from .chargers_ids import charger_id
from .councils import Councils
from .sources import bucket
from .stats import charger_state, feed_outages
from .store import read_meta

HOUR = 3_600_000
DAY = 24 * HOUR
WINDOWS = {"24h": DAY, "7d": 7 * DAY, "30d": 30 * DAY}

try:
    from zoneinfo import ZoneInfo
    LONDON = ZoneInfo("Europe/London")
except Exception:  # no time zone data on this system: busy times fall back to UTC
    LONDON = timezone.utc

_councils = None


def _share(part, whole):
    return round(part / whole, 4) if whole else None


def _offset_hours(t_ms, cache):
    day = t_ms // DAY
    if day not in cache:
        dt = datetime.fromtimestamp(t_ms / 1000, LONDON)
        cache[day] = int(dt.utcoffset().total_seconds() // 3600) if dt.utcoffset() else 0
    return cache[day]


def _split_hours(start, end):
    """(hour_start, ms) pieces of the interval [start, end)."""
    t = start
    while t < end:
        h = t - t % HOUR
        nxt = min(end, h + HOUR)
        yield h, nxt - t
        t = nxt


def build(conn, cfg, only=None):
    """{charger id: details}. only: optional set of (feed, ref) to limit the work."""
    global _councils
    if _councils is None:
        _councils = Councils()
    now = read_meta(conn, "data_clock_ms")
    if not now:
        return {}
    first = read_meta(conn, "first_data_ms", now)
    published = read_meta(conn, "published") or {}
    pub = published.get("chargers", {})
    owners = dict(conn.execute("SELECT ref, owner FROM owners"))
    feeds = {f["id"]: f for f in cfg["feeds"]}
    silent_cut = now - cfg["silent_days"] * DAY
    outage_now, _ = feed_outages(conn, cfg, limit=1)

    sockets = conn.execute(
        """SELECT uid, feed, ref, site, address, city, postcode, lat, lon, kw, plugs, updated_ms,
                  status, status_since_ms, first_ms
           FROM sockets WHERE present = 1""").fetchall()
    chargers = {}
    by_uid = {}
    for uid, feed, ref, site, address, city, postcode, lat, lon, kw, plugs, updated, status, since, first_ms in sockets:
        if only is not None and (feed, ref) not in only:
            continue
        if bucket(status) is None:
            continue
        cid = charger_id(feed, ref)
        ch = chargers.get(cid)
        if ch is None:
            place = ", ".join(x for x in (address, city, postcode) if x and x != site)
            ch = chargers[cid] = {
                "id": cid, "feed": feed, "feed_name": feeds.get(feed, {}).get("name", feed), "ref": ref,
                "site": site, "place": place, "postcode": postcode, "area": _councils.lookup(lat, lon),
                "lat": lat, "lon": lon, "owner": owners.get(ref), "kw": None, "plugs": Counter(),
                "sockets": [], "uids": [], "first": first_ms, "heard": 0,
                "pub": pub.get(ref), "pub_label": published.get("label") if ref in pub else None,
                "report": {k: feeds.get(feed, {}).get(k) for k in ("report_url", "report_phone")},
            }
        ch["kw"] = max(ch["kw"] or 0, kw or 0) or None
        for p in (plugs or "").split(","):
            if p.strip():
                ch["plugs"][p.strip()] += 1
        heard = updated or since or now
        retired = bucket(status) == "dark" and min(heard, since or now) < silent_cut
        ch["sockets"].append({"uid": uid.split(":", 1)[-1], "status": status, "since": since,
                              "plugs": plugs, "kw": kw, "retired": retired})
        ch["uids"].append(uid)
        ch["heard"] = max(ch["heard"], heard)
        ch["first"] = min(ch["first"], first_ms)
        by_uid[uid] = cid

    # Every run in the last 30 days, for the chargers wanted.
    w30 = max(now - WINDOWS["30d"], first)
    w7 = max(now - WINDOWS["7d"], first)
    runs = defaultdict(list)
    for uid, status, start, end in conn.execute(
            "SELECT uid, status, start_ms, end_ms FROM runs WHERE end_ms > ? AND start_ms < ?", (w30, now)):
        if uid in by_uid and bucket(status):
            runs[by_uid[uid]].append((uid, status, max(start, w30), min(end, now)))

    strip_start = w7 - w7 % HOUR
    n_hours = int((now - strip_start) // HOUR) + 1
    offsets = {}
    out = {}
    for cid, ch in chargers.items():
        live = [s for s in ch["sockets"] if not s["retired"]]
        state = charger_state([bucket(s["status"]) for s in live])
        down_since = None
        if state in ("broken", "dark"):
            down_since = max(s["since"] or ch["first"] for s in live)
        retired_uids = {f"{ch['feed']}:{s['uid']}" for s in ch["sockets"] if s["retired"]}

        totals = {k: Counter() for k in WINDOWS}
        w = [0] * n_hours
        b = [0] * n_hours
        d = [0] * n_hours
        busy_working = [0] * 24
        busy_charging = [0] * 24
        starts = []
        for uid, status, start, end in runs.get(cid, []):
            if uid in retired_uids or end <= start:
                starts.append((start, uid, bucket(status)))
                continue
            kind = bucket(status)
            starts.append((start, uid, kind))
            for key, span in WINDOWS.items():
                lo = max(start, now - span, first)
                if end > lo:
                    totals[key][kind] += end - lo
                    if status == "CHARGING":
                        totals[key]["charging"] += end - lo
            if end > strip_start:
                for h, ms in _split_hours(max(start, strip_start), end):
                    i = int((h - strip_start) // HOUR)
                    (w if kind == "working" else b if kind == "broken" else d)[i] += ms
            if kind == "working":
                # Busy times: how much of the working time each local hour was spent charging.
                t = start
                while t < end:
                    if end - t >= DAY and t % HOUR == 0:
                        days = (end - t) // DAY
                        for hh in range(24):
                            busy_working[hh] += days * HOUR
                            if status == "CHARGING":
                                busy_charging[hh] += days * HOUR
                        t += days * DAY
                        continue
                    h = t - t % HOUR
                    nxt = min(end, h + HOUR)
                    local = int((h // HOUR + _offset_hours(h, offsets)) % 24)
                    busy_working[local] += nxt - t
                    if status == "CHARGING":
                        busy_charging[local] += nxt - t
                    t = nxt

        rel = {}
        for key, t in totals.items():
            obs = t["working"] + t["broken"] + t["dark"]
            rel[key] = _share(t["working"], obs)
        t7 = totals["7d"]
        obs7 = t7["working"] + t7["broken"] + t7["dark"]

        def pct(part, tot):
            return round(100 * part / tot) if tot else None

        hours = {"start": strip_start, "step": HOUR, "w": [], "b": [], "d": []}
        for i in range(n_hours):
            tot = w[i] + b[i] + d[i]
            hours["w"].append(pct(w[i], tot))
            hours["b"].append(pct(b[i], tot))
            hours["d"].append(pct(d[i], tot))

        tracked_days = (now - max(first, ch["first"])) / DAY
        busy = None
        if sum(busy_working) >= 3 * DAY:  # at least three days' worth of working time
            busy = {"by_hour": [_share(busy_charging[h], busy_working[h]) for h in range(24)],
                    "tracked_days": round(tracked_days, 1)}

        # The charger's own state changes, from the moments its sockets changed.
        events = []
        current = {}
        last_state = None
        starts.sort()
        i = 0
        while i < len(starts):
            t = starts[i][0]
            while i < len(starts) and starts[i][0] == t:
                _, uid, kind = starts[i]
                if uid not in retired_uids:
                    current[uid] = kind
                i += 1
            s = charger_state(list(current.values()))
            if s != last_state:
                if last_state is not None:
                    events.append({"t": t, "state": s})
                last_state = s
        events.reverse()

        out[cid] = {
            "id": cid, "feed": ch["feed"], "feed_name": ch["feed_name"], "ref": ch["ref"],
            "site": ch["site"], "place": ch["place"], "postcode": ch["postcode"], "area": ch["area"],
            "lat": ch["lat"], "lon": ch["lon"], "owner": ch["owner"], "kw": ch["kw"],
            "plugs": dict(ch["plugs"]),
            "state": state, "down_since": down_since,
            "down_known": bool(down_since and down_since > ch["first"]),
            "heard": ch["heard"],
            "sockets": [{k: s[k] for k in ("uid", "status", "since", "plugs", "kw")} for s in ch["sockets"]],
            "rel": rel,
            "in_use": _share(t7["charging"], obs7),
            "hours": hours,
            "busy": busy,
            "events": events[:60],
            "pub": ch["pub"], "pub_label": ch["pub_label"],
            "report": ch["report"],
            "now_ms": now, "first_data_ms": first,
            "feed_outage": outage_now if outage_now and outage_now["feed"] == ch["feed"] else None,
            "schedule_minutes": read_meta(conn, "schedule_minutes"),
            "silent_days": cfg["silent_days"],
        }
    return out
