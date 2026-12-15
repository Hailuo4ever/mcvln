"""Instruction 生成模块的配置。

默认目录关系::

    map_dir/
    ├── manifest.json
    └── routes/batch_XXXXXX/
        ├── routes.json
        └── instructions/instructions.json

map_dir 相对构造配置时的工作目录解析。显式传入的其他相对路径
统一相对 map_dir 解析；默认模板使用本文件同目录的 templates.json。

默认选取最近的完整路线批次，兼容旧版目录。构造配置时不读取路线内容或创建输出目录。
"""

from __future__ import annotations

from dataclasses import dataclass
from os import PathLike
from pathlib import Path
from secrets import randbits
from typing import Any, Dict, Optional, Union

if __package__ == "instruction":
    from route_batches import route_inputs
else:
    from ..route_batches import route_inputs


__all__ = ["InstructionConfig"]

PathInput = Union[str, PathLike[str]]


def _resolve_path(
    value: Optional[PathInput], base_dir: Path, default: PathInput
) -> Path:
    """展开默认值与用户目录，并返回绝对路径；路径不要求已经存在。"""
    path = Path(default if value is None else value).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return path.resolve()


@dataclass
class InstructionConfig:
    """单批指令生成配置。

    路径字段在构造后统一保存为绝对 Path 对象。

    seed=None 时生成一次 32 位非负整数，并保存在当前实例中。
    显式指定的种子（包括 0）保持不变。每条路线和每个 variant 的
    独立随机状态由后续语言生成模块根据这个基础种子派生。

    num_variants 是每条路线生成的英文版本数，默认 1，版本从 0 编号。
    granularity 默认为 anchor，每个锚点区间一句。decision 可合并连续直行区间。
    combine_probability 仅控制缺少区间信息的旧数据中相邻事件的组合概率。
    """

    map_dir: PathInput
    routes_path: Optional[PathInput] = None
    manifest_path: Optional[PathInput] = None
    templates_path: Optional[PathInput] = None
    output_dir: Optional[PathInput] = None
    seed: Optional[int] = None
    num_variants: int = 1
    combine_probability: float = 0.5
    return_to_start: bool = False
    obstacle_hint: str = "off"
    hint_probability: float = 0.5
    granularity: str = "anchor"

    def __post_init__(self) -> None:
        map_dir = Path(self.map_dir).expanduser().resolve()
        self.map_dir = map_dir
        self.routes_path, instructions = route_inputs(map_dir, self.routes_path)
        self.manifest_path = _resolve_path(
            self.manifest_path, map_dir, "manifest.json"
        )
        self.templates_path = _resolve_path(
            self.templates_path,
            map_dir,
            Path(__file__).resolve().with_name("templates.json"),
        )
        self.output_dir = _resolve_path(self.output_dir, map_dir, instructions)

        if self.seed is None:
            self.seed = randbits(32)
        if self.obstacle_hint not in ("off", "on", "mixed"):
            raise ValueError("obstacle_hint must be off, on or mixed")
        if type(self.hint_probability) not in (int, float) or not 0 <= self.hint_probability <= 1:
            raise ValueError("hint_probability must be between 0 and 1")
        if self.granularity not in ("anchor", "decision"):
            raise ValueError("granularity must be anchor or decision")

    @classmethod
    def from_map_dir(
        cls, map_dir: PathInput, **kwargs: Any
    ) -> InstructionConfig:
        """从地图目录构造配置，其余参数与直接构造相同。

        示例::

            config = InstructionConfig.from_map_dir(
                "dataset/.staging/maps/map_42",
                num_variants=3,
                seed=42,
            )

        本方法只建立路径约定，不读取 manifest.json 或路线文件。
        """
        return cls(map_dir=map_dir, **kwargs)

    @property
    def output_path(self) -> Path:
        """往返指令单独保存，保留已有单程指令。"""
        output_dir = self.output_dir
        if output_dir is None:
            output_dir = Path(self.map_dir) / "instructions"
        return Path(output_dir) / ("return_to_start.json" if self.return_to_start else "instructions.json")

    def to_dict(self) -> Dict[str, Any]:
        """返回可直接写入 JSON 的生效配置。

        保存绝对路径与实际种子，可用 InstructionConfig(**data) 恢复。
        output_path 由 output_dir 推导，不重复加入构造参数。
        """
        return {
            "map_dir": str(self.map_dir),
            "routes_path": str(self.routes_path),
            "manifest_path": str(self.manifest_path),
            "templates_path": str(self.templates_path),
            "output_dir": str(self.output_dir),
            "seed": self.seed,
            "num_variants": self.num_variants,
            "combine_probability": self.combine_probability,
            "granularity": self.granularity,
            **({"return_to_start": True} if self.return_to_start else {}),
            **({"obstacle_hint": self.obstacle_hint, "hint_probability": self.hint_probability}
               if self.obstacle_hint != "off" or self.hint_probability != 0.5 else {}),
        }
