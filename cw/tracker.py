"""Turns a series of feed snapshots into a status history for every socket.

Each poll gives the status of every socket right now. The tracker keeps one open
"run" per socket (status, start, end). If the status is the same as last time the
run is stretched to this poll; if it changed, the old run ends here and a new one
starts. If the collector was off for a while, the gap is left out rather than
guessed: the old run stops at the last poll it was seen in, and a new run starts.
"""

from .sources import REFERENCE_KEYS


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
        # uid -> reference tuple, so we only rewrite sockets whose details changed
        self.known = {}
        cols = ", ".join(REFERENCE_KEYS)
        for row in self.conn.execute(f"SELECT uid, feed, present, {cols} FROM sockets"):
            self.known[row[0]] = (row[1], row[2], tuple(row[3:]))

    def process(self, feed, rows, t):
        """Apply one poll of one feed. Returns how many sockets changed status."""
        prev = self.last_poll.get(feed)
        continuous = prev is not None and 0 <= t - prev <= self.max_gap_ms
        if prev is not None and t <= prev:
            return 0  # an old or repeated snapshot

        new_runs, extend, close, changes = [], [], [], []
        upserts, touch = [], []
        seen = set()
        for r in rows:
            uid = r["uid"]
            if uid in seen:
                continue
            seen.add(uid)
            status = r["status"]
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
                new_runs.append((uid, status, t))
            known = self.known.get(uid)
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
        self.last_poll[feed] = t
        self.store.set_meta(last_poll=self.last_poll)
        return len(changes)
