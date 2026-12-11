"""Who owns each charger.

ChargePlace Scotland publishes an asset register of the chargers still on its
network, with the owner ("host") of each one, usually a council. It is an Excel
file whose name changes each month, so we look for the newest link on the
transition page and fall back to the address in config.json.

The register is read with the standard library: an .xlsx file is a zip of XML.
"""

import io
import re
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def _fetch(url, app_name):
    req = urllib.request.Request(url, headers={"User-Agent": app_name})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def find_register_url(page_html, base="https://chargeplacescotland.org"):
    """The newest Asset-Register link on the page, by the month-year in its name (e.g. 1026)."""
    links = set(re.findall(r'href="([^"]*Asset-Register[^"]*\.xlsx)"', page_html, flags=re.I))
    if not links:
        return None

    def key(url):
        m = re.search(r"Asset-Register(\d{2})(\d{2})", url)
        return (int(m.group(2)), int(m.group(1))) if m else (0, 0)

    best = max(links, key=key)
    return best if best.startswith("http") else base + best


def _col_index(ref):
    letters = re.match(r"[A-Z]+", ref).group(0)
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_xlsx_rows(data, sheet_index=0):
    """Rows of the given sheet as lists of strings (empty cells are '')."""
    z = zipfile.ZipFile(io.BytesIO(data))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        for si in root.findall("m:si", NS):
            shared.append("".join(t.text or "" for t in si.iter(f"{{{NS['m']}}}t")))
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    sheets = wb.findall("m:sheets/m:sheet", NS)
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    target = {r.get("Id"): r.get("Target") for r in rels}[sheets[sheet_index].get(REL_NS)]
    path = "xl/" + target.lstrip("/").removeprefix("xl/")
    root = ET.fromstring(z.read(path))
    rows = []
    for row in root.iter(f"{{{NS['m']}}}row"):
        cells = {}
        for c in row.findall("m:c", NS):
            v = c.find("m:v", NS)
            if c.get("t") == "s" and v is not None:
                val = shared[int(v.text)]
            elif c.get("t") == "inlineStr":
                val = "".join(t.text or "" for t in c.iter(f"{{{NS['m']}}}t"))
            else:
                val = v.text if v is not None else ""
            cells[_col_index(c.get("r"))] = (val or "").strip()
        if cells:
            rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
    return rows


def parse_register(data):
    """{charger id: owner} from the public sheet of the asset register."""
    rows = read_xlsx_rows(data, 0)
    header_at = next(i for i, r in enumerate(rows) if any(h.lower().startswith("host") for h in r))
    header = [h.strip().lower() for h in rows[header_at]]
    host = header.index("host")
    ids = [i for i, h in enumerate(header) if h in ("cpid", "com id")]
    owners = {}
    for r in rows[header_at + 1:]:
        if len(r) <= host or not r[host]:
            continue
        for i in ids:
            if i < len(r) and r[i]:
                ref = r[i][:-2] if r[i].endswith(".0") else r[i]
                owners[ref] = r[host]
    return owners


def tidy_owner(name):
    """Make council names read consistently: 'City of Edinburgh Council' stays, shouty names calm down."""
    name = re.sub(r"\s+", " ", name or "").strip()
    if name.isupper() and len(name) > 4:
        name = name.title().replace(" Ltd", " Ltd").replace("(", "(")
    return name


def make_loader(cfg):
    oc = cfg.get("owners") or {}
    if not oc.get("enabled", True):
        return None

    def load():
        url = None
        if oc.get("page"):
            try:
                url = find_register_url(_fetch(oc["page"], cfg["app_name"]).decode("utf-8", "ignore"))
            except OSError:
                url = None
        url = url or oc.get("url")
        if not url:
            return {}
        owners = parse_register(_fetch(url, cfg["app_name"]))
        return {ref: tidy_owner(o) for ref, o in owners.items()}

    return load
