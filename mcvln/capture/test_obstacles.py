"""Geometry, controller and evidence required for a physical obstacle passage."""
from unittest import TestCase

from . import CaptureConfig, Pose, RouteFollower
from .obstacles import check_crossings, motion_targets, relative
from ..obstacle_labels import mirror_obstacles


def site(dx, dz, side):
    return dict(center=[-5, 5, 4], path_index=10, obstacle_id="obs_001",
                direction=[dx, dz], side=side, reference_side=side,
                kind="bypass" if side else "jump")


def line(dx, dz):
    return [[-5+i*dx, 5, 4+i*dz] for i in range(-10, 11)]


class ControllerTests(TestCase):
    def test_lanes_in_all_headings_and_reverse(self):
        for dx, dz in [(0, 1), (0, -1), (1, 0), (-1, 0)]:
            for side, expected in [("left", -1), ("right", 1)]:
                with self.subTest(heading=(dx, dz), side=side):
                    path = line(dx, dz)
                    labels = mirror_obstacles([site(dx, dz, side)], 20)
                    targets, jumps = motion_targets(path + path[-2::-1], labels)
                    self.assertEqual(targets, targets[::-1])
                    self.assertEqual(targets[:5], tuple(path[:5]))
                    self.assertFalse(jumps)
                    self.assertEqual(relative(labels[0], targets[10])[1], expected)
                    self.assertEqual(relative(labels[1], targets[30])[1], -expected)

    def test_jump_once_and_align_by_semantic_index(self):
        config = CaptureConfig(map_dir=".")
        path = line(1, 0)
        ob = site(1, 0, None)
        follower = RouteFollower(path, config, [ob])
        actions = []
        for i, (x, y, z) in enumerate(follower.path_world):
            height = 1.2 if 10 <= i <= 11 else 0
            decision = follower.update(Pose(x, y+height, z, -90, 0), i)
            actions.append(decision.action.get("jump", 0))
        self.assertTrue(follower.done)
        self.assertEqual(sum(actions), 1)
        self.assertEqual(actions[9], 1)
        aligned = follower.alignment([], len(path))["route_points"]
        self.assertEqual(aligned[10]["world_pos"], path[10])
        self.assertEqual(aligned[10]["motion_target"], [-5, 5, 4.5])
        self.assertNotIn("motion_target", aligned[0])

    def test_wrong_lane_is_never_accepted_for_expert(self):
        route = dict(obstacles=[site(1, 0, "left")])
        poses = [(-4.5 + i/5, 5, 5.5) for i in range(-10, 11)]
        actions = [0] * (len(poses)-1)
        for expert, hinted, ok in [(True, False, False), (False, False, True), (False, True, False)]:
            result, = check_crossings(route, poses, actions, hinted=hinted, expert=expert)
            self.assertEqual(result["actual_side"], "right")
            self.assertEqual(result["passed"], ok)

    def test_teleport_off_road_and_running_into_post_do_not_count(self):
        route = dict(obstacles=[site(1, 0, "right")])
        for z, step in [(5.5, 10), (6.5, 1), (4.5, 1)]:
            poses = [(-4.5 + i/5, 5, z) for i in range(-10, 11, step)]
            result, = check_crossings(route, poses, [0]*(len(poses)-1), hinted=False)
            self.assertFalse(result["crossed"])
