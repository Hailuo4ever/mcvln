"""One return cue for a round trip. Only the reference follower sees the reversed path."""

from __future__ import annotations

from copy import deepcopy

from .obstacles import mirror_obstacles


TASK = "return_to_start"
RETURN_CUE = "Turn around and retrace your steps to the starting point, then stop."


def _task_fields(route):
    points = route["path_world"]
    steps = len(points) - 1
    ids, edges = route["anchor_ids"], route["edge_distances"]
    if (route.get("task") or steps < 1 or steps != route.get("num_steps", steps)
            or len(ids) != len(edges) + 1 or sum(edges) != steps or min(edges, default=0) <= 0
            or route.get("start_anchor_id", ids[0]) != ids[0]
            or route.get("goal_anchor_id", ids[-1]) != ids[-1] or points[0] == points[-1]):
        raise ValueError("Return-to-start requires a nonempty one-way reference with matching anchors.")
    return dict(task=TASK, turnaround_index=steps, turnaround_anchor_id=ids[-1],
                start_anchor_id=ids[0], goal_anchor_id=ids[0], num_steps=2 * steps)


def _approach(arrival, last):
    """Name the waypoint without rendering any of the one-way STOP templates."""
    if last["group_id"] == "ARRIVE_AT":
        slots = dict(last["slots"])
        text = "Continue to " + slots["goal_ref"] + "."
        if "approach_ref" in slots:
            slots["maneuver"] = text
            text = "Go past " + slots["approach_ref"] + ", then continue to " + slots["goal_ref"] + "."
        return text, slots
    target = arrival["slots"].get("building_ref") or arrival["slots"].get("goal_ref")
    if arrival["metadata"]["goal_kind"] == "building_entrance" and target:
        target = f"the entrance to {target}"
    target = target or "the end of this stretch"
    road = last["slots"].get("road_ref")
    if road:
        return f"Follow {road} to {target}.", {"road_ref": road, "goal_ref": target}
    return f"Continue to {target}.", {"goal_ref": target}


def add_return_cue(route, record):
    """Complete a freshly rendered record, keeping the original outbound event boundaries."""
    fields = _task_fields(route)
    mid = fields["turnaround_index"]
    events = record["events"]
    arrival = events[-1]
    if arrival["type"] != "ARRIVE" or arrival["path_span"] != [mid, mid]:
        raise ValueError("Missing arrival at the turnaround point.")
    record.update(fields)
    arrival["type"] = "WAYPOINT"
    arrival["source_ids"].pop("goal_anchor_id", None)
    arrival["source_ids"]["turnaround_anchor_id"] = fields["turnaround_anchor_id"]
    event = dict(event_id=f"event_{len(events)+1:04d}", type="RETURN_TO_START",
                 route_index=mid, path_span=[mid, 2 * mid], world_pos=list(route["path_world"][-1]),
                 slots={}, source_ids={"goal_anchor_id": fields["start_anchor_id"]},
                 metadata={"phase": "return"})
    events.append(event)
    for variant in record["instructions"]:
        sentences = variant["sentences"]
        last = sentences[-1]
        if len(sentences) != len(route["edge_distances"]) or last["path_span"][1] != mid:
            raise ValueError("Expected one outbound sentence per anchor interval.")
        text, slots = _approach(arrival, last)
        start = last["char_span"][0]
        last.update(group_id="WAYPOINT", template_id="waypoint_follow" if "road_ref" in slots else "waypoint",
                    text=text, slots=slots, char_span=[start, start + len(text)])
        start += len(text) + 1
        sentences.append(dict(sentence_id=f"sentence_{len(sentences)+1:04d}", text=RETURN_CUE,
                              group_id="RETURN_TO_START", template_id="return_to_start_001",
                              event_ids=[event["event_id"]], event_span=[len(events)-1, len(events)],
                              path_span=[mid, 2 * mid], char_span=[start, start + len(RETURN_CUE)], slots={}))
        variant.update(task=TASK, turnaround_index=mid, turnaround_anchor_id=fields["turnaround_anchor_id"],
                       instruction_id=variant["instruction_id"] + "/return_to_start",
                       text=" ".join(s["text"] for s in sentences),
                       template_ids=[s["template_id"] for s in sentences])


def return_route(route, record):
    """Expand only the execution reference. Visit the turnaround exactly once."""
    fields = _task_fields(route)
    if any(record.get(k) != v for k, v in fields.items()):
        raise ValueError("The return instruction does not match the outbound route.")
    result = dict(route, **fields)
    for key in ("path_grid", "path_world", "anchor_ids", "anchors"):
        if key in route:
            seq = route[key]
            if key == "anchors" and isinstance(seq, dict):
                continue  # An ID lookup table already describes both visits.
            result[key] = list(seq) + deepcopy(list(seq[-2::-1]))
    for key in ("edge_distances", "road_segment_ids"):
        if key in route:
            result[key] = list(route[key]) + list(reversed(route[key]))
    if route.get("obstacles"):
        result["obstacles"] = mirror_obstacles(route["obstacles"], fields["turnaround_index"])
    return result
