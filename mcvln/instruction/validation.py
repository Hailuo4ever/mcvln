"""Check navigation labels independently of the renderer, before publishing a batch."""

from itertools import accumulate
from math import isfinite
import re

from .events import _anchor_lookup
from .obstacles import check_obstacle_hints, route_hint
from .return_to_start import RETURN_CUE, TASK


def check_route(route, anchors, scene):
    """Validate the route fields used to position cues, including optional legacy fields."""
    path = route["path_world"]
    if len(path) < 2 or any(len(p) != 3 or not all(isfinite(x) for x in p) for p in path):
        raise ValueError("path_world must contain at least two finite XYZ positions")
    if route.get("num_steps", len(path) - 1) != len(path) - 1:
        raise ValueError("num_steps does not match path_world")
    if "path_grid" in route:
        grid = route["path_grid"]
        if len(grid) != len(path):
            raise ValueError("path_grid and path_world have different lengths")
        x0, z0 = path[0][0] - grid[0][0], path[0][2] - grid[0][1]
        for i, ((x, z), point) in enumerate(zip(grid, path)):
            if (point[0], point[2]) != (x + x0, z + z0):
                raise ValueError(f"path_world[{i}] disagrees with path_grid")
    ids = route.get("anchor_ids")
    if not ids:
        return
    if (route.get("start_anchor_id", ids[0]) != ids[0]
            or route.get("goal_anchor_id", ids[-1]) != ids[-1]):
        raise ValueError("start/goal anchor does not match anchor_ids")
    if "edge_distances" in route:
        # extract_events also checks interval count, positive lengths and total.
        lookup = _anchor_lookup(route, anchors)
        for key, step in zip(ids, accumulate(route["edge_distances"], initial=0)):
            anchor = lookup.get(str(key), {})
            pos = anchor.get("world_pos")
            if pos is not None and (not 0 <= step < len(path) or list(pos) != list(path[step])):
                raise ValueError(f"anchor {key} is not at path_world[{step}]")
            # Native route anchors carry a typed reference to the manifest.
            # Older inputs can omit this reference or carry only a route_index.
            source = str(anchor.get("source_id"))
            if anchor.get("source_kind") == "road_node":
                node = scene.nodes.get(source)
                if node is None or (node.get("world_pos") is not None and
                                    list(node["world_pos"]) != list(path[step])):
                    raise ValueError(f"anchor {key} disagrees with map node {source}")
            elif anchor.get("source_kind") == "building":
                entries = scene.building_entrances.get(source, [])
                if not any(e.get("approach_world_pos") is not None and
                           list(e["approach_world_pos"]) == list(path[step]) for e in entries):
                    raise ValueError(f"anchor {key} has no matching entrance on building {source}")


def _check_events(path, events, returning):
    end = len(path) - 1
    expected = ["WAYPOINT", "RETURN_TO_START"] if returning else ["ARRIVE"]
    terminal = [e["type"] for e in events if e["type"] in ("ARRIVE", "WAYPOINT", "RETURN_TO_START")]
    if terminal != expected or [e["type"] for e in events[-len(expected):]] != expected:
        raise ValueError("invalid arrival or return events")
    cursor = 0
    for index, event in enumerate(events, 1):
        name, kind = event["event_id"], event["type"]
        start, stop = event["path_span"]
        if (name != f"event_{index:04d}" or event["route_index"] != start or start != cursor
                or not 0 <= start <= end or list(event["world_pos"]) != list(path[start])):
            raise ValueError(f"{name}: event position or order disagrees with path_world")
        if kind == "FOLLOW":
            if not start < stop <= end:
                raise ValueError(f"{name}: invalid FOLLOW interval")
        elif kind == "RETURN_TO_START":
            if [start, stop] != [end, 2 * end]:
                raise ValueError(f"{name}: invalid return interval")
        elif stop != start or (kind in ("ARRIVE", "WAYPOINT") and start != end):
            raise ValueError(f"{name}: invalid point event")
        if kind == "JUNCTION":
            # Decisions follow the signed road heading, not each one-block lane adjustment.
            angle = event["metadata"]["turn_angle_degrees"]
            direction = "straight" if abs(angle) <= 30 else "right" if angle > 0 else "left"
            if not isfinite(angle) or event["slots"]["direction"] != direction:
                raise ValueError(f"{name}: direction disagrees with junction heading")
        cursor = stop


def _check_sentences(variant, events, ends, returning):
    sentences = variant["sentences"]
    if not sentences or variant["template_ids"] != [s["template_id"] for s in sentences]:
        raise ValueError("missing sentence or mismatched template_ids")
    if ends and len(sentences) != len(ends):
        raise ValueError("sentence count does not match the route intervals")
    cursor = char = 0
    for index, sentence in enumerate(sentences):
        name, text = sentence["sentence_id"], sentence["text"]
        if (name != f"sentence_{index+1:04d}" or not text.strip()
                or sentence["char_span"] != [char, char + len(text)]
                or variant["text"][char:char + len(text)] != text):
            raise ValueError(f"{name}: invalid sentence text or char_span")
        char += len(text) + 1
        first, last = sentence["event_span"]
        window = events[first:last]
        if (first != cursor or not first < last <= len(events)
                or sentence["event_ids"] != [e["event_id"] for e in window]):
            raise ValueError(f"{name}: missing, repeated or out-of-order events")
        span = [window[0]["path_span"][0], window[-1]["path_span"][1]]
        if (sentence["path_span"] != span
                or (ends and span != [ends[index-1] if index else 0, ends[index]])):
            raise ValueError(f"{name}: path_span does not match events or anchors")
        for event in window:
            if event["type"] == "JUNCTION" and event["route_index"] == span[1]:
                direction = event["slots"]["direction"]
                # A bypass side cannot satisfy the junction turn requirement.
                turn = rf"\b{direction}\b(?! of the wooden post)"
                if direction != "straight" and (sentence["slots"].get("direction") != direction
                                                 or not re.search(turn, text, re.I)):
                    raise ValueError(f"{name}: expected a {direction} turn")
        cursor = last
    if cursor != len(events) or variant["text"] != " ".join(s["text"] for s in sentences):
        raise ValueError("incomplete event coverage or inconsistent full text")
    if returning and (sentences[-1]["text"] != RETURN_CUE or variant["text"].count(RETURN_CUE) != 1):
        raise ValueError("expected exactly one final return cue")


def check_record(route, record, config):
    events = record["events"]
    returning = config.return_to_start
    _check_events(route["path_world"], events, returning)
    ends = list(accumulate(route.get("edge_distances", [])))
    if returning:
        n = len(route["path_world"]) - 1
        if (record["task"] != TASK or record["turnaround_index"] != n
                or record["turnaround_anchor_id"] != route["anchor_ids"][-1]
                or record["goal_anchor_id"] != route["anchor_ids"][0] or record["num_steps"] != 2 * n):
            raise ValueError("return task does not match the outbound route")
        ends.append(2 * n)
    if len(record["instructions"]) != config.num_variants:
        raise ValueError("incorrect number of language variants")
    if route.get("obstacles") and record.get("obstacle_hint") is not route_hint(record, config):
        raise ValueError("Wrong obstacle_hint flag for this route and seed")
    for i, variant in enumerate(record["instructions"]):
        if (variant["world_id"] != record["world_id"] or variant["route_id"] != record["route_id"]
                or variant["variant_id"] != i or variant["seed"] != config.seed):
            raise ValueError(f"variant {i}: wrong world, route, variant ID or seed")
        try:
            _check_sentences(variant, events, ends, returning)
            if variant.get("obstacle_hint") is not record.get("obstacle_hint"):
                raise ValueError("Inconsistent obstacle_hint across variants")
            check_obstacle_hints(route, variant)
        except ValueError as exc:
            raise ValueError(f"variant {i}: {exc}") from exc
