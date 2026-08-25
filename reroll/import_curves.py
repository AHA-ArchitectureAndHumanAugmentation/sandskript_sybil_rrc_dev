# Turns one drawn curve into a 3D path resting on its assigned tile.
#
# THE POKE
# Listens on TILE_POKE_ADDRESS for a message telling it which tile a
# drawing was assigned to: {"tile_id": "tile_018"}. Not wired up to
# manager.py yet — who sends this, and what else it carries, is still to
# be decided.
#
# On a poke it takes the newest file in data/drawings/ (raw groove points,
# camera space, mm — see pathrecognition/groove_detect.py), fits + rerolls
# it onto the assigned tile's real 3D surface, resamples to
# SMOOTH_POINTS points along a degree-2 curve, builds a tangent/normal
# frame at each point, and writes the result to data/3D_curve_on_surface/
# in the same {"frames": [...], "tile_id": ...} shape as data/compas/.
#
# Run with: python import_curves.py

import json
import re
from datetime import datetime
from pathlib import Path

import zmq
from compas.data import json_dump

from reroll import (
    fit_curves_to_tile,
    load_groove_points,
    load_tile_mesh,
    mesh_to_arrays,
    reroll_polyline,
    smooth_curve,
    surface_frames,
    unroll_tile,
)

TILES_DIR = "tiles"
DRAWINGS_DIR = Path(__file__).resolve().parent.parent / "data" / "drawings"
OUTPUT_DIR = Path(__file__).resolve().parent.parent / "data" / "3D_curve_on_surface"

TILE_POKE_ADDRESS = "tcp://0.0.0.0:5559"
# Placeholder — nothing sends this yet.

SMOOTH_POINTS = 50


def newest_drawing() -> Path:
    files = sorted(DRAWINGS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime)
    if not files:
        raise FileNotFoundError(f"no drawings in {DRAWINGS_DIR}")
    return files[-1]


def to_reroll_tile_name(sybil_tile_id: str) -> str:
    # sybil's tile ids are zero-padded ("tile_018", from surfaces/*.obj);
    # reroll's meshes are not ("tile_18", from reroll/tiles/*.obj). Same
    # tile, same number, different width.
    match = re.search(r"(\d+)$", sybil_tile_id)
    if not match:
        raise ValueError(f"no tile number found in '{sybil_tile_id}'")
    return f"tile_{int(match.group(1))}"


def project_onto_tile(drawing_path: Path, sybil_tile_id: str):
    reroll_name = to_reroll_tile_name(sybil_tile_id)
    tile_path = Path(TILES_DIR) / f"{reroll_name}.obj"
    if not tile_path.exists():
        raise FileNotFoundError(f"no reroll mesh for {sybil_tile_id} at {tile_path}")

    V, F = mesh_to_arrays(load_tile_mesh(str(tile_path)))
    tile = unroll_tile(V, F, name=reroll_name)

    points2d = load_groove_points(str(drawing_path))
    fitted_points, = fit_curves_to_tile(tile, [points2d])
    points3d = reroll_polyline(tile, fitted_points)

    smoothed3d = smooth_curve(points3d, n=SMOOTH_POINTS)
    return surface_frames(tile, smoothed3d)


def save_result(frames, sybil_tile_id: str, captured_at: datetime) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = captured_at.strftime("%Y-%m-%d_%H-%M-%S")
    out_path = OUTPUT_DIR / f"{stamp}_{sybil_tile_id}.json"
    json_dump({"frames": frames, "tile_id": sybil_tile_id}, out_path)
    return out_path


def handle_poke(sybil_tile_id: str) -> Path:
    drawing_path = newest_drawing()
    print(f"[import_curves] {drawing_path.name} -> {sybil_tile_id}")

    raw = json.loads(drawing_path.read_text())
    captured_at_str = raw.get("captured_at")
    captured_at = (
        datetime.strptime(captured_at_str, "%Y-%m-%d %H:%M:%S")
        if captured_at_str else datetime.now()
    )

    frames = project_onto_tile(drawing_path, sybil_tile_id)
    out_path = save_result(frames, sybil_tile_id, captured_at)
    print(f"[import_curves] wrote {len(frames)} frame(s) to {out_path}")
    return out_path


def main():
    context = zmq.Context()
    socket = context.socket(zmq.PULL)
    socket.bind(TILE_POKE_ADDRESS)
    print(f"listening for tile pokes on {TILE_POKE_ADDRESS}")

    try:
        while True:
            raw = socket.recv_string()
            try:
                message = json.loads(raw)
            except ValueError:
                print("ignoring a poke that is not JSON")
                continue

            sybil_tile_id = message.get("tile_id")
            if not sybil_tile_id:
                print("ignoring a poke with no tile_id")
                continue

            try:
                handle_poke(sybil_tile_id)
            except (FileNotFoundError, ValueError) as e:
                print(f"ERROR: {e}")
    except KeyboardInterrupt:
        print("\nstopped.")
    finally:
        socket.close()
        context.term()


if __name__ == "__main__":
    main()
