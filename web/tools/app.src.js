// radar empleos: the search page and /empresas update in place, no full reload. Readable source; tools/build_app.py
// strips comments and indentation into static/app.<hash>.js.
// Progressive enhancement: links and the GET form keep working without this file. Nothing here builds HTML:
// the server answers "X-Radar-Partial: 1" with its own escaped hero and results, and we only move those nodes.
(() => {
  const D = document, R = D.documentElement;
  if (!window.fetch || !window.AbortController || !window.DOMParser || !history.pushState
      || /[?&]proto=1/.test(location.search) || !D.querySelector(".cat")) return;
  const $ = (s, r = D) => r.querySelector(s);
  const still = matchMedia("(prefers-reduced-motion: reduce)");
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const P = location.pathname;  // "/" or "/empresas": the page this script runs on
  let ctl = null, here = P + location.search, held = false;

  function busy(on) {
    const c = $(".cat");
    if (c) on ? c.setAttribute("aria-busy", "true") : c.removeAttribute("aria-busy");
  }

  function quiet(msg) {  // a small message under the count; the old results stay
    const h = $(".cat-head");
    if (!h) return;
    let p = $(".swap-err", h);
    if (!p) {
      p = D.createElement("p");
      p.className = "swap-err";
      p.setAttribute("role", "alert");
      h.append(p);
    }
    p.textContent = msg;
  }

  // the form keeps the user's own node (focus, caret); only its values follow the new state
  function sync(of, nf, keep) {
    for (const x of of.querySelectorAll("input[type=hidden]")) x.remove();
    for (const x of nf.querySelectorAll("input[type=hidden]")) of.prepend(x);
    for (const el of nf.elements) {
      const o = el.name && of.elements.namedItem(el.name);
      if (o && o !== keep) o.checked = el.checked, o.value = el.value;  // checked: the related-areas box
    }
    const od = $("details", of), nd = $("details", nf);
    if (od && nd && nd.open) od.open = true;
  }

  // keep the viewport exactly where it was: a shorter list must not pull the page up
  function hold(y) {
    const c = $(".cat");
    const short = y + innerHeight - R.scrollHeight;
    if (short > 0) {
      c.style.minHeight = c.offsetHeight + short + "px";
      held = true;
    }
    if (Math.abs(scrollY - y) > 1) scrollTo({ top: y, behavior: "instant" });
  }
  addEventListener("scroll", () => {  // give the borrowed space back as the user scrolls up
    if (!held) return;
    const c = $(".cat"), extra = R.scrollHeight - scrollY - innerHeight;
    if (extra <= 0) return;
    const m = parseFloat(c.style.minHeight) - extra;
    if (m > 0) c.style.minHeight = m + "px";
    else { c.style.minHeight = ""; held = false; }
  }, { passive: true });

  function form(f) {  // the GET form as a clean URL on its own action (empty fields dropped, period only with a salary)
    const p = new URLSearchParams();
    for (const [k, v] of new FormData(f)) {
      if (v === "" || (k === "periodo" && !String(f.elements.namedItem("salario")?.value || "").trim())) continue;
      p.append(k, v);
    }
    const s = p.toString();
    return f.getAttribute("action") + (s ? "?" + s : "");
  }

  async function go(href, how) {
    const u = new URL(href, location.href), url = u.pathname + u.search;
    if (ctl) ctl.abort();
    const my = ctl = new AbortController();
    const y = scrollY;
    busy(true);
    let res, doc;
    try {
      res = await fetch(url, { headers: { "X-Radar-Partial": "1" }, credentials: "same-origin", signal: my.signal });
      if (res.ok) doc = new DOMParser().parseFromString(await res.text(), "text/html");
    } catch (err) {
      if (err.name !== "AbortError") location.assign(url);  // offline or blocked: a normal navigation
      return;
    }
    if (my !== ctl) return;
    const nc = doc && $(".cat", doc), nh = doc && $(".hero", doc), oh = $(".hero");
    if (!nc) {
      if (how.pop) return location.reload();
      busy(false);
      return quiet(res.status === 429 ? "Demasiadas consultas. Espera un minuto."
        : "No pudimos actualizar los resultados. Prueba de nuevo.");
    }
    const art = oh && nh && $(".plate", oh).className !== $(".plate", nh).className;
    if (art) {  // the new painting is fetched and decoded before anything moves: no flash
      D.adoptNode(nh);
      const img = $("picture.sharp img", nh);
      if (img) {
        img.loading = "eager";
        await Promise.race([img.decode().catch(() => {}), wait(2500)]);
      }
      if (my !== ctl) return;
    }
    const ae = D.activeElement, oc = $(".cat");
    const ci = [...oc.querySelectorAll(".opts a")].indexOf(ae);
    const swap = () => {
      R.classList.add("swapping");  // no scroll anchoring while the list changes height
      if (oh && nh) {
        const of = $("form", oh), nf = $("form", nh);
        if (of && nf) sync(of, nf, how.pop ? null : ae);
        if (art) {
          if (of && nf) {  // the intro line lives in the form's copy block: follow the new hero
            const ol = $(".lede", of), nl = $(".lede", nf), oc2 = $(".copy", of);
            if (ol) ol.remove();
            if (nl && oc2) oc2.append(nl);
            nf.replaceWith(of);
          }
          oh.replaceWith(nh);
          if (!D.startViewTransition || still.matches) nh.classList.add("art-in");
        }
      }
      D.adoptNode(nc);
      oc.replaceWith(nc);
      held = false;
      if (how.page || !D.startViewTransition) nc.classList.add("cat-in");
      if (how.push) history[url === here ? "replaceState" : "pushState"](null, "", url);
      here = location.pathname + location.search;
      for (const a of D.querySelectorAll("a.tg, .auto-mode a")) {  // the no-script toggle comes back here
        const u = new URL(a.href);
        u.searchParams.set("volver", here);
        a.href = u;
      }
      if (!how.page) hold(y);
      const fo = ci >= 0 ? nc.querySelectorAll(".opts a")[ci]
        : ae && ae.closest && ae.closest(".pager") ? $(".result-head", nc) : ae;
      if (fo && fo.isConnected && fo !== D.activeElement) fo.focus({ preventScroll: true });
      const live = $("#anuncio"), head = $(".result-head", nc);
      if (live && head) live.textContent = head.textContent.trim().replace(/[.,] [Ll]as más recientes primero\.$/, "");
      requestAnimationFrame(() => requestAnimationFrame(() => R.classList.remove("swapping")));
    };
    if (D.startViewTransition && !still.matches && !how.page) {
      R.classList.toggle("vt-list", !art);  // the painting is its own layer only when it changes
      const vt = D.startViewTransition(swap);
      const done = () => R.classList.remove("vt-list");
      vt.finished.then(done, done);
      await vt.updateCallbackDone.catch(() => {});
    } else {
      swap();
    }
    if (how.page) {
      const c = $(".cat");
      if (c.getBoundingClientRect().top < 0) c.scrollIntoView({ behavior: still.matches ? "auto" : "smooth", block: "start" });
    }
  }

  const plain = (e) => e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey;

  D.addEventListener("click", (e) => {
    const a = !plain(e) && e.target.closest && e.target.closest(".cat .opts a, .cat .pager a");
    if (!a) return;
    e.preventDefault();
    const page = !!a.closest(".pager");
    if (!page) {  // optimistic: the chip is marked before the results arrive
      for (const s of a.parentNode.querySelectorAll("a")) s.removeAttribute("aria-current");
      a.setAttribute("aria-current", "true");
    }
    go(a.href, { push: 1, page });
  });
  D.addEventListener("submit", (e) => {
    const f = e.target;
    if (e.defaultPrevented || !f.matches("form.finder")) return;
    e.preventDefault();
    go(form(f), { push: 1 });
  });
  D.addEventListener("change", (e) => {  // the country applies at once; the other fields wait for the button
    if (e.target.id === "f-pais" && e.target.form) go(form(e.target.form), { push: 1 });
  });
  addEventListener("popstate", () => {
    const now = location.pathname + location.search;
    if (now !== here && location.pathname === P) go(location.href, { pop: 1 });
  });
})();
