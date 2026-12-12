"""The numbers behind the map page, worked out from the status history."""

import json
import os
from collections import Counter, defaultdict
from datetime import datetime, timezone

from .chargers_ids import charger_id
from .councils import Councils
from .sources import bucket
from .store import read_meta

_councils = None


def councils():
    global _councils
    if _councils is None:
        _councils = Councils()
    return _councils

HOUR = 3_600_000
DAY = 24 * HOUR
WINDOWS = {"24h": DAY, "7d": 7 * DAY, "30d": 30 * DAY}


class NoData(Exception):
    pass


HISTORY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "official-history.json")
_history = None


def official_history(published):
    """ChargePlace Scotland's monthly figures, from the bundled file plus the latest month fetched."""
    global _history
    if _history is None:
        try:
            with open(HISTORY_PATH, encoding="utf-8") as fh:
                _history = json.load(fh)["months"]
        except (OSError, ValueError, KeyError):
            _history = []
    months = {m["month"]: m for m in _history}
    if published and published.get("month_start_ms") and published.get("areas"):
        key = datetime.fromtimestamp(published["month_start_ms"] / 1000, timezone.utc).strftime("%Y-%m")
        if key not in months:
            areas = published["areas"]
            weighted = [(a["uptime"], a["chargers"]) for a in areas.values() if a.get("chargers")]
            n = sum(c for _, c in weighted)
            months[key] = {"month": key, "uptime": round(sum(u * c for u, c in weighted) / n, 2) if n else None,
                           "chargers": n or None, "repeats_previous": None, "areas": areas}
    out = []
    for key in sorted(months):
        m = months[key]
        out.append({
            "m": key,
            "up": m.get("uptime"),
            "n": m.get("chargers"),
            "copied": bool(m.get("repeats_previous") and m["repeats_previous"] >= 0.6),
            "areas": {k: [v.get("uptime"), v.get("chargers")] for k, v in m["areas"].items()},
        })
    return out


def _share(part, whole):
    return round(part / whole, 4) if whole else None


def charger_state(live_buckets):
    """State of one charger from the buckets of its sockets that are still reporting."""
    if not live_buckets:
        return "silent"
    n = len(live_buckets)
    working = live_buckets.count("working")
    if working == n:
        return "working"
    if working:
        return "partial"
    if "broken" in live_buckets:
        return "broken"
    return "dark"


def site_state(states):
    live = [s for s in states if s != "silent"]
    if not live:
        return "silent"
    if all(s == "working" for s in live):
        return "working"
    if any(s in ("working", "partial") for s in live):
        return "mixed"
    if "broken" in live:
        return "down"
    return "dark"


def timeline(conn, w0, now, excluded):
    span = now - w0
    step = HOUR // 6 if span <= 6 * HOUR else HOUR if span <= 31 * DAY else 6 * HOUR
    first = w0 - (w0 % step) + step if w0 % step else w0
    samples = list(range(first, now + 1, step))
    if not samples or samples[-1] != now:
        samples.append(now)
    events = []
    for uid, status, start, end in conn.execute(
            "SELECT uid, status, start_ms, end_ms FROM runs WHERE end_ms >= ? AND start_ms <= ?", (w0, now)):
        b = bucket(status)
        if b is None or uid in excluded:
            continue
        events.append((start, 1, b))
        events.append((end + 1, -1, b))
    events.sort()
    counts = Counter()
    out = []
    i = 0
    for ts in samples:
        while i < len(events) and events[i][0] <= ts:
            counts[events[i][2]] += events[i][1]
            i += 1
        total = counts["working"] + counts["broken"] + counts["dark"]
        if total:
            out.append({
                "t": ts,
                "working": _share(counts["working"], total),
                "broken": _share(counts["broken"], total),
                "dark": _share(counts["dark"], total),
                "sockets": total,
            })
    return out, step


OUTAGE_COLS = ("feed", "start_ms", "start_exact", "frozen", "wiped_ms", "detected_ms",
               "last_checked_ms", "end_ms", "reporting_before", "reporting_low")


def feed_outages(conn, cfg, limit=20):
    """The feed's own outages, latest first, and the one still going if there is one."""
    names = {f["id"]: f["name"] for f in cfg["feeds"]}
    rows = [dict(zip(OUTAGE_COLS, r)) for r in conn.execute(
        f"SELECT {', '.join(OUTAGE_COLS)} FROM outages ORDER BY start_ms DESC LIMIT ?", (limit,))]
    for o in rows:
        o["name"] = names.get(o["feed"], o["feed"])
        o["start_exact"] = bool(o["start_exact"])
        o["frozen"] = bool(o["frozen"])
    current = next((o for o in rows if o["end_ms"] is None), None)
    return current, rows


def build_state(conn, cfg, window="7d"):
    if window not in WINDOWS:
        window = "7d"
    now = read_meta(conn, "data_clock_ms")
    if not now:
        raise NoData("No charger data yet.")
    first = read_meta(conn, "first_data_ms", now)
    w0 = max(now - WINDOWS[window], first)
    silent_cut = now - cfg["silent_days"] * DAY

    owners = dict(conn.execute("SELECT ref, owner FROM owners"))
    outage_now, outage_list = feed_outages(conn, cfg)
    published = read_meta(conn, "published") or {}
    pub_chargers = published.get("chargers", {})
    pub_areas = published.get("areas", {})
    sockets = conn.execute(
        """SELECT uid, feed, ref, loc, site, address, city, postcode, lat, lon, kw, plugs,
                  updated_ms, status, status_since_ms, first_ms
           FROM sockets WHERE present = 1""").fetchall()

    dur = defaultdict(Counter)
    for uid, status, ms in conn.execute(
            """SELECT uid, status, SUM(MIN(end_ms, ?) - MAX(start_ms, ?))
               FROM runs WHERE end_ms > ? AND start_ms < ? GROUP BY uid, status""", (now, w0, w0, now)):
        b = bucket(status)
        if b and ms and ms > 0:
            dur[uid][b] += ms
            if status == "CHARGING":
                dur[uid]["charging"] += ms

    retired = set()
    chargers = {}
    sites = {}
    for (uid, feed, ref, loc, site, address, city, postcode, lat, lon, kw, plugs,
         updated, status, since, first_ms) in sockets:
        b = bucket(status)
        if b is None:
            continue  # planned or removed
        heard = updated or since or now
        is_retired = b == "dark" and min(heard, since or now) < silent_cut
        if is_retired:
            retired.add(uid)
        key = (feed, ref)
        ch = chargers.get(key)
        if ch is None:
            ch = chargers[key] = {
                "ref": ref, "feed": feed, "loc": loc, "kw": kw, "plugs": set(),
                "owner": owners.get(ref), "pub": pub_chargers.get(ref), "plug_counts": Counter(),
                "buckets": [], "statuses": [], "since": [], "first": first_ms,
                "heard": 0, "time": Counter(),
            }
            if loc not in sites:
                place = ", ".join(x for x in (address, city, postcode) if x and x not in (site,))
                sites[loc] = {"id": loc, "name": site, "place": place, "city": city,
                              "council": councils().lookup(lat, lon), "lat": lat, "lon": lon, "chargers": []}
            sites[loc]["chargers"].append(ch)
        ch["kw"] = max(ch["kw"] or 0, kw or 0) or None
        if plugs:
            ch["plugs"].update(p.strip() for p in plugs.split(","))
            ch["plug_counts"].update(p.strip() for p in plugs.split(",") if p.strip())
        ch["statuses"].append(status)
        ch["heard"] = max(ch["heard"], heard)
        ch["first"] = min(ch["first"], first_ms)
        if not is_retired:
            ch["buckets"].append(b)
            ch["since"].append(since or first_ms)
            ch["time"].update(dur.get(uid, {}))

    # Per charger: state now, reliability over the window, and since when it's been down.
    for ch in chargers.values():
        ch["state"] = charger_state(ch["buckets"])
        t = ch["time"]
        observed = t["working"] + t["broken"] + t["dark"]
        ch["observed"] = observed
        ch["rel"] = _share(t["working"], observed)
        ch["down_since"] = None
        ch["down_known"] = False
        if ch["state"] in ("broken", "dark"):
            ch["down_since"] = max(ch["since"])
            ch["down_known"] = ch["down_since"] > ch["first"]

    live = [c for c in chargers.values() if c["state"] != "silent"]
    silent = [c for c in chargers.values() if c["state"] == "silent"]

    states_now = Counter(c["state"] for c in live)
    socket_now = Counter(b for c in live for b in c["buckets"])
    net = Counter()
    for c in live:
        net.update(c["time"])
    observed = net["working"] + net["broken"] + net["dark"]

    def site_of(c):
        return sites[c["loc"]]

    # Council areas: every charger in the area, whoever owns it.
    by_area = defaultdict(list)
    for c in live:
        by_area[site_of(c)["council"]].append(c)
    silent_by_area = defaultdict(list)
    for c in silent:
        silent_by_area[site_of(c)["council"]].append(c)
    area_rows = []
    for area in set(by_area) | set(silent_by_area):
        cs = by_area.get(area, [])
        t = Counter()
        for c in cs:
            t.update(c["time"])
        obs = t["working"] + t["broken"] + t["dark"]
        st = Counter(c["state"] for c in cs)
        quiet = sorted(c["heard"] for c in silent_by_area.get(area, []) if c["heard"])
        area_rows.append({
            "area": area or "Outside the council boundaries",
            "chargers": len(cs),
            "working_now": st["working"], "partial_now": st["partial"],
            "broken_now": st["broken"], "dark_now": st["dark"],
            "working_share_now": _share(st["working"] + st["partial"], len(cs)),
            "silent": len(silent_by_area.get(area, [])),
            "silent_since_ms": quiet[len(quiet) // 2] if quiet else None,
            "rel": _share(t["working"], obs),
            "rel_no_signal_counted": _share(t["working"] + t["dark"], obs),
            "broken": _share(t["broken"], obs),
            "dark": _share(t["dark"], obs),
            "in_use": _share(t["charging"], obs),
            "published": (pub_areas.get(area) or {}).get("uptime"),
        })
    area_rows.sort(key=lambda r: (-r["chargers"], r["area"]))

    # Longest out first; among equals (e.g. all already down when tracking began), faster chargers first.
    out_of_action = sorted((c for c in live if c["state"] == "broken"), key=lambda c: (c["down_since"], -(c["kw"] or 0)))
    no_signal = sorted((c for c in live if c["state"] == "dark"), key=lambda c: (c["down_since"], -(c["kw"] or 0)))

    def brief(c):
        s = site_of(c)
        return {
            "ref": c["ref"], "id": charger_id(c["feed"], c["ref"]), "site": s["name"], "place": s["place"],
            "area": s["council"], "loc": c["loc"], "owner": c["owner"],
            "kw": c["kw"], "since": c["down_since"], "known": c["down_known"],
        }

    quiet_heard = sorted(c["heard"] for c in silent if c["heard"])

    site_rows = []
    for s in sites.values():
        cs = s["chargers"]
        state = site_state([c["state"] for c in cs])
        owner_counts = Counter(c["owner"] for c in cs if c["owner"])
        site_rows.append({
            "id": s["id"], "name": s["name"], "place": s["place"], "area": s["council"],
            "lat": s["lat"], "lon": s["lon"],
            "state": state,
            "owner": owner_counts.most_common(1)[0][0] if owner_counts else None,
            "kw": max((c["kw"] or 0) for c in cs) or None,
            "heard": max(c["heard"] for c in cs) if state == "silent" else None,
            "chargers": [{
                "ref": c["ref"], "state": c["state"], "kw": c["kw"], "plugs": sorted(c["plugs"]),
                "rel": c["rel"], "sockets": c["statuses"], "since": c["down_since"], "known": c["down_known"],
                "pub": c["pub"], "plug_counts": dict(c["plug_counts"]),
                "id": charger_id(c["feed"], c["ref"]),
            } for c in sorted(cs, key=lambda c: (c["state"] == "silent", -(c["kw"] or 0), c["ref"]))],
        })

    series, step = timeline(conn, w0, now, retired)

    comparison = None
    if published:
        def rated(state):
            cs = [c for c in live if c["state"] == state and c["pub"] is not None]
            return {"in_report": len(cs), "rated_99": sum(1 for c in cs if c["pub"] >= 99)}

        weighted = [(a["uptime"], a["chargers"]) for a in pub_areas.values() if a.get("chargers")]
        if weighted:
            network = sum(u * n for u, n in weighted) / sum(n for _, n in weighted)
        else:
            network = sum(a["uptime"] for a in pub_areas.values()) / len(pub_areas) if pub_areas else None
        start = published.get("month_start_ms") or 0
        # Chargers the feed hadn't heard from since before the month began, yet rated 99% or better.
        quiet_rated = sorted((c for c in silent if c["pub"] is not None and c["pub"] >= 99 and c["heard"] and c["heard"] < start),
                             key=lambda c: c["heard"])
        comparison = {
            "label": published.get("label"),
            "summary_url": published.get("summary_url"),
            "report_url": published.get("report_url"),
            "network_uptime": round(network, 2) if network is not None else None,
            "chargers_rated": len(pub_chargers),
            "chargers_rated_99": sum(1 for v in pub_chargers.values() if v >= 99),
            "no_signal_now": rated("dark"),
            "out_of_order_now": rated("broken"),
            "silent_rated_total": len(quiet_rated),
            "silent_rated": [{
                "ref": c["ref"], "id": charger_id(c["feed"], c["ref"]), "site": site_of(c)["name"],
                "area": site_of(c)["council"], "loc": c["loc"],
                "heard": c["heard"], "pub": c["pub"],
            } for c in quiet_rated[:10]],
        }

    return {
        "window": window,
        "now_ms": now,
        # While the feed is down, statuses are the last ones it gave before it failed.
        "feed_outage": outage_now,
        "outages": outage_list,
        "as_of_ms": outage_now["start_ms"] if outage_now else now,
        "from_ms": w0,
        "first_data_ms": first,
        "tracked_hours": round((now - first) / HOUR, 1),
        "silent_days": cfg["silent_days"],
        "collector_running": read_meta(conn, "collector_running", False),
        # Set when Chargewatch runs as a scheduled job (one poll per run) instead of continuously.
        "schedule_minutes": read_meta(conn, "schedule_minutes"),
        "source": read_meta(conn, "source"),
        "feeds": read_meta(conn, "feeds", {}),
        "owners_loaded": bool(owners),
        "now": {
            "chargers": len(live),
            "working": states_now["working"], "partial": states_now["partial"],
            "broken": states_now["broken"], "dark": states_now["dark"],
            "sockets": sum(socket_now.values()),
            "sockets_working": socket_now["working"], "sockets_broken": socket_now["broken"],
            "sockets_dark": socket_now["dark"],
            "silent_chargers": len(silent),
            "sites": sum(1 for s in site_rows if s["state"] != "silent"),
        },
        "period": {
            "socket_hours": round(observed / HOUR),
            "working": _share(net["working"], observed),
            "broken": _share(net["broken"], observed),
            "dark": _share(net["dark"], observed),
            "in_use": _share(net["charging"], observed),
            # The regulations count "unknown" as reliable, so a socket that reports nothing
            # still counts towards the 99% target. This is that figure, for comparison.
            "as_regulations_count_it": _share(net["working"] + net["dark"], observed),
            "changes": conn.execute("SELECT COUNT(*) FROM changes WHERE t_ms > ? AND t_ms <= ? AND new != 'GONE'",
                                    (w0, now)).fetchone()[0],
        },
        "areas": area_rows,
        "comparison": comparison,
        "official_history": official_history(published),
        "out_of_action": [brief(c) for c in out_of_action[:60]],
        "out_of_action_total": len(out_of_action),
        "no_signal": [brief(c) for c in no_signal[:30]],
        "no_signal_total": len(no_signal),
        "gone_quiet": {
            "chargers": len(silent),
            "earliest_ms": quiet_heard[0] if quiet_heard else None,
            "median_ms": quiet_heard[len(quiet_heard) // 2] if quiet_heard else None,
        },
        "sites": site_rows,
        "timeline": series,
        "timeline_step_minutes": step // 60_000,
    }
