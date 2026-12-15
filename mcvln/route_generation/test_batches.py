"""Route batch selection across generation, instructions and capture."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ..capture import CaptureConfig
from ..instruction import InstructionConfig, generate_instructions
from . import RouteConfig, generate_routes


class RouteBatchTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.map = Path(tmp.name).resolve()
        self.root = self.map / "routes"
        # A straight road with just two possible four-step trips, one per direction.
        nodes = [dict(node_id=str(i), world_pos=[2*i, 5, 1]) for i in range(3)]
        segments = [dict(segment_id=str(i), from_node=str(i), to_node=str(i+1), width=2,
                         centerline=[nodes[i]["world_pos"], nodes[i+1]["world_pos"]],
                         bbox_xz=dict(min=[2*i, 1], max=[2*i+2, 2])) for i in range(2)]
        manifest = dict(world=dict(feet_y=5, bounds=dict(min=[0, 0, 0], size=[5, 16, 3])),
                        road_network=dict(nodes=nodes, segments=segments))
        grid = dict(world_id=self.map.name, origin=[0, 5, 0], width=5, length=3,
                    grid=[[1] * 5 for _ in range(3)])
        (self.map / "manifest.json").write_text(json.dumps(manifest))
        (self.map / "walkable_map.json").write_text(json.dumps(grid))
        self.config = RouteConfig.from_map_dir(self.map, num_routes=1, min_steps=4, max_steps=4)

    def assert_selection(self, routes, instructions, **options):
        for returning, filename in [(False, "instructions.json"), (True, "return_to_start.json")]:
            instruction = InstructionConfig(self.map, return_to_start=returning, **options)
            capture = CaptureConfig(self.map, return_to_start=returning, **options)
            self.assertEqual(instruction.routes_path, routes)
            self.assertEqual(capture.routes_path, routes)
            self.assertEqual(instruction.output_path, instructions / filename)
            self.assertEqual(capture.instructions_path, instructions / filename)

    def test_reuse_config_and_select_a_previous_batch(self):
        first = generate_routes(self.config)
        old = self.root / "batch_000001"
        self.assertEqual(first.routes_path, old / "routes.json")
        self.assertEqual(first.report_path, old / "generation_report.json")
        self.assertTrue((old / ".complete").is_file())
        text = generate_instructions(InstructionConfig(self.map, seed=1))
        self.assertEqual(text.output_path, old / "instructions/instructions.json")
        saved = {p: p.read_bytes() for p in (first.routes_path, first.report_path, text.output_path)}

        second = generate_routes(self.config)
        new = self.root / "batch_000002"
        self.assertEqual(second.routes_path, new / "routes.json")
        self.assertEqual(second.report_path, new / "generation_report.json")
        self.assertTrue((new / ".complete").is_file())
        self.assertEqual(second.routes, first.routes)
        for path, data in saved.items():
            self.assertEqual(path.read_bytes(), data)
        # No instructions yet for batch 2. Never silently pair it with batch 1's text.
        self.assert_selection(second.routes_path, new / "instructions")
        self.assert_selection(first.routes_path, old / "instructions",
                              routes_path="routes/batch_000001/routes.json")

    def test_partial_batch_does_not_become_default(self):
        first = generate_routes(self.config)
        self.config.num_routes = 3
        self.config.max_sampling_attempts = 30
        partial = generate_routes(self.config)
        self.assertEqual(len(partial.routes), 2)
        self.assertTrue(partial.report_path.is_file())
        self.assertFalse((partial.routes_path.parent / ".complete").exists())
        self.assert_selection(first.routes_path, first.routes_path.parent / "instructions")

    def test_concurrent_batches_reserve_different_folders(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(generate_routes, [self.config] * 4))
        self.assertEqual({result.routes_path.parent.name for result in results},
                         {f"batch_{i:06d}" for i in range(1, 5)})
        latest = self.root / "batch_000004"
        self.assert_selection(latest / "routes.json", latest / "instructions")

    def test_legacy_paths_and_explicit_instruction_overrides(self):
        self.root.mkdir()
        legacy = self.root / "routes.json"
        legacy.write_text('{"routes":[]}')
        self.assert_selection(legacy, self.map / "instructions")
        generated = generate_routes(self.config)
        self.assert_selection(generated.routes_path, generated.routes_path.parent / "instructions")
        self.assertEqual(legacy.read_text(), '{"routes":[]}')
        self.assertEqual(InstructionConfig(self.map, output_dir="manual").output_path,
                         self.map / "manual/instructions.json")
        self.assertEqual(CaptureConfig(self.map, instructions_path="custom.json").instructions_path,
                         self.map / "custom.json")

    def test_custom_output_never_overwrites_either_file(self):
        custom = self.map / "custom"
        config = RouteConfig.from_map_dir(self.map, output_dir=custom, num_routes=1, min_steps=4)
        result = generate_routes(config)
        self.assertEqual(result.routes_path, custom / "routes.json")
        self.assertEqual(result.report_path, custom / "generation_report.json")
        for name in ("routes.json", "generation_report.json"):
            with self.subTest(name=name):
                directory = self.map / ("only_" + name)
                directory.mkdir()
                (directory / name).write_bytes(b"preserve")
                config.output_dir = directory
                with self.assertRaises(FileExistsError):
                    generate_routes(config)
                self.assertEqual(list(directory.iterdir()), [directory / name])
                self.assertEqual((directory / name).read_bytes(), b"preserve")
