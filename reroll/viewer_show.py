# Opens a compas_viewer window with the unrolled net and the 3D tiles

import numpy as np
from compas.colors import Color
from compas.geometry import Polyline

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
CURVES_JSON_PATH = "example_curves.json"
CURVE_COLORS = [Color.red(), Color.blue(), Color.green(), Color.orange(), Color.purple()]


def build_tiles():
    # Load every OBJ in TILES_DIR and unroll each one flat
    try:
        tile_data = load_tiles_from_folder(TILES_DIR)
        print(f"loaded {len(tile_data)} tile(s) from {TILES_DIR}/")
    except FileNotFoundError as e:
        print(f"{e}\nFalling back to made-up tiles so you can still confirm the viewer works.")
        from test_curves import saddle_tile
        from reroll import mesh_to_arrays

        tile_specs = [
            dict(cx=0.0, cy=0.0, k=15.0, name="tile_A"),
            dict(cx=300.0, cy=0.0, k=-10.0, name="tile_B"),
        ]
        tile_data = []
        for spec in tile_specs:
            mesh, _, _ = saddle_tile(cx=spec["cx"], cy=spec["cy"], k=spec["k"])
            V, F = mesh_to_arrays(mesh)
            tile_data.append((spec["name"], V, F))

    flat_tiles = []
    for name, V, F in tile_data:
        report = plane_fit_report(V, F)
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


def main():
    from compas_viewer import Viewer

    flat_tiles = build_tiles()
    layout_tiles_row(flat_tiles, gap=40.0)

    curves = load_curves_safe(CURVES_JSON_PATH)

    viewer = Viewer()
    net_group = viewer.scene.add_group(name="net (unrolled)")
    solid_group = viewer.scene.add_group(name="3d (rerolled)")

    # move the net  to the side to prevent overlap with the 3D tiles
    all_v3d = np.vstack([flat.V3d for flat in flat_tiles])
    solid_depth = float(all_v3d[:, 1].max() - all_v3d[:, 1].min())
    net_y_offset = solid_depth + 80.0

    color_i = 0
    for flat in flat_tiles:
        mesh_3d = arrays_to_mesh(flat.V3d, flat.F)
        viewer.scene.add(
            mesh_3d, parent=solid_group, name=f"{flat.name}_3d",
            facecolor=Color(0.75, 0.75, 0.78), opacity=0.9,
        )

        uv3 = np.column_stack([flat.net_uv, np.zeros(len(flat.net_uv))])
        uv3[:, 1] += net_y_offset
        mesh_flat = arrays_to_mesh(uv3, flat.F)
        viewer.scene.add(
            mesh_flat, parent=net_group, name=f"{flat.name}_net",
            facecolor=Color(0.7, 0.85, 1.0), opacity=0.9,
        )

        for curve in curves_for_tile(curves, flat.name):
            color = CURVE_COLORS[color_i % len(CURVE_COLORS)]
            color_i += 1

            curve3d = reroll_curve(flat, curve)
            poly_3d = Polyline(curve3d)
            viewer.scene.add(poly_3d, parent=solid_group, name=f"{curve.id}_3d",
                              linecolor=color, linewidth=4)

            net_points = curve.points + flat.net_offset
            net_points_3 = [[p[0], p[1] + net_y_offset, 0.0] for p in net_points]
            poly_net = Polyline(net_points_3)
            viewer.scene.add(poly_net, parent=net_group, name=f"{curve.id}_net",
                              linecolor=color, linewidth=4)

    viewer.show()


if __name__ == "__main__":
    main()
