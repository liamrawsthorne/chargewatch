"use strict";

// The open data watchdog: whether each UK operator's feed is live, and how often its
// sockets work. Data: api/watchdog.json

const TZ = "Europe/London";
const timeFmt = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: TZ });
const dayFmt = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: TZ });
const rowFmt = new Intl.DateTimeFormat("en-GB", { weekday: "short", day: "numeric", timeZone: TZ });
const hourFmt = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", hourCycle: "h23", timeZone: TZ });
const nf0 = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 0 });
const when = (ms) => `${timeFmt.format(ms)} on ${dayFmt.format(ms)}`;
const pct = (x) => (x == null ? "–" : `${x >= 0.9995 ? 100 : x < 0.0005 ? 0 : (Math.round(x * 1000) / 10).toFixed(1)}%`);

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

const STATE = {
  live: { label: "Live", cls: "st-live" },
  frozen: { label: "Frozen", cls: "st-stuck" },
  reset: { label: "Reset", cls: "st-stuck" },
  down: { label: "Not answering", cls: "st-down" },
  refused: { label: "Turning checks away", cls: "st-down" },
  unchecked: { label: "Not checked yet", cls: "st-none" },
};

let data = null;
let windowKey = "24h";

function stateLine(f) {
  const o = f.outage;
  if (f.state === "frozen") return `Statuses stopped changing ${o.start_exact ? "at" : "by"} ${when(o.start_ms)}.${o.wiped_ms ? ` Almost every socket reset to "unknown" at ${when(o.wiped_ms)}.` : ""}`;
  if (f.state === "reset") return `Almost every socket reset to "unknown" at ${when(o.wiped_ms || o.start_ms)}.`;
  if (f.state === "down") return `Not answering since ${when(o.start_ms)}${f.last_error ? `: ${f.last_error}` : ""}.`;
  if (f.state === "refused") return `Refusing Chargewatch's checks since ${when(o.start_ms)} (${f.last_error}, "forbidden").`;
  if (f.state === "live") return f.last_change_ms ? `Live: statuses last changed at ${when(f.last_change_ms)}.` : "Live: answering with statuses.";
  return "";
}

function renderCards() {
  const box = document.getElementById("op-cards");
  box.textContent = "";
  for (const f of data.feeds) {
    const st = STATE[f.state] || STATE.unchecked;
    const n = f.now;
    const total = n ? n.working + n.broken + n.dark : 0;
    const stuck = f.state !== "live";
    const facts = [];
    if (f.evses) facts.push(`${nf0.format(f.evses)} sockets at ${nf0.format(f.locations)} locations`);
    if (f.response_s != null) facts.push(`${f.mb} MB in ${f.response_s}s${f.pages > 1 ? `, ${f.pages} pages` : ""}`);
    const odd = Object.keys(f.nonstandard || {});
    box.append(el("article", { class: "op-card" },
      el("div", { class: "op-top" },
        el("h3", { text: f.operator }),
        el("span", { class: `op-state ${st.cls}`, text: st.label }),
      ),
      el("p", { class: "op-line", text: stateLine(f) }),
      n && total ? el("p", { class: "op-now" },
        stuck ? "The feed says " : "",
        el("b", { text: pct(n.working / total) }), ` working${!stuck && n.in_use ? ` (${pct(n.in_use / total)} in use)` : ""}, `,
        el("b", { text: pct(n.broken / total) }), " out of order, ",
        el("b", { text: pct(n.dark / total) }), " no signal.",
      ) : null,
      facts.length ? el("p", { class: "op-facts", text: facts.join(". ") + "." }) : null,
      odd.length ? el("p", { class: "op-facts", text: `Uses its own status words: ${odd.join(", ")}.` }) : null,
      f.note ? el("p", { class: "op-facts", text: f.note }) : null,
      el("p", { class: "op-links" },
        el("a", { href: f.url, target: "_blank", rel: "noopener", text: "The feed" }), " · ",
        el("a", { href: f.about, target: "_blank", rel: "noopener", text: "Their open data page" }),
      ),
    ));
  }
}

function renderBars() {
  const box = document.getElementById("op-bars");
  box.textContent = "";
  const rows = data.feeds
    .map((f) => ({ f, w: f.windows[windowKey] }))
    .sort((a, b) => (b.w.working ?? -1) - (a.w.working ?? -1));
  for (const { f, w } of rows) {
    const bar = el("div", { class: "op-bar", role: "img",
      "aria-label": w.working == null ? `${f.operator}: no live time yet` :
        `${f.operator}: ${pct(w.working)} working, ${pct(w.broken)} out of order, ${pct(w.dark)} no signal` });
    if (w.working != null) {
      for (const [k, cls] of [["working", "k-working"], ["broken", "k-broken"], ["dark", "k-dark"]]) {
        if (w[k] > 0) bar.append(el("span", { class: `seg-part ${cls}`, style: `flex-grow:${w[k]}`, title: `${pct(w[k])}` }));
      }
    }
    box.append(el("div", { class: "op-row" },
      el("div", { class: "op-row-head" },
        el("span", { class: "op-name", text: f.operator }),
        el("span", { class: "op-val", text: w.working == null ? "No live time yet" : `${pct(w.working)} working` }),
      ),
      w.working == null ? el("div", { class: "op-bar op-bar-empty" }) : bar,
      el("p", { class: "op-sub", text: w.observed_ms
        ? `${w.working == null ? "" : `Out of order ${pct(w.broken)}. No signal ${pct(w.dark)}. `}Feed live ${pct(w.live_share)} of the ${span(w.observed_ms)} checked.`
        : "Not checked in this period yet." }),
    ));
  }
}

function renderStrips() {
  const box = document.getElementById("op-strips");
  box.textContent = "";
  for (const f of data.feeds) {
    const s = f.strip;
    const row = el("div", { class: "op-strip" });
    s.cells.forEach((c, i) => {
      const t = s.start + i * s.step;
      const label = { live: "live", stuck: "frozen or reset", down: "not answering or refusing" }[c] || "not checked";
      row.append(el("span", { class: `oc ${c ? `oc-${c}` : "oc-none"}`, title: `${rowFmt.format(t)} ${hourFmt.format(t)}:00, ${label}` }));
    });
    box.append(el("div", { class: "op-strip-wrap" }, el("span", { class: "op-name", text: f.operator }), row));
  }
  const first = data.feeds[0] && data.feeds[0].strip;
  if (first) {
    box.append(el("div", { class: "op-strip-axis" },
      el("span", { text: rowFmt.format(first.start) }), el("span", { text: "Now" })));
  }
}

function renderClosed() {
  document.getElementById("closed-intro").textContent = "";
  document.getElementById("closed-intro").append(
    "These operators ask you to request access, sign up for a key or agree to terms before you get their feed, so Chargewatch can't check them. The ",
    el("a", { href: data.regulation, target: "_blank", rel: "noopener", text: "regulations" }),
    " say the data should be free and open to anyone, without agreeing to terms and conditions.",
  );
  const list = document.getElementById("closed-list");
  list.textContent = "";
  for (const c of data.closed) {
    list.append(el("li", {}, el("b", { text: c.operator }), ` ${c.how}. `,
      el("a", { href: c.source, target: "_blank", rel: "noopener", text: "Source" })));
  }
  document.getElementById("reg-date").textContent = dayFmt.format(new Date(data.checked_registry));
}

function render() {
  document.getElementById("clock").textContent = data.first_check_ms
    ? `Checked at ${when(data.now_ms)}. Watching since ${when(data.first_check_ms)}.`
    : "The first check hasn't run yet.";
  renderCards();
  renderBars();
  renderStrips();
  renderClosed();
}

document.querySelectorAll("#ops-window button").forEach((b) => {
  b.addEventListener("click", () => {
    windowKey = b.dataset.w;
    document.querySelectorAll("#ops-window button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    renderBars();
  });
});

fetch("api/watchdog.json", { cache: "no-cache" })
  .then((r) => (r.ok ? r.json() : Promise.reject(new Error(r.status))))
  .then((d) => { data = d; render(); })
  .catch(() => { document.getElementById("clock").textContent = "Couldn't load the watchdog's data. Try again in a minute."; });
