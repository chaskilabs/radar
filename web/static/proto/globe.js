// Prototype 1, "Dónde te aceptan": a slowly turning globe with a point for each country where the jobs
// open to the visitor's country are located (size = count) and fine gold arcs from the visitor's country.
// Data: /api/globo (numbers and ISO codes only). Drawing: cobe 2.0.1 (MIT, vendored; see LICENSE-cobe.txt). Renders only while
// visible and while the tab is visible; the country list next to it is the accessible content.
import createGlobe from "./cobe-2.0.1-map.f86398431d.js";

const PALETTE = {
  // light: cobe draws land as baseColor x 0.1 and sea as baseColor x shade, so a base above 1 gives pine-green
  // land on a sea that clips to paper white, with a soft green shading toward the rim
  light: { dark: 0, base: [1.25, 2.35, 1.75], glow: [0.985, 0.985, 0.98], marker: [0.62, 0.48, 0.22],
           origin: [0.12, 0.24, 0.17], arc: [0.65, 0.53, 0.29], bright: 5.2, diffuse: 1.1 },
  dark: { dark: 1, base: [0.20, 0.30, 0.25], glow: [0.07, 0.085, 0.078], marker: [0.80, 0.66, 0.38],
          origin: [0.72, 0.84, 0.76], arc: [0.78, 0.64, 0.36], bright: 4.2, diffuse: 1.4 },
};

function isDark() {
  const t = document.documentElement.getAttribute("data-theme");
  if (t) return t === "dark";
  return matchMedia("(prefers-color-scheme: dark)").matches;
}

// cobe's convention: these angles bring [lat, lng] to the front of the globe
const toAngles = (lat, lng) => [Math.PI - ((lng * Math.PI) / 180 - Math.PI / 2), (lat * Math.PI) / 180];

export async function start(sec) {
  const canvas = sec.querySelector(".globe-canvas");
  const probe = document.createElement("canvas");  // never probe the real canvas: it would fix its context type
  if (!canvas || !(probe.getContext("webgl2") || probe.getContext("webgl"))) { sec.classList.add("globe-off"); return; }
  const pais = sec.dataset.pais;
  const lat = Number(sec.dataset.lat);
  const lng = Number(sec.dataset.lng);
  if (!/^[A-Z]{2}$/.test(pais || "") || !Number.isFinite(lat) || !Number.isFinite(lng)) return;

  const res = await fetch("/api/globo?pais=" + encodeURIComponent(pais), { credentials: "same-origin" });
  if (!res.ok) { sec.classList.add("globe-off"); return; }
  const raw = await res.json();
  // keep only well-formed numeric points
  const pts = (Array.isArray(raw) ? raw : []).filter((p) => p && /^[A-Z]{2}$/.test(p.cc)
    && Number.isFinite(p.lat) && Number.isFinite(p.lng) && Number.isFinite(p.n) && p.n > 0).slice(0, 60);
  if (!pts.length) { sec.classList.add("globe-off"); return; }

  const pal = isDark() ? PALETTE.dark : PALETTE.light;
  const max = Math.max(...pts.map((p) => p.n));
  const rad0 = Math.PI / 180;
  const far = (p) => Math.acos(Math.min(1, Math.sin(lat * rad0) * Math.sin(p.lat * rad0)
    + Math.cos(lat * rad0) * Math.cos(p.lat * rad0) * Math.cos((p.lng - lng) * rad0))) / rad0;
  // the globe sways around the visitor's country, so only the hemisphere around it is ever in view
  const markers = pts.filter((p) => far(p) < 80).map((p) => ({
    location: [p.lat, p.lng],
    size: p.cc === pais ? 0.085 : 0.018 + 0.062 * Math.sqrt(p.n / max),
    color: p.cc === pais ? pal.origin : pal.marker,
  }));
  if (!pts.some((p) => p.cc === pais)) markers.push({ location: [lat, lng], size: 0.085, color: pal.origin });
  // arcs only to places on the visible side around the visitor's country (under ~75 degrees away)
  const arcs = pts.filter((p) => p.cc !== pais && far(p) < 75).slice(0, 14)
    .map((p) => ({ from: [lat, lng], to: [p.lat, p.lng] }));

  // build the globe in idle time, after the data arrived (its shaders compile in that task)
  await new Promise((r) => ("requestIdleCallback" in window ? requestIdleCallback(r, { timeout: 1500 }) : setTimeout(r, 50)));
  const [phi0, theta0] = toAngles(lat, lng);
  let phi = phi0;
  const theta = Math.max(-0.35, Math.min(0.45, theta0 * 0.6 + 0.18));
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  let globe = null;
  let raf = 0;
  let visible = false;
  let last = 0;
  let clock = 0;

  function make() {
    const size = canvas.getBoundingClientRect().width || 440;
    globe = createGlobe(canvas, {
      devicePixelRatio: dpr, width: size, height: size, phi, theta,
      dark: pal.dark, diffuse: pal.diffuse, mapSamples: 22000, mapBrightness: pal.bright, mapBaseBrightness: 0.02,
      baseColor: pal.base, markerColor: pal.marker, glowColor: pal.glow, markers, arcs,
      arcColor: pal.arc, arcWidth: 0.35, arcHeight: 0.22, markerElevation: 0, opacity: 0.92,
    });
  }

  function frame(now) {
    raf = 0;
    if (!visible || document.hidden || !globe) return;
    const dt = last ? Math.min(now - last, 50) : 16;
    last = now;
    // a slow sway around the visitor's country (it never turns away): about 40 s per swing
    clock += dt;
    phi = phi0 - 0.1 + 0.55 * Math.sin(clock * 0.00016);
    globe.update({ phi });
    raf = requestAnimationFrame(frame);
  }

  function run() {
    if (!raf && visible && !document.hidden) { last = 0; raf = requestAnimationFrame(frame); }
  }

  const io = new IntersectionObserver((entries) => {
    visible = entries.some((en) => en.isIntersecting);
    if (visible) {
      if (!globe) make();
      run();
    } else if (raf) {
      cancelAnimationFrame(raf);
      raf = 0;
    }
  });
  io.observe(canvas);
  document.addEventListener("visibilitychange", run);
  make();
  sec.classList.add("globe-on");
}
