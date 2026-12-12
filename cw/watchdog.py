"""The open data watchdog: is each UK operator's statutory feed actually live, and how
often do the sockets in it work?

Under the Public Charge Point Regulations 2023 (regulation 10) operators must publish
reference and availability data openly. Every check fetches each feed in
cw/data/uk_feeds.json once and keeps a summary: whether it answered, how big it was,
how many sockets were working, out of order or silent, and a fingerprint of every
socket's status. From those:

- Down: the feed didn't answer, or answered with something that isn't a feed.
- Frozen: it answers, but no socket's status changes for far longer than is plausible.
- Reset: almost every socket says "unknown" at once.

Time a feed is down, frozen or reset counts in its uptime and in nothing else: the
share of sockets working is worked out only from time the feed was live.
"""

import gzip
import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from .health import MIN_REPORTING, MINUTE, RECOVER_SHARE, STUCK_MINUTES, WIPE_SHARE, wipe_time
from .sources import PLUGS, _power_kw, parse_time_ms

HERE = os.path.dirname(__file__)
REGISTRY = os.path.join(HERE, "data", "uk_feeds.json")

OCPI = {"AVAILABLE", "BLOCKED", "CHARGING", "INOPERATIVE", "OUTOFORDER", "PLANNED", "REMOVED", "RESERVED", "UNKNOWN"}
WORKING = {"AVAILABLE", "CHARGING", "RESERVED", "BLOCKED", "WORKING"}
IN_USE = {"CHARGING"}
BROKEN = {"INOPERATIVE", "OUTOFORDER", "FAULTED"}
DARK = {"UNKNOWN"}
GONE = {"PLANNED", "REMOVED"}

HOUR = 60 * MINUTE
DAY = 24 * HOUR
# Feeds that show sockets in use change all the time; others change only when
# something breaks or is fixed, so they get far longer before they count as frozen.
FREEZE_BUSY = 2 * HOUR
FREEZE_QUIET = 24 * HOUR
# Checks further apart than this leave a gap that counts for nothing.
MAX_GAP = 90 * MINUTE
# Almost everything unknown on a first look is a reset too.
FIRST_LOOK_SHARE = 0.05
MAX_PAGES = 400


def load_registry(path=REGISTRY):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------- fetching

def _get(url, app_name, timeout=90):
    req = urllib.request.Request(url, headers={
        "User-Agent": app_name, "Accept": "application/json", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        return resp.status, resp.headers, body


def _next_link(headers):
    link = headers.get("Link") or headers.get("link") or ""
    for part in link.split(","):
        bits = part.split(";")
        if len(bits) > 1 and 'rel="next"' in bits[1].replace(" ", ""):
            return bits[0].strip().strip("<>")
    return None


def _locations(fmt, payload):
    if fmt == "mer":
        return payload["data"]["locations"]["data"]
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, dict) and "data" in data:
            data = data["data"]
        return data if isinstance(data, list) else []
    return payload if isinstance(payload, list) else []


def fetch(feed, app_name, pause=0.15):
    """All of a feed's locations, and how the request went."""
    started = time.monotonic()
    info = {"ok": False, "http": None, "error": None, "bytes": 0, "pages": 0}
    locations = []
    url = feed["url"]
    try:
        while url and info["pages"] < MAX_PAGES:
            status, headers, body = _get(url, app_name)
            info["http"] = status
            info["bytes"] += len(body)
            info["pages"] += 1
            payload = json.loads(body)
            locations.extend(_locations(feed["format"], payload))
            url = _next_link(headers) if feed["format"] == "ocpi-paged" else None
            if url:
                time.sleep(pause)
        info["ok"] = bool(locations)
        if not locations:
            info["error"] = "The feed answered with no locations."
    except urllib.error.HTTPError as e:
        info["http"] = e.code
        info["error"] = f"HTTP {e.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        info["error"] = f"No answer: {getattr(e, 'reason', e)}"
    except (ValueError, KeyError, TypeError) as e:
        info["error"] = f"Not a readable feed: {type(e).__name__}"
    info["ms"] = int((time.monotonic() - started) * 1000)
    return locations, info


# ---------- summing up one look at a feed

def summarise(locations):
    counts = {"locations": len(locations), "evses": 0, "working": 0, "in_use": 0, "broken": 0, "dark": 0, "other": 0}
    odd = {}
    rows = []
    newest = 0
    for loc in locations:
        if not isinstance(loc, dict) or loc.get("publish") is False:
            continue
        for e in loc.get("evses") or []:
            status = str(e.get("status") or "UNKNOWN").upper()
            if status in GONE:
                continue
            uid = str(e.get("uid") or e.get("evse_id") or "")
            counts["evses"] += 1
            if status not in OCPI:
                odd[status] = odd.get(status, 0) + 1
            if status in WORKING:
                counts["working"] += 1
                if status in IN_USE:
                    counts["in_use"] += 1
            elif status in BROKEN:
                counts["broken"] += 1
            elif status in DARK:
                counts["dark"] += 1
            else:
                counts["other"] += 1
            updated = parse_time_ms(e.get("last_updated"))
            for c in e.get("connectors") or []:
                updated = max(updated or 0, parse_time_ms(c.get("last_updated")) or 0) or updated
            if updated:
                newest = max(newest, updated)
            rows.append({"uid": f"{loc.get('id')}/{uid}", "status": status, "updated_ms": updated})
    h = hashlib.sha1()
    for uid, status in sorted((r["uid"], r["status"]) for r in rows):
        h.update(f"{uid}={status};".encode())
    counts["digest"] = h.hexdigest()
    counts["newest_ms"] = newest or None
    counts["nonstandard"] = odd
    return counts, rows


def map_sites(locations):
    """A compact copy of a network's chargers for the map: one entry per location, with
    each socket's reference, status, power and plugs."""
    out = []
    for loc in locations:
        if not isinstance(loc, dict) or loc.get("publish") is False:
            continue
        coords = loc.get("coordinates") or {}
        try:
            lat, lon = float(coords.get("latitude")), float(coords.get("longitude"))
        except (TypeError, ValueError):
            continue
        if not (49 < lat < 61 and -9 < lon < 2.5):
            continue   # outside the UK, or a placeholder position
        evses = []
        for e in loc.get("evses") or []:
            status = str(e.get("status") or "UNKNOWN").upper()
            if status in GONE:
                continue
            conns = e.get("connectors") or []
            plugs = sorted({PLUGS.get(c.get("standard"), c.get("standard") or "") for c in conns} - {""})
            ref = e.get("evse_id") or e.get("physical_reference") or e.get("uid") or ""
            evses.append([str(ref)[-24:], status, _power_kw(conns), plugs])
        if not evses:
            continue
        bits = []
        for part in (loc.get("address"), loc.get("city"), loc.get("postal_code")):
            for piece in str(part or "").split(","):
                piece = piece.strip()
                if piece and piece.lower() not in (b.lower() for b in bits):
                    bits.append(piece)
        place = ", ".join(bits)
        out.append({"id": str(loc.get("id")), "n": (loc.get("name") or loc.get("address") or "Charge point").strip(),
                    "a": place, "lat": round(lat, 6), "lon": round(lon, 6), "e": evses})
    return out


# ---------- judging each look

class Watchdog:
    def __init__(self, store):
        self.store = store
        self.conn = store.conn
        self.health = store.get_meta("watch_health", {}) or {}

    def open_outage(self, feed):
        return self.conn.execute(
            """SELECT id, kind, start_ms, reporting_before, reporting_low FROM watch_outages
               WHERE feed = ? AND end_ms IS NULL ORDER BY id DESC LIMIT 1""", (feed,)).fetchone()

    def _open(self, feed, kind, start, exact, t, before, low, frozen=False, wiped_ms=None, error=None):
        self.conn.execute(
            """INSERT INTO watch_outages(feed, kind, start_ms, start_exact, frozen, wiped_ms, detected_ms,
                                         last_checked_ms, end_ms, reporting_before, reporting_low, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)""",
            (feed, kind, start, int(bool(exact)), int(bool(frozen)), wiped_ms, t, t, before, low, error))

    def check(self, feed_id, t, info, counts=None, rows=None, seed=None):
        """Record one look at a feed. seed: an outage the map's own tracker already knows about."""
        h = dict(self.health.get(feed_id) or {})
        counts = counts or {}
        rep = (counts.get("working") or 0) + (counts.get("broken") or 0)
        changed = bool(info["ok"] and "digest" in h and counts.get("digest") != h["digest"])
        with self.store.lock, self.conn:
            outage = self.open_outage(feed_id)
            if outage and outage[1] == "down" and info["ok"]:
                self.conn.execute("UPDATE watch_outages SET end_ms = ?, last_checked_ms = ? WHERE id = ?", (t, t, outage[0]))
                outage = None
            if not info["ok"]:
                if outage is None:
                    self._open(feed_id, "down", t, False, t, h.get("reporting"), None, error=info["error"])
                else:
                    self.conn.execute("UPDATE watch_outages SET last_checked_ms = ? WHERE id = ?", (t, outage[0]))
            elif outage is not None:
                oid, kind, start, before, low = outage
                # Back when statuses move again and most sockets report again. Without a
                # level from before, "most" means no longer almost everything unknown.
                need = RECOVER_SHARE * before if before else WIPE_SHARE * (counts.get("evses") or 0)
                if changed and rep >= need:
                    self.conn.execute("UPDATE watch_outages SET end_ms = ?, last_checked_ms = ? WHERE id = ?", (t, t, oid))
                    outage = None
                else:
                    self.conn.execute("UPDATE watch_outages SET last_checked_ms = ?, reporting_low = ? WHERE id = ?",
                                      (t, min(low if low is not None else rep, rep), oid))
            else:
                base = h.get("reporting") or 0
                evses = counts.get("evses") or 0
                last_live = h.get("last_change_ms")
                limit = FREEZE_BUSY if h.get("busy") else FREEZE_QUIET
                wiped = (base >= MIN_REPORTING and rep < WIPE_SHARE * base) or (
                    "digest" not in h and evses >= MIN_REPORTING and rep < FIRST_LOOK_SHARE * evses)
                frozen = (not changed and "digest" in h and rep >= MIN_REPORTING
                          and last_live is not None and t - last_live >= limit)
                if seed:
                    self._open(feed_id, "frozen" if seed["frozen"] else "reset", seed["start_ms"], seed["start_exact"], t,
                               seed.get("reporting_before"), rep, frozen=seed["frozen"], wiped_ms=seed.get("wiped_ms"))
                    outage = True
                elif wiped or frozen:
                    prev_t = h.get("t")
                    wiped_ms = wipe_time(rows or [], prev_t or 0, t) if wiped else None
                    if wiped and not (prev_t and last_live and prev_t - last_live >= STUCK_MINUTES * MINUTE):
                        start, exact = (wiped_ms, True) if wiped_ms else (prev_t or t, False)
                        frozen = False
                    else:
                        start, exact, frozen = last_live or t, False, True
                    self._open(feed_id, "frozen" if frozen else "reset", start, exact, t, base or None, rep,
                               frozen=frozen, wiped_ms=wiped_ms)
                    outage = True
            if info["ok"]:
                h["digest"] = counts.get("digest")
                h["t"] = t
                if outage is None:
                    h["reporting"] = rep
                    h["busy"] = (counts.get("in_use") or 0) > 0
                    if changed or "last_change_ms" not in h:
                        h["last_change_ms"] = t
            self.conn.execute(
                """INSERT INTO feed_checks(feed, t_ms, ok, http, error, ms, bytes, pages, locations, evses,
                                           working, in_use, broken, dark, other, nonstandard, digest, changed, newest_ms)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (feed_id, t, int(info["ok"]), info.get("http"), info.get("error"), info.get("ms"), info.get("bytes"),
                 info.get("pages"), counts.get("locations"), counts.get("evses"), counts.get("working"),
                 counts.get("in_use"), counts.get("broken"), counts.get("dark"), counts.get("other"),
                 json.dumps(counts.get("nonstandard") or {}), counts.get("digest"), int(changed), counts.get("newest_ms")))
        self.health[feed_id] = h
        self.store.set_meta(watch_health=self.health)


def run_checks(store, cfg, registry=None, log=print):
    """One look at every feed in the registry."""
    registry = registry or load_registry()
    dog = Watchdog(store)
    from .stats import feed_outages
    tracked, _ = feed_outages(store.conn, cfg, limit=1)
    for feed in registry["feeds"]:
        t = int(time.time() * 1000)
        every = feed.get("every_minutes")
        last = store.conn.execute("SELECT MAX(t_ms) FROM feed_checks WHERE feed = ?", (feed["id"],)).fetchone()[0]
        if every and last and t - last < (every - 5) * MINUTE:
            continue  # a big feed that changes slowly: checked less often, to go easy on its server
        locations, info = fetch(feed, cfg["app_name"])
        counts, rows = summarise(locations) if info["ok"] else ({}, [])
        seed = None
        if tracked and tracked["feed"] == feed["id"] and not dog.health.get(feed["id"]) and info["ok"]:
            seed = tracked
        dog.check(feed["id"], t, info, counts, rows, seed=seed)
        if info["ok"] and feed["id"] != "cps":   # the map already has ChargePlace Scotland in full
            sites = map_sites(locations)
            with store.lock, store.conn:
                store.conn.execute("INSERT OR REPLACE INTO feed_sites(feed, t_ms, data) VALUES (?, ?, ?)",
                                   (feed["id"], t, json.dumps(sites, separators=(",", ":"))))
        log(f"{feed['operator']}: {'ok' if info['ok'] else info['error']}, {info['pages']} pages, "
            f"{counts.get('evses', 0)} sockets, {info['ms'] / 1000:.1f}s")


# ---------- the page's data

def _covered(checks, w0, now):
    """Pairs of consecutive checks inside the window, as (start, end, check at start)."""
    out = []
    for a, b in zip(checks, checks[1:] + [None]):
        end = b["t_ms"] if b else now
        if end - a["t_ms"] > MAX_GAP:
            end = a["t_ms"] + (MAX_GAP if b is None and now - a["t_ms"] <= MAX_GAP else 0)
        lo, hi = max(a["t_ms"], w0), min(end, now)
        if hi > lo:
            out.append((lo, hi, a))
    return out


def _in_outage(t, outages):
    return next((o for o in outages if o["start_ms"] <= t and (o["end_ms"] is None or t < o["end_ms"])), None)


def build_watchdog(conn, now=None, registry=None):
    registry = registry or load_registry()
    now = now or int(time.time() * 1000)
    cols = ["t_ms", "ok", "http", "error", "ms", "bytes", "pages", "locations", "evses", "working", "in_use",
            "broken", "dark", "other", "nonstandard", "digest", "changed", "newest_ms"]
    ocols = ["kind", "start_ms", "start_exact", "frozen", "wiped_ms", "detected_ms", "last_checked_ms", "end_ms",
             "reporting_before", "reporting_low", "error"]
    first = conn.execute("SELECT MIN(t_ms) FROM feed_checks").fetchone()[0]
    feeds = []
    for f in registry["feeds"]:
        checks = [dict(zip(cols, r)) for r in conn.execute(
            f"SELECT {', '.join(cols)} FROM feed_checks WHERE feed = ? AND t_ms >= ? ORDER BY t_ms",
            (f["id"], now - 31 * DAY))]
        outages = [dict(zip(ocols, r)) for r in conn.execute(
            f"SELECT {', '.join(ocols)} FROM watch_outages WHERE feed = ? ORDER BY start_ms DESC", (f["id"],))]
        last = checks[-1] if checks else None
        last_ok = next((c for c in reversed(checks) if c["ok"]), None)
        current = next((o for o in outages if o["end_ms"] is None), None)
        state = "unchecked" if not last else (current["kind"] if current else "live")
        if state == "down" and (current.get("error") or "").startswith(("HTTP 401", "HTTP 403")):
            state = "refused"   # it answers, but turns our checks away
        windows = {}
        for key, span in (("24h", DAY), ("7d", 7 * DAY), ("30d", 30 * DAY)):
            w0 = now - span
            observed = live = 0
            sums = {"working": 0.0, "broken": 0.0, "dark": 0.0, "in_use": 0.0}
            for lo, hi, a in _covered(checks, w0, now):
                dur = hi - lo
                observed += dur
                if not a["ok"] or _in_outage(lo, outages):
                    continue
                live += dur
                total = (a["working"] or 0) + (a["broken"] or 0) + (a["dark"] or 0)
                if total:
                    for k in sums:
                        sums[k] += dur * (a[k] or 0) / total
            windows[key] = {
                "observed_ms": observed,
                "observed_hours": round(observed / HOUR, 1),
                "live_share": round(live / observed, 4) if observed else None,
                **{k: (round(v / live, 4) if live else None) for k, v in sums.items()},
            }
        # Hour by hour for the last 7 days: what the feed was doing.
        start = (now // HOUR) * HOUR - 167 * HOUR
        strip = []
        for i in range(168):
            lo, hi = start + i * HOUR, start + (i + 1) * HOUR
            parts = [(min(b, hi) - max(a_lo, lo), a) for a_lo, b, a in _covered(checks, lo, hi) if min(b, hi) > max(a_lo, lo)]
            if not parts:
                strip.append(None)
                continue
            down = sum(d for d, a in parts if not a["ok"])
            stuck = sum(d for d, a in parts if a["ok"] and _in_outage(max(lo, a["t_ms"]), outages))
            live = sum(d for d, _ in parts) - down - stuck
            strip.append("live" if live >= max(down, stuck) else ("down" if down >= stuck else "stuck"))
        last_change = next((c["t_ms"] for c in reversed(checks) if c["changed"]), None)
        feeds.append({
            "id": f["id"], "operator": f["operator"], "url": f["url"], "about": f.get("about"), "note": f.get("note"),
            "state": state,
            "outage": current,
            "outages": outages[:10],
            "last_checked_ms": last["t_ms"] if last else None,
            "last_error": last["error"] if last and not last["ok"] else None,
            "evses": last_ok["evses"] if last_ok else None,
            "locations": last_ok["locations"] if last_ok else None,
            "now": {k: last_ok[k] for k in ("working", "in_use", "broken", "dark")} if last_ok else None,
            "nonstandard": json.loads(last_ok["nonstandard"] or "{}") if last_ok else {},
            "response_s": round(last_ok["ms"] / 1000, 1) if last_ok and last_ok["ms"] else None,
            "pages": last_ok["pages"] if last_ok else None,
            "mb": round(last_ok["bytes"] / 1e6, 1) if last_ok and last_ok["bytes"] else None,
            "newest_ms": last_ok["newest_ms"] if last_ok else None,
            "last_change_ms": last_change,
            "windows": windows,
            "strip": {"start": start, "step": HOUR, "cells": strip},
        })
    snaps = {f: (t, json.loads(data)) for f, t, data in conn.execute("SELECT feed, t_ms, data FROM feed_sites")}
    for f in feeds:
        if f["id"] in snaps:
            f["map"] = {"t_ms": snaps[f["id"]][0], "sites": len(snaps[f["id"]][1]), "file": f"api/network-{f['id']}.json"}
    return {
        "now_ms": now,
        "first_check_ms": first,
        "checked_registry": registry.get("checked"),
        "regulation": registry.get("regulation"),
        "feeds": feeds,
        "closed": registry.get("closed", []),
    }


def network_files(conn, registry=None):
    """Each watched network's chargers, as the map loads them: {feed id: data}."""
    registry = registry or load_registry()
    names = {f["id"]: f["operator"] for f in registry["feeds"]}
    out = {}
    for feed, t, data in conn.execute("SELECT feed, t_ms, data FROM feed_sites"):
        if feed in names:
            out[feed] = {"id": feed, "operator": names[feed], "t_ms": t, "sites": json.loads(data)}
    return out
