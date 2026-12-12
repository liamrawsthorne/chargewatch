// Favourite chargers, kept in this browser. Their order is the widget's order.
const Favourites = (() => {
  const KEY = "chargewatch-favourites";

  function list() {
    try {
      const v = JSON.parse(localStorage.getItem(KEY) || "[]");
      return Array.isArray(v) ? v.filter((x) => typeof x === "string") : [];
    } catch (e) {
      return [];
    }
  }

  function save(ids) {
    try { localStorage.setItem(KEY, JSON.stringify(ids)); } catch (e) { /* private browsing */ }
    window.dispatchEvent(new CustomEvent("favourites-change"));
  }

  const has = (id) => list().includes(id);

  function toggle(id) {
    const ids = list();
    const i = ids.indexOf(id);
    if (i >= 0) ids.splice(i, 1);
    else ids.push(id);
    save(ids);
    return i < 0;
  }

  function move(id, step) {
    const ids = list();
    const i = ids.indexOf(id);
    const j = i + step;
    if (i < 0 || j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j], ids[i]];
    save(ids);
  }

  const STAR = '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M12 3.2l2.7 5.6 6.1.8-4.5 4.2 1.1 6.1L12 17l-5.4 2.9 1.1-6.1-4.5-4.2 6.1-.8z"/></svg>';

  // A Save button for one charger, kept in step with every other one on the page.
  function button(id, { compact = false } = {}) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = compact ? "fav-star" : "btn fav";
    const paint = () => {
      const on = has(id);
      b.setAttribute("aria-pressed", String(on));
      b.innerHTML = STAR + (compact ? "" : `<span>${on ? "Saved" : "Save"}</span>`); // fixed markup only
      b.setAttribute("aria-label", on ? "Remove from your chargers" : "Save to your chargers");
      if (compact) b.title = b.getAttribute("aria-label");
    };
    b.addEventListener("click", (e) => { e.stopPropagation(); toggle(id); });
    window.addEventListener("favourites-change", paint);
    paint();
    return b;
  }

  // The count beside the star in the top bar.
  function badge() {
    const n = document.getElementById("fav-count");
    if (!n) return;
    const paint = () => {
      const k = list().length;
      n.textContent = k ? String(k) : "";
      n.hidden = !k;
    };
    window.addEventListener("favourites-change", paint);
    window.addEventListener("storage", (e) => { if (e.key === KEY) window.dispatchEvent(new CustomEvent("favourites-change")); });
    paint();
  }

  return { list, has, toggle, move, button, badge, STAR };
})();
Favourites.badge();
