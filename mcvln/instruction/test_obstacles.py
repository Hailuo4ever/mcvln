"""Instruction checks on a right/left bypass followed by a left turn and a jump."""

from copy import deepcopy
from dataclasses import replace
import json
from tempfile import TemporaryDirectory
import unittest

from . import (InstructionConfig, InstructionGenerationError, generate_from_data,
               generate_instructions, verify_instructions)
from .obstacles import check_obstacle_hints
from .return_to_start import RETURN_CUE, return_route


class ObstacleInstructions(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = InstructionConfig(folder.name, seed=42, obstacle_hint="on", num_variants=3)
        path = [[x, 5, 0] for x in range(33)] + [[32, 5, -z] for z in range(1, 33)]
        post = dict(obstacle_id="o1", road_segment_id="ab", axis="x", center=path[16],
                    kind="bypass", material="minecraft:oak_planks", blocks=[path[16], [16, 6, 0]])
        bar = dict(obstacle_id="o2", road_segment_id="bc", axis="z", center=path[48],
                   kind="jump", material="minecraft:oak_planks", blocks=[[x, 5, -16] for x in (31, 32, 33)])
        self.route = dict(
            route_id="r1", world_id="map", path_world=path, num_steps=64,
            anchor_ids=["a", "b", "c"], start_anchor_id="a", goal_anchor_id="c",
            edge_distances=[32, 32], road_segment_ids=["ab", "bc"], obstacles=[
                dict(post, path_index=16, direction=[1, 0], side="right", reference_side="right"),
                dict(bar, path_index=48, direction=[0, -1], side=None, reference_side=None),
            ])
        self.manifest = {"road_network": dict(
            nodes=[dict(id="a", kind="endpoint", world_pos=path[0]),
                   dict(id="b", kind="intersection", world_pos=path[32]),
                   dict(id="c", kind="endpoint", world_pos=path[64])],
            segments=[dict(segment_id="ab", from_node="a", to_node="b", kind="main",
                           axis="x", width=3, centerline=[path[0], path[32]]),
                      dict(segment_id="bc", from_node="b", to_node="c", kind="main",
                           axis="z", width=3, centerline=[path[32], path[64]])],
            surface_y=4, obstacle_mode="mixed", obstacles=[post, bar])}

    def test_side_and_turn_are_distinct_and_jump_precedes_stop(self):
        for side in ("left", "right", "either"):
            with self.subTest(side=side):
                self.route["obstacles"][0].update(side=side, reference_side="left" if side == "either" else side)
                result = generate_from_data(self.manifest, self.route, self.config)
                self.assertTrue(result.routes[0]["obstacle_hint"])
                for variant in result.instructions:
                    self.assertTrue(variant["obstacle_hint"])
                    first, last = variant["sentences"]
                    cue = "Go around" if side == "either" else f"Pass to the {side} of"
                    self.assertTrue(first["text"].startswith(cue + " the wooden post"))
                    self.assertIn("left", first["text"].split("wooden post", 1)[1])
                    self.assertTrue(last["text"].startswith("Jump over the low wooden barrier"))
                    self.assertRegex(last["text"], "stop|finish the route|end your walk")
                    self.assertEqual([first["path_span"], last["path_span"]], [[0, 32], [32, 64]])
                    for sentence in (first, last):
                        self.assertEqual(sentence["text"], variant["text"][slice(*sentence["char_span"])])

    def test_landmark_order_matches_route(self):
        self.manifest["buildings"] = [
            dict(instance_id="farm", subcategory="farm", center=[9, 5, -2]),
            dict(instance_id="pen", subcategory="animal_pen", center=[34, 5, -23]),
        ]
        for returning in (False, True):
            config = replace(self.config, return_to_start=returning)
            for variant in generate_from_data(self.manifest, self.route, config).instructions:
                text = variant["text"]
                self.assertLess(text.index("the farm"), text.index("wooden post"))
                self.assertLess(text.index("wooden barrier"), text.index("the animal pen"))

    def test_mixed_is_stable_per_route_and_does_not_change_hidden_text(self):
        routes = [dict(self.route, route_id=str(i)) for i in range(16)]
        config = replace(self.config, obstacle_hint="mixed")
        result = generate_from_data(self.manifest, routes, config)
        flags = {row["route_id"]: row["obstacle_hint"] for row in result.routes}
        self.assertEqual(set(flags.values()), {True, False})
        reverse = generate_from_data(self.manifest, routes[::-1], replace(config, num_variants=1))
        self.assertEqual(flags, {row["route_id"]: row["obstacle_hint"] for row in reverse.routes})
        for variant in result.instructions:
            self.assertIs(variant["obstacle_hint"], flags[variant["route_id"]])
            self.assertEqual("wooden" in variant["text"], variant["obstacle_hint"])
        hidden = generate_from_data(self.manifest, self.route, replace(self.config, obstacle_hint="off"))
        for p in (0, 1):
            output = generate_from_data(self.manifest, self.route, replace(config, hint_probability=p))
            self.assertIs(output.routes[0]["obstacle_hint"], bool(p))
            if p == 0:
                self.assertEqual(output.instructions, hidden.instructions)
        clear = dict(self.route)
        clear.pop("obstacles")
        roads = dict(self.manifest["road_network"], obstacles=[], obstacle_mode="none")
        plain = generate_from_data({"road_network": roads}, clear, self.config)
        for a, b in zip(plain.instructions, hidden.instructions):
            self.assertNotIn("obstacle_hint", a)
            self.assertEqual(a["text"], b["text"])

    def test_round_trip_mirrors_reference_and_only_prompts_outbound(self):
        for side, back in (("right", "left"), ("either", "either")):
            self.route["obstacles"][0]["side"] = side
            original = deepcopy(self.route)
            result = generate_from_data(self.manifest, self.route, replace(self.config, return_to_start=True))
            reference = return_route(self.route, result.routes[0])
            self.assertEqual(original, self.route)
            crossings = reference["obstacles"]
            self.assertEqual([o["path_index"] for o in crossings], [16, 48, 80, 112])
            self.assertEqual([o["direction"] for o in crossings[2:]], [[0, 1], [-1, 0]])
            self.assertEqual([o["side"] for o in crossings], [side, None, None, back])
            self.assertEqual(crossings[-1]["reference_side"], "left")
            for variant in result.instructions:
                check_obstacle_hints(reference, variant)
                first, last, cue = variant["sentences"]
                self.assertNotIn("stop", first["text"] + last["text"])
                self.assertIn("Jump over", last["text"])
                self.assertEqual(cue["text"], RETURN_CUE)
                self.assertEqual(variant["text"].count("wooden"), 2)

    def test_readback_rejects_wrong_side_missing_jump_and_changed_world(self):
        config = self.config
        config.routes_path.parent.mkdir(parents=True)
        config.routes_path.write_text(json.dumps([self.route]), encoding="utf-8")
        config.manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")
        saved = generate_instructions(config).to_dict()
        self.assertEqual(verify_instructions(InstructionConfig(config.map_dir))["num_instructions"], 3)
        for index, before, after in ((0, "right", "left"), (1, "Jump over", "Walk to")):
            bad = deepcopy(saved)
            variant = bad["routes"][0]["instructions"][1]
            sentence = variant["sentences"][index]
            sentence["text"] = sentence["text"].replace(before, after)
            variant["text"] = " ".join(s["text"] for s in variant["sentences"])
            with self.assertRaises(ValueError):
                check_obstacle_hints(self.route, variant)
            config.output_path.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_instructions(config)
        config.output_path.write_text(json.dumps(saved), encoding="utf-8")
        self.manifest["road_network"]["obstacles"][0]["obstacle_id"] = "new"
        config.manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")
        with self.assertRaises(ValueError):
            verify_instructions(config)
        with self.assertRaises(InstructionGenerationError):
            generate_instructions(config)

    def test_bad_controls(self):
        for p in (float("nan"), False, -0.1, 1.1):
            with self.assertRaises(ValueError):
                replace(self.config, hint_probability=p)
        with self.assertRaises(ValueError):
            replace(self.config, obstacle_hint="unknown")
