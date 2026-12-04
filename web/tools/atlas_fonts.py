"""Copy chosen Fontsource woff2 files (latin + latin-ext) into static/atlas with content-hash names.
usage: python -E -P fonts.py FONTRAW_DIR OUT_DIR"""
import hashlib
import os
import shutil
import sys

raw, out = sys.argv[1], sys.argv[2]
PICK = {
    "caslon-display": ("_fontsource_libre-caslon-display", "libre-caslon-display-{s}-400-normal.woff2"),
    "caslon-text-italic": ("_fontsource_libre-caslon-text", "libre-caslon-text-{s}-400-italic.woff2"),
    "instrument-sans": ("_fontsource-variable_instrument-sans", "instrument-sans-{s}-wght-normal.woff2"),
    "plex-mono": ("_fontsource_ibm-plex-mono", "ibm-plex-mono-{s}-400-normal.woff2"),
}
for f in os.listdir(out):
    if f.endswith(".woff2"):
        os.remove(os.path.join(out, f))
for key, (pkg, pat) in PICK.items():
    for sub in ("latin", "latin-ext"):
        src = os.path.join(raw, pkg, "package", "files", pat.format(s=sub))
        data = open(src, "rb").read()
        assert data[:4] == b"wOF2", src
        name = f"{key}-{sub}.{hashlib.sha256(data).hexdigest()[:10]}.woff2"
        shutil.copyfile(src, os.path.join(out, name))
        print(f"{name:48s} {len(data)}")
