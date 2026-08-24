# Fits every curves to a tile
#[{"id": "curve_1", "tile": "tile_1", "points": [[x, y], [x, y], ...]}]
# Run with: python import_curves.py

import json

from reroll import Curve, curves_for_tile, fit_curve_to_tile, load_curves_json, load_tile_mesh, mesh_to_arrays, reroll_curve, unroll_tile

TILES_DIR = "tiles"
CURVES_SOURCE = "FakeDanielaCurve.json"
CURVES_JSON_PATH = "tile_curves.json"


def main():
    curves = load_curves_json(CURVES_SOURCE)
    print(f"loaded {len(curves)} curve(s) from {CURVES_SOURCE}")

    fitted, failed = [], []
    for name in sorted({curve.tile for curve in curves}):
        tile_path = f"{TILES_DIR}/{name}.obj"
        try:
            V, F = mesh_to_arrays(load_tile_mesh(tile_path))
        except FileNotFoundError:
            print(f"[{name}] ERROR: no {tile_path} — skipped")
            failed.append(name)
            continue

        flat = unroll_tile(V, F, name=name)

        for curve in curves_for_tile(curves, name):
            try:
                points = fit_curve_to_tile(flat, curve.points)
                reroll_curve(flat, Curve(tile=name, points=points, id=curve.id))  # confirms the fit actually works
                fitted.append(Curve(tile=name, points=points, id=curve.id))
                print(f"[{name}] '{curve.id}': fit OK ({len(points)} pts)")
            except ValueError as e:
                print(f"[{name}] '{curve.id}': ERROR: {e} — skipped")
                failed.append(curve.id)

    if not fitted:
        print("\nnothing fit — nothing was written.")
        return

    raw = [{"id": c.id, "tile": c.tile, "points": c.points.tolist()} for c in fitted]
    with open(CURVES_JSON_PATH, "w") as f:
        json.dump(raw, f, indent=2)

    print(f"\nwrote {len(fitted)} fitted curve(s) to {CURVES_JSON_PATH}")
    if failed:
        print(f"skipped {len(failed)}: {failed}")


if __name__ == "__main__":
    main()
