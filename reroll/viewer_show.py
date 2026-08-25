# Opens a compas_viewer window with the unrolled net and the 3D tiles

import numpy as np
from compas.colors import Color
from compas.geometry import Polyline
from compas_viewer.scene import Tag

from reroll import (
    arrays_to_mesh,
    curves_for_tile,
    unroll_tile,
    layout_tiles_row,
    load_curves_json,
    load_tiles_from_folder,
    plane_fit_report,
    reroll_curve,
)

TILES_DIR = "tiles"
# points in this file must be in each tile's own UV space
CURVES_JSON_PATH = "tile_curves.json"
CURVE_COLORS = [Color.red(), Color.blue(), Color.green(), Color.orange(), Color.purple()]
SOLID_COLOR = Color(0.75, 0.75, 0.78)
NET_COLOR = Color(0.7, 0.85, 1.0)
TAG_HEIGHT = 15


def build_tiles():
    # Load every OBJ in TILES_DIR and unroll each one flat
    try:
        tile_data = load_tiles_from_folder(TILES_DIR)
        print(f"loaded {len(tile_data)} tile(s) from {TILES_DIR}/")
    except FileNotFoundError as e:
        print(f"DEBUG: tiles in {TILES_DIR}/ didn't load — {e}")
        raise

    flat_tiles = []
    for name, V, F in tile_data:
        report = plane_fit_report(V)
        print(f"[{name}] off-plane deviation: {report['max_deviation_pct']:.1f}% of tile size")
        flat_tiles.append(unroll_tile(V, F, name=name))
    return flat_tiles


def load_curves_safe(path: str):
    try:
        curves = load_curves_json(path)
        print(f"loaded {len(curves)} curve(s) from {path}")
        return curves
    except FileNotFoundError:
        print(f"No curves file at {path} — showing tiles with no curves.")
        return []


def net_y_offset_for(flat_tiles):
    # Move unrolled net to prevent collision with 3D surface
    all_v3d = np.vstack([flat.V3d for flat in flat_tiles])
    solid_y_max = float(all_v3d[:, 1].max())
    solid_depth = float(all_v3d[:, 1].max() - all_v3d[:, 1].min())
    net_y_min = min(flat.net_uv[:, 1].min() for flat in flat_tiles)
    padding = max(solid_depth * 0.5, 500.0)
    return solid_y_max + padding - net_y_min


def main():
    from compas_viewer import Viewer
    from compas_viewer.config import CameraConfig, Config

    #Load the tiles and curves, and lay the tiles out in a net grid
    flat_tiles = build_tiles()
    layout_tiles_row(flat_tiles, gap=40.0)
    curves = load_curves_safe(CURVES_JSON_PATH)
    net_y_offset = net_y_offset_for(flat_tiles)

    #Set up the viewer, groups 3D tiles in one group and the net in another
    viewer = Viewer(config=Config(camera=CameraConfig(near=-10.0)))
    solid_group = viewer.scene.add_group(name="3d (rerolled)")
    net_group = viewer.scene.add_group(name="net (unrolled)")

    def add_tile_mesh(group, V, F, label, tag_position, color, suffix):
        # one tile's mesh and its floating name tag
        mesh = arrays_to_mesh(V, F)
        viewer.scene.add(mesh, parent=group, name=f"{label}_{suffix}", facecolor=color, opacity=0.9)
        tag = Tag(label, position=tag_position, height=TAG_HEIGHT)
        viewer.scene.add(tag, parent=group, name=f"{label}_{suffix}_tag")

    # 3. add each tile: its 3D mesh, its flattened net mesh, and any curves
    color_i = 0
    for flat in flat_tiles:
        label = flat.name  # from the OBJ filename

        add_tile_mesh(solid_group, flat.V3d, flat.F, label, flat.V3d.mean(axis=0), SOLID_COLOR, "3d")

        net_uv = flat.net_uv  # computed once and reused below, instead of re-deriving it twice
        net_uv3 = np.column_stack([net_uv, np.zeros(len(net_uv))])
        net_uv3[:, 1] += net_y_offset
        net_center = net_uv.mean(axis=0)
        net_tag_position = (net_center[0], net_center[1] + net_y_offset, 0.0)
        add_tile_mesh(net_group, net_uv3, flat.F, label, net_tag_position, NET_COLOR, "net")

        for curve in curves_for_tile(curves, flat.name):
            color = CURVE_COLORS[color_i % len(CURVE_COLORS)]
            color_i += 1

            curve3d = reroll_curve(flat, curve)
            viewer.scene.add(Polyline(curve3d), parent=solid_group, name=f"{curve.name}_3d", linecolor=color, linewidth=4)

            net_points = flat.to_net(curve.points)
            net_points_3 = np.column_stack([net_points, np.zeros(len(net_points))])
            net_points_3[:, 1] += net_y_offset
            viewer.scene.add(Polyline(net_points_3.tolist()), parent=net_group, name=f"{curve.name}_net", linecolor=color, linewidth=4)

    viewer.show()


if __name__ == "__main__":
    main()
