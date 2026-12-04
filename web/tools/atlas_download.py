"""Download the approved public-domain paintings into an empty raw dir. Usage: python -I download.py RAW_DIR"""
import os
import sys
import time
import urllib.request

UA = "radar-atlas-image-fetch/1.0 (one-off download of open-access images)"
SRC = {
    "home-kensett-lake-george": "https://images.metmuseum.org/CRDImages/ad/original/DT84.jpg",
    "pe-church-heart-andes": "https://images.metmuseum.org/CRDImages/ad/original/DT78.jpg",
    "latam-church-cotopaxi": "https://www.artic.edu/iiif/2/33fc29fc-097b-576b-c9e6-c3352d9d3f15/full/full/0/default.jpg",
    "world-church-twilight": "https://openaccess-cdn.clevelandart.org/1965.233/1965.233_print.jpg",
    "carib-homer-nassau": "https://images.metmuseum.org/CRDImages/ad/original/DP-21450-001.jpg",
    "es-greco-toledo": "https://images.metmuseum.org/CRDImages/ep/original/DP349564.jpg",
    "eu-gifford-tivoli": "https://images.metmuseum.org/CRDImages/ad/original/DT1549.jpg",
    "na-cole-oxbow": "https://images.metmuseum.org/CRDImages/ad/original/DP-12550-001.jpg",
    "na2-heade-marshes": "https://openaccess-cdn.clevelandart.org/1915.697/1915.697_print.jpg",
    "asia-hokusai-shower": "https://www.artic.edu/iiif/2/bbb6d024-f931-2e2f-eb95-750991834b1c/full/full/0/default.jpg",
    "asia2-quding-summer": "https://images.metmuseum.org/CRDImages/as/original/DP226465.jpg",
    "me-lear-cedars": "https://www.artic.edu/iiif/2/fcf63579-f9cd-746e-ee6d-9808cef7c6c1/full/full/0/default.jpg",
    "sea-courbet-calm": "https://images.metmuseum.org/CRDImages/ep/original/DT1973.jpg",
}


def get(url):
    h = {"User-Agent": UA}
    if "artic.edu" in url:
        h["AIC-User-Agent"] = UA
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def main(raw):
    os.makedirs(raw, exist_ok=True)
    for name, url in SRC.items():
        out = os.path.join(raw, name + ".jpg")
        if os.path.exists(out) and os.path.getsize(out) > 10000:
            print("skip", name)
            continue
        data = None
        for u in (url, url.replace("/full/full/", "/full/3000,/"), url.replace("/full/full/", "/full/1686,/")) if "/iiif/" in url else (url,):
            try:
                data = get(u)
                print("ok", name, u, len(data))
                break
            except Exception as ex:  # noqa: BLE001
                print("fail", name, u, type(ex).__name__, ex)
                time.sleep(1.2)
        if data:
            with open(out, "wb") as fh:
                fh.write(data)
        time.sleep(1.2)


if __name__ == "__main__":
    main(sys.argv[1])

