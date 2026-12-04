// Prototype 2: painterly dissolve of the hero painting on scroll (WebGL2, no library).
// A canvas over the <picture> draws the same painting; as the visitor scrolls through the hero it breaks
// into dry-brush strokes (long smooth shapes along two stroke directions, with bristle streaks) that lift
// away into the page colour, top first; at the lifting edge the paint softens and drags along the stroke. Scrolling back restores it. The <picture> stays underneath: if anything
// fails, the canvas is simply never shown and the CSS dissolve runs as before.

const VS = `#version 300 es
in vec2 p;
out vec2 v;
void main() { v = p * 0.5 + 0.5; gl_Position = vec4(p, 0.0, 1.0); }`;

const FS = `#version 300 es
precision highp float;
in vec2 v;
out vec4 o;
uniform sampler2D img;
uniform float prog;
uniform vec2 scale;
uniform vec2 offs;
uniform float aspect;
uniform vec3 paper;
uniform float density;
float h(vec2 q) { return fract(sin(dot(q, vec2(127.1, 311.7))) * 43758.5453); }
float n(vec2 q) {
  vec2 i = floor(q), f = fract(q);
  f = f * f * (3.0 - 2.0 * f);
  return mix(mix(h(i), h(i + vec2(1, 0)), f.x), mix(h(i + vec2(0, 1)), h(i + vec2(1, 1)), f.x), f.y);
}
mat2 rot(float a) { float c = cos(a), s = sin(a); return mat2(c, s, -s, c); }
// Dry brush: long smooth shapes laid along one stroke direction (fixed angle, so no swirl and no contour
// lines), with fine bristle streaks running along the stroke.
float brush(vec2 P, float ang, vec2 seed) {
  vec2 S = rot(ang) * P + seed;
  float body = n(S * vec2(0.22, 1.35)) * 0.62 + n(S * vec2(0.5, 2.9) + 5.1) * 0.24;
  float bristle = n(S * vec2(0.9, 14.0) + 2.3);
  return body + bristle * 0.14;
}
void main() {
  vec2 uv = vec2(v.x, 1.0 - v.y);
  vec2 tuv = uv * scale + offs;
  vec2 P = vec2(uv.x * aspect, uv.y) * density;
  // two stroke directions, blended by a broad, slow mask (the hand changes direction across the canvas)
  float m = smoothstep(0.35, 0.65, n(P * 0.045 + 7.7));
  float A = -0.36, B = 0.58;
  float field = mix(brush(P, A, vec2(0.0)), brush(P, B, vec2(13.0, 4.0)), m);
  float ang = mix(A, B, m);
  // the top lets go first, the way the page moves
  field = field * 0.78 + uv.y * 0.22;
  float t = prog * 1.36 - 0.18;
  float keep = smoothstep(t - 0.012, t + 0.05, field);           // 1 = still painted
  float near = 1.0 - smoothstep(t, t + 0.16, field);             // close to the lifting edge
  // at the edge the paint softens and drags a little along the stroke
  vec2 dir = rot(ang) * vec2(1.0, 0.0);
  vec2 drag = dir * near * 0.018;
  vec3 c = texture(img, tuv + drag * scale, near * 2.2).rgb;
  o = vec4(mix(paper, c, keep), 1.0);
}`;

function parseColor(str) {
  const m = /^#([0-9a-f]{6})$/i.exec((str || "").trim());
  if (!m) return [0.98, 0.98, 0.98];
  const x = parseInt(m[1], 16);
  return [(x >> 16 & 255) / 255, (x >> 8 & 255) / 255, (x & 255) / 255];
}

function compile(gl, type, src) {
  const s = gl.createShader(type);
  gl.shaderSource(s, src);
  gl.compileShader(s);
  if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error("shader");
  return s;
}

export async function start(plate) {
  const src = plate.dataset.glSrc || "";
  if (!/^\/static\/atlas\/[\w.-]+\.webp$/.test(src)) return;
  const canvas = document.createElement("canvas");
  const gl = canvas.getContext("webgl2", { alpha: false, antialias: false, powerPreference: "low-power" });
  if (!gl) return;

  const im = new Image();
  im.decoding = "async";
  im.src = src;
  await im.decode();
  const bmp = await createImageBitmap(im);

  const prog = gl.createProgram();
  gl.attachShader(prog, compile(gl, gl.VERTEX_SHADER, VS));
  gl.attachShader(prog, compile(gl, gl.FRAGMENT_SHADER, FS));
  gl.linkProgram(prog);
  // let the driver compile off the main thread when it can (no long task while the page is in use)
  const par = gl.getExtension("KHR_parallel_shader_compile");
  if (par) {
    while (!gl.getProgramParameter(prog, par.COMPLETION_STATUS_KHR)) await new Promise((r) => setTimeout(r, 32));
  }
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) return;
  gl.useProgram(prog);
  const buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
  const loc = gl.getAttribLocation(prog, "p");
  gl.enableVertexAttribArray(loc);
  gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
  const tex = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, tex);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, bmp);
  gl.generateMipmap(gl.TEXTURE_2D);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  const U = (k) => gl.getUniformLocation(prog, k);
  const uProg = U("prog"), uScale = U("scale"), uOffs = U("offs"), uAspect = U("aspect"), uPaper = U("paper");
  const uDensity = U("density");

  canvas.className = "gl-canvas";
  canvas.setAttribute("aria-hidden", "true");
  plate.querySelector("picture.sharp").after(canvas);
  plate.classList.add("gl-on");

  const short = !!plate.closest(".hero-short");
  let W = 0, H = 0, visible = true, raf = 0, drawn = -1;

  function layout() {
    const r = plate.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 1.5);   // moderate: the strokes are soft anyway
    W = Math.max(1, Math.round(r.width * dpr));
    H = Math.max(1, Math.round(r.height * dpr));
    canvas.width = W;
    canvas.height = H;
    gl.viewport(0, 0, W, H);
    // object-fit: cover with the same object-position as the <picture>
    const cs = getComputedStyle(plate);
    const px = (parseFloat(cs.getPropertyValue("--px")) || 50) / 100;
    const py = (parseFloat(cs.getPropertyValue("--py")) || 50) / 100;
    const s = Math.max(r.width / bmp.width, r.height / bmp.height);
    const dw = bmp.width * s, dh = bmp.height * s;
    gl.uniform2f(uScale, r.width / dw, r.height / dh);
    gl.uniform2f(uOffs, -((r.width - dw) * px) / dw, -((r.height - dh) * py) / dh);
    gl.uniform1f(uAspect, r.width / r.height);
    gl.uniform1f(uDensity, r.height / 22);        // strokes scale with the plate, about 22 css px per unit
    gl.uniform3fv(uPaper, parseColor(getComputedStyle(document.documentElement).getPropertyValue("--paper")));
    drawn = -1;
  }

  function progress() {
    const range = innerHeight * (short ? 0.52 : 0.78);
    return Math.min(1, Math.max(0, scrollY / range));
  }

  function frame() {
    raf = 0;
    if (!visible || document.hidden) return;
    const p = progress();
    if (Math.abs(p - drawn) < 0.0005) return;
    drawn = p;
    // at rest the sharp <picture> (full resolution) shows; the canvas takes over as soon as strokes begin
    canvas.style.opacity = String(Math.min(1, p / 0.04));
    if (p > 0) {
      gl.uniform1f(uProg, p);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    }
  }

  const tick = () => { if (!raf) raf = requestAnimationFrame(frame); };
  new IntersectionObserver((en) => { visible = en.some((x) => x.isIntersecting); tick(); }).observe(plate);
  addEventListener("scroll", tick, { passive: true });
  addEventListener("resize", () => { layout(); tick(); });
  document.addEventListener("visibilitychange", tick);
  layout();
  tick();
}
