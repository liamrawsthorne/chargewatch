"""ChargePlace Scotland's own published reliability figures, for comparison.

Each month ChargePlace Scotland publishes two spreadsheets on its "Monthly Charge
Point Performance" page:
  - a network performance summary: uptime for each council area
  - a charge point report: a reliability percentage for each charger

Their uptime doesn't count a lost connection as a fault, so a charger that has
stopped reporting can still score 100%. Chargewatch shows their figures next to
its own so the difference is visible.
"""

import re
import urllib.request
from datetime import datetime, timezone

from .owners import read_xlsx_rows

MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december"]

# The spreadsheet's area names, mapped to the names Chargewatch uses (see councils.py).
AREA_NAMES = {
    "city of edinburgh": "Edinburgh",
    "edinburgh": "Edinburgh",
    "glasgow city": "Glasgow",
    "glasgow": "Glasgow",
    "aberdeen city": "Aberdeen",
    "aberdeen": "Aberdeen",
    "dundee city": "Dundee",
    "dundee": "Dundee",
    "comhairle nan eilean siar": "Western Isles",
    "na h-eileanan siar": "Western Isles",
    "western isles": "Western Isles",
    "eilean siar": "Western Isles",
    "orkney islands": "Orkney",
    "orkney": "Orkney",
    "shetland islands": "Shetland",
    "shetland": "Shetland",
}


def area_name(raw):
    name = re.sub(r"\s+", " ", (raw or "").strip())
    name = re.sub(r"\s+council$", "", name, flags=re.I).replace("&", "and")
    key = name.lower()
    if key in AREA_NAMES:
        return AREA_NAMES[key]
    # Older months use forms like "Edinburgh (City of)" and "Na h-Eileanan an Iar".
    if "edinburgh" in key:
        return "Edinburgh"
    if "eilean" in key or "western isles" in key:
        return "Western Isles"
    return " ".join(w if w in ("and", "of") else w[:1].upper() + w[1:] for w in key.split(" "))


def month_of(url):
    """(year, month) for a file like .../uploads/2026/11/October-...Oct-26.xlsx."""
    m = re.search(r"/uploads/(\d{4})/(\d{2})/([^/]+)$", url)
    if not m:
        return None
    up_year, up_month, name = int(m.group(1)), int(m.group(2)), m.group(3).lower()
    month = None
    for i, full in enumerate(MONTHS, start=1):
        if re.search(rf"(^|[^a-z]){full}([^a-z]|$)", name) or re.search(rf"(^|[^a-z]){full[:3]}([^a-z]|$)", name):
            month = i
            break
    if month is None:
        return None
    y = re.search(r"(20\d{2})", name)
    if y:
        year = int(y.group(1))
    else:
        y2 = re.search(r"[^0-9]([2-3]\d)(?:[^0-9]|$)", name.replace(".xlsx", ""))
        year = 2000 + int(y2.group(1)) if y2 else (up_year if month <= up_month else up_year - 1)
    return year, month


def find_latest(page_html):
    """The newest summary and charge point report links, from the same month."""
    links = set(re.findall(r'href="([^"]+\.xlsx)"', page_html, flags=re.I))
    summaries, reports = {}, {}
    for url in links:
        low = url.lower()
        when = month_of(url)
        if not when:
            continue
        if "performance-summary" in low or "performane-summary" in low:
            summaries.setdefault(when, url)
        elif "charge-point-report" in low or "cp-report" in low:
            reports.setdefault(when, url)
    if not summaries:
        return None
    when = max(summaries)
    return {"year": when[0], "month": when[1], "summary_url": summaries[when], "report_url": reports.get(when)}


def _header(rows, *needles):
    for i, r in enumerate(rows[:10]):
        low = [c.strip().lower() for c in r]
        if all(any(n in c for c in low) for n in needles):
            return i, low
    raise ValueError(f"No header row with {needles}")


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_summary(data):
    """{area: {"uptime": %, "chargers": n}} from the network performance summary."""
    rows = read_xlsx_rows(data, 0)
    at, header = _header(rows, "local authority")
    area_col = next(i for i, h in enumerate(header) if "local authority" in h)
    up_col = next(i for i, h in enumerate(header) if "uptime" in h or h == "average")
    n_col = next((i for i, h in enumerate(header) if "unit" in h or "number of" in h or "count" in h), None)
    out = {}
    for r in rows[at + 1:]:
        if len(r) <= up_col or not r[area_col]:
            continue
        uptime = _num(r[up_col].rstrip("%"))
        if uptime is None:
            continue
        if uptime <= 1.0:
            uptime *= 100  # some months are stored as fractions
        units = _num(r[n_col]) if n_col is not None and n_col < len(r) else None
        out[area_name(r[area_col])] = {"uptime": round(uptime, 2), "chargers": int(units) if units else None}
    return out


def parse_report(data):
    """{charger id: reliability %} from the charge point report."""
    rows = read_xlsx_rows(data, 0)
    at, header = _header(rows, "cpid")
    id_col = header.index("cpid")
    rel_col = next(i for i, h in enumerate(header) if "reliab" in h or "uptime" in h)
    out = {}
    for r in rows[at + 1:]:
        if len(r) <= rel_col or not r[id_col]:
            continue
        rel = _num(r[rel_col].rstrip("%"))
        if rel is None:
            continue
        ref = r[id_col][:-2] if r[id_col].endswith(".0") else r[id_col]
        out[ref] = round(rel, 2)
    return out


def _fetch(url, app_name):
    req = urllib.request.Request(url, headers={"User-Agent": app_name})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def make_loader(cfg):
    pc = cfg.get("published") or {}
    if not pc.get("enabled", True) or not pc.get("page"):
        return None

    def load():
        page = _fetch(pc["page"], cfg["app_name"]).decode("utf-8", "ignore")
        latest = find_latest(page)
        if not latest:
            return None
        start = datetime(latest["year"], latest["month"], 1, tzinfo=timezone.utc)
        out = {
            "label": f"{MONTHS[latest['month'] - 1].title()} {latest['year']}",
            "month_start_ms": int(start.timestamp() * 1000),
            "summary_url": latest["summary_url"],
            "report_url": latest["report_url"],
            "areas": parse_summary(_fetch(latest["summary_url"], cfg["app_name"])),
            "chargers": {},
        }
        if latest["report_url"]:
            out["chargers"] = parse_report(_fetch(latest["report_url"], cfg["app_name"]))
        return out

    return load
