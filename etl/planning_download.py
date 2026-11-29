#!/usr/bin/env python3
"""Download NSW planning overlay layers (CC BY 4.0) from the NSW Planning Portal ArcGIS REST
services as GeoJSON pages -> data-raw/planning/<layer>/NNNN.geojson.  Skips pages already present
unless --force.  Used by `make planning`.

Layers (all NSW Department of Planning, Housing and Infrastructure / NSW RFS, CC BY 4.0):
  zoning   Planning_Portal_Principal_Planning/MapServer/19  (EPI Land Zoning)
  heritage Planning_Portal_Principal_Planning/MapServer/16  (EPI Heritage)
  flood    Planning_Portal_Hazard/MapServer/230             (EPI Flood Planning)
  bushfire Planning_Portal_Hazard/MapServer/229             (NSW RFS Bush Fire Prone Land)
"""
import json, os, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = "https://mapprod3.environment.nsw.gov.au/arcgis/rest/services/ePlanning/"
LAYERS = {
    "zoning":   ("Planning_Portal_Principal_Planning/MapServer/19", "EPI_NAME,LGA_NAME,LAY_CLASS,SYM_CODE,LABEL,CURRENCY_DATE", 1000),
    "heritage": ("Planning_Portal_Principal_Planning/MapServer/16", "EPI_NAME,LGA_NAME,LAY_CLASS,H_NAME,SIG,H_ID", 1000),
    "flood":    ("Planning_Portal_Hazard/MapServer/230", "EPI_NAME,LGA_NAME,LAY_CLASS", 10),
    # bush fire polygons are very dense (~30 KB each); ask the server for a ~1 m generalisation and smaller pages,
    # otherwise big pages time out with HTTP 500. 1 m is far below what the web tiles keep anyway.
    "bushfire": ("Planning_Portal_Hazard/MapServer/229", "Category,d_Category,Guideline,LastUpdate", 2000, 0.00001),
}
ROOT = Path(__file__).resolve().parent.parent / "data-raw" / "planning"
UA = {"User-Agent": "MarketStats-ETL/1.0 (open-data download)"}

def get(url, tries=6):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=300) as r:
                return r.read()
        except Exception as e:
            if i == tries - 1: raise
            time.sleep(3 * (i + 1))

def q(svc, **p):
    return BASE + svc + "/query?" + urllib.parse.urlencode({"f": "json", **p})

def fetch_layer(name, force=False):
    svc, fields, page, *rest = LAYERS[name]; simp0 = rest[0] if rest else None
    out = ROOT / name; out.mkdir(parents=True, exist_ok=True)
    ids = json.loads(get(q(svc, where="1=1", returnIdsOnly="true")))["objectIds"]
    ids.sort()
    chunks = [ids[i:i + page] for i in range(0, len(ids), page)]
    print(f"{name}: {len(ids)} features, {len(chunks)} pages", flush=True)
    def fetch(ch, simplify=None, depth=0):
        """POST one page; on persistent server errors split the page in half (big polygons can 500)."""
        p = {"f": "geojson", "objectIds": ",".join(map(str, ch)), "outFields": fields,
             "outSR": 4326, "geometryPrecision": 6, "returnGeometry": "true"}
        if simplify: p["maxAllowableOffset"] = simplify
        body = urllib.parse.urlencode(p).encode()
        for k in range(3):
            try:
                req = urllib.request.Request(BASE + svc + "/query", data=body, headers=UA)
                with urllib.request.urlopen(req, timeout=600) as r: d = json.loads(r.read())
                if "features" not in d: raise RuntimeError(str(d)[:200])
                return d["features"]
            except Exception as e:
                err = e; time.sleep(4 * (k + 1))
        if len(ch) > 1:
            h = len(ch) // 2
            return fetch(ch[:h], simplify, depth + 1) + fetch(ch[h:], simplify, depth + 1)
        if not simplify:   # a single huge polygon: ask the server for a ~1 m generalised version
            print(f"{name}: object {ch[0]} failed ({err}); retrying generalised", flush=True)
            return fetch(ch, 0.00001, depth + 1)
        raise err
    def one(i_ch):
        i, ch = i_ch
        f = out / f"{i:05d}.geojson"
        if f.exists() and not force: return 0
        feats = fetch(ch, simp0) if len(ch) <= 250 or not simp0 else sum((fetch(ch[j:j + 250], simp0) for j in range(0, len(ch), 250)), [])
        tmp = f.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"type": "FeatureCollection", "features": feats}, separators=(",", ":"))); tmp.rename(f)
        return len(feats)
    with ThreadPoolExecutor(4) as ex:
        n = sum(ex.map(one, enumerate(chunks)))
    meta = json.loads(get(BASE + svc + "?f=json"))
    (out / "_layer.json").write_text(json.dumps({"service": BASE + svc, "name": meta.get("name"),
        "downloaded": time.strftime("%Y-%m-%d"), "count": len(ids)}, indent=1))
    print(f"{name}: wrote {n} new features", flush=True)

if __name__ == "__main__":
    force = "--force" in sys.argv
    names = [a for a in sys.argv[1:] if not a.startswith("--")] or list(LAYERS)
    for n in names: fetch_layer(n, force)
