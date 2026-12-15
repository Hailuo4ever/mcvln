"""Shared paths for route generation, instructions and capture."""

from pathlib import Path
import re


_BATCH = re.compile(r"batch_([0-9]{6,})")


def _batches(root: Path):
    if root.is_dir():
        for path in root.iterdir():
            match = _BATCH.fullmatch(path.name)
            if match and path.is_dir() and not path.is_symlink():
                yield int(match[1]), path


def reserve_output(map_dir: Path, output_dir: Path) -> tuple[Path, bool]:
    """Reserve a unique default batch, or honor a custom destination exactly."""
    output_dir.mkdir(parents=True, exist_ok=True)
    if output_dir.resolve() != (map_dir / "routes").resolve():
        for name in ("routes.json", "generation_report.json"):
            if (output_dir / name).exists():
                raise FileExistsError(f"{output_dir / name} 已存在，请换一个输出目录或省略 --output-dir")
        return output_dir, False

    number = max((n for n, _ in _batches(output_dir)), default=0) + 1
    while True:
        path = output_dir / f"batch_{number:06d}"
        try:
            path.mkdir()
        except FileExistsError:
            # Another generator may have claimed this number since our scan.
            number += 1
        else:
            return path, True


def route_inputs(map_dir: Path, routes_path=None) -> tuple[Path, Path]:
    """Resolve the route file and its matching default instruction directory once."""
    root = map_dir / "routes"
    if routes_path is None:
        # The writer creates the marker only after closing both complete JSONs.
        finished = ((n, path) for n, path in _batches(root)
                    if (path / ".complete").is_file())
        _, folder = max(finished, default=(0, root))
        routes = folder / "routes.json"
    else:
        routes = map_dir / Path(routes_path).expanduser()

    # Never pair a new batch with old instructions, even when route IDs match.
    folder = routes.parent
    if _BATCH.fullmatch(folder.name) and folder.parent.resolve() == root.resolve():
        return routes.resolve(), (folder / "instructions").resolve()
    return routes.resolve(), (map_dir / "instructions").resolve()
