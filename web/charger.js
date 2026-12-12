"use strict";

// One charger: its state now, how often it works, hour by hour, busy times,
// recent changes, and how to report a fault. Data: api/charger/<id>.json

const LABEL = {
  working: "Fully working",
  partial: "A socket down",
  broken: "Out of order",
  dark: "No signal",
  silent: "Gone quiet",
};
const STATUS = {
  AVAILABLE: "Available",
  CHARGING: "In use",
  RESERVED: "Reserved",
  BLOCKED: "Bay blocked",
  INOPERATIVE: "Out of order",
  OUTOFORDER: "Out of order",
  UNKNOWN: "No signal",
  PLANNED: "Planned",
  REMOVED: "Removed",
};
const STATUS_SHAPE = {
  AVAILABLE: "working", CHARGING: "working", RESERVED: "working", BLOCKED: "working",
  INOPERATIVE: "broken", OUTOFORDER: "broken", UNKNOWN: "dark",
};
const SHAPES = {
  working: '<circle cx="5" cy="5" r="5" class="s-working"/>',
  partial: '<circle cx="5" cy="5" r="4.25" class="s-half-bg"/><path d="M5 0.75a4.25 4.25 0 0 1 0 8.5z" class="s-partial"/>',
  broken: '<rect x="0.6" y="0.6" width="8.8" height="8.8" rx="1.6" class="s-broken"/>',
  dark: '<circle cx="5" cy="5" r="4" class="s-dark"/>',
  silent: '<circle cx="5" cy="5" r="4.2" class="s-silent"/>',
};
const shapeSvg = (state) => `<svg viewBox="0 0 10 10" aria-hidden="true" focusable="false">${SHAPES[state] || SHAPES.dark}</svg>`;

const nf0 = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 0 });
const pct = (x) => (x == null ? "–" : `${Math.round(x * 100)}%`);
const pubPct = (v) => (v == null ? "–" : `${v >= 99.95 ? "100" : (Math.round(v * 10) / 10).toFixed(1)}%`);
const TZ = "Europe/London";
const timeFmt = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: TZ });
const dayFmt = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: TZ });
const rowFmt = new Intl.DateTimeFormat("en-GB", { weekday: "short", day: "numeric", timeZone: TZ });
const hourFmt = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", hourCycle: "h23", timeZone: TZ });
const when = (ms) => `${timeFmt.format(ms)} on ${dayFmt.format(ms)}`;

function span(ms) {
  const m = Math.max(0, ms) / 60_000;
  if (m < 60) return `${Math.max(1, Math.round(m))} min`;
  const h = m / 60;
  if (h < 48) return `${Math.round(h)} ${Math.round(h) === 1 ? "hour" : "hours"}`;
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
function shapeEl(state, cls = "shape") {
  const s = el("span", { class: cls });
  s.innerHTML = shapeSvg(state); // fixed markup only
  return s;
}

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
const hideTip = () => { tip.hidden = true; };

async function copyText(text, button, done = "Copied") {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const ta = el("textarea", { class: "sr-only" });
    ta.value = text;
    document.body.append(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }
  const old = button.textContent;
  button.textContent = done;
  setTimeout(() => { button.textContent = old; }, 2000);
}

const params = new URLSearchParams(location.search);
const id = params.get("id") || "";
const pageUrl = `${location.origin}${location.pathname}?id=${encodeURIComponent(id)}`;

function sinceText(c) {
  if (!c.down_since) return "";
  return c.down_known ? `since ${when(c.down_since)}` : `since before tracking began at ${when(c.first_data_ms)}`;
}

function render(c) {
  document.title = `${c.site}, charger ${c.ref}: Chargewatch`;
  const o = c.feed_outage;
  const parts = o
    ? [`Feed down. Last known status from ${when(o.start_ms)}, last checked ${when(c.now_ms)}.`]
    : [`Status at ${when(c.now_ms)}.`];
  if (c.schedule_minutes && !o) parts.push(`Checked about every ${c.schedule_minutes} minutes.`);
  const notice = document.getElementById("feed-notice");
  notice.hidden = !o;
  if (o) {
    notice.textContent = "";
    const said = o.frozen
      ? `${o.name}'s open data feed stopped giving live statuses ${o.start_exact ? "at" : "by"} ${when(o.start_ms)}.`
      : `${o.name}'s open data feed reset almost every charger to "unknown" at ${when(o.wiped_ms || o.start_ms)}.`;
    notice.append(
      el("p", { class: "fn-title", text: "This is the charger's last known status" }),
      el("p", { text: `${said} That's a fault in the feed, not the chargers. The time since doesn't count in the figures below.` }),
    );
  }
  document.getElementById("clock").textContent = parts.join(" ");

  document.getElementById("c-name").textContent = c.site;
  document.getElementById("c-sub").textContent = [`Charger ${c.ref}`, c.place].filter(Boolean).join(". ");
  const meta = [c.area, c.owner ? `Owned by ${c.owner}` : null, `On the ${c.feed_name} network`].filter(Boolean);
  document.getElementById("c-meta").textContent = meta.join(". ") + ".";

  const status = document.getElementById("c-status");
  status.textContent = "";
  const inUse = c.sockets.filter((s) => s.status === "CHARGING").length;
  const head = el("p", { class: "c-state" }, shapeEl(c.state), el("span", { text: LABEL[c.state] }));
  status.append(head);
  const lines = [];
  if (c.state === "broken") lines.push(`Out of order ${sinceText(c)}.`);
  else if (c.state === "dark") lines.push(`Not reporting a status ${sinceText(c)}. It may still work, but the network can't tell.`);
  else if (c.state === "silent") lines.push(`Hasn't reported anything for at least ${c.silent_days} days. Last heard ${when(c.heard)}. It has probably moved to another network.`);
  else if (c.state === "partial") lines.push("Some sockets work and some don't.");
  if (inUse) lines.push(`${inUse} of ${c.sockets.length} ${c.sockets.length === 1 ? "socket" : "sockets"} in use right now.`);
  if (lines.length) status.append(el("p", { class: "c-state-note", text: lines.join(" ") }));

  const actions = document.getElementById("c-actions");
  actions.textContent = "";
  actions.append(el("a", { class: "btn primary", href: `https://www.google.com/maps/dir/?api=1&destination=${c.lat},${c.lon}`, target: "_blank", rel: "noopener", text: "Directions" }));
  actions.append(Favourites.button(c.id));
  const share = el("button", { type: "button", class: "btn", text: "Share" });
  share.addEventListener("click", async () => {
    if (navigator.share) {
      try { await navigator.share({ title: `${c.site}: Chargewatch`, url: pageUrl }); } catch { /* cancelled */ }
    } else {
      copyText(pageUrl, share, "Link copied");
    }
  });
  actions.append(share);
  if (c.state !== "working") actions.append(el("a", { class: "btn warn", href: "#report", text: "Report a fault" }));

  // How often it works
  const figs = document.getElementById("c-figures");
  figs.textContent = "";
  const tracked = c.now_ms - c.first_data_ms;
  const rows = [
    ["Last 24 hours", pct(c.rel["24h"])],
    ["Last 7 days", tracked > 24 * 3_600_000 ? pct(c.rel["7d"]) : "After 24 hours"],
    ["Last 30 days", tracked > 7 * 24 * 3_600_000 ? pct(c.rel["30d"]) : "After 7 days"],
    ["In use, last 7 days", pct(c.in_use)],
  ];
  if (c.pub != null) rows.push([`ChargePlace Scotland's rating, ${c.pub_label}`, pubPct(c.pub)]);
  for (const [k, v] of rows) figs.append(el("dt", { text: k }), el("dd", { text: v }));
  document.getElementById("c-figures-note").textContent =
    `Share of time its sockets reported working, since Chargewatch started checking ${span(tracked)} ago. ` +
    "No signal counts as not working, because a driver can't rely on it." +
    (c.pub != null ? " ChargePlace Scotland's rating counts a lost connection as working." : "");

  renderStrip(c);
  renderBusy(c);

  const sockets = document.getElementById("c-sockets");
  sockets.textContent = "";
  c.sockets.forEach((s, i) => {
    const bits = [s.plugs, s.kw ? `${nf0.format(s.kw)} kW` : null, s.since ? `since ${when(s.since)}` : null].filter(Boolean);
    sockets.append(el("li", {}, shapeEl(STATUS_SHAPE[s.status] || "dark"),
      el("span", { class: "c-li-main", text: `Socket ${i + 1}: ${STATUS[s.status] || s.status}` }),
      el("span", { class: "c-li-sub", text: bits.join(", ") })));
  });

  const events = document.getElementById("c-events");
  events.textContent = "";
  if (!c.events.length) {
    events.append(el("li", { class: "c-empty", text: "No changes since Chargewatch started checking." }));
  }
  for (const e of c.events.slice(0, 20)) {
    events.append(el("li", {}, shapeEl(e.state),
      el("span", { class: "c-li-main", text: LABEL[e.state] }),
      el("span", { class: "c-li-sub", text: when(e.t) })));
  }
  const feedHref = `feeds/charger/${encodeURIComponent(c.id)}.xml`;
  document.getElementById("c-feed").setAttribute("href", feedHref);
  document.getElementById("feed-alt").setAttribute("href", feedHref);

  renderReport(c);
  if (location.hash === "#report") document.getElementById("report").scrollIntoView();
}

function renderStrip(c) {
  const box = document.getElementById("strip");
  box.textContent = "";
  const legend = document.getElementById("strip-legend");
  legend.textContent = "";
  for (const [cls, text] of [["h-working", "Mostly working"], ["h-broken", "Mostly out of order"], ["h-dark", "Mostly no signal"], ["h-none", "Not checked"]]) {
    legend.append(el("li", {}, el("i", { class: `cell ${cls}` }), el("span", { text })));
  }
  const h = c.hours;
  const days = new Map();
  h.w.forEach((w, i) => {
    const t = h.start + i * h.step;
    const day = rowFmt.format(t);
    if (!days.has(day)) days.set(day, new Array(24).fill(null));
    days.get(day)[Number(hourFmt.format(t)) % 24] = { t, w, b: h.b[i], d: h.d[i] };
  });
  const grid = el("div", { class: "strip-grid", role: "table", "aria-label": "Status hour by hour, one row per day" });
  const headRow = el("div", { class: "strip-row strip-head", role: "row" }, el("span", { class: "strip-day", role: "columnheader" }));
  for (let hr = 0; hr < 24; hr++) headRow.append(el("span", { class: "strip-hour", role: "columnheader", text: hr % 6 === 0 ? String(hr).padStart(2, "0") : "" }));
  grid.append(headRow);
  for (const [day, cells] of days) {
    const row = el("div", { class: "strip-row", role: "row" }, el("span", { class: "strip-day", role: "rowheader", text: day }));
    cells.forEach((cell, hr) => {
      let cls = "h-none";
      let label = `${day}, ${String(hr).padStart(2, "0")}:00: not checked`;
      if (cell && cell.w != null) {
        cls = cell.w >= 50 ? "h-working" : cell.b >= cell.d ? "h-broken" : "h-dark";
        label = `${day}, ${String(hr).padStart(2, "0")}:00: working ${cell.w}%, out of order ${cell.b}%, no signal ${cell.d}%`;
      }
      const sq = el("span", { class: `cell ${cls}`, role: "cell", tabindex: cell ? "0" : null, "aria-label": label });
      if (cell && cell.w != null) {
        const show = (x, y) => showTip(x, y, `${day}, ${String(hr).padStart(2, "0")}:00`, [`Working ${cell.w}%`, `Out of order ${cell.b}%`, `No signal ${cell.d}%`]);
        sq.addEventListener("pointerenter", (e) => show(e.clientX, e.clientY));
        sq.addEventListener("pointerleave", hideTip);
        sq.addEventListener("focus", () => { const r = sq.getBoundingClientRect(); show(r.left, r.bottom); });
        sq.addEventListener("blur", hideTip);
      }
      row.append(sq);
    });
    grid.append(row);
  }
  box.append(grid);
}

function renderBusy(c) {
  const box = document.getElementById("busy");
  const intro = document.getElementById("busy-intro");
  box.textContent = "";
  if (!c.busy) {
    intro.textContent = "Busy times appear once Chargewatch has a few days of data for this charger.";
    return;
  }
  const vals = c.busy.by_hour;
  intro.textContent = `Share of the time it was working that a car was charging, by hour of day, over the last ${nf0.format(Math.min(30, c.busy.tracked_days))} days.`;
  // Quietest three-hour stretch, to say when it's usually free.
  let best = null;
  for (let hr = 0; hr < 24; hr++) {
    const win = [0, 1, 2].map((k) => vals[(hr + k) % 24]);
    if (win.some((v) => v == null)) continue;
    const avg = win.reduce((a, b) => a + b, 0) / 3;
    if (!best || avg < best.avg) best = { hr, avg };
  }
  const peak = vals.reduce((p, v, hr) => (v != null && (p == null || v > vals[p]) ? hr : p), null);
  const said = [];
  if (best) said.push(`Usually quietest from ${String(best.hr).padStart(2, "0")}:00 to ${String((best.hr + 3) % 24).padStart(2, "0")}:00`);
  if (peak != null) said.push(`busiest around ${String(peak).padStart(2, "0")}:00`);
  if (said.length) box.append(el("p", { class: "busy-summary", text: `${said.join(", ")}.` }));

  const W = Math.max(300, box.clientWidth || 600);
  const H = 160;
  const m = { t: 8, r: 6, b: 22, l: 34 };
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", `Bar chart of how often the charger is in use by hour of day. ${said.join(", ")}.`);
  const add = (tag, attrs) => { const n = document.createElementNS(ns, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); svg.append(n); return n; };
  const max = Math.max(0.1, ...vals.filter((v) => v != null));
  const top = Math.ceil(max * 10) / 10;
  const Y = (v) => m.t + (1 - v / top) * (H - m.t - m.b);
  for (const v of [0, top / 2, top]) {
    add("line", { x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v), style: v ? "stroke:var(--grid)" : "stroke:var(--rule-strong)" });
    const t = add("text", { x: m.l - 5, y: Y(v) + 4, "text-anchor": "end", class: "axis-text" });
    t.textContent = `${Math.round(v * 100)}%`;
  }
  const bw = (W - m.l - m.r) / 24;
  vals.forEach((v, hr) => {
    const x = m.l + hr * bw;
    if (hr % 6 === 0) {
      const t = add("text", { x: x + bw / 2, y: H - 6, "text-anchor": "middle", class: "axis-text" });
      t.textContent = String(hr).padStart(2, "0");
    }
    if (v == null) return;
    const y = Y(v);
    const bar = add("path", {
      d: `M${x + 1},${Y(0)}V${y + 4}q0,-4 4,-4h${Math.max(0, bw - 10)}q4,0 4,4V${Y(0)}z`,
      class: "busy-bar",
    });
    const hit = add("rect", { x, y: m.t, width: bw, height: H - m.t - m.b, fill: "transparent" });
    hit.addEventListener("pointerenter", (e) => showTip(e.clientX, e.clientY, `${String(hr).padStart(2, "0")}:00 to ${String((hr + 1) % 24).padStart(2, "0")}:00`, [`In use ${pct(v)} of the working time`]));
    hit.addEventListener("pointerleave", hideTip);
    bar.setAttribute("aria-hidden", "true");
  });
  box.append(svg);
}

function renderReport(c) {
  const section = document.getElementById("report");
  const intro = document.getElementById("report-intro");
  const state = c.state === "broken" ? `out of order ${sinceText(c)}`
    : c.state === "dark" ? `not reporting a status ${sinceText(c)}`
    : c.state === "partial" ? "working on some sockets but not others"
    : `silent since ${when(c.heard)}`;
  intro.textContent = c.state === "working"
    ? "This charger shows as working. If it won't charge your car, report it so the owner can send someone. Quote the charger ID."
    : `If you can't charge here, tell the network operator so the owner can send someone. Quote the charger ID, ${c.ref}.`;
  const text = [
    `Charger ID: ${c.ref}`,
    `Location: ${[c.site, c.place].filter(Boolean).join(", ")}`,
    c.owner ? `Owner: ${c.owner}` : null,
    c.state === "working" ? "Problem: It shows as working but won't charge. (Add what happened.)" : `Problem: Chargewatch shows it ${state}.`,
    `Details: ${pageUrl}`,
  ].filter(Boolean).join("\n");
  document.getElementById("report-text").textContent = text;
  const actions = document.getElementById("report-actions");
  actions.textContent = "";
  const copy = el("button", { type: "button", class: "btn primary", text: "Copy the details" });
  copy.addEventListener("click", () => copyText(text, copy));
  actions.append(copy);
  if (c.report && c.report.report_url) {
    actions.append(el("a", { class: "btn", href: c.report.report_url, target: "_blank", rel: "noopener", text: `Open ${c.feed_name}'s fault form` }));
  }
  if (c.report && c.report.report_phone) {
    actions.append(el("a", { class: "btn", href: `tel:${c.report.report_phone.replace(/\s+/g, "")}`, text: `Call ${c.report.report_phone}` }));
  }
  const subject = `Fault: charger ${c.ref} at ${c.site}`;
  actions.append(el("a", { class: "btn", href: `mailto:?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(text)}`, text: "Email the details" }));
  document.getElementById("report-note").textContent = c.report && c.report.report_url
    ? `${c.feed_name} logs the fault and tells the owner, who arranges the repair. Copy the details first, then paste them into the form.`
    : "Send the details to the charger's operator or owner.";
  section.hidden = false;
}

async function load() {
  if (!/^[A-Za-z0-9_-]+$/.test(id)) {
    document.getElementById("c-name").textContent = "No charger chosen";
    document.getElementById("c-sub").textContent = "Pick a charger on the map to see its page.";
    return;
  }
  try {
    const res = await fetch(`api/charger/${id}.json`, { cache: "no-store" });
    if (!res.ok) throw new Error(res.status === 404 ? "There's no charger with that ID. It may have left the network." : `The server answered ${res.status}.`);
    render(await res.json());
  } catch (err) {
    document.getElementById("c-name").textContent = "Couldn't load this charger";
    document.getElementById("c-sub").textContent = err.message;
  }
}

load();
setInterval(load, 5 * 60_000);
