"""Road and landmark geometry in Minecraft XZ. These facts do not imply visibility."""
from collections import defaultdict
from math import isfinite


def _axis(delta):
    """Unit direction for a nonzero, axis-aligned vector, otherwise unknown."""
    dx, dz = delta
    if not (isfinite(dx) and isfinite(dz)):
        return None
    if dx and not dz:
        return (1 if dx > 0 else -1, 0)
    if dz and not dx:
        return (0, 1 if dz > 0 else -1)
    return None


def _delta(a, b):
    return b[0] - a[0], b[1] - a[1]


def _cross(heading, offset):
    return heading[0] * offset[1] - heading[1] * offset[0]


def road_exits(positions, segments):
    """Return physical exits, coalescing nodes and duplicate edges at the same point.

    A partial set would turn a junction into a false bend. Discard the entire
    local estimate if an incident road has no reliable endpoint or tangent.
    """
    by_point = defaultdict(set)
    incomplete = set()
    for a, b, line in segments:
        start, end = positions.get(a), positions.get(b)
        if start is None or end is None:
            incomplete.update((start, end))
            continue
        if start == end and all(p == start for p in line):
            continue  # Zero-length links between aliases do not add a direction.
        if not line:
            line = [start, end]
        elif line[0] == end and line[-1] == start:
            line = line[::-1]
        if line[0] != start or line[-1] != end:
            incomplete.update((start, end))
            continue
        for origin, points in ((start, line), (end, reversed(line))):
            direction = next((_axis(_delta(origin, p)) for p in points if p != origin), None)
            if direction:
                by_point[origin].add(direction)
            else:
                incomplete.add(origin)
    return {node: frozenset(by_point[pos]) for node, pos in positions.items()
            if pos in by_point and pos not in incomplete}


def junction_slots(exits, incoming, outgoing=None):
    """Describe the road shape as approached. A missing outgoing leg means arrival."""
    heading = _axis(incoming)
    if not heading or (-heading[0], -heading[1]) not in exits:
        return {}
    target = _axis(outgoing) if outgoing is not None else None
    if outgoing is not None and (target not in exits or target == (-heading[0], -heading[1])):
        return {}
    if len(exits) == 4:
        return {"junction_kind": "crossroads"}
    if len(exits) == 3:
        result = {"junction_kind": "t_junction"}
        if heading in exits and target in (None, heading):
            branch = next(d for d in exits if _cross(heading, d))
            result["side_road"] = "right" if _cross(heading, branch) > 0 else "left"
        return result
    if len(exits) == 2:
        return {"junction_kind": "straight" if heading in exits else "bend"}
    return {}


def landmark_side(before, point, after, center, footprint):
    """Use a local straight heading and require the entire footprint on one side.

    The pass detector uses a wider window that may span a corner. Its average
    direction must not become a left/right label on either adjacent street.
    """
    incoming, outgoing = _delta(before, point), _delta(point, after)
    heading = _axis(incoming)
    if heading is None or heading != _axis(outgoing):
        return None
    # A genuine pass projects onto this local stretch. A nearby landmark
    # whose center is beyond a turn cannot be assigned to the incoming street.
    axis = 0 if heading[0] else 1
    if not min(before[axis], after[axis]) <= center[axis] <= max(before[axis], after[axis]):
        return None
    if footprint is None:
        corners = [center]
    else:
        x0, z0, x1, z1 = footprint
        corners = [(x0, z0), (x1, z1)]  # Both lateral extrema for cardinal travel.
    sides = [_cross(heading, _delta(point, corner)) for corner in corners]
    if min(sides) > 1e-8:
        return "right"
    if max(sides) < -1e-8:
        return "left"
    return None
