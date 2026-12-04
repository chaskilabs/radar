"""Atlas image pipeline. Dev tool only (Pillow); never needed on the server.

usage:
  python -E -P pipeline.py proof  RAW_DIR OUT_DIR            # small previews of each crop
  python -E -P pipeline.py build  RAW_DIR OUT_DIR            # full export + manifest.json + lqip css
  python -E -P pipeline.py grain  OUT_DIR
  python -E -P pipeline.py og     OUT_DIR [RAW_DIR]          # 1200x630 Open Graph cards (from the exports if no RAW_DIR)
  python -E -P pipeline.py compare RAW_DIR OUT_DIR CMP_DIR   # 100% crops original vs exported

Per painting: an art-directed WIDE crop (2:1, desktop hero and bands) and a TALL crop (4:5, phones).
Crops are given as a centre (cx, cy) in 0..1 of the image after trimming the scan border (inset).
"""
import hashlib
import io
import json
import os
import random
import sys

from PIL import Image, ImageCms, ImageFilter

WIDE = 2.0
TALL = 0.8
WIDE_W = (960, 1600, 2400, 3200)
TALL_W = (640, 960, 1280, 1600)
Q_AVIF, Q_WEBP, Q_JPEG = 82, 90, 90
JPEG_MAX = 2400  # wide crop only; phones all decode AVIF or WebP

# key: (raw file, inset fraction l,t,r,b, wide (cx, cy, zoom), tall (cx, cy, zoom))
# zoom 1 = largest crop of that ratio that fits; >1 = tighter.
P = {
    "kensett-lake-george": ("home-kensett-lake-george", (0.012, 0.014, 0.012, 0.014), (0.5, 0.50, 1.0), (0.64, 0.5, 1.0)),
    "church-heart-andes": ("pe-church-heart-andes", (0.008, 0.012, 0.008, 0.012), (0.5, 0.5, 1.0), (0.27, 0.5, 1.0)),
    "church-cotopaxi": ("latam-church-cotopaxi", (0.006, 0.008, 0.006, 0.008), (0.5, 0.46, 1.0), (0.33, 0.5, 1.0)),
    "church-twilight": ("world-church-twilight", (0.008, 0.012, 0.008, 0.012), (0.5, 0.50, 1.0), (0.45, 0.5, 1.0)),
    "homer-nassau": ("carib-homer-nassau", (0.018, 0.022, 0.018, 0.022), (0.5, 0.42, 1.0), (0.44, 0.5, 1.0)),
    "greco-toledo": ("es-greco-toledo", (0.012, 0.010, 0.012, 0.012), (0.5, 0.40, 1.0), (0.5, 0.5, 1.0)),
    "gifford-tivoli": ("eu-gifford-tivoli", (0.012, 0.022, 0.014, 0.022), (0.5, 0.5, 1.0), (0.5, 0.5, 1.0)),
    "cole-oxbow": ("na-cole-oxbow", (0.010, 0.014, 0.010, 0.014), (0.5, 0.50, 1.0), (0.64, 0.5, 1.0)),
    "heade-marshes": ("na2-heade-marshes", (0.006, 0.012, 0.006, 0.012), (0.5, 0.5, 1.0), (0.66, 0.5, 1.0)),
    "hokusai-shower": ("asia-hokusai-shower", (0.022, 0.03, 0.022, 0.03), (0.66, 0.36, 1.12), (0.66, 0.5, 1.0)),
    "qu-ding-summer": ("asia2-quding-summer", (0.03, 0.04, 0.03, 0.04), (0.36, 0.5, 1.0), (0.33, 0.5, 1.0)),
    "lear-cedars": ("me-lear-cedars", (0.035, 0.04, 0.035, 0.04), (0.5, 0.42, 1.0), (0.6, 0.5, 1.0)),
    "courbet-calm-sea": ("sea-courbet-calm", (0.012, 0.014, 0.012, 0.014), (0.5, 0.62, 1.0), (0.5, 0.5, 1.0)),
}


def load_srgb(path):
    im = Image.open(path)
    im.load()
    icc = im.info.get("icc_profile")
    im = im.convert("RGB")
    if icc:
        src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
        desc = ImageCms.getProfileDescription(src).strip().lower()
        if "srgb" not in desc:
            im = ImageCms.profileToProfile(im, src, ImageCms.createProfile("sRGB"),
                                           renderingIntent=ImageCms.Intent.PERCEPTUAL, outputMode="RGB")
    return im


def crop_box(size, inset, spec, ratio):
    W, H = size
    l, t, r, b = inset
    x0, y0, x1, y1 = W * l, H * t, W * (1 - r), H * (1 - b)
    aw, ah = x1 - x0, y1 - y0
    cx, cy, zoom = spec
    if aw / ah > ratio:
        h = ah / zoom
        w = h * ratio
    else:
        w = aw / zoom
        h = w / ratio
    left = min(max(x0 + aw * cx - w / 2, x0), x1 - w)
    top = min(max(y0 + ah * cy - h / 2, y0), y1 - h)
    return tuple(int(round(v)) for v in (left, top, left + w, top + h))


def resize(im, w):
    if w >= im.width:
        return im.copy()
    h = int(round(im.height * w / im.width))
    out = im.resize((w, h), Image.LANCZOS, reducing_gap=3.0)
    # a light unsharp mask restores the crispness that downsampling softens; low amount, canvas stays natural
    return out.filter(ImageFilter.UnsharpMask(radius=0.6, percent=35, threshold=2))


def h10(data):
    return hashlib.sha256(data).hexdigest()[:10]


def enc(im, fmt):
    buf = io.BytesIO()
    if fmt == "avif":
        im.save(buf, "AVIF", quality=Q_AVIF, subsampling="4:4:4", speed=4, range="full")
    elif fmt == "webp":
        im.save(buf, "WEBP", quality=Q_WEBP, method=6, use_sharp_yuv=True)
    elif fmt == "jpg":
        im.save(buf, "JPEG", quality=Q_JPEG, progressive=True, optimize=True, subsampling="4:4:4")
    return buf.getvalue()


def widths_for(cw, steps):
    ws = [w for w in steps if w <= cw]
    if not ws or (cw - ws[-1] > 300 and cw < steps[-1]):
        ws.append(cw)
    return ws


def proof(raw, out):
    os.makedirs(out, exist_ok=True)
    for key, (fn, inset, wide, tall) in P.items():
        im = load_srgb(os.path.join(raw, fn + ".jpg"))
        for kind, spec, ratio in (("wide", wide, WIDE), ("tall", tall, TALL)):
            box = crop_box(im.size, inset, spec, ratio)
            c = im.crop(box)
            c.thumbnail((900, 900), Image.LANCZOS)
            c.save(os.path.join(out, f"{key}-{kind}.jpg"), quality=85)
            print(key, kind, box, box[2] - box[0], "x", box[3] - box[1])


def build(raw, out, only=()):
    """Full export; with keys in only, rebuilds just those paintings and keeps the rest of the manifest."""
    os.makedirs(out, exist_ok=True)
    keys = list(only) or list(P)
    for f in os.listdir(out):
        if f.endswith((".avif", ".webp", ".jpg")) and f.split(".")[0] in keys:
            os.remove(os.path.join(out, f))
    mpath = os.path.join(out, "manifest.json")
    manifest = json.load(open(mpath, encoding="utf-8")) if only and os.path.exists(mpath) else {}
    total = {}
    for key in keys:
        fn, inset, wide, tall = P[key]
        im = load_srgb(os.path.join(raw, fn + ".jpg"))
        entry = {}
        for kind, spec, ratio, steps in (("wide", wide, WIDE, WIDE_W), ("tall", tall, TALL, TALL_W)):
            box = crop_box(im.size, inset, spec, ratio)
            c = im.crop(box)
            ws = widths_for(c.width, steps)
            files = {"avif": {}, "webp": {}, "jpg": {}} if kind == "wide" else {"avif": {}, "webp": {}}
            for w in ws:
                r = resize(c, w)
                for fmt in files:
                    if fmt == "jpg" and w > JPEG_MAX:
                        continue  # JPEG is only for browsers without AVIF/WebP: none of them is on a 4K screen
                    data = enc(r, fmt)
                    name = f"{key}.{kind}.{w}.{h10(data)}.{fmt}"
                    with open(os.path.join(out, name), "wb") as fh:
                        fh.write(data)
                    files[fmt][str(w)] = name
                    total[key] = total.get(key, 0) + len(data)
                    print(f"{name:52s} {r.size} {len(data)/1024:8.1f} KB", flush=True)
            entry[kind] = {"w": ws, "h": [int(round(w / ratio)) for w in ws], "files": files}
        # placeholder: tiny blurred wide crop + average colour
        wbox = crop_box(im.size, inset, wide, WIDE)
        small = im.crop(wbox).resize((32, 16), Image.LANCZOS).filter(ImageFilter.GaussianBlur(0.6))
        buf = io.BytesIO()
        small.save(buf, "WEBP", quality=60, method=6)
        data = buf.getvalue()
        lq = f"{key}.lqip.{h10(data)}.webp"
        with open(os.path.join(out, lq), "wb") as fh:
            fh.write(data)
        tbox = crop_box(im.size, inset, tall, TALL)
        smallt = im.crop(tbox).resize((16, 20), Image.LANCZOS).filter(ImageFilter.GaussianBlur(0.6))
        buf = io.BytesIO()
        smallt.save(buf, "WEBP", quality=60, method=6)
        data = buf.getvalue()
        lqt = f"{key}.lqip-t.{h10(data)}.webp"
        with open(os.path.join(out, lqt), "wb") as fh:
            fh.write(data)
        avg = im.resize((1, 1), Image.BOX).getpixel((0, 0))
        entry["lqip"], entry["lqip_tall"], entry["color"] = lq, lqt, "#%02x%02x%02x" % avg
        manifest[key] = entry
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=1, sort_keys=True)
    print("TOTAL per painting (KB):")
    for k, v in total.items():
        print(f"  {k:24s} {v/1024:9.1f}")
    print(f"  {'ALL':24s} {sum(total.values())/1024/1024:9.2f} MB")


def grain(out):
    """Tileable fine grain: independent per-pixel noise (tiles seamlessly), softened with a wrap-around blur."""
    os.makedirs(out, exist_ok=True)
    n = 256
    rnd = random.Random(20261203)
    base = Image.new("L", (n, n))
    base.putdata([max(0, min(255, int(rnd.gauss(128, 46)))) for _ in range(n * n)])
    big = Image.new("L", (n * 3, n * 3))
    for i in range(3):
        for j in range(3):
            big.paste(base, (i * n, j * n))
    big = big.filter(ImageFilter.GaussianBlur(0.45)).crop((n, n, 2 * n, 2 * n))
    big = big.point(lambda v: min(255, (v // 12) * 12 + 6))  # 22 grey levels: invisible as grain, compresses well
    # luminance noise centred on mid grey; used with mix-blend-mode: soft-light at low opacity
    rgba = Image.merge("RGBA", (big, big, big, Image.new("L", (n, n), 255)))
    buf = io.BytesIO()
    rgba.convert("L").save(buf, "PNG", optimize=True)
    data = buf.getvalue()
    name = f"grain.{h10(data)}.png"
    for f in os.listdir(out):
        if f.startswith("grain."):
            os.remove(os.path.join(out, f))
    with open(os.path.join(out, name), "wb") as fh:
        fh.write(data)
    print(name, len(data))


def blur(raw, out):
    """Pre-blurred derivatives for the scroll dissolve (the browser crossfades to these instead of animating
    filter: blur on a 3200 px image). Wide 1200x600 and tall 640x800, heavy Gaussian, AVIF + WebP."""
    path = os.path.join(out, "manifest.json")
    man = json.load(open(path, encoding="utf-8"))
    for f in os.listdir(out):
        if ".blur-" in f:
            os.remove(os.path.join(out, f))
    for key, (fn, inset, wide, tall) in P.items():
        im = load_srgb(os.path.join(raw, fn + ".jpg"))
        entry = {}
        for kind, spec, ratio, w, sigma in (("wide", wide, WIDE, 1200, 26), ("tall", tall, TALL, 640, 16)):
            c = im.crop(crop_box(im.size, inset, spec, ratio))
            h = int(round(w / ratio))
            # blur at 2x then downsample: smoother falloff, no blockiness
            b = c.resize((w * 2, h * 2), Image.LANCZOS).filter(ImageFilter.GaussianBlur(sigma * 2)).resize((w, h), Image.LANCZOS)
            files = {}
            for fmt in ("avif", "webp"):
                buf = io.BytesIO()
                if fmt == "avif":
                    b.save(buf, "AVIF", quality=72, subsampling="4:4:4", speed=4)
                else:
                    b.save(buf, "WEBP", quality=86, method=6, use_sharp_yuv=True)
                data = buf.getvalue()
                name = f"{key}.blur-{kind}.{w}.{h10(data)}.{fmt}"
                with open(os.path.join(out, name), "wb") as fh:
                    fh.write(data)
                files[fmt] = name
                print(f"{name:52s} {len(data)/1024:7.1f} KB")
            entry[kind] = {"w": w, "h": h, "files": files}
        man[key]["blur"] = entry
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(man, fh, indent=1, sort_keys=True)


def og(out, raw=None):
    """Open Graph card per painting: 1200x630 JPEG (LinkedIn, WhatsApp and X read JPEG everywhere), the wide
    crop's centre band. From the raw scan when RAW_DIR is given, else from the largest exported wide JPEG
    (2:1, at least 2400 px wide, so the card is still a downscale). Written as manifest[key]["og"]."""
    path = os.path.join(out, "manifest.json")
    man = json.load(open(path, encoding="utf-8"))
    for f in os.listdir(out):
        if ".og." in f:
            os.remove(os.path.join(out, f))
    W, H = 1200, 630
    for key, (fn, inset, wide, tall) in P.items():
        if raw:
            im = load_srgb(os.path.join(raw, fn + ".jpg"))
            im = im.crop(crop_box(im.size, inset, wide, WIDE))
        else:
            jp = man[key]["wide"]["files"]["jpg"]
            im = Image.open(os.path.join(out, jp[str(max(int(w) for w in jp))])).convert("RGB")
        h = int(round(im.height * W / im.width))
        if h < H:  # wider than 1200:630 after scaling to 1200: scale to the height instead
            im = im.resize((int(round(im.width * H / im.height)), H), Image.LANCZOS)
        else:
            im = im.resize((W, h), Image.LANCZOS)
        left, top = (im.width - W) // 2, (im.height - H) // 2
        card = im.crop((left, top, left + W, top + H)).filter(ImageFilter.UnsharpMask(radius=0.6, percent=30, threshold=2))
        data = enc(card, "jpg")
        name = f"{key}.og.1200.{h10(data)}.jpg"
        with open(os.path.join(out, name), "wb") as fh:
            fh.write(data)
        man[key]["og"] = {"w": W, "h": H, "file": name}
        print(f"{name:52s} {len(data)/1024:7.1f} KB")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(man, fh, indent=1, sort_keys=True)


def trim(out):
    """Apply the JPEG rule to an existing build (drops tall JPEGs and wide JPEGs above JPEG_MAX)."""
    path = os.path.join(out, "manifest.json")
    man = json.load(open(path, encoding="utf-8"))
    gone = 0
    for key, m in man.items():
        if key.startswith("_"):
            continue
        for kind in ("wide", "tall"):
            jp = m[kind]["files"].get("jpg", {})
            for w in list(jp):
                if kind == "tall" or int(w) > JPEG_MAX:
                    f = os.path.join(out, jp.pop(w))
                    gone += os.path.getsize(f)
                    os.remove(f)
            if kind == "tall":
                m[kind]["files"].pop("jpg", None)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(man, fh, indent=1, sort_keys=True)
    print("removed MB", round(gone / 1024 / 1024, 1))


def css(out):
    """Placeholder rules per painting (average colour + tiny blurred image), written as a hashed css file
    whose name goes into manifest['_css']."""
    path = os.path.join(out, "manifest.json")
    man = json.load(open(path, encoding="utf-8"))
    rules, tall = [], []
    for key, m in sorted(man.items()):
        if key.startswith("_"):
            continue
        rules.append(f".art-{key}{{background-color:{m['color']};background-image:url(/static/atlas/{m['lqip']})}}")
        tall.append(f".art-{key}{{background-image:url(/static/atlas/{m['lqip_tall']})}}")
    text = ("/* generated by the atlas pipeline: placeholder colour and blurred thumbnail behind each painting */\n"
            + "\n".join(rules) + "\n@media (max-width:700px){\n" + "\n".join(tall) + "\n}\n")
    data = text.encode("utf-8")
    for f in os.listdir(out):
        if f.startswith("art.") and f.endswith(".css"):
            os.remove(os.path.join(out, f))
    name = f"art.{h10(data)}.css"
    with open(os.path.join(out, name), "wb") as fh:
        fh.write(data)
    man["_css"] = name
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(man, fh, indent=1, sort_keys=True)
    print(name, len(data))


def compare(raw, out, cmp_dir):
    """Same 600x400 region at 100%: crop of the original scaled to the export size vs the exported files."""
    os.makedirs(cmp_dir, exist_ok=True)
    man = json.load(open(os.path.join(out, "manifest.json"), encoding="utf-8"))
    for key in ("kensett-lake-george", "church-heart-andes", "hokusai-shower", "greco-toledo"):
        fn, inset, wide, tall = P[key]
        im = load_srgb(os.path.join(raw, fn + ".jpg"))
        c = im.crop(crop_box(im.size, inset, wide, WIDE))
        w = max(int(x) for x in man[key]["wide"]["files"]["jpg"])  # largest width present in all three formats
        ref = c.resize((w, int(round(w / WIDE))), Image.LANCZOS) if w < c.width else c
        x, y = int(ref.width * 0.55), int(ref.height * 0.55)
        region = (x, y, x + 600, y + 400)
        tiles = [ref.crop(region)]
        for fmt in ("avif", "webp", "jpg"):
            tiles.append(Image.open(os.path.join(out, man[key]["wide"]["files"][fmt][str(w)])).convert("RGB").crop(region))
        sheet = Image.new("RGB", (1200, 800), "white")
        for i, t in enumerate(tiles):
            sheet.paste(t, ((i % 2) * 600, (i // 2) * 400))
        sheet.save(os.path.join(cmp_dir, f"{key}-{w}.png"))
        print(key, w, "ref | avif / webp | jpg")


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "proof":
        proof(sys.argv[2], sys.argv[3])
    elif cmd == "build":
        build(sys.argv[2], sys.argv[3], sys.argv[4:])
    elif cmd == "grain":
        grain(sys.argv[2])
    elif cmd == "blur":
        blur(sys.argv[2], sys.argv[3])
    elif cmd == "og":
        og(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
    elif cmd == "trim":
        trim(sys.argv[2])
    elif cmd == "css":
        css(sys.argv[2])
    elif cmd == "compare":
        compare(sys.argv[2], sys.argv[3], sys.argv[4])

