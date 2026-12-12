"use strict";

const REFRESH_MS = 60_000;
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const LABEL = {
  working: "Fully working",
  partial: "A socket down",
  broken: "Out of order",
  dark: "No signal",
  silent: "Gone quiet",
};
// Site states use the same shapes as charger states.
const SITE_SHAPE = { working: "working", mixed: "partial", down: "broken", dark: "dark", silent: "silent" };
const SITE_LABEL = {
  working: "Every charger working",
  mixed: "Some chargers or sockets down",
  down: "Out of order",
  dark: "No signal",
  silent: "Gone quiet",
};
const STATE_ORDER = ["working", "partial", "broken", "dark"];

// Fixed SVG markup for each state's shape (no data goes into these strings).
const SHAPES = {
  working: '<circle cx="5" cy="5" r="5" class="s-working"/>',
  partial: '<circle cx="5" cy="5" r="4.25" class="s-half-bg"/><path d="M5 0.75a4.25 4.25 0 0 1 0 8.5z" class="s-partial"/>',
  broken: '<rect x="0.6" y="0.6" width="8.8" height="8.8" rx="1.6" class="s-broken"/>',
  dark: '<circle cx="5" cy="5" r="4" class="s-dark"/>',
  silent: '<circle cx="5" cy="5" r="4.2" class="s-silent"/>',
};
function shapeSvg(state) {
  return `<svg viewBox="0 0 10 10" aria-hidden="true" focusable="false">${SHAPES[state] || SHAPES.dark}</svg>`;
}

const nf0 = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 0 });
const pct = (x) => (x == null ? "–" : `${Math.round(x * 100)}%`);
const pct1 = (x) => (x == null ? "–" : `${(Math.round(x * 1000) / 10).toFixed(1)}%`);
const timeFmt = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: "Europe/London" });
const dayFmt = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: "Europe/London" });
const monthFmt = new Intl.DateTimeFormat("en-GB", { month: "short", year: "numeric", timeZone: "Europe/London" });
const when = (ms) => `${timeFmt.format(ms)} on ${dayFmt.format(ms)}`;
const dateFmt = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "Europe/London" });
// Published figures are already percentages, e.g. 99.21.
const pubPct = (v) => (v == null ? "–" : `${v >= 99.95 ? "100" : (Math.round(v * 10) / 10).toFixed(1)}%`);

function span(ms) {
  const m = Math.max(0, ms) / 60_000;
  if (m < 60) return `${Math.max(1, Math.round(m))} min`;
  const h = m / 60;
  if (h < 48) return `${Math.round(h)} ${Math.round(h) === 1 ? "hour" : "hours"}`;
  const d = h / 24;
  return `${Math.round(d)} days`;
}
function shortSpan(ms) {
  const m = Math.max(0, ms) / 60_000;
  if (m < 60) return `${Math.max(1, Math.round(m))} min`;
  const h = m / 60;
  if (h < 48) return `${Math.round(h)} h`;
  return `${Math.round(h / 24)} days`;
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "text") node.textContent = v;
    else if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children) if (c != null) node.append(c);
  return node;
}
function shapeEl(state, cls) {
  const s = el("span", { class: cls || "shape" });
  s.innerHTML = shapeSvg(state); // fixed markup only
  return s;
}

// Time periods for the figures that cover a span of time. A longer period is only
// offered once there's more data than the shorter one covers, so every button
// shows something different.
const WINDOWS = [
  { key: "24h", hours: 24, label: "24 hours" },
  { key: "7d", hours: 168, label: "7 days" },
  { key: "30d", hours: 720, label: "30 days" },
];
let windowKey = "24h";
let windowChosen = false;
const windowAvailable = (d, i) => i === 0 || d.tracked_hours > WINDOWS[i - 1].hours;
let speed = "all";
let showQuiet = false;
let lastData = null;
let firstFit = true;
let openLoc = null;
let sheetMode = null;   // "list" (working chargers nearby) or "card" (one site)
let brokenExpanded = false;

// --- map ------------------------------------------------------------------------

const map = L.map("map", { zoomControl: true }).setView([56.9, -4.2], 7);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19,
  className: "tiles-base",
  attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
}).addTo(map);
const siteLayer = L.layerGroup().addTo(map);
const markers = new Map();
const iconCache = new Map();

function iconFor(site) {
  const shape = SITE_SHAPE[site.state] || "dark";
  const size = site.state === "silent" ? 9 : (site.kw || 0) >= 50 ? 15 : 11;
  const key = `${shape}-${size}`;
  if (!iconCache.has(key)) {
    iconCache.set(key, L.divIcon({ className: "site-icon", html: shapeSvg(shape), iconSize: [size, size] }));
  }
  return iconCache.get(key);
}

const MI = 1609.344;
const REPORT_AFTER_MS = 24 * 3_600_000;
function distanceM(lat1, lon1, lat2, lon2) {
  const r = (x) => (x * Math.PI) / 180;
  const a = Math.sin(r(lat2 - lat1) / 2) ** 2 + Math.cos(r(lat1)) * Math.cos(r(lat2)) * Math.sin(r(lon2 - lon1) / 2) ** 2;
  return 2 * 6_371_000 * Math.asin(Math.min(1, Math.sqrt(a)));
}
const miles = (m) => { const mi = m / MI; return mi < 10 ? `${mi.toFixed(1)} mi` : `${nf0.format(mi)} mi`; };
const chargerUrl = (id, hash = "") => `charger.html?id=${encodeURIComponent(id)}${hash}`;
const directionsUrl = (s) => `https://www.google.com/maps/dir/?api=1&destination=${s.lat},${s.lon}`;

function sitePlugs(site) {
  const counts = {};
  for (const c of site.chargers) {
    if (c.state === "silent") continue;
    for (const [plug, n] of Object.entries(c.plug_counts || {})) counts[plug] = (counts[plug] || 0) + n;
  }
  return Object.entries(counts).sort((a, b) => b[1] - a[1]);
}
function siteCounts(site) {
  const live = site.chargers.filter((c) => c.state !== "silent");
  const working = live.filter((c) => c.state === "working" || c.state === "partial").length;
  return { live: live.length, working };
}
function siteStatusText(site) {
  if (site.net) return otherStatusText(site);
  if (site.state === "silent") return "Not reporting to ChargePlace Scotland";
  const { live, working } = siteCounts(site);
  if (live === 1) return LABEL[site.chargers.find((c) => c.state !== "silent").state];
  if (working === live) {
    const partial = site.chargers.filter((c) => c.state === "partial").length;
    return partial ? `All ${live} chargers working, ${partial} with a socket down` : `All ${live} chargers working`;
  }
  if (!working) return site.state === "dark" ? `None of ${live} chargers reporting` : `None of ${live} chargers working`;
  return `${working} of ${live} chargers working`;
}

let chargersOpen = false;  // whether the card's charger list is expanded

function cardBody(site, d) {
  if (site.net) return otherCardBody(site);
  const placeLine = withArea(site.place, site.area);
  const box = el("div", { class: "pop" }, placeLine ? el("p", { class: "pop-place", title: placeLine, text: placeLine }) : null);
  if (site.owner) box.append(el("p", { class: "pop-meta", text: `Owned by ${site.owner}` }));
  const line = el("div", { class: "card-line" },
    el("p", { class: "pop-status" }, shapeEl(SITE_SHAPE[site.state] || "dark"),
      el("span", { text: (d.feed_outage && site.state !== "silent" ? "Last known: " : "") + siteStatusText(site) })));
  const plugs = sitePlugs(site);
  if (plugs.length) {
    const ul = el("ul", { class: "plugs", "aria-label": "Plugs" });
    for (const [plug, n] of plugs) ul.append(el("li", {}, `${plug} `, el("b", { text: `×${n}` })));
    line.append(ul);
  }
  box.append(line);
  const rels = site.chargers.filter((c) => c.state !== "silent" && c.rel != null).map((c) => c.rel);
  if (rels.length) {
    const avg = rels.reduce((a, b) => a + b, 0) / rels.length;
    box.append(el("p", { class: "pop-rel", text: `Working ${pct(avg)} of the time ${periodPhrase(d)}` }));
  }
  const single = site.chargers.length === 1 ? site.chargers[0] : null;
  const actions = el("div", { class: "pop-actions" },
    el("a", { class: "btn primary", href: directionsUrl(site), target: "_blank", rel: "noopener", text: "Directions" }));
  if (single) {
    actions.append(Favourites.button(single.id));
    actions.append(el("a", { class: "btn", href: chargerUrl(single.id), text: "Charger page" }));
    if (single.state === "broken" || single.state === "dark") {
      actions.append(el("a", { class: "btn warn", href: chargerUrl(single.id, "#report"), text: "Report it" }));
    }
  }
  box.append(actions);

  if (!single) {
    const list = el("ul", { class: "pop-chargers" });
    for (const c of site.chargers) {
      const bits = [];
      if (c.kw) bits.push(`${nf0.format(c.kw)} kW`);
      if (c.plugs && c.plugs.length) bits.push(c.plugs.join(", "));
      const inUse = c.sockets.filter((x) => x === "CHARGING").length;
      if (inUse) bits.push(`${inUse} in use`);
      let detail = bits.join(", ");
      if (c.state === "silent") {
        detail += ". Not reporting";
      } else if (c.since && (c.state === "broken" || c.state === "dark")) {
        detail += c.known ? `. Since ${when(c.since)}` : ". Since before tracking began";
        if (c.pub != null && d.comparison) detail += `. Rated ${pubPct(c.pub)} for ${d.comparison.label}`;
      }
      const row = el("li", {},
        shapeEl(c.state),
        el("span", { class: "pop-state" }, `${LABEL[c.state]}, `, el("a", { href: chargerUrl(c.id), text: `charger ${c.ref}` })),
        el("span", { class: "pop-detail", text: detail + "." }),
      );
      if (c.state === "broken" || c.state === "dark") {
        row.querySelector(".pop-detail").append(" ", el("a", { href: chargerUrl(c.id, "#report"), class: "l-report", text: "Report it" }));
      }
      row.append(Favourites.button(c.id, { compact: true }));
      list.append(row);
    }
    const details = el("details", { class: "card-chargers" }, el("summary", { text: `${site.chargers.length} chargers here` }), list);
    details.open = chargersOpen;
    details.addEventListener("toggle", () => { chargersOpen = details.open; });
    box.append(details);
  } else if (single.since && (single.state === "broken" || single.state === "dark")) {
    let note = single.known ? `Since ${when(single.since)}` : "Since before tracking began";
    if (single.pub != null && d.comparison) note += `. ChargePlace Scotland rated it ${pubPct(single.pub)} for ${d.comparison.label}`;
    box.insertBefore(el("p", { class: "pop-rel", text: note + "." }), actions);
  }
  return box;
}

// --- other networks ----------------------------------------------------------
// The watchdog keeps each open network's chargers from its latest check. They're drawn
// on a canvas, so thousands of them stay quick, with the same shapes as the main map.

let network = "cps";            // which network the map shows: a feed id, or "all"
let networkIndex = [];          // the watchdog's feeds, for the picker
const netData = new Map();      // feed id -> { operator, t_ms, sites }
const netLayers = new Map();    // feed id -> layer group
const netCanvas = L.canvas({ padding: 0.5, tolerance: 8 });
const showsNet = (id) => network === "all" || network === id;

const NET_WORKING = new Set(["AVAILABLE", "CHARGING", "RESERVED", "BLOCKED", "WORKING"]);
const NET_BROKEN = new Set(["INOPERATIVE", "OUTOFORDER", "FAULTED"]);
const NET_STATUS = {
  AVAILABLE: "Available", CHARGING: "In use", RESERVED: "Reserved", BLOCKED: "Bay blocked",
  INOPERATIVE: "Out of order", OUTOFORDER: "Out of order", UNKNOWN: "No signal",
  WORKING: "Working", FAULTED: "Faulted",
};
const evseState = (s) => (NET_WORKING.has(s) ? "working" : NET_BROKEN.has(s) ? "broken" : "dark");

let colourCache = null;
function mapColours() {
  if (!colourCache) {
    const css = getComputedStyle(document.documentElement);
    const v = (k) => css.getPropertyValue(k).trim();
    colourCache = { working: v("--working"), partial: v("--partial"), broken: v("--broken"), dark: v("--dark"), surface: v("--surface") };
  }
  return colourCache;
}
new MutationObserver(() => {
  colourCache = null;
  netLayers.forEach((g) => g.eachLayer((m) => m.redraw()));
}).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

const ShapeMarker = L.CircleMarker.extend({
  _updatePath() {
    const r = this._renderer;
    if (!r._drawing || this._empty()) return;
    const ctx = r._ctx;
    const p = this._point;
    const rad = this._radius;
    const c = mapColours();
    ctx.save();
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    switch (this.options.shape) {
      case "broken": {
        const s = rad * 0.92;
        if (ctx.roundRect) ctx.roundRect(p.x - s, p.y - s, 2 * s, 2 * s, 2.5);
        else ctx.rect(p.x - s, p.y - s, 2 * s, 2 * s);
        ctx.fillStyle = c.broken; ctx.fill();
        ctx.strokeStyle = c.surface; ctx.stroke();
        break;
      }
      case "partial":
        ctx.arc(p.x, p.y, rad - 0.5, 0, 2 * Math.PI);
        ctx.fillStyle = c.surface; ctx.fill();
        ctx.strokeStyle = c.partial; ctx.stroke();
        ctx.beginPath();
        ctx.moveTo(p.x, p.y - rad + 0.5);
        ctx.arc(p.x, p.y, rad - 0.5, -Math.PI / 2, Math.PI / 2);
        ctx.closePath();
        ctx.fillStyle = c.partial; ctx.fill();
        break;
      case "dark":
        ctx.arc(p.x, p.y, rad - 1.5, 0, 2 * Math.PI);
        ctx.fillStyle = c.surface; ctx.fill();
        ctx.lineWidth = 2; ctx.strokeStyle = c.dark; ctx.stroke();
        break;
      default:
        ctx.arc(p.x, p.y, rad, 0, 2 * Math.PI);
        ctx.fillStyle = c.working; ctx.fill();
        ctx.strokeStyle = c.surface; ctx.stroke();
    }
    ctx.restore();
  },
});

function normaliseNetwork(raw) {
  return raw.sites.map((l) => {
    const chargers = l.e.map(([ref, status, kw, plugs]) => ({
      id: null, ref: String(ref || ""), status, kw, plugs: plugs || [], sockets: [status], state: evseState(status),
      plug_counts: Object.fromEntries((plugs || []).map((p) => [p, 1])),
    }));
    const n = chargers.length;
    const w = chargers.filter((c) => c.state === "working").length;
    const b = chargers.filter((c) => c.state === "broken").length;
    return {
      id: `${raw.id}:${l.id}`, net: raw.id, operator: raw.operator, checked_ms: raw.t_ms,
      name: l.n, place: l.a, area: "", lat: l.lat, lon: l.lon,
      state: w === n ? "working" : w ? "mixed" : b ? "down" : "dark",
      kw: Math.max(0, ...chargers.map((c) => c.kw || 0)) || null,
      chargers,
    };
  });
}

async function loadNetwork(id) {
  const entry = networkIndex.find((f) => f.id === id);
  if (!entry || !entry.map) return;
  const res = await fetch(entry.map.file, { cache: "no-cache" });
  if (!res.ok) return;
  const raw = await res.json();
  netData.set(id, { operator: raw.operator, t_ms: raw.t_ms, sites: normaliseNetwork(raw) });
}

function renderNetworks() {
  for (const [id, net] of netData) {
    let group = netLayers.get(id);
    if (!group) { group = L.layerGroup(); netLayers.set(id, group); }
    group.clearLayers();
    if (!showsNet(id)) { group.remove(); continue; }
    for (const s of net.sites) {
      const m = new ShapeMarker([s.lat, s.lon], {
        renderer: netCanvas, radius: (s.kw || 0) >= 50 ? 7.5 : 5.5, shape: SITE_SHAPE[s.state] || "dark",
      });
      m.on("click", () => { openCard(s.id); keepClearOfSheet(m.getLatLng()); });
      markers.set(s.id, { marker: m, site: s });
      if (visible(s)) group.addLayer(m);
    }
    group.addTo(map);
  }
}

// Every site on the map now, from every network shown.
function allSites() {
  const out = [];
  if (showsNet("cps") && lastData) out.push(...lastData.sites);
  for (const [id, net] of netData) if (showsNet(id)) out.push(...net.sites);
  return out;
}

function netState(id) {
  const f = networkIndex.find((x) => x.id === id);
  return f ? f.state : "live";
}

function renderNetworkPicker() {
  const sel = document.getElementById("network");
  const keep = network;
  sel.textContent = "";
  sel.append(el("option", { value: "cps", text: "ChargePlace Scotland" }));
  for (const f of networkIndex) {
    if (f.id === "cps") continue;
    const label = f.map ? `${f.operator} (${nf0.format(f.map.sites)} sites)`
      : `${f.operator}: ${f.state === "refused" ? "turning checks away" : "no data yet"}`;
    sel.append(el("option", { value: f.id, text: label, disabled: f.map ? null : "" }));
  }
  sel.append(el("option", { value: "all", text: "All networks" }));
  sel.value = keep;
}

async function setNetwork(id) {
  network = id;
  document.getElementById("network").value = id;
  const want = networkIndex.filter((f) => f.id !== "cps" && f.map && showsNet(f.id)).map((f) => f.id);
  await Promise.all(want.filter((x) => !netData.has(x)).map(loadNetwork));
  if (lastData) renderMap(lastData);
  renderNotice(lastData);
  if (sheetMode === "card" && openLoc && !(markers.get(openLoc) && visible(markers.get(openLoc).site))) closeSheet();
  if (sheetMode === "list" && ref) renderNearby();
  fitSites(id === "cps" ? null : allSites());
}

function fitSites(sites) {
  if (!sites) { if (lastData) fitFirstView(lastData); return; }
  if (!sites.length) return;
  const q = (arr, p) => arr[Math.min(arr.length - 1, Math.max(0, Math.round(p * (arr.length - 1))))];
  const lats = sites.map((s) => s.lat).sort((a, b) => a - b);
  const lons = sites.map((s) => s.lon).sort((a, b) => a - b);
  const bounds = L.latLngBounds([q(lats, 0.01), q(lons, 0.01)], [q(lats, 0.99), q(lons, 0.99)]);
  map.fitBounds(bounds, { padding: [30, 30], maxZoom: 12, animate: !reduceMotion });
}

function otherStatusText(site) {
  const n = site.chargers.length;
  const count = (s) => site.chargers.filter((c) => c.status === s).length;
  if (n === 1) return NET_STATUS[site.chargers[0].status] || LABEL[site.chargers[0].state];
  const free = count("AVAILABLE");
  const working = site.chargers.filter((c) => c.state === "working").length;
  if (free) return `${free} of ${n} free`;
  if (count("CHARGING") === n) return "All in use";
  if (working) return `${working} of ${n} working`;
  return site.state === "dark" ? `None of ${n} reporting` : `None of ${n} working`;
}

function otherCardBody(site) {
  const box = el("div", { class: "pop" });
  if (site.place) box.append(el("p", { class: "pop-place", title: site.place, text: site.place }));
  const stale = netState(site.net) !== "live";
  box.append(el("p", { class: "pop-meta", text: `Run by ${site.operator}. ${stale ? "Last known status" : "Status"} at ${when(site.checked_ms)}.` }));
  const line = el("div", { class: "card-line" },
    el("p", { class: "pop-status" }, shapeEl(SITE_SHAPE[site.state] || "dark"), el("span", { text: otherStatusText(site) })));
  const plugs = sitePlugs(site);
  if (plugs.length) {
    const ul = el("ul", { class: "plugs", "aria-label": "Plugs" });
    for (const [plug, n] of plugs) ul.append(el("li", {}, `${plug} `, el("b", { text: `×${n}` })));
    line.append(ul);
  }
  box.append(line);
  box.append(el("div", { class: "pop-actions" },
    el("a", { class: "btn primary", href: directionsUrl(site), target: "_blank", rel: "noopener", text: "Directions" })));
  if (site.chargers.length > 1) {
    const list = el("ul", { class: "pop-chargers" });
    for (const c of site.chargers) {
      const bits = [c.kw ? `${nf0.format(c.kw)} kW` : null, c.plugs.join(", ") || null].filter(Boolean).join(", ");
      list.append(el("li", {}, shapeEl(c.state),
        el("span", { class: "pop-state", text: `${NET_STATUS[c.status] || LABEL[c.state]}, ${c.ref}` }),
        el("span", { class: "pop-detail", text: bits ? `${bits}.` : "" })));
    }
    const details = el("details", { class: "card-chargers" }, el("summary", { text: `${site.chargers.length} sockets here` }), list);
    details.open = chargersOpen;
    details.addEventListener("toggle", () => { chargersOpen = details.open; });
    box.append(details);
  }
  box.append(el("p", { class: "pop-foot", text: `Chargewatch checks ${site.operator}'s open data every 15 minutes, but doesn't keep each charger's history yet.` }));
  return box;
}

function visible(site) {
  if (!showsNet(site.net || "cps")) return false;
  if (site.state === "silent" && !showQuiet) return false;
  if (speed === "rapid" && (site.kw || 0) < 50) return false;
  return true;
}

function renderMap(d) {
  siteLayer.clearLayers();
  markers.clear();
  const order = { silent: 0, working: 1, dark: 2, mixed: 3, down: 4 };
  const sites = [...d.sites].sort((a, b) => order[a.state] - order[b.state]);
  for (const s of sites) {
    const m = L.marker([s.lat, s.lon], {
      icon: iconFor(s),
      keyboard: false,
      zIndexOffset: order[s.state] * 1000,
      title: `${s.name}: ${SITE_LABEL[s.state]}`,
    });
    m.on("click", () => { openCard(s.id); keepClearOfSheet(m.getLatLng()); });
    markers.set(s.id, { marker: m, site: s });
    if (visible(s)) m.addTo(siteLayer);
  }
  renderNetworks();
  if (sheetMode === "card" && openLoc && markers.has(openLoc)) openCard(openLoc, { refresh: true });
}

// First view: frame where most chargers are. Taking the 2nd to 98th percentile keeps
// a few far-flung island chargers from zooming the map out to the whole North Sea.
function fitFirstView(d) {
  const live = d.sites.filter((s) => s.state !== "silent");
  if (!live.length) return;
  const q = (arr, p) => arr[Math.min(arr.length - 1, Math.max(0, Math.round(p * (arr.length - 1))))];
  const lats = live.map((s) => s.lat).sort((a, b) => a - b);
  const lons = live.map((s) => s.lon).sort((a, b) => a - b);
  const bounds = L.latLngBounds([q(lats, 0.02), q(lons, 0.02)], [q(lats, 0.98), q(lons, 0.98)]);
  map.fitBounds(bounds, { padding: [20, 20], maxZoom: 12, animate: false });
  firstFit = false;
}

// "Glasgow, G5 0QW" already says Glasgow: only add the council area when it adds something.
function withArea(place, area) {
  if (!area) return place || "";
  if (place && place.toLowerCase().includes(area.toLowerCase())) return place;
  return [place, area].filter(Boolean).join(", ");
}

function showSite(loc) {
  const entry = markers.get(loc);
  if (!entry) return;
  const { marker, site } = entry;
  if (!visible(site)) {
    if (site.state === "silent") setShowQuiet(true);
    if (speed === "rapid") setSpeed("all");
  }
  openCard(loc);
  // Centre the site in the part of the map the sheet doesn't cover.
  const zoom = Math.max(map.getZoom(), 14);
  const sheetH = document.getElementById("sheet").offsetHeight || 0;
  const target = map.unproject(map.project(marker.getLatLng(), zoom).add([0, sheetH / 2]), zoom);
  if (reduceMotion) map.setView(target, zoom);
  else map.flyTo(target, zoom, { duration: 0.8 });
  document.querySelector(".map-wrap").scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "nearest" });
}

function setSpeed(value) {
  speed = value;
  document.querySelectorAll(".seg button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.speed === value)));
  if (lastData) renderMap(lastData);
  if (sheetMode === "list" && ref) renderNearby();
}
function setShowQuiet(value) {
  showQuiet = value;
  document.getElementById("show-quiet").setAttribute("aria-pressed", String(value));
  if (lastData) renderMap(lastData);
}

// --- tooltip ----------------------------------------------------------------------

const tip = document.getElementById("tip");
function showTip(x, y, title, lines) {
  tip.textContent = "";
  tip.append(el("b", { text: title }));
  for (const line of lines) tip.append(el("span", { text: line }), el("br"));
  tip.hidden = false;
  const r = tip.getBoundingClientRect();
  let left = x + 14;
  let top = y + 14;
  if (left + r.width > window.innerWidth - 8) left = x - r.width - 14;
  if (top + r.height > window.innerHeight - 8) top = y - r.height - 14;
  tip.style.left = `${Math.max(8, left)}px`;
  tip.style.top = `${Math.max(8, top)}px`;
}
function hideTip() { tip.hidden = true; }

// --- the story column ---------------------------------------------------------------

// When the feed itself has failed: what happened, in plain words. Shared with the charger page.
function outageSentences(o) {
  const out = [];
  if (o.frozen) {
    out.push(`Its statuses stopped changing ${o.start_exact ? "at" : "by"} ${when(o.start_ms)}.`);
    if (o.wiped_ms) out.push(`Then at ${when(o.wiped_ms)} it reset almost every charger to "unknown".`);
  } else {
    out.push(`At ${when(o.wiped_ms || o.start_ms)} it reset almost every charger to "unknown".`);
  }
  return out;
}

function renderNotice(d) {
  const box = document.getElementById("feed-notice");
  const o = d.feed_outage;
  box.hidden = !o;
  renderAsOf(d);
  if (!o) return;
  box.textContent = "";
  box.append(
    el("p", { class: "fn-title", text: `${o.name}'s open data feed has stopped giving live statuses` }),
    el("p", { text: [...outageSentences(o), "That's a fault in the feed, not the chargers."].join(" ") }),
    el("p", {},
      `Until it's live again, Chargewatch shows each charger's last known status, from ${when(o.start_ms)}, and none of the time since counts in its figures. `,
      el("a", { href: "https://chargeplacescotland.org/", target: "_blank", rel: "noopener", text: `${o.name}'s own map` }),
      " may still be up to date.",
    ),
  );
}

function renderAsOf(d) {
  const pill = document.getElementById("map-asof");
  const notes = [];
  if (showsNet("cps") && d && d.feed_outage) {
    notes.push(network === "cps" ? `Last known status, ${when(d.feed_outage.start_ms)}` : `ChargePlace Scotland: last known ${when(d.feed_outage.start_ms)}`);
  }
  if (network !== "cps") {
    const shown = [...netData].filter(([id]) => showsNet(id));
    if (shown.length === 1) {
      const [id, net] = shown[0];
      notes.push(`${net.operator}: ${netState(id) === "live" ? "checked" : "last known"} ${timeFmt.format(net.t_ms)}`);
    } else if (shown.length) {
      notes.push(`Other networks checked ${timeFmt.format(Math.max(...shown.map(([, n]) => n.t_ms)))}`);
    }
  }
  pill.hidden = !notes.length;
  pill.textContent = notes.join(". ");
}

function renderClock(d) {
  const o = d.feed_outage;
  const parts = o
    ? [`Feed down. Last known status from ${when(o.start_ms)}, last checked ${when(d.now_ms)}.`]
    : [`Status at ${when(d.now_ms)}.`];
  if (d.schedule_minutes) {
    if (!o) parts.push(`Checked about every ${d.schedule_minutes} minutes since ${when(d.first_data_ms)}.`);
    const age = Date.now() - d.now_ms;
    if (age > 3 * d.schedule_minutes * 60_000) parts.push(`The last check was ${span(age)} ago, so updates may be delayed.`);
  } else {
    parts.push(`Tracking since ${when(d.first_data_ms)}${d.source ? `, from ${d.source}` : ""}.`);
    if (!d.collector_running) parts.push("The collector isn't running, so this is the last status saved.");
  }
  document.getElementById("clock").textContent = parts.join(" ");
}

function renderLede(d) {
  const n = d.now;
  const h1 = document.getElementById("lede-title");
  h1.textContent = "";
  if (!n.chargers) {
    h1.textContent = "No chargers are reporting yet.";
    return;
  }
  const past = Boolean(d.feed_outage);
  h1.append(
    el("span", { class: "big", text: pct(n.working / n.chargers) }),
    past
      ? ` of the ${nf0.format(n.chargers)} public chargers still on ChargePlace Scotland were fully working when its feed last gave live statuses.`
      : ` of the ${nf0.format(n.chargers)} public chargers still on ChargePlace Scotland are fully working right now.`,
  );
  const sub = document.getElementById("lede-sub");
  sub.textContent = "";
  const one = (k, a, b) => (n[k] === 1 ? a : b);
  sub.append(
    el("b", { text: nf0.format(n.broken) }), ` ${past ? one("broken", "was", "were") : one("broken", "is", "are")} out of order, `,
    el("b", { text: nf0.format(n.partial) }), ` ${past ? "had" : one("partial", "has", "have")} a socket down and `,
    el("b", { text: nf0.format(n.dark) }), ` ${past ? one("dark", "wasn't", "weren't") : one("dark", "isn't", "aren't")} reporting a status at all.`,
  );
}

function renderBoard(d) {
  const board = document.getElementById("board");
  board.textContent = "";
  const groups = { working: [], partial: [], broken: [], dark: [] };
  for (const s of d.sites) {
    for (const c of s.chargers) {
      if (groups[c.state]) groups[c.state].push({ c, s });
    }
  }
  STATE_ORDER.forEach((state, gi) => {
    if (gi && groups[state].length) board.append(el("span", { class: "board-break", "aria-hidden": "true" }));
    for (const { c, s } of groups[state]) {
      const b = el("button", {
        type: "button", class: "dot", role: "listitem",
        "aria-label": `${s.name}, charger ${c.ref}: ${LABEL[state]}`,
        "data-loc": s.id, "data-ref": c.ref,
      });
      b.innerHTML = shapeSvg(state); // fixed markup only
      board.append(b);
    }
  });
  const key = document.getElementById("key");
  key.textContent = "";
  const counts = { working: d.now.working, partial: d.now.partial, broken: d.now.broken, dark: d.now.dark };
  for (const state of STATE_ORDER) {
    key.append(el("li", {}, shapeEl(state), el("span", { text: `${LABEL[state]} ` }), el("b", { text: nf0.format(counts[state]) })));
  }
}

const boardEl = document.getElementById("board");
function dotInfo(btn) {
  if (!lastData) return null;
  const entry = markers.get(btn.dataset.loc);
  if (!entry) return null;
  const c = entry.site.chargers.find((x) => x.ref === btn.dataset.ref);
  return { site: entry.site, c };
}
boardEl.addEventListener("pointerover", (e) => {
  const btn = e.target.closest(".dot");
  if (!btn) return;
  const info = dotInfo(btn);
  if (!info) return;
  const lines = [LABEL[info.c.state]];
  if (info.site.area) lines.push(info.site.area);
  showTip(e.clientX, e.clientY, info.site.name, lines);
});
boardEl.addEventListener("pointermove", (e) => {
  if (!tip.hidden && e.target.closest(".dot")) {
    tip.style.left = `${Math.min(e.clientX + 14, window.innerWidth - tip.offsetWidth - 8)}px`;
    tip.style.top = `${e.clientY + 14}px`;
  }
});
boardEl.addEventListener("pointerout", hideTip);
boardEl.addEventListener("click", (e) => {
  const btn = e.target.closest(".dot");
  if (btn) { hideTip(); showSite(btn.dataset.loc); }
});

function renderWindows(d) {
  for (const slot of document.querySelectorAll(".window-slot")) {
    slot.textContent = "";
    const group = el("div", { class: "window", role: "group", "aria-label": "Time period for these figures" });
    WINDOWS.forEach((w, i) => {
      const ok = windowAvailable(d, i);
      const unlock = i ? d.first_data_ms + WINDOWS[i - 1].hours * 3_600_000 : null;
      group.append(el("button", {
        type: "button",
        "aria-pressed": String(w.key === windowKey),
        disabled: ok ? null : "",
        title: ok ? null : `Available from ${when(unlock)}, once there's more than ${WINDOWS[i - 1].label} of data`,
        text: w.label,
        onclick: () => { windowKey = w.key; windowChosen = true; load(); },
      }));
    });
    slot.append(group);
  }
  const locked = WINDOWS.map((w, i) => ({ w, i })).filter(({ i }) => !windowAvailable(d, i));
  const note = document.getElementById("window-note");
  note.hidden = !locked.length;
  note.textContent = locked.length
    ? "Longer periods open up as data builds: " +
      locked.map(({ w, i }) => `${w.label} from ${when(d.first_data_ms + WINDOWS[i - 1].hours * 3_600_000)}`).join(", ") + "."
    : "";
}

function renderPeriod(d) {
  const title = document.getElementById("period-title");
  const windowHours = { "24h": 24, "7d": 168, "30d": 720 }[d.window];
  const label = { "24h": "24 hours", "7d": "7 days", "30d": "30 days" }[d.window];
  title.textContent = d.tracked_hours < windowHours
    ? `Since tracking began ${span(d.now_ms - d.first_data_ms)} ago`
    : `Over the last ${label}`;
  const p = d.period;
  const dl = document.getElementById("period");
  dl.textContent = "";
  const rows = [
    ["Time sockets were working", pct1(p.working)],
    ["Time out of order", pct1(p.broken)],
    ["Time with no signal", pct1(p.dark)],
    ["Time in use, charging a car", pct1(p.in_use)],
    ["Status changes seen", nf0.format(p.changes)],
  ];
  for (const [k, v] of rows) dl.append(el("dt", { text: k }), el("dd", { text: v }));
  const note = document.getElementById("regs-note");
  if (p.working == null && d.feed_outage) {
    note.textContent = "No figures yet: the feed hasn't given live statuses for any of the time Chargewatch has been tracking it.";
  } else if (p.working == null) {
    note.textContent = "The time figures fill in after the second poll of the feeds.";
  } else {
    note.textContent = `The charging regulations' reliability rule counts a socket with no signal as reliable. Counted that way, sockets here worked ${pct1(p.as_regulations_count_it)} of the time rather than ${pct1(p.working)}.`;
  }
}

function renderOutages(d) {
  const sec = document.getElementById("outages");
  const list = document.getElementById("outage-list");
  sec.hidden = !(d.outages && d.outages.length);
  list.textContent = "";
  for (const o of d.outages || []) {
    const end = o.end_ms || d.now_ms;
    const from = `${when(o.start_ms)}${o.frozen && !o.start_exact ? " or earlier" : ""}`;
    const head = o.end_ms ? `${from} to ${when(o.end_ms)}` : `Since ${from}`;
    const what = [];
    if (o.frozen) what.push("Statuses stopped changing.");
    if (o.wiped_ms) what.push(`At ${when(o.wiped_ms)} almost every charger reset to "unknown".`);
    list.append(el("li", {},
      el("b", { text: head }),
      el("span", { text: `. ${span(end - o.start_ms)}${o.end_ms ? "" : " so far"}. ${what.join(" ")}` }),
    ));
  }
}

function renderBroken(d) {
  document.getElementById("broken-title").textContent = d.feed_outage ? "Out of order when the feed stopped" : "Out of order now";
  const list = document.getElementById("broken-list");
  list.textContent = "";
  const intro = document.getElementById("broken-intro");
  if (!d.out_of_action_total) {
    intro.textContent = "No chargers are reporting out of order right now.";
    return;
  }
  const n = d.out_of_action_total;
  intro.textContent = `${nf0.format(n)} ${n === 1 ? "charger" : "chargers"} ${d.feed_outage ? (n === 1 ? "was" : "were") : (n === 1 ? "is" : "are")} reporting out of order, longest first. Times with a + were already out of order when tracking began.`;
  const shown = brokenExpanded ? d.out_of_action : d.out_of_action.slice(0, 10);
  for (const c of shown) {
    const dur = (d.as_of_ms || d.now_ms) - c.since;
    const detail = withArea(c.place, c.area);
    const more = [c.owner ? `Owned by ${c.owner}` : null, c.kw ? `${nf0.format(c.kw)} kW` : null].filter(Boolean).join(". ");
    const li = el("li", {}, el("button", { type: "button", onclick: () => showSite(c.loc) },
      el("span", { class: "l-name", text: c.site }),
      el("span", { class: "l-when", text: `${shortSpan(dur)}${c.known ? "" : "+"}` }),
      el("span", { class: "l-detail", text: [detail, more].filter(Boolean).join(". ") }),
    ));
    if (dur >= REPORT_AFTER_MS && c.id) {
      li.classList.add("with-report");
      li.append(el("a", { class: "l-report", href: chargerUrl(c.id, "#report"), text: "Report it" }));
    }
    list.append(li);
  }
  document.querySelectorAll(".broken .more, .broken .more-note").forEach((n) => n.remove());
  if (!brokenExpanded && d.out_of_action.length > shown.length) {
    list.after(el("button", {
      type: "button", class: "more",
      text: `Show ${d.out_of_action.length === d.out_of_action_total ? "all" : "the longest"} ${d.out_of_action.length}`,
      onclick: () => { brokenExpanded = true; renderBroken(lastData); },
    }));
  } else if (d.out_of_action_total > d.out_of_action.length) {
    list.after(el("p", { class: "section-intro more-note", text: `Showing the ${d.out_of_action.length} out the longest. The map shows them all.` }));
  }
}

function renderAreas(d) {
  const body = document.getElementById("area-rows");
  body.textContent = "";
  const rows = d.areas.filter((a) => a.chargers > 0)
    .map((a) => ({ ...a, share: a.working_now / a.chargers }))
    .sort((a, b) => b.share - a.share || b.chargers - a.chargers);
  for (const a of rows) {
    const bar = el("div", { class: "share-bar", "aria-hidden": "true" });
    for (const [state, n] of [["working", a.working_now], ["partial", a.partial_now], ["broken", a.broken_now], ["dark", a.dark_now]]) {
      if (n) bar.append(el("span", { class: `b-${state}`, style: `flex: ${n} 1 0` }));
    }
    const label = `${a.working_now} fully working, ${a.partial_now} with a socket down, ${a.broken_now} out of order, ${a.dark_now} with no signal`;
    const tr = el("tr", {},
      el("th", { scope: "row", text: a.area }),
      el("td", { class: "num", text: nf0.format(a.chargers) }),
      el("td", { title: label }, el("div", { class: "share" }, bar, el("span", { class: "share-pct", text: pct(a.share) }))),
      el("td", { class: "num opt", text: a.silent ? nf0.format(a.silent) : "–" }),
    );
    tr.querySelector("td[title]").setAttribute("aria-label", label);
    body.append(tr);
  }
}

function renderQuiet(d) {
  const q = d.gone_quiet;
  const p = document.getElementById("quiet-text");
  p.textContent = "";
  if (!q.chargers) {
    p.textContent = "Every charger in the feed is still reporting.";
    return;
  }
  p.append(
    el("b", { text: nf0.format(q.chargers) }),
    ` more chargers are still listed by ChargePlace Scotland but haven't reported anything for at least ${d.silent_days} days${q.median_ms ? `, half of them since before ${monthFmt.format(q.median_ms)}` : ""}. ChargePlace Scotland is closing, and councils are moving their chargers to other networks: EZO in the north-east and Highland, ScottishPower in Argyll and the islands, WattStop in Edinburgh. Chargewatch doesn't read those networks yet, so these chargers are left out of the other figures.`,
  );
  const list = document.getElementById("quiet-list");
  list.textContent = "";
  const rows = d.areas.filter((a) => a.silent > 0).sort((a, b) => b.silent - a.silent);
  for (const a of rows) {
    list.append(el("li", {},
      el("span", {}, el("span", { text: a.area }), " ", el("span", { class: "q-when", text: a.silent_since_ms ? `mostly since ${monthFmt.format(a.silent_since_ms)}` : "" })),
      el("span", { class: "q-n", text: nf0.format(a.silent) }),
    ));
  }
}

// --- the official figures -------------------------------------------------------------

function periodPhrase(d) {
  const windowHours = { "24h": 24, "7d": 168, "30d": 720 }[d.window];
  const label = { "24h": "24 hours", "7d": "7 days", "30d": "30 days" }[d.window];
  return d.tracked_hours < windowHours ? "since tracking began" : `over the last ${label}`;
}

function renderOfficial(d) {
  const section = document.querySelector(".official");
  const c = d.comparison;
  section.hidden = !c;
  if (!c) return;
  const p = d.period;
  const intro = document.getElementById("official-intro");
  intro.textContent = "";
  intro.append(
    `ChargePlace Scotland's own figures say its chargers were up `, el("b", { text: pubPct(c.network_uptime) }),
    ` of the time in ${c.label}, and rate ${nf0.format(c.chargers_rated_99)} of its ${nf0.format(c.chargers_rated)} chargers at 99% or better.`,
  );
  if (p.working != null) {
    intro.append(
      ` Chargewatch measured sockets working `, el("b", { text: pct1(p.working) }), ` of the time ${periodPhrase(d)}.`,
      ` Count no signal as working, as ChargePlace Scotland does, and that becomes `, el("b", { text: pct1(p.as_regulations_count_it) }),
      Math.abs(p.as_regulations_count_it * 100 - c.network_uptime) < 5
        ? ", close to the official figure. Most of the gap is chargers that aren't talking to the network."
        : ".",
    );
  }

  const legend = document.getElementById("official-legend");
  legend.textContent = "";
  for (const [cls, text] of [
    ["db-measured", "Chargewatch: working"],
    ["db-counted", "Chargewatch, counting no signal as working"],
    ["db-published", `ChargePlace Scotland, ${c.label}`],
  ]) legend.append(el("li", {}, el("span", { class: `lg ${cls}`, "aria-hidden": "true" }), el("span", { text })));

  const box = document.getElementById("dumbbell");
  box.textContent = "";
  const rows = d.areas.filter((a) => a.published != null && a.rel != null && a.chargers > 0)
    .map((a) => ({ ...a, gap: a.published - a.rel * 100 }))
    .sort((a, b) => b.gap - a.gap);
  if (!rows.length) {
    box.append(el("p", { class: "chart-empty", text: d.feed_outage
      ? "The comparison needs time when the feed was live, and there hasn't been any yet."
      : "The comparison fills in after the second poll of the feed." }));
  } else {
    const axis = el("div", { class: "db-axis", "aria-hidden": "true" }, el("span"));
    const scale = el("div", { class: "db-scale" });
    for (const v of [0, 25, 50, 75, 100]) scale.append(el("span", { style: `left:${v}%`, text: `${v}%` }));
    axis.append(scale);
    box.append(axis);
    const list = el("div", { role: "list" });
    for (const a of rows) {
      const measured = a.rel * 100;
      const counted = a.rel_no_signal_counted * 100;
      const label = `${a.area}: ChargePlace Scotland ${pubPct(a.published)}, Chargewatch working ${pct1(a.rel)}, or ${pct1(a.rel_no_signal_counted)} counting no signal as working`;
      const track = el("div", { class: "db-track" });
      for (const v of [25, 50, 75]) track.append(el("span", { class: "db-grid", style: `left:${v}%` }));
      const lo = Math.min(measured, a.published);
      const hi = Math.max(measured, a.published);
      track.append(
        el("span", { class: "db-gap", style: `left:${lo}%;width:${hi - lo}%` }),
        el("span", { class: "db-mark db-counted", style: `left:${counted}%` }),
        el("span", { class: "db-mark db-published", style: `left:${a.published}%` }),
        el("span", { class: "db-mark db-measured", style: `left:${measured}%` }),
      );
      const row = el("div", { class: "db-row", role: "listitem", tabindex: "0", "aria-label": label },
        el("span", { class: "db-name", text: a.area }), track);
      const show = (x, y) => showTip(x, y, a.area, [
        `ChargePlace Scotland, ${c.label}: ${pubPct(a.published)}`,
        `Chargewatch, working: ${pct1(a.rel)}`,
        `Counting no signal as working: ${pct1(a.rel_no_signal_counted)}`,
        `${nf0.format(a.chargers)} chargers reporting`,
      ]);
      row.addEventListener("pointermove", (e) => show(e.clientX, e.clientY));
      row.addEventListener("pointerleave", hideTip);
      row.addEventListener("focus", () => { const r = row.getBoundingClientRect(); show(r.left + r.width / 2, r.bottom); });
      row.addEventListener("blur", hideTip);
      list.append(row);
    }
    box.append(list);
  }
  document.getElementById("dumbbell-caption").textContent =
    `Share of time working, by council area: Chargewatch ${periodPhrase(d)}, ChargePlace Scotland for ${c.label}`;

  const title = document.getElementById("silent-rated-title");
  title.textContent = "Rated 99% or better while silent";
  const sIntro = document.getElementById("silent-rated-intro");
  const sList = document.getElementById("silent-rated");
  sList.textContent = "";
  if (!c.silent_rated_total) {
    sIntro.textContent = `No charger that was silent all through ${c.label} was rated 99% or better.`;
  } else {
    sIntro.textContent = `${nf0.format(c.silent_rated_total)} ${c.silent_rated_total === 1 ? "charger was" : "chargers were"} rated 99% or better for ${c.label}, although the feed hadn't heard from ${c.silent_rated_total === 1 ? "it" : "them"} since before the month began.`;
    for (const x of c.silent_rated) {
      sList.append(el("li", {}, el("button", { type: "button", onclick: () => showSite(x.loc) },
        el("span", { class: "l-name", text: x.site }),
        el("span", { class: "l-when", text: pubPct(x.pub) }),
        el("span", { class: "l-detail", text: `${x.area ? `${x.area}. ` : ""}Last heard ${dateFmt.format(x.heard)}. Charger ${x.ref}.` }),
      )));
    }
  }
  const counts = document.getElementById("official-counts");
  const ns = c.no_signal_now;
  const oo = c.out_of_order_now;
  counts.textContent = `Of the ${nf0.format(ns.in_report)} chargers with no signal right now that appear in the ${c.label} report, ${nf0.format(ns.rated_99)} were rated 99% or better. So were ${nf0.format(oo.rated_99)} of the ${nf0.format(oo.in_report)} that are out of order now.`;

  const caveat = document.getElementById("official-caveat");
  caveat.textContent = `${c.label} is the latest month ChargePlace Scotland has published, so the periods don't match, and a charger can break after a good month. Chargers that were already silent before the month began don't have that excuse. Source: `;
  caveat.append(el("a", { href: c.summary_url, text: `ChargePlace Scotland network performance summary, ${c.label}` }), ".");
}

// --- official figures over time ----------------------------------------------------------

const monthName = new Intl.DateTimeFormat("en-GB", { month: "long", year: "numeric", timeZone: "UTC" });
const monthShort = new Intl.DateTimeFormat("en-GB", { month: "short", year: "2-digit", timeZone: "UTC" });
const monthMs = (m) => Date.UTC(Number(m.slice(0, 4)), Number(m.slice(5, 7)) - 1, 1);
let historyArea = "";

function historySeries(hist, area) {
  // One entry per calendar month from first to last, with gaps where nothing was published.
  if (!hist.length) return [];
  const byMonth = new Map(hist.map((h) => [h.m, h]));
  const out = [];
  let [y, mo] = hist[0].m.split("-").map(Number);
  const last = hist[hist.length - 1].m;
  for (;;) {
    const key = `${y}-${String(mo).padStart(2, "0")}`;
    const h = byMonth.get(key);
    let up = null;
    let n = null;
    if (h) {
      if (area) {
        const a = h.areas[area];
        if (a) [up, n] = a;
      } else {
        up = h.up;
        n = h.n;
      }
    }
    out.push({ m: key, t: monthMs(key), up, n, copied: !!(h && h.copied) });
    if (key === last) break;
    mo += 1;
    if (mo > 12) { mo = 1; y += 1; }
  }
  return out;
}

function drawMonthly(box, pts, opts) {
  box.textContent = "";
  const W = Math.max(300, box.clientWidth || 560);
  const H = 200;
  const m = { t: 12, r: 14, b: 24, l: opts.left || 44 };
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", opts.label);
  const add = (tag, attrs, parent = svg) => {
    const n = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    parent.append(n);
    return n;
  };
  const x0 = pts[0].t;
  const x1 = pts[pts.length - 1].t;
  const X = (t) => m.l + ((t - x0) / Math.max(1, x1 - x0)) * (W - m.l - m.r);
  const Y = (v) => m.t + (1 - (v - opts.min) / (opts.max - opts.min)) * (H - m.t - m.b);
  const grid = add("g", { class: "grid" });
  const axis = add("g", { class: "axis" });
  for (const v of opts.ticks) {
    if (v > opts.min) add("line", { x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v) }, grid);
    const t = add("text", { x: m.l - 6, y: Y(v) + 4, "text-anchor": "end" }, axis);
    t.textContent = opts.tickFmt(v);
  }
  add("line", { class: "base", x1: m.l, x2: W - m.r, y1: Y(opts.min), y2: Y(opts.min) });
  for (const p of pts) {
    if (p.m.endsWith("-01")) {
      const t = add("text", { x: X(p.t), y: H - 6, "text-anchor": "middle" }, axis);
      t.textContent = p.m.slice(0, 4);
    }
  }
  if (opts.marker) {
    const mx = X(monthMs(opts.marker.month));
    add("line", { class: "marker-line", x1: mx, x2: mx, y1: m.t, y2: H - m.b });
    const lbl = add("text", { class: "marker-label", x: mx - 4, y: m.t + 10, "text-anchor": "end" });
    lbl.textContent = opts.marker.text;
  }
  // The line, broken where a month is missing.
  let d = "";
  let pen = false;
  for (const p of pts) {
    const v = p[opts.key];
    if (v == null) { pen = false; continue; }
    d += `${pen ? "L" : "M"}${X(p.t).toFixed(1)},${Y(v).toFixed(1)}`;
    pen = true;
  }
  add("path", { class: "line", d, style: "stroke:var(--ink)" });
  for (const p of pts) {
    if (p[opts.key] == null || !(p.copied && opts.showCopied)) continue;
    add("circle", { class: "pt-copied", cx: X(p.t), cy: Y(p[opts.key]), r: 4 });
  }
  const lastPt = [...pts].reverse().find((p) => p[opts.key] != null);
  if (lastPt) add("circle", { class: "pt", cx: X(lastPt.t), cy: Y(lastPt[opts.key]), r: 4 });
  const cross = add("line", { class: "cross", y1: m.t, y2: H - m.b, x1: 0, x2: 0, visibility: "hidden" });
  const hit = add("rect", { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: "transparent" });
  box.append(svg);
  return { svg, X, W, cross, hit };
}

function renderHistory(d) {
  const wrap = document.getElementById("history");
  const hist = d.official_history || [];
  wrap.hidden = !hist.length;
  if (!hist.length) return;
  const select = document.getElementById("history-area");
  if (select.options.length <= 1) {
    const names = [...new Set(hist.flatMap((h) => Object.keys(h.areas)))].sort();
    for (const n of names) select.append(el("option", { value: n, text: n }));
    select.addEventListener("change", () => { historyArea = select.value; renderHistory(lastData); });
  }
  select.value = historyArea;
  const pts = historySeries(hist, historyArea);
  const ups = pts.filter((p) => p.up != null);
  const ns = pts.filter((p) => p.n != null);
  if (!ups.length) return;
  const place = historyArea || "Scotland";

  const peak = ns.reduce((a, b) => (b.n > a.n ? b : a), ns[0]);
  const lastN = ns[ns.length - 1];
  const lastUp = ups[ups.length - 1];
  const minUp = Math.min(...ups.map((p) => p.up));
  const maxUp = Math.max(...ups.map((p) => p.up));
  const intro = document.getElementById("history-intro");
  intro.textContent = "";
  if (peak && lastN) {
    intro.append(
      `ChargePlace Scotland listed `, el("b", { text: nf0.format(peak.n) }), ` chargers in ${place} at the most, in ${monthName.format(peak.t)}, and `,
      el("b", { text: nf0.format(lastN.n) }), ` in ${monthName.format(lastN.t)}. `,
    );
  }
  intro.append(`Its published uptime for ${place} has stayed between ${pubPct(minUp)} and ${pubPct(maxUp)} since ${monthName.format(ups[0].t)}, and was ${pubPct(lastUp.up)} in ${monthName.format(lastUp.t)}.`);

  const floor = Math.max(0, Math.floor((minUp - 1) / 5) * 5);
  const upTicks = [];
  for (let v = floor; v <= 100; v += floor >= 85 ? 5 : 10) upTicks.push(v);
  if (upTicks[upTicks.length - 1] !== 100) upTicks.push(100);
  const formatChange = hist.some((h) => h.m === "2025-01") ? { month: "2025-01", text: "New format" } : null;
  const a = drawMonthly(document.getElementById("hist-up"), pts, {
    key: "up", min: floor, max: 100, ticks: upTicks, tickFmt: (v) => `${v}%`, marker: formatChange, showCopied: true,
    label: `Line chart of ChargePlace Scotland's published monthly uptime for ${place}, between ${pubPct(minUp)} and ${pubPct(maxUp)}.`,
  });
  const maxN = Math.max(...ns.map((p) => p.n));
  const stepN = maxN > 2000 ? 1000 : maxN > 400 ? 100 : maxN > 100 ? 50 : maxN > 40 ? 10 : 5;
  const topN = Math.ceil((maxN * 1.05) / stepN) * stepN;
  const nTicks = [];
  for (let v = 0; v <= topN; v += stepN) nTicks.push(v);
  while (nTicks.length > 6) nTicks.splice(1, nTicks.length, ...nTicks.filter((_, i) => i % 2 === 0).slice(1));
  const b = drawMonthly(document.getElementById("hist-n"), pts, {
    key: "n", min: 0, max: topN, ticks: nTicks, tickFmt: (v) => nf0.format(v), left: 48,
    label: `Line chart of the number of chargers ChargePlace Scotland listed in ${place} each month, from ${nf0.format(peak ? peak.n : 0)} at most to ${nf0.format(lastN ? lastN.n : 0)}.`,
  });
  // Hovering either chart shows the month in both.
  for (const chart of [a, b]) {
    chart.hit.addEventListener("pointermove", (e) => {
      const r = chart.svg.getBoundingClientRect();
      const px = ((e.clientX - r.left) / r.width) * chart.W;
      let best = pts[0];
      for (const p of pts) if (Math.abs(chart.X(p.t) - px) < Math.abs(chart.X(best.t) - px)) best = p;
      for (const c of [a, b]) {
        c.cross.setAttribute("x1", c.X(best.t));
        c.cross.setAttribute("x2", c.X(best.t));
        c.cross.setAttribute("visibility", "visible");
      }
      const lines = best.up == null && best.n == null
        ? ["No summary for this month"]
        : [`Uptime ${pubPct(best.up)}`, `${best.n == null ? "–" : nf0.format(best.n)} chargers listed`];
      if (best.copied) lines.push("Most areas repeat the month before");
      showTip(e.clientX, e.clientY, `${place}, ${monthName.format(best.t)}`, lines);
    });
    chart.hit.addEventListener("pointerleave", () => {
      for (const c of [a, b]) c.cross.setAttribute("visibility", "hidden");
      hideTip();
    });
  }
  const dec = hist.find((h) => h.m === "2024-12");
  const jan = hist.find((h) => h.m === "2025-01");
  const parts = [];
  if (dec && jan && dec.up != null && jan.up != null) {
    parts.push(`From January 2025 the monthly figures come in a new format, and Scotland's uptime jumps from ${pubPct(dec.up)} to ${pubPct(jan.up)} the same month.`);
  }
  if (hist.some((h) => h.copied)) parts.push("Hollow points mark months where most areas repeat the previous month's uptime exactly, which looks like a copying slip.");
  parts.push("Gaps are months without a summary Chargewatch could read.");
  document.getElementById("history-note").textContent = parts.join(" ");
}

// --- trend chart ---------------------------------------------------------------------

const SERIES = [
  { key: "working", label: "Working", color: "var(--working)" },
  { key: "dark", label: "No signal", color: "var(--dark)" },
  { key: "broken", label: "Out of order", color: "var(--broken)" },
];

function renderTrend(d) {
  const box = document.getElementById("trend");
  box.textContent = "";
  const pts = d.timeline;
  if (pts.length < 2) {
    box.append(el("p", { class: "chart-empty", text: d.feed_outage
      ? "Nothing to chart yet: the feed hasn't given live statuses for any of the time Chargewatch has been tracking it."
      : "The chart fills in as polls build up. Leave the collector running." }));
    return;
  }
  const legend = el("ul", { class: "legend" });
  for (const s of SERIES) legend.append(el("li", {}, el("i", { style: `background:${s.color}` }), el("span", { text: s.label })));
  box.append(legend);

  const W = Math.max(320, box.clientWidth || 800);
  const H = 240;
  const m = { t: 10, r: 92, b: 26, l: 40 };
  const x0 = pts[0].t;
  const x1 = pts[pts.length - 1].t;
  const X = (t) => m.l + ((t - x0) / Math.max(1, x1 - x0)) * (W - m.l - m.r);
  const Y = (v) => m.t + (1 - v) * (H - m.t - m.b);
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("role", "img");
  const last = pts[pts.length - 1];
  svg.setAttribute("aria-label", `Line chart of the share of sockets working, with no signal and out of order. Latest: ${pct(last.working)} working, ${pct(last.dark)} no signal, ${pct(last.broken)} out of order.`);
  const add = (tag, attrs, parent = svg) => {
    const n = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    parent.append(n);
    return n;
  };
  const grid = add("g", { class: "grid" });
  const axis = add("g", { class: "axis" });
  for (const v of [0, 0.25, 0.5, 0.75, 1]) {
    if (v > 0) add("line", { x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v) }, grid);
    const t = add("text", { x: m.l - 6, y: Y(v) + 4, "text-anchor": "end" }, axis);
    t.textContent = `${v * 100}%`;
  }
  add("line", { class: "base", x1: m.l, x2: W - m.r, y1: Y(0), y2: Y(0) });
  const spanMs = x1 - x0;
  if (spanMs > 2 * 86_400_000) {
    // Over a few days: one label per day, at midnight, spaced so they never collide.
    const minGap = 48;
    let lastX = -Infinity;
    const day = new Date(x0);
    day.setHours(24, 0, 0, 0);
    for (; day.getTime() < x1; day.setDate(day.getDate() + 1)) {
      const x = X(day.getTime());
      if (x - lastX < minGap || x < m.l + 22 || x > W - m.r - 22) continue;
      add("line", { class: "tick", x1: x, x2: x, y1: Y(0), y2: Y(0) + 4, style: "stroke:var(--rule-strong)" }, axis);
      add("text", { x, y: H - 6, "text-anchor": "middle" }, axis).textContent = dayFmt.format(day);
      lastX = x;
    }
  } else {
    const ticks = 5;
    for (let i = 0; i <= ticks; i++) {
      const t = x0 + (spanMs * i) / ticks;
      const label = add("text", { x: X(t), y: H - 6, "text-anchor": i === 0 ? "start" : i === ticks ? "end" : "middle" }, axis);
      label.textContent = timeFmt.format(t);
    }
  }
  const ends = [];
  for (const s of SERIES) {
    const dPath = pts.map((p, i) => `${i ? "L" : "M"}${X(p.t).toFixed(1)},${Y(p[s.key]).toFixed(1)}`).join("");
    add("path", { class: "line", d: dPath, style: `stroke:${s.color}` });
    ends.push({ s, y: Y(last[s.key]) });
  }
  // End labels, nudged apart so they never overlap.
  ends.sort((a, b) => a.y - b.y);
  for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 15) ends[i].y = ends[i - 1].y + 15;
  for (const e of ends) {
    const t = add("text", { class: "end-label", x: W - m.r + 8, y: e.y + 4 });
    t.textContent = `${e.s.label} ${pct(last[e.s.key])}`;
  }
  const cross = add("line", { class: "cross", y1: m.t, y2: H - m.b, x1: 0, x2: 0, visibility: "hidden" });
  const hit = add("rect", { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: "transparent" });
  hit.addEventListener("pointermove", (e) => {
    const r = svg.getBoundingClientRect();
    const px = ((e.clientX - r.left) / r.width) * W;
    let best = pts[0];
    for (const p of pts) if (Math.abs(X(p.t) - px) < Math.abs(X(best.t) - px)) best = p;
    cross.setAttribute("x1", X(best.t));
    cross.setAttribute("x2", X(best.t));
    cross.setAttribute("visibility", "visible");
    showTip(e.clientX, e.clientY, when(best.t), [
      `Working ${pct1(best.working)}`, `No signal ${pct1(best.dark)}`, `Out of order ${pct1(best.broken)}`,
      `${nf0.format(best.sockets)} sockets`,
    ]);
  });
  hit.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); hideTip(); });
  box.append(svg);
}

// --- search and near me ----------------------------------------------------------------

let ref = null;          // the point distances are measured from: { lat, lon, label }
let refMarker = null;
const PIN_SVG = '<svg viewBox="0 0 24 32" aria-hidden="true"><path d="M12 1C6 1 1.5 5.4 1.5 11.2 1.5 19 12 31 12 31s10.5-12 10.5-19.8C22.5 5.4 18 1 12 1z" class="pin-body"/><circle class="pin-dot" cx="12" cy="11.5" r="4.2"/></svg>';
const PLACE_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2C8 2 5 5 5 9c0 5.2 7 13 7 13s7-7.8 7-13c0-4-3-7-7-7z" fill="none" stroke-width="2" style="stroke:var(--ink-2)"/><circle cx="12" cy="9" r="2.4" style="fill:var(--ink-2);stroke:none"/></svg>';
const USER_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9" fill="#1b5fd1" fill-opacity="0.18"/><circle cx="12" cy="12" r="5" fill="#1b5fd1" stroke="#fff" stroke-width="2"/></svg>';

const sheet = document.getElementById("sheet");
const sheetBody = document.getElementById("sheet-body");

function setSheet(mode, title, dist = "") {
  sheetMode = mode;
  document.getElementById("sheet-title").textContent = title;
  document.getElementById("sheet-dist").textContent = dist;
  document.getElementById("sheet-back").hidden = !(mode === "card" && ref);
  sheetBody.textContent = "";
  sheetBody.scrollTop = 0;
  sheet.hidden = false;
}

function closeSheet() {
  sheet.hidden = true;
  sheetMode = null;
  openLoc = null;
  markSelected(null);
  ref = null;
  if (refMarker) { refMarker.remove(); refMarker = null; }
}

// If a tapped site ends up under the sheet, slide the map up so it stays in view.
function keepClearOfSheet(latlng) {
  const sheetH = sheet.hidden ? 0 : sheet.offsetHeight;
  const size = map.getSize();
  const pt = map.latLngToContainerPoint(latlng);
  const limit = size.y - sheetH - 30;
  if (pt.y > limit) map.panBy([0, pt.y - limit + 20], { animate: !reduceMotion });
}

let selectedRing = null;
function markSelected(site) {
  if (selectedRing) selectedRing.remove();
  selectedRing = site ? L.circleMarker([site.lat, site.lon], {
    radius: 15, color: "#0f2a30", className: "sel-ring", weight: 3, fill: false, interactive: false,
  }).addTo(map) : null;
}

function openCard(loc, opts = {}) {
  const entry = markers.get(loc);
  if (!entry || !lastData) return;
  const site = lastData.sites.find((x) => x.id === loc) || entry.site;
  const keepScroll = opts.refresh ? sheetBody.scrollTop : 0;
  if (!opts.refresh && loc !== openLoc) chargersOpen = false;
  openLoc = loc;
  setSheet("card", site.name, ref ? miles(distanceM(ref.lat, ref.lon, site.lat, site.lon)) : "");
  sheetBody.append(cardBody(site, lastData));
  sheetBody.scrollTop = keepScroll;
  markSelected(site);
}

function setReference(r) {
  ref = r;
  if (refMarker) refMarker.remove();
  const icon = L.divIcon({ className: "pin-icon", html: r.user ? USER_SVG : PIN_SVG, iconSize: r.user ? [22, 22] : [24, 32], iconAnchor: r.user ? [11, 11] : [12, 31] });
  refMarker = L.marker([r.lat, r.lon], { icon, keyboard: false, zIndexOffset: 9000, title: r.user ? "You are here" : r.label }).addTo(map);
  const nearest = renderNearby();
  const pts = [[r.lat, r.lon], ...nearest.slice(0, 5).map((x) => [x.site.lat, x.site.lon])];
  // Leave room for the search bar above and the sheet below.
  map.fitBounds(L.latLngBounds(pts), { paddingTopLeft: [40, 80], paddingBottomRight: [40, (sheet.offsetHeight || 200) + 30], maxZoom: 15, animate: !reduceMotion });
  document.querySelector(".map-wrap").scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "nearest" });
}

function renderNearby() {
  if (!ref || !lastData) return [];
  const rapid = speed === "rapid";
  const nearest = allSites()
    .filter((s) => (s.state === "working" || s.state === "mixed") && (!rapid || (s.kw || 0) >= 50))
    .map((site) => ({ site, m: distanceM(ref.lat, ref.lon, site.lat, site.lon) }))
    .sort((a, b) => a.m - b.m)
    .slice(0, 12);
  setSheet("list", `Working ${rapid ? "rapid chargers" : "chargers"} near ${ref.user ? "you" : ref.label}`);
  sheetBody.append(el("p", { class: "nearby-note", text: rapid
    ? "Sites with a working charger of 50 kW or more, nearest first, in a straight line."
    : "Sites with at least one working charger, nearest first, in a straight line." }));
  const list = el("ol", { class: "nearby-list" });
  for (const { site, m } of nearest) {
    const sub = [siteStatusText(site), site.kw ? `up to ${nf0.format(site.kw)} kW` : null,
      sitePlugs(site).map(([p]) => p).join(", ") || null].filter(Boolean).join(". ");
    list.append(el("li", {}, el("button", { type: "button", onclick: () => showSite(site.id) },
      shapeEl(SITE_SHAPE[site.state]),
      el("span", { class: "n-name", text: site.name }),
      el("span", { class: "n-dist", text: miles(m) }),
      el("span", { class: "n-sub", text: sub }),
    )));
  }
  if (!nearest.length) list.append(el("li", { class: "nearby-note", text: "No working chargers found." }));
  sheetBody.append(list);
  return nearest;
}

function showNearbyMessage(title, message) {
  setSheet("message", title);
  sheetBody.append(el("p", { class: "nearby-note", text: message }));
}

document.getElementById("sheet-close").addEventListener("click", closeSheet);
document.getElementById("sheet-back").addEventListener("click", () => { openLoc = null; markSelected(null); renderNearby(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !sheet.hidden && document.activeElement !== searchInput) closeSheet(); });

const locateBtn = document.getElementById("locate");
locateBtn.addEventListener("click", () => {
  if (!("geolocation" in navigator)) {
    showNearbyMessage("Location isn't available", "This browser can't share its location. Search for a town or postcode instead.");
    return;
  }
  locateBtn.setAttribute("aria-busy", "true");
  navigator.geolocation.getCurrentPosition((pos) => {
    locateBtn.removeAttribute("aria-busy");
    setReference({ lat: pos.coords.latitude, lon: pos.coords.longitude, label: "your location", user: true });
  }, (err) => {
    locateBtn.removeAttribute("aria-busy");
    showNearbyMessage("Couldn't find your location", err.code === 1
      ? "Location is turned off for this site. Allow it in your browser settings, or search for a town or postcode instead."
      : "Your location didn't come through. Try again, or search for a town or postcode instead.");
  }, { enableHighAccuracy: false, timeout: 12000, maximumAge: 300000 });
});

const searchInput = document.getElementById("search");
const resultsEl = document.getElementById("search-results");
const POSTCODE = /^[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}$/i;
const OUTCODE = /^[A-Z]{1,2}\d[A-Z\d]?$/i;
let searchTimer = null;
let searchSeq = 0;
let results = [];
let active = -1;

async function placeResults(q) {
  // Places and postcodes from postcodes.io: free, no key, and allowed from web pages.
  try {
    if (POSTCODE.test(q)) {
      const r = await fetch(`https://api.postcodes.io/postcodes/${encodeURIComponent(q.replace(/\s+/g, ""))}`);
      if (!r.ok) return [];
      const p = (await r.json()).result;
      return [{ kind: "place", name: p.postcode, sub: p.admin_district || p.country, lat: p.latitude, lon: p.longitude }];
    }
    if (OUTCODE.test(q)) {
      const r = await fetch(`https://api.postcodes.io/outcodes/${encodeURIComponent(q)}`);
      if (!r.ok) return [];
      const p = (await r.json()).result;
      return [{ kind: "place", name: p.outcode, sub: (p.admin_district || [])[0] || "Postcode area", lat: p.latitude, lon: p.longitude }];
    }
    if (q.length < 3) return [];
    const r = await fetch(`https://api.postcodes.io/places?q=${encodeURIComponent(q)}&limit=8`);
    if (!r.ok) return [];
    const places = (await r.json()).result || [];
    places.sort((a, b) => (b.country === "Scotland") - (a.country === "Scotland"));
    return places.slice(0, 4).map((p) => ({
      kind: "place", name: p.name_1, sub: [p.county_unitary || p.district_borough, p.country].filter(Boolean).join(", "),
      lat: p.latitude, lon: p.longitude,
    }));
  } catch {
    return [];
  }
}

function siteResults(q) {
  if (!lastData || q.length < 2) return [];
  const low = q.toLowerCase();
  const scored = [];
  for (const s of allSites()) {
    const name = s.name.toLowerCase();
    const hay = `${name} ${(s.place || "").toLowerCase()} ${(s.area || "").toLowerCase()}`;
    const refHit = s.chargers.some((c) => c.ref.toLowerCase() === low);
    if (!refHit && !hay.includes(low)) continue;
    scored.push({ s, score: refHit ? 0 : name.startsWith(low) ? 1 : name.includes(low) ? 2 : 3 });
  }
  scored.sort((a, b) => a.score - b.score || (a.s.state === "silent") - (b.s.state === "silent"));
  return scored.slice(0, 6).map(({ s }) => ({ kind: "site", name: s.name, sub: [siteStatusText(s), withArea(s.place, s.area)].filter(Boolean).join(". "), site: s }));
}

function renderResults() {
  resultsEl.textContent = "";
  if (!results.length) {
    resultsEl.append(el("li", { class: "r-empty", role: "option", "aria-disabled": "true", text: "No matches. Try a postcode like G5 8DU or a town." }));
  }
  results.forEach((r, i) => {
    const icon = el("span", { class: "r-icon" });
    icon.innerHTML = r.kind === "place" ? PLACE_SVG : shapeSvg(SITE_SHAPE[r.site.state] || "dark"); // fixed markup
    const li = el("li", { role: "option", id: `result-${i}`, "aria-selected": String(i === active) },
      icon, el("span", { class: "r-name", text: r.name }), el("span", { class: "r-sub", text: r.sub || "" }));
    li.addEventListener("mousedown", (e) => { e.preventDefault(); choose(r); });
    resultsEl.append(li);
  });
  resultsEl.hidden = false;
  searchInput.setAttribute("aria-expanded", "true");
  if (active >= 0) searchInput.setAttribute("aria-activedescendant", `result-${active}`);
  else searchInput.removeAttribute("aria-activedescendant");
}

function hideResults() {
  resultsEl.hidden = true;
  searchInput.setAttribute("aria-expanded", "false");
  searchInput.removeAttribute("aria-activedescendant");
}

async function runSearch() {
  const q = searchInput.value.trim();
  if (!q) { results = []; hideResults(); return; }
  const seq = ++searchSeq;
  const local = siteResults(q);
  results = local;
  active = -1;
  if (local.length) renderResults();
  const places = await placeResults(q);
  if (seq !== searchSeq) return;
  results = [...places, ...local];
  renderResults();
}

function choose(r) {
  hideResults();
  if (r.kind === "place") {
    searchInput.value = r.name;
    setReference({ lat: r.lat, lon: r.lon, label: r.name });
  } else {
    searchInput.value = r.name;
    showSite(r.site.id);
  }
  searchInput.blur();
}

searchInput.addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(runSearch, 250);
});
searchInput.addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    if (!results.length) return;
    e.preventDefault();
    active = (active + (e.key === "ArrowDown" ? 1 : -1) + results.length) % results.length;
    renderResults();
  } else if (e.key === "Escape") {
    hideResults();
  }
});
document.getElementById("search-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  clearTimeout(searchTimer);
  if (active < 0) await runSearch();
  const r = results[active >= 0 ? active : 0];
  if (r) choose(r);
});
searchInput.addEventListener("blur", () => setTimeout(hideResults, 150));
searchInput.addEventListener("focus", () => { if (searchInput.value.trim() && results.length) renderResults(); });

// --- loading -----------------------------------------------------------------------

function renderError(message) {
  const h1 = document.getElementById("lede-title");
  h1.textContent = "No charger status yet.";
  const sub = document.getElementById("lede-sub");
  sub.textContent = "";
  sub.append(el("span", { class: "banner", text: message }));
}

async function load() {
  try {
    // A relative path, so the page works from the local server and from a static host in a subfolder.
    const res = await fetch(`api/state-${encodeURIComponent(windowKey)}.json`, { cache: "no-store" });
    const body = await res.json();
    if (!res.ok) throw new Error(body.error || `The server answered ${res.status}.`);
    // Until someone picks a period, show the longest one there's data for.
    if (!windowChosen) {
      let best = 0;
      WINDOWS.forEach((w, i) => { if (windowAvailable(body, i)) best = i; });
      if (WINDOWS[best].key !== windowKey) {
        windowKey = WINDOWS[best].key;
        return load();
      }
    }
    lastData = body;
    await refreshNetworks();
    renderWindows(body);
    document.getElementById("silent-days").textContent = body.silent_days;
    renderNotice(body);
    renderClock(body);
    renderLede(body);
    renderMap(body);
    renderBoard(body);
    renderPeriod(body);
    renderBroken(body);
    renderAreas(body);
    renderOfficial(body);
    renderHistory(body);
    renderQuiet(body);
    renderTrend(body);
    renderOutages(body);
    if (sheetMode === "list" && ref) renderNearby();
    if (firstFit) {
      await document.fonts.ready;
      requestAnimationFrame(() => { map.invalidateSize(); fitFirstView(body); });
    }
  } catch (err) {
    renderError(`${err.message} The first poll of ChargePlace Scotland's feed takes about half a minute.`);
  }
}

async function refreshNetworks() {
  try {
    const res = await fetch("api/watchdog.json", { cache: "no-cache" });
    if (!res.ok) return;
    networkIndex = (await res.json()).feeds || [];
    renderNetworkPicker();
    const shown = networkIndex.filter((f) => f.id !== "cps" && f.map && showsNet(f.id)).map((f) => f.id);
    await Promise.all(shown.map(loadNetwork));
  } catch (e) {
    // The other networks are extra: the map works without them.
  }
}

document.getElementById("network").addEventListener("change", (e) => setNetwork(e.target.value));
document.querySelectorAll(".seg button").forEach((btn) => btn.addEventListener("click", () => setSpeed(btn.dataset.speed)));
document.getElementById("show-quiet").addEventListener("click", () => setShowQuiet(!showQuiet));

if ("ResizeObserver" in window) {
  new ResizeObserver(() => map.invalidateSize()).observe(document.getElementById("map"));
  const bar = document.querySelector(".bar");
  new ResizeObserver(() => {
    const sticky = getComputedStyle(bar).position === "sticky";
    document.documentElement.style.setProperty("--bar-h", sticky ? `${bar.offsetHeight}px` : "0px");
  }).observe(bar);
}
let resizeTimer = null;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => { if (lastData) { renderTrend(lastData); renderHistory(lastData); } }, 150);
});

load();
setInterval(load, REFRESH_MS);
