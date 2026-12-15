"""Rules shared by decision-level planning and validation of recorded routes."""

from itertools import accumulate


def can_merge(route, events, start, end):
    """Can [start, end] combine two or three complete, straight outbound edges?"""
    path = route.get("path_world", ())
    turn = route.get("turnaround_index", len(path) - 1)
    if not 0 <= start < end < turn < len(path):
        return False
    boundaries = list(accumulate(route.get("edge_distances", ()), initial=0))
    if start not in boundaries or end not in boundaries:
        return False
    if not 2 <= boundaries.index(end) - boundaries.index(start) <= 3:
        return False
    if any(start <= o["path_index"] <= end for o in route.get("obstacles", ())):
        return False
    # Events at start belong to the preceding sentence. A turn at end, on
    # the other hand, must have its own unmerged approach.
    for event in events:
        if not start < event["route_index"] <= end:
            continue
        if event["type"] == "JUNCTION":
            slots = event["slots"]
            if slots["direction"] != "straight" or slots.get("junction_kind") == "bend":
                return False
        elif event["type"] not in ("FOLLOW", "PASS_BUILDING"):
            return False
    # Check the outgoing heading at end too. A sparse or incomplete event
    # table must never turn a hidden corner into a straight instruction.
    dx = path[start+1][0] - path[start][0]
    dz = path[start+1][2] - path[start][2]
    return (dx, dz) in ((1, 0), (-1, 0), (0, 1), (0, -1)) and all(
        path[i+1][0] - path[i][0] == dx and path[i+1][2] - path[i][2] == dz
        for i in range(start+1, end+1)
    )
