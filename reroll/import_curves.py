# Fits every curve to its named tile
# [{"name": "curve_1", "tile": "tile_1", "points": [[x, y], [x, y], ...]}]
# Run with: python import_curves.py

import json

from reroll import Curve, curves_for_tile, fit_curves_to_tile, load_curves_json, load_tile_mesh, mesh_to_arrays, reroll_curve, unroll_tile

TILES_DIR = "tiles"
CURVES_SOURCE = "FakeDanielaCurve.json"
CURVES_JSON_PATH = "tile_curves.json"


def main():
    curves = load_curves_json(CURVES_SOURCE)
    print(f"loaded {len(curves)} curve(s) from {CURVES_SOURCE}")

    fitted, failed = [], []
    for tile_name in sorted({curve.tile for curve in curves}):
        tile_path = f"{TILES_DIR}/{tile_name}.obj"
        try:
            V, F = mesh_to_arrays(load_tile_mesh(tile_path))
        except FileNotFoundError:
            print(f"[{tile_name}] ERROR: no {tile_path} — skipped")
            failed.append(tile_name)
            continue

        flat = unroll_tile(V, F, name=tile_name)
        tile_curves = curves_for_tile(curves, tile_name)

        try:
            # fit every curve on this tile together, as one group, so curves
            # offset from each other stay offset from each other
            fitted_points = fit_curves_to_tile(flat, [c.points for c in tile_curves])
        except ValueError as e:
            print(f"[{tile_name}] ERROR: {e} — skipped {len(tile_curves)} curve(s)")
            failed += [c.name for c in tile_curves]
            continue

        for curve, points in zip(tile_curves, fitted_points):
            fitted_curve = Curve(tile=tile_name, points=points, name=curve.name)
            reroll_curve(flat, fitted_curve)  # confirms the fit actually works
            fitted.append(fitted_curve)
            print(f"[{tile_name}] '{curve.name}': fit OK ({len(points)} pts)")

    if not fitted:
        print("\nnothing fit — nothing was written.")
        return

    raw = [{"name": c.name, "tile": c.tile, "points": c.points.tolist()} for c in fitted]
    with open(CURVES_JSON_PATH, "w") as f:
        json.dump(raw, f, indent=2)

    print(f"\nwrote {len(fitted)} fitted curve(s) to {CURVES_JSON_PATH}")
    if failed:
        print(f"skipped {len(failed)}: {failed}")


if __name__ == "__main__":
    main()
