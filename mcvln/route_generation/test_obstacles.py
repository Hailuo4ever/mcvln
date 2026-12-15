"""Route contracts for one fixed post and one barrier on a straight road."""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ..obstacle_labels import ObstacleIndex, mirror_obstacles, validate_obstacles
from ..route_batches import route_inputs
from . import RouteConfig, generate_routes


class ObstacleRoutes(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        grid = [[1] * 49 for _ in range(3)]
        grid[1][12] = 0
        for row in grid:
            row[36] = 0
        self.walk = dict(world_id=self.folder.name, width=49, length=3,
                         origin=[0, 5, -1], grid=grid)
        nodes = [dict(node_id=str(i), world_pos=[24*i, 5, 0]) for i in range(3)]
        segments = [dict(segment_id=str(i), kind="main", axis="x", width=3,
                         from_node=str(i), to_node=str(i+1),
                         centerline=[a["world_pos"], b["world_pos"]],
                         bbox_xz=dict(min=[24*i, -1], max=[24*i+24, 1]))
                    for i, (a, b) in enumerate(zip(nodes, nodes[1:]))]
        sites = [
            dict(obstacle_id="post", road_segment_id="0", kind="bypass", axis="x",
                 center=[12, 5, 0], blocks=[[12, 5, 0], [12, 6, 0]], material="minecraft:oak_planks"),
            dict(obstacle_id="bar", road_segment_id="1", kind="jump", axis="x",
                 center=[36, 5, 0], blocks=[[36, 5, z] for z in (-1, 0, 1)], material="minecraft:oak_planks"),
        ]
        self.manifest = dict(world=dict(feet_y=5, bounds=dict(min=[0, 0, -1], size=[49, 32, 3])),
                             road_network=dict(surface_y=4, nodes=nodes, segments=segments,
                                               obstacle_mode="mixed", obstacles=sites))
        (self.folder / "manifest.json").write_text(json.dumps(self.manifest))
        self.map_path = self.folder / "walkable_map.json"
        self.map_path.write_text(json.dumps(self.walk))

    def generate(self, **options):
        return generate_routes(RouteConfig.from_map_dir(
            self.folder, min_steps=48, max_steps=48, num_routes=1, max_sampling_attempts=60, **options))

    def test_side_modes_and_physical_grid(self):
        for side in ("left", "right", "either", "random"):
            with self.subTest(side=side):
                route, = self.generate(bypass_side=side, min_obstacles=2, max_obstacles=2,
                                       required_obstacles=["bypass", "jump"]).routes
                validate_obstacles(route, self.walk, self.manifest)
                self.assertEqual([o["path_index"] for o in route["obstacles"]], [12, 36])
                for o in route["obstacles"]:
                    x, z = route["path_grid"][o["path_index"]]
                    self.assertEqual(self.walk["grid"][z][x], 0)
                    if o["kind"] == "jump":
                        self.assertEqual((o["side"], o["reference_side"]), (None, None))
                    else:
                        self.assertIn(o["reference_side"], ("left", "right"))
                        self.assertEqual(o["side"], o["reference_side"] if side == "random" else side)
                self.assertEqual(route, self.generate(bypass_side=side).routes[0])
        self.assertEqual(json.loads(self.map_path.read_bytes()), self.walk)

    def test_unavailable_lane_and_heading(self):
        self.walk["grid"][0][12] = 0  # only +Z remains open
        self.map_path.write_text(json.dumps(self.walk))
        for side, dx in (("left", -1), ("right", 1)):
            route, = self.generate(bypass_side=side).routes
            post, = [o for o in route["obstacles"] if o["kind"] == "bypass"]
            self.assertEqual(post["direction"], [dx, 0])
            validate_obstacles(route, self.walk, self.manifest)
            wrong = "left" if side == "right" else "right"
            post.update(side=wrong, reference_side=wrong)
            with self.assertRaises(ValueError):
                validate_obstacles(route, self.walk, self.manifest)
        self.walk["grid"][2][12] = 0
        self.map_path.write_text(json.dumps(self.walk))
        self.assertFalse(self.generate(required_obstacles=["bypass"]).routes)

    def test_z_axis_lanes(self):
        # Rotate the fixture: forward +Z has right -X.
        for node in self.manifest["road_network"]["nodes"]:
            x, y, z = node["world_pos"]
            node["world_pos"][:] = [z, y, x]
        for segment in self.manifest["road_network"]["segments"]:
            segment["axis"] = "z"
        for site in self.manifest["road_network"]["obstacles"]:
            site["axis"] = "z"
            site["center"].reverse()
            for block in site["blocks"]:
                block.reverse()
        self.walk["grid"][2][12] = 0
        self.walk.update(grid=list(zip(*self.walk["grid"])), origin=[-1, 5, 0], width=3, length=49)
        index = ObstacleIndex(self.manifest, self.walk)
        post = index.centers[(0, 5, 12)]
        self.assertEqual(index.sides(post, 0, 1), ["right"])
        self.assertEqual(index.sides(post, 0, -1), ["left"])

    def test_bad_constraints_and_unpublished_batches(self):
        for invalid in (dict(max_obstacles=-1), dict(min_obstacles=True), dict(bypass_side="up"),
                        dict(required_obstacles=["block"]), dict(min_obstacles=2, max_obstacles=1),
                        dict(required_obstacles=["jump", "bypass"], max_obstacles=1)):
            with self.assertRaises(ValueError):
                self.generate(**invalid)
        first = self.generate()
        for options in (dict(max_obstacles=1), dict(min_obstacles=3)):
            rejected = self.generate(**options)
            self.assertFalse(rejected.routes)
            self.assertFalse((rejected.routes_path.parent / ".complete").exists())
            self.assertEqual(route_inputs(self.folder)[0], first.routes_path)

    def test_tampered_map_and_labels(self):
        route, = self.generate().routes
        for key, value in (("path_index", 11), ("direction", [0, 1]), ("center", [0, 5, 0]),
                           ("obstacle_id", "fake"), ("side", "random"), ("material", "stone")):
            broken = deepcopy(route)
            broken["obstacles"][0][key] = value
            with self.assertRaises(ValueError):
                validate_obstacles(broken, self.walk, self.manifest)
        with self.assertRaises(ValueError):
            validate_obstacles(dict(route, obstacles=[]), None, self.manifest)
        displaced = deepcopy(route)
        displaced["path_world"][12][2] += 1
        displaced["obstacles"].pop(0)
        with self.assertRaises(ValueError):
            validate_obstacles(displaced, None, self.manifest)
        with self.assertRaises(ValueError):
            validate_obstacles(route, None, {})
        validate_obstacles({}, None, {})
        for z, x, value in ((1, 12, 1), (1, 30, 0), (2, 36, 1)):
            walk = deepcopy(self.walk)
            walk["grid"][z][x] = value
            self.map_path.write_text(json.dumps(walk))
            with self.assertRaises(ValueError):
                self.generate()

    def test_return_leg_retraces_physical_lane(self):
        for side in ("left", "either"):
            route, = self.generate(bypass_side=side).routes
            path = route["path_world"]
            route.update(task="return_to_start", turnaround_index=48, num_steps=96,
                         path_world=path + path[-2::-1], obstacles=mirror_obstacles(route["obstacles"], 48))
            for k in ("edge_distances", "road_segment_ids"):
                route[k] += route[k][::-1]
            validate_obstacles(route, self.walk, self.manifest)
            post, = [o for o in route["obstacles"][2:] if o["kind"] == "bypass"]
            self.assertEqual(post["side"], "right" if side == "left" else "either")
            post.update(side=side, reference_side="left")
            with self.assertRaises(ValueError):
                validate_obstacles(route, self.walk, self.manifest)
