"""从完整路线提取 Instruction 导航事件（纯 Python，无文件读写）。

公开接口::

    context = build_scene_context(manifest)
    events = extract_events(route, context)
    records = [event.to_dict() for event in events]

也可以直接传 manifest，或用 anchors 传入路线模块已有的 Anchor 记录::

    events = extract_events(route, manifest, anchors=anchor_lookup)

第一版信任上游路线和场景数据，不做通行性、可见性或回放核验。
坐标使用 path_world 的 [x, y, z]；route_index 从 0 开始，path_span
为包含两端的区间。事件的英文名词短语放在 slots，完整句式由 language.py
生成；本模块不随机选模板。

输入约定：
* manifest.buildings：instance_id；entrances 中使用 entrance_id 或 id。
* manifest.road_network.nodes：node_id 或 id；kind/type；world_pos/position。
* segments：segment_id；from_node/to_node；可选 centerline、road_ref。
* 建筑称呼优先读取 building_ref、instruction_name、name_en，再使用清单的 subcategory。
* 动态锚点可由 anchors、route.anchors 或 route.anchor_visits 提供，字段
  为 anchor_id、source_id、anchor_type、world_pos 和可选 route_index。
  建筑入口还可提供 building_id、entrance_id。ID 不按字符串后缀猜测。
* 道路区间优先使用 segment_visits，其次按 road_segment_ids 和 edge_distances
  累计步数，旧路线可从道路端点与路径的对应关系推导区间。
* 可选建筑参考位置为 landmark_world_pos / center_world_pos / center；
  其次使用 bbox_xz 中心或主入口的 approach_world_pos。bbox_xz 四元素
  约定为 [min_x, min_z, max_x, max_z]，也支持两角点或同名键字典。

无法关联到具体对象的终点仍保留 ARRIVE(goal_kind='position')，不伪造
建筑槽位。语言层按 goal_kind 选择 templates.json 中对应的终点模板；
建筑入口、建筑本身和命名道路目标使用各自的表达。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field, is_dataclass
from itertools import accumulate
from math import atan2, degrees
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from .relations import junction_slots, landmark_side, road_exits


__all__ = [
    "NavigationEvent", "SceneContext", "build_scene_context", "extract_events"
]

Point2 = Tuple[float, float]
Point3 = Tuple[float, float, float]
Record = Mapping[str, Any]
Box2 = Tuple[float, float, float, float]
EPS = 1e-8
JUNCTION_KINDS = {"intersection", "junction", "spur_junction", "crossroads", "t_junction"}
ENDPOINT_KINDS = {"endpoint", "road_endpoint", "dead_end"}


@dataclass
class NavigationEvent:
    """一条有序导航事实；FOLLOW 的 route_index 为区间起点。"""

    event_id: str
    type: str
    route_index: int
    path_span: Tuple[int, int]
    world_pos: Point3
    slots: Dict[str, str] = field(default_factory=dict)
    source_ids: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        result = asdict(self)
        result["path_span"] = list(self.path_span)
        result["world_pos"] = list(self.world_pos)
        return result


@dataclass
class SceneContext:
    """同一世界可重复使用的场景索引。"""

    nodes: Dict[str, Dict[str, Any]]
    segments: Dict[str, Dict[str, Any]]
    buildings: Dict[str, Dict[str, Any]]
    entrances: Dict[str, List[Tuple[str, Dict[str, Any]]]]
    entrance_anchors: Dict[str, List[Tuple[str, Dict[str, Any]]]]
    building_entrances: Dict[str, List[Dict[str, Any]]]
    adjacency: Dict[str, Tuple[str, ...]]
    exits: Dict[str, frozenset] = field(default_factory=dict)


def _record(value: Any) -> Dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    return asdict(value) if is_dataclass(value) else dict(vars(value))


def _rows(values: Any) -> Iterable[Tuple[Optional[str], Dict[str, Any]]]:
    if isinstance(values, Mapping):
        for key, value in values.items():
            yield str(key), _record(value)
    else:
        for value in values or ():
            yield None, _record(value)


def _identifier(row: Record, names: Sequence[str], default: Optional[str] = None) -> Optional[str]:
    for name in names:
        if row.get(name) is not None:
            return str(row[name])
    return default


def _index(values: Any, names: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    result = {}
    for key, row in _rows(values):
        identifier = _identifier(row, names, key)
        if identifier is None:
            raise KeyError("Record needs an identifier: " + "/".join(names))
        result[identifier] = row
    return result


def _xz(value: Any) -> Point2:
    if isinstance(value, Mapping):
        return float(value["x"]), float(value["z"])
    return float(value[0]), float(value[2] if len(value) == 3 else value[1])


def _position(row: Record) -> Optional[Point2]:
    for key in ("world_pos", "position"):
        if row.get(key):
            return _xz(row[key])
    return None


def _kind(row: Record) -> str:
    return str(row.get("kind", row.get("node_type", row.get("type", "")))).lower()


def _reference(row: Record, key: str, default: str) -> str:
    if row.get(key):
        return str(row[key]).strip()
    name = row.get("instruction_name") or row.get("name_en")
    if not name:
        return default
    name = str(name).strip()
    if not name:
        return default
    return name if name.lower().startswith(("the ", "a ", "an ", "this ", "that ")) else "the " + name


def build_scene_context(manifest: Record) -> SceneContext:
    """建立建筑、入口和路网索引；同一地图只需调用一次。"""
    network = manifest.get("road_network") or {}
    nodes = _index(network.get("nodes", []), ("node_id", "id"))
    segments = _index(network.get("segments", []), ("segment_id", "id"))
    buildings = _index(manifest.get("buildings", []), ("instance_id", "building_id", "id"))
    entrances: Dict[str, List[Tuple[str, Dict[str, Any]]]] = defaultdict(list)
    entrance_anchors: Dict[str, List[Tuple[str, Dict[str, Any]]]] = defaultdict(list)
    building_entrances: Dict[str, List[Dict[str, Any]]] = {}
    adjacency: Dict[str, set] = defaultdict(set)

    for segment in segments.values():
        a, b = str(segment["from_node"]), str(segment["to_node"])
        adjacency[a].add(b)
        adjacency[b].add(a)

    for building_id, building in buildings.items():
        fallback = {
            "house": "the house", "farm": "the farm", "animal_pen": "the animal pen",
            "town_center": "the meeting point", "decoration": "the roadside decoration",
            "whole_ship": "the shipwreck", "portal": "the ruined portal",
        }.get(building.get("subcategory"), "the building")
        building["building_ref"] = _reference(building, "building_ref", fallback)
        items = []
        for key, entrance in _rows(building.get("entrances", [])):
            entrance_id = _identifier(entrance, ("entrance_id", "id"), key)
            if entrance_id is not None:
                entrance["entrance_id"] = entrance_id
            items.append(entrance)
            if entrance_id is not None:
                entrances[entrance_id].append((building_id, entrance))
            if entrance.get("anchor_id") is not None:
                entrance_anchors[str(entrance["anchor_id"])].append((building_id, entrance))
        building_entrances[building_id] = items

    return SceneContext(
        nodes=nodes, segments=segments, buildings=buildings,
        entrances=dict(entrances), entrance_anchors=dict(entrance_anchors),
        building_entrances=building_entrances,
        adjacency={key: tuple(sorted(value)) for key, value in adjacency.items()},
        exits=road_exits(
            {key: _position(node) for key, node in nodes.items()},
            ((str(s["from_node"]), str(s["to_node"]), [_xz(p) for p in s.get("centerline") or ()])
             for s in segments.values()),
        ),
    )


def _anchor_lookup(route: Record, anchors: Any) -> Dict[str, Dict[str, Any]]:
    lookup: Dict[str, Dict[str, Any]] = {}
    # 后面的访问记录可补充 route_index，同时保留已有来源与实际位置。
    for values in (anchors, route.get("anchors"), route.get("anchor_visits")):
        for key, row in _rows(values):
            anchor_id = _identifier(row, ("anchor_id", "id"), key)
            if anchor_id is not None:
                lookup.setdefault(anchor_id, {}).update(row)
    for name in ("start", "goal"):
        if isinstance(route.get(name + "_anchor"), Mapping):
            row = dict(route[name + "_anchor"])
            anchor_id = _identifier(row, ("anchor_id", "id"), route.get(name + "_anchor_id"))
            if anchor_id is not None:
                lookup.setdefault(str(anchor_id), {}).update(row)
    return lookup


def _entrance_position(entrance: Record) -> Optional[Point2]:
    value = entrance.get("approach_world_pos")
    return _xz(value) if value else None


def _is_building_anchor(anchor: Record) -> bool:
    kind = str(anchor.get("anchor_type", "")).lower()
    return kind in {"building", "building_entrance", "entrance"} or anchor.get("building_id") is not None


def _primary_entrance(scene: SceneContext, building_id: str, entrance_id: Optional[str] = None) -> Optional[Record]:
    building = scene.buildings[building_id]
    wanted = entrance_id if entrance_id is not None else building.get("primary_entrance_id")
    entries = scene.building_entrances[building_id]
    matches = [row for row in entries if str(row.get("entrance_id")) == str(wanted)] if wanted is not None else []
    if matches:
        return matches[0]
    return entries[0] if len(entries) == 1 else None


def _resolve_target(
    anchor_id: Optional[str], position: Point2, scene: SceneContext,
    anchors: Mapping[str, Record], explicit_building_id: Optional[str] = None,
) -> Dict[str, Any]:
    """使用显式来源或精确接近点关联目标，不拆分锚点 ID。"""
    anchor_id = str(anchor_id) if anchor_id is not None else None
    anchor = anchors.get(anchor_id, {})
    source_id = str(anchor["source_id"]) if anchor.get("source_id") is not None else None
    anchor_type = str(anchor.get("anchor_type", "")).lower()
    building_id = explicit_building_id or anchor.get("building_id")
    road_source = source_id in scene.nodes and not _is_building_anchor(anchor)
    if road_source and building_id is None:
        return {"node_id": source_id}
    if building_id is None and source_id in scene.buildings:
        building_id = source_id
    if building_id is not None:
        building_id = str(building_id)
        entrance = _primary_entrance(scene, building_id, anchor.get("entrance_id"))
        if anchor.get("entrance_id") is None:
            matches = [row for row in scene.building_entrances[building_id]
                       if _entrance_position(row) == position]
            if len(matches) == 1:
                entrance = matches[0]
        is_entrance = anchor_type in {"building_entrance", "entrance"} or anchor.get("entrance_id") is not None
        is_entrance = is_entrance or (entrance is not None and _entrance_position(entrance) == position)
        return {
            "building_id": building_id, "entrance": entrance if is_entrance else None,
            "goal_kind": "building_entrance" if is_entrance else "building",
        }

    # 显式入口引用或 entrance.anchor_id 才能跨过坐标偏移建立关联。
    candidates = []
    if anchor.get("entrance_id") is not None:
        candidates.append(scene.entrances.get(str(anchor["entrance_id"]), []))
    candidates.append(scene.entrance_anchors.get(anchor_id, []))
    for entries in candidates:
        matches = entries if len(entries) == 1 else [item for item in entries if _entrance_position(item[1]) == position]
        if len(matches) == 1:
            return {"building_id": matches[0][0], "entrance": matches[0][1], "goal_kind": "building_entrance"}
    if anchor_id in scene.nodes and not _is_building_anchor(anchor):
        return {"node_id": anchor_id}

    # 局部 entrance_id 与道路/锚点 ID 不共享命名空间。无绑定时只用精确位置。
    entries = [
        (building_id, entrance)
        for building_id in sorted(scene.building_entrances)
        for entrance in scene.building_entrances[building_id]
        if _entrance_position(entrance) == position
    ]
    if len(entries) == 1:
        return {"building_id": entries[0][0], "entrance": entries[0][1], "goal_kind": "building_entrance"}
    nodes = [node_id for node_id, node in scene.nodes.items() if _position(node) == position]
    return {"node_id": nodes[0]} if len(nodes) == 1 else {}


def _node_visits(
    route: Record, path: Sequence[Point3], scene: SceneContext, anchors: Mapping[str, Record]
) -> Dict[str, List[int]]:
    positions: Dict[Point2, List[int]] = defaultdict(list)
    for index, point in enumerate(path):
        positions[_xz(point)].append(index)
    visits: Dict[str, List[int]] = defaultdict(list)
    overridden = set()
    selected = set(str(value) for value in route.get("anchor_ids", []))
    for anchor_id, anchor in anchors.items():
        if selected and anchor_id not in selected and "route_index" not in anchor:
            continue
        source_id = anchor.get("source_id", anchor_id)
        node_id = str(source_id)
        if node_id not in scene.nodes or _is_building_anchor(anchor):
            continue
        if "route_index" in anchor:
            indices = [int(anchor["route_index"])]
        else:
            point = _position(anchor)
            indices = positions.get(point, []) if point is not None else []
        if indices:
            visits[node_id].extend(indices)
            overridden.add(node_id)
    # 显式道路区间也能定位共享路口，适用于实际轨迹不踩中心点的情况。
    segment_visits = route.get("segment_visits") or []
    for previous, current in zip(segment_visits, segment_visits[1:]):
        if previous["end_index"] != current["start_index"]:
            continue
        a = scene.segments.get(str(previous["road_segment_id"]))
        b = scene.segments.get(str(current["road_segment_id"]))
        if a is None or b is None:
            continue
        common = {str(a["from_node"]), str(a["to_node"])} & {str(b["from_node"]), str(b["to_node"])}
        if len(common) == 1:
            node_id = next(iter(common))
            if node_id in scene.nodes:
                visits[node_id].append(int(current["start_index"]))
                overridden.add(node_id)
    for node_id, node in scene.nodes.items():
        if node_id not in overridden:
            point = _position(node)
            if point is not None:
                visits[node_id].extend(positions.get(point, []))
    return {key: sorted(set(value)) for key, value in visits.items()}


def _edge_ends(route: Record, path: Sequence[Point3], lookup: Mapping[str, Record]) -> List[int]:
    """按访问顺序定位相邻锚点。道路名称、沿途建筑和语言模板都不决定分段。"""
    ids = route.get("anchor_ids") or []
    if "edge_distances" in route:
        distances = route["edge_distances"]
        if any(type(d) is not int or d < 1 for d in distances):
            raise ValueError("edge_distances must contain positive step counts")
        if ids and len(ids) != len(distances) + 1:
            raise ValueError("edge_distances must have one entry per adjacent anchor pair")
        ends = list(accumulate(distances))
        if sum(distances) != len(path) - 1:
            raise ValueError("edge_distances do not cover path_world")
        return ends
    if len(ids) < 2:
        return []
    # 旧路线可能只给出有序锚点和路径。按路径顺序查找，避免回访时选到第一次经过的位置。
    ends = []
    prev = 0
    for anchor_id in ids[1:-1]:
        anchor = lookup.get(str(anchor_id), {})
        index = anchor.get("route_index")
        if index is None:
            pos = _position(anchor)
            index = next((i for i in range(prev + 1, len(path) - 1) if _xz(path[i]) == pos), None)
        if type(index) is not int or not prev < index < len(path) - 1:
            raise ValueError(f"Cannot locate intermediate anchor {anchor_id!r} in path order")
        ends.append(index)
        prev = index
    return ends + [len(path) - 1]


def _road_spans(route: Record, visits: Mapping[str, Sequence[int]], scene: SceneContext,
                edge_ends: Sequence[int]) -> List[Tuple[int, int, str]]:
    explicit = route.get("segment_visits")
    if explicit:
        return sorted(
            (int(row["start_index"]), int(row["end_index"]), str(row["road_segment_id"]))
            for row in explicit
        )
    spans = []
    cursor = 0
    if "edge_distances" in route and "road_segment_ids" in route:
        segments = route["road_segment_ids"]
        if len(edge_ends) != len(segments):
            raise ValueError("edge_distances must contain one positive step count per road segment")
        for segment_id, end in zip(segments, edge_ends):
            spans.append((cursor, end, str(segment_id)))
            cursor = end
        return spans
    for segment_id in route.get("road_segment_ids", []):
        segment_id = str(segment_id)
        segment = scene.segments.get(segment_id)
        if segment is None:
            continue
        a, b = str(segment["from_node"]), str(segment["to_node"])
        candidates = [
            (min(i, j), max(i, j)) for i in visits.get(a, []) for j in visits.get(b, [])
            if i != j and min(i, j) >= cursor
        ]
        if candidates:
            start, end = min(candidates)
            spans.append((start, end, segment_id))
            cursor = end
    return spans


def _sub(a: Point2, b: Point2) -> Point2:
    return a[0] - b[0], a[1] - b[1]


def _dot(a: Point2, b: Point2) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _road_heading(
    scene: SceneContext, segment_id: Optional[str], node_id: str,
    incoming: bool, junction_position: Point2,
) -> Optional[Point2]:
    if segment_id is None:
        return None
    segment = scene.segments.get(segment_id)
    if segment is None or node_id not in {str(segment["from_node"]), str(segment["to_node"])}:
        return None
    line = [_xz(point) for point in (segment.get("centerline") or [])]
    if len(line) < 2:
        return None
    position = _position(scene.nodes[node_id]) or junction_position
    first, last = _sub(line[0], position), _sub(line[-1], position)
    first_distance, last_distance = _dot(first, first), _dot(last, last)
    if abs(first_distance - last_distance) <= EPS:
        return None
    ordered = line if first_distance < last_distance else line[::-1]
    # 根据路口位置确定中心线朝向，原数组可以正向或反向存储。
    for point in ordered[1:]:
        outward = _sub(point, ordered[0])
        if _dot(outward, outward) > EPS:
            return (-outward[0], -outward[1]) if incoming else outward
    return None


def _junction_events(
    path: Sequence[Point3], scene: SceneContext, visits: Mapping[str, Sequence[int]],
    spans: Sequence[Tuple[int, int, str]], heading_window: int, straight_angle: float,
    legacy: bool,
) -> List[NavigationEvent]:
    by_index: Dict[int, List[str]] = defaultdict(list)
    for node_id, indices in visits.items():
        node = scene.nodes[node_id]
        exits = () if legacy else scene.exits.get(node_id, ())
        # A bend may carry a plain connection label in an older graph.
        bend = len(exits) == 2 and len({abs(dx) for dx, _ in exits}) == 2
        if (_kind(node) in JUNCTION_KINDS or len(scene.adjacency.get(node_id, ())) >= 3
                or len(exits) >= 3 or bend):
            for index in indices:
                if 0 < index < len(path) - 1:
                    by_index[index].append(node_id)
    boundaries = [0] + sorted(by_index) + [len(path) - 1]
    events = []
    for order, index in enumerate(boundaries[1:-1], 1):
        node_ids = sorted(by_index[index], key=lambda node_id: (-len(scene.adjacency.get(node_id, ())), node_id))
        node_id = node_ids[0]
        incoming = [span for span in spans if span[0] < index <= span[1]]
        outgoing = [span for span in spans if span[0] <= index < span[1]]
        incoming_id = max(incoming)[2] if incoming else None
        outgoing_id = min(outgoing)[2] if outgoing else None
        before = max(boundaries[order - 1], index - heading_window)
        after = min(boundaries[order + 1], index + heading_window)
        exits = () if legacy else scene.exits.get(node_id, ())
        if exits:
            before, after = index - 1, index + 1
        a = _road_heading(scene, incoming_id, node_id, True, _xz(path[index])) or _sub(_xz(path[index]), _xz(path[before]))
        b = _road_heading(scene, outgoing_id, node_id, False, _xz(path[index])) or _sub(_xz(path[after]), _xz(path[index]))
        angle = degrees(atan2(a[0] * b[1] - a[1] * b[0], _dot(a, b)))
        direction = "straight" if abs(angle) <= straight_angle else "right" if angle > 0 else "left"
        source_ids: Dict[str, Any] = {"node_id": node_id, "node_ids": node_ids}
        if incoming_id is not None:
            source_ids["incoming_segment_id"] = incoming_id
        if outgoing_id is not None:
            source_ids["outgoing_segment_id"] = outgoing_id
        slots = {"direction": direction,
                 "junction_ref": _reference(scene.nodes[node_id], "junction_ref", "the next intersection")}
        if not legacy:
            slots.update(junction_slots(exits, a, b) or {"junction_kind": "junction"})
        events.append(NavigationEvent(
            "", "JUNCTION", index, (index, index), path[index],
            slots, source_ids, {"turn_angle_degrees": angle},
        ))
    return events


def _box(value: Any) -> Box2:
    if isinstance(value, Mapping):
        if "min_x" in value:
            return tuple(float(value[key]) for key in ("min_x", "min_z", "max_x", "max_z"))
        low, high = _xz(value["min"]), _xz(value["max"])
    elif len(value) == 4:
        return tuple(float(item) for item in value)
    else:
        low, high = _xz(value[0]), _xz(value[1])
    return low[0], low[1], high[0], high[1]


def _building_geometry(building_id: str, scene: SceneContext) -> Tuple[Optional[Point2], Optional[Box2]]:
    building = scene.buildings[building_id]
    footprint = building.get("footprint_xz") or building.get("bbox_xz")
    box = _box(footprint) if footprint else None
    for name in ("landmark_world_pos", "center_world_pos", "center"):
        if building.get(name):
            return _xz(building[name]), box
    if box is not None:
        return ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), box
    entrance = _primary_entrance(scene, building_id)
    if entrance is not None:
        return _entrance_position(entrance), None
    if building.get("approach_world_pos"):
        return _xz(building["approach_world_pos"]), None
    return None, None


def _pass_events(
    path: Sequence[Point3], scene: SceneContext, excluded: set,
    pass_distance: float, heading_window: int, legacy: bool,
) -> List[NavigationEvent]:
    events = []
    for building_id in sorted(scene.buildings):
        if building_id in excluded:
            continue
        center, box = _building_geometry(building_id, scene)
        if center is None:
            continue
        candidates = []
        for index in range(1, len(path) - 1):
            point = _xz(path[index])
            offset = _sub(center, point)
            if box is None:
                distance2 = _dot(offset, offset)
            else:
                dx = max(box[0] - point[0], 0.0, point[0] - box[2])
                dz = max(box[1] - point[1], 0.0, point[1] - box[3])
                distance2 = dx * dx + dz * dz
            if distance2 > pass_distance * pass_distance:
                continue
            if legacy:
                before = _xz(path[max(0, index - heading_window)])
                after = _xz(path[min(len(path) - 1, index + heading_window)])
                incoming = outgoing = _sub(after, before)
            else:
                # 两侧分别取切向。跨弯道取平均会把路口旁的地标移到另一条街的区间。
                before, after = _xz(path[index - 1]), _xz(path[index + 1])
                incoming, outgoing = _sub(point, before), _sub(after, point)
            if _dot(_sub(center, before), incoming) > EPS and _dot(_sub(center, after), outgoing) < -EPS:
                candidates.append((_dot(offset, offset), index))
        if candidates:
            _, index = min(candidates)
            building = scene.buildings[building_id]
            slots = {"building_ref": _reference(building, "building_ref", "the building")}
            # An entrance approach alone locates the road, not the building.
            explicit_center = any(building.get(k) for k in ("landmark_world_pos", "center_world_pos", "center"))
            if not legacy and (box is not None or explicit_center):
                side = landmark_side(_xz(path[index - 1]), _xz(path[index]), _xz(path[index + 1]), center, box)
                if side:
                    slots["side"] = side
            events.append(NavigationEvent(
                "", "PASS_BUILDING", index, (index, index), path[index],
                slots, {"building_id": building_id},
            ))
    return events


def _arrival(route: Record, path: Sequence[Point3], target: Record, scene: SceneContext,
             legacy: bool) -> NavigationEvent:
    source_ids = {}
    if route.get("goal_anchor_id") is not None:
        source_ids["goal_anchor_id"] = str(route["goal_anchor_id"])
    slots = {}
    goal_kind = "position"
    if target.get("building_id") is not None:
        building_id = target["building_id"]
        source_ids["building_id"] = building_id
        entrance = target.get("entrance")
        if entrance is not None and entrance.get("entrance_id") is not None:
            source_ids["entrance_id"] = str(entrance["entrance_id"])
        slots["building_ref"] = _reference(scene.buildings[building_id], "building_ref", "the building")
        goal_kind = target.get("goal_kind", "building")
        if entrance and (entrance.get("role") == "street_connection"
                         or (not legacy and entrance.get("role") == "virtual_front")):
            goal_kind = "building"
    elif target.get("node_id") is not None:
        node_id = target["node_id"]
        node = scene.nodes[node_id]
        source_ids["node_id"] = node_id
        kind = _kind(node)
        exits = () if legacy else scene.exits.get(node_id, ())
        if exits and len(path) >= 2:
            slots.update(junction_slots(exits, _sub(_xz(path[-1]), _xz(path[-2]))))
        if "junction_kind" in slots:
            shape = slots["junction_kind"]
            goal_kind = "road_node" if shape == "straight" else "junction"
            fallback = {"bend": "the bend", "straight": "the end of this stretch"}.get(shape, "the intersection")
        elif len(exits) == 1 or kind in ENDPOINT_KINDS or len(scene.adjacency.get(node_id, ())) == 1:
            goal_kind, fallback = "road_endpoint", "the end of the road"
        elif kind in JUNCTION_KINDS or len(scene.adjacency.get(node_id, ())) >= 3:
            goal_kind, fallback = "junction", "the intersection"
            if not legacy:
                slots["junction_kind"] = "junction"
        else:
            goal_kind, fallback = "road_node", ""
        goal_ref = _reference(node, "goal_ref", fallback)
        if goal_ref:
            slots["goal_ref"] = goal_ref
    index = len(path) - 1
    return NavigationEvent("", "ARRIVE", index, (index, index), path[index], slots, source_ids, {"goal_kind": goal_kind})


def _follow_events(
    start: int, end: int, path: Sequence[Point3], spans: Sequence[Tuple[int, int, str]], scene: SceneContext,
) -> List[NavigationEvent]:
    if start == end:
        return []
    cuts = sorted({start, end} | {i for a, b, _ in spans for i in (a, b) if start < i < end})
    events: List[NavigationEvent] = []
    for a, b in zip(cuts, cuts[1:]):
        covered = [span for span in spans if span[0] <= a and b <= span[1]]
        segment_ids = list(dict.fromkeys(span[2] for span in covered))
        road_ref = _reference(scene.segments.get(segment_ids[0], {}), "road_ref", "the road") if segment_ids else "the road"
        if events and events[-1].slots["road_ref"] == road_ref:
            event = events[-1]
            event.path_span = (event.path_span[0], b)
            ids = event.source_ids["road_segment_ids"]
            ids.extend(segment_id for segment_id in segment_ids if segment_id not in ids)
        else:
            events.append(NavigationEvent(
                "", "FOLLOW", a, (a, b), path[a], {"road_ref": road_ref},
                {"road_segment_ids": segment_ids}, {"position": "start" if a == 0 else "continue"},
            ))
    return events


def extract_events(
    route: Record,
    manifest_or_context: Union[Record, SceneContext],
    *,
    anchors: Any = None,
    include_pass_buildings: bool = True,
    pass_distance: float = 6.0,
    heading_window: int = 3,
    straight_angle: float = 30.0,
    legacy: bool = False,
) -> List[NavigationEvent]:
    """提取单条完整路线的事件，输入数据保持不变。

    pass_distance 单位为方块，表示参照点或建筑轮廓到路线的距离阈值。
    heading_window 是路径切向量的采样窗口；有道路中心线时，路口转向
    优先用对应道路在路口的切向量。straight_angle 单位为度。
    这些参数控制事件生成规则，不执行输入正确性或可见性核验。
    legacy=True 仅用于原版指令的复验，按 v1 的分类和字段复现事件。

    点事件按路径下标排序；同一下标先 JUNCTION，再按建筑 ID 排列
    PASS_BUILDING，最后 ARRIVE。FOLLOW 填充点事件之间的行走区间。
    起点与终点建筑不生成 PASS；每栋沿途建筑最多生成一次 PASS。
    """
    scene = manifest_or_context if isinstance(manifest_or_context, SceneContext) else build_scene_context(manifest_or_context)
    path = [tuple(float(value) for value in point) for point in route["path_world"]]
    lookup = _anchor_lookup(route, anchors)
    visits = _node_visits(route, path, scene, lookup)
    edge_ends = _edge_ends(route, path, lookup)
    spans = _road_spans(route, visits, scene, edge_ends)
    start = _resolve_target(route.get("start_anchor_id"), _xz(path[0]), scene, lookup, route.get("start_building_id"))
    goal = _resolve_target(route.get("goal_anchor_id"), _xz(path[-1]), scene, lookup, route.get("goal_building_id"))

    marks = _junction_events(path, scene, visits, spans, heading_window, straight_angle, legacy)
    if include_pass_buildings:
        excluded = {target["building_id"] for target in (start, goal) if target.get("building_id") is not None}
        marks.extend(_pass_events(path, scene, excluded, pass_distance, heading_window, legacy))
    marks.append(_arrival(route, path, goal, scene, legacy))
    priority = {"JUNCTION": 0, "PASS_BUILDING": 1, "ARRIVE": 2}
    marks.sort(key=lambda event: (event.route_index, priority[event.type], str(event.source_ids.get("building_id", ""))))

    events = []
    cursor = 0
    mark_index = 0
    for edge_index, end in enumerate(edge_ends or [len(path) - 1]):
        first = len(events)
        # 终点上的转向和建筑都归入到达该点的这一段，下一段从新的 FOLLOW 开始。
        while mark_index < len(marks) and marks[mark_index].route_index <= end:
            mark = marks[mark_index]
            events.extend(_follow_events(cursor, mark.route_index, path, spans, scene))
            events.append(mark)
            cursor = mark.route_index
            mark_index += 1
        events.extend(_follow_events(cursor, end, path, spans, scene))
        cursor = end
        if edge_ends:
            for event in events[first:]:
                event.metadata["edge_index"] = edge_index
    for index, event in enumerate(events, 1):
        event.event_id = "event_{:04d}".format(index)
    return events
