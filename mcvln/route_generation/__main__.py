"""从世界生成目录读取地图并生成导航路线。"""

import argparse
from pathlib import Path

from . import RouteConfig, generate_routes
from .config import BYPASS_SIDES, OBSTACLE_KINDS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--map-dir", required=True, type=Path, help="含 manifest.json 的地图目录")
    parser.add_argument("--output-dir", type=Path, help="默认新建 routes/batch_XXXXXX/，自定义目录不覆盖已有结果")
    parser.add_argument("--route-mode", choices=("normal", "detour"), help="普通导航（默认）或主动绕行")
    parser.add_argument("--min-turn-gap", type=int, help="普通导航相邻转弯的最短间隔，默认 8 格")
    parser.add_argument("--max-local-detour", type=float, help="普通导航局部绕行比上限，默认 1.3")
    parser.add_argument("--min-steps", type=int, help=f"单程最少步数，默认 {RouteConfig.min_steps} 格")
    parser.add_argument("--max-steps", type=int, help=f"单程最多步数，默认 {RouteConfig.max_steps} 格")
    for field in ("num_routes", "seed", "min_anchors", "max_anchors"):
        parser.add_argument("--" + field.replace("_", "-"), type=int)
    parser.add_argument("--min-obstacles", type=int, help="每条去程至少经过多少个障碍，默认 0")
    parser.add_argument("--max-obstacles", type=int, help="每条去程最多经过多少个障碍，默认不限")
    parser.add_argument("--required-obstacles", nargs="+", choices=OBSTACLE_KINDS,
                        help="每条去程必须经过的障碍类型，每种至少一个")
    parser.add_argument("--bypass-side", choices=BYPASS_SIDES, help="绕行方向，默认 either")
    args = vars(parser.parse_args())
    directory = args.pop("map_dir")
    options = {key: value for key, value in args.items() if value is not None}
    try:
        config = RouteConfig.from_map_dir(directory, **options)
        if not config.map_path.exists():
            if __package__ == "route_generation":
                from walkable_map.builder import WalkableConfig, generate_walkable_map
            else:
                from ..walkable_map.builder import WalkableConfig, generate_walkable_map
            generate_walkable_map(WalkableConfig(config.map_path.parent))
        result = generate_routes(config)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"路线生成失败：{error}\n")
    print(f"生成 {len(result.routes)}/{config.num_routes} 条路线：{result.routes_path}")
    print(f"生成报告：{result.report_path}")
    if len(result.routes) != config.num_routes:
        print("路线数量不足，未切换默认批次。")
    return 0 if len(result.routes) == config.num_routes else 1


if __name__ == "__main__":
    raise SystemExit(main())
