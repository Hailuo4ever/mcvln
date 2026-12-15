"""在特征锚点图上生成并验收完整长距离路线。"""

from collections import Counter, deque
from dataclasses import dataclass
import heapq
import json
from pathlib import Path
import random
from typing import Any

import numpy as np

from .anchors import Anchor, extract_and_validate_anchors
from .config import RouteConfig
from .road_graph import RoadEdge, RoadGraph, build_road_graph

if __package__ == "route_generation":
    from obstacle_labels import ObstacleIndex
    from route_batches import reserve_output
else:
    from ..obstacle_labels import ObstacleIndex
    from ..route_batches import reserve_output


Point = tuple[int, int]


@dataclass
class RouteGenerationResult:
    """批量路线生成结果。"""

    routes: list[dict]
    report: dict
    routes_path: Path
    report_path: Path


class _GridMap:
    """二维可通行地图的轻量查询接口。"""

    def __init__(self, grid: np.ndarray):
        self.grid = grid
        self.length, self.width = grid.shape

    def in_bounds(self, point: Point) -> bool:
        x, z = point
        return 0 <= x < self.width and 0 <= z < self.length

    def is_walkable(self, point: Point) -> bool:
        x, z = point
        return self.in_bounds(point) and bool(self.grid[z, x] == 1)


def _load_inputs(config: RouteConfig) -> tuple[_GridMap, dict]:
    """读取并检查可通行地图和世界语义清单。"""
    if not config.map_path.is_file():
        raise FileNotFoundError(f"Walkable map not found: {config.map_path}")

    if not config.manifest_path.is_file():
        raise FileNotFoundError(f"Manifest not found: {config.manifest_path}")

    with config.manifest_path.open("r", encoding="utf-8") as f:
        manifest = json.load(f)

    if not isinstance(manifest, dict):
        raise ValueError("manifest.json must contain a JSON object")

    if config.map_path.suffix == ".json":
        data = json.loads(config.map_path.read_text(encoding="utf-8"))
        world = manifest["world"]
        x, _, z = world["bounds"]["min"]
        width, _, length = world["bounds"]["size"]
        origin = [x, world["feet_y"], z]
        if (data["world_id"] != config.world_id or data["origin"] != origin
                or list(config.origin) != origin or config.feet_y != origin[1]):
            raise ValueError("walkable map world ID, origin or feet height mismatch")
        grid = np.asarray(data["grid"])
        if (grid.shape != (length, width)
                or (data["length"], data["width"]) != (length, width)):
            raise ValueError("walkable map dimensions disagree with the manifest")
    else:
        grid = np.load(config.map_path, allow_pickle=False)
    if grid.ndim != 2 or 0 in grid.shape:
        raise ValueError("walkable map must be a non-empty 2D array")
    if grid.dtype.kind not in "buif" or not np.all((grid == 0) | (grid == 1)):
        raise ValueError("walkable map must contain only 0 and 1")

    return _GridMap(grid.astype(np.uint8, copy=False)), manifest


def _edge_path(
    edge: RoadEdge,
    from_anchor_id: str,
    graph: RoadGraph,
) -> tuple[Point, ...] | None:
    """获取边的有向网格路径，并验证端点、距离和局部连续性。"""
    try:
        path = edge.path_from(from_anchor_id)
    except (AttributeError, ValueError):
        return None

    if len(path) < 2:
        return None

    start_anchor = graph.anchors.get(from_anchor_id)
    to_anchor = graph.anchors.get(edge.other(from_anchor_id))

    if start_anchor is None or to_anchor is None:
        return None

    if start_anchor.grid_pos is None or to_anchor.grid_pos is None:
        return None

    if path[0] != start_anchor.grid_pos or path[-1] != to_anchor.grid_pos:
        return None

    if edge.distance != len(path) - 1:
        return None

    if len(set(path)) != len(path):
        return None

    # 边的内部路径不能穿过其他锚点，否则锚点图会漏记实际经过的特征点。
    endpoint_ids = {from_anchor_id, edge.other(from_anchor_id)}
    interior = set(path[1:-1])
    for anchor_id, anchor in graph.anchors.items():
        if anchor_id not in endpoint_ids and anchor.grid_pos in interior:
            return None

    for a, b in zip(path, path[1:]):
        if abs(a[0] - b[0]) + abs(a[1] - b[1]) != 1:
            return None

    return path


# A junction may span several short road segments. Inspect actual moves,
# including bends *inside* edges, rather than counting anchors as turns.
_JUNCTION_SPAN = 16
_LOCAL_STEPS = 64
Turn = tuple[int, Point]


def _turns(points, offset: int = 0) -> list[Turn]:
    return [(i, b) for i, (a, b, c) in enumerate(zip(points, points[1:], points[2:]), offset + 1)
            if (b[0] - a[0], b[1] - a[1]) != (c[0] - b[0], c[1] - b[1])]


def _turn_issue(turns: list[Turn], gap: int) -> str | None:
    for i in range(1, len(turns)):
        if turns[i][0] - turns[i-1][0] < gap:
            return "turns_too_close"
        if i >= 2:
            xs, zs = zip(*(point for _, point in turns[i-2:i+1]))
            if max(xs) - min(xs) <= _JUNCTION_SPAN and max(zs) - min(zs) <= _JUNCTION_SPAN:
                return "too_many_junction_turns"
    return None


class _RoadIndex:
    """缓存物理合法的有向路径。局部绕行始终与未屏蔽已走路段的原图比较。"""

    def __init__(self, graph: RoadGraph, grid_map: _GridMap,
                 obstacles: ObstacleIndex | None = None, config: RouteConfig | None = None):
        self.obstacles = obstacles
        self.crossings = {}
        self.crossing_lengths = {}
        self.unavailable = set()
        self.adj = {key: [] for key in graph.anchors}
        for key in self.adj:
            for other, edge in graph.neighbors(key):
                if not edge.walkable or edge.distance < 1:
                    continue
                path = _edge_path(edge, key, graph)
                if not path or not all(grid_map.is_walkable(p) for p in path):
                    continue
                if obstacles and obstacles.centers:
                    # A connector can share a road ID without crossing its center.
                    ox, y, oz = config.origin
                    world = [[x + ox, y, z + oz] for x, z in path]
                    try:
                        sites = list(obstacles.edge_encounters(world, edge.road_segment_id))
                    except ValueError:
                        continue
                    if sites:
                        site, = sites  # The manifest allows one obstacle per segment.
                        arc = (key, other, edge.road_segment_id)
                        sides = obstacles.sides(site, *site["direction"])
                        if site["kind"] == "bypass" and not sides:
                            continue
                        # Distance bounds use both directions. Apply the requested
                        # side relative to the actual heading in the DFS.
                        if (sides and config.bypass_side in ("left", "right")
                                and config.bypass_side not in sides):
                            self.unavailable.add(arc)
                        else:
                            self.crossings[arc] = site["kind"]
                            shortest = self.crossing_lengths.get(edge.road_segment_id, edge.distance)
                            self.crossing_lengths[edge.road_segment_id] = min(shortest, edge.distance)
                self.adj[key].append((other, edge, path))
        self._bounds: dict[str, tuple[dict[str, int], dict[str, int]]] = {}

    def bounds(self, goal: str) -> tuple[dict[str, int], dict[str, int]]:
        """无向图上到指定锚点的最少步数与最少边数，作为 DFS 的乐观下界。"""
        if goal in self._bounds:
            return self._bounds[goal]
        distance = {goal: 0}
        heap = [(0, goal)]
        while heap:
            dist, current = heapq.heappop(heap)
            if dist != distance[current]:
                continue
            for neighbor, edge, _ in self.adj[current]:
                new_dist = dist + edge.distance
                if new_dist < distance.get(neighbor, float("inf")):
                    distance[neighbor] = new_dist
                    heapq.heappush(heap, (new_dist, neighbor))

        hops = {goal: 0}
        queue = deque([goal])
        while queue:
            current = queue.popleft()
            for neighbor, _, _ in self.adj[current]:
                if neighbor not in hops:
                    hops[neighbor] = hops[current] + 1
                    queue.append(neighbor)

        self._bounds[goal] = distance, hops
        return distance, hops

    def local_detour(self, visits: list[tuple[str, int]], end: str, step: int, limit: float) -> bool:
        """检查以新锚点结尾的每个局部子路径，不对长途任务施加全局最短路限制。"""
        distances, _ = self.bounds(end)
        for anchor, earlier in reversed(visits):
            length = step - earlier
            if length > _LOCAL_STEPS:
                break
            if length > limit * distances[anchor]:
                return True
        return False


def _search_anchor_path(
    graph: RoadGraph,
    grid_map: _GridMap,
    start: str,
    goal: str,
    config: RouteConfig,
    rng: random.Random,
    max_states: int,
    index: _RoadIndex | None = None,
) -> tuple[list[str], list[RoadEdge], list[tuple[Point, ...]]] | None:
    """通过随机 DFS + 反向最短距离剪枝寻找满足预算的锚点路径。"""
    start_pos = graph.anchors[start].grid_pos
    if start_pos is None or graph.anchors[goal].grid_pos is None:
        return None

    index = index or _RoadIndex(graph, grid_map)
    distances, hops = index.bounds(goal)
    if start not in distances or distances[start] > config.max_steps:
        return None
    normal = config.route_mode == "normal"
    detour_threshold = distances[start] * config.max_local_detour
    if not normal and config.max_steps <= detour_threshold:
        return None

    visits = [(start, 0)]
    path_edges: list[RoadEdge] = []
    edge_paths: list[tuple[Point, ...]] = []
    used_anchors = {start}
    used_grid = {start_pos}
    encountered = []
    shortest_crossing = min(index.crossing_lengths.values(), default=config.max_steps + 1)
    state_count = 0

    def dfs(current: str, used_steps: int, last_turns: list[Turn]):
        nonlocal state_count
        if state_count >= max_states:
            return None
        state_count += 1

        if current == goal:
            if (config.min_steps <= used_steps <= config.max_steps
                    and config.min_anchors <= len(visits) <= config.max_anchors
                    and len(encountered) >= config.min_obstacles
                    and all(kind in encountered for kind in config.required_obstacles)
                    and (normal or used_steps > detour_threshold)):
                return [key for key, _ in visits], list(path_edges), list(edge_paths)
            return None
        if len(visits) >= config.max_anchors:
            return None
        if config.min_obstacles or config.required_obstacles:
            # Optimistic lower bound: one remaining obstacle per edge.
            needed = max(config.min_obstacles - len(encountered),
                         sum(kind not in encountered for kind in config.required_obstacles))
            if (used_steps + needed * shortest_crossing > config.max_steps
                    or len(visits) + needed > config.max_anchors
                    or (config.max_obstacles is not None and len(encountered) + needed > config.max_obstacles)):
                return None

        options = []
        for next_id, edge, segment in index.adj[current]:
            if config.no_revisit_anchors and next_id in used_anchors:
                continue
            if config.no_revisit_grid and not used_grid.isdisjoint(segment[1:]):
                continue
            new_steps = used_steps + edge.distance
            if new_steps + distances[next_id] > config.max_steps:
                continue
            if len(visits) + 1 + hops[next_id] > config.max_anchors:
                continue
            kind = None
            if index.crossings or index.unavailable:
                arc = (current, next_id, edge.road_segment_id)
                if arc in index.unavailable:
                    continue
                kind = index.crossings.get(arc)
                if kind and config.max_obstacles is not None and len(encountered) >= config.max_obstacles:
                    continue

            turns = last_turns
            bends_here = False
            if normal:
                # Include the previous step so a bend at the joint is counted once.
                prefix = edge_paths[-1][-2:-1] if edge_paths else ()
                added = _turns(prefix + segment, used_steps - len(prefix))
                turns = last_turns + added
                if _turn_issue(turns, config.min_turn_gap):
                    continue
                if index.local_detour(visits, next_id, new_steps, config.max_local_detour):
                    continue
                bends_here = bool(added and added[0][0] == used_steps)
            options.append((bends_here, next_id, edge, segment, turns[-2:], kind))

        rng.shuffle(options)
        if normal and len(options) > 1 and rng.random() < 0.7:
            options.sort(key=lambda option: option[0])

        for _, next_id, edge, segment, turns, kind in options:
            visits.append((next_id, used_steps + edge.distance))
            path_edges.append(edge)
            edge_paths.append(segment)
            if config.no_revisit_anchors:
                used_anchors.add(next_id)
            if config.no_revisit_grid:
                used_grid.update(segment[1:])
            if kind:
                encountered.append(kind)
            result = dfs(next_id, used_steps + edge.distance, turns)
            if result is not None:
                return result
            if kind:
                encountered.pop()
            visits.pop()
            path_edges.pop()
            edge_paths.pop()
            if config.no_revisit_anchors:
                used_anchors.remove(next_id)
            if config.no_revisit_grid:
                used_grid.difference_update(segment[1:])
            if state_count >= max_states:
                break
        return None

    return dfs(start, 0, [])


def _expand_path(
    anchor_ids: list[str],
    edge_paths: list[tuple[Point, ...]],
) -> list[Point] | None:
    if not anchor_ids or len(anchor_ids) != len(edge_paths) + 1:
        return None

    path = []
    for i, segment in enumerate(edge_paths):
        if not segment:
            return None

        if segment[0] == segment[-1]:
            return None

        if i == 0:
            path.extend(segment)
        else:
            if path[-1] != segment[0]:
                return None
            path.extend(segment[1:])

    return path


def _validate_route(
    anchor_ids: list[str],
    path_grid: list[Point],
    graph: RoadGraph,
    grid_map: _GridMap,
    config: RouteConfig,
    index: _RoadIndex | None = None,
) -> str | None:
    if len(anchor_ids) < config.min_anchors or len(anchor_ids) > config.max_anchors:
        return "anchor_count_out_of_range"

    if len(path_grid) < 2:
        return "path_too_short"

    num_steps = len(path_grid) - 1
    if not config.min_steps <= num_steps <= config.max_steps:
        return "step_count_out_of_range"

    if config.no_revisit_anchors and len(anchor_ids) != len(set(anchor_ids)):
        return "repeated_anchor"

    if config.no_revisit_grid and len(path_grid) != len(set(path_grid)):
        return "repeated_grid_position"

    for point in path_grid:
        if not grid_map.in_bounds(point):
            return "grid_position_out_of_bounds"
        if not grid_map.is_walkable(point):
            return "grid_position_not_walkable"

    for a, b in zip(path_grid, path_grid[1:]):
        if abs(a[0] - b[0]) + abs(a[1] - b[1]) != 1:
            return "non_adjacent_grid_move"

    for anchor_id in anchor_ids:
        anchor = graph.anchors.get(anchor_id)
        if anchor is None or anchor.grid_pos is None:
            return "missing_anchor_position"

    # 检查锚点是否按序出现在完整轨迹中。
    index = index or _RoadIndex(graph, grid_map)
    visits = []
    cursor = 0
    for anchor_id in anchor_ids:
        target = graph.anchors[anchor_id].grid_pos
        while cursor < len(path_grid) and path_grid[cursor] != target:
            cursor += 1
        if cursor == len(path_grid):
            return "anchor_order_mismatch"
        if config.route_mode == "normal" and index.local_detour(
                visits, anchor_id, cursor, config.max_local_detour):
            return "excessive_local_detour"
        visits.append((anchor_id, cursor))
        cursor += 1

    if config.route_mode == "normal":
        return _turn_issue(_turns(path_grid), config.min_turn_gap)
    shortest, _ = index.bounds(anchor_ids[-1])
    if num_steps <= config.max_local_detour * shortest[anchor_ids[0]]:
        return "detour_too_short"
    return None


def _make_route_record(
    route_id: str,
    route_seed: int,
    anchor_ids: list[str],
    edges: list[RoadEdge],
    edge_paths: list[tuple[Point, ...]],
    graph: RoadGraph,
    grid_map: _GridMap,
    config: RouteConfig,
    index: _RoadIndex | None = None,
) -> tuple[dict | None, str | None]:
    path_grid = _expand_path(anchor_ids, edge_paths)
    if path_grid is None:
        return None, "path_expansion_failed"

    reason = _validate_route(anchor_ids, path_grid, graph, grid_map, config, index)
    if reason is not None:
        return None, reason

    ox, _, oz = config.origin
    path_world = [[x + ox, config.feet_y, z + oz] for x, z in path_grid]

    anchor_records = []
    for anchor_id in anchor_ids:
        anchor = graph.anchors[anchor_id]
        anchor_records.append({
            "anchor_id": anchor.anchor_id,
            "anchor_type": anchor.anchor_type,
            "source_id": anchor.source_id,
            "source_kind": anchor.source_kind,
            "world_pos": list(anchor.world_pos),
            "grid_pos": list(anchor.grid_pos),
        })

    route = {
        "route_id": route_id,
        "route_mode": config.route_mode,
        "world_id": config.world_id,
        "seed": route_seed,
        "start_anchor_id": anchor_ids[0],
        "goal_anchor_id": anchor_ids[-1],
        "anchor_ids": anchor_ids,
        "anchors": anchor_records,
        "road_segment_ids": [edge.road_segment_id for edge in edges],
        "edge_distances": [edge.distance for edge in edges],
        "path_grid": [list(point) for point in path_grid],
        "path_world": path_world,
        "num_steps": len(path_grid) - 1,
    }

    if index and index.obstacles:
        try:
            index.obstacles.annotate(route, config.bypass_side)
        except ValueError:
            return None, "invalid_obstacle_crossing"
    return route, None


def _generate_one_route(
    graph: RoadGraph,
    grid_map: _GridMap,
    config: RouteConfig,
    rng: random.Random,
    route_index: int,
    seen_routes: set[tuple],
    index: _RoadIndex,
) -> tuple[dict | None, Counter]:
    """随机采样起终点并搜索一条满足约束的完整路线。"""
    failures = Counter()
    anchor_ids = sorted(graph.anchors)

    if len(anchor_ids) < config.min_anchors:
        failures["not_enough_valid_anchors"] += 1
        return None, failures

    if not graph.edges:
        failures["empty_road_graph"] += 1
        return None, failures

    minimum = max(config.min_obstacles, len(config.required_obstacles))
    lengths = sorted(index.crossing_lengths.values())
    if (not set(config.required_obstacles).issubset(index.crossings.values())
            or minimum >= config.max_anchors
            or minimum * min(lengths, default=config.max_steps + 1) > config.max_steps
            or (config.no_revisit_grid
                and (minimum > len(lengths) or sum(lengths[:minimum]) > config.max_steps))):
        failures["obstacle_constraints_unavailable"] += 1
        return None, failures

    max_states = getattr(config, "max_search_states", 10000)

    for attempt in range(config.max_sampling_attempts):
        start, goal = rng.sample(anchor_ids, 2)
        route_seed = rng.randrange(0, 2**32)
        route_rng = random.Random(route_seed)

        search_result = _search_anchor_path(
            graph,
            grid_map,
            start,
            goal,
            config,
            route_rng,
            max_states,
            index,
        )

        if search_result is None:
            failures["no_feasible_anchor_path"] += 1
            continue

        route_anchor_ids, edges, edge_paths = search_result
        route, reason = _make_route_record(
            route_id=f"route_{route_index:06d}",
            route_seed=route_seed,
            anchor_ids=route_anchor_ids,
            edges=edges,
            edge_paths=edge_paths,
            graph=graph,
            grid_map=grid_map,
            config=config,
            index=index,
        )

        if reason is not None:
            failures[reason] += 1
            continue

        key = (
            tuple(route["anchor_ids"]),
            tuple(tuple(point) for point in route["path_grid"]),
        )
        if key in seen_routes:
            failures["duplicate_route"] += 1
            continue

        seen_routes.add(key)
        return route, failures

    if not failures:
        failures["sampling_failed"] += 1

    return None, failures


def generate_routes(config: RouteConfig) -> RouteGenerationResult:
    """读取地图和 manifest，构建锚点图并批量生成长路线。

    输出：
        默认在地图的 routes/batch_XXXXXX/ 下写入路线和报告。
        通过返回值的 routes_path、report_path 取得实际输出路径。
    """
    if not isinstance(config, RouteConfig):
        raise TypeError("config must be a RouteConfig")

    grid_map, manifest = _load_inputs(config)

    anchor_result = extract_and_validate_anchors(
        manifest=manifest,
        grid_map=grid_map,
        origin=config.origin,
        feet_y=config.feet_y,
    )

    obstacles = ObstacleIndex(manifest, {"grid": grid_map.grid, "origin": config.origin})
    if obstacles.centers:
        # Preserve the physical map. Path indices refer to the road centerline,
        # including one virtual point for each verified jump or bypass.
        grid_map = _GridMap(grid_map.grid.copy())
        ox, _, oz = config.origin
        for x, _, z in obstacles.centers:
            grid_map.grid[z - oz, x - ox] = 1

    graph = build_road_graph(
        manifest=manifest,
        anchors=anchor_result.anchors,
        grid_map=grid_map,
        origin=config.origin,
        feet_y=config.feet_y,
        max_connector_distance=getattr(config, "max_connector_distance", 3),
    )

    index = _RoadIndex(graph, grid_map, obstacles, config)
    rng = random.Random(config.seed)
    routes = []
    seen_routes: set[tuple] = set()
    failure_counts = Counter()

    for route_index in range(1, config.num_routes + 1):
        route, failures = _generate_one_route(
            graph=graph,
            grid_map=grid_map,
            config=config,
            rng=rng,
            route_index=route_index,
            seen_routes=seen_routes,
            index=index,
        )
        failure_counts.update(failures)

        if route is not None:
            routes.append(route)

    road_network = manifest.get("road_network", {})
    manifest_segments = road_network.get("segments", []) if isinstance(road_network, dict) else []
    if isinstance(manifest_segments, dict):
        road_segments_in_manifest = len(manifest_segments)
    elif isinstance(manifest_segments, list):
        road_segments_in_manifest = len(manifest_segments)
    else:
        road_segments_in_manifest = 0

    skipped = anchor_result.skipped_entrances + graph.skipped_entrances
    report = {
        "world_id": config.world_id,
        "seed": config.seed,
        "total_anchors": len(graph.anchors) + len(anchor_result.issues) + len(skipped),
        "valid_anchors": len(graph.anchors),
        "skipped_entrances": [
            {"anchor_id": item.anchor_id, "reason": item.reason} for item in skipped
        ],
        "anchor_issues": [
            {"anchor_id": issue.anchor_id, "reason": issue.reason}
            for issue in anchor_result.issues
        ],
        "road_segments_in_manifest": road_segments_in_manifest,
        "valid_graph_edges": len(graph.edges),
        "graph_issues_count": len(graph.issues),
        "road_graph_issues": [
            {"item_id": issue.item_id, "reason": issue.reason}
            for issue in graph.issues
        ],
        "route_mode": config.route_mode,
        "min_turn_gap": config.min_turn_gap,
        "max_local_detour": config.max_local_detour,
        "local_steps": _LOCAL_STEPS,
        "junction_span": _JUNCTION_SPAN,
        "requested_routes": config.num_routes,
        "generated_routes": len(routes),
        "failed_routes": config.num_routes - len(routes),
        "validation_passed": len(routes),
        "failure_reasons": dict(failure_counts),
    }
    if (obstacles.centers or config.min_obstacles or config.max_obstacles is not None
            or config.required_obstacles or config.bypass_side != "either"):
        report.update(min_obstacles=config.min_obstacles, max_obstacles=config.max_obstacles,
                      required_obstacles=list(config.required_obstacles), bypass_side=config.bypass_side,
                      obstacle_counts=[len(route.get("obstacles", [])) for route in routes])

    folder, managed = reserve_output(config.manifest_path.parent, config.output_dir)
    routes_path = folder / "routes.json"
    report_path = folder / "generation_report.json"

    routes_data = {
        "world_id": config.world_id,
        "seed": config.seed,
        "routes": routes,
    }

    with routes_path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(routes_data, f, ensure_ascii=False, indent=2)
        f.write("\n")

    with report_path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
        f.write("\n")

    if managed and not report["failed_routes"]:
        (folder / ".complete").touch(exist_ok=False)

    return RouteGenerationResult(
        routes=routes,
        report=report,
        routes_path=routes_path,
        report_path=report_path,
    )
