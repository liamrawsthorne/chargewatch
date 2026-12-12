// Chargewatch widget for Scriptable (https://scriptable.app)
// Shows whether your favourite public chargers in Scotland are free, in use or out of order.
//
// To change which chargers it shows: long-press the widget, choose Edit Widget, and type
// charger numbers in Parameter, separated by commas or spaces, for example: 52118, 60227
// The number is on the charger and on its Chargewatch page.
//
// Small widget: your first charger. Medium: up to three. Large: up to eight.
// It can also tell you when one of them frees up or is fixed: see ALERTS below. Alerts
// come when iOS refreshes the widget, so they can be a few minutes late.

const FAVOURITES = "__FAVOURITES__";
// Phone notifications: "free" when a charger with nothing free gets a free socket,
// "fixed" when one that was out of order or silent starts working again.
// Set to "" to turn them off.
const ALERTS = "__ALERTS__";
const SITE = "https://liamrawsthorne.github.io/chargewatch/";
const REFRESH_MINUTES = 15;

// Same colours as the site, with their dark-mode versions, and a shape for each state
// so the status never depends on colour alone.
const C = {
  working: Color.dynamic(new Color("#16a37f"), new Color("#1fad86")),
  partial: Color.dynamic(new Color("#e3a21a"), new Color("#d09018")),
  broken: Color.dynamic(new Color("#b52a1c"), new Color("#ee6a55")),
  dark: Color.dynamic(new Color("#8b989d"), new Color("#647479")),
  ink: Color.dynamic(new Color("#0f2a30"), new Color("#e2ebea")),
  muted: Color.dynamic(new Color("#5a6e73"), new Color("#93a5a8")),
  warn: Color.dynamic(new Color("#9a6a00"), new Color("#e6b04a")),
  bg: Color.dynamic(new Color("#ffffff"), new Color("#16262a")),
};
const SHAPE = {
  working: "circle.fill",
  partial: "circle.lefthalf.filled",
  broken: "square.fill",
  dark: "circle",
  silent: "circle.dashed",
};
const COLOUR = { working: C.working, partial: C.partial, broken: C.broken, dark: C.dark, silent: C.dark };

const FREE = ["AVAILABLE"];
const BUSY = ["CHARGING", "RESERVED", "BLOCKED"];
const DOWN = ["INOPERATIVE", "OUTOFORDER"];

// Charger numbers as printed on the charger: usually digits, sometimes letters too.
function parseRefs(text) {
  return String(text || "")
    .split(/[\s,;]+/)
    .map((s) => s.trim().replace(/^cps-/i, "").replace(/[^A-Za-z0-9_-]/g, "_"))
    .filter((s) => /^[A-Za-z0-9_-]+$/.test(s));
}

// ---------- data, with a copy kept for when there's no signal

const fm = FileManager.local();
const cachePath = fm.joinPath(fm.documentsDirectory(), "chargewatch-cache.json");

function readCache() {
  try {
    return fm.fileExists(cachePath) ? JSON.parse(fm.readString(cachePath)) : {};
  } catch (e) {
    return {};
  }
}

async function loadCharger(ref, cache) {
  const id = `cps-${ref}`;
  try {
    const req = new Request(`${SITE}api/charger/${id}.json`);
    req.timeoutInterval = 12;
    const data = await req.loadJSON();
    if (req.response && req.response.statusCode === 404) return { ref, missing: true };
    if (!data || !data.id) throw new Error("no data");
    cache[id] = data;
    return { ref, data };
  } catch (e) {
    if (cache[id]) return { ref, data: cache[id], offline: true };
    return { ref, failed: true };
  }
}

// ---------- words

function count(list, sockets) {
  return sockets.filter((s) => list.includes(s.status)).length;
}

function availability(c) {
  const sockets = c.sockets || [];
  const n = sockets.length;
  const free = count(FREE, sockets);
  const busy = count(BUSY, sockets);
  const down = count(DOWN, sockets);
  if (c.state === "silent") return "Not reporting";
  if (n && down === n) return "Out of order";
  if (c.state === "dark") return "No signal";
  if (n === 1) return free ? "Free" : busy ? "In use" : "No signal";
  if (free) return `${free} of ${n} free`;
  if (busy) return busy === n ? "All in use" : `${busy} in use, ${n - busy} down`;
  return "No signal";
}

// How long it's been out of order, from the time its status was last known.
function downFor(c) {
  if (c.state !== "broken" || !c.down_since) return null;
  if (!c.down_known) return `Since ${clock(c.down_since)} or earlier`;
  const end = c.feed_outage ? c.feed_outage.start_ms : c.now_ms;
  const hours = Math.max(0, (end - c.down_since) / 3600000);
  return hours < 1 ? "For under an hour" : hours < 48 ? `For ${Math.round(hours)} hours` : `For ${Math.round(hours / 24)} days`;
}

function plugsLine(c) {
  const bits = [];
  if (c.kw) bits.push(`${Math.round(c.kw)} kW`);
  const plugs = Object.keys(c.plugs || {});
  if (plugs.length) bits.push(plugs.join(", "));
  return bits.join(" · ");
}

function clock(ms) {
  const df = new DateFormatter();
  const d = new Date(ms);
  const sameDay = new Date().toDateString() === d.toDateString();
  df.dateFormat = sameDay ? "HH:mm" : "EEE HH:mm";
  return df.string(d);
}

// ---------- layout

function symbol(name, colour, size) {
  const img = SFSymbol.named(name);
  img.applyFont(Font.systemFont(size));
  return { image: img.image, colour };
}

function addSymbol(stack, state, size) {
  const s = symbol(SHAPE[state] || "circle", COLOUR[state] || C.dark, size);
  const w = stack.addImage(s.image);
  w.tintColor = s.colour;
  w.imageSize = new Size(size, size);
  return w;
}

function addText(stack, text, font, colour, lines) {
  const t = stack.addText(text);
  t.font = font;
  t.textColor = colour;
  if (lines) t.lineLimit = lines;
  return t;
}

function footer(widget, results, family) {
  const good = results.filter((r) => r.data);
  const outage = good.map((r) => r.data.feed_outage).find(Boolean);
  const newest = Math.max(0, ...good.map((r) => r.data.now_ms || 0));
  const offline = results.some((r) => r.offline);
  let text, colour;
  if (outage) {
    text = family === "small" ? `Last known ${clock(outage.start_ms)}` : `Feed down. Last known ${clock(outage.start_ms)}`;
    colour = C.warn;
  } else if (offline) {
    text = `No connection. From ${clock(newest)}`;
    colour = C.warn;
  } else {
    text = newest ? `Checked ${clock(newest)}` : "";
    colour = C.muted;
  }
  if (text) addText(widget, text, Font.systemFont(10), colour, 1);
}

function header(widget, family) {
  const row = widget.addStack();
  row.centerAlignContent();
  const bolt = SFSymbol.named("bolt.circle.fill");
  bolt.applyFont(Font.systemFont(12));
  const img = row.addImage(bolt.image);
  img.tintColor = C.ink;
  img.imageSize = new Size(13, 13);
  row.addSpacer(4);
  addText(row, "Chargewatch", Font.boldSystemFont(family === "small" ? 11 : 12), C.ink, 1);
  row.addSpacer();
}

function emptyWidget(widget) {
  addText(widget, "Pick your chargers", Font.boldSystemFont(14), C.ink, 2);
  widget.addSpacer(4);
  addText(widget, "Star chargers on the Chargewatch site, then copy the widget again, or type their numbers in the widget's Parameter.",
    Font.systemFont(11), C.muted, 5);
  widget.url = `${SITE}mine.html`;
}

function problem(r) {
  if (r.missing) return `Charger ${r.ref} not found`;
  return `Couldn't load charger ${r.ref}`;
}

function smallWidget(widget, r) {
  if (!r.data) {
    addText(widget, problem(r), Font.boldSystemFont(13), C.ink, 3);
    return;
  }
  const c = r.data;
  const past = Boolean(c.feed_outage);
  addText(widget, c.site, Font.boldSystemFont(14), C.ink, 2);
  widget.addSpacer(6);
  const row = widget.addStack();
  row.centerAlignContent();
  addSymbol(row, c.state, 15);
  row.addSpacer(5);
  addText(row, availability(c), Font.boldSystemFont(15), C.ink, 2);
  const down = downFor(c);
  if (down) addText(widget, down, Font.systemFont(11), C.muted, 1);
  widget.addSpacer(3);
  addText(widget, plugsLine(c), Font.systemFont(11), C.muted, 1);
  widget.url = `${SITE}charger.html?id=${c.id}`;
}

function listWidget(widget, results, max, total) {
  const shown = results.slice(0, max);
  shown.forEach((r, i) => {
    if (i) widget.addSpacer(max > 3 ? 7 : 6);
    const row = widget.addStack();
    row.centerAlignContent();
    if (!r.data) {
      addSymbol(row, "dark", 13);
      row.addSpacer(7);
      addText(row, problem(r), Font.systemFont(12), C.muted, 1);
      return;
    }
    const c = r.data;
    row.url = `${SITE}charger.html?id=${c.id}`;
    addSymbol(row, c.state, 14);
    row.addSpacer(8);
    const left = row.addStack();
    left.layoutVertically();
    addText(left, c.site, Font.semiboldSystemFont(13), C.ink, 1);
    addText(left, plugsLine(c), Font.systemFont(10), C.muted, 1);
    row.addSpacer(6);
    addText(row, availability(c), Font.semiboldSystemFont(12), C.ink, 1).rightAlignText();
  });
  if (total > max) {
    widget.addSpacer(4);
    addText(widget, `${total - max} more ${family === "large" ? "not shown" : "in a larger widget"}`, Font.systemFont(10), C.muted, 1);
  }
}

// ---------- alerts

function freeSockets(c) {
  return (c.sockets || []).filter((s) => FREE.includes(s.status)).length;
}

async function sendAlerts(results, cache) {
  const want = ALERTS.startsWith("__") ? "free,fixed" : ALERTS;
  const seen = cache._seen || {};
  for (const r of results) {
    if (!r.data || r.offline) continue;
    const c = r.data;
    const now = { free: freeSockets(c), state: c.state, live: !c.feed_outage, t: c.now_ms };
    const before = seen[c.id];
    seen[c.id] = now;
    // Only compare two live readings of different moments: a stale or repeated one says nothing new.
    if (!before || !before.live || !now.live || now.t === before.t) continue;
    const url = `${SITE}charger.html?id=${c.id}`;
    const fixed = ["broken", "dark", "silent"].includes(before.state) && ["working", "partial"].includes(now.state);
    if (fixed && want.includes("fixed")) {
      await notify(`${c.site} is working again`, `${availability(c)}. ${plugsLine(c)}`, url);
    } else if (before.free === 0 && now.free > 0 && want.includes("free")) {
      await notify(`${c.site} is free`, `${availability(c)}. ${plugsLine(c)}`, url);
    }
  }
  cache._seen = seen;
}

async function notify(title, body, url) {
  try {
    const n = new Notification();
    n.title = title;
    n.body = body;
    n.openURL = url;
    n.threadIdentifier = "chargewatch";
    await n.schedule();
  } catch (e) {
    // Notifications turned off for Scriptable: the widget still works.
  }
}

// ---------- run

const family = config.widgetFamily || "medium";
const refs = parseRefs(args.widgetParameter || FAVOURITES);
const cache = readCache();
const results = [];
const MAX = { small: 1, medium: 3, large: 8 };
const shownMax = MAX[family] || 3;
for (const ref of refs.slice(0, shownMax)) results.push(await loadCharger(ref, cache));
// Alerts watch every chosen charger, not only the ones this size of widget shows.
const watched = [...results];
for (const ref of refs.slice(shownMax, 8)) watched.push(await loadCharger(ref, cache));
if (ALERTS) await sendAlerts(watched, cache);
try {
  fm.writeString(cachePath, JSON.stringify(cache));
} catch (e) {
  // A full phone shouldn't stop the widget.
}

const widget = new ListWidget();
widget.backgroundColor = C.bg;
widget.setPadding(14, 14, 12, 14);
widget.refreshAfterDate = new Date(Date.now() + REFRESH_MINUTES * 60000);
widget.url = `${SITE}mine.html`;

header(widget, family);
widget.addSpacer(family === "small" ? 6 : 8);
if (!refs.length) {
  emptyWidget(widget);
} else if (family === "small") {
  smallWidget(widget, results[0]);
} else {
  listWidget(widget, results, shownMax, refs.length);
}
widget.addSpacer();
footer(widget, results, family);

if (config.runsInWidget) {
  Script.setWidget(widget);
} else {
  await widget.presentMedium();
}
Script.complete();
