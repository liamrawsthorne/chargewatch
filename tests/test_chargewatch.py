import gzip
import io
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cw import config  # noqa: E402
from cw.collector import Collector  # noqa: E402
from cw.councils import Councils  # noqa: E402
from cw.owners import find_register_url, parse_register  # noqa: E402
from cw.published import area_name, find_latest, month_of, parse_report, parse_summary  # noqa: E402
from cw.sources import Recorder, ReplaySource, parse_ocpi  # noqa: E402
from cw.stats import DAY, build_state, charger_state, site_state  # noqa: E402
from cw.store import Store  # noqa: E402
from cw.tracker import Tracker  # noqa: E402

MIN = 60_000
T0 = 1_797_000_000_000  # 11 Dec 2026


def location(loc_id, evses, lat=55.8537, lon=-4.2617, name="Centre Street, Glasgow"):
    return {
        "id": loc_id, "name": name, "address": "101 Centre Street", "city": "Glasgow", "postal_code": "G5 8DU",
        "coordinates": {"latitude": str(lat), "longitude": str(lon)}, "publish": True,
        "evses": evses,
    }


def evse(uid, status, ref="52118", kw=22, updated="2026-12-11T00:04:41"):
    return {
        "uid": uid, "evse_id": f"GB*CPS*E{uid}", "physical_reference": ref, "status": status,
        "last_updated": updated,
        "connectors": [{"standard": "IEC_62196_T2", "max_electric_power": kw * 1000}],
    }


def rows(*statuses, ref="52118", updated="2026-12-11T00:04:41"):
    """One charger with one socket per status given."""
    payload = {"data": [location(1, [evse(f"{ref}_{i + 1}", s, ref=ref, updated=updated)
                                     for i, s in enumerate(statuses)])]}
    return parse_ocpi(payload, "cps")


def iso(ms):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def network(statuses, updated=None, updated_for=None):
    """A network of single-socket chargers, one per status, each at its own site."""
    updated = updated or iso(T0 - DAY)
    out = []
    for i, s in enumerate(statuses):
        ref = str(50000 + i)
        e = evse(f"{ref}_1", s, ref=ref, updated=(updated_for or {}).get(i, updated))
        out.append(location(i + 1, [e], lat=55.85 + i * 1e-4))
    return parse_ocpi({"data": out}, "cps")


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.cfg = config.load(None)
        self.cfg["database"] = os.path.join(self.dir.name, "t.db")
        self.store = Store(self.cfg["database"])
        self.tracker = Tracker(self.store, self.cfg)

    def tearDown(self):
        self.store.conn.close()
        self.dir.cleanup()

    def poll(self, t, data):
        n = self.tracker.process("cps", data, t)
        self.store.set_meta(data_clock_ms=t, first_data_ms=self.store.get_meta("first_data_ms") or t)
        return n

    def runs(self, uid):
        return self.store.conn.execute(
            "SELECT status, start_ms, end_ms, open FROM runs WHERE uid = ? ORDER BY start_ms", (uid,)).fetchall()


class ParseTests(unittest.TestCase):
    def test_parse_basic(self):
        r = rows("AVAILABLE")[0]
        self.assertEqual(r["uid"], "cps:52118_1")
        self.assertEqual(r["ref"], "52118")
        self.assertEqual(r["kw"], 22.0)
        self.assertEqual(r["plugs"], "Type 2")
        self.assertEqual(r["status"], "AVAILABLE")

    def test_out_of_order_spelling_is_normalised(self):
        self.assertEqual(rows("OUT_OF_ORDER")[0]["status"], "OUTOFORDER")

    def test_power_falls_back_to_charge_rate(self):
        e = evse("x", "AVAILABLE")
        e["connectors"] = [{"standard": "IEC_62196_T2_COMBO", "max_charge_rate": 50}]
        r = parse_ocpi({"data": [location(1, [e])]}, "cps")[0]
        self.assertEqual(r["kw"], 50.0)
        self.assertEqual(r["plugs"], "CCS")

    def test_scotland_filter(self):
        payload = {"data": [
            location(1, [evse("a", "AVAILABLE")]),                                   # Glasgow
            location(2, [evse("b", "AVAILABLE")], lat=54.6, lon=-5.93, name="Belfast"),
            location(3, [evse("c", "AVAILABLE")], lat=54.89, lon=-2.93, name="Carlisle"),
            location(4, [evse("d", "AVAILABLE")], lat=60.15, lon=-1.15, name="Lerwick"),
        ]}
        names = {r["site"] for r in parse_ocpi(payload, "x", "scotland")}
        self.assertEqual(names, {"Centre Street, Glasgow", "Lerwick"})
        self.assertEqual(len(parse_ocpi(payload, "x", None)), 4)


class TrackerTests(Base):
    def test_status_change_splits_runs(self):
        self.poll(T0, rows("AVAILABLE"))
        self.poll(T0 + 10 * MIN, rows("AVAILABLE"))
        self.assertEqual(self.poll(T0 + 20 * MIN, rows("INOPERATIVE")), 1)
        self.poll(T0 + 30 * MIN, rows("INOPERATIVE"))
        self.assertEqual(self.runs("cps:52118_1"), [
            ("AVAILABLE", T0, T0 + 20 * MIN, 0),
            ("INOPERATIVE", T0 + 20 * MIN, T0 + 30 * MIN, 1),
        ])
        since = self.store.conn.execute("SELECT status_since_ms FROM sockets").fetchone()[0]
        self.assertEqual(since, T0 + 20 * MIN)

    def test_gap_is_not_counted(self):
        self.poll(T0, rows("AVAILABLE"))
        self.poll(T0 + 10 * MIN, rows("AVAILABLE"))
        self.poll(T0 + 5 * 60 * MIN, rows("AVAILABLE"))  # collector was off for hours
        self.assertEqual(self.runs("cps:52118_1"), [
            ("AVAILABLE", T0, T0 + 10 * MIN, 0),
            ("AVAILABLE", T0 + 5 * 60 * MIN, T0 + 5 * 60 * MIN, 1),
        ])

    def test_socket_dropping_out_of_feed(self):
        self.poll(T0, rows("AVAILABLE", "AVAILABLE"))
        self.poll(T0 + 10 * MIN, rows("AVAILABLE"))
        present = dict(self.store.conn.execute("SELECT uid, present FROM sockets"))
        self.assertEqual(present, {"cps:52118_1": 1, "cps:52118_2": 0})
        self.assertEqual(self.runs("cps:52118_2")[-1][3], 0)

    def test_restart_keeps_open_runs(self):
        self.poll(T0, rows("CHARGING"))
        tracker2 = Tracker(self.store, self.cfg)
        tracker2.process("cps", rows("CHARGING"), T0 + 10 * MIN)
        self.assertEqual(self.runs("cps:52118_1"), [("CHARGING", T0, T0 + 10 * MIN, 1)])

    def test_old_snapshot_ignored(self):
        self.poll(T0 + 10 * MIN, rows("AVAILABLE"))
        self.assertEqual(self.poll(T0, rows("INOPERATIVE")), 0)


class FeedOutageTests(Base):
    """The feed failing must not look like the chargers failing."""

    def setUp(self):
        super().setUp()
        # 300 chargers: 250 available, 20 charging, 10 out of order, 20 long silent.
        self.base = ["AVAILABLE"] * 250 + ["CHARGING"] * 20 + ["OUTOFORDER"] * 10 + ["UNKNOWN"] * 20
        self.old = {i: "2025-10-01T09:00:00" for i in range(280, 300)}

    def poll(self, statuses, t, **kw):
        kw.setdefault("updated_for", self.old)
        changed = self.tracker.process("cps", network(statuses, **kw), t)
        self.store.set_meta(data_clock_ms=t, first_data_ms=self.store.get_meta("first_data_ms") or t)
        return changed

    def outage(self):
        return self.store.conn.execute(
            "SELECT start_ms, start_exact, frozen, wiped_ms, end_ms FROM outages ORDER BY id DESC").fetchone()

    def test_wipe_keeps_last_known_status_and_leaves_the_time_out(self):
        self.poll(self.base, T0)
        moved = list(self.base); moved[0] = "CHARGING"
        self.poll(moved, T0 + 15 * MIN)
        wipe_at = T0 + 22 * MIN
        wiped = ["UNKNOWN"] * 300
        self.assertEqual(self.poll(wiped, T0 + 30 * MIN, updated=iso(wipe_at)), 0)
        start, exact, frozen, wiped_ms, end = self.outage()
        self.assertEqual((start, exact, frozen, end), (wipe_at, 1, 0, None))
        # Nothing was recorded for the wipe, and statuses are the last real ones.
        self.assertEqual(self.store.conn.execute("SELECT COUNT(*) FROM changes WHERE t_ms > ?", (wipe_at,)).fetchone()[0], 0)
        state = build_state(self.store.conn, self.cfg, "24h")
        self.assertEqual(state["now"]["working"], 270)
        self.assertEqual(state["now"]["broken"], 10)
        self.assertEqual(state["feed_outage"]["start_ms"], wipe_at)
        self.assertEqual(state["as_of_ms"], wipe_at)
        # Runs were still going, so they stretch to the wipe and stop there.
        self.assertEqual(self.store.conn.execute("SELECT MAX(end_ms) FROM runs").fetchone()[0], wipe_at)

        # More polls during the outage change nothing.
        self.poll(wiped, T0 + 45 * MIN, updated=iso(wipe_at))
        self.assertIsNone(self.outage()[4])

        # The feed comes back, with one charger now out of order.
        back = list(moved); back[1] = "OUTOFORDER"
        back_at = T0 + 90 * MIN
        changed = self.poll(back, back_at, updated=iso(wipe_at), updated_for={})
        self.assertEqual(changed, 1)
        self.assertEqual(self.outage()[4], back_at)
        state = build_state(self.store.conn, self.cfg, "24h")
        self.assertIsNone(state["feed_outage"])
        self.assertEqual(state["now"]["broken"], 11)
        # The outage counts for nothing: 22 minutes before it, none during it, none after yet.
        self.assertEqual(state["period"]["socket_hours"], round(280 * 22 / 60))
        # The long-silent chargers keep their real last-heard time, not the wipe's.
        heard = self.store.conn.execute("SELECT MAX(updated_ms) FROM sockets WHERE status = 'UNKNOWN'").fetchone()[0]
        self.assertLess(heard, T0 - 30 * DAY)

    def test_frozen_feed_is_caught_and_cut_back_to_its_last_change(self):
        self.poll(self.base, T0)
        moved = list(self.base); moved[0] = "CHARGING"
        self.poll(moved, T0 + 15 * MIN)
        t = T0 + 15 * MIN
        while self.outage() is None and t < T0 + 6 * 60 * MIN:
            t += 15 * MIN
            self.poll(moved, t)
        start, exact, frozen, wiped_ms, end = self.outage()
        self.assertEqual((start, exact, frozen, wiped_ms, end), (T0 + 15 * MIN, 0, 1, None, None))
        self.assertGreaterEqual(t - start, 120 * MIN)
        # Only the 15 live minutes count.
        state = build_state(self.store.conn, self.cfg, "24h")
        self.assertEqual(state["period"]["socket_hours"], round(280 * 15 / 60))
        self.assertEqual(state["feed_outage"]["frozen"], True)

        # Statuses move again: the outage ends there.
        moved[2] = "CHARGING"
        self.poll(moved, t + 15 * MIN)
        self.assertEqual(self.outage()[4], t + 15 * MIN)

    def test_quiet_spell_shorter_than_the_limit_is_not_an_outage(self):
        for i in range(8):   # 105 minutes with no change
            self.poll(self.base, T0 + i * 15 * MIN)
        self.assertIsNone(self.outage())

    def test_wipe_after_a_long_still_spell_dates_from_the_last_change(self):
        self.poll(self.base, T0)
        for i in range(1, 6):   # 75 minutes without a change, then the wipe
            self.poll(self.base, T0 + i * 15 * MIN)
        self.poll(["UNKNOWN"] * 300, T0 + 90 * MIN, updated=iso(T0 + 85 * MIN))
        start, exact, frozen, wiped_ms, end = self.outage()
        self.assertEqual((start, exact, frozen, wiped_ms), (T0, 0, 1, T0 + 85 * MIN))

    def test_charger_page_carries_the_outage(self):
        from cw import chargers
        self.poll(self.base, T0)
        self.poll(["UNKNOWN"] * 300, T0 + 15 * MIN, updated=iso(T0 + 10 * MIN))
        d = chargers.build(self.store.conn, self.cfg)
        c = d["cps-50000"]
        self.assertEqual(c["state"], "working")
        self.assertEqual(c["feed_outage"]["start_ms"], T0 + 10 * MIN)


class WatchdogTests(Base):
    """Is each operator's feed live, frozen, reset or down, and how often do its sockets work?"""

    def setUp(self):
        super().setUp()
        from cw import watchdog
        self.w = watchdog
        self.dog = watchdog.Watchdog(self.store)
        self.reg = {"feeds": [{"id": "op", "operator": "Op", "url": "x", "format": "ocpi"}], "closed": []}

    def locs(self, statuses, updated="2026-12-11T09:00:00Z"):
        return [{"id": str(i), "evses": [{"uid": f"e{i}", "status": s, "last_updated": updated}]}
                for i, s in enumerate(statuses)]

    def look(self, statuses, t, ok=True, **kw):
        if not ok:
            return self.dog.check("op", t, {"ok": False, "error": "HTTP 503", "http": 503})
        counts, rows = self.w.summarise(self.locs(statuses, **kw))
        self.dog.check("op", t, {"ok": True, "http": 200, "ms": 500, "bytes": 1000, "pages": 1}, counts, rows)

    def outages(self):
        return self.store.conn.execute("SELECT kind, start_ms, end_ms FROM watch_outages ORDER BY id").fetchall()

    def test_summary_counts_and_odd_status_words(self):
        counts, _ = self.w.summarise(self.locs(["AVAILABLE", "CHARGING", "WORKING", "FAULTED", "UNKNOWN", "REMOVED"]))
        self.assertEqual((counts["evses"], counts["working"], counts["in_use"], counts["broken"], counts["dark"]), (5, 3, 1, 1, 1))
        self.assertEqual(counts["nonstandard"], {"WORKING": 1, "FAULTED": 1})

    def test_busy_feed_frozen_after_two_hours_and_back(self):
        base = ["AVAILABLE"] * 150 + ["CHARGING"] * 30 + ["OUTOFORDER"] * 20
        self.look(base, T0)
        moved = list(base); moved[0] = "CHARGING"
        self.look(moved, T0 + 15 * MIN)
        t = T0 + 15 * MIN
        while not self.outages():
            t += 15 * MIN
            self.look(moved, t)
        self.assertEqual(self.outages()[0][:2], ("frozen", T0 + 15 * MIN))
        self.assertGreaterEqual(t - (T0 + 15 * MIN), 120 * MIN)
        moved[1] = "CHARGING"
        self.look(moved, t + 15 * MIN)
        self.assertEqual(self.outages()[0][2], t + 15 * MIN)
        d = self.w.build_watchdog(self.store.conn, now=t + 30 * MIN, registry=self.reg)["feeds"][0]
        # Only the live quarter-hours count towards how often sockets work.
        self.assertAlmostEqual(d["windows"]["24h"]["working"], 180 / 200, places=3)
        self.assertLess(d["windows"]["24h"]["live_share"], 0.3)

    def test_quiet_feed_gets_a_day_before_it_counts_as_frozen(self):
        base = ["WORKING"] * 190 + ["FAULTED"] * 10
        for i in range(12):   # three hours, nothing changing, nothing in use
            self.look(base, T0 + i * 15 * MIN)
        self.assertEqual(self.outages(), [])

    def test_down_then_back(self):
        base = ["AVAILABLE"] * 200
        self.look(base, T0)
        self.look(base, T0 + 15 * MIN, ok=False)
        self.look(base, T0 + 30 * MIN, ok=False)
        self.look(base, T0 + 45 * MIN)
        self.assertEqual(self.outages(), [("down", T0 + 15 * MIN, T0 + 45 * MIN)])
        d = self.w.build_watchdog(self.store.conn, now=T0 + 60 * MIN, registry=self.reg)["feeds"][0]
        self.assertAlmostEqual(d["windows"]["24h"]["live_share"], 30 / 60, places=3)

    def test_map_copy_of_a_network(self):
        locs = [
            {"id": "a", "name": "Car park", "address": "1 High St, ", "city": "Leeds", "postal_code": "LS1 1AA",
             "coordinates": {"latitude": "53.8", "longitude": "-1.55"},
             "evses": [{"uid": "1", "evse_id": "GB*X*E1", "status": "AVAILABLE",
                        "connectors": [{"standard": "IEC_62196_T2", "max_electric_power": 7000}]},
                       {"uid": "2", "status": "PLANNED"}]},
            {"id": "b", "name": "Abroad", "coordinates": {"latitude": "48.8", "longitude": "2.3"},
             "evses": [{"uid": "3", "status": "AVAILABLE"}]},
            {"id": "c", "name": "Nowhere", "coordinates": {}, "evses": [{"uid": "4", "status": "AVAILABLE"}]},
        ]
        sites = self.w.map_sites(locs)
        self.assertEqual(len(sites), 1)
        s = sites[0]
        self.assertEqual((s["id"], s["a"]), ("a", "1 High St, Leeds, LS1 1AA"))
        self.assertEqual(s["e"], [["GB*X*E1", "AVAILABLE", 7.0, ["Type 2"]]])

    def test_reset_seen_on_the_first_look(self):
        self.look(["UNKNOWN"] * 196 + ["AVAILABLE"] * 4, T0, updated="2026-12-12T00:03:00Z")
        self.assertEqual(self.outages()[0][0], "reset")
        d = self.w.build_watchdog(self.store.conn, now=T0 + 15 * MIN, registry=self.reg)["feeds"][0]
        self.assertEqual(d["state"], "reset")
        self.assertIsNone(d["windows"]["24h"]["working"])


class StateTests(Base):
    def test_charger_and_site_states(self):
        self.assertEqual(charger_state(["working", "working"]), "working")
        self.assertEqual(charger_state(["working", "broken"]), "partial")
        self.assertEqual(charger_state(["broken", "dark"]), "broken")
        self.assertEqual(charger_state(["dark"]), "dark")
        self.assertEqual(charger_state([]), "silent")
        self.assertEqual(site_state(["working", "silent"]), "working")
        self.assertEqual(site_state(["working", "broken"]), "mixed")
        self.assertEqual(site_state(["broken", "dark"]), "down")
        self.assertEqual(site_state(["silent"]), "silent")

    def test_shares_and_regulations_figure(self):
        # One socket working the whole time, one with no signal the whole time.
        self.poll(T0, rows("AVAILABLE", "UNKNOWN"))
        self.poll(T0 + 30 * MIN, rows("AVAILABLE", "UNKNOWN"))
        d = build_state(self.store.conn, self.cfg, "24h")
        self.assertEqual(d["now"]["chargers"], 1)
        self.assertEqual(d["now"]["partial"], 1)
        self.assertAlmostEqual(d["period"]["working"], 0.5)
        self.assertAlmostEqual(d["period"]["dark"], 0.5)
        self.assertAlmostEqual(d["period"]["as_regulations_count_it"], 1.0)

    def test_long_silent_charger_is_gone_quiet(self):
        months_ago = "2026-03-01T00:00:00"
        data = rows("UNKNOWN", "UNKNOWN", ref="60001", updated=months_ago) + rows("AVAILABLE", ref="52118")
        self.poll(T0, data)
        self.poll(T0 + 10 * MIN, data)
        d = build_state(self.store.conn, self.cfg, "7d")
        self.assertEqual(d["now"]["chargers"], 1)
        self.assertEqual(d["now"]["silent_chargers"], 1)
        self.assertEqual(d["gone_quiet"]["chargers"], 1)
        # A charger that only just stopped reporting is "no signal", not gone quiet.
        data = rows("UNKNOWN", ref="60002", updated="2026-12-11T00:00:00")
        self.poll(T0 + 20 * MIN, data)
        d = build_state(self.store.conn, self.cfg, "7d")
        self.assertEqual(d["now"]["dark"], 1)

    def test_out_of_order_since(self):
        self.poll(T0, rows("AVAILABLE"))
        self.poll(T0 + 10 * MIN, rows("OUTOFORDER"))
        self.poll(T0 + 20 * MIN, rows("OUTOFORDER"))
        d = build_state(self.store.conn, self.cfg, "24h")
        self.assertEqual(d["out_of_action_total"], 1)
        item = d["out_of_action"][0]
        self.assertEqual(item["since"], T0 + 10 * MIN)
        self.assertTrue(item["known"])
        self.assertEqual(item["area"], "Glasgow")


class RecorderTests(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "rec.jsonl.gz")
            rec = Recorder(path)
            rec.owners({"52118": "Glasgow City Council"}, T0 - 1)
            rec.evses("cps", rows("AVAILABLE", "AVAILABLE"), T0)
            rec.evses("cps", rows("AVAILABLE", "CHARGING"), T0 + 10 * MIN)
            rec.evses("cps", rows("AVAILABLE"), T0 + 20 * MIN)
            rec.fh.close()
            with gzip.open(path, "rt") as fh:
                kinds = [json.loads(line)["kind"] for line in fh]
            self.assertEqual(kinds, ["owners", "full", "diff", "diff"])
            events = list(ReplaySource(path).events(threading.Event()))
            self.assertEqual(events[0][0], "owners")
            self.assertEqual([r["status"] for r in events[2][2]], ["AVAILABLE", "CHARGING"])
            self.assertEqual(len(events[3][2]), 1)

    def test_replay_through_collector(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "rec.jsonl")
            rec = Recorder(path)
            for i, s in enumerate(["AVAILABLE", "CHARGING", "INOPERATIVE"]):
                rec.evses("cps", rows(s), T0 + i * 10 * MIN)
            rec.fh.close()
            cfg = config.load(None)
            cfg["database"] = os.path.join(d, "r.db")
            store = Store(cfg["database"])
            Collector(store, cfg, ReplaySource(path)).run(threading.Event())
            conn = sqlite3.connect(cfg["database"])
            changes = conn.execute("SELECT old, new FROM changes ORDER BY t_ms").fetchall()
            self.assertEqual(changes, [("AVAILABLE", "CHARGING"), ("CHARGING", "INOPERATIVE")])
            conn.close()
            store.conn.close()


def make_xlsx(rows_):
    """A minimal .xlsx with one sheet, for testing the readers."""
    strings = []

    def s(v):
        if v not in strings:
            strings.append(v)
        return strings.index(v)

    def col(i):
        return chr(65 + i)

    sheet_rows = []
    for r, row in enumerate(rows_, start=1):
        cells = "".join(
            f'<c r="{col(i)}{r}" t="s"><v>{s(v)}</v></c>' if isinstance(v, str)
            else f'<c r="{col(i)}{r}"><v>{v}</v></c>'
            for i, v in enumerate(row))
        sheet_rows.append(f'<row r="{r}">{cells}</row>')
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    rns = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook {ns} {rns}><sheets><sheet name="Device List" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="x"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet {ns}><sheetData>{"".join(sheet_rows)}</sheetData></worksheet>')
        z.writestr("xl/sharedStrings.xml", f'<sst {ns}>' + "".join(f"<si><t>{v}</t></si>" for v in strings) + "</sst>")
    return buf.getvalue()


class OwnerTests(unittest.TestCase):
    def test_parse_register(self):
        data = make_xlsx([
            ["Device Type", "COM ID", "CPID", "Site Location", "Host"],
            ["Post", 52868, 52868, "Inverurie", "Aberdeenshire Council"],
            ["Post", "APT51298", 51298, "Arbroath", "Angus Council"],
        ])
        owners = parse_register(data)
        self.assertEqual(owners["52868"], "Aberdeenshire Council")
        self.assertEqual(owners["51298"], "Angus Council")
        self.assertEqual(owners["APT51298"], "Angus Council")

    def test_newest_register_link(self):
        html = ('<a href="https://x.org/wp-content/uploads/2026/08/Asset-Register0826.xlsx">old</a>'
                '<a href="https://x.org/wp-content/uploads/2026/10/Asset-Register1026.xlsx">new</a>'
                '<a href="https://x.org/wp-content/uploads/2025/12/Asset-Register1225.xlsx">older</a>')
        self.assertTrue(find_register_url(html).endswith("Asset-Register1026.xlsx"))


class CouncilTests(unittest.TestCase):
    def test_lookup(self):
        c = Councils()
        self.assertEqual(c.lookup(55.8537, -4.2617), "Glasgow")
        self.assertEqual(c.lookup(55.9533, -3.1883), "Edinburgh")
        self.assertEqual(c.lookup(57.4778, -4.2247), "Highland")
        self.assertEqual(c.lookup(60.1530, -1.1490), "Shetland")
        # On the harbour edge, just off the simplified coastline.
        self.assertEqual(c.lookup(57.1440, -2.0750), "Aberdeen")


if __name__ == "__main__":
    unittest.main()


class PublishedTests(Base):
    def test_month_from_file_names(self):
        up = "https://chargeplacescotland.org/wp-content/uploads/"
        self.assertEqual(month_of(up + "2026/11/October-Network-Performance-Summary_Oct-26_.xlsx"), (2026, 10))
        self.assertEqual(month_of(up + "2026/10/September-Network-Performance-Summary.xlsx"), (2026, 9))
        self.assertEqual(month_of(up + "2026/10/Network-Performance-Summary-Aug-2026.xlsx"), (2026, 8))
        self.assertEqual(month_of(up + "2026/02/Network-Performance-Summary-December-2025.xlsx"), (2025, 12))

    def test_latest_summary_and_report(self):
        up = "https://chargeplacescotland.org/wp-content/uploads/"
        html = "".join(f'<a href="{up}{f}">x</a>' for f in [
            "2026/10/September-Network-Performance-Summary.xlsx",
            "2026/10/September-Charge-Point-Report.xlsx",
            "2026/11/October-Network-Performance-Summary_Oct-26_.xlsx",
            "2026/11/October-Network-Performance-Charge-Point-Report_Oct-26.xlsx",
            "2026/11/October-Network-Performance-Sessions_Oct-26a.xlsx",
        ])
        latest = find_latest(html)
        self.assertEqual((latest["year"], latest["month"]), (2026, 10))
        self.assertIn("Summary_Oct-26", latest["summary_url"])
        self.assertIn("Charge-Point-Report_Oct-26", latest["report_url"])

    def test_area_names(self):
        self.assertEqual(area_name("City of Edinburgh"), "Edinburgh")
        self.assertEqual(area_name("Comhairle Nan Eilean Siar"), "Western Isles")
        self.assertEqual(area_name("Perth & Kinross"), "Perth and Kinross")
        self.assertEqual(area_name("Glasgow City"), "Glasgow")
        self.assertEqual(area_name("Dumfries and Galloway"), "Dumfries and Galloway")
        self.assertEqual(area_name("Scottish Borders Council"), "Scottish Borders")

    def test_parse_spreadsheets(self):
        summary = parse_summary(make_xlsx([
            ["Local Authority Area", "Tickets Raised", "Power Drawn (kWh)", "Sessions", "Unit Count", "Average"],
            ["City of Edinburgh", 14, 29850.4, 1497, 14, 89.3887],
            ["Glasgow City", 30, 1000, 50, 200, 0.9941],
        ]))
        self.assertEqual(summary["Edinburgh"], {"uptime": 89.39, "chargers": 14})
        self.assertEqual(summary["Glasgow"]["uptime"], 99.41)
        report = parse_report(make_xlsx([
            ["CPID", "Reliability (%)", "Local Authority", "Host / Owner", "Manufacturer"],
            ["51453", 100, "Dundee", "Hillcrest Homes", "SWARCO"],
            ["53223", 0.9547, "Angus", "Angus Council", "SWARCO"],
        ]))
        self.assertEqual(report, {"51453": 100.0, "53223": 0.95})

    def test_comparison_flags_silent_chargers_rated_highly(self):
        october = 1_790_812_800_000  # 1 Oct 2026
        self.store.set_meta(published={
            "label": "October 2026", "month_start_ms": october, "summary_url": "s", "report_url": "r",
            "areas": {"Glasgow": {"uptime": 99.4, "chargers": 2}},
            "chargers": {"60001": 100.0, "52118": 100.0},
        })
        data = rows("UNKNOWN", ref="60001", updated="2026-02-10T00:00:00") + rows("AVAILABLE", ref="52118")
        self.poll(T0, data)
        self.poll(T0 + 10 * MIN, data)
        d = build_state(self.store.conn, self.cfg, "7d")
        c = d["comparison"]
        self.assertEqual(c["label"], "October 2026")
        self.assertEqual(c["silent_rated_total"], 1)
        self.assertEqual(c["silent_rated"][0]["ref"], "60001")
        glasgow = next(a for a in d["areas"] if a["area"] == "Glasgow")
        self.assertEqual(glasgow["published"], 99.4)
        self.assertEqual(glasgow["rel"], 1.0)


class HostedTests(Base):
    def test_export_writes_static_site(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "chargewatch_cli", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "chargewatch.py"))
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        self.poll(T0, rows("AVAILABLE"))
        self.poll(T0 + 10 * MIN, rows("CHARGING"))
        self.store.set_meta(schedule_minutes=15)
        out = os.path.join(self.dir.name, "site")
        cli.cmd_export(self.cfg, out)
        for name in ("index.html", "app.js", "style.css", "charger.html", "charger.js", ".nojekyll",
                     "api/state-24h.json", "api/state-7d.json", "api/state-30d.json",
                     "api/charger/cps-52118.json", "feeds/charger/cps-52118.xml", "feeds/out-of-order.xml"):
            self.assertTrue(os.path.exists(os.path.join(out, name)), name)
        with open(os.path.join(out, "api", "state-7d.json")) as fh:
            state = json.load(fh)
        self.assertEqual(state["schedule_minutes"], 15)
        self.assertEqual(state["now"]["working"], 1)
        self.assertTrue(state["official_history"])
        # Page files carry a version so browsers never pair a new page with an old script.
        with open(os.path.join(out, "index.html")) as fh:
            page = fh.read()
        self.assertRegex(page, r'href="style\.css\?v=[0-9a-f]{10}"')
        self.assertRegex(page, r'src="app\.js\?v=[0-9a-f]{10}"')
        self.assertIn("leaflet.min.js\"", page)   # outside links left alone
        with open(os.path.join(out, "charger.html")) as fh:
            self.assertRegex(fh.read(), r'src="charger\.js\?v=[0-9a-f]{10}"')
        # The favourites page and the widget script ship with the site.
        with open(os.path.join(out, "mine.html")) as fh:
            self.assertRegex(fh.read(), r'src="mine\.js\?v=[0-9a-f]{10}"')
        with open(os.path.join(out, "chargewatch-widget.js")) as fh:
            self.assertIn('const FAVOURITES = "__FAVOURITES__";', fh.read())

    def test_one_shot_source_stops_after_one_round(self):
        from cw.sources import FeedSource

        class Fake(FeedSource):
            def get(self, feed):
                return {"data": [location(1, [evse("52118_1", "AVAILABLE")])]}

        cfg = dict(self.cfg, feeds=[{"id": "cps", "name": "Test", "url": "x"}])
        events = list(Fake(cfg, once=True).events(threading.Event()))
        self.assertEqual([e[0] for e in events], ["evses"])


class ChargerPageTests(Base):
    def build_history(self):
        # Two days: working, then out of order for the last 26 hours.
        t = T0
        for _ in range(4 * 22):           # 22 hours of 15-minute polls
            self.poll(t, rows("AVAILABLE", "CHARGING"))
            t += 15 * MIN
        for _ in range(4 * 26):
            self.poll(t, rows("INOPERATIVE", "INOPERATIVE"))
            t += 15 * MIN
        self.store.set_meta(first_data_ms=T0)
        return t - 15 * MIN

    def test_details_and_feeds(self):
        from cw import chargers, feeds
        self.cfg["max_gap_minutes"] = 90
        end = self.build_history()
        d = chargers.build(self.store.conn, self.cfg)["cps-52118"]
        self.assertEqual(d["state"], "broken")
        self.assertTrue(d["down_known"])
        self.assertEqual(d["rel"]["24h"], 0.0)
        self.assertAlmostEqual(d["rel"]["7d"], 22 / 48, places=1)
        self.assertEqual([e["state"] for e in d["events"]], ["broken"])
        self.assertEqual(d["plugs"], {"Type 2": 2})
        self.assertEqual(d["area"], "Glasgow")
        self.assertEqual(len(d["hours"]["w"]), len(d["hours"]["b"]))
        self.assertEqual(d["hours"]["b"][-2], 100)
        self.assertEqual(d["now_ms"], end)

        feed = feeds.out_of_order({"cps-52118": d}, "https://example.org/cw/")
        self.assertIn("<entry>", feed)
        self.assertIn("charger.html?id=cps-52118", feed)
        one = feeds.charger(d, "https://example.org/cw/")
        self.assertIn("Out of order", one)
        import xml.dom.minidom
        xml.dom.minidom.parseString(feed)
        xml.dom.minidom.parseString(one)

    def test_short_outage_not_in_feed(self):
        from cw import chargers, feeds
        self.poll(T0, rows("AVAILABLE"))
        self.poll(T0 + 10 * MIN, rows("INOPERATIVE"))
        details = chargers.build(self.store.conn, self.cfg)
        self.assertNotIn("<entry>", feeds.out_of_order(details, "https://example.org/"))

    def test_ids_are_file_safe(self):
        from cw.chargers_ids import charger_id
        self.assertEqual(charger_id("cps", "M5004375-3"), "cps-M5004375-3")
        self.assertEqual(charger_id("cps", "A/B C"), "cps-A_B_C")
