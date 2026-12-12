"""Mark an outage of the feed that happened before Chargewatch could spot outages.

Run once on a history that recorded a frozen or wiped feed as if it were real. It
finds the poll where almost every socket went to "unknown", takes back everything
recorded from the moment the feed was last live, puts each socket's last real status
back, and opens an outage record so the page explains what happened. Later polls
carry on from there: the outage ends by itself once the feed is live again.

    python3 tools/repair_outage.py chargewatch.db [--feed cps] [--reference older.db]

--reference: an older Chargewatch history from the same feed, from before the outage.
A wipe stamps every socket with a new "last updated" time; this puts back the real
ones, so chargers that went quiet months ago don't look as if they spoke tonight.
"""

import argparse
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from cw import config  # noqa: E402
from cw.health import MINUTE, REPORTING, STUCK_MINUTES, WIPE_SHARE, digest, wipe_time  # noqa: E402
from cw.store import Store  # noqa: E402
from cw.tracker import Tracker  # noqa: E402


def reporting_at(conn, feed, t):
    marks = ", ".join(f"'{s}'" for s in sorted(REPORTING))
    return conn.execute(
        f"""SELECT COUNT(*) FROM runs WHERE start_ms <= ? AND end_ms >= ? AND status IN ({marks})
            AND uid IN (SELECT uid FROM sockets WHERE feed = ?)""", (t, t, feed)).fetchone()[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("db")
    ap.add_argument("--feed", default="cps")
    ap.add_argument("--reference")
    args = ap.parse_args()

    cfg = config.load(None)
    store = Store(args.db)
    conn = store.conn
    feed = args.feed
    if conn.execute("SELECT COUNT(*) FROM outages WHERE feed = ?", (feed,)).fetchone()[0]:
        sys.exit("This history already has outages recorded. Nothing to do.")

    polls = conn.execute("SELECT t_ms, changed FROM polls WHERE feed = ? ORDER BY t_ms", (feed,)).fetchall()
    rep = [reporting_at(conn, feed, t) for t, _ in polls]
    bad = next((i for i in range(1, len(polls)) if rep[i - 1] >= 100 and rep[i] < WIPE_SHARE * rep[i - 1]), None)
    if bad is None:
        sys.exit("No poll where almost every socket went to unknown at once.")
    if rep[-1] >= 0.5 * rep[bad - 1]:
        sys.exit("The feed has already recovered; this tool only handles an outage still going.")

    t_bad, prev_t, last_t = polls[bad][0], polls[bad - 1][0], polls[-1][0]
    before = rep[bad - 1]
    # The last poll before the wipe where anything changed; the first poll if nothing ever did.
    live = [t for t, changed in polls[:bad] if changed]
    last_live = live[-1] if live else polls[0][0]

    # The statuses at the latest poll, for the health record's fingerprint.
    latest = [{"uid": u, "status": s} for u, s in conn.execute(
        """SELECT uid, status FROM runs WHERE start_ms <= ? AND end_ms >= ?
           AND uid IN (SELECT uid FROM sockets WHERE feed = ?)""", (last_t, last_t, feed))]

    rows = [{"status": s, "updated_ms": u} for s, u in conn.execute(
        "SELECT status, updated_ms FROM sockets WHERE feed = ?", (feed,))]
    wiped_ms = wipe_time(rows, prev_t, t_bad)
    if prev_t - last_live >= STUCK_MINUTES * MINUTE:
        start, exact, frozen = last_live, 0, 1
    else:
        start, exact, frozen = (wiped_ms, 1, 0) if wiped_ms else (prev_t, 0, 0)

    reference = {}
    if args.reference:
        ref = sqlite3.connect(args.reference)
        reference = dict(ref.execute("SELECT uid, updated_ms FROM sockets WHERE feed = ?", (feed,)))

    mine = "uid IN (SELECT uid FROM sockets WHERE feed = ?)"
    with store.lock, conn:
        # Undo what the wipe wrote: its runs and changes ...
        conn.execute(f"DELETE FROM runs WHERE start_ms >= ? AND {mine}", (t_bad, feed))
        conn.execute(f"DELETE FROM changes WHERE t_ms >= ? AND {mine}", (t_bad, feed))
        # ... and each socket's status, back to its last real one.
        runs = {}
        for uid, status, s0 in conn.execute(
                f"SELECT uid, status, start_ms FROM runs WHERE {mine} ORDER BY uid, start_ms", (feed,)):
            runs.setdefault(uid, []).append((status, s0))
        fixes = []
        for uid, seq in runs.items():
            status, since = seq[-1]
            for st, s0 in reversed(seq):
                if st != status:
                    break
                since = s0
            fixes.append((status, since, uid))
        conn.executemany("UPDATE sockets SET status = ?, status_since_ms = ? WHERE uid = ?", fixes)
        stamped = [(reference[u], u) for (u,) in conn.execute(
            f"SELECT uid FROM sockets WHERE updated_ms > ? AND updated_ms <= ? AND {mine}", (prev_t, t_bad, feed))
            if reference.get(u)]
        conn.executemany("UPDATE sockets SET updated_ms = ? WHERE uid = ?", stamped)

    tracker = Tracker(store, cfg)
    tracker.cut_history(feed, start)
    with store.lock, conn:
        conn.execute(
            """INSERT INTO outages(feed, start_ms, start_exact, frozen, wiped_ms, detected_ms,
                                   last_checked_ms, end_ms, reporting_before, reporting_low)
               VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)""",
            (feed, start, exact, frozen, wiped_ms, t_bad, last_t, before, min(rep[bad:])))
    health = store.get_meta("feed_health", {}) or {}
    health[feed] = {"digest": digest(latest), "reporting": before, "t": last_t, "last_change_ms": start}
    store.set_meta(feed_health=health)
    print(f"Outage from {start} ({'exact' if exact else 'at the latest'}), wiped at {wiped_ms}, "
          f"{len(fixes)} statuses put back, {len(stamped)} last-heard times put back.")


if __name__ == "__main__":
    main()
