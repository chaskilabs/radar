"""Build static/app.<hash>.js from tools/app.src.js: drop comment lines, trailing comments and indentation
(newlines are kept, so no semicolon is ever lost). Old app.*.js files are removed. Run from radar/web."""
import glob
import hashlib
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "..", "static")


def build():
    src = open(os.path.join(HERE, "app.src.js"), encoding="utf-8").read()
    out = []
    for line in src.splitlines():
        t = line.strip()
        if not t or t.startswith("//"):
            continue
        t = re.sub(r"\s+//\s[^\"'`]*$", "", t)  # a trailing comment with no quotes in it
        out.append(t)
    data = ("\n".join(out) + "\n").encode("utf-8")
    for old in glob.glob(os.path.join(STATIC, "app.*.js")):
        os.remove(old)
    name = f"app.{hashlib.sha256(data).hexdigest()[:10]}.js"
    with open(os.path.join(STATIC, name), "wb") as fh:
        fh.write(data)
    return name, len(data)


if __name__ == "__main__":
    print(*build())
