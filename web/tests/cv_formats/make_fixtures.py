"""Render the synthetic CVs (cvs.py) into every CV format /para-ti reads; output in files/ (committed, so the tests
need none of the libraries below).

    python tests/cv_formats/make_fixtures.py

Needs reportlab (PDF), python-docx (DOCX), PyMuPDF (scans and images), Pillow (JPG/WEBP, the phone photo) and
pypdf (password PDF). ODT, RTF, DOC (a minimal Word 97 binary in a hand-written CFB container), HTML, Markdown,
TXT and Pages are written byte by byte here. No Word or LibreOffice on this machine, so the DOC/ODT/RTF files are
hand-made to the specs (MS-DOC, MS-CFB, ODF 1.2, RTF 1.9), not saved by those programs.
"""
import io
import os
import random
import struct
import sys
import zipfile
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from cvs import CVS, TWO_COL, lines, text  # noqa: E402

OUT = os.path.join(HERE, "files")


def put(name, data):
    with open(os.path.join(OUT, name), "wb") as fh:
        fh.write(data)


def sections(cv):
    return [("left", h, b) for h, b in cv["left"]] + [("right", h, b) for h, b in cv["right"]]


# ------------------------------------------------------------------------------------------------ PDF (reportlab)

def pdf_bytes(cv, two_col):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import simpleSplit
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    W, H = A4
    ops = []   # (y, x, font, size, text)
    y = H - 60
    name, title, contact = cv["head"]
    ops.append((y, 50, "Helvetica-Bold", 20, name)); y -= 22
    ops.append((y, 50, "Helvetica", 12, title)); y -= 16
    ops.append((y, 50, "Helvetica", 9, contact)); y -= 30
    top = y
    if two_col:
        side_left = cv["id"].startswith("cv2")
        lw = 160 if side_left else 320
        cols = {"left": (50, lw), "right": (50 + lw + 28, W - 50 - (50 + lw + 28))}
    else:
        cols = {"left": (50, W - 100), "right": (50, W - 100)}
    ys = {"left": top, "right": top}
    for part, head, body in sections(cv):
        x, w = cols[part]
        yy = ys[part] if two_col else ys["left"]
        ops.append((yy, x, "Helvetica-Bold", 11.5, head)); yy -= 16
        for ln in body:
            for piece in simpleSplit(ln, "Helvetica", 9.5, w):
                ops.append((yy, x, "Helvetica", 9.5, piece)); yy -= 12.5
        yy -= 8
        if two_col:
            ys[part] = yy
        else:
            ys["left"] = yy
    if two_col:   # many generators write a page line by line across the columns: emulate that order
        ops.sort(key=lambda o: (-round(o[0]), o[1]))
    for yy, x, font, size, t in ops:
        c.setFont(font, size)
        c.drawString(x, yy, t)
    c.showPage()
    c.save()
    return buf.getvalue()


# ------------------------------------------------------------------------------------------------ DOCX (python-docx)

W_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
TEXTBOX = ('<w:r ' + W_NS + ' xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
           'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
           'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
           'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:v="urn:schemas-microsoft-com:vml">'
           '<mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><wp:inline><wp:extent cx="2000000" cy="800000"/>'
           '<wp:docPr id="7" name="Cuadro de texto 1"/><a:graphic><a:graphicData '
           'uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"><wps:wsp><wps:txbx><w:txbxContent>'
           '{paras}</w:txbxContent></wps:txbx><wps:bodyPr/></wps:wsp></a:graphicData></a:graphic></wp:inline>'
           '</w:drawing></mc:Choice><mc:Fallback><w:pict><v:shape><v:textbox><w:txbxContent>{paras}</w:txbxContent>'
           '</v:textbox></v:shape></w:pict></mc:Fallback></mc:AlternateContent></w:r>')


def docx_bytes(cv):
    import docx
    from docx.oxml import parse_xml
    d = docx.Document()
    cid = cv["id"]
    if cid.startswith("cv5"):   # name and contact in the page header, tools in a table, languages in a text box
        hdr = d.sections[0].header
        hdr.paragraphs[0].text = cv["head"][0]
        for ln in cv["head"][1:]:
            hdr.add_paragraph(ln)
    else:
        for ln in cv["head"]:
            d.add_paragraph(ln)
    d.add_paragraph("")

    def write(container, items):
        for part, head, body in items:
            container.add_paragraph().add_run(head).bold = True
            if cid.startswith("cv5") and head == "Herramientas":
                t = container.add_table(rows=2, cols=2)
                for k, item in enumerate(body):
                    t.cell(k // 2, k % 2).text = item
            elif cid.startswith("cv5") and head == "Idiomas":
                paras = "".join(f"<w:p><w:r><w:t>{escape(x)}</w:t></w:r></w:p>" for x in body)
                p = container.add_paragraph()
                p._p.append(parse_xml(TEXTBOX.replace("{paras}", paras)))
            else:
                for ln in body:
                    p = container.add_paragraph()
                    if ln.startswith("- "):
                        p.add_run(ln)
                    else:
                        # split the run like Word does (runs break at formatting and spell-check marks)
                        half = len(ln) // 2
                        p.add_run(ln[:half])
                        p.add_run(ln[half:])
            container.add_paragraph("")

    items = sections(cv)
    if cv["id"] in TWO_COL and not cid.startswith("cv5"):   # the two columns of a template: a one-row table
        t = d.add_table(rows=1, cols=2)
        write(t.cell(0, 0), [x for x in items if x[0] == "left"])
        write(t.cell(0, 1), [x for x in items if x[0] == "right"])
    else:
        write(d, items)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------------------------------------ ODT (by hand)

ODF_NS = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
          'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
          'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
          'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
          'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
          'xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0" '
          'xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" office:version="1.2"')


def odf_p(t, tag="text:p"):
    # double spaces as <text:s/>, the way ODF stores them
    t = escape(t).replace("  ", ' <text:s/>')
    return f"<{tag}>{t}</{tag}>"


def odt_bytes(cv):
    cid = cv["id"]
    body = []
    head_xml = ""
    if cid.startswith("cv5"):
        head_xml = "".join(odf_p(x) for x in cv["head"])
    else:
        body += [odf_p(cv["head"][0], 'text:h text:outline-level="1"')] + [odf_p(x) for x in cv["head"][1:]]
    body.append("<text:p/>")

    def block(items):
        out = []
        for part, head, lines_ in items:
            out.append(f'<text:h text:outline-level="2">{escape(head)}</text:h>')
            if cid.startswith("cv5") and head == "Idiomas":
                inner = "".join(odf_p(x) for x in lines_)
                out.append('<text:p><draw:frame draw:name="Marco1" svg:width="6cm"><draw:text-box>'
                           f'{inner}</draw:text-box></draw:frame></text:p>')
                continue
            bullets = [x for x in lines_ if x.startswith("- ")]
            for ln in lines_:
                if ln.startswith("- ") and bullets:
                    out.append("<text:list><text:list-item>" + odf_p(ln) + "</text:list-item></text:list>")
                else:
                    out.append(odf_p(ln))
            out.append("<text:p/>")
        return out

    items = sections(cv)
    if cid in TWO_COL and not cid.startswith("cv5"):
        left = "".join(block([x for x in items if x[0] == "left"]))
        right = "".join(block([x for x in items if x[0] == "right"]))
        body.append('<table:table table:name="Tabla1"><table:table-column table:number-columns-repeated="2"/>'
                    f'<table:table-row><table:table-cell office:value-type="string">{left}</table:table-cell>'
                    f'<table:table-cell office:value-type="string">{right}</table:table-cell></table:table-row>'
                    '</table:table>')
    else:
        body += block(items)
    content = (f'<?xml version="1.0" encoding="UTF-8"?>\n<office:document-content {ODF_NS}>'
               '<office:body><office:text><text:sequence-decls><text:sequence-decl text:name="Illustration"/>'
               '</text:sequence-decls>' + "".join(body) +
               '<office:annotation><text:p>Comentario interno que no es parte del CV</text:p></office:annotation>'
               '</office:text></office:body></office:document-content>')
    styles = (f'<?xml version="1.0" encoding="UTF-8"?>\n<office:document-styles {ODF_NS}><office:styles>'
              '<style:style style:name="Standard" style:family="paragraph"/></office:styles>'
              '<office:master-styles><style:master-page style:name="Standard">'
              f'<style:header>{head_xml}</style:header></style:master-page></office:master-styles>'
              '</office:document-styles>')
    manifest = ('<?xml version="1.0" encoding="UTF-8"?>\n<manifest:manifest '
                'xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.2">'
                '<manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.text"/>'
                '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
                '<manifest:file-entry manifest:full-path="styles.xml" manifest:media-type="text/xml"/>'
                '</manifest:manifest>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/vnd.oasis.opendocument.text")
        z.writestr("content.xml", content, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("styles.xml", styles, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("META-INF/manifest.xml", manifest, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


# ------------------------------------------------------------------------------------------------ RTF (by hand)

def rtf_escape(t, mode):
    out = []
    for ch in t:
        o = ord(ch)
        if ch in "\\{}":
            out.append("\\" + ch)
        elif o < 128:
            out.append(ch)
        elif mode == "hex" and ch.encode("cp1252", "ignore"):
            out.append("".join(f"\\'{x:02x}" for x in ch.encode("cp1252")))
        else:   # \uN plus a one-character fallback that \uc1 tells readers to skip (an escaped byte here)
            out.append(f"\\u{o if o < 32768 else o - 65536}\\'3f")
    return "".join(out)


def rtf_bytes(cv, mode):
    e = lambda t: rtf_escape(t, mode)  # noqa: E731
    out = [r"{\rtf1\ansi\ansicpg1252\deff0\uc1{\fonttbl{\f0\fswiss\fcharset0 Calibri;}{\f1\fnil Symbol;}}"
           r"{\colortbl;\red0\green0\blue0;\red200\green30\blue30;}"
           r"{\stylesheet{\s0 Normal;}{\s1 heading 1;}}{\*\generator Prueba RTF 1.0;}"
           r"{\info{\title Curriculum}{\author Generador de pruebas}}"
           r"{\*\rsidtbl \rsid123456}\viewkind4\pard\f0\fs22 "]
    name, title, contact = cv["head"]
    out.append(r"{\b\fs36 " + e(name) + r"}\par " + e(title) + r"\par ")
    mail = [x for x in contact.split(" · ") if "@" in x][0]
    out.append(e(contact.replace(mail, "")).rstrip() + " " + r"{\field{\*\fldinst{HYPERLINK \"mailto:" + mail +
               r"\"}}{\fldrslt{\ul " + e(mail) + r"}}}" + r"\par\par ")
    out.append(r"{\pict\pngblip\picw10\pich10 89504e470d0a1a0a0000000d49484452}")
    for part, head, body in sections(cv):
        out.append(r"{\pard\s1\b " + e(head) + r"\par}")
        if cv["id"].startswith("cv5") and head == "Herramientas":
            out.append(r"\trowd\cellx3000\cellx6000 ")
            for k, item in enumerate(body):
                out.append(r"\intbl " + e(item) + r"\cell ")
                if k % 2 == 1:
                    out.append(r"\row\trowd\cellx3000\cellx6000 ")
            out.append(r"\pard ")
            continue
        for ln in body:
            out.append(e(ln) + r"\par ")
        out.append(r"\par ")
    out.append("}")
    return "".join(out).encode("ascii")


# ------------------------------------------------------------------------------------------------ DOC (MS-DOC in MS-CFB)

def cfb_bytes(streams, mini_ok=True):
    """A minimal compound file (v3, 512-byte sectors). streams: [(name, bytes)]. Streams under 4096 bytes go to the
    mini stream when mini_ok (as Word does), else they are padded to 4096."""
    SS, MSS, END, FREE, FATSECT = 512, 64, 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD
    big, small = [], []
    for name, data in streams:
        if len(data) < 4096 and mini_ok:
            small.append((name, data))
        else:
            if len(data) < 4096:
                data = data + b"\0" * (4096 - len(data))
            big.append((name, data))
    # mini stream
    ministream, minifat, mini_start = b"", [], {}
    for name, data in small:
        n = (len(data) + MSS - 1) // MSS
        mini_start[name] = len(minifat)
        minifat += [len(minifat) + k + 1 for k in range(n - 1)] + [END]
        ministream += data + b"\0" * (n * MSS - len(data))
    entries = [("Root Entry", 5)] + [(n, 2) for n, _ in small] + [(n, 2) for n, _ in big]
    ndir = (len(entries) * 128 + SS - 1) // SS
    nminifat = (len(minifat) * 4 + SS - 1) // SS if minifat else 0
    nministream = (len(ministream) + SS - 1) // SS
    nbig = [(len(d) + SS - 1) // SS for _, d in big]
    total_data = ndir + nminifat + nministream + sum(nbig)
    nfat = 1
    while nfat * (SS // 4) < total_data + nfat:
        nfat += 1
    fat = [FATSECT] * nfat
    sec = nfat

    def chain(n):
        nonlocal sec
        start = sec
        for k in range(n):
            fat.append(sec + 1 if k < n - 1 else END)
            sec += 1
        return start if n else END
    dir_start = chain(ndir)
    minifat_start = chain(nminifat)
    ministream_start = chain(nministream)
    big_start = [chain(n) for n in nbig]
    fat += [FREE] * (nfat * (SS // 4) - len(fat))
    # directory
    d = bytearray()

    def entry(name, typ, start, size, child=0xFFFFFFFF, right=0xFFFFFFFF):
        nm = name.encode("utf-16-le") + b"\0\0"
        e = bytearray(128)
        e[0:len(nm)] = nm
        struct.pack_into("<HBB", e, 64, len(nm), typ, 1)
        struct.pack_into("<III", e, 68, 0xFFFFFFFF, right, child)
        struct.pack_into("<II", e, 116, start, size)
        return bytes(e)
    names = [n for n, _ in small] + [n for n, _ in big]
    d += entry("Root Entry", 5, ministream_start if ministream else END, len(ministream), child=1 if names else 0xFFFFFFFF)
    for k, (n, data) in enumerate(small + big):
        start = mini_start[n] if k < len(small) else big_start[k - len(small)]
        d += entry(n, 2, start, len(data), right=k + 2 if k + 1 < len(names) else 0xFFFFFFFF)
    d += b"\0" * (ndir * SS - len(d))
    hdr = bytearray(SS)
    hdr[0:8] = bytes.fromhex("D0CF11E0A1B11AE1")
    struct.pack_into("<HHHHH", hdr, 24, 0x3E, 3, 0xFFFE, 9, 6)
    struct.pack_into("<I", hdr, 44, nfat)
    struct.pack_into("<I", hdr, 48, dir_start)
    struct.pack_into("<I", hdr, 56, 4096)
    struct.pack_into("<II", hdr, 60, minifat_start if nminifat else END, nminifat)
    struct.pack_into("<II", hdr, 68, END, 0)
    for k in range(109):
        struct.pack_into("<I", hdr, 76 + 4 * k, k if k < nfat else FREE)
    body = struct.pack("<%dI" % len(fat), *fat)
    body += bytes(d)
    mf = struct.pack("<%dI" % len(minifat), *minifat) if minifat else b""
    body += mf + b"\xff" * (nminifat * SS - len(mf))
    body += ministream + b"\0" * (nministream * SS - len(ministream))
    for (n, data), k in zip(big, nbig):
        body += data + b"\0" * (k * SS - len(data))
    return bytes(hdr) + body


def doc_bytes(cv, utf16_all=False, mini_ok=True):
    """Word 97 binary: FIB + text in WordDocument, the piece table in 1Table. Two pieces: the first half
    compressed (cp1252) when it fits, the rest UTF-16; a HYPERLINK field around the e-mail."""
    paras = []
    for ln in lines(cv):
        if "@" in ln:
            mail = [x for x in ln.split(" · ") if "@" in x][0]
            ln = ln.replace(mail, '\x13 HYPERLINK "mailto:' + mail + '" \x14' + mail + "\x15")
        paras.append(ln)
    txt = "\r".join(paras).rstrip("\r") + "\r"
    cut = len(txt) // 2
    first, second = txt[:cut], txt[cut:]
    try:
        first_b = None if utf16_all else first.encode("cp1252")
    except UnicodeEncodeError:
        first_b = None
    fib = bytearray(0x800)
    struct.pack_into("<HH", fib, 0, 0xA5EC, 0x00C1)
    struct.pack_into("<H", fib, 10, 0x0200 | 0x0004)   # fWhichTblStm = 1Table, fComplex
    p = 32
    struct.pack_into("<H", fib, p, 14); p += 2 + 28
    struct.pack_into("<H", fib, p, 22); p += 2
    lw = p
    p += 88
    struct.pack_into("<H", fib, p, 0x5D); p += 2
    rg = p
    wd = bytearray(fib)
    pieces = []
    if first_b is not None:
        off = len(wd)
        wd += first_b
        pieces.append((len(first), (off * 2) | 0x40000000))
    else:
        off = len(wd)
        wd += first.encode("utf-16-le")
        pieces.append((len(first), off))
    off = len(wd)
    wd += second.encode("utf-16-le")
    pieces.append((len(second), off))
    struct.pack_into("<i", wd, lw + 4 * 3, len(txt))   # ccpText
    cps = [0]
    for n, _ in pieces:
        cps.append(cps[-1] + n)
    plc = b"".join(struct.pack("<I", c) for c in cps) + b"".join(struct.pack("<HIH", 0, fc, 0) for _, fc in pieces)
    clx = b"\x01" + struct.pack("<H", 2) + b"\x00\x00" + b"\x02" + struct.pack("<I", len(plc)) + plc
    table = bytearray(64) + clx
    struct.pack_into("<II", wd, rg + 33 * 8, 64, len(clx))
    return cfb_bytes([("WordDocument", bytes(wd)), ("1Table", bytes(table)),
                      ("\x05SummaryInformation", b"\xfe\xff" + b"\0" * 46)], mini_ok=mini_ok)


# ------------------------------------------------------------------------------------------------ HTML, MD, TXT

def html_bytes(cv, charset):
    ent = {"á": "&aacute;", "é": "&eacute;", "í": "&iacute;", "ó": "&oacute;", "ú": "&uacute;", "ñ": "&ntilde;",
           "ã": "&#227;", "ç": "&#xE7;", "ê": "&ecirc;", "·": "&middot;"}

    def h(t):
        t = escape(t)
        if charset == "utf-8-entities":
            for k, v in ent.items():
                t = t.replace(k, v)
        return t
    parts = ['<!DOCTYPE html>\n<html lang="es"><head>',
             f'<meta charset="{"windows-1252" if charset == "cp1252" else "utf-8"}">',
             "<title>CV de prueba con título largo</title><style>body{font:14px sans-serif} .x{color:red}</style>",
             "<script>var noEsTexto = 'Python Kubernetes';</script></head><body>",
             f"<h1>{h(cv['head'][0])}</h1><p><strong>{h(cv['head'][1])}</strong><br>{h(cv['head'][2])}</p>",
             "<!-- comentario: React Angular -->"]

    def block(items):
        out = []
        for part, head, body in items:
            out.append(f"<h2>{h(head)}</h2>")
            bullets = [x for x in body if x.startswith("- ")]
            if cv["id"].startswith("cv5") and head == "Herramientas":
                out.append("<table><tr>" + "".join(f"<td>{h(x)}</td>" for x in body[:2]) + "</tr><tr>" +
                           "".join(f"<td>{h(x)}</td>" for x in body[2:]) + "</tr></table>")
                continue
            for ln in body:
                if ln.startswith("- ") and bullets:
                    out.append(f"<ul><li>{h(ln[2:])}</li></ul>")
                else:
                    out.append(f"<p>{h(ln)}</p>")
        return out
    items = sections(cv)
    if cv["id"] in TWO_COL:
        parts.append('<div class="cols"><div class="side">' + "".join(block([x for x in items if x[0] == "left"])) +
                     '</div><div class="main">' + "".join(block([x for x in items if x[0] == "right"])) + "</div></div>")
    else:
        parts += block(items)
    parts.append("</body></html>")
    s = "\n".join(parts)
    return s.encode("cp1252" if charset == "cp1252" else "utf-8")


def md_bytes(cv):
    out = [f"# {cv['head'][0]}", "", f"**{cv['head'][1]}**  ", cv["head"][2].replace(
        [x for x in cv["head"][2].split(" · ") if "@" in x][0],
        "[{0}](mailto:{0})".format([x for x in cv["head"][2].split(" · ") if "@" in x][0])), ""]
    for part, head, body in sections(cv):
        out += [f"## {head}", ""]
        for ln in body:
            out.append("* " + ln[2:] if ln.startswith("- ") else ln)
        out.append("")
    return "\n".join(out).encode("utf-8")


# ------------------------------------------------------------------------------------------------ scans and images

def raster(pdf, dpi):
    import fitz
    doc = fitz.open(stream=pdf, filetype="pdf")
    pix = doc[0].get_pixmap(dpi=dpi)
    from PIL import Image
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def img_bytes(im, fmt, **kw):
    buf = io.BytesIO()
    im.save(buf, fmt, **kw)
    return buf.getvalue()


def scanned_pdf(pdf):
    import fitz
    im = raster(pdf, 200).convert("L")
    jpg = img_bytes(im, "JPEG", quality=70)
    out = fitz.open()
    page = out.new_page(width=595.28, height=841.89)
    page.insert_image(page.rect, stream=jpg)
    return out.tobytes(deflate=True)


def phone_photo(pdf):
    from PIL import Image, ImageFilter
    im = raster(pdf, 220)
    rnd = random.Random(7)
    bg = Image.new("RGB", (int(im.width * 1.12), int(im.height * 1.08)), (120, 110, 100))
    bg.paste(im, (int(im.width * 0.06), int(im.height * 0.04)))
    bg = bg.rotate(1.8, resample=Image.BICUBIC, fillcolor=(120, 110, 100))
    px = bg.load()
    for _ in range(4000):   # sensor noise
        x, y = rnd.randrange(bg.width), rnd.randrange(bg.height)
        v = rnd.randrange(60, 200)
        px[x, y] = (v, v, v)
    shade = Image.linear_gradient("L").resize(bg.size).point(lambda v: 255 - v // 5)
    bg = Image.composite(bg, Image.new("RGB", bg.size, (90, 85, 80)), shade)
    return img_bytes(bg.filter(ImageFilter.GaussianBlur(0.6)), "JPEG", quality=78)


EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
CSS = """@page{size:A4;margin:14mm} body{font:10pt Arial,sans-serif;color:#222;margin:0}
h1{font-size:20pt;margin:0} .t{font-size:12pt;margin:2pt 0} .c{font-size:9pt;color:#555}
h2{font-size:11.5pt;margin:12pt 0 4pt;text-transform:uppercase;letter-spacing:.5pt;border-bottom:1px solid #999}
p{margin:2pt 0} .grid{display:grid;gap:0 22pt} .side{background:#eef1f5;padding:0 10pt}
.job{display:flex;justify-content:space-between;font-weight:bold} .chips{display:grid;grid-template-columns:1fr 1fr 1fr}
ul{margin:0;padding-left:14pt}"""


def edge_pdf(cv, template):
    """A CV printed by Chromium (Edge headless) from HTML/CSS, the way online CV builders make their PDFs."""
    import re as _re
    import subprocess
    import tempfile

    def block(items):
        out = []
        for _, head, body in items:
            out.append(f"<h2>{escape(head)}</h2>")
            chips = template == "dates" and len(body) == 1 and body[0].count(",") >= 4
            if chips:   # a skills list as a three-column grid inside the column
                out.append('<div class="chips">' + "".join(f"<span>{escape(x.strip())}</span>" for x in body[0].split(",")) + "</div>")
                continue
            for ln in body:
                m = _re.match(r"^(.*) \((\d{4} - [^)]*)\)$", ln)
                if template == "dates" and m:
                    out.append(f'<div class="job"><span>{escape(m.group(1))}</span><span>{escape(m.group(2))}</span></div>')
                elif ln.startswith("- "):
                    out.append(f"<ul><li>{escape(ln[2:])}</li></ul>")
                else:
                    out.append(f"<p>{escape(ln)}</p>")
        return "".join(out)
    head = (f"<h1>{escape(cv['head'][0])}</h1><p class='t'>{escape(cv['head'][1])}</p>"
            f"<p class='c'>{escape(cv['head'][2])}</p>")
    items = sections(cv)
    L = block([x for x in items if x[0] == "left"])
    R = block([x for x in items if x[0] == "right"])
    if template == "sidebar":
        side_left = cv["id"].startswith("cv2")
        cols = "34fr 66fr" if side_left else "66fr 34fr"
        L = f'<div class="side">{L}</div>' if side_left else f"<div>{L}</div>"
        R = f"<div>{R}</div>" if side_left else f'<div class="side">{R}</div>'
        body = f'{head}<div class="grid" style="grid-template-columns:{cols}">{L}{R}</div>'
    else:
        body = head + L + R
    html = f'<!DOCTYPE html><html lang="es"><head><meta charset="utf-8"><style>{CSS}</style></head><body>{body}</body></html>'
    d = tempfile.mkdtemp()
    src, out = os.path.join(d, "cv.html"), os.path.join(d, "cv.pdf")
    with open(src, "w", encoding="utf-8") as fh:
        fh.write(html)
    subprocess.run([EDGE, "--headless", "--disable-gpu", "--no-pdf-header-footer", f"--user-data-dir={d}\\prof",
                    f"--print-to-pdf={out}", "file:///" + src.replace("\\", "/")], check=True, timeout=120,
                   capture_output=True)
    with open(out, "rb") as fh:
        return fh.read()


def password_pdf(pdf):
    import pypdf
    r = pypdf.PdfReader(io.BytesIO(pdf))
    w = pypdf.PdfWriter()
    for p in r.pages:
        w.add_page(p)
    w.encrypt("clave-de-prueba", algorithm="AES-128")
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def pages_bytes(preview_pdf, preview_jpg):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Index/Document.iwa", b"\x00\x01iwa-binary-not-read")
        z.writestr("Metadata/Properties.plist", "<plist/>")
        if preview_pdf:
            z.writestr("QuickLook/Preview.pdf", preview_pdf)
        if preview_jpg:
            z.writestr("preview.jpg", preview_jpg)
    return buf.getvalue()


def main():
    os.makedirs(OUT, exist_ok=True)
    for f in os.listdir(OUT):
        os.remove(os.path.join(OUT, f))
    for k, cv in enumerate(CVS):
        cid = cv["id"]
        t = text(cv)
        put(f"{cid}.txt", t.encode("utf-8"))
        pdf = pdf_bytes(cv, False)
        put(f"{cid}.pdf", pdf)
        if cid in TWO_COL:
            put(f"{cid}.2col.pdf", pdf_bytes(cv, True))
            if os.path.exists(EDGE) and not cid.startswith("cv5"):
                put(f"{cid}.chrome2col.pdf", edge_pdf(cv, "sidebar"))
        elif os.path.exists(EDGE):
            put(f"{cid}.chrome.pdf", edge_pdf(cv, "dates"))
        put(f"{cid}.docx", docx_bytes(cv))
        put(f"{cid}.odt", odt_bytes(cv))
        put(f"{cid}.rtf", rtf_bytes(cv, "hex" if k % 2 == 0 else "u"))
        put(f"{cid}.doc", doc_bytes(cv, utf16_all=(k == 3), mini_ok=(k % 2 == 0)))
        put(f"{cid}.html", html_bytes(cv, "cp1252" if k == 5 else "utf-8-entities" if k % 2 == 0 else "utf-8"))
        put(f"{cid}.md", md_bytes(cv))
        put(f"{cid}.scan.pdf", scanned_pdf(pdf))
        im = raster(pdf, 150)
        put(f"{cid}.png", img_bytes(im.convert("L"), "PNG", optimize=True))
        if k % 2 == 0:
            put(f"{cid}.jpg", img_bytes(raster(pdf, 200), "JPEG", quality=80))
        else:
            put(f"{cid}.webp", img_bytes(raster(pdf, 200), "WEBP", quality=80))
        if k in (1, 5):
            put(f"{cid}.photo.jpg", phone_photo(pdf))
        if k in (0, 3):
            put(f"{cid}.utf16.txt", b"\xff\xfe" + t.encode("utf-16-le"))
        if k in (1, 5):
            put(f"{cid}.cp1252.txt", t.encode("cp1252"))
        if k == 2:
            put(f"{cid}.pages", pages_bytes(pdf, None))
        if k == 0:
            put(f"{cid}.nopreview.pages", pages_bytes(None, img_bytes(raster(pdf, 40), "JPEG")))
            put(f"{cid}.password.pdf", password_pdf(pdf))
    for f in sorted(os.listdir(OUT)):
        print(f"{os.path.getsize(os.path.join(OUT, f)):>9}  {f}")


if __name__ == "__main__":
    main()
