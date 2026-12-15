"""Instruction 模块的命令行入口。

从仓库根目录运行::

    python -m mcvln.instruction --map-dir dataset/.staging/maps/map_42

从包含 instruction/ 的目录运行::

    python -m instruction --map-dir path/to/map --seed 42 --json-stdout

默认先验收再写入，--verify-only 只读复核已有文件。
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Optional, Sequence

from .config import InstructionConfig
from .generator import generate_instructions
from .verify import verify_instructions


__all__ = ["main"]


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a positive integer") from None
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _probability(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number between 0 and 1") from None
    if not 0.0 <= number <= 1.0:
        raise argparse.ArgumentTypeError("must be a number between 0 and 1")
    return number


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate and validate English navigation instructions, or verify existing output.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--map-dir", required=True,
        help="Map directory; a relative path is resolved from the current working directory.",
    )
    parser.add_argument(
        "--routes-path", default=None,
        help="Routes JSON relative to map-dir or absolute. Defaults to the latest complete batch or legacy routes.",
    )
    parser.add_argument(
        "--manifest-path", default=None,
        help="Manifest JSON path, relative to map-dir unless absolute; default: manifest.json.",
    )
    parser.add_argument(
        "--templates-path", default=None,
        help="Template JSON path, relative to map-dir unless absolute; default: bundled templates.json.",
    )
    parser.add_argument(
        "--output-dir", default=None,
        help="Output directory relative to map-dir or absolute. Defaults to the selected batch's instructions/.",
    )
    parser.add_argument(
        "--seed", type=int, default=None,
        help="Base random seed; omitted values are generated once and reported in the result.",
    )
    parser.add_argument(
        "--num-variants", type=_positive_int, default=1,
        help="Number of language variants per route; must be positive.",
    )
    parser.add_argument(
        "--combine-probability", type=_probability, default=0.5,
        help="Combination probability for legacy routes without anchor intervals only.",
    )
    parser.add_argument(
        "--granularity", choices=("anchor", "decision"), default="anchor",
        help="Use one sentence per anchor interval or combine consecutive straight intervals.",
    )
    parser.add_argument(
        "--obstacle-hint", choices=("off", "on", "mixed"), default="off",
        help="Mention jumps and bypasses on no routes, all routes, or a seeded sample of routes.",
    )
    parser.add_argument(
        "--hint-probability", type=_probability, default=0.5,
        help="Probability that a route gets obstacle cues with --obstacle-hint mixed.",
    )
    parser.add_argument(
        "--return-to-start", action="store_true",
        help="Add a single cue to retrace the outbound route. Write instructions/return_to_start.json.",
    )
    parser.add_argument(
        "--verify-only", action="store_true",
        help="Verify the saved file using its original seed, variants and granularity. Do not write files.",
    )
    parser.add_argument(
        "--json-stdout", action="store_true",
        help="Print one JSON receipt with num_routes, num_instructions, seed and output_path.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """运行生成命令；成功返回 0，运行错误返回 1，参数错误由 argparse 返回 2。"""
    args = _build_parser().parse_args(argv)
    try:
        config = InstructionConfig(
            map_dir=args.map_dir,
            routes_path=args.routes_path,
            manifest_path=args.manifest_path,
            templates_path=args.templates_path,
            output_dir=args.output_dir,
            seed=args.seed,
            num_variants=args.num_variants,
            combine_probability=args.combine_probability,
            return_to_start=args.return_to_start,
            obstacle_hint=args.obstacle_hint,
            hint_probability=args.hint_probability,
            granularity=args.granularity,
        )
        if args.verify_only:
            receipt = verify_instructions(config)
        else:
            result = generate_instructions(config)
            receipt = {
                "num_routes": result.num_routes,
                "num_instructions": result.num_instructions,
                "seed": result.config["seed"],
                "output_path": str(result.output_path),
            }
        receipt["validation"] = "passed"
        if args.json_stdout:
            print(json.dumps(receipt, ensure_ascii=False))
        else:
            print("已有指令校验通过（只读）" if args.verify_only else "指令校验通过，已保存")
            print("Routes: {}".format(receipt["num_routes"]))
            print("Instructions: {}".format(receipt["num_instructions"]))
            print("Seed: {}".format(receipt["seed"]))
            print("Output: {}".format(receipt["output_path"]))
    except Exception as error:
        print("instruction: {}".format(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
