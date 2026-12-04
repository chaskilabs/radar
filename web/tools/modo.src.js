// radar empleos: switch light/dark without a reload. The toggle links stay real links to /modo (the server
// flow for no-JS visitors); with this script a click flips data-theme, saves the cookie and never navigates.
(() => {
  const root = document.documentElement;
  const os = matchMedia("(prefers-color-scheme: dark)");
  const still = matchMedia("(prefers-reduced-motion: reduce)");
  const effective = () => root.dataset.theme || (os.matches ? "dark" : "light");

  function save(theme) {
    const v = theme === "dark" ? "oscuro" : theme === "light" ? "claro" : "";
    document.cookie = "modo=" + v + "; Path=/; Max-Age=" + (v ? 31536000 : 0) + "; SameSite=Lax"
      + (location.protocol === "https:" ? "; Secure" : "");
  }

  function apply(theme, keyboard) {
    if (theme) root.dataset.theme = theme; else delete root.dataset.theme;
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) meta.content = theme || "light dark";
    for (const p of document.querySelectorAll(".auto-mode")) p.hidden = !theme;
    if (keyboard) {  // keyboard users keep their place, on the toggle link that is now visible
      const next = document.querySelector(effective() === "dark" ? ".tg-to-light" : ".tg-to-dark");
      if (next) next.focus({ preventScroll: true });
    }
  }

  function change(theme, from, keyboard) {
    save(theme);
    if (still.matches) return apply(theme, keyboard);
    if (document.startViewTransition) {
      const r = from.getBoundingClientRect();
      const x = r.left + r.width / 2, y = r.top + r.height / 2;
      root.style.setProperty("--vt-x", x + "px");
      root.style.setProperty("--vt-y", y + "px");
      root.style.setProperty("--vt-r", Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y)) + "px");
      // modo-vt scopes the circular reveal (t-atlas.css) to this switch, so filter swaps and page
      // navigations keep the plain cross-fade
      root.classList.add("modo-vt");
      document.startViewTransition(() => apply(theme, keyboard))  // DOM update runs inside the transition
        .finished.finally(() => root.classList.remove("modo-vt"));
    } else {
      root.classList.add("modo-fade");
      apply(theme, keyboard);
      setTimeout(() => root.classList.remove("modo-fade"), 340);
    }
  }

  document.addEventListener("click", (ev) => {
    const a = ev.target.closest && ev.target.closest("a.tg, .auto-mode a");
    if (!a || ev.button || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    const m = new URL(a.href, location.href).searchParams.get("m");
    ev.preventDefault();
    change(m === "oscuro" ? "dark" : m === "claro" ? "light" : "", a, document.activeElement === a && a.classList.contains("tg"));
  });
  // the knob may slide from now on (never on the first paint)
  requestAnimationFrame(() => root.classList.add("modo-ready"));
})();
