# MC-VLN Instruction

每条路线生成完整英文导航指令 `text`，`sentences` 记录每句话覆盖的路线与事件区间。

## 指令粒度和地标

默认 `--granularity anchor` 保留每两个相邻特征点一句。可选 `--granularity decision` 在去程将 2～3 个连续直行区间合为一句，要求有完整的 `edge_distances`、实际路线保持直行，并且各区间都有明确的直行节点。自然弯道、转向、障碍所在区间（即使关闭提示）、到达终点或折返点的最后一段均独立保留。无法安全合并时维持原分段。

在仓库根目录运行。比较同一批次时用不同的输出目录，避免后一份文件覆盖前一份。

```bash
python -m mcvln.instruction --map-dir dataset/.staging/maps/map_42 --seed 42 --granularity anchor --output-dir comparisons/anchor
python -m mcvln.instruction --map-dir dataset/.staging/maps/map_42 --seed 42 --granularity decision --output-dir comparisons/decision
python -m mcvln.instruction --map-dir dataset/.staging/maps/map_42 --output-dir comparisons/decision --verify-only
```

采集该对照版本时用 `--instructions-path comparisons/decision/instructions.json`。通常省略 `--output-dir` 即可沿用默认批次路径。两种粒度均可叠加障碍提示和原路返回，Python 入口为 `InstructionConfig(..., granularity="decision")`。复验使用保存的粒度。兼容此前按锚点分句、未记录粒度的 v1 文件。

例如直行经过右侧农场和左侧农场，默认可生成 “Walk straight past the farm on your right. Continue straight past the farm on your left.”。选择 decision 时可合为 “Continue straight past the farm on your right, then past the one on your left.”。两种表述使用相同的路线坐标和事件。

生成时自动核对路线、事件及全部语言版本。任一条失败会终止整批写入，保留原文件。
本模块直接读取 `manifest.json` 和路线数据，无需再次读取可通行地图、体素数组或 Minecraft 存档。

## 原路返回任务

普通单程任务保持不变。需要考查模型能否记住去程时，给原命令加 `--return-to-start`。

```bash
python -m mcvln.instruction --map-dir dataset/.staging/maps/map_42 --seed 42 --return-to-start
```

对应的 Python 参数是 `InstructionConfig(..., return_to_start=True)`。结果单独写入所选批次的 `instructions/return_to_start.json`，保留普通的 `instructions/instructions.json` 和原始单程参考路线。此模式使用路线生成器提供的锚点和区间长度。

去程使用选定的粒度。最后一段引导到折返点，取消原先的停步要求。整个返程只给模型一句英文提示。

> Turn around and retrace your steps to the starting point, then stop.

例如去程 441 步、31 个区间，往返共 882 步、32 句。记录的 `task` 为 `return_to_start`，`turnaround_index` 是折返点的路径下标，`turnaround_anchor_id` 为原目标。折返点对应 WAYPOINT 事件，最后一句对应 RETURN_TO_START，覆盖闭区间 [441, 882]。评测时向模型提供所选版本的 `text` 和观测，参考坐标、事件及对齐信息仅用于采集或评测。

## 障碍提示

世界生成时固定木柱和矮木障碍，路线生成时记录绕行方向和跳跃位置。指令模块只控制是否把动作告诉模型。

```bash
python -m mcvln.instruction --map-dir dataset/.staging/maps/map_42 --seed 42 --obstacle-hint mixed --hint-probability 0.5
```

`off` 沿用普通导航文本。`on` 提示沿途的全部障碍。`mixed` 根据 `seed`、`world_id` 和 `route_id` 按路线抽样，同一条路线的所有语言版本共享开关。概率 0.5 表示每条路线有一半机会开启，小批次中实际数量会波动。经过障碍的路线记录及其每个语言版本都保存布尔值 `obstacle_hint`。

提示合入相邻特征点之间的原句，按行进顺序描述地标、障碍和路口动作。例如从木柱左侧经过，随后在下一个路口右转。

> Pass to the left of the wooden post, then turn right at the next intersection.

左右以接近木柱时的行进方向为准。路线指定 `either` 时只提示绕过木柱，不透露参考路线选择的侧别。遇到矮木障碍则提示跳过。开启 `--return-to-start` 后，去程最后一段仍可提示障碍，折返点不停步。返程执行参考沿同一侧原路返回，左右随朝向反转，英文只保留原有的一句返程指令。

## 1. 放置位置与运行环境

模块位于 `mcvln/instruction/`，仅使用 Python 标准库。以下命令从仓库根目录运行，沿用上游的 `mcvln` 环境。
先使用[路线生成模块](../route_generation/README.md)生成完整长路线，再将同一个地图目录传给指令模块。

| 文件 | 职责 |
| --- | --- |
| `__init__.py` | 对外导出配置、数据类型和生成接口。 |
| `__main__.py` | 提供 `python -m mcvln.instruction` 命令行入口。 |
| `config.py` | 配置输入输出路径、随机种子、版本数和组合概率。 |
| `events.py` | 关联道路、锚点和建筑，从完整路线提取导航事件。 |
| `relations.py` | 按实际出口判断路形，根据行进方向和建筑占地确定左右。 |
| `planner.py`、`intervals.py` | 选择可合并的直行区间，保留原始事件和路线下标。 |
| `templates.json` | 保存固定模板 ID、英文句式、适用条件和槽位绑定。 |
| `language.py` | 匹配相邻事件，选择模板并记录文本与事件的对应关系。 |
| `obstacles.py` | 按路线选择提示开关，把绕行或跳跃动作并入原句并核对方向。 |
| `generator.py` | 读取输入、组织批量生成、汇总结果并保存。 |
| `validation.py`、`verify.py` | 生成时逐条检查一致性，并支持只读复验已保存的文件。 |
| `README.md` | 说明接口、数据格式和调用方式。 |

## 2. 默认输入与输出

`map_dir` 是地图目录。默认选择 `map_dir/routes/` 下带 `.complete` 标记且编号最大的批次，跳过采样不足的批次。假设第一批是当前选中的批次。

| 路径 | 用途 |
| --- | --- |
| `map_dir/manifest.json` | 建筑、入口、道路节点和道路段信息。 |
| `map_dir/routes/batch_000001/routes.json` | 已生成的完整长路线。 |
| 包内 `templates.json` | 默认英文模板库。 |
| `map_dir/routes/batch_000001/instructions/instructions.json` | 该批次的单程指令。 |

没有已完成批次时，沿用旧地图的 `map_dir/routes/routes.json` 和 `map_dir/instructions/`。同一批次若需保留多份单程指令，可用不同的 `--output-dir` 或 `result.save(path)` 另存。

若路线保存在自定义目录，例如 `map_dir/easy/routes.json`，可传 `--routes-path easy/routes.json --output-dir easy/instructions`，采集时传 `--routes-path easy/routes.json --instructions-path easy/instructions/instructions.json`。自定义目录不参与默认批次选择。

下一步将同一地图目录传给[采集模块](../capture/README.md)。采集时用 `--variant-id` 选择每条路线的一份英文指令，默认选 0。采集结果写入仓库根目录的 `dataset/`。

## 3. 快速开始

### 命令行

```shell
python -m mcvln.instruction --map-dir dataset/.staging/maps/map_42 --seed 42 --num-variants 3
```

从终端回执查看实际输出位置。需要指定历史批次时，给上面的命令加 `--routes-path routes/batch_000001/routes.json`，指令默认保存到该批次的 `instructions/`。采集时也传入相同的 `--routes-path`。
添加 `--json-stdout` 可获得 JSON 回执，字段为 `num_routes`、`num_instructions`、实际 `seed`、绝对 `output_path` 和 `validation`。成功时 `validation` 为 `passed`。

| 参数 | 默认值或含义 |
| --- | --- |
| `--map-dir` | 必填，地图目录。 |
| `--manifest-path` | 默认 `manifest.json`。 |
| `--routes-path` | 默认取编号最大的已完成批次中的 `routes.json`。 |
| `--templates-path` | 默认包内 `templates.json`。 |
| `--output-dir` | 默认写入所选批次下的 `instructions/`。 |
| `--seed` | 省略时生成并记录一个实际基础种子；`0` 是有效种子。 |
| `--num-variants` | 默认 `1`，每条路线生成的版本数，至少为 `1`。 |
| `--combine-probability` | 仅无锚点区间的旧数据使用，默认 `0.5`，范围 `[0, 1]`。 |
| `--obstacle-hint` | `off`（默认）、`on` 或 `mixed`，对应 Python 参数 `obstacle_hint`。 |
| `--hint-probability` | `mixed` 模式下启用提示的路线抽样概率，默认 `0.5`，范围 `[0, 1]`，对应 Python 参数 `hint_probability`。 |
| `--json-stdout` | 使用 JSON 输出成功回执。 |
| `--granularity` | `anchor`（默认）或 `decision`。 |
| `--verify-only` | 只读复核已保存的指令。使用文件内记录的种子、粒度、变体数和组合概率。 |

路径约定：`map_dir` 相对构造配置时的工作目录解析；其他显式相对路径均相对 `map_dir` 解析。
默认模板始终取自包目录。所有生效路径在 `InstructionConfig` 中保存为绝对路径。
CLI 成功退出码为 `0`，运行错误为 `1`，参数错误为 `2`；失败信息写入 stderr。

### 复核已有指令

从项目根目录运行以下命令。第一条检查最新完整批次的单程指令，第二条检查指定批次的往返指令。仅在已生成对应文件时使用。

```bash
python -m mcvln.instruction --map-dir dataset/.staging/maps/map_42 --verify-only
python -m mcvln.instruction --map-dir dataset/.staging/maps/map_42 \
    --routes-path routes/batch_000001/routes.json --return-to-start --verify-only
```

生成时检查同一世界内路线编号是否重复、路线步数、锚点与地图位置、事件顺序和坐标、路口转向、每个版本的事件引用、句子区间、全文和终点。往返任务还检查折返点及唯一的返程提示。道路转向按路口中心线判断，路宽范围内为走到侧门而移动一格可以与路口动作不同。

只读复验用本次指定的地图、路线和模板在内存中重建指令，与已保存的事件、文本及区间逐项比较。Python 可调用 `verify_instructions(config)`。文件内旧的绝对路径不会用于读取数据。自定义模板或目录需要传入与生成时对应的 `--templates-path` 和 `--output-dir`。人工改写、模板变化或生成规则变化均可能导致复验不一致。复验失败返回非零退出码，原文件保持不变。

这些检查不能判断第一人称视角下地标是否被遮挡、同名建筑是否容易混淆，或玩家能否实际走通。此类问题仍需抽查画面或回放。

### Python 自动生成并保存

```python
from mcvln.instruction import InstructionConfig, generate_instructions

config = InstructionConfig.from_map_dir(
    "dataset/.staging/maps/map_42",
    seed=42,
    num_variants=3,
)
result = generate_instructions(config)
print(result.num_routes, result.num_instructions, result.output_path)
for item in result.instructions[:3]:
    print(item["instruction_id"], item["text"])
```

`generate_instructions(config, *, anchors=None)` 读取配置指定的输入，完成整批生成后自动保存。

### 从内存数据生成

```python
import json
from mcvln.instruction import InstructionConfig, generate_from_data

config = InstructionConfig("dataset/.staging/maps/map_42", seed=42)
manifest = json.loads(config.manifest_path.read_text(encoding="utf-8"))
routes = json.loads(config.routes_path.read_text(encoding="utf-8"))
result = generate_from_data(manifest, routes, config)
print(result.num_instructions)
result.save()
```

`generate_from_data(manifest, routes, config, *, anchors=None, templates=None)` 只生成结果，不创建输出目录或自动保存。
省略 `templates` 时读取配置中的模板文件；已有模板字典可通过该参数直接传入。
显式调用 `result.save()` 才写入默认文件；`result.save("exports/copy.json")` 按调用时的工作目录另存，不改变默认路径。

## 4. 输入数据约定

### 路线的三种外层形式

| 形式 | 内容 |
| --- | --- |
| 路线列表或迭代器 | 逐项提供完整路线字典；内存迭代器只遍历一次。 |
| 单条路线字典 | 直接提供包含 `route_id`、`path_world` 的路线。 |
| 封装字典 | `routes` 保存路线集合，可同时提供 `world_id` 和共享 `anchors`。 |

每条路线至少提供 `route_id` 和有序 `path_world`；坐标为 `[x, y, z]`，平面几何使用 XZ。
实际导航语义还需要目标与 manifest 的关联。没有可表达目标的路线不会被自动改造成另一种任务。

| 路线字段 | 用途 |
| --- | --- |
| `world_id` | 路线所属世界；缺失时采用下面的回退规则。 |
| `start_anchor_id`、`goal_anchor_id` | 起终点关联。 |
| `anchor_ids` | 路线依次经过的锚点，包括走直线的入户岔口。 |
| `road_segment_ids` | 按行进顺序提供经过的道路段。 |
| `edge_distances` | 路线模块输出的逐段移动步数，与道路段一一对应。累加后得到每段在 `path_world` 上的起止下标。 |
| `anchors`、`anchor_visits` | 路线内锚点记录，可含 `route_index`。 |
| `segment_visits` | 可选的道路区间：`road_segment_id`、`start_index`、`end_index`，下标包含两端。 |
| `start_anchor`、`goal_anchor` | 可选的显式起终点记录。 |
| `num_steps` | 如提供，原样保存到对应输出路线记录。 |

`world_id` 依次取路线字段、封装字段、`config.map_dir.name`，不从 manifest 猜测。
路线 ID 保留上游身份并转为字符串，不重新编号；整条路线会透传给事件提取函数。

### 世界语义与锚点

`manifest.buildings` 使用 `instance_id`；建筑称呼优先取 `building_ref`、`instruction_name`、`name_en`。
`building_ref` 是完整名词短语，例如 `the stone house`。缺少名称时，优先使用清单中已知的 `subcategory`，例如农田为 `the farm`，装饰物为 `the roadside decoration`。其他建筑使用 `the building`。
入口记录使用 `entrance_id` 或 `id`，接近位置使用 `approach_world_pos`。
建筑轮廓读取世界生成清单的 `footprint_xz`，也兼容 `bbox_xz`。建筑参考点可由 `landmark_world_pos`、`center_world_pos` 或 `center` 显式指定。沿街接近点（`role=street_connection`）使用“到达目标”的表达，门口模板用于实际入口。

`manifest.road_network.nodes` 使用 `node_id` 或 `id`、`kind/type`、`world_pos/position`。
道路段使用 `segment_id`、`from_node`、`to_node`，可提供 `centerline` 和完整道路称呼 `road_ref`。

共享锚点可作为显式 `anchors` 参数或封装字典的 `anchors` 提供；显式参数只要不是 `None` 就优先选用，两者不自动拼接。
共享表可为映射、列表或迭代器；迭代器一次物化后供所有路线复用。
字段包括 `anchor_id`、`source_id`、`anchor_type`、`world_pos`，建筑入口还可提供 `building_id`、`entrance_id`。
在选定共享表之后，路线内 `anchors`、`anchor_visits`、`start_anchor/goal_anchor` 依次补充或覆盖同名锚点字段。
路线专属的 `route_index` 应放在路线记录内。

## 5. 导航事件与模板

事件提取针对完整长路线执行一次，同一路线的多个语言版本共用这些事件。

| 事件类型 | 含义 |
| --- | --- |
| `FOLLOW` | 沿道路前进，`metadata.position` 为 `start` 或 `continue`。 |
| `JUNCTION` | 记录节点方向及 `slots.junction_kind`，含 `bend`、`crossroads`、`t_junction` 等。 |
| `PASS_BUILDING` | 行进中经过建筑；起终点建筑不生成 PASS，每栋建筑最多一次。 |
| `ARRIVE` | 到达终点，目标类别记录在 `metadata.goal_kind`。 |

道路自然弯曲、网格阶梯移动不逐格转换成路口转弯。真实路口即使直行也保留事件。
点事件按路线下标排序；同下标依次为 JUNCTION、按建筑 ID 排列的 PASS、ARRIVE。
FOLLOW 填充点事件之间的区间。建筑“经过”使用前后关系和邻近范围，不仅依据距离。

路网信息充分时，合并重合出口后判断路形。两条垂直道路组成自然弯道，直行经过三岔口时可用 `slots.side_road` 描述支路所在侧。建筑左右用行进方向和占地计算。若仅有推算的入口、占地横跨两侧或恰在转角，省略左右。地标提供方位参照，未做遮挡检测或图像可辨性判定。

模板库 v2 在 `edge_templates` 中增加弯道、支路、地标直行、地标转向及到达表述。原有 13 组事件模板保留如下。

| 模板组 | 数量 |
| --- | ---: |
| `FOLLOW_START` / `FOLLOW_CONTINUE` | 4 / 4 |
| `JUNCTION_TURN` / `JUNCTION_STRAIGHT` | 6 / 6 |
| `PASS_BUILDING` / `ARRIVE_ENTRANCE` | 6 / 6 |
| `FOLLOW_JUNCTION_TURN` / `FOLLOW_JUNCTION_STRAIGHT` | 4 / 2 |
| `FOLLOW_ARRIVE` | 4 |
| `ARRIVE_BUILDING` / `ARRIVE_NAMED_TARGET` | 6 / 6 |
| `FOLLOW_ARRIVE_BUILDING` / `FOLLOW_ARRIVE_NAMED_TARGET` | 4 / 4 |

组条件与模板条件共同决定候选，槽位绑定明确从当前事件窗口的哪一个事件读取。
`road_ref`、`junction_ref`、`building_ref`、`goal_ref` 均为完整名词短语，`direction` 仅在转向模板中填写 left/right。
以 Continue 或 Keep following 开头的组合模板限定在 `position=continue`；入口表达仅匹配 `building_entrance`。

## 6. 分段与模板选择

按 `edge_distances` 的累积步数切分区间。默认 anchor 为每段生成一句，decision 在规划时检查可合并的连续区间。缺少步数时，anchor 可根据有序 `anchor_ids` 及锚点的 `route_index` 或位置定位区间。相邻区间共享边界坐标，边界上的路口和建筑事件只归入到达该点的区间。

每个区间保留全部原始事件并标记从 0 开始的 `metadata.edge_index`。每个区间最多选取一个有具体称呼的沿途地标，优先使用靠近区间终点的地标，例如 “Turn left by the farm.”。地标和障碍按路径下标排序。合并后的 `STRAIGHT_RUN` 可以覆盖多个地标，`event_ids`、`event_span` 和 `path_span` 覆盖全部原始区间，`char_span` 以最终文本为准。

基础种子、`world_id`、`route_id`、`variant_id` 共同派生局部随机状态，`variant_id` 从 `0` 开始。
在相同输入、模板与实现下，可重放同一版本；其他路线的生成顺序和全局 random 状态不影响该路线结果。
省略种子时，配置对象生成一次实际种子并记录在输出中。

每条 instruction 内，按模板组及当前候选 ID 集合维护独立洗牌队列；队列取完后再洗牌。
不同轮次、不同候选集合或不同版本之间允许重复，不保证所有版本文本互不相同。

对于锚点路线，随机种子和版本只影响措辞。没有 `edge_distances` 和可用的有序锚点序列时，沿用旧版相邻事件组合逻辑。

## 7. 输出结构与对应关系

`GenerationResult` 提供 `config` 快照、`template_version`、`language`、`routes`、`output_path`，
以及 `num_routes`、`num_instructions`、按路线和版本顺序展开的 `instructions` 属性。
`to_dict()` 返回独立、可写入 JSON 的完整记录：

| 字段路径 | 内容 |
| --- | --- |
| `schema_version` | 当前为 `1`。 |
| `template_version`、`language`、`config` | 模板版本、语言及生效配置。 |
| `num_routes`、`num_instructions` | 路线数和所有语言版本总数。 |
| `routes[]` | `world_id`、`route_id`，以及原输入存在时的起终点 ID、`num_steps`。 |
| `routes[].events[]` | 该路线的一份完整事件记录。 |
| `routes[].granularity`、`routes[].instructions[].granularity` | 该路线和对应语言版本的指令粒度，旧文件缺省为 `anchor`。 |
| `routes[].instructions[]` | 多个语言版本，各含 `instruction_id`、种子、版本编号、文本和句子记录。 |
| `routes[].instructions[].sentences[]` | 模板 ID、组 ID、事件 ID、绑定槽位及文本/事件/路线区间。 |

`instruction_id` 为分别 URL 转义后的 `world_id/route_id/v000`，标识批次内的路线语言版本。
种子不进入该 ID；更换种子或模板后同一 ID 可以对应不同文本。
事件 ID 在路线内编号，使用时应同时保留世界 ID 和路线 ID。

| 区间字段 | 下标约定 |
| --- | --- |
| `route_index` | 原 `path_world` 的下标，从 `0` 开始。 |
| `path_span` | 闭区间 `[start, end]`，包含两端的路线点。 |
| `event_span` | 半开区间 `[start, end)`，定位本路线的事件数组。 |
| `char_span` | 半开区间 `[start, end)`，可直接对 instruction 文本切片。 |

字符下标使用 Python 字符索引，不是 UTF-8 字节位置或模型 token 位置。

## 8. 目标覆盖与失败行为

| `goal_kind` | 所需指称及表达 |
| --- | --- |
| `building_entrance` | `building_ref`，停在建筑入口外。 |
| `building` | `building_ref`，到达建筑，不额外声称进入或抵达入口。 |
| `road_endpoint` / `junction` / `road_node` | `goal_ref`，到达命名目标。道路端点和路口有默认称呼。 |
| `position` 或缺少所需指称 | 当前模板不支持，不自动伪造目标名称。 |

语言层找不到适用模板时抛出 `TemplateMatchError`；这是语言表达范围，不会触发场景核验。
批量生成对事件提取或语言生成异常抛出 `InstructionGenerationError`，保留 `world_id`、`route_id` 和链式原始异常。
整批生成完成后才保存，不跳过失败路线后写出部分结果。

保存先完成 JSON 序列化，再在目标目录写临时文件并以 `os.replace` 替换目标。
生成或序列化失败时，已有结果文件保持不变；显式另存不会修改默认输出位置。
