#!/usr/bin/env python3
"""Chargewatch: how often Scotland's public EV chargers actually work.

  python3 chargewatch.py                     collect live charger status and open the map page
  python3 chargewatch.py collect             collect only (no web page)
  python3 chargewatch.py serve               web page only, from the data already collected
  python3 chargewatch.py replay FILE         rebuild everything from a recording, then serve it
  python3 chargewatch.py record FILE         collect live and also save what the feeds return to FILE
  python3 chargewatch.py check               test the connection to each feed
  python3 chargewatch.py poll                poll every feed once and stop (for scheduled jobs)
  python3 chargewatch.py export DIR          write the map page and its data as static files to DIR

Add --config path/to/config.json to use other settings.
"""

import argparse
import json
import logging
import os
import shutil
import signal
import sqlite3
import sys
import threading
import time
import webbrowser
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from cw import config as config_mod  # noqa: E402
from cw.collector import Collector  # noqa: E402
from cw.owners import make_loader  # noqa: E402
from cw.published import make_loader as make_published_loader  # noqa: E402
from cw.server import serve  # noqa: E402
from cw.sources import FeedSource, Recorder, ReplaySource, bucket, parse_ocpi  # noqa: E402
from cw.store import Store  # noqa: E402


def start_web(cfg, open_browser):
    try:
        httpd = serve(cfg)
    except OSError as e:
        sys.exit(f"Couldn't open the map page on port {cfg['port']} ({e.strerror}). "
                 "Another copy may be running: stop it, or change \"port\" in config.json.")
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://{cfg['host']}:{cfg['port']}/"
    print(f"Map page: {url}")
    if open_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    return httpd


def cmd_check(cfg):
    src = FeedSource(cfg)
    ok = True
    for feed in cfg["feeds"]:
        print(f"Asking {feed['name']} for its chargers...")
        try:
            started = time.time()
            rows = parse_ocpi(src.get(feed), feed["id"], cfg.get("area"))
        except RuntimeError as e:
            ok = False
            print(f"  Failed: {e}")
            continue
        n = Counter(bucket(r["status"]) for r in rows)
        print(f"  OK in {time.time() - started:.0f} s: {len(rows)} sockets at "
              f"{len({r['loc'] for r in rows})} sites. Working {n['working']}, out of order {n['broken']}, "
              f"no signal {n['dark']}.")
    loader = make_loader(cfg)
    if loader:
        print("Fetching the ChargePlace Scotland asset register for charger owners...")
        try:
            owners = loader()
            print(f"  OK: owners for {len(owners)} chargers.")
        except Exception as e:  # noqa: BLE001
            print(f"  Failed: {e}. The map still works, without owner names.")
    published = make_published_loader(cfg)
    if published:
        print("Fetching ChargePlace Scotland's latest published reliability figures...")
        try:
            pub = published()
            print(f"  OK: {pub['label']}, {len(pub['areas'])} council areas and {len(pub['chargers'])} chargers.")
        except Exception as e:  # noqa: BLE001
            print(f"  Failed: {e}. The map still works, without the comparison.")
    if not ok:
        sys.exit(1)


DAY_MS = 24 * 3600 * 1000


def cmd_poll(cfg, store):
    """One poll of every feed, for a scheduled job. Owners and published figures are
    refreshed when they're more than a day old."""
    now = int(time.time() * 1000)
    owners = make_loader(cfg) if now - (store.get_meta("owners_loaded_ms") or 0) > DAY_MS else None
    published = make_published_loader(cfg) if now - (store.get_meta("published_loaded_ms") or 0) > DAY_MS else None
    source = FeedSource(cfg, None, owners, published, once=True)
    source.name = "scheduled checks"
    stop = threading.Event()
    Collector(store, cfg, source).run(stop)
    store.set_meta(collector_running=False, schedule_minutes=cfg["poll_minutes"])
    if published and store.get_meta("published"):
        store.set_meta(published_loaded_ms=now)
    print(f"Polled at {time.strftime('%H:%M:%S')}. Data clock: {store.get_meta('data_clock_ms')}")


def stamp_assets(folder):
    """Give each local CSS and JS link a version from the file's contents.

    Static hosts tell browsers to keep files for a while (GitHub Pages: ten
    minutes), so after an update a phone could pair a new page with an old
    script. A changed file gets a new address, so it is always fetched fresh.
    """
    import hashlib, re
    versions = {}
    for name in os.listdir(folder):
        if name.endswith((".css", ".js")):
            with open(os.path.join(folder, name), "rb") as f:
                versions[name] = hashlib.sha256(f.read()).hexdigest()[:10]
    for name in os.listdir(folder):
        if not name.endswith(".html"):
            continue
        path = os.path.join(folder, name)
        with open(path, encoding="utf-8") as f:
            html = f.read()
        html = re.sub(r'(href|src)="([\w.-]+\.(?:css|js))"',
                      lambda m: f'{m.group(1)}="{m.group(2)}?v={versions[m.group(2)]}"' if m.group(2) in versions else m.group(0),
                      html)
        with open(path, "w", encoding="utf-8") as f:
            f.write(html)


def cmd_export(cfg, folder):
    """The map page and its data as plain files, for any static host such as GitHub Pages."""
    from cw.stats import build_state
    from cw.server import WEB_DIR
    os.makedirs(os.path.join(folder, "api"), exist_ok=True)
    for name in os.listdir(WEB_DIR):
        src = os.path.join(WEB_DIR, name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(folder, name))
    stamp_assets(folder)
    from cw import chargers as chargers_mod, feeds
    os.makedirs(os.path.join(folder, "api", "charger"), exist_ok=True)
    os.makedirs(os.path.join(folder, "feeds", "charger"), exist_ok=True)
    conn = sqlite3.connect(f"file:{cfg['database']}?mode=ro", uri=True)
    try:
        for window in ("24h", "7d", "30d"):
            state = build_state(conn, cfg, window)
            with open(os.path.join(folder, "api", f"state-{window}.json"), "w", encoding="utf-8") as fh:
                json.dump(state, fh, separators=(",", ":"))
        details = chargers_mod.build(conn, cfg)
        from cw.watchdog import build_watchdog, network_files
        with open(os.path.join(folder, "api", "watchdog.json"), "w", encoding="utf-8") as fh:
            json.dump(build_watchdog(conn), fh, separators=(",", ":"))
        for feed_id, data in network_files(conn).items():
            with open(os.path.join(folder, "api", f"network-{feed_id}.json"), "w", encoding="utf-8") as fh:
                json.dump(data, fh, separators=(",", ":"))
    finally:
        conn.close()
    site = cfg.get("site_url") or ""
    for cid, d in details.items():
        with open(os.path.join(folder, "api", "charger", f"{cid}.json"), "w", encoding="utf-8") as fh:
            json.dump(d, fh, separators=(",", ":"))
        with open(os.path.join(folder, "feeds", "charger", f"{cid}.xml"), "w", encoding="utf-8") as fh:
            fh.write(feeds.charger(d, site))
    with open(os.path.join(folder, "feeds", "out-of-order.xml"), "w", encoding="utf-8") as fh:
        fh.write(feeds.out_of_order(details, site))
    with open(os.path.join(folder, ".nojekyll"), "w") as fh:
        fh.write("")
    print(f"Wrote the site to {folder}: {len(details)} charger pages and feeds")


def main():
    parser = argparse.ArgumentParser(description="Track how often public EV chargers actually work.")
    parser.add_argument("command", nargs="?", default="run",
                        choices=["run", "collect", "serve", "replay", "record", "check", "poll", "export", "watch"])
    parser.add_argument("file", nargs="?", help="recording file for replay or record, or the folder for export")
    parser.add_argument("--config", default=os.path.join(HERE, "config.json"))
    parser.add_argument("--speed", type=float, default=0, help="replay speed (0 = as fast as possible)")
    parser.add_argument("--no-browser", action="store_true", help="don't open the map page automatically")
    parser.add_argument("--db", help="use this database file instead of the one in config.json")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    cfg = config_mod.load(args.config)
    if args.db:
        cfg["database"] = os.path.abspath(args.db)

    if args.command == "check":
        cmd_check(cfg)
        return

    if args.command == "export":
        if not args.file:
            sys.exit("Give a folder to write the site to, for example: python3 chargewatch.py export site")
        cmd_export(cfg, args.file)
        return

    if args.command == "watch":
        # One look at every UK operator's open data feed, for the watchdog page.
        from cw.watchdog import run_checks
        try:
            run_checks(Store(cfg["database"]), cfg)
        except Exception as e:  # one bad feed must never stop the site updating
            print(f"Watchdog check failed: {e}")
        return
    if args.command == "poll":
        cmd_poll(cfg, Store(cfg["database"]))
        return

    if args.command == "replay":
        if not args.file:
            sys.exit("Give the recording to replay, for example: python3 chargewatch.py replay sample/chargeplace-scotland-2026-12-11.jsonl.gz")
        if not args.db:
            cfg["database"] = os.path.join(HERE, "replay.db")
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(cfg["database"] + suffix):
                os.remove(cfg["database"] + suffix)

    if args.command == "record" and not args.file:
        sys.exit("Give a file to record into, for example: python3 chargewatch.py record my-recording.jsonl.gz")

    store = Store(cfg["database"])
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())

    httpd = None
    if args.command in ("run", "serve", "record", "replay"):
        httpd = start_web(cfg, open_browser=not args.no_browser and args.command != "replay")

    if args.command == "serve":
        print("Showing the data already collected. Press Ctrl+C to stop.")
        while not stop.is_set():
            stop.wait(1)
    elif args.command == "replay":
        started = time.time()
        Collector(store, cfg, ReplaySource(args.file, args.speed)).run(stop)
        print(f"Replay finished in {time.time() - started:.1f} s. The map page shows the result. Press Ctrl+C to stop.")
        if not args.no_browser:
            webbrowser.open(f"http://{cfg['host']}:{cfg['port']}/")
        while not stop.is_set():
            stop.wait(1)
    else:
        recorder = Recorder(args.file) if args.command == "record" else None
        source = FeedSource(cfg, recorder, make_loader(cfg), make_published_loader(cfg))
        print(f"Collecting live charger status every {cfg['poll_minutes']} minutes. Press Ctrl+C to stop.")
        Collector(store, cfg, source).run(stop)

    if httpd:
        httpd.shutdown()


if __name__ == "__main__":
    main()
