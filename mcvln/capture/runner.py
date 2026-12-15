"""Stream real route recordings into a shared, indexed dataset."""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from ..dataset.writer import stage_dataset, align
from ..instruction.return_to_start import TASK as RETURN_TASK, return_route
from .config import CaptureConfig
from .follower import RouteFollower
from .recorder import EpisodeRecorder


class CaptureError(RuntimeError):
    """采集运行失败；原始异常保留在 __cause__。"""

    def __init__(self, world_id: str, route_id: str, cause: Exception) -> None:
        self.world_id, self.route_id = world_id, route_id
        self.cleanup_errors: List[str] = []
        super().__init__("Capture failed for {}/{}: {}".format(world_id, route_id, cause))


@dataclass
class CaptureResult:
    output_dir: Path
    config: Dict[str, Any]
    episodes: List[Dict[str, Any]]

    @property
    def num_routes(self) -> int:
        return len(self.episodes)

    @property
    def num_completed(self) -> int:
        return sum(item["status"] == "completed" for item in self.episodes)

    @property
    def num_instructions(self) -> int:
        return sum(len(item["instruction_ids"]) for item in self.episodes if item["status"] == "completed")

    @property
    def index_path(self) -> Path:
        return self.output_dir / "index.jsonl"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": 1, "config": deepcopy(self.config),
            "num_routes": self.num_routes, "num_completed": self.num_completed,
            "num_failed": self.num_routes - self.num_completed,
            "num_instructions": self.num_instructions,
            "episodes": deepcopy(self.episodes),
        }


def _routes(data: Any, default_world: str) -> Tuple[List[Dict[str, Any]], str]:
    if isinstance(data, Mapping):
        if "routes" in data:
            default_world = str(data["world_id"]) if data.get("world_id") is not None else default_world
            source = data["routes"]
        elif "route_id" in data:
            source = [data]
        else:
            raise TypeError("Routes must be a list, a route object, or an object with 'routes'.")
    else:
        source = data
    if isinstance(source, (Mapping, str, bytes)):
        raise TypeError("The routes collection must contain route objects.")
    return [dict(route) for route in source], default_world


def _world_id(route: Mapping[str, Any], fallback: str) -> str:
    return str(route["world_id"]) if route.get("world_id") is not None else fallback


def capture_from_data(
    routes: Any, instructions: Mapping[str, Any], config: CaptureConfig, *, backend: Any = None,
) -> CaptureResult:
    """Record one map. Only a fully validated batch gets an index.jsonl."""
    settings = config.to_dict()
    output_dir = Path(config.output_dir)
    if output_dir.is_relative_to(Path(config.world_dir)):
        raise ValueError("Dataset must not be inside the world save")
    records, default_world = _routes(routes, Path(config.map_dir).name)
    if config.route_ids is not None:
        requested = set(config.route_ids)
        missing = requested - {str(route["route_id"]) for route in records}
        if missing:
            raise KeyError("Requested route IDs were not found: " + ", ".join(sorted(missing)))
        records = [route for route in records if str(route["route_id"]) in requested]

    instruction_index = {
        (_world_id(route, default_world), str(route["route_id"])): route
        for route in instructions["routes"]
    }
    tasks = []
    seen = set()
    for route in records:
        route_id = str(route["route_id"])
        world_id = _world_id(route, default_world)
        key = world_id, route_id
        if key not in instruction_index:
            raise KeyError("No instruction record for {}/{}".format(*key))
        if key in seen:
            raise ValueError(f"Repeated route: {key}")
        seen.add(key)
        record = instruction_index[key]
        if record.get("task") == RETURN_TASK:
            route = return_route(route, record)
        elif config.return_to_start:
            raise ValueError("Expected return-to-start instructions. Generate them with --return-to-start.")
        tasks.append((route, record, world_id, route_id))

    if not tasks:
        raise ValueError("No routes selected")
    with stage_dataset(output_dir, append=config.append) as writer:
        return _record_batch(tasks, config, backend, writer, settings, output_dir)


def _record_batch(tasks, config, backend, writer, settings, output_dir):
    world = writer.world(Path(config.map_dir), Path(config.world_dir))
    result = CaptureResult(output_dir, settings, [])
    owned_backend = backend is None
    if backend is None:
        from .backend import create_backend
        backend = create_backend(config)

    try:
        for route, instruction_record, world_id, route_id in tasks:
            recorder = None
            follower = None
            route_error = None
            try:
                directory, row, metadata, instruction = writer.prepare(
                    world, route, instruction_record["instructions"], settings, backend.describe(),
                    config.variant_id,
                )
                events = instruction_record.get("events", [])
                follower = RouteFollower(route["path_world"], config, route.get("obstacles", ()))
                observation = backend.reset_route(
                    route, initial_yaw=follower.initial_yaw, initial_pitch=config.initial_pitch,
                )
                metadata.update(
                    time_convention={"unit": "environment_step", "ticks_per_step": None},
                    coordinate_convention={"position": "player_feet_xyz", "angles": "degrees",
                                           "camera_order": ["pitch", "yaw"], "route_offset": [0, 0, 0]},
                )
                recorder = EpisodeRecorder(directory, metadata)
                decision = follower.update(observation.pose, 0)
                recorder.start(observation, decision.to_dict())
                if observation.terminated or observation.truncated:
                    raise RuntimeError("Environment was already ended at the initial observation.")
                best_target = decision.target_index
                best_distance = decision.distance_to_target
                progress_step = 0
                while not decision.done:
                    if observation.terminated or observation.truncated:
                        raise RuntimeError("Environment ended before the route was completed.")
                    if recorder.num_actions >= config.max_steps:
                        raise RuntimeError("Route reached max_steps without reaching its endpoint.")
                    if recorder.num_actions - progress_step >= config.max_steps_without_progress:
                        raise RuntimeError("Route follower made no forward progress within the configured step limit.")

                    observation = backend.step(decision.action)
                    if observation.executed_action is None:
                        raise RuntimeError("Backend must report the action actually executed by step().")
                    next_frame = recorder.num_frames
                    decision = follower.update(observation.pose, next_frame)
                    recorder.append(observation.executed_action, observation, decision.to_dict(), repeat=1)
                    if observation.terminated or observation.truncated:
                        raise RuntimeError("Environment ended during route capture.")
                    if decision.target_index != best_target or decision.distance_to_target < best_distance - 0.01:
                        best_target, best_distance = decision.target_index, decision.distance_to_target
                        progress_step = recorder.num_actions

                timing = follower.alignment(events, recorder.num_frames)
                recorder.finish(status="completed", reason="route_finished",
                                alignment=align(timing, events, instruction))
                recorder.close()
                writer.commit(row)
                result.episodes.append(dict(row, instruction_ids=[row["instruction_id"]],
                                            status="completed", num_frames=recorder.num_frames,
                                            num_actions=recorder.num_actions, reason="route_finished"))
            except Exception as error:
                route_error = CaptureError(world_id, route_id, error)
                alignment = None
                if recorder is not None:
                    try:
                        alignment = follower.alignment(instruction_record.get("events", []), recorder.num_frames)
                    except Exception as cleanup_error:
                        route_error.cleanup_errors.append("alignment: " + str(cleanup_error))
                    try:
                        recorder.finish(status="aborted", reason=str(error), alignment=alignment)
                    except Exception as cleanup_error:
                        route_error.cleanup_errors.append("episode metadata: " + str(cleanup_error))
                raise route_error from error
            finally:
                if recorder is not None:
                    try:
                        recorder.close()
                    except Exception as cleanup_error:
                        if route_error is None:
                            raise
                        route_error.cleanup_errors.append("recorder close: " + str(cleanup_error))
        writer.finish()
    finally:
        if owned_backend:
            active_error = sys.exc_info()[1]
            try:
                backend.close()
            except Exception as cleanup_error:
                if active_error is None:
                    raise
                if isinstance(active_error, CaptureError):
                    active_error.cleanup_errors.append("backend close: " + str(cleanup_error))
    return result


def capture_routes(config: CaptureConfig, *, backend: Any = None) -> CaptureResult:
    """按配置读取现有路线和指令文件，执行并保存采集。"""
    with Path(config.routes_path).open("r", encoding="utf-8") as stream:
        routes = json.load(stream)
    with Path(config.instructions_path).open("r", encoding="utf-8") as stream:
        instructions = json.load(stream)
    return capture_from_data(routes, instructions, config, backend=backend)
