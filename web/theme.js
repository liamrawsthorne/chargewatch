// Light and dark colours. The page follows the phone's setting until you tap the
// button; your choice is kept in this browser. Choosing the same as your phone
// goes back to following it.
(function () {
  const root = document.documentElement;
  const KEY = "chargewatch-theme";
  const mq = window.matchMedia("(prefers-color-scheme: dark)");
  const system = () => (mq.matches ? "dark" : "light");
  const btn = document.getElementById("theme-btn");

  function apply(theme) {
    root.dataset.theme = theme;
    if (btn) {
      const next = theme === "dark" ? "light" : "dark";
      btn.setAttribute("aria-label", `Use ${next} colours`);
      btn.title = `Use ${next} colours`;
    }
  }

  function saved() {
    try { return localStorage.getItem(KEY); } catch (e) { return null; }
  }

  apply(root.dataset.theme || saved() || system());

  mq.addEventListener("change", () => {
    const s = saved();
    if (s !== "light" && s !== "dark") apply(system());
  });

  if (btn) {
    btn.addEventListener("click", () => {
      const next = root.dataset.theme === "dark" ? "light" : "dark";
      try {
        if (next === system()) localStorage.removeItem(KEY);
        else localStorage.setItem(KEY, next);
      } catch (e) { /* private browsing: the choice lasts for this visit */ }
      apply(next);
    });
  }
})();
