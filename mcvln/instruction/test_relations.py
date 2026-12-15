"""Geometry extraction is independent of English templates and world saves."""
import unittest

from .events import build_scene_context, extract_events


def point(x, z):
    return [x, 5, z]


def junction(*exits):
    nodes = [dict(id="u", kind="intersection", world_pos=point(0, 0))]
    segments = []
    for i, xz in enumerate(exits):
        nodes.append(dict(id=str(i), world_pos=point(*xz)))
        segments.append(dict(id=str(i), from_node="u", to_node=str(i),
                             centerline=[point(*xz), point(0, 0)]))
    return dict(road_network=dict(nodes=nodes, segments=segments))


def at_node(manifest, entry=(-1, 0), exit=(1, 0), **options):
    path = [point(*entry), point(0, 0)]
    if exit:
        path.append(point(*exit))
    route = dict(path_world=path)
    if not exit:
        route["goal_anchor_id"] = "u"
    events = extract_events(route, manifest, **options)
    return next(e for e in events if e.type == ("JUNCTION" if exit else "ARRIVE"))


class RoadGeometryTests(unittest.TestCase):
    def test_reverse_centerlines_and_duplicate_directions_at_same_node(self):
        manifest = junction((-5, 0), (0, -5), (0, -3))
        event = at_node(manifest, exit=(0, -1))
        self.assertEqual(event.slots["junction_kind"], "bend")
        self.assertEqual(event.slots["direction"], "left")
        self.assertNotIn("side_road", event.slots)
        goal = at_node(manifest, exit=None)
        self.assertEqual(goal.slots["junction_kind"], "bend")
        self.assertEqual(goal.slots["goal_ref"], "the bend")
        legacy = at_node(manifest, exit=(0, -1), legacy=True)
        self.assertEqual(legacy.slots, dict(direction="left", junction_ref="the next intersection"))

    def test_alias_nodes_share_exits_without_counting_zero_length_links(self):
        manifest = junction((-5, 0), (0, -5), (0, 0), (5, 0), (0, 5))
        roads = manifest["road_network"]
        roads["segments"][-1]["from_node"] = "2"
        for exit in ((1, 0), None):
            slots = at_node(manifest, exit=exit).slots
            self.assertEqual(slots["junction_kind"], "crossroads")
            self.assertNotIn("side_road", slots)

    def test_straight_and_true_dead_end(self):
        manifest = junction((-5, 0), (5, 0))
        self.assertEqual(at_node(manifest).slots["junction_kind"], "straight")
        end = at_node(junction((-5, 0)), exit=None)
        self.assertEqual(end.metadata["goal_kind"], "road_endpoint")
        self.assertNotIn("junction_kind", end.slots)
        duplicate = at_node(junction((-5, 0), (-7, 0)), exit=None)
        self.assertEqual(duplicate.metadata["goal_kind"], "road_endpoint")

    def test_side_road_is_relative_and_requires_continuation(self):
        manifest = junction((-5, 0), (5, 0), (0, 6))
        for sign, side in ((1, "right"), (-1, "left")):
            for exit in ((sign, 0), None):
                slots = at_node(manifest, entry=(-sign, 0), exit=exit).slots
                self.assertEqual(slots["junction_kind"], "t_junction")
                self.assertEqual(slots["side_road"], side)
        self.assertNotIn("side_road", at_node(manifest, exit=(0, 1)).slots)
        self.assertNotIn("side_road", at_node(manifest, entry=(0, 1), exit=None).slots)

    def test_missing_or_skewed_road_does_not_turn_junction_into_bend(self):
        for extra in ("missing", "diagonal"):
            manifest = junction((-2, 0), (0, 2), (2, 2))
            if extra == "missing":
                manifest["road_network"]["nodes"].pop()
            event = at_node(manifest, exit=(0, 1))
            self.assertEqual(event.slots["junction_kind"], "junction")
            self.assertNotIn("side_road", event.slots)


class LandmarkTests(unittest.TestCase):
    def test_heading_relative_side_in_all_directions(self):
        for dx, dz in ((1, 0), (0, 1), (-1, 0), (0, -1)):
            route = dict(path_world=[point(dx*i, dz*i) for i in range(-4, 5)])
            farm = dict(instance_id="f", subcategory="farm", center=point(-dz*3, dx*3))
            manifest = dict(buildings=[farm])
            right = extract_events(route, manifest)[1]
            self.assertEqual(right.slots["side"], "right")
            route["path_world"].reverse()
            self.assertEqual(extract_events(route, manifest)[1].slots["side"], "left")
            self.assertNotIn("side", extract_events(route, manifest, legacy=True)[1].slots)

    def test_footprint_must_be_on_one_side_and_an_approach_alone_is_not_enough(self):
        route = dict(path_world=[point(i, 0) for i in range(-5, 6)])
        farm = dict(instance_id="f", footprint_xz=dict(min=[-4, 2], max=[4, 5]))
        self.assertEqual(extract_events(route, dict(buildings=[farm]))[1].slots["side"], "right")
        farm["footprint_xz"]["min"][1] = -1
        self.assertNotIn("side", extract_events(route, dict(buildings=[farm]))[1].slots)
        entrance = dict(id="door", role="virtual_front", approach_world_pos=point(0, 2))
        scene = build_scene_context(dict(buildings=[dict(instance_id="b", entrances=[entrance])]))
        self.assertNotIn("side", extract_events(route, scene)[1].slots)
        goal = dict(path_world=[point(0, 0), point(0, 1), point(0, 2)])
        self.assertEqual(extract_events(goal, scene)[-1].metadata["goal_kind"], "building")

    def test_corner_landmark_stays_at_turn_and_has_no_side(self):
        route = dict(path_world=[point(0, -2), point(0, -1)] + [point(x, 0) for x in range(7)],
                     anchor_ids=["a", "u", "b"], edge_distances=[2, 6])
        manifest = junction((0, -2), (6, 0))
        manifest["buildings"] = [dict(instance_id="f", subcategory="farm",
                                      footprint_xz=dict(min=[-5, 6], max=[5, 15]))]
        event, = [e for e in extract_events(route, manifest) if e.type == "PASS_BUILDING"]
        self.assertEqual(event.route_index, 2)
        self.assertEqual(event.metadata["edge_index"], 0)
        self.assertNotIn("side", event.slots)
