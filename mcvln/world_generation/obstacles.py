"""Deterministic oak obstacles on straight, three-block main roads."""

import math
import random

MODES = ("none", "bypass", "jump", "mixed")
MATERIAL = "minecraft:oak_planks"
DEFAULT_SPACING = 20
DEFAULT_NODE_GAP = 11
CLEARANCE = 7


def validate_settings(mode, density, spacing, node_gap):
    if mode not in MODES:
        raise ValueError(f"invalid obstacle_mode: {mode!r}")
    if type(density) not in (float, int) or not 0 < density <= 1:
        raise ValueError("obstacle_density must be in (0, 1]; use mode none to disable obstacles")
    if type(spacing) is not int or spacing < 2 * CLEARANCE + 1:
        raise ValueError("obstacle_min_spacing must be an integer >= 15")
    if type(node_gap) is not int or node_gap < CLEARANCE + 2:
        raise ValueError("obstacle_min_anchor_distance must be an integer >= 9")


def _shape(center, axis, kind):
    x, y, z = center
    if kind == "bypass":
        return [[x, y, z], [x, y + 1, z]]
    if kind == "jump":
        return [[x, y, z + i] if axis == "x" else [x + i, y, z] for i in (-1, 0, 1)]
    raise ValueError(f"invalid obstacle kind: {kind!r}")


def _sites(roads, spacing, node_gap):
    nodes = [node["world_pos"] for node in roads["nodes"]]
    mains = [s for s in roads["segments"] if s["kind"] == "main" and s["width"] == 3]
    # Keep the outer ring available as an unobstructed alternative on larger grids.
    extent = max((max(abs(x), abs(z)) for s in mains for x, _, z in s["centerline"]), default=0)
    inner, outer = [], []
    for segment in mains:
        a, b = segment["centerline"]
        center = [(p + q) // 2 for p, q in zip(a, b)]
        # Leave one extra block for each endpoint's three-wide junction.
        if (math.dist(a, b) < 2 * (node_gap + 1)
                or any(math.dist(center, p) < node_gap for p in nodes)):
            continue
        x, _, z = center
        options = outer if max(abs(x), abs(z)) >= extent else inner
        options.append((segment, center))
    sites = []
    for group in (inner, outer):
        for segment, center in group:
            if all(math.dist(center, other) >= spacing for _, other in sites):
                sites.append((segment, center))
        if len(sites) >= 2:
            break
    return sites


def plan_obstacles(spec, roads):
    """Use a separate RNG so placement never changes building or road geometry."""
    mode = spec.obstacle_mode
    if mode == "none":
        return
    sites = _sites(roads, spec.obstacle_min_spacing, spec.obstacle_min_anchor_distance)
    minimum = 2 if mode == "mixed" else 1
    if len(sites) < minimum:
        raise ValueError(f"{mode} needs {minimum} suitable main road(s), found {len(sites)}; "
                         "try a larger world or reduce obstacle spacing")
    count = max(minimum, math.ceil(len(sites) * spec.obstacle_density))
    rng = random.Random(f"obstacles:{spec.seed}")
    selected = sorted(rng.sample(range(len(sites)), count))
    obstacles = []
    for i, index in enumerate(selected):
        segment, center = sites[index]
        axis = segment["axis"]
        kind = ("bypass", "jump")[i % 2] if mode == "mixed" else mode
        obstacles.append(dict(obstacle_id=f"obs_{i + 1:03d}", road_segment_id=segment["segment_id"],
                              axis=axis, center=center, kind=kind, material=MATERIAL,
                              blocks=_shape(center, axis, kind)))
    roads.update(obstacle_mode=mode, obstacles=obstacles,
                 obstacle_density=spec.obstacle_density,
                 obstacle_min_spacing=spec.obstacle_min_spacing,
                 obstacle_min_anchor_distance=spec.obstacle_min_anchor_distance)


def verify_obstacles(roads):
    """Return the validated obstacle records. Legacy road networks have none."""
    mode = roads.get("obstacle_mode", "none")
    records = roads.get("obstacles", [])
    spacing = roads.get("obstacle_min_spacing", DEFAULT_SPACING)
    gap = roads.get("obstacle_min_anchor_distance", DEFAULT_NODE_GAP)
    validate_settings(mode, roads.get("obstacle_density", 1), spacing, gap)
    if not isinstance(records, list) or bool(records) != (mode != "none"):
        raise ValueError("obstacle list and mode disagree")
    if not records:
        return []
    segments = {s["segment_id"]: s for s in roads["segments"]}
    ids, used, kinds, centers = set(), set(), set(), []
    for ob in records:
        if not isinstance(ob, dict):
            raise ValueError("invalid obstacle record")
        oid, sid = ob.get("obstacle_id"), ob.get("road_segment_id")
        if not isinstance(oid, str) or not oid or oid in ids or not isinstance(sid, str) or sid in used:
            raise ValueError("invalid or duplicate obstacle/road ID")
        segment = segments.get(sid)
        if (not segment or segment["kind"] != "main" or segment["width"] != 3
                or ob.get("axis") not in ("x", "z") or ob["axis"] != segment["axis"]):
            raise ValueError(f"{oid}: invalid obstacle road")
        a, b = segment["centerline"]
        across = 2 if ob["axis"] == "x" else 0
        if a[across] != b[across] or a[1] != b[1] or a[1] != roads["surface_y"] + 1:
            raise ValueError(f"{oid}: invalid obstacle road alignment or elevation")
        center = ob.get("center")
        if (center != [(p + q) // 2 for p, q in zip(a, b)] or not all(type(v) is int for v in center)
                or min(math.dist(center, a), math.dist(center, b)) < gap
                or any(math.dist(center, n["world_pos"]) < gap for n in roads["nodes"])
                or any(math.dist(center, p) < spacing for p in centers)):
            raise ValueError(f"{oid}: invalid obstacle center or clearance")
        kind = ob.get("kind")
        if (ob.get("material") != MATERIAL or ob.get("blocks") != _shape(center, ob["axis"], kind)
                or any(type(v) is not int for pt in ob["blocks"] for v in pt)):
            raise ValueError(f"{oid}: invalid obstacle material or shape")
        ids.add(oid)
        used.add(sid)
        kinds.add(kind)
        centers.append(center)
    if kinds != ({"bypass", "jump"} if mode == "mixed" else {mode}):
        raise ValueError("obstacle types do not match the selected mode")
    return records
