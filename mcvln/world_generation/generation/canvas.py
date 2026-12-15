"""Build the single XYZ voxel grid consumed by both disk exporters."""

import numpy as np

from .rotator import read_template, rotated_blocks, world_entity

GRASS = "minecraft:grass_block[snowy=false]"


class VoxelCanvas:
    def __init__(self, spec, buildings, roads):
        boxes = [b["footprint_xz"] for b in buildings] + [s["bbox_xz"] for s in roads["segments"]]
        low = [(min(b["min"][i] for b in boxes) - spec.border_margin) // 16 * 16 for i in (0, 1)]
        high = [(max(b["max"][i] for b in boxes) + spec.border_margin) // 16 * 16 + 15 for i in (0, 1)]
        top = max(b["bbox"]["max"][1] for b in buildings)
        height = max(32, ((top + 16) // 16) * 16)
        if height > 256:
            raise ValueError("building exceeds Minecraft world height")
        self.origin = [low[0], 0, low[1]]
        self.grid = np.zeros((high[0]-low[0]+1, height, high[1]-low[1]+1), dtype=np.uint16)
        self.palette = []
        self._indices = {}
        self.entities = {}
        self.surface_y = y = spec.surface_y
        self.index("minecraft:air")
        self.grid[:, 0, :] = self.index("minecraft:bedrock")
        self.grid[:, 1:y, :] = self.index("minecraft:dirt")
        self.grid[:, y, :] = self.index(GRASS)
        road = self.index(spec.road_block)
        for segment in roads["segments"]:
            box = segment["bbox_xz"]
            x, z = box["min"]
            xx, zz = box["max"]
            self.grid[x-low[0]:xx-low[0]+1, y, z-low[1]:zz-low[1]+1] = road

    def index(self, state):
        if state not in self._indices:
            index = len(self.palette)
            if index > 65535:
                raise ValueError("voxel palette exceeds uint16")
            self._indices[state] = index
            self.palette.append(state)
        return self._indices[state]

    def paste(self, building, root, safe_lava):
        x0, y0, z0 = building["origin"]
        if list(map(int, root["size"])) != (building["size"] if building["rotation"] % 180 == 0
                                            else building["size"][::-1]):
            raise ValueError(f"template size mismatch: {building['template_id']}")
        for (x, y, z), state, entity in rotated_blocks(root, building["palette_index"],
                                                       building["rotation"], safe_lava):
            wx, wy, wz = pos = (x0 + x, y0 + y, z0 + z)
            self.grid[wx-self.origin[0], wy, wz-self.origin[2]] = self.index(state)
            if entity is None:
                self.entities.pop(pos, None)
            else:
                self.entities[pos] = world_entity(entity, pos)


def build_canvas(spec, buildings, roads, records):
    canvas = VoxelCanvas(spec, buildings, roads)
    paths = {r["template_id"]: r["structure_path"] for r in records}
    for b in buildings:
        root = read_template(spec.library / paths[b["template_id"]])
        canvas.paste(b, root, spec.safe_lava)
    ox, _, oz = canvas.origin
    for ob in roads.get("obstacles", []):
        material = canvas.index(ob["material"])
        for x, y, z in ob["blocks"]:
            if canvas.grid[x - ox, y, z - oz]:
                raise ValueError(f"{ob['obstacle_id']}: cannot overwrite an existing block")
            canvas.grid[x - ox, y, z - oz] = material
    return canvas
