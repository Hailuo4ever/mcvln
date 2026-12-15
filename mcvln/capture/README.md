# MC-VLN Capture

加载已有 Minecraft 世界，按 `path_world` 执行前进和转向，每步保存第一人称 RGB、实际位姿和实际动作。每条路线选择一份英文指令，采集结果写入[共享世界的数据集](../dataset/README.md)。

内置后端针对 **MineStudio 1.1.6、mcprec-6.13、Python 3.10**。按已提供的 L40 环境设计，复用现有 Java 8、VirtualGL/EGL、NumPy 和 Pillow，不加载导航策略模型。

## 原路返回采集

先按[原路返回任务](../instruction/README.md)生成返程版指令，再给采集命令加同一开关。已有正式样本时，可显式增加 `--append`。

```bash
MINESTUDIO_GPU_RENDER=1 xvfb-run -a python -m mcvln.capture --map-dir dataset/.staging/maps/map_42 --route-id route_000006 --return-to-start
```

`CaptureConfig(..., return_to_start=True)` 默认读取所选批次的 `instructions/return_to_start.json`。选错单程指令会报错。显式指定返程版指令文件时也会根据任务标记执行往返。一次回放中仅在起点初始化环境，控制器沿去程参考点前进，在原目标处掉头，沿相同路径倒序走回起点。回程的 RGB、动作和位姿由游戏重新采集。

数据集保存完整往返路径。折返点只记录一次，最终目标与起点相同。`alignment.json` 的 `turnaround_frame` 是首次到达折返点的帧，最后一句从该帧开始覆盖全部掉头和返程动作。单程和对应往返样本保持在同一数据划分中。若设置了 `--max-steps`，应为往返两段和掉头预留足够的实际动作数。

## 1. 放置位置

模块位于 `mcvln/capture/`。从仓库根目录运行命令，使用[指令生成模块](../instruction/README.md)和[路线生成模块](../route_generation/README.md)处理过的同一地图目录。

| 文件 | 职责 |
| --- | --- |
| `config.py` | 路径、画面和控制参数。 |
| `models.py` | 同步观测 `Observation` 和实际位姿 `Pose`。 |
| `backend.py` | MineStudio 1.1.6 世界加载、初始化和实际环境交互。 |
| `follower.py` | 根据实际位姿顺序跟随路线，并保留原始路线索引。 |
| `recorder.py` | 流式写 PNG、状态、动作、采集元信息及对齐结果。 |
| `runner.py` | 关联路线与指令，组织整批采集。 |
| `__init__.py`、`__main__.py` | Python 统一接口和命令行入口。 |

导入包不启动游戏，不读取世界，也不下载引擎。运行真实后端时要求 MineStudio 引擎资产已经准备好；缺少资产会明确报错。

## 2. 默认文件关系

默认选择 `map_dir/routes/` 下带 `.complete` 标记且编号最大的批次。该标记只表示路线已生成齐全，采集前还需为同一批次生成指令。下表以第一批为例。

| 路径 | 含义 |
| --- | --- |
| `map_dir/world/` | Java 世界存档，含 `level.dat` 和 `region/`。 |
| `map_dir/routes/batch_000001/routes.json` | 完整路线，必须包含 `route_id` 和非空 `path_world`。 |
| `map_dir/routes/batch_000001/instructions/instructions.json` | 同一批次的单程指令。 |
| `map_dir/manifest.json`、`walkable_map.json`、`voxels.npz` | 世界与路线验收所需的地图数据，均在地图目录下。 |
| `dataset/` | 仓库根目录下的正式数据集，与 `mcvln/` 并列。 |

指定历史批次时，给采集命令加 `--routes-path routes/batch_000001/routes.json`，程序自动从该批次读取指令。指令另存时，再用 `--instructions-path` 指定对应文件。没有已完成批次时，沿用旧地图的 `map_dir/routes/routes.json` 和 `map_dir/instructions/`。

`--map-dir` 和显式 `--output-dir` 的相对路径以当前工作目录为基准。其余输入路径相对 `map_dir` 解析。配置内保存绝对路径。无障碍时直接跟随 `path_world` 中的脚部坐标 `[x,y,z]`。

### 障碍路线

障碍在生成世界时固定。路线决定从哪侧绕行，指令决定是否明说。以下命令从仓库根目录执行，首次运行请使用新的地图和采集目录。最后一步需要 MineStudio 环境。

```bash
MAP="$PWD/dataset/.staging/maps/mixed_demo"
(cd mcvln/world_generation && python -m generation generate --seed 42 --building-count 60 --topology plaza_grid --obstacle-mode mixed --output-dir "$MAP")
python -m mcvln.route_generation --map-dir "$MAP" --seed 42 --num-routes 4 --min-steps 52 --max-steps 105 --min-obstacles 2 --max-obstacles 2 --required-obstacles bypass jump --bypass-side left
python -m mcvln.instruction --map-dir "$MAP" --seed 42 --obstacle-hint on --return-to-start
python -m mcvln.capture --map-dir "$MAP" --route-id route_000001 --return-to-start --warmup-steps 210 --initial-pitch 11 --output-dir ./dataset_demo
python -m mcvln.dataset verify ./dataset_demo
```

要对比同一世界的左右绕行，保留地图，将第二条生成命令中的 `--bypass-side left` 改为 `right`，重新生成路线与指令，采集时加 `--append`。单程任务在指令和采集时都省略 `--return-to-start`。

控制器只调整障碍前后 5 格内的横向目标。木柱按行进方向的左侧或右侧绕过，折返时左右互换，走同一条物理通道。距矮墙中心约 1.5 格时发出一次前进跳跃。指令隐藏障碍时专家仍走 `reference_side`。对齐文件的 `world_pos` 保留中心线坐标，偏移点另有 `motion_target`，实际脚部位置（含跳跃高度）以 `states.jsonl` 为准。

路线输入支持数组、带 `routes` 字段的封装以及单条路线字典。`world_id` 优先取路线，其次封装，最后取地图目录名。输入 instruction 使用现有 `schema_version=1` 的 `routes[].events` 与 `routes[].instructions` 格式；按 `(world_id, route_id)` 关联，使用 `--variant-id` 选取一份英文指令。

## 3. 第一次运行

激活 `mcvln` 环境，在仓库根目录运行。下面从暂存地图 `map_42` 采集一条路线。

```bash
MINESTUDIO_GPU_RENDER=1 xvfb-run -a python -m mcvln.capture --map-dir dataset/.staging/maps/map_42 --route-id route_000001
```

外层 `xvfb-run -a` 为无头服务器创建虚拟显示，`MINESTUDIO_GPU_RENDER=1` 让 MineStudio 使用已经配置的 VirtualGL/EGL GPU 渲染路径。此命令复用已安装的 Xvfb、xauth 和 VirtualGL，不安装系统组件。

首次采集成功后，在 `dataset/index.jsonl` 和 `dataset/captures/capture_000001/` 查看结果。对已有数据集增加第二条路线时，显式传入 `--append`。

```bash
MINESTUDIO_GPU_RENDER=1 xvfb-run -a python -m mcvln.capture --map-dir dataset/.staging/maps/map_42 --route-id route_000002 --append --json-stdout
```

成功回执包含 `num_routes`、`num_completed`、关联的 `num_instructions`、`index_path` 和 `output_dir`。使用 `--json-stdout` 时，采集期间的标准输出日志重定向到 stderr，stdout 留给 JSON 回执。运行失败返回非零状态。

首次采集时，`dataset/` 内可以已有 `.staging/`。已有正式数据时，默认拒绝覆盖。若需独立采集目录，传入 `--output-dir dataset/.staging/batches/run_01` 指定新目录。省略 `--route-id` 会采集所选批次的全部路线。

## 4. Python 调用

以下示例用于首次采集。向已有数据集追加时，在 `CaptureConfig.from_map_dir` 中传入 `append=True`。

```python
from mcvln.capture import CaptureConfig, capture_routes

config = CaptureConfig.from_map_dir(
    "dataset/.staging/maps/map_42",
    route_ids=["route_000001"],
    render_width=640,
    render_height=360,
    seed=0,
)
result = capture_routes(config)
print(result.num_completed, result.num_instructions, result.index_path)
```

`capture_from_data(routes, instructions, config, *, backend=None)` 接收已经读取的路线与指令对象，但仍执行环境动作、写入结果。省略 backend 时，运行器创建并关闭内置后端；显式传入时由调用方负责关闭它。

## 5. 世界怎样载入

内置后端使用 1.1.6 附带的低层 `HumanSurvival(load_filename=...)`，不向高层 `MinecraftSim` 传入不存在的 `world_dir` 参数。

根据该版本源码及官方 mcprec-6.13 运行时的 `EnvServer` / `ReplaySender` 实现：

1. 将源世界复制到独立临时目录，忽略 `session.lock`。针对项目导出的仅含主世界的 1.16.5 超平坦存档，使用 `nbtlib` 在副本的 `level.dat` 中补齐原版下界与末地维度，使引擎可以无人值守载入地图。
2. 制作符合引擎要求的 ZIP。第一条目录项保留 `./saves/mcvln_world/`，世界文件位于 `saves/mcvln_world/level.dat`、`saves/mcvln_world/region/` 等位置。
3. 通过 `load_filename` 将 ZIP 交给引擎；每条路线重新载入同一快照。
4. 设置固定时间、天气，关闭日夜变化、天气变化和自然生物生成；这些修改只作用于运行副本。
5. 传送到原始路线起点和初始朝向，再执行预热空动作。TP 坐标使用显式小数，避免整数 XZ 被自动对齐到方块中心。
6. 从初始化后的真实观测读取位置和朝向，作为正式 `frame_0`。

源 `world/` 不被修改。后端关闭后清理私有快照。正式 `step()` 不接受聊天/传送命令，轨迹中只有实际环境动作。

在环境返回通信错误时，底层可能提供占位观测；后端会抛出运行错误，不把这些占位图像当成真实采集数据。缺少实际位姿字段时也会明确报错，不从计划坐标或发送的动作推算实际位姿。

## 6. 路线控制

初始 yaw 由首个非零 XZ 路段确定，pitch 默认水平。跟随器只考虑当前相邻目标点：

- 先沿最短角度差转向，再发送前进动作。
- 每步读取实际 XYZ/yaw/pitch，按距离和高度容差推进原路线游标。
- 越过当前点时，只有当前线段的投影、横向距离和高度满足条件才继续，避免越点后反复倒退。
- 不按全局最近点跳段，不平滑穿过路口，不改变原始路线编号。
- 单点与连续重复点可以正常结束；单点路线只有一个初始观测。

最大动作数与无前进进度的步数用于终止卡住的运行。它们不重新判断上游地图、路线或 instruction 的正确性，也不构成单独的验收模块。

## 7. 同步数据约定

采用 `frame_t -- action_t --> frame_(t+1)`：T 个实际动作对应 T+1 个观测。初始化命令和预热动作不进入正式轨迹；初始观测没有占位动作。

| 数据 | 字段与含义 |
| --- | --- |
| `Observation.rgb` | 同一步返回的原始 RGB，HxWx3 uint8。 |
| `Observation.pose` | 玩家脚部 XYZ 与真实 yaw/pitch，角度单位为度。 |
| `sim_step` | 本条路线正式环境调用编号，初始为 0。 |
| `game_tick` | 后端明确提供时记录；内置后端当前为 null。 |
| `executed_action` | 产生本观测的实际完整 env 动作，初始为 null。 |
| `camera` | `[delta_pitch, delta_yaw]`，单位为度。 |

一个 `sim_step` 表示一次环境 `step()` 调用；当前没有证据将其等同于固定的游戏 tick 数或墙钟 FPS。动作记录中的 `repeat=1` 表示一次环境调用。不得用视频播放 FPS 替代动作与帧的索引关系。

## 8. 输出内容

`worlds/` 保存共享世界，`routes/` 保存参考路径和英文指令，`captures/` 保存实际执行结果。采集时逐帧写入 PNG、`states.jsonl` 和 `actions.jsonl`，结束后写入 `capture.json` 和 `alignment.json`。每条采集验收通过后写入 `validation.json`。整个批次完成后生成 `index.jsonl` 与 `splits/`。

新编号在本数据集内唯一。原始路线编号保存在 `capture.json` 的 `source.route_id`。失败可能留下部分采集文件，训练时请使用已验证的数据集索引。详见[目录、迁移与验证](../dataset/README.md)。

## 9. 指令与帧对齐

`alignment.json` 包含路线点、事件和句子。原始 `path_span` 包含两端，`frame_span` 与 `action_span` 为左闭右开区间。相邻句子共享特征点时，在该点转向完成并开始下一段前进时切换句子。最后一帧保留终点观测，没有额外的 STOP 动作。

## 10. 常用参数

| 参数 | 默认值 |
| --- | --- |
| `--world-dir` / `--routes-path` / `--instructions-path` | 对应默认输入路径。 |
| `--output-dir` | 仓库根目录下的 `dataset/`，显式相对路径以当前工作目录为基准。 |
| `--append` | 默认关闭。显式启用后向已有数据集追加采集，保留原有编号和数据划分。 |
| `--variant-id` | 0，选择对应编号的英文指令。 |
| `--route-id` | 省略时全部路线，可重复指定多个 ID。 |
| `--render-width` / `--render-height` | 640 / 360。 |
| `--time-of-day` / `--weather` | 6000 / clear。 |
| `--initial-pitch` | 0 度。 |
| `--arrival-radius` / `--height-tolerance` | 0.20 / 0.75 方块。 |
| `--yaw-tolerance` | 6 度。 |
| `--max-yaw-step` / `--max-pitch-step` | 每次环境调用最多修正 10 / 10 度。 |
| `--warmup-steps` | 20 次初始化空动作。 |
| `--max-steps` | 每条路线最多 20000 个正式动作。 |
| `--max-steps-without-progress` | 300 次没有前进进度的动作。 |
| `--seed` | 0，记录在配置中。 |
| `--backend-factory` | 可选 `module:callable` 自定义启动器。 |

这些是初始控制参数，可根据真实环境的运动响应调整。改变采集输出目录可保留多次实验。

## 11. 自定义启动器

内置后端明确绑定 1.1.6/mcprec-6.13。已有特殊启动方式时，可用 `--backend-factory your_module:create_backend`；函数接收 `CaptureConfig`，返回实现以下方法的对象：

| 方法 | 契约 |
| --- | --- |
| `reset_route(route, *, initial_yaw, initial_pitch)` | 加载/初始化完成后返回 sim_step=0 的 Observation。 |
| `step(action)` | 执行动作，返回 sim_step+1、真实 RGB/pose 和实际 executed_action。 |
| `describe()` | 返回可序列化的后端及坐标/时间设置。 |
| `close()` | 关闭实例并释放自身资源。 |

自定义后端必须提供真实采集状态，不能将计划路线位置或模拟图片当作实际观测。

## 12. 实现依据

- [MineStudio 1.1.6 发行包](https://pypi.org/project/minestudio/1.1.6/)：`HumanSurvival`、`LoadWorldAgentStart`、`_SingleAgentEnv`、`_MultiAgentEnv` 与 CameraAction。
- [官方 SimulatorEngine](https://huggingface.co/CraftJarvis/SimulatorEngine)：mcprec-6.13 的 EnvServer / ReplaySender 世界 ZIP 加载约定。
- [MineStudio GPU 运行说明](https://craftjarvis.github.io/MineStudio/overview/getting-started.html)：既有 VirtualGL/EGL 环境的启动方式。
