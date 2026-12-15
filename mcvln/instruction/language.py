"""把有序导航事件转换为可复现的英文指令。

本模块接收 events.py 的 NavigationEvent 或其 to_dict() 结果，读取
templates.json 中的事件窗口、条件和槽位绑定，使用局部随机状态选择句式。
不重排事件，不读取世界或路线文件，不执行场景核验。

公开接口::

    templates = load_templates(config.templates_path)
    results = render_variants(
        events, templates,
        world_id="demo_world", route_id="route_0001",
        seed=config.seed, num_variants=config.num_variants,
        combine_probability=config.combine_probability,
    )
    print(results[0].text)
    record = results[0].to_dict()

每个版本的随机状态由 [seed, world_id, route_id, variant_id] 稳定派生。
相同输入、模板与实现下，结果不受其他路线的生成顺序和全局 random 影响。
seed=None 时生成并记录实际基础种子；render_variants 的所有版本共用该种子。

一条 RenderedSentence 对应一次模板渲染，可能覆盖多个相邻事件。
event_span 和 char_span 为从 0 开始的半开区间 [start, end)；path_span
沿用 events.py 的闭区间 [start, end]。char_span 使用 Python 字符下标，
可直接用于 result.text[start:end]，不是 UTF-8 字节或 token 的下标。
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass, replace
from os import PathLike
from pathlib import Path
from secrets import randbits
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union


__all__ = [
    "RenderedSentence", "LanguageResult", "TemplateMatchError",
    "load_templates", "render_instruction", "render_variants",
]

PathInput = Union[str, PathLike[str]]
Record = Mapping[str, Any]
_MISSING = object()


@dataclass(frozen=True)
class RenderedSentence:
    """一次模板渲染及其来源；不按句号再次拆分。"""

    sentence_id: str
    text: str
    group_id: str
    template_id: str
    event_ids: Tuple[str, ...]
    event_span: Tuple[int, int]
    path_span: Tuple[int, int]
    char_span: Tuple[int, int]
    slots: Dict[str, str]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sentence_id": self.sentence_id,
            "text": self.text,
            "group_id": self.group_id,
            "template_id": self.template_id,
            "event_ids": list(self.event_ids),
            "event_span": list(self.event_span),
            "path_span": list(self.path_span),
            "char_span": list(self.char_span),
            "slots": dict(self.slots),
        }


@dataclass(frozen=True)
class LanguageResult:
    """一条路线的一个语言版本；seed 保存实际使用的基础种子。"""

    world_id: str
    route_id: str
    seed: int
    variant_id: int
    template_version: str
    language: str
    text: str
    sentences: Tuple[RenderedSentence, ...]

    @property
    def template_ids(self) -> List[str]:
        """按表达顺序返回模板 ID，允许不同洗牌轮次中出现重复。"""
        return [sentence.template_id for sentence in self.sentences]

    def to_dict(self) -> Dict[str, Any]:
        """返回可直接交给 json.dump 的记录，不执行文件写入。"""
        return {
            "world_id": self.world_id,
            "route_id": self.route_id,
            "seed": self.seed,
            "variant_id": self.variant_id,
            "template_version": self.template_version,
            "language": self.language,
            "text": self.text,
            "template_ids": self.template_ids,
            "sentences": [sentence.to_dict() for sentence in self.sentences],
        }


class TemplateMatchError(ValueError):
    """当前事件没有适用模板；不静默省略事件或补造目标名称。"""

    def __init__(self, event_index: int, event: Record) -> None:
        self.event_index = event_index
        self.event_id = event.get("event_id")
        self.event_type = event.get("type")
        self.goal_kind = event.get("metadata", {}).get("goal_kind")
        details = (
            "No applicable template at events[{}]: event_id={!r}, type={!r}"
            .format(event_index, self.event_id, self.event_type)
        )
        if self.goal_kind is not None:
            details += ", goal_kind={!r}".format(self.goal_kind)
        details += ", provided_slots={!r}.".format(sorted(event.get("slots", {})))
        super().__init__(details + " A matching group and its required bindings are needed.")


def load_templates(path: Optional[PathInput] = None) -> Dict[str, Any]:
    """读取模板 JSON；默认使用本文件同目录的 templates.json。

    自定义相对路径按当前工作目录解析。使用 InstructionConfig 时传入
    config.templates_path，该路径已由配置模块统一解析为绝对路径。
    """
    template_path = Path(__file__).with_name("templates.json") if path is None else Path(path)
    with template_path.expanduser().open("r", encoding="utf-8") as stream:
        return json.load(stream)


def _event_records(events: Iterable[Any]) -> List[Record]:
    """一次性物化输入，不修改调用方的事件。"""
    return [dict(event) if isinstance(event, Mapping) else event.to_dict() for event in events]


def _read_field(record: Record, field: str) -> Any:
    value: Any = record
    for name in field.split("."):
        if not isinstance(value, Mapping):
            return _MISSING
        value = value.get(name, _MISSING)
    return value


def _window_field(window: Sequence[Record], source: Record) -> Any:
    offset = source["event_offset"]
    if not 0 <= offset < len(window):
        return _MISSING
    return _read_field(window[offset], source["field"])


def _conditions_match(conditions: Iterable[Record], window: Sequence[Record]) -> bool:
    return all(_window_field(window, condition) in condition["one_of"] for condition in conditions)


@dataclass(frozen=True)
class _GroupMatch:
    group_id: str
    consume: int
    templates: Tuple[Record, ...]
    slots: Dict[str, str]


def _matching_groups(
    events: Sequence[Record], cursor: int, groups: Sequence[Tuple[str, Record]]
) -> Tuple[List[_GroupMatch], List[_GroupMatch]]:
    singles: List[_GroupMatch] = []
    combinations: List[_GroupMatch] = []
    for group_id, group in groups:
        event_types = group["event_types"]
        count = len(event_types)
        if not count or cursor + count > len(events):
            continue
        window = events[cursor:cursor + count]
        if any(event["type"] != expected for event, expected in zip(window, event_types)):
            continue
        if not _conditions_match(group.get("conditions", ()), window):
            continue

        slots = {}
        for name, source in group["bindings"].items():
            value = _window_field(window, source)
            if not isinstance(value, str) or not value.strip():
                break
            slots[name] = value
        else:
            templates = tuple(sorted(
                (template for template in group["templates"]
                 if _conditions_match(template.get("conditions", ()), window)),
                key=lambda template: template["template_id"],
            ))
            if templates:
                match = _GroupMatch(group_id, count, templates, slots)
                (singles if count == 1 else combinations).append(match)
    return singles, combinations


class _ShuffleCycles:
    """每个组及候选 ID 集合各自维护一个队列，取尽后重新洗牌。"""

    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.remaining: Dict[Tuple[str, Tuple[str, ...]], List[Record]] = {}

    def draw(self, match: _GroupMatch) -> Record:
        # _matching_groups 已按 template_id 排序，文件中组/模板的排列不影响结果。
        key = (match.group_id, tuple(template["template_id"] for template in match.templates))
        deck = self.remaining.get(key)
        if not deck:
            deck = list(match.templates)
            self.rng.shuffle(deck)
            self.remaining[key] = deck
        return deck.pop()


def _make_rng(seed: int, world_id: str, route_id: str, variant_id: int) -> random.Random:
    # JSON 编码保留字段边界，避免直接拼接 ID 的歧义；不使用进程随机化的 hash()。
    payload = json.dumps([seed, world_id, route_id, variant_id], ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest, "big"))


def _check_probability(combine_probability: float) -> None:
    if not 0.0 <= combine_probability <= 1.0:
        raise ValueError("combine_probability must be between 0 and 1.")


def _road_feature(slots: Record, fallback: str) -> str:
    """Use the approach-relative road shape without replacing a named goal."""
    if fallback not in ("the intersection", "the next intersection", "the bend"):
        return fallback
    if slots.get("side_road"):
        return "the next side road on your " + slots["side_road"]
    return {"bend": "the next bend", "crossroads": "the next crossroads",
            "t_junction": "the next T-junction"}.get(slots.get("junction_kind"), fallback)


def _spatial_match(window, target, landmark, groups, patterns):
    """A landmark at a decision locates it. An earlier one stays on the approach."""
    facts = target["slots"]
    slots = {}
    if landmark and landmark["slots"]["building_ref"] not in ("the roadside decoration", "the meeting point"):
        ref = landmark["slots"]["building_ref"]
        if "side" in landmark["slots"]:
            ref += " on your " + landmark["slots"]["side"]
        if landmark["route_index"] < target["route_index"]:
            slots.update(approach_ref=ref, approach_event_id=landmark["event_id"])
        else:
            slots.update(landmark_ref=ref, landmark_event_id=landmark["event_id"])
    if target["type"] == "ARRIVE":
        goal = facts.get("building_ref") or facts.get("goal_ref")
        if not goal:
            return None
        if target["metadata"]["goal_kind"] == "building_entrance":
            goal = "the entrance to " + goal
        slots["goal_ref"] = _road_feature(facts, goal)
        if "landmark_ref" in slots and facts.get("junction_kind"):
            slots["goal_ref"] += " by " + slots["landmark_ref"]
        group = "ARRIVE_AT"
    else:
        direction = slots["direction"] = facts["direction"]
        if facts.get("junction_kind") == "bend":
            group = "BEND"
            slots["nearby"] = " by " + slots["landmark_ref"] if "landmark_ref" in slots else ""
        elif "landmark_ref" in slots:
            group = "PAST_LANDMARK" if direction == "straight" else "TURN_BY"
        elif facts.get("junction_kind") == "straight" and direction == "straight":
            # Two opposite exits can still carry a legacy intersection ID.
            group = "STRAIGHT_ROAD"
        elif direction == "straight" and facts.get("side_road"):
            # Don't say "on your left" twice at the same approach. An
            # opposite-side branch remains useful for locating the crossing.
            same_side = "approach_ref" in slots and landmark["slots"].get("side") == facts["side_road"]
            group = "KEEP_STRAIGHT" if same_side else "SIDE_ROAD"
            slots["side_road"] = facts["side_road"]
        else:
            # Keep the ordinary direction templates (including custom wording).
            actions, _ = _matching_groups([target], 0, groups)
            if not actions:
                return None
            slots["junction_ref"] = _road_feature(facts, facts["junction_ref"])
            return [replace(m, consume=len(window), slots={**m.slots, **slots}) for m in actions]
    choices = tuple({"template_id": f"{group.lower()}_{i:03d}", "text": pattern}
                    for i, pattern in enumerate(patterns[group], 1))
    return [_GroupMatch(group, len(window), choices, slots)]


def _edge_matches(
    window: Sequence[Record], groups: Sequence[Tuple[str, Record]], patterns=None,
) -> List[_GroupMatch]:
    """把一条边归纳成行走和终点动作，保留原事件窗口供采集对齐。"""
    follow = window[0]
    if follow["type"] != "FOLLOW":
        raise ValueError("An anchor interval must start with a FOLLOW event")
    end = window[-1]["path_span"][1]
    target = next((e for e in window if e["type"] in ("JUNCTION", "ARRIVE")
                   and e["route_index"] == end), None)
    # 每段最多提及一处可指称的地标。路口同位置的地标用于限定路口，
    # 不把它说成到达路口前已经经过的建筑。
    landmarks = [e for e in window if e["type"] == "PASS_BUILDING"
                 and e["slots"]["building_ref"] != "the building"]
    landmark = landmarks[-1] if landmarks else None
    # A sparse edge may contain several mandatory maneuvers. Keep the full
    # legacy renderer for that case instead of dropping an intermediate turn.
    if patterns and target and not any(e["type"] == "JUNCTION" and e is not target for e in window):
        matches = _spatial_match(window, target, landmark, groups, patterns)
        if matches:
            return matches
    # 正常路线在每个路口设锚点。兼容跨过中间路口的稀疏锚点路线，
    # 依次描述沿途动作，避免只保留末尾的路口或停止动作。
    road = follow["slots"]["road_ref"]
    for event in window:
        if event["route_index"] >= end:
            break
        if event is landmark:
            road += " past " + event["slots"]["building_ref"]
        elif event["type"] == "JUNCTION":
            junction = event["slots"]["junction_ref"]
            direction = event["slots"]["direction"]
            if direction == "straight":
                road += f" straight through {junction}"
            else:
                road += f" to {junction}, turn {direction}, then follow the road"

    singles, combined = _matching_groups([follow, target] if target else [follow], 0, groups)
    matches = combined if target else singles
    # 同一条普通道路上连续直行时，直接说路口动作，避免每句重复 Follow the road。
    if target and road == "the road" and follow["metadata"]["position"] == "continue":
        actions, _ = _matching_groups([target], 0, groups)
        matches = actions or matches
    result = []
    for match in matches:
        slots = dict(match.slots)
        if "road_ref" in slots:
            slots["road_ref"] = road
        if landmark and landmark["route_index"] == end:
            if "junction_ref" in slots:
                slots["junction_ref"] += " by " + landmark["slots"]["building_ref"]
            elif "road_ref" in slots:
                slots["road_ref"] += " past " + landmark["slots"]["building_ref"]
        result.append(replace(match, consume=len(window), slots=slots))
    return result


def _render_records(
    events: Sequence[Record], templates: Record, *,
    world_id: str, route_id: str, seed: int, variant_id: int,
    combine_probability: float,
) -> LanguageResult:
    rng = _make_rng(seed, world_id, route_id, variant_id)
    cycles = _ShuffleCycles(rng)
    groups = sorted(templates["groups"].items())
    sentences: List[RenderedSentence] = []
    cursor = 0

    while cursor < len(events):
        edge = events[cursor].get("metadata", {}).get("edge_index")
        if edge is not None:
            end = cursor + 1
            while end < len(events) and events[end].get("metadata", {}).get("edge_index") == edge:
                end += 1
            candidates = _edge_matches(events[cursor:end], groups, templates.get("edge_templates"))
        else:
            # 兼容没有锚点区间的历史事件文件。
            singles, combinations = _matching_groups(events, cursor, groups)
            use_combination = bool(combinations) and (
                combine_probability == 1.0
                or (combine_probability > 0.0 and rng.random() < combine_probability)
            )
            candidates = combinations if use_combination else singles
        if not candidates:
            raise TemplateMatchError(cursor, events[cursor])
        match = candidates[0] if len(candidates) == 1 else rng.choice(candidates)
        template = cycles.draw(match)
        text = template["text"].format_map(match.slots).strip()
        slots = dict(match.slots)
        if "approach_ref" in slots:
            slots["maneuver"] = text
            text = "Go past " + slots["approach_ref"] + ", then " + text[:1].lower() + text[1:]
        window = events[cursor:cursor + match.consume]
        char_start = sentences[-1].char_span[1] + 1 if sentences else 0

        sentences.append(RenderedSentence(
            sentence_id="sentence_{:04d}".format(len(sentences) + 1),
            text=text,
            group_id=match.group_id,
            template_id=template["template_id"],
            event_ids=tuple(event["event_id"] for event in window),
            event_span=(cursor, cursor + match.consume),
            path_span=(min(event["path_span"][0] for event in window),
                       max(event["path_span"][1] for event in window)),
            char_span=(char_start, char_start + len(text)),
            slots=slots,
        ))
        cursor += match.consume

    return LanguageResult(
        world_id=world_id,
        route_id=route_id,
        seed=seed,
        variant_id=variant_id,
        template_version=templates["template_version"],
        language=templates["language"],
        text=" ".join(sentence.text for sentence in sentences),
        sentences=tuple(sentences),
    )


def render_instruction(
    events: Iterable[Any], templates: Optional[Record] = None, *,
    world_id: str, route_id: str, seed: Optional[int] = None,
    variant_id: int = 0, combine_probability: float = 0.5,
) -> LanguageResult:
    """生成一个英文版本，接受 NavigationEvent 或事件字典。

    templates 为 load_templates() 返回的字典，省略时读取默认模板文件。
    带 metadata.edge_index 的事件按相邻锚点分段，每段固定一句。
    缺少分段信息的历史事件才使用 combine_probability 概率组合。

    每个组在当前候选集合内不放回选句，用完后重新洗牌。不同轮次、不同
    候选集合或不同 variant 之间可能重复，不承诺所有版本的文字互不相同。
    找不到适用模板时抛出 TemplateMatchError；空事件序列生成空文本。
    """
    _check_probability(combine_probability)
    if variant_id < 0:
        raise ValueError("variant_id must be non-negative.")
    library = load_templates() if templates is None else templates
    actual_seed = randbits(32) if seed is None else seed
    return _render_records(
        _event_records(events), library,
        world_id=world_id, route_id=route_id, seed=actual_seed,
        variant_id=variant_id, combine_probability=combine_probability,
    )


def render_variants(
    events: Iterable[Any], templates: Optional[Record] = None, *,
    world_id: str, route_id: str, seed: Optional[int] = None,
    num_variants: int = 1, combine_probability: float = 0.5,
) -> List[LanguageResult]:
    """生成同一路线的多个版本，variant_id 依次为 0 到 num_variants-1。

    输入事件迭代器只消耗一次，默认模板只读取一次；seed=None 时基础种子
    也只生成一次。任一版本均可用记录的 seed/variant_id 和相同输入，
    单独调用 render_instruction 重现，不需要先生成前面的版本。
    """
    _check_probability(combine_probability)
    if num_variants < 1:
        raise ValueError("num_variants must be at least 1.")
    records = _event_records(events)
    library = load_templates() if templates is None else templates
    actual_seed = randbits(32) if seed is None else seed
    return [
        _render_records(
            records, library,
            world_id=world_id, route_id=route_id, seed=actual_seed,
            variant_id=variant_id, combine_probability=combine_probability,
        )
        for variant_id in range(num_variants)
    ]
