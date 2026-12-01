"""Fail-closed input assumptions for the amended experiment, not a repair step.

No polygon is repaired, coordinate rounded, missing weight defaulted, or block
removed.  The official checker may tolerate wider inputs; this experiment binds
the assumptions its integer raster and calendar proof actually use.
"""

from __future__ import annotations

import math
from collections.abc import Mapping

from shapely.geometry import Polygon

from .calendar import calendar_horizon
from .model import SearchProblem


def validate_definition_input(data: Mapping) -> dict:
    def integer(value, label, minimum=None):
        if type(value) is not int or (minimum is not None and value < minimum):
            suffix = "" if minimum is None else f" >= {minimum}"
            raise ValueError(f"{label} must be an integer{suffix}")
        return value

    def number(value, label, *, nonnegative=False):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{label} must be a finite number")
        if not math.isfinite(value) or (nonnegative and value < 0):
            raise ValueError(f"{label} must be finite" + (" and nonnegative" if nonnegative else ""))
        return value

    bays = data.get("bays")
    blocks = data.get("blocks")
    weights = data.get("weights")
    if not isinstance(bays, (list, tuple)) or not bays:
        raise ValueError("nonempty bays are required")
    if not isinstance(blocks, (list, tuple)) or not blocks:
        raise ValueError("nonempty blocks are required")
    if not isinstance(weights, Mapping) or not {"w1", "w2", "w3"}.issubset(weights):
        raise ValueError("all three explicit objective weights are required")
    for key in ("w1", "w2", "w3"):
        number(weights[key], key, nonnegative=True)
    for j, bay in enumerate(bays):
        integer(bay["width"], f"bay {j} width", 1)
        integer(bay["height"], f"bay {j} height", 1)

    orientation_count = polygon_count = permuted_label_blocks = negative_preferences = 0
    duplicate_label_blocks = negative_workloads = negative_due_dates = 0
    for i, block in enumerate(blocks):
        integer(block["release_time"], f"block {i} release", 0)
        integer(block["due_date"], f"block {i} due")
        negative_due_dates += int(block["due_date"] < 0)
        integer(block["processing_time"], f"block {i} processing", 1)
        number(block["workload"], f"block {i} workload")
        negative_workloads += int(block["workload"] < 0)
        preferences = block.get("bay_preferences")
        if not isinstance(preferences, (list, tuple)) or len(preferences) != len(bays):
            raise ValueError(f"block {i} preference count differs from bay count")
        for value in preferences:
            # The statement requires integer scores summing to 100, not
            # nonnegative scores. Several supplied inputs contain -1.
            if type(value) is not int:
                raise ValueError(f"block {i} preference must be an integer")
            negative_preferences += int(value < 0)
        if sum(preferences) != 100:
            raise ValueError(f"block {i} preferences must sum to 100")
        shapes = block.get("shape")
        if not isinstance(shapes, (list, tuple)) or not shapes:
            raise ValueError(f"block {i} needs at least one orientation")
        labels, layer_counts = [], set()
        individually_fits = False
        for o, shape in enumerate(shapes):
            labels.append(integer(shape["orientation"], f"block {i} orientation label"))
            layers = shape.get("layers")
            if not isinstance(layers, (list, tuple)) or not layers:
                raise ValueError(f"block {i} orientation {o} has no layers")
            layer_counts.add(len(layers))
            all_points = []
            for h, ring in enumerate(layers):
                if not isinstance(ring, (list, tuple)) or len(ring) < 3:
                    raise ValueError(f"block {i} orientation {o} layer {h} is empty/degenerate")
                for point in ring:
                    if not isinstance(point, (list, tuple)) or len(point) != 2:
                        raise ValueError("polygon vertex must contain x and y")
                    for coord in point:
                        number(coord, "polygon coordinate")
                polygon = Polygon(ring)
                if not polygon.is_valid or polygon.is_empty or polygon.area <= 0:
                    raise ValueError(f"block {i} orientation {o} layer {h} needs polygon repair")
                all_points.extend(ring)
                polygon_count += 1
            if list(layers[0][0]) != [0, 0]:
                raise ValueError(f"block {i} orientation {o} reference point is not [0,0]")
            xmin = min(point[0] for point in all_points)
            xmax = max(point[0] for point in all_points)
            ymin = min(point[1] for point in all_points)
            ymax = max(point[1] for point in all_points)
            for bay in bays:
                if (math.ceil(-xmin) <= math.floor(bay["width"] - xmax)
                        and math.ceil(-ymin) <= math.floor(bay["height"] - ymax)):
                    individually_fits = True
            orientation_count += 1
        if len(layer_counts) != 1:
            raise ValueError(f"block {i} physical layer count changes by orientation")
        duplicate_label_blocks += int(len(set(labels)) != len(labels))
        if labels != list(range(len(labels))):
            permuted_label_blocks += 1
        if not individually_fits:
            raise ValueError(f"initializer eligibility: block {i} has no integer C0 placement in any bay")

    problem = SearchProblem.from_mapping("input-audit", "unused", data)
    return {
        "status": "PASS", "num_blocks": len(blocks), "num_bays": len(bays),
        "orientations": orientation_count, "valid_layer_polygons": polygon_count,
        "blocks_with_nonpositional_orientation_labels": permuted_label_blocks,
        "blocks_with_duplicate_orientation_labels": duplicate_label_blocks,
        "negative_preference_values_preserved": negative_preferences,
        "negative_due_dates_preserved": negative_due_dates,
        "negative_workloads_preserved": negative_workloads,
        "orientation_selection": "shape list index, not metadata label",
        "calendar_horizon": calendar_horizon(problem),
        "processing_positive_integer": True, "release_nonnegative_integer": True,
        "explicit_finite_nonnegative_weights": True,
        "initializer_eligibility": {"all_blocks_individually_integer_C0_placeable": True},
        "input_contract": {
            "calendar_proof": ["nonnegative integer release", "positive integer processing", "nonnegative w1"],
            "geometry": ["positive integer bay dimensions", "valid unrepaired positive-area polygons",
                         "same physical layer count across orientations", "base reference vertex [0,0]"],
            "objective": ["explicit finite nonnegative weights", "finite workload",
                          "integer due date without a sign constraint", "integer preferences summing to 100"],
            "orientation": "list index selects geometry; metadata labels need not be positional or unique",
        },
        "polygon_repair_performed": False,
    }
