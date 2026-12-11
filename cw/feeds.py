"""Atom feeds people can subscribe to in a feed reader.

  feeds/out-of-order.xml        chargers that have been out of order for a day or more
  feeds/charger/<id>.xml        one charger's changes: out of order, working again, no signal
"""

from datetime import datetime, timezone
from xml.sax.saxutils import escape

LABEL = {
    "working": "Fully working",
    "partial": "A socket down",
    "broken": "Out of order",
    "dark": "No signal",
    "silent": "Gone quiet",
}
LONG_OUTAGE_MS = 24 * 3_600_000


def _iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _when(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%H:%M UTC on %d %b %Y").replace(" 0", " ")


def _page(site_url, cid):
    return f"{site_url}charger.html?id={cid}"


def _feed(title, subtitle, self_url, alt_url, updated_ms, entries):
    parts = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom">',
        f"  <title>{escape(title)}</title>",
        f"  <subtitle>{escape(subtitle)}</subtitle>",
        (f'  <link rel="self" href="{escape(self_url)}"/>' if self_url else "  <!-- no site_url set -->"),
        f'  <link rel="alternate" href="{escape(alt_url)}"/>',
        f"  <id>{escape(self_url or 'urn:chargewatch:' + title)}</id>",
        f"  <updated>{_iso(updated_ms)}</updated>",
        "  <author><name>Chargewatch</name></author>",
    ]
    for e in entries:
        parts += [
            "  <entry>",
            f"    <title>{escape(e['title'])}</title>",
            f'    <link rel="alternate" href="{escape(e["link"])}"/>',
            f"    <id>{escape(e['id'])}</id>",
            f"    <updated>{_iso(e['updated'])}</updated>",
            f"    <summary>{escape(e['summary'])}</summary>",
            "  </entry>",
        ]
    parts.append("</feed>")
    return "\n".join(parts) + "\n"


def out_of_order(details, site_url=""):
    """Chargers out of order for at least a day, newest outage first."""
    now = max((d["now_ms"] for d in details.values()), default=0)
    long_down = [d for d in details.values()
                 if d["state"] == "broken" and d["down_since"] and now - d["down_since"] >= LONG_OUTAGE_MS]
    long_down.sort(key=lambda d: d["down_since"], reverse=True)
    entries = []
    for d in long_down:
        since = f"since {_when(d['down_since'])}" if d["down_known"] else f"since before {_when(d['down_since'])}, when tracking began"
        bits = [d["place"] or d["site"], d["area"], f"Owned by {d['owner']}" if d["owner"] else None,
                f"{d['kw']:g} kW" if d["kw"] else None]
        entries.append({
            "title": f"Out of order: {d['site']} (charger {d['ref']})",
            "link": _page(site_url, d["id"]),
            "id": f"tag:chargewatch,2026:{d['id']}:{d['down_since']}",
            "updated": d["down_since"],
            "summary": f"Out of order {since}. " + ". ".join(b for b in bits if b) + ".",
        })
    return _feed(
        "Chargewatch: chargers out of order for a day or more",
        "Public chargers in Scotland that have reported out of order for at least 24 hours.",
        f"{site_url}feeds/out-of-order.xml" if site_url else "",
        site_url or "./",
        now, entries,
    )


def charger(d, site_url=""):
    entries = [{
        "title": f"{d['site']}: {LABEL.get(e['state'], e['state'])}",
        "link": _page(site_url, d["id"]),
        "id": f"tag:chargewatch,2026:{d['id']}:{e['t']}",
        "updated": e["t"],
        "summary": f"Charger {d['ref']} at {d['site']} changed to {LABEL.get(e['state'], e['state']).lower()} at {_when(e['t'])}.",
    } for e in d["events"][:30]]
    return _feed(
        f"Chargewatch: {d['site']}, charger {d['ref']}",
        f"Status changes for charger {d['ref']} at {d['site']}.",
        f"{site_url}feeds/charger/{d['id']}.xml" if site_url else "",
        _page(site_url, d["id"]),
        d["now_ms"], entries,
    )
