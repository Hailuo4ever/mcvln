# MC-VLN 数据集

正式数据集位于仓库根目录的 `dataset/`，与 `mcvln/` 并列。同一世界只保存一份，路线引用世界，多次执行同一条路线时各自保存一份采集。训练时从 `index.jsonl` 读取样本。每行用 `episode_id` 标识样本，以 `world_id`、`route_id`、`instruction_id` 和 `capture_id` 关联各文件。没有独立的 episode 目录或打包导出选项。

```text
dataset/
├── index.jsonl
├── worlds/world_000001/
│   ├── manifest.json
│   ├── walkable_map.json
│   ├── voxels.npz
│   └── save/
│       ├── level.dat
│       └── region/
├── routes/route_000001/
│   ├── route.json
│   └── instruction.json
├── captures/capture_000001/
│   ├── capture.json
│   ├── alignment.json
│   ├── validation.json
│   ├── states.jsonl
│   ├── actions.jsonl
│   └── frames/000000.png
└── splits/
    ├── train.json
    ├── val_seen.json
    ├── val_unseen.json
    └── test.json
```

`dataset/.staging/maps/<地图名>/` 保存采集前的地图、候选路线和指令。暂存文件不会自动写入训练索引。

编号在每个数据集内从 1 开始分配。原始世界、路线和指令编号在 `capture.json` 的 `source` 中。请按索引关联，避免根据编号相同推断关系。数据集整体移动后仍可读取。

## 首次采集

在仓库根目录运行。源地图目录应包含存档、地图清单、体素和可通行地图。实时采集还需要已生成的路线与指令，以及已配置好的 MineStudio 环境。默认写入仓库根目录的 `dataset/`，允许已有 `.staging/`。省略 `--route-id` 会采集该地图的全部路线。

```bash
MINESTUDIO_GPU_RENDER=1 xvfb-run -a python -m mcvln.capture --map-dir dataset/.staging/maps/map_42 --route-id route_000006 --variant-id 0
python -m mcvln.dataset verify
```

每条路线保存一份英文指令，`--variant-id` 默认选 0。指令模块的 `--granularity anchor`（默认）按相邻特征点分句，`decision` 允许连续直行的 2～3 段合为一句。读取句子时以 `path_span` 为准。帧和动作区间左闭右开，转向期间保持当前句，开始下一段前进时切换。实际动作数比帧数少 1。不同粒度和新旧模板版本可在同一世界分别采集，分配独立的路线与指令编号，同一去程始终留在同一数据划分。

## 障碍与通过记录

世界清单的 `road_network.obstacles` 固定方块位置，`walkable_map.json` 中占用格保持不可走。`route.json` 中的 `path_world` 是用于特征点和句子对齐的道路中心线。仅与世界清单及行进方向核对通过的 `obstacles[].path_index` 可以引用占用的中心格。复现实走轨迹请读取采集的 `states.jsonl`。

绕行标签 `side` 为 `left`、`right` 或 `either`，`reference_side` 是专家实际应走的一侧。跳跃的两项均为 `null`。左右相对于当前行进方向。带障碍的指令用 `obstacle_hint` 标记是否明示。相同中心线的不同绕行标签和提示开关可分别入库，划分数据时仍在同一集合。

验收时重放控制器，核对实际跳跃动作、腾空过墙与落地、绕行方向和返程通道。逐次结果写入 `validation.json` 的 `obstacle_passages`。参见[混合障碍采集示例](../capture/README.md#障碍路线)。

## 增量采集与旧批次导入

已有正式数据时，默认拒绝覆盖。继续采集可显式加 `--append`。重复执行同一路线时，沿用原有世界、路线、指令编号和数据划分，每次采集都分配独立编号。新路线默认加入 `train`，若会导致跨集合泄漏则拒绝追加。

```bash
MINESTUDIO_GPU_RENDER=1 xvfb-run -a python -m mcvln.capture --map-dir dataset/.staging/maps/map_42 --route-id route_000007 --append
```

旧版采集批次可通过 `build` 导入。以下示例假设 `dataset/.staging/maps/map_42/capture/index.json` 存在且其中的采集已完成。首次导入时省略 `--append`。

```bash
python -m mcvln.dataset build --map-dir dataset/.staging/maps/map_42 --append
python -m mcvln.dataset verify
```

可重复指定 `--map-dir` 来合并多个旧批次。采集保存在其他位置时，按顺序为每个地图指定一个 `--capture-dir`。同一世界的同一路线有多次采集时，参考路线和英文指令必须一致。Python 调用 `build_dataset` 时用 `append=True` 追加。

采集、导入、合并都可用 `--output-dir` 指定其他数据集。显式输出路径相对当前工作目录解析。

## 合并新批次

如果已用 `--output-dir` 分别保存多批采集，可以用 `merge` 合并。以下示例将两个独立批次写入尚无正式数据的仓库根目录 `dataset/`。目标已有数据时请用 `--output-dir` 指定新目录。`merge` 不支持 `--append`。合并时统一分配编号，复用相同世界和参考路线，保留每份采集、原始编号和已有数据划分。如果合并会引起路线或世界跨集合泄漏，命令会报错，原批次保持不变。

```bash
python -m mcvln.dataset merge dataset/.staging/batches/run_01 dataset/.staging/batches/run_02
python -m mcvln.dataset verify
```

## 读取和验收

```python
from mcvln.dataset import load_sample

sample = load_sample("dataset", "episode_000001")
print(sample["instruction"]["text"])
print(sample["route"]["path_world"][0])
print(sample["capture_dir"] / "frames" / "000000.png")
print(sample["alignment"]["sentences"][0]["frame_span"])
```

`states.jsonl` 中的 `image_path` 相对于当前采集目录。验收会检查世界存档、体素、可通行地图、参考路径、指令区间、帧和动作、索引引用及数据划分。新批次默认先把全部样本编号放入 `train.json`，其余三个列表为空。正式划分后重新运行 `verify`。每个样本只分配一次，同一路线的多次采集留在同一集合。`val_seen` 使用训练世界中的其他路线，`val_unseen` 和 `test` 使用相互独立且训练时未见过的世界。
