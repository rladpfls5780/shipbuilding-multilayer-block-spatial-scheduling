"""
Conservative representation transforms -- the "model ladder" baselines.

Each transform rewrites the geometry of every block orientation while keeping
the schema identical, so the SAME solver can be run on every representation.
The ladder (least to most expressive):

  fullstack   container-style tier model: every layer of a block is replaced
              by the convex hull of the union of all its layers (the block
              occupies its full footprint at every level it has).
  k1          flat 2D model (shipyard spatial-scheduling practice): a single
              layer equal to the hull of the union of all layers.
  k2          2-level model: base layer kept, all upper layers merged into
              one hull layer (the strongest internal baseline).
  kcap:N      K-capped model: layers 0..N-2 kept, layers N-1.. merged into
              layer N-1 (k2 == kcap:2; used for the K-sensitivity ablation).
  none        identity: the full K-level representation (proposed model).

Conservativeness lemma (why solutions transfer to the original instance):
  every transform maps original layer j into transformed layer j' = min(j, c)
  with a polygon that is a superset of the original layer, and j >= k implies
  min(j,c) >= min(k,c).  Hence any interference (same-height or crane-sweep,
  the j >= k rule) present in the ORIGINAL geometry is also present in the
  TRANSFORMED geometry.  Contrapositive: a solution feasible under the
  transformed representation is feasible under the original one.  Solutions
  are therefore always refereed against the ORIGINAL instance.

Multi-polygon / holed unions are replaced by their convex hull -- again a
superset, so conservativeness is preserved.  Coordinates are rounded to the
schema's 4 decimals; winding is clockwise as in the competition format.
"""

import json

from shapely.geometry import Polygon, MultiPolygon
from shapely.ops import unary_union


def _signed_area(poly):
    s = 0.0
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        s += x1 * y2 - x2 * y1
    return s / 2.0


def _to_ring(geom, dp=4):
    """Simple clockwise ring for an arbitrary union result (hull if needed)."""
    if isinstance(geom, MultiPolygon) or (hasattr(geom, "interiors") and
                                          list(geom.interiors)):
        geom = geom.convex_hull
    if not isinstance(geom, Polygon):
        geom = geom.convex_hull
    ring = [[round(x, dp), round(y, dp)] for x, y in geom.exterior.coords[:-1]]
    if _signed_area(ring) > 0:
        ring.reverse()
    return ring


def _hull_union(layers, dp=4):
    return _to_ring(unary_union([Polygon(l) for l in layers]), dp)


def _transform_layers(layers, spec):
    if spec == "none" or len(layers) == 1 and spec != "fullstack":
        if spec == "none":
            return layers
    if spec == "fullstack":
        u = _hull_union(layers)
        return [list(u) for _ in layers]
    if spec == "k1":
        return [_hull_union(layers)]
    if spec == "k2":
        cap = 2
    elif spec.startswith("kcap:"):
        cap = int(spec.split(":")[1])
        if cap < 1:
            raise ValueError("kcap must be >= 1")
    else:
        raise ValueError(f"unknown transform {spec!r}")
    if len(layers) <= cap:
        return layers
    kept = [list(l) for l in layers[:cap - 1]]
    merged = _hull_union(layers[cap - 1:])
    return kept + [merged]


def apply_transform(prob: dict, spec: str) -> dict:
    """Return a transformed copy of the instance (schema-identical).

    Orientation count and order are preserved, so orient_idx in a solution
    maps one-to-one back to the original instance.
    """
    if spec == "none":
        return prob
    out = {"name": prob["name"] + f"__{spec.replace(':', '')}",
           "bays": prob["bays"], "weights": prob["weights"], "blocks": []}
    for b in prob["blocks"]:
        nb = {k: v for k, v in b.items() if k != "shape"}
        nb["shape"] = [{"orientation": s["orientation"],
                        "layers": _transform_layers(s["layers"], spec)}
                       for s in b["shape"]]
        out["blocks"].append(nb)
    return out


if __name__ == "__main__":
    import sys
    prob = json.load(open(sys.argv[1]))
    spec = sys.argv[2] if len(sys.argv) > 2 else "k2"
    t = apply_transform(prob, spec)
    n_lay = lambda p: sorted({len(s["layers"]) for b in p["blocks"]
                              for s in b["shape"]})
    print("layers before:", n_lay(prob), "after:", n_lay(t))
