"""Physical movement targets and checks for single-block road obstacles.

The integer route is a semantic centerline used for sentences and node indices.
Voxel (x, z) occupies [x,x+1] by [z,z+1]. Keep its half-cell offset local to
the obstacle instead of changing the route's start, finish or anchor positions.
"""

from math import dist


def relative(obstacle, position):
    x, _, z = position
    cx, _, cz = obstacle["center"]
    dx, dz = obstacle["direction"]
    x, z = x - cx - .5, z - cz - .5
    return x * dx + z * dz, z * dx - x * dz  # forward, right


def motion_targets(path, obstacles):
    """Keep point count and longitudinal positions. Leave enough space to realign."""
    targets = list(path)
    jump_at = {}
    for ob in obstacles:
        center = ob["path_index"]
        dx, dz = ob["direction"]
        lateral = 0
        if ob["kind"] == "bypass":
            lateral = {"right": 1, "left": -1}[ob["reference_side"]]
        elif ob["kind"] == "jump":
            for j in range(center-3, center+4):
                jump_at[j] = ob
        else:
            raise ValueError("Unknown obstacle kind")
        # Right in Minecraft XZ is (-dz, dx). The same physical lane is used
        # in reverse when both the direction and the relative side reverse.
        for delta in range(-5, 6):
            j = center + delta
            x, y, z = path[j]
            weight = min(1., (6-abs(delta))/4)
            targets[j] = (x + (abs(dz)*.5 - dz*lateral)*weight, y,
                          z + (abs(dx)*.5 + dx*lateral)*weight)
    return tuple(targets), jump_at


def _passage(obstacle, positions, jumps, start, stop):
    """Find an actual forward crossing of the obstacle, never just a turn or proximity."""
    # Player half-width .30 plus block half-width .50. On a three-block
    # road the player's center must fit within 1.20 of the centerline.
    edge = .8
    contact = None
    side = None
    _, y, _ = obstacle["center"]
    for i in range(start+1, stop):
        prev, pos = positions[i-1], positions[i]
        a, b = relative(obstacle, prev)
        c, d = relative(obstacle, pos)
        if dist(prev, pos) > .6:
            contact = None
            continue
        if a <= -edge and c > -edge:
            contact = i
            side = "left" if d < 0 else "right"
        if contact is None:
            continue
        if c <= -edge:
            contact = None
            continue
        if max(abs(b), abs(d)) > 1.201:
            contact = None
            continue
        if obstacle["kind"] == "bypass":
            if min(abs(b), abs(d)) < .799 or b*d <= 0 or abs(pos[1]-y) > .75:
                contact = None
                continue
        elif c < edge and pos[1] < y + .999:
            contact = None
            continue
        if c >= edge:
            if obstacle["kind"] == "jump":
                # Action[t] produced pose[t+1]. An automatic step or a
                # walk on the grass beside the barrier cannot earn a jump.
                if not any(jumps[max(start, contact-12):contact]):
                    contact = None
                    continue
                landing = next((j for j in range(i, stop)
                                if abs(positions[j][1]-y) <= .15), None)
                if landing is None:
                    return None
                return dict(entry=contact, exit=landing, actual_side=None)
            return dict(entry=contact, exit=i, actual_side=side)
    return None


def check_crossings(route, positions, jumps, *, hinted, turnaround=None, expert=False):
    """Report passage, side and return consistency in reference order.

    The expert must execute its saved reference. An unprompted model may
    choose either lane but must retrace its own outbound side on return.
    """
    turn = route.get("turnaround_index")
    outbound = {}
    cursor = 0
    results = []
    for ob in route.get("obstacles", []):
        back = turn is not None and ob["path_index"] > turn
        if back:
            cursor = max(cursor, turnaround if turnaround is not None else len(positions))
        end = len(positions) if back or turnaround is None else turnaround+1
        oid = ob["obstacle_id"]
        hit = _passage(ob, positions, jumps, cursor, end)
        expected = None
        if ob["kind"] == "bypass":
            if expert:
                expected = ob["reference_side"]
            elif back:
                expected = {"left": "right", "right": "left"}.get(outbound.get(oid))
            elif hinted and ob["side"] != "either":
                expected = ob["side"]
        actual = hit["actual_side"] if hit else None
        if hit:
            cursor = hit["exit"]
            if not back:
                outbound[oid] = actual
        results.append(dict(obstacle_id=oid, path_index=ob["path_index"], kind=ob["kind"],
                            phase="return" if back else "outbound", required_side=expected,
                            actual_side=actual, crossed=hit is not None,
                            passed=bool(hit and (expected is None or actual == expected))))
    return results
