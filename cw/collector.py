"""Runs a source and feeds what it returns into the tracker."""

import logging
import time

from .tracker import Tracker

log = logging.getLogger("chargewatch")


class Collector:
    def __init__(self, store, cfg, source):
        self.store = store
        self.cfg = cfg
        self.source = source
        self.tracker = Tracker(store, cfg)
        self.names = {f["id"]: f["name"] for f in cfg["feeds"]}

    def run(self, stop):
        s = self.store
        feeds = s.get_meta("feeds", {}) or {}
        polls = s.get_meta("polls", 0)
        errors = s.get_meta("errors", 0)
        s.set_meta(collector_running=True, source=self.source.name)
        try:
            for kind, feed, payload, t in self.source.events(stop):
                if kind == "owners":
                    s.save_owners(payload)
                    s.set_meta(owners_loaded_ms=t, owners_count=len(payload))
                    log.info("Charger owners: %d chargers", len(payload))
                elif kind == "published":
                    s.set_meta(published=payload)
                    log.info("ChargePlace Scotland's figures for %s: %d areas, %d chargers",
                             payload.get("label"), len(payload.get("areas", {})), len(payload.get("chargers", {})))
                elif kind == "evses":
                    changed = self.tracker.process(feed, payload, t)
                    polls += 1
                    info = feeds.get(feed, {})
                    info.update(name=self.names.get(feed, feed), last_ok_ms=t, sockets=len(payload))
                    feeds[feed] = info
                    first = s.get_meta("first_data_ms")
                    clock = max(t, s.get_meta("data_clock_ms", 0) or 0)
                    s.set_meta(polls=polls, feeds=feeds, data_clock_ms=clock,
                               first_data_ms=first if first else t)
                    working = sum(1 for r in payload if r["status"] in ("AVAILABLE", "CHARGING", "RESERVED", "BLOCKED"))
                    log.info("%s: %d sockets, %d working, %d changed since last poll",
                             self.names.get(feed, feed), len(payload), working, changed)
                elif kind == "error":
                    errors += 1
                    s.set_meta(errors=errors, last_error={"t": t, "feed": feed, "message": payload})
                    log.warning("%s", payload)
        finally:
            s.set_meta(collector_running=False, stopped_ms=int(time.time() * 1000))
