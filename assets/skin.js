/* One shared preference for the current briefing, new archives and journal pages. */
(() => {
  const key = "npo-daily-briefing:skin:v1";
  const skins = new Set(["sea", "sky", "space"]);
  const system = window.matchMedia("(prefers-color-scheme: dark)");
  const read = () => {
    try {
      const value = localStorage.getItem(key);
      return skins.has(value) ? value : "auto";
    } catch (_) { return "auto"; }
  };
  let preference = read();
  let select;
  function apply() {
    document.documentElement.dataset.skin = preference === "auto"
      ? (system.matches ? "space" : "sea") : preference;
    if (select) select.value = preference;
  }
  apply();
  system.addEventListener("change", apply);
  window.addEventListener("storage", event => {
    if (event.key === key || event.key === null) {
      preference = read();
      apply();
    }
  });
  document.addEventListener("DOMContentLoaded", () => {
    select = document.getElementById("skin-select");
    if (!select) return;
    select.addEventListener("change", () => {
      preference = skins.has(select.value) ? select.value : "auto";
      try {
        if (preference === "auto") localStorage.removeItem(key);
        else localStorage.setItem(key, preference);
      } catch (_) { /* The current page still respects the choice. */ }
      apply();
    });
    apply();
  });
})();
