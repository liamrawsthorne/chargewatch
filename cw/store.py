"""SQLite storage. One writer (the collector); the web server opens it read-only."""

import json
import sqlite3
import threading

SCHEMA = """
CREATE TABLE IF NOT EXISTS sockets (
    uid TEXT PRIMARY KEY,
    feed TEXT, ref TEXT, loc TEXT, site TEXT, address TEXT, city TEXT, postcode TEXT,
    lat REAL, lon REAL, kw REAL, plugs TEXT,
    updated_ms INTEGER,          -- the feed's own last_updated for this socket
    status TEXT,                 -- latest status
    status_since_ms INTEGER,     -- when we first saw the latest status
    first_ms INTEGER,            -- when we first saw this socket
    last_ms INTEGER,             -- when we last saw it in the feed
    present INTEGER DEFAULT 1    -- 0 once it has dropped out of the feed
);
CREATE INDEX IF NOT EXISTS sockets_ref ON sockets(feed, ref);

-- One row per unbroken stretch of the same status. The open row of each socket is
-- extended at every poll, so the web page always sees time up to the last poll.
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    uid TEXT, status TEXT, start_ms INTEGER, end_ms INTEGER, open INTEGER
);
CREATE INDEX IF NOT EXISTS runs_end ON runs(end_ms);
CREATE INDEX IF NOT EXISTS runs_open ON runs(open);

CREATE TABLE IF NOT EXISTS changes (uid TEXT, t_ms INTEGER, old TEXT, new TEXT);
CREATE INDEX IF NOT EXISTS changes_t ON changes(t_ms);

CREATE TABLE IF NOT EXISTS owners (ref TEXT PRIMARY KEY, owner TEXT);

CREATE TABLE IF NOT EXISTS polls (feed TEXT, t_ms INTEGER, sockets INTEGER, changed INTEGER);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

-- The open data watchdog: one row per check of each UK operator's feed.
CREATE TABLE IF NOT EXISTS feed_checks (
    feed TEXT, t_ms INTEGER, ok INTEGER, http INTEGER, error TEXT,
    ms INTEGER, bytes INTEGER, pages INTEGER,
    locations INTEGER, evses INTEGER,
    working INTEGER, in_use INTEGER, broken INTEGER, dark INTEGER, other INTEGER,
    nonstandard TEXT,           -- status words that aren't OCPI's, with counts, as JSON
    digest TEXT, changed INTEGER, newest_ms INTEGER
);
CREATE INDEX IF NOT EXISTS feed_checks_feed_t ON feed_checks(feed, t_ms);

-- Each watched network's chargers at its latest good check, for the map.
CREATE TABLE IF NOT EXISTS feed_sites (feed TEXT PRIMARY KEY, t_ms INTEGER, data TEXT);

-- Watchdog outages: a feed down (not answering), frozen or reset.
CREATE TABLE IF NOT EXISTS watch_outages (
    id INTEGER PRIMARY KEY, feed TEXT, kind TEXT,
    start_ms INTEGER, start_exact INTEGER, frozen INTEGER, wiped_ms INTEGER,
    detected_ms INTEGER, last_checked_ms INTEGER, end_ms INTEGER,
    reporting_before INTEGER, reporting_low INTEGER, error TEXT
);

-- Times the feed itself failed: its statuses stopped changing, or it reset almost
-- every socket to "unknown" at once. Time inside an outage counts for nothing, and
-- the page shows each charger's last known status instead.
CREATE TABLE IF NOT EXISTS outages (
    id INTEGER PRIMARY KEY,
    feed TEXT,
    start_ms INTEGER,           -- last moment the feed was known to be live
    start_exact INTEGER,        -- 1 if the feed's own timestamps pin the start down
    frozen INTEGER,             -- statuses stopped changing
    wiped_ms INTEGER,           -- when it reset almost everything to "unknown", if it did
    detected_ms INTEGER,
    last_checked_ms INTEGER,
    end_ms INTEGER,             -- NULL while it lasts
    reporting_before INTEGER,   -- sockets with a known status before it began
    reporting_low INTEGER       -- fewest seen during it
);
"""


class Store:
    def __init__(self, path):
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        self.lock = threading.Lock()

    def set_meta(self, **items):
        with self.lock, self.conn:
            self.conn.executemany(
                "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                [(k, json.dumps(v)) for k, v in items.items()],
            )

    def get_meta(self, key, default=None):
        return read_meta(self.conn, key, default)

    def save_owners(self, owners):
        with self.lock, self.conn:
            self.conn.execute("DELETE FROM owners")
            self.conn.executemany("INSERT INTO owners(ref, owner) VALUES (?, ?)", list(owners.items()))


def read_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else default
