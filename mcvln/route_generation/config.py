"""路线生成模块的配置定义。"""

from dataclasses import dataclass
import json
import math
from pathlib import Path


OBSTACLE_KINDS = ("bypass", "jump")
BYPASS_SIDES = ("left", "right", "either", "random")


@dataclass
class RouteConfig:
    """长距离路线生成参数。

    路线生成模块读取二维可通行地图和世界语义清单，
    在经过验证的特征锚点图上生成长路线。
    """

    # 输入文件
    map_path: str | Path
    manifest_path: str | Path

    # 地图元数据
    origin: tuple[int, int, int]
    world_id: str
    feet_y: int

    # 路线生成参数
    num_routes: int = 10
    seed: int = 42
    min_steps: int = 200
    max_steps: int = 300
    min_anchors: int = 3
    max_anchors: int = 128

    # 采样与约束
    max_sampling_attempts: int = 1000
    max_search_states: int = 10000
    max_connector_distance: int = 3
    no_revisit_anchors: bool = True
    no_revisit_grid: bool = True

    # 输出目录
    output_dir: str | Path | None = None

    # 普通路线限制局部折返。主动绕行需显式开启。
    route_mode: str = "normal"
    min_turn_gap: int = 8
    max_local_detour: float = 1.3
    min_obstacles: int = 0
    max_obstacles: int | None = None
    required_obstacles: tuple[str, ...] = ()
    bypass_side: str = "either"

    @classmethod
    def from_map_dir(cls, map_dir: str | Path, **options):
        """从生成地图的目录取得导航高度、网格原点及配套文件。"""
        directory = Path(map_dir).resolve()
        manifest = directory / "manifest.json"
        world = json.loads(manifest.read_text(encoding="utf-8"))["world"]
        x, _, z = world["bounds"]["min"]
        feet_y = world["feet_y"]
        options.setdefault("output_dir", directory / "routes")
        return cls(map_path=directory / "walkable_map.json", manifest_path=manifest,
                   origin=(x, feet_y, z), world_id=directory.name, feet_y=feet_y, **options)

    def __post_init__(self):
        """统一路径类型，并检查配置参数。"""
        self.map_path = Path(self.map_path)
        self.manifest_path = Path(self.manifest_path)
        self.output_dir = self.manifest_path.parent / "routes" if self.output_dir is None else Path(self.output_dir)

        self._validate()

    def _validate(self):
        """检查配置参数是否合法。"""
        if self.map_path.suffix not in {".json", ".npy"}:
            raise ValueError("map_path must point to a .json or .npy file")

        if self.manifest_path.suffix != ".json":
            raise ValueError("manifest_path must point to a .json file")

        if len(self.origin) != 3 or any(type(v) is not int for v in self.origin):
            raise ValueError("origin must be a tuple of three integers")

        if not isinstance(self.world_id, str) or not self.world_id.strip():
            raise ValueError("world_id must be a non-empty string")

        if type(self.feet_y) is not int:
            raise ValueError("feet_y must be an integer")

        if type(self.num_routes) is not int or self.num_routes <= 0:
            raise ValueError("num_routes must be a positive integer")

        if type(self.seed) is not int:
            raise ValueError("seed must be an integer")

        if type(self.min_steps) is not int or type(self.max_steps) is not int:
            raise ValueError("min_steps and max_steps must be integers")

        if self.min_steps < 1 or self.max_steps < self.min_steps:
            raise ValueError("Invalid route length range")

        if type(self.min_anchors) is not int or type(self.max_anchors) is not int:
            raise ValueError("min_anchors and max_anchors must be integers")

        if self.min_anchors < 2 or self.max_anchors < self.min_anchors:
            raise ValueError("Invalid anchor count range")

        if type(self.max_sampling_attempts) is not int or self.max_sampling_attempts <= 0:
            raise ValueError("max_sampling_attempts must be a positive integer")

        if type(self.max_search_states) is not int or self.max_search_states <= 0:
            raise ValueError("max_search_states must be a positive integer")

        if type(self.max_connector_distance) is not int or self.max_connector_distance < 0:
            raise ValueError("max_connector_distance must be a non-negative integer")

        if type(self.no_revisit_anchors) is not bool:
            raise ValueError("no_revisit_anchors must be a boolean")

        if type(self.no_revisit_grid) is not bool:
            raise ValueError("no_revisit_grid must be a boolean")

        if self.route_mode not in ("normal", "detour"):
            raise ValueError("route_mode must be normal or detour")
        if type(self.min_turn_gap) is not int or self.min_turn_gap < 1:
            raise ValueError("min_turn_gap must be a positive integer")
        if (type(self.max_local_detour) not in (int, float)
                or not math.isfinite(self.max_local_detour) or self.max_local_detour < 1):
            raise ValueError("max_local_detour must be a finite number >= 1")
        if type(self.min_obstacles) is not int or self.min_obstacles < 0:
            raise ValueError("min_obstacles must be a non-negative integer")
        if (not isinstance(self.required_obstacles, (list, tuple))
                or any(kind not in OBSTACLE_KINDS for kind in self.required_obstacles)):
            raise ValueError("required_obstacles must contain only bypass and jump")
        self.required_obstacles = tuple(dict.fromkeys(self.required_obstacles))
        if self.max_obstacles is not None and (
                type(self.max_obstacles) is not int
                or self.max_obstacles < max(self.min_obstacles, len(self.required_obstacles))):
            raise ValueError("max_obstacles is incompatible with min_obstacles or required_obstacles")
        if self.bypass_side not in BYPASS_SIDES:
            raise ValueError("invalid bypass_side")
