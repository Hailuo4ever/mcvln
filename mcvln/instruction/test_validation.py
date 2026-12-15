"""Read-only verification of saved instructions against a small left turn."""

from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from . import (InstructionConfig, InstructionGenerationError, generate_instructions,
               load_templates, verify_instructions)
from .__main__ import main


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


class InstructionValidationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "map_a"
        self.config = InstructionConfig(self.folder, seed=0, num_variants=2)
        self.config.routes_path.parent.mkdir(parents=True)
        self.route = dict(
            route_id="r0", world_id="map_a", start_anchor_id="a", goal_anchor_id="c",
            anchor_ids=["a", "b", "c"], edge_distances=[2, 1], num_steps=3,
            path_world=[[0, 5, 1], [1, 5, 1], [2, 5, 1], [2, 5, 0]],
        )
        write(self.config.routes_path, {"routes": [self.route]})
        write(self.config.manifest_path, {"road_network": {"nodes": [
            {"id": "a", "kind": "endpoint", "world_pos": [0, 5, 1]},
            {"id": "b", "kind": "intersection", "world_pos": [2, 5, 1]},
            {"id": "c", "kind": "endpoint", "world_pos": [2, 5, 0]},
        ]}})

    def assert_rejected(self, config, data):
        write(config.output_path, data)
        saved = config.output_path.read_bytes()
        with self.assertRaises(ValueError):
            verify_instructions(config)
        self.assertEqual(config.output_path.read_bytes(), saved)

    def test_saved_seed_and_all_variants_are_used_without_rewriting(self):
        generate_instructions(self.config)
        saved = self.config.output_path.read_bytes()
        report = verify_instructions(InstructionConfig(self.folder))
        self.assertEqual((report["num_routes"], report["num_instructions"], report["seed"]), (1, 2, 0))
        with redirect_stdout(io.StringIO()) as output:
            status = main(["--map-dir", str(self.folder), "--verify-only", "--json-stdout"])
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output.getvalue())["num_instructions"], 2)
        self.assertEqual(self.config.output_path.read_bytes(), saved)

    def test_same_route_id_but_different_path(self):
        generate_instructions(self.config)
        changed = deepcopy(self.route)
        changed["path_world"][0] = [1, 5, 2]
        write(self.config.routes_path, {"routes": [changed]})
        with self.assertRaises(ValueError):
            verify_instructions(self.config)

    def test_corrupt_second_variant(self):
        original = generate_instructions(self.config).to_dict()
        for field in ("char_span", "event_span", "event_ids", "text"):
            with self.subTest(field=field):
                data = deepcopy(original)
                variant = data["routes"][0]["instructions"][1]
                first = variant["sentences"][0]
                if field == "text":
                    variant["text"] += " Stop."
                elif field == "event_ids":
                    first[field][0] = "unknown"
                else:
                    first[field][0] += 1
                self.assert_rejected(self.config, data)

    def test_consistent_text_and_slots_cannot_reverse_the_turn(self):
        data = generate_instructions(self.config).to_dict()
        variant = data["routes"][0]["instructions"][1]
        first, last = variant["sentences"]
        self.assertIn("left", first["text"])
        first["slots"]["direction"] = "right"
        first["text"] = first["text"].replace("left", "right")
        first["char_span"][1] += 1
        last["char_span"] = [i + 1 for i in last["char_span"]]
        variant["text"] = first["text"] + " " + last["text"]
        self.assert_rejected(self.config, data)

    def test_missing_or_extra_routes_even_with_consistent_totals(self):
        original = generate_instructions(self.config).to_dict()
        for count in (0, 2):
            with self.subTest(count=count):
                data = deepcopy(original)
                data["routes"] *= count
                data.update(num_routes=count, num_instructions=2 * count)
                self.assert_rejected(self.config, data)

    def test_wrong_destination(self):
        data = generate_instructions(self.config).to_dict()
        data["routes"][0]["events"][-1]["world_pos"] = [2, 5, 1]
        self.assert_rejected(self.config, data)

    def test_round_trip_uses_outbound_reference_and_one_return_cue(self):
        config = InstructionConfig(self.folder, return_to_start=True, num_variants=2, seed=7)
        data = generate_instructions(config).to_dict()
        self.assertEqual(verify_instructions(config)["num_instructions"], 2)
        route = data["routes"][0]
        self.assertEqual(route["instructions"][1]["sentences"][-1]["path_span"], [3, 6])
        route["turnaround_index"] = 2
        self.assert_rejected(config, data)

    def test_bad_source_never_replaces_valid_output(self):
        generate_instructions(self.config)
        saved = self.config.output_path.read_bytes()
        write(self.config.routes_path, [dict(self.route, num_steps=4)])
        with self.assertRaises((InstructionGenerationError, ValueError)):
            generate_instructions(self.config)
        self.assertEqual(self.config.output_path.read_bytes(), saved)

    def test_conflicting_map_anchor_and_duplicate_routes_are_rejected(self):
        route = dict(self.route, anchors=[dict(anchor_id="b", source_kind="road_node",
                                               source_id="c", world_pos=[2, 5, 1])])
        for source in ([route], [self.route, self.route]):
            with self.subTest(source=source):
                write(self.config.routes_path, source)
                with self.assertRaises(InstructionGenerationError):
                    generate_instructions(self.config)
                self.assertFalse(self.config.output_path.exists())

    def test_wrong_turn_in_template_fails_before_save(self):
        templates = load_templates()
        for group in templates["groups"].values():
            for template in group["templates"]:
                template["text"] = template["text"].replace("{direction}", "right")
        self.config.templates_path = self.folder / "bad_turn.json"
        write(self.config.templates_path, templates)
        with self.assertRaisesRegex(InstructionGenerationError, "left"):
            generate_instructions(self.config)
        self.assertFalse(self.config.output_path.exists())

    def test_legacy_single_route_without_anchor_intervals(self):
        write(self.config.routes_path, {"route_id": "legacy", "path_world": self.route["path_world"]})
        config = InstructionConfig(self.folder, seed=3, combine_probability=0)
        generate_instructions(config)
        self.assertEqual(verify_instructions(InstructionConfig(self.folder))["num_instructions"], 1)
