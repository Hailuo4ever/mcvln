"""Generate and verify standalone Minecraft 1.16.5 map bundles."""

import json
import os
import random
import shutil
from pathlib import Path
from uuid import uuid4

from utils.config import DEFAULT_OUTPUT
from obstacles import plan_obstacles
from .anvil_exporter import write_world
from .canvas import build_canvas
from .layout import layout
from .manifest_exporter import write_manifest
from .sampler import sample
from .spec import WorldSpec
from .verifier import verify_generated_map
from .voxel_exporter import write_voxels

__all__ = ["WorldSpec", "generate_world", "verify_generated_map"]


def _check_target(target, spec):
    resolved = target.resolve()
    dataset = (Path(__file__).resolve().parents[3] / "dataset").resolve()
    protected = (dataset / ".staging" / "legacy", *(dataset / n for n in ("worlds", "routes", "captures", "splits")))
    if (resolved in (dataset, dataset / ".staging", dataset / ".staging" / "maps")
            or (resolved / "index.jsonl").exists() or any(resolved.is_relative_to(p) for p in protected)):
        raise ValueError(f"refusing to replace a dataset with a map: {target}")
    libraries = (spec.library, DEFAULT_OUTPUT.resolve())
    if (target.is_symlink() or Path.cwd().is_relative_to(resolved) or
            any(lib.is_relative_to(resolved) or resolved.is_relative_to(lib / "structures") for lib in libraries)):
        raise ValueError(f"output directory would replace source data: {target}")
    if target.exists() and (not target.is_dir() or (not spec.overwrite and any(target.iterdir()))):
        raise ValueError(f"output directory is not empty or not a directory: {target}")


def generate_world(spec: WorldSpec) -> dict:
    target = spec.output_dir
    _check_target(target, spec)
    if not (spec.library / "structures").is_dir():
        raise ValueError(f"missing structures directory in {spec.library}")
    records = json.loads((spec.library / "worldgen_templates.json").read_text(encoding="utf-8"))
    metadata = json.loads((spec.library / "metadata.json").read_text(encoding="utf-8"))
    if metadata["minecraft_version"] != "1.16.5":
        raise ValueError("world generation requires a Minecraft 1.16.5 library")
    rng = random.Random(spec.seed)
    topology, theme, picks = sample(spec, records, rng)
    buildings, roads, spawn = layout(spec, topology, picks, rng)
    plan_obstacles(spec, roads)
    canvas = build_canvas(spec, buildings, roads, records)

    target.parent.mkdir(parents=True, exist_ok=True)
    work = target.parent / f".mc-map-build-{target.name}-{uuid4().hex}"
    work.mkdir()
    stage, backup = work / "map", work / "previous"
    keep_backup = False
    try:
        write_world(stage / "world", canvas, spec, spawn)
        write_voxels(stage / "voxels.npz", canvas)
        write_manifest(stage / "manifest.json", spec, metadata["jar_sha256"], topology, theme,
                       buildings, roads, spawn, canvas)
        del canvas
        receipt = verify_generated_map(stage)
        # Windows cannot replace a populated directory directly. Serialize the two renames
        # and restore the old complete bundle if the second rename fails.
        lock = target.with_name(f".mc-map-publish-{target.name}.lock")
        with lock.open("x"):
            pass
        try:
            _check_target(target, spec)
            if target.exists():
                os.replace(target, backup)
            try:
                os.replace(stage, target)
            except BaseException:
                if backup.exists():
                    keep_backup = True
                    os.replace(backup, target)
                    keep_backup = False
                raise
        finally:
            lock.unlink()
    finally:
        if not keep_backup:
            shutil.rmtree(work)
    return dict(**receipt, output_dir=str(target), world_dir=str(target / "world"),
                voxels_path=str(target / "voxels.npz"), manifest_path=str(target / "manifest.json"))
