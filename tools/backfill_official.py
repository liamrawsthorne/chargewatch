#!/usr/bin/env python3
"""Build cw/data/official-history.json: ChargePlace Scotland's published uptime and
charger counts for each council area, month by month, from its monthly summaries.

Older months were published as tables on web pages; newer ones as spreadsheets.
Run this again to refresh the file. Chargewatch also adds the latest month by
itself each day, so the file only needs refreshing for the history.

  python3 tools/backfill_official.py
"""

import html
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from cw.published import MONTHS, area_name, month_of, parse_summary  # noqa: E402

SITE = "https://chargeplacescotland.org"
LIST_PAGE = SITE + "/monthly-charge-point-performance/"
OUT = os.path.join(HERE, "cw", "data", "official-history.json")
UA = {"User-Agent": "chargewatch/0.2 (history backfill)"}


def fetch(url):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return r.read()
        except OSError:
            time.sleep(3 + attempt * 5)
    raise RuntimeError(f"Couldn't fetch {url}")


def monthly_pages():
    """(slug, link, published date) for every monthly summary page, from WordPress's page list."""
    pages = []
    for page in range(1, 5):
        url = f"{SITE}/wp-json/wp/v2/pages?search=performance&per_page=100&page={page}&_fields=date,slug,link"
        try:
            batch = json.loads(fetch(url))
        except (RuntimeError, ValueError):
            break
        if not isinstance(batch, list) or not batch:
            break
        pages += batch
    keep = []
    for p in pages:
        slug = p["slug"]
        if "kpi" in slug or slug in ("network-performance", "network-performance-2", "monthly-charge-point-performance"):
            continue
        if not any(slug.startswith(m) for m in MONTHS):
            continue
        keep.append((slug, p["link"], datetime.fromisoformat(p["date"])))
    return keep


def month_for_slug(slug, published):
    month = next(i for i, m in enumerate(MONTHS, start=1) if slug.startswith(m))
    y = re.search(r"(20\d{2})", slug)
    if y:
        return int(y.group(1)), month
    # Summaries go up after the month ends, so a month later in the year than the
    # publication date belongs to the year before.
    return (published.year - 1 if month > published.month else published.year), month


def clean(cell):
    text = re.sub(r"<[^>]+>", "", cell)
    text = html.unescape(text).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def number(text):
    text = text.replace(",", "").replace("%", "").strip()
    try:
        return float(text)
    except ValueError:
        return None


def parse_page_table(page_html):
    table = re.search(r"<table.*?</table>", page_html, flags=re.S | re.I)
    if not table:
        return None, None
    rows = [[clean(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", r, flags=re.S | re.I)]
            for r in re.findall(r"<tr.*?</tr>", table.group(0), flags=re.S | re.I)]
    head_at = next((i for i, r in enumerate(rows) if r and "local authority" in r[0].lower()), None)
    if head_at is None:
        return None, None
    header = [h.lower() for h in rows[head_at]]
    up_col = next(i for i, h in enumerate(header) if "uptime" in h or "average" in h)
    n_col = next((i for i, h in enumerate(header)
                  if "number of chargers" in h or "unit count" in h or h.startswith("count")), None)
    overall = None
    m = re.search(r"overall for month\s*([0-9.]+)\s*%", " ".join(rows[head_at]), flags=re.I)
    if m:
        overall = float(m.group(1))
    areas = {}
    for r in rows[head_at + 1:]:
        if len(r) <= up_col or not r[0] or r[0].lower().startswith("total"):
            continue
        up = number(r[up_col])
        if up is None:
            continue
        if up <= 1.0:
            up *= 100
        n = number(r[n_col]) if n_col is not None and n_col < len(r) else None
        areas[area_name(r[0].replace("*", ""))] = {"uptime": round(up, 2), "chargers": int(n) if n else None}
    return areas, overall


def main():
    months = {}
    for slug, link, published in monthly_pages():
        year, month = month_for_slug(slug, published)
        try:
            areas, overall = parse_page_table(fetch(link).decode("utf-8", "ignore"))
        except RuntimeError as e:
            print(f"  skipped {slug}: {e}")
            continue
        if areas:
            months[(year, month)] = {"areas": areas, "overall": overall, "source": link}
            print(f"{year}-{month:02d} from {slug}: {len(areas)} areas")

    listing = fetch(LIST_PAGE).decode("utf-8", "ignore")
    for url in sorted(set(re.findall(r'href="([^"]+\.xlsx)"', listing))):
        low = url.lower()
        if "summary" not in low:
            continue
        when = month_of(url)
        if not when:
            print(f"  no month in {url.rsplit('/', 1)[-1]}, skipped")
            continue
        try:
            areas = parse_summary(fetch(url))
        except (RuntimeError, ValueError, KeyError, StopIteration) as e:
            print(f"  skipped {url.rsplit('/', 1)[-1]}: {e}")
            continue
        if areas:
            months[when] = {"areas": areas, "overall": None, "source": url}
            print(f"{when[0]}-{when[1]:02d} from {url.rsplit('/', 1)[-1]}: {len(areas)} areas")

    out = []
    previous = None
    for (year, month), m in sorted(months.items()):
        # Some months repeat the previous month's uptime figures almost exactly, which
        # looks like a copying slip. Flag them rather than drop them. (100% repeating
        # is normal, so it doesn't count.)
        ups = {k: v["uptime"] for k, v in m["areas"].items()}
        repeats = None
        if previous:
            shared = [k for k in ups if k in previous]
            same = sum(1 for k in shared if ups[k] == previous[k] and ups[k] < 100)
            repeats = round(same / len(shared), 2) if shared else None
        previous = ups
        weighted = [(a["uptime"], a["chargers"]) for a in m["areas"].values() if a.get("chargers")]
        chargers = sum(n for _, n in weighted)
        average = sum(u * n for u, n in weighted) / chargers if chargers else None
        out.append({
            "month": f"{year}-{month:02d}",
            "uptime": round(average, 2) if average is not None else m["overall"],
            "uptime_published": m["overall"],
            "chargers": chargers or None,
            "repeats_previous": repeats,
            "areas": m["areas"],
            "source": m["source"],
        })
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump({
            "about": "ChargePlace Scotland's published monthly uptime and charger counts by council area. "
                     "Uptime is weighted by chargers. Built by tools/backfill_official.py.",
            "built": datetime.now().strftime("%Y-%m-%d"),
            "months": out,
        }, fh, indent=1)
    print(f"Wrote {len(out)} months to {OUT}")


if __name__ == "__main__":
    main()
