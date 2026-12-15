"""End-to-end examples for both sentence granularities on the same physical path."""
from dataclasses import replace
import unittest

from . import generate_from_data, InstructionConfig
from .return_to_start import RETURN_CUE


class SpatialLanguageTest(unittest.TestCase):
    def setUp(self):
        self.config = InstructionConfig(".", seed=42, num_variants=3)
        path = [[i, 5, 0] for i in range(13)] + [[12, 5, z] for z in range(1, 5)]
        self.route = dict(world_id="w", route_id="r", anchor_ids=list("abcde"),
                          edge_distances=[4]*4, path_world=path, num_steps=16,
                          road_segment_ids=list("1234"))
        nodes = [dict(id=name, kind="intersection", world_pos=path[i*4])
                 for i, name in enumerate("abcde")]
        nodes.extend([dict(id="p", world_pos=[4, 5, 3]), dict(id="q", world_pos=[8, 5, -3])])
        segments = [dict(id=str(i), from_node=a, to_node=b)
                    for i, (a, b) in enumerate(("ab", "bc", "cd", "de", "bp", "cq"), 1)]
        self.world = dict(road_network=dict(nodes=nodes, segments=segments),
                          buildings=[dict(instance_id="right", subcategory="farm", center=[4, 5, 3]),
                                     dict(instance_id="left", subcategory="farm", center=[8, 5, -3])])

    def generate(self, **kwargs):
        return generate_from_data(self.world, [self.route], replace(self.config, **kwargs)).instructions

    def test_two_farms_and_bend(self):
        for v in self.generate():
            self.assertEqual(v["granularity"], "anchor")
            self.assertNotIn("intersection", v["text"])
            a, b, bend, stop = v["sentences"]
            self.assertIn("farm on your right", a["text"])
            self.assertIn("farm on your left", b["text"])
            self.assertIn("bend", bend["text"])
            self.assertIn("right", bend["text"])
            self.assertIn("stop", stop["text"].lower())

    def test_decision_keeps_order_turn_and_return(self):
        for v in self.generate(granularity="decision", return_to_start=True):
            start, bend, approach, back = v["sentences"]
            self.assertEqual(start["path_span"], [0, 8])
            self.assertEqual(start["text"], "Continue straight past the farm on your right, "
                                             "then past the one on your left.")
            self.assertEqual(start["slots"]["landmark_refs"],
                             ["the farm on your right", "the farm on your left"])
            self.assertEqual(bend["path_span"], [8, 12])
            self.assertNotIn("stop", approach["text"].lower())
            self.assertEqual(back["text"], RETURN_CUE)
            self.assertEqual(back["path_span"], [16, 32])

    def test_repeat_side_once_and_never_merge_a_bend(self):
        self.world["buildings"][1].update(center=[8, 5, 3], subcategory="animal_pen")
        self.world["road_network"]["nodes"][-1]["world_pos"] = [8, 5, 3]
        for v in self.generate(granularity="decision"):
            first = v["sentences"][0]
            self.assertEqual(first["path_span"], [0, 8])
            self.assertEqual(first["text"].count("on your right"), 1)
            self.assertIn("farm", first["text"])
            self.assertIn("animal pen", first["text"])

    def test_two_opposite_exits_are_not_a_choice(self):
        self.world["buildings"] = []
        self.world["road_network"]["segments"] = self.world["road_network"]["segments"][:4]
        for v in self.generate():
            for sentence in v["sentences"][:2]:
                self.assertNotRegex(sentence["text"], "intersection|junction|crossroads|side road")
                self.assertIn("straight", sentence["text"].lower())

    def test_no_landmarks_uses_real_side_roads(self):
        self.world["buildings"] = []
        for v in self.generate():
            first, second = v["sentences"][:2]
            self.assertIn("right", first["text"])
            self.assertIn("left", second["text"])
        self.world["road_network"]["nodes"][-1]["world_pos"] = [8, 5, 3]
        self.assertIn("straight past the next two side roads on your right",
                      self.generate(granularity="decision")[0]["text"])
