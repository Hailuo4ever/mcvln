"""Attach route-relative obstacle cues without adding events or anchor intervals."""

import hashlib
import json

if __package__ == "instruction":
    from obstacle_labels import mirror_obstacles, validate_obstacles
else:
    from ..obstacle_labels import mirror_obstacles, validate_obstacles


def route_hint(record, config):
    """Draw once per route independently of batch order and language variants."""
    if config.obstacle_hint != "mixed":
        return config.obstacle_hint == "on"
    key = json.dumps([config.seed, record["world_id"], record["route_id"]]).encode()
    draw = int.from_bytes(hashlib.sha256(key).digest()[:8], "big")
    return draw < config.hint_probability * (1 << 64)


def _action(item):
    if item["kind"] == "jump":
        return "jump over the low wooden barrier"
    if item["side"] == "either":
        return "go around the wooden post"
    return f"pass to the {item['side']} of the wooden post"


def _crossings(route, sentences):
    """Assign only outbound crossings. The single return cue covers the full return leg."""
    mid = route.get("turnaround_index", len(route["path_world"]) - 1)
    crossings = [item for item in route["obstacles"] if item["path_index"] < mid]
    cursor = 0
    for sentence in sentences:
        start, end = sentence["path_span"]
        first = cursor
        while cursor < len(crossings) and crossings[cursor]["path_index"] < end:
            item = crossings[cursor]
            if item["path_index"] < start:
                raise ValueError("Obstacle outside the instruction intervals")
            cursor += 1
        yield sentence, crossings[first:cursor]
    if cursor != len(crossings):
        raise ValueError("Missing instruction interval for an obstacle")


def _with_actions(sentence, items, events):
    """Keep the road landmark on the correct side of the crossing in travel order."""
    text = sentence["text"]
    action = ", then ".join(_action(item) for item in items)
    slots = sentence["slots"]
    if "approach_event_id" in slots:
        # Compare source events, independent of the English wording. A
        # waypoint has already replaced its one-way stop instruction.
        landmark = next(e for e in events if e["event_id"] == slots["approach_event_id"])
        approach = "go past " + slots["approach_ref"]
        if landmark["route_index"] < items[0]["path_index"]:
            first, second = approach, action
        else:
            first, second = action, approach
        end = slots["maneuver"]
        return first[:1].upper() + first[1:] + ", " + second + ", then " + end[:1].lower() + end[1:]
    # Older template libraries combine road and landmark in a single slot.
    road = sentence["slots"].get("road_ref", "")
    if " past " in road and road in text:
        window = events[slice(*sentence["event_span"])]
        landmark = next((e for e in reversed(window) if e["type"] == "PASS_BUILDING"
                         and road.endswith(" past " + e["slots"]["building_ref"])), None)
        if landmark and landmark["route_index"] < items[0]["path_index"]:
            lead, _, tail = text.partition(road)
            if tail == ".":
                return lead + road + " and " + action + "."
            link = ", and continue" if tail.startswith(" until ") else ", then head"
            return lead + road + ", " + action + link + tail
    # Do not repeat "then" if the destination template already uses it.
    link = " and " if ", then " in text else ", then "
    return action.capitalize() + link + text[:1].lower() + text[1:]


def add_obstacle_hints(route, record, config):
    """Run after the return task has rewritten its last outbound sentence."""
    if not route.get("obstacles"):
        return
    enabled = record["obstacle_hint"] = route_hint(record, config)
    for variant in record["instructions"]:
        variant["obstacle_hint"] = enabled
        if not enabled:
            continue
        sentences = variant["sentences"]
        char = 0
        for sentence, items in _crossings(route, sentences):
            text = _with_actions(sentence, items, record["events"]) if items else sentence["text"]
            sentence.update(text=text, char_span=[char, char + len(text)])
            char += len(text) + 1
        variant["text"] = " ".join(s["text"] for s in sentences)


def check_obstacle_hints(route, variant):
    """Check a generated or captured variant against outbound or expanded route labels."""
    if not route.get("obstacles"):
        if variant.get("obstacle_hint", False) is not False:
            raise ValueError("Unexpected obstacle hint on a clear route")
        return
    enabled = variant.get("obstacle_hint")
    if type(enabled) is not bool:
        raise ValueError("Missing or invalid obstacle_hint flag")
    sentences = variant["sentences"]
    for sentence, items in _crossings(route, sentences):
        text = sentence["text"].lower()
        expected = ", then ".join(_action(item) for item in items) if enabled else ""
        count = text.count("wooden post") + text.count("wooden barrier")
        if expected not in text or count != (len(items) if enabled else 0):
            raise ValueError(f"Wrong obstacle hint in {sentence['sentence_id']}")
    if variant["text"] != " ".join(s["text"] for s in sentences):
        raise ValueError("Obstacle instructions disagree with sentence text")
