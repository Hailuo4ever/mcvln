"""python -m mcvln.capture 的命令行入口。"""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import json
import sys
from typing import Optional, Sequence

from .config import CaptureConfig
from .runner import capture_routes


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Capture route-following RGB, actual poses and executed actions with MineStudio 1.1.6.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--map-dir", required=True, help="Map directory, relative to the current working directory.")
    for flag, description in (
        ("world-dir", "Existing world directory; default: world/"),
        ("routes-path", "Routes JSON, defaults to the latest complete batch or legacy routes"),
        ("instructions-path", "Instruction JSON in the selected batch, return_to_start.json in return mode"),
    ):
        parser.add_argument("--" + flag, default=None, help=description + ". Relative paths resolve from map-dir.")
    parser.add_argument("--output-dir", help="Dataset root, relative to the working directory. Defaults to the project's dataset/.")
    parser.add_argument("--append", action="store_true", help="Add recordings to a verified dataset, keeping all earlier samples.")
    parser.add_argument("--return-to-start", action="store_true",
                        help="Read instructions/return_to_start.json and retrace the outbound path.")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--variant-id", type=int, default=0, help="English instruction variant to store.")
    parser.add_argument("--render-width", type=int, default=640)
    parser.add_argument("--render-height", type=int, default=360)
    parser.add_argument("--time-of-day", type=int, default=6000)
    parser.add_argument("--weather", choices=("clear", "rain", "thunder"), default="clear")
    parser.add_argument("--initial-pitch", type=float, default=0.0)
    parser.add_argument("--arrival-radius", type=float, default=0.20)
    parser.add_argument("--height-tolerance", type=float, default=0.75)
    parser.add_argument("--yaw-tolerance", type=float, default=6.0)
    parser.add_argument("--max-yaw-step", type=float, default=10.0)
    parser.add_argument("--max-pitch-step", type=float, default=10.0)
    parser.add_argument("--max-steps", type=int, default=20000)
    parser.add_argument("--max-steps-without-progress", type=int, default=300)
    parser.add_argument("--warmup-steps", type=int, default=20)
    parser.add_argument("--route-id", action="append", dest="route_ids", help="Capture only this route; repeat the flag for several IDs.")
    parser.add_argument("--backend-factory", default=None, help="Optional custom backend factory in module:callable format.")
    parser.add_argument("--json-stdout", action="store_true", help="Write one JSON receipt; send simulator logs to stderr.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _parser()
    arguments = vars(parser.parse_args(argv))
    json_stdout = arguments.pop("json_stdout")
    try:
        config = CaptureConfig(**arguments)
    except ValueError as error:
        parser.error(str(error))
    try:
        if json_stdout:
            with redirect_stdout(sys.stderr):
                result = capture_routes(config)
        else:
            result = capture_routes(config)
        receipt = {
            "num_routes": result.num_routes, "num_completed": result.num_completed,
            "num_instructions": result.num_instructions,
            "index_path": str(result.index_path), "output_dir": str(result.output_dir),
        }
        if json_stdout:
            print(json.dumps(receipt, ensure_ascii=False))
        else:
            print("Captured routes: {}".format(result.num_completed))
            print("Linked instructions: {}".format(result.num_instructions))
            print("Index: {}".format(result.index_path))
    except Exception as error:
        print("capture: {}".format(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
