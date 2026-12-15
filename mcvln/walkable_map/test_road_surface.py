"""Regression tests for the world_generation road contract."""

import unittest
from tempfile import TemporaryDirectory

import numpy as np

from .builder import build_grid, save_walkable_map
from .config import WalkableConfig
from .scanner import VoxelMap
from .walkability import is_walkable


class RoadSurfaceTests(unittest.TestCase):
    def test_failed_grid_write_preserves_previous_map(self):
        with TemporaryDirectory() as directory:
            config = WalkableConfig(directory)
            save_walkable_map(config, {"grid": [[1]]})
            original = config.output_path.read_bytes()
            with self.assertRaises(TypeError):
                save_walkable_map(config, {"grid": [[object()]]})
            self.assertEqual(config.output_path.read_bytes(), original)
            self.assertEqual(list(config.output_path.parent.iterdir()), [config.output_path])

    def make_map(self, state, *, legacy=False):
        palette = np.array(["minecraft:air", state, "minecraft:stone",
                            "minecraft:oak_log[axis=y]", "minecraft:water"])
        grid = np.zeros((8, 4, 2), dtype=np.uint16)
        grid[:, 1, :] = 1
        grid[2, 1, 0] = 3  # Different material or same material, different state
        grid[3, 2, 0] = 2  # Feet obstructed
        grid[4, 3, 0] = 2  # Head obstructed
        grid[5, 1, 0] = 4  # Road overwritten with water
        grid[7, 1, 1] = 2  # Ordinary off-road support
        manifest = {"world": {"feet_y": 13}}
        if not legacy:
            manifest["world"]["road_block"] = state
            manifest["road_network"] = {"segments": [{"bbox_xz": {
                "min": [-4, -2], "max": [2, -2]}}]}
        return VoxelMap(grid, (-4, 11, -2), palette,
                        np.array([s.split("[")[0] for s in palette]), 12, manifest)

    def check_grid(self, voxels, expected):
        grid = build_grid(voxels)
        np.testing.assert_array_equal(grid, expected)
        for z, x in np.ndindex(grid.shape):
            self.assertEqual(is_walkable(voxels, (x - 4, 13, z - 2)), bool(expected[z][x]))

    def test_declared_road_and_obstructions(self):
        for state in ("minecraft:andesite", "minecraft:oak_log[axis=x]"):
            with self.subTest(state=state):
                self.check_grid(self.make_map(state),
                                [[1, 1, 0, 0, 0, 0, 1, 0], [0, 0, 0, 0, 0, 0, 0, 1]])

    def test_legacy_map(self):
        self.check_grid(self.make_map("minecraft:andesite", legacy=True),
                        [[0] * 8, [0, 0, 0, 0, 0, 0, 0, 1]])
