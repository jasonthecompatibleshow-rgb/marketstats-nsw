#!/usr/bin/env python3
"""Build planning overlay vector tiles + per-postcode planning snapshot.

Input : data-raw/planning/<layer>/*.geojson   (etl/planning_download.py)
Output: web/data/planning-zoning.pmtiles, planning-hazard.pmtiles (flood + bushfire),
        planning-heritage.pmtiles, web/data/planning.json (postcode area shares + layer meta)
Each PMTiles file is kept under Cloudflare Pages' 25 MiB per-file limit.
"""
import json, glob, re, subprocess, sys, time, shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW, TMP, WEB_DATA = ROOT / "data-raw" / "planning", ROOT / "data-out" / "planning", ROOT / "web" / "data"
WEB = TMP / "tiles-built"   # built here, then copied into web/data (etl/build.py wipes web/data on every `make data`)
WEB.mkdir(parents=True, exist_ok=True)
CF_LIMIT = 25 * 1024 * 1024

# Official NSW Planning Portal LZN fill colours (land_zoning_rgb_hex_codes.xlsx, CC BY 4.0)
ZCOL = {"2(a)":"FFA6A3","2(c)":"FFBEE8","7(a)":"FFD37F","7(l)":"FFAA00","A":"FC776E","AGB":"FAE8C5","B":"63F0F5","B1":"C9FFF9",
 "B2":"62F0F5","B3":"00C2ED","B4":"959DC2","B5":"7DA0AB","B6":"95BFCC","B7":"BAD6DE","C":"BAD6DE","C1":"E69900","C2":"F0AE3C",
 "C3":"F7C568","C4":"FFDA96","D":"959DC2","DM":"FFFFFF","DR":"FFFF70","E":"00C2ED","E1":"99CCFF","E2":"B4C6E7","E3":"8EA9DB",
 "E4":"9999FF","E5":"9966FF","ECO":"ECFFBE","EM":"95BFCC","ENP":"FFD640","ENT":"76C0D6","ENZ":"73B273","EP":"FCF9B6","F":"FFFFA1",
 "G":"FFFF70","H":"55FF00","I":"D3FFBF","IN1":"DDB8F5","IN2":"F3DBFF","IN3":"C595E8","MAP":"E6FFFF","MU":"959DC2","MU1":"959DC2",
 "P":"B3CCFC","PAE":"F4EC49","PEP":"74B374","PRC":"549980","PRR":"70A600","R":"B3FCB3","R1":"FFCFFF","R2":"FFA6A3","R3":"FF776E",
 "R4":"FF483B","R5":"FFD9D9","RAC":"E6CB97","RAZ":"E6CB97","RE1":"55FF00","RE2":"D3FFBE","REC":"AEF2B3","REZ":"DEB8F5","RO":"55FF00",
 "RP":"D3FFBE","RU1":"EDD8AD","RU2":"E6CA97","RU3":"DEC083","RU4":"D6BC6F","RU5":"D6A19C","RU6":"C79E4C","RUR":"EFE4BE","RW":"D3B8F5",
 "SET":"FFD2DC","SP1":"FFFFA1","SP2":"FFFF70","SP3":"FFFF00","SP4":"FFFF00","SP5":"E6E600","SPU":"FFFF00","T":"FCD2EF","U":"CAFCED",
 "UD":"FF7F63","UL":"FFFFFF","UR":"FF776E","W":"FCC4B8","W1":"D9FFF2","W2":"99FFDD","W3":"33FFBB","W4":"00E6A9","WFU":"1182C2"}
GROUPS = {  # broad class used for legend + snapshot
 "R": "Residential", "E": "Employment / business", "MU": "Mixed use", "IN": "Industrial", "SP": "Special purpose / infrastructure",
 "RE": "Recreation", "RU": "Rural", "C": "Conservation", "W": "Waterways", "X": "Deferred / unzoned / other"}
GCOL = {"R":"FF776E","E":"99CCFF","MU":"959DC2","IN":"B98CF0","SP":"FFFF70","RE":"55FF00","RU":"E6CA97","C":"F0AE3C","W":"99FFDD","X":"E5E7EB"}

def zgroup(code, cls):
    c, l = code.upper(), (cls or "").lower()
    if "environmental conservation" in l or "environment protection" in l or "environmental protection" in l or c in ("ECO", "ENP") or re.fullmatch(r"C[1-4]", c) or c == "E" and l == "environment": return "C"
    if c in ("E4", "E5") or c.startswith("IN"): return "IN"
    if c in ("MU", "MU1", "B4", "D") or "mixed use" in l: return "MU"
    if re.fullmatch(r"R[1-5]", c) or c in ("R", "RESI", "2(A)", "2(C)", "A", "UR", "UD", "RESB") or (l.startswith("residential") and c != "RESB"): return "R"
    if re.fullmatch(r"E[1-3]", c) or re.fullmatch(r"B[1-7]", c) or c in ("B", "C", "E", "EM", "EP", "ENT", "PAE", "REZ", "WFU"): return "E"
    if c.startswith("SP") or c in ("SUS", "G", "F", "RLWY", "DR", "RW", "T"): return "SP"
    if c.startswith("RE") or c in ("REC", "H", "I", "PRC", "PRR", "RO", "RP", "OSP", "P", "PEP", "ENZ"): return "RE"
    if c.startswith("RU") or c in ("RUR", "RAZ", "RAC", "AGB", "SET"): return "RU"
    if re.fullmatch(r"W[1-4]?", c) or c == "MAP": return "W"
    if c.startswith("7("): return "C"
    return "X"

def zcolor(code, cls, g):
    if code == "E2" and "conservation" in (cls or "").lower(): return "#F0AE3C"
    return "#" + ZCOL.get(code, GCOL[g])

def short_epi(s):
    return re.sub(r"\s+", " ", (s or "").replace("Local Environmental Plan", "LEP").replace("State Environmental Planning Policy", "SEPP")).strip()

def bf_cat(p):
    d = (p.get("d_Category") or "").strip(); c = p.get("Category")
    if "buffer" in d.lower() or c == 0: return 0, "Vegetation Buffer"
    if c in (1, 2, 3): return c, f"Vegetation Category {c}"
    return 9, d or "Bush fire prone"

def heritage_kind(cls):
    l = (cls or "").lower()
    return "area" if "conservation area" in l or "landscape" in l else "item"

def _round(c):
    return [round(c[0], 6), round(c[1], 6)] if isinstance(c[0], (int, float)) else [_round(x) for x in c]

def pages(layer):
    for f in sorted(glob.glob(str(RAW / layer / "*.geojson"))):
        for ft in json.load(open(f))["features"]:
            if ft.get("geometry"): yield ft

SIMPLIFY = {"bushfire": 0.00001}   # ~1 m: early pages come back from the server ungeneralised (~30 KB per polygon)

def write_ndjson(layer, fn):
    out = TMP / f"{layer}.ndjson"; n = 0; tol = SIMPLIFY.get(layer)
    if tol: from shapely.geometry import shape, mapping
    with open(out, "w") as w:
        for ft in pages(layer):
            p = fn(ft["properties"])
            if p is None: continue
            g = ft["geometry"]
            if tol:
                sg = shape(g).simplify(tol, preserve_topology=True)
                if sg.is_empty: continue
                g = json.loads(json.dumps(mapping(sg)))
                g["coordinates"] = _round(g["coordinates"])
            w.write(json.dumps({"type": "Feature", "properties": p, "geometry": g}, separators=(",", ":")) + "\n"); n += 1
    print(f"{layer}: {n} features -> {out.name}", flush=True)
    return out

def zprops(p):
    code = (p.get("SYM_CODE") or "").strip(); cls = (p.get("LAY_CLASS") or "").strip(); g = zgroup(code, cls)
    return {"z": code, "n": cls, "g": g, "c": zcolor(code, cls, g), "epi": short_epi(p.get("EPI_NAME"))}
def fprops(p): return {"epi": short_epi(p.get("EPI_NAME")), "n": (p.get("LAY_CLASS") or "Flood planning area").strip()}
def bprops(p):
    c, d = bf_cat(p); return {"cat": c, "n": d}
def hprops(p):
    return {"k": heritage_kind(p.get("LAY_CLASS")), "n": (p.get("H_NAME") or "").strip()[:80], "cls": (p.get("LAY_CLASS") or "").strip(),
            "sig": (p.get("SIG") or "").strip(), "epi": short_epi(p.get("EPI_NAME"))}

def tip(out, layer, path, minz, maxz, extra=()):
    cmd = ["tippecanoe", "-o", str(out), "--force", "-Z", str(minz), "-z", str(maxz), "--no-tile-size-limit",
           "--detect-shared-borders", "--coalesce-densest-as-needed", "--extend-zooms-if-still-dropping", "--hilbert",
           "-q", "-l", layer, *extra, str(path)]
    subprocess.run(cmd, check=True)
    return out.stat().st_size

def index_ndjson(path):
    """(offset, length, cx, cy) per feature: bbox centre, used to partition features into regional files."""
    idx = []
    with open(path, "rb") as f:
        off = 0
        for line in f:
            g = json.loads(line)["geometry"]; xs = []; ys = []
            def walk(c):
                if isinstance(c[0], (int, float)): xs.append(c[0]); ys.append(c[1])
                else:
                    for k in c: walk(k)
            walk(g["coordinates"])
            idx.append((off, len(line), (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)); off += len(line)
    return idx

def build_split(name, layer, path, minz, maxz, extra=()):
    """Build <name>.pmtiles; if it is over the Cloudflare Pages per-file limit, partition the features (whole
    features, by centre point, along the longer axis at the byte-weighted median) and build each half, recursively.
    Features are never clipped, so there are no seams; neighbouring parts' bounds overlap slightly."""
    parts = []
    def rec(sub, tag):
        part_path = TMP / f"{name}{tag}.ndjson"
        with open(path, "rb") as src, open(part_path, "wb") as dst:
            for off, ln, _, _ in sub: src.seek(off); dst.write(src.read(ln))
        out = WEB / f"{name}{tag}.pmtiles"; sz = tip(out, layer, part_path, minz, maxz, extra)
        if sz > CF_LIMIT * 0.92 and len(sub) > 50:
            out.unlink(); xs = [r[2] for r in sub]; ys = [r[3] for r in sub]
            ax = 2 if max(xs) - min(xs) >= (max(ys) - min(ys)) * 1.2 else 3
            sub = sorted(sub, key=lambda r: r[ax]); tot = sum(r[1] for r in sub); acc = 0
            for i, r in enumerate(sub):
                acc += r[1]
                if acc >= tot / 2: break
            print(f"  {out.name} {sz/1e6:.1f} MB > limit: splitting {len(sub)} features", flush=True)
            part_path.unlink(); rec(sub[:i + 1], tag + "a"); rec(sub[i + 1:], tag + "b")
        else:
            parts.append({"file": out.name, "bytes": sz, "n": len(sub)})
            print(f"  {out.name}: {sz/1e6:.1f} MB, {len(sub)} features (z{minz}-{maxz})", flush=True)
            part_path.unlink()
    for f in WEB.glob(f"{name}*.pmtiles"): f.unlink()
    idx = index_ndjson(path)
    if idx: rec(idx, "")
    else: print(f"  {name}: no features, skipped", flush=True)
    return {"layer": layer, "minzoom": minz, "maxzoom": maxz, "parts": parts}

def snapshot(paths):
    """Area share of each postcode in each zone group, flood planning area and bush fire prone land (indicative)."""
    import geopandas as gpd, pandas as pd
    from shapely import make_valid
    poa = gpd.read_file(ROOT / "data-out" / "postcodes_geom.geojson")[["poa", "geometry"]].to_crs(3308)
    poa["geometry"] = make_valid(poa.geometry.values); poa["A"] = poa.area
    res = {p: {} for p in poa.poa}
    def shares(path, key, by=None):
        t = time.time()
        g = gpd.read_file(path, columns=[by] if by else []).to_crs(3308)
        g["geometry"] = make_valid(g.geometry.values)
        g = g[g.geom_type.isin(["Polygon", "MultiPolygon", "GeometryCollection"])]
        ov = gpd.overlay(poa[["poa", "A", "geometry"]], g, how="intersection", keep_geom_type=True)
        ov = ov.dissolve(by=["poa", by] if by else "poa", aggfunc={"A": "first"}).reset_index()   # union: no double counting
        ov["s"] = ov.area / ov["A"]
        for _, r in ov.iterrows():
            v = round(float(r.s) * 100, 1)
            if v < 0.1: continue
            if by: res[r.poa].setdefault(key, {})[r[by]] = v
            else: res[r.poa][key] = v
        print(f"snapshot {key}: {time.time()-t:.0f}s", flush=True)
    shares(paths["zoning"], "z", "g"); shares(paths["flood"], "f"); shares(paths["bushfire"], "b")
    return {k: v for k, v in res.items() if v}

def tiles_only(layer):
    """Rebuild one layer's tiles from its existing ndjson and update planning.json (no download, no snapshot)."""
    pj = WEB / "planning.json"; P = json.loads(pj.read_text())
    paths = {layer: TMP / f"{layer}.ndjson"}
    spec = {"zoning": (10, 13, ["--simplification=4", "--drop-smallest-as-needed"]), "flood": (9, 13, ["--simplification=4"]),
            "bushfire": (9, 12, ["--simplification=8", "--drop-smallest-as-needed"]), "heritage": (12, 14, ["--simplification=4"])}[layer]
    P["tiles"][layer] = build_split(f"planning-{layer}", layer, paths[layer], *spec)
    pj.write_text(json.dumps(P, separators=(",", ":")))

def main():
    t0 = time.time(); paths = {}
    if "--tiles-from-ndjson" in sys.argv: paths = {l: TMP / f"{l}.ndjson" for l in ("zoning", "flood", "bushfire", "heritage")}
    else:
        paths["zoning"] = write_ndjson("zoning", zprops)
        paths["flood"] = write_ndjson("flood", fprops)
        paths["bushfire"] = write_ndjson("bushfire", bprops)
        paths["heritage"] = write_ndjson("heritage", hprops)
    tiles = {}
    # max zooms keep the files small; the map over-zooms beyond them (z13 tiles keep ~1 m precision, plenty for
    # an indicative overlay). Any file over Cloudflare Pages' 25 MiB limit is split into regional parts.
    tiles["zoning"] = build_split("planning-zoning", "zoning", paths["zoning"], 10, 13, ["--simplification=4", "--drop-smallest-as-needed"])
    tiles["flood"] = build_split("planning-flood", "flood", paths["flood"], 9, 13, ["--simplification=4"])
    # bush fire is the heaviest layer (227k dense polygons): z12 max (~2.4 m precision, over-zoomed beyond) halves its size
    tiles["bushfire"] = build_split("planning-bushfire", "bushfire", paths["bushfire"], 9, 12, ["--simplification=8", "--drop-smallest-as-needed"])
    tiles["heritage"] = build_split("planning-heritage", "heritage", paths["heritage"], 12, 14, ["--simplification=4"])
    meta = {}
    for l in ("zoning", "flood", "bushfire", "heritage"):
        f = RAW / l / "_layer.json"
        if not f.exists(): print(f"WARNING {l}: download incomplete (no _layer.json)"); meta[l] = {"downloaded": time.strftime("%Y-%m-%d"), "count": 0, "service": ""}; continue
        m = json.load(open(f)); meta[l] = {"downloaded": m["downloaded"], "count": m["count"], "service": m["service"]}
    snap = {} if "--no-snapshot" in sys.argv else snapshot(paths)
    out = {"meta": meta, "tiles": tiles, "groups": GROUPS, "gcol": {k: "#" + v for k, v in GCOL.items()}, "poa": snap}
    (WEB / "planning.json").write_text(json.dumps(out, separators=(",", ":")))
    print(f"planning.json: {len(snap)} postcodes; total {time.time()-t0:.0f}s")

def copy_out():
    pj = WEB / "planning.json"
    if not pj.exists():
        print("planning layers not built (run `make planning`); skipping copy"); return
    WEB_DATA.mkdir(parents=True, exist_ok=True)
    for f in WEB_DATA.glob("planning-*.pmtiles"): f.unlink()
    files = [p["file"] for t in json.loads(pj.read_text())["tiles"].values() for p in t["parts"]]
    for f in files + ["planning.json"]: shutil.copy2(WEB / f, WEB_DATA / f)
    print(f"copied {len(files)} planning tile files + planning.json into web/data")

if __name__ == "__main__":
    only = [a.split("=", 1)[1] for a in sys.argv if a.startswith("--tiles-only=")]
    if only: tiles_only(only[0])
    elif "--copy-only" not in sys.argv: main()
    copy_out()
