"""Settings, read from config.json and merged over the defaults below."""

import copy
import json
import os

DEFAULTS = {
    # Sent as the User-Agent so operators know who is calling. Put your project name and a contact.
    "app_name": "chargewatch/0.1",
    # How often to fetch every feed. The ChargePlace Scotland feed is about 7 MB and isn't
    # compressed, so every 10 minutes is about 1 GB a day. Be kind to the operators.
    "poll_minutes": 10,
    # OCPI 2.2.1 locations feeds. Any feed published under the Public Charge Point
    # Regulations works. Add "headers" for feeds that need a key.
    "feeds": [
        {
            "id": "cps",
            "name": "ChargePlace Scotland",
            "url": "https://info.smartcharging.uk/public_feed/locations/2463",
            # Where drivers report a fault with one of this network's chargers.
            "report_url": "https://chargeplacescotland.org/report-a-fault/",
            "report_phone": "0808 281 3507",
        },
    ],
    # Keep only chargers in Scotland ("scotland"), or everything in the feed (null).
    "area": "scotland",
    # Who owns each charger, from ChargePlace Scotland's monthly asset register.
    "owners": {
        "enabled": True,
        "page": "https://chargeplacescotland.org/transition-resource-hub/",
        "url": "https://chargeplacescotland.org/wp-content/uploads/2026/10/Asset-Register1026.xlsx",
    },
    # ChargePlace Scotland's own monthly reliability figures, shown next to Chargewatch's.
    "published": {
        "enabled": True,
        "page": "https://chargeplacescotland.org/monthly-charge-point-performance/",
    },
    # A socket that has reported "unknown" for this long has stopped talking to the feed.
    # Most of these chargers have moved to another network.
    "silent_days": 30,
    # If the collector misses polls for longer than this, the gap isn't counted.
    "max_gap_minutes": 45,
    # The address the site is published at, for links in the feeds. Leave empty locally.
    "site_url": "",
    "database": "chargewatch.db",
    "host": "127.0.0.1",
    "port": 8650,
}


def _merge(base, extra):
    out = copy.deepcopy(base)
    for key, value in (extra or {}).items():
        if key.startswith("_"):
            continue
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load(path=None):
    cfg = copy.deepcopy(DEFAULTS)
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            cfg = _merge(cfg, json.load(fh))
        base = os.path.dirname(os.path.abspath(path))
        if not os.path.isabs(cfg["database"]):
            cfg["database"] = os.path.join(base, cfg["database"])
    return cfg
