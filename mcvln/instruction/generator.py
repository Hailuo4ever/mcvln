"""串联场景、路线、导航事件与英文指令生成。

常用入口::

    config = InstructionConfig.from_map_dir(
        "dataset/.staging/maps/map_42",
        seed=42, num_variants=3,
    )
    result = generate_instructions(config)
    print(result.num_instructions, result.output_path)

generate_instructions 读取 manifest.json、选定批次的路线和模板，
完成全部路线后写入对应的指令文件。实际路径由配置决定。
generate_from_data 接收已加载的数据，只返回结果；可随后调用 result.save()。
每条路线及全部语言版本在保存前做一致性校验。通行性、可见性和回放需另行检查。

路线输入明确支持三种外层形式：
* [route, ...] 或内存中的路线迭代器；
* {"routes": [route, ...], "world_id": "demo", "anchors": ...}；
* 单条包含 route_id 的路线字典。
封装中的 world_id 和 anchors 均可省略。这些是本模块的读取约定。
每条路线完整传给事件模块，保留其 anchor_visits、segment_visits 等字段。
world_id 优先使用路线字段，其次封装字段，最后使用 config.map_dir.name。

输出的 routes 中，每条路线保存一份 events 和多个 instructions。
事件 ID 是路线局部编号，需结合 world_id、route_id 解释。instruction_id
采用 URL 转义后的 world_id/route_id/v000 格式，标识本批次内的语言版本；
它不是英文内容的指纹，改变种子或模板后同一版本编号可以对应不同文本。
"""

from __future__ import annotations

import json
import os
from copy import deepcopy
from dataclasses import dataclass
from os import PathLike
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple, Union
from urllib.parse import quote

from .config import InstructionConfig
from .events import build_scene_context, extract_events
from .language import load_templates, render_variants
from .obstacles import add_obstacle_hints, validate_obstacles
from .return_to_start import add_return_cue
from .planner import merge_straights
from .validation import check_record, check_route


__all__ = [
    "GenerationResult", "InstructionGenerationError",
    "generate_from_data", "generate_instructions",
]

PathInput = Union[str, PathLike[str]]
Record = Mapping[str, Any]
RouteInput = Union[Record, Iterable[Record]]


@dataclass
class GenerationResult:
    """一批路线的生成结果；构造本对象不会创建目录或保存文件。"""

    config: Dict[str, Any]
    template_version: str
    language: str
    routes: List[Dict[str, Any]]
    output_path: Path

    @property
    def num_routes(self) -> int:
        return len(self.routes)

    @property
    def num_instructions(self) -> int:
        return sum(len(route["instructions"]) for route in self.routes)

    @property
    def instructions(self) -> List[Dict[str, Any]]:
        """按输入路线顺序、variant_id 顺序返回扁平指令列表。"""
        return [instruction for route in self.routes for instruction in route["instructions"]]

    def to_dict(self) -> Dict[str, Any]:
        """返回 JSON 友好的独立副本；事件不会随语言版本重复保存。"""
        return {
            "schema_version": 1,
            "template_version": self.template_version,
            "language": self.language,
            "config": deepcopy(self.config),
            "num_routes": self.num_routes,
            "num_instructions": self.num_instructions,
            "routes": deepcopy(self.routes),
        }

    def save(self, path: Optional[PathInput] = None) -> Path:
        """保存完整 JSON 并返回绝对路径，已有文件在写入完成后替换。

        path=None 时使用 output_path；显式相对路径按当前工作目录解析。
        另存不会改变本对象的默认 output_path 或生成配置。序列化成功后
        才创建输出目录；临时文件与目标文件位于同一目录，避免部分覆盖。
        """
        destination = Path(self.output_path if path is None else path).expanduser().resolve()
        payload = json.dumps(self.to_dict(), ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: Optional[Path] = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="\n",
                dir=str(destination.parent), prefix="." + destination.name + ".",
                suffix=".tmp", delete=False,
            ) as stream:
                temporary_path = Path(stream.name)
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(str(temporary_path), str(destination))
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink()
                except FileNotFoundError:
                    pass
        return destination


class InstructionGenerationError(RuntimeError):
    """事件提取或语言生成失败，保留路线信息与原始异常原因。"""

    def __init__(self, world_id: str, route_id: str, cause: Exception) -> None:
        self.world_id = world_id
        self.route_id = route_id
        super().__init__(
            "Instruction generation failed for world_id={!r}, route_id={!r}: {}"
            .format(world_id, route_id, cause)
        )


def _read_json(path: PathInput) -> Any:
    with Path(path).open("r", encoding="utf-8") as stream:
        return json.load(stream)


def _unpack_routes(data: RouteInput) -> Tuple[List[Record], Optional[str], Any]:
    """处理已声明的三种外层形式，不改写单条路线内容。"""
    world_id = None
    anchors = None
    if isinstance(data, Mapping):
        if "routes" in data:
            source = data["routes"]
            world_id = data.get("world_id")
            anchors = data.get("anchors")
        elif "route_id" in data:
            source = [data]
        else:
            raise TypeError("Route input must be a route object, a route iterable, or an object with 'routes'.")
    else:
        source = data
    if isinstance(source, (Mapping, str, bytes)):
        raise TypeError("The routes collection must contain route objects, not keys or text.")
    routes: List[Record] = []
    for route in source:
        if not isinstance(route, Mapping):
            raise TypeError("Each route must be a mapping containing route_id and path_world.")
        routes.append(dict(route))
    return routes, str(world_id) if world_id is not None else None, anchors


def _shared_anchors(anchors: Any) -> Any:
    # 一次性物化共享迭代器；路线内的访问下标仍由 extract_events 合并处理。
    if anchors is None or isinstance(anchors, Mapping):
        return anchors
    return list(anchors)


def _instruction_id(world_id: str, route_id: str, variant_id: int) -> str:
    return "{}/{}/v{:03d}".format(quote(world_id, safe=""), quote(route_id, safe=""), variant_id)


def generate_from_data(
    manifest: Record, routes: RouteInput, config: InstructionConfig, *,
    anchors: Any = None, templates: Optional[Record] = None, legacy: bool = False,
) -> GenerationResult:
    """从内存数据生成全部指令，不写输出文件。

    templates 省略时读取 config.templates_path；传入模板字典时不读取文件。
    显式 anchors 优先于路线封装中的 anchors，其余合并规则沿用事件模块：
    路线内 anchors、anchor_visits、start_anchor/goal_anchor 可补充或覆盖
    共享表。共享表应保存来源和位置，路线专属 route_index 放在路线内。

    每批构建一次场景索引，每条路线提取一次事件，再调用语言模块生成
    num_variants 个版本。沿用配置中的实际 seed，不另建路线级基础种子。
    任一路线生成失败时抛出 InstructionGenerationError，并链式保留原因。
    """
    settings = config.to_dict()
    output_path = config.output_path
    route_records, batch_world_id, batch_anchors = _unpack_routes(routes)
    default_world_id = batch_world_id if batch_world_id is not None else Path(config.map_dir).name
    anchor_records = _shared_anchors(anchors if anchors is not None else batch_anchors)
    library = load_templates(config.templates_path) if templates is None else templates
    scene = build_scene_context(manifest)
    generated_routes: List[Dict[str, Any]] = []
    seen = set()
    if not route_records:
        raise ValueError("Cannot publish instructions for an empty route batch.")

    for route in route_records:
        route_id = str(route["route_id"])
        route_world_id = route.get("world_id")
        world_id = str(route_world_id) if route_world_id is not None else default_world_id
        try:
            if not world_id.strip() or route["route_id"] is None or not route_id.strip():
                raise ValueError("Missing world_id or route_id")
            if (world_id, route_id) in seen:
                raise ValueError("Duplicate route_id in the same world")
            seen.add((world_id, route_id))
            check_route(route, anchor_records, scene)
            validate_obstacles(route, None, manifest)
            events = extract_events(route, scene, anchors=anchor_records, legacy=legacy)
            variants = render_variants(
                events, library,
                world_id=world_id,
                route_id=route_id,
                seed=settings["seed"],
                num_variants=settings["num_variants"],
                combine_probability=settings["combine_probability"],
            )
        except Exception as error:
            raise InstructionGenerationError(world_id, route_id, error) from error

        record: Dict[str, Any] = {
            "world_id": world_id,
            "route_id": route_id,
            "granularity": config.granularity,
        }
        for name in ("start_anchor_id", "goal_anchor_id", "num_steps"):
            if name in route:
                record[name] = deepcopy(route[name])
        record["events"] = [event.to_dict() for event in events]
        record["instructions"] = [
            {"instruction_id": _instruction_id(world_id, route_id, variant.variant_id),
               "granularity": config.granularity, **variant.to_dict()}
            for variant in variants
        ]
        try:
            if config.return_to_start:
                add_return_cue(route, record)
            add_obstacle_hints(route, record, config)
            if config.granularity == "decision":
                merge_straights(route, record)
            check_record(route, record, config)
        except (KeyError, ValueError, IndexError, TypeError) as error:
            raise InstructionGenerationError(world_id, route_id, error) from error
        generated_routes.append(record)

    return GenerationResult(
        config=settings,
        template_version=library["template_version"],
        language=library["language"],
        routes=generated_routes,
        output_path=output_path,
    )


def generate_instructions(
    config: InstructionConfig, *, anchors: Any = None,
) -> GenerationResult:
    """按配置读取输入，生成整批指令并保存到 config.output_path。

    自动创建输出目录。读取或生成失败时，异常向调用方传播，已有输出
    保持不变；不会跳过失败路线并写出一个被当成完整结果的子集。
    """
    manifest = _read_json(config.manifest_path)
    routes = _read_json(config.routes_path)
    result = generate_from_data(manifest, routes, config, anchors=anchors)
    result.save()
    return result
