"""Turns a series of feed snapshots into a status history for every socket.

Each poll gives the status of every socket right now. The tracker keeps one open
"run" per socket (status, start, end). If the status is the same as last time the
run is stretched to this poll; if it changed, the old run ends here and a new one
starts. If the collector was off for a while, the gap is left out rather than
guessed: the old run stops at the last poll it was seen in, and a new run starts.
"""

from .health import (FREEZE_MINUTES, MIN_REPORTING, MINUTE, RECOVER_SHARE, STUCK_MINUTES, WIPE_SHARE,
                     digest, reporting, wipe_time)
from .sources import REFERENCE_KEYS

UPDATED = REFERENCE_KEYS.index("updated_ms")


class Tracker:
    def __init__(self, store, cfg):
        self.store = store
        self.conn = store.conn
        self.max_gap_ms = int(cfg["max_gap_minutes"] * 60_000)
        self.last_poll = self.store.get_meta("last_poll", {}) or {}
        # uid -> [run_id, status, start_ms, end_ms]
        self.open = {}
        for rid, uid, status, start, end in self.conn.execute(
                "SELECT id, uid, status, start_ms, end_ms FROM runs WHERE open = 1"):
            self.open[uid] = [rid, status, start, end]
        self.freeze_ms = int(cfg.get("freeze_minutes", FREEZE_MINUTES) * MINUTE)
        # feed -> {digest, reporting, t, last_change_ms}: what the last poll looked like
        self.health = self.store.get_meta("feed_health", {}) or {}
        # uid -> reference tuple, so we only rewrite sockets whose details changed
        self.known = {}
        cols = ", ".join(REFERENCE_KEYS)
        for row in self.conn.execute(f"SELECT uid, feed, present, {cols} FROM sockets"):
            self.known[row[0]] = (row[1], row[2], tuple(row[3:]))

    def open_outage(self, feed):
        return self.conn.execute(
            """SELECT id, start_ms, reporting_before, reporting_low FROM outages
               WHERE feed = ? AND end_ms IS NULL ORDER BY id DESC LIMIT 1""", (feed,)).fetchone()

    def process(self, feed, rows, t):
        """Apply one poll of one feed. Returns how many sockets changed status."""
        prev = self.last_poll.get(feed)
        continuous = prev is not None and 0 <= t - prev <= self.max_gap_ms
        if prev is not None and t <= prev:
            return 0  # an old or repeated snapshot

        h = dict(self.health.get(feed) or {})
        dg, rep = digest(rows), reporting(rows)
        changed = "digest" in h and dg != h["digest"]
        recovering = None
        outage = self.open_outage(feed)
        if outage:
            oid, start, before, low = outage
            if not (changed and rep >= RECOVER_SHARE * (before or 0)):
                return self._hold(feed, t, h, dg, oid, rep, low, len(rows))
            # The feed is live again. Nothing carries over from before the outage, so
            # every socket starts a fresh run here, as after any other gap.
            recovering = start
            continuous = False
            with self.store.lock, self.conn:
                self.conn.execute("UPDATE outages SET end_ms = ?, last_checked_ms = ? WHERE id = ?", (t, t, oid))
        else:
            base = h.get("reporting") or 0
            last_live = h.get("last_change_ms")
            wiped = base >= MIN_REPORTING and rep < WIPE_SHARE * base
            frozen = (not changed and "digest" in h and rep >= MIN_REPORTING
                      and last_live is not None and t - last_live >= self.freeze_ms)
            if wiped or frozen:
                oid = self._begin(feed, rows, t, h, wiped, frozen, rep)
                return self._hold(feed, t, h, dg, oid, rep, rep, len(rows))
        last_status = {}
        if recovering is not None:
            last_status = dict(self.conn.execute("SELECT uid, status FROM sockets WHERE feed = ?", (feed,)))

        new_runs, extend, close, changes = [], [], [], []
        upserts, touch = [], []
        seen = set()
        for r in rows:
            uid = r["uid"]
            if uid in seen:
                continue
            seen.add(uid)
            status = r["status"]
            known = self.known.get(uid)
            if (recovering is not None and status == "UNKNOWN" and known and known[2][UPDATED]
                    and r.get("updated_ms") and r["updated_ms"] >= recovering - 10 * MINUTE):
                # The outage stamped this socket with a new time without hearing from
                # it. Keep the last time it really reported.
                r = dict(r, updated_ms=known[2][UPDATED])
            ref = tuple(r.get(k) for k in REFERENCE_KEYS)
            run = self.open.get(uid)
            if run and continuous and run[1] == status:
                run[3] = t
                extend.append((t, run[0]))
            else:
                if run:
                    if continuous:
                        close.append((t, run[0]))
                        run[3] = t
                    else:
                        close.append((run[3], run[0]))
                    if run[1] != status:
                        changes.append((uid, t, run[1], status))
                elif last_status.get(uid) not in (None, status):
                    changes.append((uid, t, last_status[uid], status))
                new_runs.append((uid, status, t))
            if known is None or known[1] == 0 or known[2] != ref:
                upserts.append((uid, feed, *ref, status, t, t, t))
                self.known[uid] = (feed, 1, ref)
            else:
                touch.append((status, t, uid))

        gone = [u for u, (f, present, _) in self.known.items() if f == feed and present and u not in seen]

        with self.store.lock, self.conn:
            c = self.conn
            if close:
                c.executemany("UPDATE runs SET end_ms = ?, open = 0 WHERE id = ?", close)
            if extend:
                c.executemany("UPDATE runs SET end_ms = ? WHERE id = ?", extend)
            for uid, status, start in new_runs:
                cur = c.execute("INSERT INTO runs(uid, status, start_ms, end_ms, open) VALUES (?, ?, ?, ?, 1)",
                                (uid, status, start, start))
                self.open[uid] = [cur.lastrowid, status, start, start]
            if upserts:
                cols = ", ".join(REFERENCE_KEYS)
                marks = ", ".join("?" for _ in REFERENCE_KEYS)
                c.executemany(
                    f"""INSERT INTO sockets(uid, feed, {cols}, status, status_since_ms, first_ms, last_ms, present)
                        VALUES (?, ?, {marks}, ?, ?, ?, ?, 1)
                        ON CONFLICT(uid) DO UPDATE SET
                          {", ".join(f"{k} = excluded.{k}" for k in REFERENCE_KEYS)},
                          status = excluded.status,
                          status_since_ms = CASE WHEN sockets.status = excluded.status AND sockets.present = 1
                                                 THEN sockets.status_since_ms ELSE excluded.status_since_ms END,
                          last_ms = excluded.last_ms,
                          present = 1""",
                    upserts,
                )
            if touch:
                c.executemany(
                    """UPDATE sockets SET
                         status_since_ms = CASE WHEN status = ? THEN status_since_ms ELSE ? END,
                         status = ?, last_ms = ?
                       WHERE uid = ?""",
                    [(s, t_, s, t_, u) for s, t_, u in touch],
                )
            if changes:
                c.executemany("INSERT INTO changes(uid, t_ms, old, new) VALUES (?, ?, ?, ?)", changes)
            if gone:
                for uid in gone:
                    run = self.open.pop(uid, None)
                    if run:
                        c.execute("UPDATE runs SET open = 0 WHERE id = ?", (run[0],))
                        c.execute("INSERT INTO changes(uid, t_ms, old, new) VALUES (?, ?, ?, 'GONE')", (uid, t, run[1]))
                    f, _, ref = self.known[uid]
                    self.known[uid] = (f, 0, ref)
                c.executemany("UPDATE sockets SET present = 0 WHERE uid = ?", [(u,) for u in gone])
            c.execute("INSERT INTO polls(feed, t_ms, sockets, changed) VALUES (?, ?, ?, ?)",
                      (feed, t, len(seen), len(changes)))
        h.update(digest=dg, reporting=rep, t=t)
        if changed or "last_change_ms" not in h:
            h["last_change_ms"] = t
        self.health[feed] = h
        self.last_poll[feed] = t
        self.store.set_meta(last_poll=self.last_poll, feed_health=self.health)
        return len(changes)

    def _begin(self, feed, rows, t, h, wiped, frozen, rep):
        """Start an outage, and take back anything recorded since the feed was last live."""
        prev_t = h.get("t")
        last_live = h.get("last_change_ms") or prev_t or t
        wiped_ms = wipe_time(rows, prev_t or 0, t) if wiped else None
        if wiped and not (prev_t is not None and prev_t - last_live >= STUCK_MINUTES * MINUTE):
            start, exact = (wiped_ms, 1) if wiped_ms else (prev_t or t, 0)
        else:
            # Statuses had already stopped changing: the feed was stuck from its last change.
            start, exact, frozen = last_live, 0, True
        self.cut_history(feed, start)
        with self.store.lock, self.conn:
            cur = self.conn.execute(
                """INSERT INTO outages(feed, start_ms, start_exact, frozen, wiped_ms, detected_ms,
                                       last_checked_ms, end_ms, reporting_before, reporting_low)
                   VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)""",
                (feed, start, exact, int(bool(frozen)), wiped_ms, t, t, h.get("reporting"), rep))
        return cur.lastrowid

    def cut_history(self, feed, start):
        """Close every run at the start of an outage, and drop runs and changes after it."""
        mine = "uid IN (SELECT uid FROM sockets WHERE feed = ?)"
        with self.store.lock, self.conn:
            c = self.conn
            c.execute(f"DELETE FROM runs WHERE start_ms > ? AND {mine}", (start, feed))
            c.execute(f"UPDATE runs SET end_ms = ? WHERE end_ms > ? AND {mine}", (start, start, feed))
            # A run that was still going when the feed was last live lasted until then.
            c.execute(f"UPDATE runs SET end_ms = ? WHERE open = 1 AND end_ms < ? AND ? - end_ms <= ? AND {mine}",
                      (start, start, start, self.max_gap_ms, feed))
            c.execute(f"UPDATE runs SET open = 0 WHERE open = 1 AND {mine}", (feed,))
            c.execute(f"DELETE FROM changes WHERE t_ms > ? AND {mine}", (start, feed))
            c.execute("UPDATE polls SET changed = 0 WHERE feed = ? AND t_ms > ?", (feed, start))
        for uid in [u for u, (f, _, _) in self.known.items() if f == feed]:
            self.open.pop(uid, None)

    def _hold(self, feed, t, h, dg, oid, rep, low, n):
        """A poll during an outage: note it, change nothing else."""
        with self.store.lock, self.conn:
            self.conn.execute("UPDATE outages SET last_checked_ms = ?, reporting_low = ? WHERE id = ?",
                              (t, min(low if low is not None else rep, rep), oid))
            self.conn.execute("INSERT INTO polls(feed, t_ms, sockets, changed) VALUES (?, ?, ?, 0)", (feed, t, n))
        h.update(digest=dg, t=t)   # "reporting" stays at its level from before the outage
        self.health[feed] = h
        self.last_poll[feed] = t
        self.store.set_meta(last_poll=self.last_poll, feed_health=self.health)
        return 0
