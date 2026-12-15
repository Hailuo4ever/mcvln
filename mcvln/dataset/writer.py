"""Shared writer for live recordings and one-way migration of old capture batches."""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
import shutil
import tempfile

from . import validation as checks
from .paths import dataset_path
from .validation import read, require, SPLITS


def _dump(path, obj):
    with path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")


def _fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).digest()


def _select(options, variant):
    matches = [v for v in options if v["language"] == "en" and v["variant_id"] == variant]
    require(len(matches) == 1, f"Expected one English variant {variant}")
    return matches[0]


def align(raw, events, instruction):
    """Switch on departure, except the return cue starts on arrival before turning."""
    require(raw and raw["route_complete"] and len(events) == len(raw["events"]),
            "Incomplete capture or events")
    out = dict(raw, events=[], sentences=[], instruction_id=instruction["instruction_id"],
               action_span_convention="half_open", sentence_boundary="departure_frame_at_shared_anchor")
    turn = None
    if instruction.get("task") == "return_to_start":
        turn = instruction["turnaround_index"]
        out.update(task="return_to_start", turnaround_index=turn,
                   turnaround_frame=raw["route_points"][turn]["arrival_frame"],
                   sentence_boundary="departure_except_arrival_at_turnaround")
    for e, timing in zip(events, raw["events"]):
        require(all(e[k] == timing[k] for k in ("event_id", "type", "path_span")), "Event mismatch")
        out["events"].append(dict(e, **timing))
    start, count = 0, raw["frame_count"]
    for i, sentence in enumerate(instruction["sentences"]):
        point = raw["route_points"][sentence["path_span"][1]]
        stop = point["departure_frame"]
        if stop is None or sentence["path_span"][1] == turn:
            stop = point["arrival_frame"]
        if i == len(instruction["sentences"]) - 1:
            stop = count
        require(start < stop <= count, "Missing observation window")
        label = {k: sentence[k] for k in ("sentence_id", "event_ids", "event_span", "path_span")}
        label.update(frame_span=[start, stop], action_span=[start, min(count-1, stop)])
        out["sentences"].append(label)
        start = stop
    return out


class DatasetWriter:
    """Stage completed samples without modifying the live dataset."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=False)
        for name in ("worlds", "routes", "captures", "splits"):
            (self.root / name).mkdir()
        self.worlds = {}
        self.routes = {}
        self.outbound = {}
        self.rows = []
        self.previous_count = 0
        self.previous_splits = {name: [] for name in SPLITS}

    def resume(self, root):
        """Recreate the lookup tables, without copying previously recorded frames."""
        checks.verify_dataset(root)
        worlds = {}
        for row in checks._rows(root):
            sample = checks._load(root, row)
            wid = row["world_id"]
            if wid not in worlds:
                worlds[wid] = self.world(sample["world_dir"])
            inst, cap = sample["instruction"], sample["capture"]
            _, replay, _, _ = self.prepare(worlds[wid], sample["route"], [inst], cap["config"],
                                           cap["backend"], inst["variant_id"])
            require(row == replay, "Existing index order or IDs changed. Merge into a new dataset first.")
            self.rows.append(row)
        self.previous_count = len(self.rows)
        self.previous_splits = {s: read(root / "splits" / (s + ".json")) for s in SPLITS}

    def world(self, folder, save=None):
        src = Path(folder).resolve()
        manifest = read(src / "manifest.json")
        walk = read(src / "walkable_map.json")
        original = walk["world_id"]
        require(manifest["files"]["world_dir"] in ("world", "save"), "Invalid source world path")
        save = Path(save).resolve() if save else src / manifest["files"]["world_dir"]
        require(not self.root.is_relative_to(save.resolve()), "Dataset must be outside the world save")
        manifest["files"]["world_dir"] = "save"
        # The folder name is not an identity. Check the map metadata and actual save.
        identity = (_fingerprint(manifest), checks.save_hash(save))
        if identity not in self.worlds:
            wid = f"world_{len(self.worlds)+1:06d}"
            dst = self.root / "worlds" / wid
            dst.mkdir()
            walk["world_id"] = wid
            _dump(dst / "manifest.json", manifest)
            _dump(dst / "walkable_map.json", walk)
            shutil.copyfile(src / "voxels.npz", dst / "voxels.npz")
            shutil.copytree(save, dst / "save", copy_function=shutil.copyfile)
            self.worlds[identity] = wid, checks.verify_world(dst, wid)
        wid, grid = self.worlds[identity]
        require(dict(walk, world_id=wid) == grid, "Mismatched walkable map")
        return wid, original, grid

    def prepare(self, world, route, prompts, settings, backend, variant=0):
        wid, source_id, walk = world
        inst = _select(prompts, variant)
        require(source_id == route["world_id"] == inst["world_id"] and
                route["route_id"] == inst["route_id"], "Source world/route mismatch")
        # Global numbering must not collide when each input map starts at route_000001.
        identity = {k: route[k] for k in ("path_world", "anchor_ids", "edge_distances")}
        if inst.get("template_version") == "v2":
            identity["template_version"] = "v2"
        # A different sentence partition needs its own instruction and timing.
        # outbound_key still puts both versions in the same data split.
        if inst.get("granularity", "anchor") == "decision":
            identity["granularity"] = "decision"
        if route.get("obstacles"):
            # Distinct targets/prompts may share a centerline and split, but not a label.
            identity.update(obstacles=route["obstacles"], obstacle_hint=inst.get("obstacle_hint"))
        key = (wid, _fingerprint(identity))
        new_route = key not in self.routes
        seq = len(self.routes)+1 if new_route else self.routes[key]
        rid, iid = f"route_{seq:06d}", f"instruction_{seq:06d}"
        dest = self.root / "routes" / rid
        path = dict(route, world_id=wid, route_id=rid)
        label = dict(inst, world_id=wid, route_id=rid, instruction_id=iid)
        if new_route:
            checks.check_path(walk, path, read(self.root / "worlds" / wid / "manifest.json"))
            self.outbound[rid] = checks.outbound_key(path)
            dest.mkdir()
            _dump(dest / "route.json", path)
            _dump(dest / "instruction.json", label)
            self.routes[key] = seq
        else:
            require(read(dest / "instruction.json") == label and read(dest / "route.json") == path,
                    "Repeated route has conflicting metadata or instruction")
        seq = len(self.rows) + 1
        cid = f"capture_{seq:06d}"
        ids = dict(world_id=wid, route_id=rid, instruction_id=iid, capture_id=cid)
        row = dict(ids, episode_id=f"episode_{seq:06d}")
        skip = {"map_dir", "world_dir", "output_dir", "routes_path", "instructions_path", "route_ids", "append"}
        metadata = dict(ids, config={k: v for k, v in settings.items() if k not in skip},
                        backend={k: v for k, v in backend.items() if k != "world_source"},
                        source=dict(world_id=source_id, route_id=route["route_id"],
                                    instruction_id=inst["instruction_id"]))
        return self.root / "captures" / cid, row, metadata, label

    def commit(self, row):
        folder = self.root / "captures" / row["capture_id"]
        report = checks.verify_capture(self.root, row)
        _dump(folder / "validation.json", report)
        self.rows.append(row)

    def finish(self, splits=None):
        require(len(self.rows) > self.previous_count, "No completed recordings")
        if splits is None:
            splits = self.previous_splits
            assignments = {eid: name for name, ids in splits.items() for eid in ids}
            routes = {self.outbound[r["route_id"]]: assignments[r["episode_id"]]
                      for r in self.rows[:self.previous_count]}
            for row in self.rows[self.previous_count:]:
                splits[routes.get(self.outbound[row["route_id"]], "train")].append(row["episode_id"])
        for name in SPLITS:
            _dump(self.root / "splits" / (name + ".json"), splits[name])
        checks._verify_splits(self.root, {r["episode_id"]: r for r in self.rows}, self.outbound)
        with (self.root / "index.jsonl").open("x", encoding="utf-8", newline="\n") as f:
            for row in self.rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return self.rows[self.previous_count:]


def _copy_streams(src, dst):
    dst.mkdir()
    for name in ("states.jsonl", "actions.jsonl"):
        shutil.copyfile(src / name, dst / name)
    shutil.copytree(src / "frames", dst / "frames", copy_function=shutil.copyfile)


def _import_recordings(writer, folder, captures, variant_id):
    world = writer.world(folder)
    require(not writer.root.is_relative_to(captures), "Output is inside the source capture")
    index = read(captures / "index.json")
    entries = index["episodes"]
    require(entries and len(entries) == index["num_routes"] == index["num_completed"],
            "Expected a completed capture batch")
    seen = set()
    for entry in entries:
        require(entry["status"] == "completed", "Unfinished capture")
        path = (captures / entry["episode_path"]).resolve(strict=True)
        require(path.is_relative_to(captures) and path.name == "episode.json" and path not in seen,
                "Invalid or duplicate source capture")
        seen.add(path)
        raw = read(path)
        require(all(raw[k] == entry[k] for k in ("status", "world_id", "route_id", "num_frames", "num_actions"))
                and raw["route_id"] == raw["route"]["route_id"] and raw["world_id"] == raw["route"]["world_id"],
                "Capture metadata differs from its index or route")
        dst, row, metadata, inst = writer.prepare(world, raw["route"], raw["instructions"],
                                                raw["config"], raw["backend"], variant_id)
        _copy_streams(path.parent, dst)
        for k in ("schema_version", "status", "reason", "num_frames", "num_actions", "frames_dir",
                  "states_path", "actions_path", "transition_convention", "time_convention",
                  "coordinate_convention"):
            metadata[k] = raw[k]
        _dump(dst / "capture.json", dict(metadata, alignment_path="alignment.json"))
        _dump(dst / "alignment.json", align(raw["alignment"], raw["events"], inst))
        writer.commit(row)


def _publish(writer, dest):
    """Publish the index last. Keep staging inputs and previously indexed files in place."""
    src = writer.root
    require((src / "index.jsonl").is_file(), "Incomplete dataset")
    if not dest.exists():
        src.rename(dest)
        return
    previous = writer.rows[:writer.previous_count]
    moved, backups = [], []
    try:
        for area, field in (("worlds", "world_id"), ("routes", "route_id"), ("captures", "capture_id")):
            known = {row[field] for row in previous}
            folder = dest / area
            folder.mkdir(exist_ok=True)
            for item in (src / area).iterdir():
                if item.name in known:
                    continue
                target = folder / item.name
                if target.exists():
                    raise FileExistsError(target)
                item.rename(target)
                moved.append((target, item))
        (dest / "splits").mkdir(exist_ok=True)
        files = [Path("splits") / (s + ".json") for s in SPLITS] + [Path("index.jsonl")]
        for rel in files:
            target = dest / rel
            if previous:
                backup = src.parent / ("previous-" + rel.name)
                shutil.copyfile(target, backup)
                (src / rel).replace(target)
                backups.append((backup, target))
            else:
                if target.exists():
                    raise FileExistsError(target)
                (src / rel).rename(target)
                moved.append((target, src / rel))
    except BaseException:
        for backup, target in reversed(backups):
            backup.replace(target)
        for target, item in reversed(moved):
            target.rename(item)
        raise


@contextmanager
def stage_dataset(dest, *, append=False):
    """Only the four data folders and the training index belong to the publisher."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    lock = dest.parent / ("." + dest.name + ".lock")
    with lock.open("x"):
        pass
    try:
        indexed = (dest / "index.jsonl").is_file()
        if indexed and not append:
            raise FileExistsError(f"Dataset already exists at {dest}. Use --append or select a new directory.")
        if dest.exists():
            for name in ("worlds", "routes", "captures", "splits"):
                folder = dest / name
                if folder.is_symlink() or (not indexed and folder.exists() and any(folder.iterdir())):
                    raise FileExistsError(folder)
            if not indexed and any(p.name not in {".staging", "worlds", "routes", "captures", "splits"}
                                   for p in dest.iterdir()):
                raise FileExistsError(dest)
        with tempfile.TemporaryDirectory(prefix=".split-build-", dir=dest.parent) as tmp:
            writer = DatasetWriter(Path(tmp) / "dataset")
            if indexed:
                writer.resume(dest)
            yield writer
            _publish(writer, dest)
    finally:
        lock.unlink()


def build_dataset(map_dirs, output_dir=None, *, capture_dirs=None, variant_id=0, append=False):
    """Convert existing indexed capture batches without changing any input file."""
    maps = [Path(p).resolve(strict=True) for p in map_dirs]
    captures = ([p / "capture" for p in maps] if capture_dirs is None
                else [Path(p).resolve(strict=True) for p in capture_dirs])
    require(maps and len(maps) == len(captures) and variant_id >= 0, "Invalid map/capture pairs or variant")
    dest = dataset_path(output_dir)
    require(all(not dest.is_relative_to(src / name) for src in maps for name in ("world", "save"))
            and all(not dest.is_relative_to(c) for c in captures), "Cannot write inside a source save or capture")
    with stage_dataset(dest, append=append) as writer:
        for folder, batch in zip(maps, captures):
            _import_recordings(writer, folder, batch.resolve(), variant_id)
        return writer.finish()


def merge_datasets(directories, output_dir=None):
    """Combine indexed batches, retaining source IDs, repetitions and split assignments."""
    roots = [Path(p).resolve(strict=True) for p in directories]
    dest = dataset_path(output_dir)
    require(roots and len(roots) == len(set(roots)), "Missing or duplicate dataset")
    require(all(not dest.is_relative_to(p) for p in roots), "Output is inside an input dataset")
    splits = {name: [] for name in SPLITS}
    with stage_dataset(dest) as writer:
        for root in roots:
            checks.verify_dataset(root)
            groups = {eid: name for name in SPLITS for eid in read(root / "splits" / (name + ".json"))}
            worlds = {}
            for old in checks._rows(root):
                sample = checks._load(root, old)
                wid = old["world_id"]
                if wid not in worlds:
                    worlds[wid] = writer.world(sample["world_dir"])
                cap, inst = sample["capture"], sample["instruction"]
                dst, row, metadata, label = writer.prepare(
                    worlds[wid], sample["route"], [inst], cap["config"], cap["backend"], inst["variant_id"])
                _copy_streams(sample["capture_dir"], dst)
                metadata["source"] = cap["source"]
                _dump(dst / "capture.json", dict(cap, **metadata))
                _dump(dst / "alignment.json", dict(sample["alignment"], instruction_id=label["instruction_id"]))
                writer.commit(row)
                splits[groups[old["episode_id"]]].append(row["episode_id"])
        return writer.finish(splits)
