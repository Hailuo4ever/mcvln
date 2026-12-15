"""MC-VLN 英文导航指令生成模块的统一 Python 接口。

常用调用::

    from mcvln.instruction import InstructionConfig, generate_instructions

    config = InstructionConfig.from_map_dir(
        "dataset/.staging/maps/map_42",
        seed=42,
        num_variants=3,
    )
    result = generate_instructions(config)

已加载输入数据时使用 generate_from_data；需要单独处理某一阶段时，
也可直接导入事件提取和语言生成接口。导入本包只暴露这些接口，
不会读取地图、加载模板、创建输出目录或自动开始生成。
"""

from .config import InstructionConfig
from .events import (
    NavigationEvent,
    SceneContext,
    build_scene_context,
    extract_events,
)
from .language import (
    LanguageResult,
    RenderedSentence,
    TemplateMatchError,
    load_templates,
    render_instruction,
    render_variants,
)
from .generator import (
    GenerationResult,
    InstructionGenerationError,
    generate_from_data,
    generate_instructions,
)
from .verify import verify_instructions


__all__ = [
    "InstructionConfig",
    "NavigationEvent",
    "SceneContext",
    "build_scene_context",
    "extract_events",
    "LanguageResult",
    "RenderedSentence",
    "TemplateMatchError",
    "load_templates",
    "render_instruction",
    "render_variants",
    "GenerationResult",
    "InstructionGenerationError",
    "generate_from_data",
    "generate_instructions",
    "verify_instructions",
]
