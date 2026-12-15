"""用真实位姿顺序跟随原始路线，并记录路点与采集帧的对应关系。

控制器只处理当前相邻目标，不按全局最近点跳段。先将 yaw 对准目标方向，
再发送 forward；pitch 始终朝 config.initial_pitch 做限幅修正。所有角度以
度计，camera 为 [delta_pitch, delta_yaw]，采用 Minecraft yaw 约定。

arrival_frame 是首次观察到到达或沿当前线段越过路点的帧。
departure_frame 是到达后首次发送下一段 forward 动作的输入观测帧；该帧仍
属于节点的转向区间。连续重合点共享下一非零段的 departure。一次推进跨过
多个不同路点时，没有在该点发出动作的 departure 保持 None，不补造动作。

FollowDecision.to_dict() 只返回进度字段。action 通过属性读取，由后端执行；
实际执行动作应使用后端回传值记录。最大步数与停滞终止由 runner 管理。
"""

from __future__ import annotations

from dataclasses import dataclass
from math import atan2, degrees, hypot, sqrt
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .config import CaptureConfig
from .models import Pose
from .obstacles import motion_targets, relative


__all__ = ["FollowDecision", "RouteFollower"]

Point3 = Tuple[float, float, float]
_EPS = 1e-9


def _wrap_yaw(angle: float) -> float:
    return (angle + 180.0) % 360.0 - 180.0


def _clamp(value: float, limit: float) -> float:
    return max(-limit, min(limit, value))


def _same_point(a: Point3, b: Point3) -> bool:
    return all(abs(x - y) <= _EPS for x, y in zip(a, b))


@dataclass(frozen=True)
class FollowDecision:
    """一次控制决策；route_index=-1 表示尚未到达起点。"""

    action: Dict[str, Any]
    done: bool
    route_index: int
    target_index: int
    phase: str
    distance_to_target: float

    def to_dict(self) -> Dict[str, Any]:
        """返回进度元数据；不重复保存计划动作。"""
        return {
            "done": self.done,
            "route_index": self.route_index,
            "target_index": self.target_index,
            "phase": self.phase,
            "distance_to_target": self.distance_to_target,
        }


class RouteFollower:
    """先转向再前进的规则控制器，保留原始 path_world 下标。

    到点采用 XZ 半径与独立高度容差。对已越过的当前路点，只有当前线段的
    投影进度 >= 1、横向距离和高度都在容差内才推进，避免越点后反复倒退。
    仅在已标记的障碍附近调整执行目标，保持原路线的点数和索引。

    done 后 target_index 保持最后一路点的合法下标。distance_to_target 为
    实际三维距离，达到容差或越点终止时不强制写成 0。
    """

    def __init__(self, path_world: Iterable[Sequence[float]], config: CaptureConfig,
                 obstacles: Iterable[Mapping[str, Any]] = ()) -> None:
        self.path_world: Tuple[Point3, ...] = tuple(
            tuple(float(value) for value in point) for point in path_world
        )
        if not self.path_world:
            raise ValueError("path_world must contain at least one point.")
        if any(len(point) != 3 for point in self.path_world):
            raise ValueError("Each path_world point must contain [x, y, z].")
        self.reference_path = self.path_world
        self.path_world, self._jump_at = motion_targets(self.reference_path, obstacles)
        self._jumped = set()
        self.config = config
        self._route_index = -1
        self._arrivals: List[Optional[int]] = [None] * len(self.path_world)
        self._departures: List[Optional[int]] = [None] * len(self.path_world)
        self._arrival_modes: List[Optional[str]] = [None] * len(self.path_world)
        self._last_frame_id: Optional[int] = None
        self._initial_yaw = 0.0
        for start, end in zip(self.path_world, self.path_world[1:]):
            dx, dz = end[0] - start[0], end[2] - start[2]
            if hypot(dx, dz) > _EPS:
                self._initial_yaw = _wrap_yaw(degrees(atan2(-dx, dz)))
                break

    @property
    def initial_yaw(self) -> float:
        """首个非零 XZ 路段的 Minecraft yaw；无此路段时使用 0 度。"""
        return self._initial_yaw

    @property
    def done(self) -> bool:
        return self._route_index == len(self.path_world) - 1

    def _arrival_mode(self, pose: Pose, index: int) -> Optional[str]:
        target = self.path_world[index]
        if index not in self._jump_at and abs(pose.y - target[1]) > self.config.height_tolerance + _EPS:
            return None
        if hypot(pose.x - target[0], pose.z - target[2]) <= self.config.arrival_radius + _EPS:
            return "radius"
        if index == 0:
            return None
        previous = self.path_world[index - 1]
        # 已到达前一个重合点时，保留原索引但不要求倒退重访。
        if _same_point(previous, target):
            return "duplicate"
        dx, dz = target[0] - previous[0], target[2] - previous[2]
        length2 = dx * dx + dz * dz
        if length2 <= _EPS:
            return None
        px, pz = pose.x - previous[0], pose.z - previous[2]
        projection = (px * dx + pz * dz) / length2
        lateral2 = (px * dz - pz * dx) ** 2 / length2
        if projection >= 1.0 - _EPS and lateral2 <= self.config.arrival_radius ** 2 + _EPS:
            return "passed"
        return None

    def _record_departure(self, frame_id: int) -> None:
        if self._route_index < 0:
            return
        current = self.path_world[self._route_index]
        index = self._route_index
        # 同一位置的连续原始点共享实际开始下一非零段的观测帧。
        while index >= 0 and _same_point(self.path_world[index], current):
            if self._arrivals[index] is not None and self._departures[index] is None:
                self._departures[index] = frame_id
            index -= 1

    def update(self, pose: Pose, frame_id: int) -> FollowDecision:
        """读取当前真实位姿，返回要作用于本帧之后的稀疏动作。"""
        if frame_id < 0:
            raise ValueError("frame_id must be non-negative.")
        if self._last_frame_id is not None and frame_id < self._last_frame_id:
            raise ValueError("frame_id must not move backwards.")
        self._last_frame_id = frame_id

        while not self.done:
            target_index = self._route_index + 1
            arrival_mode = self._arrival_mode(pose, target_index)
            if arrival_mode is None:
                break
            self._arrivals[target_index] = frame_id
            self._arrival_modes[target_index] = arrival_mode
            self._route_index = target_index

        target_index = min(self._route_index + 1, len(self.path_world) - 1)
        target = self.path_world[target_index]
        dx, dy, dz = target[0] - pose.x, target[1] - pose.y, target[2] - pose.z
        distance = sqrt(dx * dx + dy * dy + dz * dz)
        if self.done:
            return FollowDecision(
                {"forward": 0, "camera": [0.0, 0.0]}, True,
                self._route_index, target_index, "done", distance,
            )

        horizontal_distance = hypot(dx, dz)
        desired_yaw = degrees(atan2(-dx, dz)) if horizontal_distance > _EPS else pose.yaw
        obstacle = self._jump_at.get(target_index)
        if obstacle:
            along, lateral = relative(obstacle, pose.position)
            if -2.65 <= along <= 2 and abs(lateral) <= .2:
                # Align before takeoff. Chasing sub-block lateral errors in
                # mid-air costs a forward tick and can stop us at the wall.
                ax, az = obstacle["direction"]
                desired_yaw = degrees(atan2(-ax, az))
        yaw_error = _wrap_yaw(desired_yaw - pose.yaw)
        pitch_error = self.config.initial_pitch - pose.pitch
        camera = [
            _clamp(pitch_error, self.config.max_pitch_step),
            _clamp(yaw_error, self.config.max_yaw_step),
        ]
        # XZ 已重合而高度尚未满足时保持位置，等待环境的垂直运动。
        moving = horizontal_distance > _EPS and abs(yaw_error) <= self.config.yaw_tolerance
        action = {"forward": int(moving), "camera": camera}
        if moving:
            self._record_departure(frame_id)
            if obstacle and obstacle["path_index"] not in self._jumped:
                # A single pulse at walking speed. The return has its own index.
                if -1.65 <= along < 0:
                    action["jump"] = 1
                    self._jumped.add(obstacle["path_index"])
        return FollowDecision(
            action, False,
            self._route_index, target_index, "move" if moving else "turn", distance,
        )

    def alignment(self, events: Iterable[Any], frame_count: int) -> Dict[str, Any]:
        """将闭区间 path_span 映射到半开 frame_span。

        只引用已经写入的 frame_count 帧。尚未到达任一端点时，事件的
        frame_span 为 None；已观察的部分可见 observed_frame_span。
        当前节点仍在转向时，frame_span 覆盖现有帧但 complete=False。
        到达终点或开始下一段前进后，对应节点窗口才闭合。

        frame_count=0 适用于初始化或首帧保存失败；即使 update 已处理过
        未保存的观测，也不会在返回结果中引用该帧。
        """
        if frame_count < 0:
            raise ValueError("frame_count must be non-negative.")
        arrivals = [value if value is not None and value < frame_count else None
                    for value in self._arrivals]
        departures = [value if value is not None and value < frame_count else None
                      for value in self._departures]
        reached_indices = [index for index, value in enumerate(arrivals) if value is not None]
        last_reached = reached_indices[-1] if reached_indices else -1
        route_complete = arrivals[-1] is not None
        points: List[Dict[str, Any]] = []

        for index, position in enumerate(self.path_world):
            arrival = arrivals[index]
            departure = departures[index] if arrival is not None else None
            span = None
            complete = False
            if arrival is not None:
                if departure is not None:
                    span, complete = [arrival, departure + 1], True
                elif last_reached > index and not _same_point(position, self.path_world[last_reached]):
                    # 一次环境步跨过中间点，没有该点独立的前进动作帧。
                    span, complete = [arrival, arrival + 1], True
                else:
                    span, complete = [arrival, frame_count], route_complete
            points.append({
                "route_index": index,
                "world_pos": list(self.reference_path[index]),
                "arrival_frame": arrival,
                "departure_frame": departure,
                "arrival_mode": self._arrival_modes[index] if arrival is not None else None,
                "frame_span": span,
                "complete": complete,
            })

            if position != self.reference_path[index]:
                points[-1]["motion_target"] = list(position)

        event_records = []
        for event in events or ():
            record = dict(event) if isinstance(event, Mapping) else event.to_dict()
            start, end = (int(value) for value in record["path_span"])
            if not 0 <= start <= end < len(points):
                raise ValueError("Event path_span must be a closed interval inside path_world.")
            left, right = points[start], points[end]
            span = None
            observed = None
            complete = False
            if left["arrival_frame"] is not None:
                observed = [left["arrival_frame"], frame_count]
                if right["arrival_frame"] is not None:
                    span = [left["arrival_frame"], right["frame_span"][1]]
                    observed = list(span)
                    complete = bool(right["complete"])
            event_records.append({
                "event_id": record.get("event_id"),
                "type": record.get("type"),
                "path_span": [start, end],
                "frame_span": span,
                "observed_frame_span": observed,
                "complete": complete,
            })

        return {
            "frame_count": frame_count,
            "route_complete": route_complete,
            "path_span_convention": "closed",
            "frame_span_convention": "half_open",
            "route_points": points,
            "events": event_records,
        }

