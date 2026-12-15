"""Conservative compression of straight anchor intervals, after task annotation."""
from .intervals import can_merge


def _straight_run(parts, events):
    """Retain the landmarks in travel order and account for every junction."""
    refs = []
    steps = []
    for s in parts:
        slots = s["slots"]
        a, b = s["event_span"]
        junctions = [e for e in events[a:b] if e["type"] == "JUNCTION"]
        if len(junctions) != 1 or junctions[0]["route_index"] != s["path_span"][1]:
            return None
        if s["group_id"] == "KEEP_STRAIGHT" or slots.get("landmark_ref"):
            # An optional landmark on a straight approach can mark progress
            # without claiming the junction itself lies beside it.
            refs.append(slots.get("landmark_ref") or slots["approach_ref"])
            steps.append("past " + refs[-1])
        elif slots.get("approach_ref"):
            return None  # Don't lose a distinct second cue on the other side.
        elif slots.get("side_road"):
            steps.append("past the side road on your " + slots["side_road"])
        elif slots.get("junction_ref"):
            steps.append("through " + slots["junction_ref"])
        else:
            return None
    if not refs:
        if len(set(steps)) != 1:
            return None
        number = {2: "two", 3: "three"}[len(steps)]
        if steps[0].startswith("past the side road"):
            side = parts[0]["slots"]["side_road"]
            text = f"Go straight past the next {number} side roads on your {side}."
        elif steps[0].startswith("through "):
            text = f"Go straight through the next {number} junctions."
        else:
            return None
    elif len(set(steps)) != len(steps):
        return None
    else:
        locations = [step.rpartition(" on your ") for step in steps]
        side = locations[0][2]
        if side in ("left", "right") and all(tail == side for _, _, tail in locations):
            names = [head.removeprefix("past ") for head, _, _ in locations]
            if len(names) == 2:
                text = f"Go straight past {names[0]} and then {names[1]}, both on your {side}."
            else:
                text = f"Go straight past {names[0]}, {names[1]}, and {names[2]}, all on your {side}."
        elif len(steps) == 2:
            first, second = locations
            if first[1] and second[1] and first[0] == second[0]:
                steps[1] = "past the one on your " + second[2]
            text = "Continue straight " + steps[0] + ", then " + steps[1] + "."
        else:
            text = f"Go straight {steps[0]}, {steps[1]}, and {steps[2]}."
    return dict(group_id="STRAIGHT_RUN", template_id="straight_run", text=text,
                event_ids=[eid for s in parts for eid in s["event_ids"]],
                event_span=[parts[0]["event_span"][0], parts[-1]["event_span"][1]],
                path_span=[parts[0]["path_span"][0], parts[-1]["path_span"][1]],
                slots={"direction": "straight", "landmark_refs": refs})


def merge_straights(route, record):
    """Keep one complete partition of the same events, including any return cue."""
    if not route.get("edge_distances"):
        raise ValueError("decision granularity requires anchor edge distances")
    events = record["events"]
    for variant in record["instructions"]:
        source = variant["sentences"]
        result = []
        cursor = char = 0
        while cursor < len(source):
            sentence = source[cursor]
            count = 1
            for n in (3, 2):
                if cursor + n > len(source):
                    continue
                parts = source[cursor:cursor+n]
                if can_merge(route, events, sentence["path_span"][0], parts[-1]["path_span"][1]):
                    merged = _straight_run(parts, events)
                    if merged:
                        sentence, count = merged, n
                        break
            end = char + len(sentence["text"])
            result.append(dict(sentence, sentence_id=f"sentence_{len(result)+1:04d}",
                               char_span=[char, end]))
            char = end + 1
            cursor += count
        variant.update(sentences=result, text=" ".join(s["text"] for s in result),
                       template_ids=[s["template_id"] for s in result])
