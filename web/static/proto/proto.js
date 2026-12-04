// radar empleos, Atlas prototypes (?proto=1 only). A module script: deferred, never blocks parsing.
// It loads nothing heavy by itself: the globe module once its section is really in view, the painterly
// dissolve on the first scroll (the moment it is needed), always after load and in idle time. Desktop only, and never with reduced motion.
// Every failure leaves the page as it is (the CSS dissolve and the country list are the fallbacks).

const desk = matchMedia("(min-width: 1024px) and (prefers-reduced-motion: no-preference)");

function idle(fn) {
  if ("requestIdleCallback" in window) requestIdleCallback(fn, { timeout: 2000 });
  else setTimeout(fn, 200);
}

function afterLoad(fn) {
  if (document.readyState === "complete") idle(fn);
  else addEventListener("load", () => idle(fn), { once: true });
}

if (desk.matches) {
  const sec = document.querySelector(".globe-sec");
  if (sec) {
    const io = new IntersectionObserver((entries) => {
      if (!entries.some((en) => en.isIntersecting)) return;
      io.disconnect();
      afterLoad(() => import("./globe.js").then((m) => m.start(sec)).catch(() => {}));
    }, { threshold: 0.2 });
    io.observe(sec);
  }
  const plate = document.querySelector(".hero .plate[data-gl-src]");
  if (plate) {
    const go = () => afterLoad(() => import("./dissolve.js").then((m) => m.start(plate)).catch(() => {}));
    if (scrollY > 0) go();
    else addEventListener("scroll", go, { once: true, passive: true });
  }
}
