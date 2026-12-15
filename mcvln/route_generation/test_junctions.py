"""Regression cases for junction geometry and deliberate detours."""

import random
import unittest

import numpy as np

from .anchors import Anchor
from .config import RouteConfig
from .long_route import _GridMap, _search_anchor_path, _turn_issue, _turns, _validate_route
from .road_graph import RoadEdge, RoadGraph


def config(**options):
    return RouteConfig("grid.npy", "manifest.json", (0, 5, 0), "test", 5,
                       min_steps=1, max_steps=100, min_anchors=2, **options)


def line(a, b):
    x, z = a
    u, v = b
    n = abs(x-u) + abs(z-v)
    return tuple((x + i*((u-x)//n), z + i*((v-z)//n)) for i in range(n+1))


def graph_for(points, shortcut=False):
    nodes = {str(i): Anchor(str(i), "road", (x, 5, z), str(i), "road",
                            grid_pos=(x, z), valid=True)
             for i, (x, z) in enumerate(points)}
    pairs = [(i, i+1) for i in range(len(points)-1)]
    if shortcut:
        pairs.append((0, len(points)-1))
    edges = []
    for i, j in pairs:
        path = line(points[i], points[j])
        edges.append(RoadEdge(str(i), str(j), f"s{i}_{j}", len(path)-1, path))
    return RoadGraph(nodes, edges)


class JunctionTests(unittest.TestCase):
    def setUp(self):
        self.grid = _GridMap(np.ones((50, 50), dtype=np.uint8))

    def search(self, graph, **options):
        return _search_anchor_path(graph, self.grid, "0", str(len(graph.anchors)-1),
                                   config(**options), random.Random(7), 100)

    def test_joint_turns_count_across_short_straight_edges(self):
        for gap in (7, 8):
            graph = graph_for([(1, 1), (2, 1), (2, 3), (2, gap+1), (5, gap+1)])
            self.assertEqual(self.search(graph) is not None, gap == 8)
            self.assertIsNotNone(self.search(graph, min_turn_gap=7))

    def test_internal_bend_next_to_joint(self):
        graph = graph_for([(2, 1), (5, 6), (5, 12)])
        path = line((2, 1), (2, 6)) + line((2, 6), (5, 6))[1:]
        graph.edges[0] = RoadEdge("0", "1", "bent", len(path)-1, path)
        graph.rebuild_adjacency()
        self.assertIsNone(self.search(graph))

    def test_cluster_even_when_turns_are_eight_apart(self):
        graph = graph_for([(1, 1), (2, 1), (2, 9), (10, 9), (10, 11)])
        self.assertIsNone(self.search(graph))
        self.assertIsNotNone(self.search(graph_for([(1, 1), (2, 1), (2, 18), (10, 18), (10, 21)])))

    def test_windmill_s_bend(self):
        points = [(12, 5), (9, 5), (9, 1), (5, 1), (5, 9), (1, 9), (1, 5), (0, 5)]
        graph = graph_for(points)
        path = [points[0]]
        for edge in graph.edges:
            path.extend(edge.path_grid[1:])
        turns = _turns(path)
        self.assertEqual(len(turns), 6)
        self.assertEqual(_turn_issue(turns, 8), "turns_too_close")
        self.assertIsNone(self.search(graph))
        self.assertIsNotNone(self.search(graph_for([(12, 5), (5, 5), (0, 5)])))

    def test_local_ratio_at_threshold_and_explicit_detour(self):
        for depth in (3, 4):
            graph = graph_for([(2, 2), (2, 2+depth), (22, 2+depth), (22, 2)], shortcut=True)
            path = [(2, 2)]
            for edge in graph.edges[:3]:
                path.extend(edge.path_grid[1:])
            issue = _validate_route(list(graph.anchors), path, graph, self.grid, config())
            self.assertEqual(issue, None if depth == 3 else "excessive_local_detour")
            detour = self.search(graph, route_mode="detour")
            self.assertEqual(detour is not None, depth == 4)
            if depth == 4:
                self.assertEqual(self.search(graph)[0], ["0", "3"])
                self.assertEqual(detour[0], ["0", "1", "2", "3"])

    def test_inaccessible_shortcut_cannot_force_a_detour(self):
        graph = graph_for([(2, 2), (2, 6), (22, 6), (22, 2)], shortcut=True)
        self.grid.grid[2, 10] = 0
        self.assertEqual(self.search(graph)[0], ["0", "1", "2", "3"])
        self.assertIsNone(self.search(graph, route_mode="detour"))

    def test_config_validation(self):
        for options in (dict(min_turn_gap=0), dict(route_mode="other"),
                        dict(max_local_detour=.99), dict(max_local_detour=float("nan"))):
            with self.subTest(options=options), self.assertRaises(ValueError):
                config(**options)
