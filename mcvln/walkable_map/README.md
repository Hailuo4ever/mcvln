# Walkable Map（可通行地图构建模块）

## 1. 模块介绍

`walkable_map` 负责将 Minecraft 世界生成模块输出的三维方块数据转换为二维可通行地图，并写入同一地图目录的 `walkable_map.json`。路线生成模块将它与 `manifest.json` 配对，验证锚点和道路连接，直接生成完整长路线。

当前世界以超平坦世界为基础，第一版仅支持固定高度的地面导航，不考虑跳跃、游泳、攀爬和多层建筑导航。

本模块采用确定性规则，不依赖生成式 AI。

## 2. 文件结构

```text
walkable_map/
├── config.py          # 扫描范围及路径配置
├── scanner.py         # 读取三维方块数据
├── walkability.py     # 判断位置是否可以通行
├── builder.py         # 构建二维 01 地图
└── README.md          # 模块说明
```

## 3. 输入数据

本模块读取世界生成模块输出的同一地图目录：

```text
demo/
├── world/             # Minecraft 世界存档
├── voxels.npz         # 三维方块数据
└── manifest.json      # 世界语义清单
```

### voxels.npz

主要字段：

| 字段 | 含义 |
|---|---|
| grid | 三维方块索引数组，形状为 (X,Y,Z) |
| origin | 世界坐标原点 |
| palette | 方块完整状态调色板 |
| block_names | 方块基础名称 |
| surface_y | 超平坦地表高度 |

### manifest.json

主要读取：

- `world.feet_y`：玩家默认脚部高度。
- `world.surface_y`：地表方块高度。
- `world.bounds`：世界空间边界。
- 其他建筑和道路信息由后续模块使用。

## 4. 核心算法

### 4.1 方块数据读取

通过 NumPy 加载 `voxels.npz`，建立统一的 `VoxelMap` 查询接口。

支持世界坐标与数组下标转换，以及方块名称和方块状态查询。

### 4.2 可通行性判断

对于玩家脚部位置 `(x,y,z)`，检查三个位置：

1. `(x,y-1,z)`：脚下必须存在安全支撑方块。
2. `(x,y,z)`：身体空间必须允许通行。
3. `(x,y+1,z)`：头部空间必须允许通行。

三个条件同时满足，当前位置标记为可通行。

生成地图中的路面按清单识别：格子须位于 `road_network.segments[].bbox_xz` 的闭区间内，地表体素的完整方块状态须与 `world.road_block` 一致。匹配的路面可支撑玩家，仍须检查身体和头部空间。其他地面以及缺少路面声明或路段的旧地图沿用原有支撑白名单。此规则用于固定高度的路网导航，复杂碰撞形状和伤害效果未建模。

### 4.3 二维地图构建

从三维方块数组中提取三个高度层，利用 NumPy 进行批量判断。

最终生成二维矩阵：

- `1`：玩家可以通行。
- `0`：玩家不能通行。

矩阵采用 `grid[z][x]` 的存储方式。

## 5. 输出数据

生成的可通行地图与输入的 `manifest.json` 位于同一地图目录：

```text
demo/
├── world/
├── voxels.npz
├── manifest.json
└── walkable_map.json
```

输出格式：

```json
{
    "world_id": "demo",
    "origin": [0, 5, 0],
    "width": 4,
    "length": 3,
    "grid": [
        [1, 1, 1, 0],
        [1, 0, 1, 1],
        [1, 1, 1, 1]
    ]
}
```

字段说明：

| 字段 | 含义 |
|---|---|
| `world_id` | 地图目录名，示例中为 `demo` |
| `origin` | 二维网格原点的世界坐标 `[min_x, feet_y, min_z]`，Y 为玩家脚部高度 |
| width | X 方向尺寸 |
| length | Z 方向尺寸 |
| `grid` | 按 `grid[z][x]` 访问，共 `length` 行，每行 `width` 列 |

世界坐标转换：

```python
world_x = x + origin[0]
world_y = origin[1]
world_z = z + origin[2]
```

## 6. 调用方式

从仓库根目录运行以下 Python 示例，读取世界生成 README 中的示例地图。

```python
from mcvln.walkable_map.config import WalkableConfig
from mcvln.walkable_map.builder import generate_walkable_map

config = WalkableConfig(
    map_dir="dataset/.staging/maps/map_42"
)

data = generate_walkable_map(config)

print("Map size:", data["width"], data["length"])
print("Output:", config.output_path)
```

## 7. 模块接口关系

| 模块 | 输入 | 默认输出（采集前均相对地图目录） |
| --- | --- | --- |
| `world_generation` | 模板库、生成参数 | `world/`、`voxels.npz`、`manifest.json` |
| `walkable_map` | `voxels.npz`、`manifest.json` | `walkable_map.json` |
| `route_generation` | `walkable_map.json`、`manifest.json` | 每次新建 `routes/batch_000001/` 等编号目录，保存 `routes.json` 和 `generation_report.json` |
| `instruction` | `manifest.json`、选中批次的 `routes.json` | 同一批次下的 `instructions/instructions.json`（英文导航指令） |
| `capture` | 地图元信息、体素、可通行地图、`world/`、路线和指令 | [数据集](../dataset/README.md)的 `dataset/index.jsonl`、共享世界、参考路线与采集结果 |

生成完整长路线的命令和 Python 示例见[路线生成 README](../route_generation/README.md)。

## 8. 当前版本限制

1. 仅支持固定高度的地面导航。
2. 仅考虑四方向移动。
3. 暂不支持跳跃、游泳、攀爬和楼梯。
4. 暂不进行连通区域筛选。
5. 暂不处理复杂方块碰撞形状。
6. 方块白名单需要结合实际使用的建筑模板进一步完善。

## 9. 后续验证

在新地图或新模板上验证时，可检查以下项目。

- 使用真实世界生成产物进行读取测试。
- 检查世界坐标与数组下标转换。
- 验证建筑墙壁、入口和道路的通行性。
- 检查地图边界和孤立可通行区域。
- 与 Minecraft 实际玩家移动结果进行对照。

本模块只负责生成物理通行性初步判断结果，不负责路线规划和导航指令生成。
