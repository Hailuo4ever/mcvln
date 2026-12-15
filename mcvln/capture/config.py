"""Capture 模块配置；构造配置不启动游戏、不创建输出目录。"""

from __future__ import annotations

from dataclasses import dataclass
from os import PathLike
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from ..dataset.paths import dataset_path
from ..route_batches import route_inputs


PathInput = Union[str, PathLike[str]]


def _resolve(value: Optional[PathInput], base: Path, default: str) -> Path:
    path = Path(default if value is None else value).expanduser()
    return (path if path.is_absolute() else base / path).resolve()


@dataclass
class CaptureConfig:
    """一批地图路线的采集参数。

    map_dir 和显式 output_dir 相对当前工作目录，其余输入路径相对 map_dir。
    初始俯仰角为水平视角，控制角度均以度计。世界坐标直接使用
    path_world，不自动增加格心或眼高偏移。seed 只用于采集环境初始化。
    """

    map_dir: PathInput
    world_dir: Optional[PathInput] = None
    routes_path: Optional[PathInput] = None
    instructions_path: Optional[PathInput] = None
    output_dir: Optional[PathInput] = None
    seed: int = 0
    render_width: int = 640
    render_height: int = 360
    time_of_day: int = 6000
    weather: str = "clear"
    initial_pitch: float = 0.0
    arrival_radius: float = 0.20
    height_tolerance: float = 0.75
    yaw_tolerance: float = 6.0
    max_yaw_step: float = 10.0
    max_pitch_step: float = 10.0
    max_steps: int = 20000
    max_steps_without_progress: int = 300
    warmup_steps: int = 20
    route_ids: Optional[List[str]] = None
    backend_factory: Optional[str] = None
    variant_id: int = 0
    append: bool = False
    return_to_start: bool = False

    def __post_init__(self) -> None:
        base = Path(self.map_dir).expanduser().resolve()
        self.map_dir = base
        self.world_dir = _resolve(self.world_dir, base, "world")
        self.routes_path, instructions = route_inputs(base, self.routes_path)
        filename = "return_to_start.json" if self.return_to_start else "instructions.json"
        self.instructions_path = _resolve(self.instructions_path, base, str(instructions / filename))
        self.output_dir = dataset_path(self.output_dir)
        for name in ("render_width", "render_height", "max_steps", "max_steps_without_progress"):
            if getattr(self, name) <= 0:
                raise ValueError(name + " must be positive.")
        if self.warmup_steps < 1:
            raise ValueError("warmup_steps must be at least 1.")
        if not 0 <= self.time_of_day < 24000:
            raise ValueError("time_of_day must be in [0, 24000).")
        if self.weather not in ("clear", "rain", "thunder"):
            raise ValueError("weather must be clear, rain or thunder.")
        if not -90.0 <= self.initial_pitch <= 90.0:
            raise ValueError("initial_pitch must be in [-90, 90].")
        for name in ("arrival_radius", "height_tolerance", "yaw_tolerance", "max_yaw_step", "max_pitch_step"):
            if not 0.0 < getattr(self, name) < float("inf"):
                raise ValueError(name + " must be finite and positive.")
        for name in ("yaw_tolerance", "max_yaw_step", "max_pitch_step"):
            if getattr(self, name) > 180.0:
                raise ValueError(name + " must not exceed 180 degrees.")
        if self.route_ids is not None:
            self.route_ids = [str(value) for value in self.route_ids]
        if type(self.variant_id) is not int or self.variant_id < 0:
            raise ValueError("variant_id must be a nonnegative integer.")

    @classmethod
    def from_map_dir(cls, map_dir: PathInput, **kwargs: Any) -> CaptureConfig:
        return cls(map_dir=map_dir, **kwargs)

    def to_dict(self) -> Dict[str, Any]:
        result = dict(vars(self))
        if not self.return_to_start:
            result.pop("return_to_start")
        for name in ("map_dir", "world_dir", "routes_path", "instructions_path", "output_dir"):
            result[name] = str(result[name])
        if self.route_ids is not None:
            result["route_ids"] = list(self.route_ids)
        return result
