"""Validate sentence grouping against independent route, event and timing facts."""

from copy import deepcopy
from dataclasses import replace
from unittest import TestCase

from . import InstructionConfig, generate_from_data
from .intervals import can_merge
from .return_to_start import return_route
from .validation import check_record
from ..dataset.validation import _check_labels
from ..dataset.writer import align


def _reindex(inst):
    char = 0
    for i, sentence in enumerate(inst["sentences"], 1):
        text = sentence["text"]
        sentence.update(sentence_id=f"sentence_{i:04d}", char_span=[char, char + len(text)])
        char += len(text) + 1
    inst["template_ids"] = [s["template_id"] for s in inst["sentences"]]
    inst["text"] = " ".join(s["text"] for s in inst["sentences"])


class IntervalValidationTests(TestCase):
    def setUp(self):
        self.path = [[i, 5, 0] for i in range(11)]
        self.route = dict(world_id="w", route_id="r", path_world=self.path,
                          num_steps=10, anchor_ids=list("abcdef"), edge_distances=[2]*5)
        self.manifest = {"road_network": {"nodes": [
            dict(id=key, kind="intersection", world_pos=self.path[i*2])
            for i, key in enumerate("abcdef")
        ]}}
        self.config = InstructionConfig(".", seed=12, granularity="decision")

    def merged(self, count=2, returning=False):
        # Deliberately produce a proposal independently of the planning code.
        cfg = replace(self.config, granularity="anchor", return_to_start=returning)
        record = generate_from_data(self.manifest, [self.route], cfg).routes[0]
        inst = record["instructions"][0]
        record["granularity"] = inst["granularity"] = "decision"
        sentences = inst["sentences"]
        last = sentences[count-1]["event_span"][1]
        merged = dict(group_id="STRAIGHT_RUN", template_id="straight_run",
                      slots={"direction": "straight"}, text="Continue straight.",
                      event_span=[0, last], path_span=[0, count*2],
                      event_ids=[e["event_id"] for e in record["events"][:last]])
        sentences[:count] = [merged]
        _reindex(inst)
        return record, inst

    @staticmethod
    def timing(record, inst, n):
        events = record["events"]
        raw = dict(route_complete=True, frame_count=n, events=events, route_points=[
            dict(arrival_frame=i, departure_frame=i if i+1 < n else None) for i in range(n)
        ])
        return align(raw, events, inst)

    def test_complete_runs_and_unchanged_return_boundary(self):
        for count, returning in [(2, False), (3, True)]:
            record, inst = self.merged(count, returning)
            check_record(self.route, record, replace(self.config, return_to_start=returning))
            route = return_route(self.route, record) if returning else self.route
            n = route["num_steps"] + 1
            timing = self.timing(record, inst, n)
            _check_labels(route, inst, timing, n)
            self.assertEqual(timing["sentences"][0]["frame_span"], [0, 2*count])
            if returning:
                self.assertEqual(timing["sentences"][-1]["frame_span"], [10, 21])
                self.assertEqual(timing["sentences"][-1]["action_span"], [10, 20])
            timing["sentences"][0]["frame_span"][1] -= 1
            with self.assertRaises(ValueError):
                _check_labels(route, inst, timing, n)

    def test_quota_terminal_partial_and_non_straight_edges(self):
        for start, end in [(0, 2), (0, 8), (4, 10), (1, 4), (0, 3)]:
            self.assertFalse(can_merge(self.route, [], start, end))
        self.assertTrue(can_merge(self.route, [], 2, 8))
        for index in (2, 4, 5):
            path = deepcopy(self.path)
            path[index][2] = 1
            self.assertFalse(can_merge(dict(self.route, path_world=path), [], 0, 4))
        record, inst = self.merged(4)
        with self.assertRaises(ValueError):
            check_record(self.route, record, self.config)
        with self.assertRaises(ValueError):
            _check_labels(self.route, inst, self.timing(record, inst, 11), 11)

    def test_merged_sentence_cannot_hide_turn_or_obstacle(self):
        record, inst = self.merged()
        timing = self.timing(record, inst, 11)
        for kind in ("bypass", "jump"):
            route = dict(self.route, obstacles=[dict(kind=kind, path_index=3)])
            with self.assertRaises(ValueError):
                _check_labels(route, inst, timing, 11)
        event = next(e for e in record["events"] if e["type"] == "JUNCTION")
        event["slots"]["direction"] = "right"
        event["metadata"]["turn_angle_degrees"] = 90
        with self.assertRaises(ValueError):
            check_record(self.route, record, self.config)

    def test_legacy_and_forged_granularity(self):
        anchor = replace(self.config, granularity="anchor")
        record = generate_from_data(self.manifest, [self.route], anchor).routes[0]
        record.pop("granularity", None)
        record["instructions"][0].pop("granularity", None)
        check_record(self.route, record, anchor)
        with self.assertRaises(ValueError):
            check_record(self.route, record, self.config)
        record, inst = self.merged()
        for value in ("anchor", "invalid"):
            inst["granularity"] = value
            with self.assertRaises(ValueError):
                check_record(self.route, record, self.config)
            with self.assertRaises(ValueError):
                _check_labels(self.route, inst, self.timing(record, inst, 11), 11)

    def test_event_coverage_and_text_cannot_be_forged(self):
        for field, bad in (("event_ids", []), ("event_span", [1, 3]), ("char_span", [1, 19]),
                           ("group_id", "FOLLOW"), ("path_span", [0, 3])):
            with self.subTest(field=field):
                record, inst = self.merged()
                inst["sentences"][0][field] = bad
                with self.assertRaises(ValueError):
                    check_record(self.route, record, self.config)
                with self.assertRaises(ValueError):
                    _check_labels(self.route, inst, self.timing(record, inst, 11), 11)

    def test_landmark_side_does_not_satisfy_a_turn_command(self):
        cfg = replace(self.config, granularity="anchor")
        record = generate_from_data(self.manifest, [self.route], cfg).routes[0]
        event = next(e for e in record["events"] if e["type"] == "JUNCTION")
        event["slots"].update(direction="left", junction_kind="bend")
        event["metadata"]["turn_angle_degrees"] = -90
        inst = record["instructions"][0]
        first = inst["sentences"][0]
        first["slots"]["direction"] = "left"
        for text in ("Follow the bend to the left.", "Follow the road as it bends left.",
                     "Follow the road around the left bend."):
            first["text"] = text
            _reindex(inst)
            check_record(self.route, record, cfg)
        for text in ("Go past the farm on your left.", "Turn right by the farm on your left.",
                     "Pass to the left of the wooden post."):
            first["text"] = text
            _reindex(inst)
            with self.assertRaises(ValueError):
                check_record(self.route, record, cfg)
