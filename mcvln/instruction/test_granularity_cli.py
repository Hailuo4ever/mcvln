"""Granularity configuration, read-only replay and pre-v2 compatibility."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from tempfile import TemporaryDirectory
import unittest

from . import InstructionConfig, generate_from_data, load_templates, verify_instructions
from .__main__ import main


class GranularityCliTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = InstructionConfig(temp.name, seed=42)
        path = [[x, 5, 0] for x in range(13)]
        self.route = dict(route_id="r", world_id="map", path_world=path, num_steps=12,
                          anchor_ids=list("abcd"), edge_distances=[4, 4, 4])
        nodes = [dict(id=node, kind="intersection" if node in "bc" else "endpoint",
                      world_pos=path[i*4]) for i, node in enumerate("abcd")]
        self.manifest = dict(road_network=dict(nodes=nodes), buildings=[
            dict(instance_id="f", subcategory="farm", footprint_xz=dict(min=[3, 1], max=[5, 3]))])
        self.config.routes_path.parent.mkdir(parents=True)
        self.config.routes_path.write_text(json.dumps(self.route), encoding="utf8")
        self.config.manifest_path.write_text(json.dumps(self.manifest), encoding="utf8")
        self.args = ["--map-dir", temp.name, "--json-stdout"]

    def test_defaults_and_invalid_choices(self):
        config = self.config.to_dict()
        self.assertEqual(config.pop("granularity"), "anchor")
        self.assertEqual(InstructionConfig(**config).granularity, "anchor")
        with self.assertRaisesRegex(ValueError, "granularity"):
            InstructionConfig(**config, granularity="bad")
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            main(self.args + ["--granularity", "bad"])
        self.assertEqual(error.exception.code, 2)
        self.assertFalse(self.config.output_path.exists())

    def test_generation_and_replay_use_saved_granularity(self):
        with redirect_stdout(io.StringIO()):
            for choice in ("anchor", "decision"):
                self.assertEqual(main(self.args + ["--granularity", choice, "--seed", "42"]), 0)
                raw = self.config.output_path.read_bytes()
                saved = json.loads(raw)
                record = saved["routes"][0]
                for obj in (saved["config"], record, record["instructions"][0]):
                    self.assertEqual(obj["granularity"], choice)
                self.assertEqual(main(self.args + ["--verify-only"]), 0)
                self.assertEqual(self.config.output_path.read_bytes(), raw)
                record["instructions"][0]["granularity"] = "bad"
                self.config.output_path.write_text(json.dumps(saved), encoding="utf8")
                with self.assertRaisesRegex(ValueError, "granularity"):
                    verify_instructions(self.config)

    def test_v1_replay_still_compares_the_whole_record(self):
        templates = load_templates()
        templates.pop("edge_templates")
        templates["template_version"] = "v1"
        out = generate_from_data(self.manifest, self.route, self.config, templates=templates, legacy=True)
        saved = out.to_dict()
        saved["config"].pop("granularity")
        record = saved["routes"][0]
        record.pop("granularity")
        record["instructions"][0].pop("granularity")
        self.config.output_dir.mkdir()
        self.config.output_path.write_text(json.dumps(saved), encoding="utf8")
        self.assertEqual(verify_instructions(self.config)["num_routes"], 1)
        record["events"][0]["slots"]["road_ref"] = "some other road"
        self.config.output_path.write_text(json.dumps(saved), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "road_ref"):
            verify_instructions(self.config)
