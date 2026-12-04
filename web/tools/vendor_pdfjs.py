"""Vendor pdf.js (pdfjs-dist, Apache-2.0) into static/pdfjs/ with content-hashed names.

    npm pack pdfjs-dist@4.10.38          (in an empty scratch folder)
    python tools/vendor_pdfjs.py path/to/pdfjs-dist-4.10.38.tgz

Checks the tarball against the npm registry integrity (sha512) pinned below, then copies the LEGACY build (works on
older Safari / iOS) of the library and its worker, the licence and a VERSION file. The page imports the library
only when a PDF is dropped; the worker runs under "worker-src 'self'" and getDocument gets isEvalSupported: false,
so the strict CSP (no 'unsafe-eval') holds. Nothing in the tarball is executed here.
"""
import base64
import glob
import hashlib
import os
import sys
import tarfile

VERSION = "4.10.38"
INTEGRITY = "sha512-/Y3fcFrXEAsMjJXeL9J8+ZG9U01LbuWaYypvDW2ycW1jL269L3js3DVBjDJ0Up9Np1uqDXsDrRihHANhZOlwdQ=="
FILES = {"package/legacy/build/pdf.min.mjs": ("pdf.min", "mjs"),
         "package/legacy/build/pdf.worker.min.mjs": ("pdf.worker.min", "mjs")}
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "pdfjs")


def main(tgz):
    data = open(tgz, "rb").read()
    got = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
    if got != INTEGRITY:
        raise SystemExit(f"integrity mismatch: {got}")
    os.makedirs(OUT, exist_ok=True)
    for old in glob.glob(os.path.join(OUT, "*")):
        os.remove(old)
    with tarfile.open(tgz, "r:gz") as tf:
        for member, (stem, ext) in FILES.items():
            blob = tf.extractfile(member).read()
            name = f"{stem}.{hashlib.sha256(blob).hexdigest()[:10]}.{ext}"
            with open(os.path.join(OUT, name), "wb") as fh:
                fh.write(blob)
            print(name, len(blob))
        lic = tf.extractfile("package/LICENSE").read()
    with open(os.path.join(OUT, "LICENSE.txt"), "wb") as fh:
        fh.write(b"pdf.js (pdfjs-dist " + VERSION.encode() + b"), Mozilla Foundation and contributors.\n"
                 b"https://github.com/mozilla/pdf.js\n\n" + lic)
    with open(os.path.join(OUT, "VERSION.txt"), "w", encoding="utf-8") as fh:
        fh.write(f"pdfjs-dist {VERSION} (legacy build)\n{INTEGRITY}\n")


if __name__ == "__main__":
    main(sys.argv[1])
