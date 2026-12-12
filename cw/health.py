"""Telling a broken feed apart from broken chargers.

Two failures have been seen in ChargePlace Scotland's open data feed:

- Frozen: the feed keeps answering, but no socket's status changes from one poll to
  the next. Across thousands of sockets something always changes within an hour or
  two, so a long stretch with no change at all means the statuses are stale.
- Wiped: almost every socket flips to "unknown" in the same minute or two. Chargers
  don't all lose their connection at once, so this is the feed, not the chargers.

While either lasts, Chargewatch keeps each socket's last known status, adds nothing
to its history and leaves the time out of every figure.
"""

import hashlib

REPORTING = {"AVAILABLE", "CHARGING", "RESERVED", "BLOCKED", "INOPERATIVE", "OUTOFORDER"}

MINUTE = 60_000
# A feed is frozen after this long with no change at all.
FREEZE_MINUTES = 120
# Before a wipe, this long with no change means the feed was already stuck.
STUCK_MINUTES = 60
# A wipe: fewer than this share of the sockets that were reporting still are.
WIPE_SHARE = 0.25
# Back to normal: at least this share of them report again, and something changed.
RECOVER_SHARE = 0.5
# Too few reporting sockets to judge.
MIN_REPORTING = 100


def digest(rows):
    h = hashlib.sha1()
    for uid, status in sorted((r["uid"], r["status"]) for r in rows):
        h.update(f"{uid}={status};".encode())
    return h.hexdigest()


def reporting(rows):
    return sum(1 for r in rows if r["status"] in REPORTING)


def wipe_time(rows, after_ms, until_ms, window_ms=10 * MINUTE):
    """When the reset happened, from the feed's own timestamps: the start of the busiest
    ten minutes among sockets that went to "unknown" between two polls. None if the
    timestamps don't show one clear moment."""
    times = sorted(r["updated_ms"] for r in rows
                   if r["status"] == "UNKNOWN" and r.get("updated_ms") and after_ms < r["updated_ms"] <= until_ms)
    if not times:
        return None
    best, best_n, j = None, 0, 0
    for i, t in enumerate(times):
        while times[j] < t - window_ms:
            j += 1
        if i - j + 1 > best_n:
            best_n, best = i - j + 1, times[j]
    return best if best_n >= max(50, len(times) // 2) else None
