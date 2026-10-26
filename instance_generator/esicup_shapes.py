"""
ESICUP 2D-irregular (nesting) shape importer.

Parses the standard ESICUP nesting XML format (nesting.xsd) and exports a
reusable polygon pool (esicup_shapes.json) that generator.py can consume via
GenConfig(shape_source="esicup", ...). This lets the spatio-temporal K-level
benchmark reuse the canonical nesting shapes (albano, shirts, trousers, swim,
dagli, marques, ...) so the shape dimension of our instances is directly
comparable with the irregular-packing literature.

Source of the datasets:
    ESICUP - EURO Special Interest Group on Cutting and Packing,
    "A collection of Cutting and Packing datasets",
    https://github.com/ESICUP/datasets   (2d_irregular/ subtree)
Each dataset folder carries a readme.txt with the original paper reference
(e.g. albano: Albano & Sappupo 1980, IEEE Trans. SMC-10); the attribution is
copied into the exported JSON so it travels with the pool.

Usage:
    python esicup_shapes.py <esicup_repo>/2d_irregular [out.json] [src1 src2 ...]
    # default sources: albano shirts trousers swim dagli marques
"""

import json
import os
import sys
import xml.etree.ElementTree as ET

# Two namespace variants occur in the repo (esicup nesting.xsd / globalnest);
# the actual namespace is detected from each file's root element.
NS = {"n": "http://www.fe.up.pt/~esicup/nesting.xsd"}
DEFAULT_SOURCES = ["albano", "shirts", "trousers", "swim", "dagli", "marques"]
REPO_URL = "https://github.com/ESICUP/datasets"


def _signed_area(poly):
    s = 0.0
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        s += x1 * y2 - x2 * y1
    return s / 2.0


def parse_nesting_xml(path):
    """Return list of dicts {piece_id, quantity, vertices} for the lot pieces.

    Vertices are read as the (x0, y0) of each <segment> in order. Pieces whose
    geometry uses more than one polygon component (rare) are skipped.
    """
    root = ET.parse(path).getroot()
    ns = root.tag.split("}")[0].strip("{") if "}" in root.tag else ""
    q = (lambda tag: "{%s}%s" % (ns, tag)) if ns else (lambda tag: tag)
    nsmap = {"n": ns} if ns else {}

    polys = {}
    for pg in root.iter(q("polygon")):
        pts = [(float(seg.get("x0")), float(seg.get("y0")))
               for seg in pg.iter(q("segment"))]
        polys[pg.get("id")] = pts

    out = []
    lot = root.find(".//n:lot", nsmap) if ns else root.find(".//lot")
    if lot is None:
        return out
    for piece in lot.findall(q("piece")):
        comps = piece.findall(q("component"))
        if len(comps) != 1:
            continue
        pid = comps[0].get("idPolygon")
        if pid not in polys or len(polys[pid]) < 3:
            continue
        out.append(dict(piece_id=piece.get("id"),
                        quantity=int(piece.get("quantity", "1")),
                        vertices=polys[pid]))
    return out


def build_pool(irregular_dir, sources=DEFAULT_SOURCES):
    pool = {"_source": REPO_URL, "_note":
            "Polygons parsed from the ESICUP nesting XML files; quantities are "
            "the original lot quantities and are used as sampling weights.",
            "sources": {}}
    for src in sources:
        folder = os.path.join(irregular_dir, src)
        xmls = sorted(f for f in os.listdir(folder) if f.endswith(".xml"))
        if not xmls:
            raise FileNotFoundError(f"no XML in {folder}")
        attribution = ""
        readme = os.path.join(folder, "readme.txt")
        if os.path.exists(readme):
            attribution = open(readme, errors="replace").read().strip()
        pieces = []
        for x in xmls:
            for p in parse_nesting_xml(os.path.join(folder, x)):
                if abs(_signed_area(p["vertices"])) > 1e-9:
                    p["file"] = x
                    pieces.append(p)
        pool["sources"][src] = dict(attribution=attribution, pieces=pieces)
        print(f"  {src}: {len(pieces)} pieces "
              f"(nvert {min(len(p['vertices']) for p in pieces)}-"
              f"{max(len(p['vertices']) for p in pieces)})")
    return pool


def main():
    irregular_dir = sys.argv[1] if len(sys.argv) > 1 else "esicup_repo/2d_irregular"
    out = sys.argv[2] if len(sys.argv) > 2 else "esicup_shapes.json"
    sources = sys.argv[3:] or DEFAULT_SOURCES
    pool = build_pool(irregular_dir, sources)
    json.dump(pool, open(out, "w"))
    print("saved", out)


if __name__ == "__main__":
    main()
