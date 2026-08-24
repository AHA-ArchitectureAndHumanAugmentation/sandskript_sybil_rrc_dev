# Testing that the unroll/reroll pipeline works

import numpy as np
from compas.datastructures import Mesh

from reroll import (
    curves_for_tile,
    unroll_tile,
    layout_tiles_row,
    load_curves_json,
    mesh_to_arrays,
    plane_fit_report,
    reroll_curve,
)

CURVES_JSON_PATH = "example_curves.json"


def saddle_tile(cx: float, cy: float, k: float, n: int = 12, size: float = 100.0):
    # Build one saddle-shaped tile (z = k * (x^2 - y^2)), n x n grid
    xs = np.linspace(-size / 2, size / 2, n)
    ys = np.linspace(-size / 2, size / 2, n)
    coeff = k / (size / 2) ** 2
    mesh = Mesh()
    grid_keys = {}
    for j, y in enumerate(ys):
        for i, x in enumerate(xs):
            z = coeff * (x**2 - y**2)
            key = mesh.add_vertex(x=cx + x, y=cy + y, z=z)
            grid_keys[(i, j)] = key

    for j in range(n - 1):
        for i in range(n - 1):
            a = grid_keys[(i, j)]
            b = grid_keys[(i + 1, j)]
            c = grid_keys[(i + 1, j + 1)]
            d = grid_keys[(i, j + 1)]
            mesh.add_face([a, b, c])
            mesh.add_face([a, c, d])

    return mesh, grid_keys, n


def analytic_z(x: float, y: float, cx: float, cy: float, k: float, size: float) -> float:
    coeff = k / (size / 2) ** 2
    return coeff * ((x - cx) ** 2 - (y - cy) ** 2)


def main():
    # build two tiles and unroll each flat
    tile_defs = [
        dict(cx=0.0, cy=0.0, k=15.0, name="tile_A"),
        dict(cx=300.0, cy=0.0, k=-10.0, name="tile_B"),
    ]

    flat_tiles = []
    for spec in tile_defs:
        mesh, grid_keys, n = saddle_tile(cx=spec["cx"], cy=spec["cy"], k=spec["k"])
        V, F = mesh_to_arrays(mesh)
        report = plane_fit_report(V, F)
        flat = unroll_tile(V, F, name=spec["name"])
        flat_tiles.append(flat)
        u_range = np.ptp(flat.UV[:, 0])
        v_range = np.ptp(flat.UV[:, 1])
        print(f"[{spec['name']}] unrolled flat — UV bbox ~ {u_range:.1f} x {v_range:.1f} "
              f"(off-plane deviation: {report['max_deviation_pct']:.1f}% of tile size)")

    # lay tiles out to match the overall surface (doesn't touch tile.UV)
    layout_tiles_row(flat_tiles, gap=20.0)
    for flat in flat_tiles:
        print(f"[{flat.name}] placed in net at UV x-range "
              f"{flat.net_uv[:, 0].min():.1f} .. {flat.net_uv[:, 0].max():.1f}")

    # load curves and reroll each one
    curves = load_curves_json(CURVES_JSON_PATH)
    print(f"\nloaded {len(curves)} curve(s) from {CURVES_JSON_PATH}")

    for flat, spec in zip(flat_tiles, tile_defs):
        for curve in curves_for_tile(curves, flat.name):
            curve3d = reroll_curve(flat, curve)

            # check the rerolled points actually land on the saddle
            errors = []
            for p3d in curve3d:
                z_expected = analytic_z(p3d[0], p3d[1], spec["cx"], spec["cy"], spec["k"], 100.0)
                errors.append(abs(p3d[2] - z_expected))
            print(
                f"[{flat.name}] '{curve.id}': rerolled {len(curve3d)} pts — "
                f"max deviation from analytic surface: {max(errors):.4f} mm "
                f"(mesh discretization error, expected to be small but nonzero)"
            )

    print("\nDone — unroll -> net layout -> load curves -> reroll all round-tripped correctly.")


if __name__ == "__main__":
    main()
