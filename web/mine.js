"use strict";

// Your saved chargers, their status now, and the iPhone widget setup.

const SHAPES = {
  working: '<circle cx="5" cy="5" r="5" class="s-working"/>',
  partial: '<circle cx="5" cy="5" r="4.25" class="s-half-bg"/><path d="M5 0.75a4.25 4.25 0 0 1 0 8.5z" class="s-partial"/>',
  broken: '<rect x="0.6" y="0.6" width="8.8" height="8.8" rx="1.6" class="s-broken"/>',
  dark: '<circle cx="5" cy="5" r="4" class="s-dark"/>',
  silent: '<circle cx="5" cy="5" r="4.2" class="s-silent"/>',
};
const FREE = ["AVAILABLE"];
const BUSY = ["CHARGING", "RESERVED", "BLOCKED"];
const DOWN = ["INOPERATIVE", "OUTOFORDER"];
const TZ = "Europe/London";
const timeFmt = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: TZ });
const dayFmt = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: TZ });
const when = (ms) => `${timeFmt.format(ms)} on ${dayFmt.format(ms)}`;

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

function shapeEl(state) {
  const s = el("span", { class: "shape" });
  s.innerHTML = `<svg viewBox="0 0 10 10" aria-hidden="true" focusable="false">${SHAPES[state] || SHAPES.dark}</svg>`; // fixed markup only
  return s;
}

// The same words the widget uses.
function availability(c) {
  const sockets = c.sockets || [];
  const n = sockets.length;
  const free = sockets.filter((s) => FREE.includes(s.status)).length;
  const busy = sockets.filter((s) => BUSY.includes(s.status)).length;
  const down = sockets.filter((s) => DOWN.includes(s.status)).length;
  if (c.state === "silent") return "Not reporting";
  if (n && down === n) return "Out of order";
  if (c.state === "dark") return "No signal";
  if (n === 1) return free ? "Free" : busy ? "In use" : "No signal";
  if (free) return `${free} of ${n} free`;
  if (busy) return busy === n ? "All in use" : `${busy} in use, ${n - busy} down`;
  return "No signal";
}

const refOf = (id) => id.replace(/^cps-/, "");
const cache = new Map();

async function load(id) {
  if (cache.has(id)) return cache.get(id);
  const p = fetch(`api/charger/${encodeURIComponent(id)}.json`, { cache: "no-cache" })
    .then((r) => (r.ok ? r.json() : null))
    .catch(() => null);
  cache.set(id, p);
  return p;
}

async function render() {
  const ids = Favourites.list();
  const list = document.getElementById("fav-list");
  document.getElementById("fav-empty").hidden = ids.length > 0;
  document.getElementById("param-text").textContent = ids.length ? ids.map(refOf).join(", ") : "None saved yet";
  document.getElementById("copy-param").disabled = !ids.length;
  const data = await Promise.all(ids.map(load));
  list.textContent = "";
  ids.forEach((id, i) => {
    const c = data[i];
    const name = c ? c.site : `Charger ${refOf(id)}`;
    const detail = c
      ? [`Charger ${c.ref}`, c.kw ? `${Math.round(c.kw)} kW` : null, Object.keys(c.plugs || {}).join(", ") || null].filter(Boolean).join(". ")
      : "Not found. It may have left the network.";
    const status = c ? (c.feed_outage ? `Last known: ${availability(c)}` : availability(c)) : "";
    list.append(el("li", {},
      shapeEl(c ? c.state : "dark"),
      el("div", { class: "fav-main" },
        el("a", { class: "fav-name", href: `charger.html?id=${encodeURIComponent(id)}`, text: name }),
        el("span", { class: "fav-detail", text: detail }),
      ),
      el("span", { class: "fav-status", text: status }),
      el("div", { class: "fav-tools" },
        el("button", { type: "button", class: "fav-tool", "aria-label": `Move ${name} up`, disabled: i === 0 ? "" : null, onclick: () => Favourites.move(id, -1), text: "↑" }),
        el("button", { type: "button", class: "fav-tool", "aria-label": `Move ${name} down`, disabled: i === ids.length - 1 ? "" : null, onclick: () => Favourites.move(id, 1), text: "↓" }),
        el("button", { type: "button", class: "fav-tool", "aria-label": `Remove ${name}`, onclick: () => Favourites.toggle(id), text: "✕" }),
      ),
    ));
  });
  const o = data.map((c) => c && c.feed_outage).find(Boolean);
  const notice = document.getElementById("feed-notice");
  notice.hidden = !o;
  if (o) {
    notice.textContent = "";
    notice.append(
      el("p", { class: "fn-title", text: "These are last known statuses" }),
      el("p", { text: `${o.name}'s open data feed stopped giving live statuses ${o.frozen && !o.start_exact ? "by" : "at"} ${when(o.start_ms)}. That's a fault in the feed, not the chargers.` }),
    );
  }
  const newest = Math.max(0, ...data.filter(Boolean).map((c) => c.now_ms || 0));
  document.getElementById("clock").textContent = newest
    ? (o ? `Feed down. Last known status from ${when(o.start_ms)}.` : `Status at ${when(newest)}.`)
    : "Your saved chargers.";
}

async function copy(text, note) {
  try {
    await navigator.clipboard.writeText(text);
    note.textContent = "Copied.";
  } catch (e) {
    // Some browsers block the clipboard: show the text to copy by hand.
    const box = el("textarea", { class: "copy-box", readonly: "", rows: "6", "aria-label": "Text to copy" });
    box.value = text;
    note.textContent = "Select all of this and copy it:";
    note.after(box);
    box.focus();
    box.select();
  }
}

document.getElementById("copy-script").addEventListener("click", async () => {
  const note = document.getElementById("copy-note");
  note.textContent = "";
  try {
    const r = await fetch("chargewatch-widget.js", { cache: "no-cache" });
    if (!r.ok) throw new Error(String(r.status));
    const alerts = [["free", "alert-free"], ["fixed", "alert-fixed"]]
      .filter(([, id]) => document.getElementById(id).checked).map(([k]) => k).join(",");
    const script = (await r.text())
      .replace("__FAVOURITES__", Favourites.list().map(refOf).join(", "))
      .replace("__ALERTS__", alerts);
    await copy(script, note);
  } catch (e) {
    note.textContent = "Couldn't load the script. Check your connection and try again.";
  }
});

document.getElementById("copy-param").addEventListener("click", () => {
  copy(Favourites.list().map(refOf).join(", "), document.getElementById("copy-note"));
});

window.addEventListener("favourites-change", render);
render();

// Remember the alert choices in this browser.
for (const id of ["alert-free", "alert-fixed"]) {
  const box = document.getElementById(id);
  try {
    const v = localStorage.getItem(`chargewatch-${id}`);
    if (v !== null) box.checked = v === "1";
  } catch (e) { /* private browsing */ }
  box.addEventListener("change", () => {
    try { localStorage.setItem(`chargewatch-${id}`, box.checked ? "1" : "0"); } catch (e) { /* private browsing */ }
  });
}
