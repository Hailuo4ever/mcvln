"""构建并保存二维可通行地图。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from .config import WalkableConfig
from .scanner import VoxelMap, load_voxel_map
from .walkability import build_palette_masks


def build_grid(voxel_map: VoxelMap) -> np.ndarray:
    """根据三维体素数据构建二维可通行矩阵。"""

    grid = voxel_map.grid
    feet_y = voxel_map.feet_y

    # 世界高度转换为数组下标
    y = feet_y - voxel_map.origin[1]

    if not 1 <= y < grid.shape[1] - 1:
        raise ValueError("Invalid feet height")

    # 预处理调色板
    support, clear = build_palette_masks(voxel_map)

    # 提取脚下、身体、头部三层方块
    below = grid[:, y - 1, :]
    feet = grid[:, y, :]
    head = grid[:, y + 1, :]

    # 判断三层方块是否满足通行条件
    walkable = (
        (support[below] | voxel_map.road_surface_xz)
        & clear[feet]
        & clear[head]
    )

    # 将 (X, Z) 转换为 (Z, X)
    return walkable.T.astype(np.uint8)


def build_walkable_map(config: WalkableConfig) -> dict:
    """构建完整的可通行地图。"""

    voxel_map = load_voxel_map(config)
    grid = build_grid(voxel_map)

    length, width = grid.shape
    ox, _, oz = voxel_map.origin

    return {
        "world_id": Path(config.map_dir).name,
        "origin": [ox, voxel_map.feet_y, oz],
        "width": width,
        "length": length,
        "grid": grid.tolist(),
    }


def save_walkable_map(
    config: WalkableConfig,
    data: dict,
) -> None:
    """保存可通行地图。"""

    config.output_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    # Concurrent first batches must never read a partially written grid.
    with TemporaryDirectory(dir=config.output_path.parent) as folder:
        pending = Path(folder) / config.output_path.name
        with pending.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.write("\n")
        pending.replace(config.output_path)


def generate_walkable_map(config: WalkableConfig) -> dict:
    """可通行地图生成总入口。"""

    data = build_walkable_map(config)
    save_walkable_map(config, data)

    return data
