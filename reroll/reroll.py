# Unroll double-curved tile  and rerolling curves back onto it

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from compas.datastructures import Mesh
from compas.geometry import (
    Frame,
    Transformation,
    barycentric_coordinates,
    bestfit_frame_numpy,
    closest_points_in_cloud_numpy,
    transform_points_numpy,
)

# Load tiles: Rhino OBJ files to numpy arrays


def load_tile_mesh(filepath: str) -> Mesh:
    # Read one OBJ file
    return Mesh.from_obj(filepath)


def mesh_to_arrays(mesh: Mesh):
    # Mesh to (V, F) triangulated numpy arrays
    V, F = mesh.to_vertices_and_faces(triangulated=True)
    return np.array(V, dtype=np.float64), np.array(F, dtype=np.int64)


def arrays_to_mesh(V: np.ndarray, F: np.ndarray) -> Mesh:
    # (V, F) triangulated numpy arrays to Mesh for Compas viewer
    return Mesh.from_vertices_and_faces(V.tolist(), F.tolist())


def load_tiles_from_folder(folder: str, pattern: str = "*.obj"):
    # Load every OBJ in a folder and the tile name is grabbed from the file name
    folder_path = Path(folder)
    if not folder_path.is_dir():
        raise FileNotFoundError(
            f"Tile folder not found: {folder_path.resolve()} — "
            "export each meshed Rhino tiles here as OBJ."
        )

    paths = sorted(folder_path.glob(pattern))
    if not paths:
        raise FileNotFoundError(
            f"No '{pattern}' files in {folder_path.resolve()} — "
            "export each meshed Rhino tiles here as OBJ,."
        )

    tiles = []
    for path in paths:
        mesh = load_tile_mesh(str(path))
        V, F = mesh_to_arrays(mesh)
        tiles.append((path.stem, V, F))
    return tiles

# Unroll a tile flat using LSCM

class UnrolledTile:
    # V3d[F[i]] and UV[F[i]] are always the same triangle. one in 3D and one unrolled flat.

    def __init__(self, V3d: np.ndarray, F: np.ndarray, UV: np.ndarray, name: str = "tile"):
        self.V3d = V3d
        self.F = F
        self.UV = UV
        self.name = name
        self.net_offset = np.zeros(2)

    @property
    def net_uv(self) -> np.ndarray:
        return self.UV + self.net_offset


def _rescale_to_true_size(V3d, F, UV):
    # LSCM comes out at a random scale because of the triangulation. Rescales to mm using the median ratio of 3D edge length to unrolled edge length.
    len3d = []
    len2d = []
    for a, b, c in F:
        for i, j in ((a, b), (b, c), (c, a)):
            len3d.append(np.linalg.norm(V3d[i] - V3d[j]))
            len2d.append(np.linalg.norm(UV[i] - UV[j]))
    len3d = np.array(len3d)
    len2d = np.array(len2d)
    scale = float(np.median(len3d[len2d > 1e-12] / len2d[len2d > 1e-12]))
    return UV * scale


def unroll_tile(V3d: np.ndarray, F: np.ndarray, name: str = "tile") -> UnrolledTile:
    # Unroll one tile flat with LSCM
    try:
        from compas_libigl.parametrisation import trimesh_lsc_mapping
    except ImportError as e:
        raise ImportError(
            "unroll_tile needs the 'compas_libigl' package "
            "(pip install compas_libigl)."
        ) from e

    UV_raw = np.array(trimesh_lsc_mapping((V3d.tolist(), F.tolist())))
    UV = _rescale_to_true_size(V3d, F, UV_raw)
    return UnrolledTile(V3d=V3d, F=F, UV=UV, name=name)


def fit_tile_frame(V3d: np.ndarray) -> Frame:
    # Best-fit plane through a tile's points
    point, xaxis, yaxis = bestfit_frame_numpy(V3d)
    return Frame(point, xaxis, yaxis)


def plane_fit_report(V3d: np.ndarray, F: np.ndarray) -> dict:
    # Extra curvy tiles are split into smaller tiles to prevent distortion
    frame = fit_tile_frame(V3d)
    T = Transformation.from_change_of_basis(Frame.worldXY(), frame)
    local = np.array(transform_points_numpy(V3d, T))
    off_plane = local[:, 2]
    in_plane_extent = max(np.ptp(local[:, 0]), np.ptp(local[:, 1]))
    return {
        "max_deviation_mm": float(np.abs(off_plane).max()),
        "in_plane_extent_mm": float(in_plane_extent),
        "max_deviation_pct": float(np.abs(off_plane).max() / in_plane_extent * 100),
    }



# Reroll points from flat space back onto the 3D tile


def _to_xyz(points2d):
    return np.column_stack([points2d, np.zeros(len(points2d))])


def locate_points_2d(tile: UnrolledTile, points2d, tol: float = 1e-3):
    # Find which triangle each point is in
    points2d = np.asarray(points2d, dtype=np.float64)
    centroids = tile.UV[tile.F].mean(axis=1)
    nearest_face, _ = closest_points_in_cloud_numpy(_to_xyz(points2d), _to_xyz(centroids))

    results = []
    for p, fi in zip(points2d, nearest_face):
        face = tile.F[fi]
        w = np.array(barycentric_coordinates(p, tile.UV[face]))
        if w.min() >= -tol:
            results.append((int(fi), w))
            continue

        # if the nearest centroid's triangle didn't  contain the point go check the edges
        best = None
        for fj, face in enumerate(tile.F):
            w = np.array(barycentric_coordinates(p, tile.UV[face]))
            margin = w.min()
            if margin >= 0.0:
                best = (fj, w)
                break
            if best is None or margin > best[1].min():
                best = (fj, w)
        results.append(best if best is not None and best[1].min() >= -tol else None)

    return results


def reroll_polyline(tile: UnrolledTile, points2d, tol: float = 1e-3):
    # Map the  curve from unrolled space back onto the 3D tile
    located = locate_points_2d(tile, points2d, tol=tol)
    pts3d = []
    for p, hit in zip(points2d, located):
        if hit is None:
            raise ValueError(
                f"Point {tuple(p)} lies outside tile '{tile.name}' — draw "
                "curves so they stay on the unrolled tile they belong to."
            )
        fi, w = hit
        a, b, c = tile.V3d[tile.F[fi]]
        pts3d.append(w[0] * a + w[1] * b + w[2] * c)
    return pts3d


def reroll_point(tile: UnrolledTile, point2d, tol: float = 1e-3):
    # Map a single point from flat space back onto the 3D tile
    return reroll_polyline(tile, [point2d], tol=tol)[0]



# Curves (can be brought here through a JSON of points)


@dataclass
class Curve:
    tile: str
    points: np.ndarray  # (N, 2), in that tile's local UV space
    id: str = ""


def load_curves_json(filepath: str) -> list[Curve]:
    with open(filepath, "r") as f:
        raw = json.load(f)

    if not isinstance(raw, list):
        raise ValueError(
            f"{filepath}: expected a JSON list of curve objects, got {type(raw).__name__}."
        )

    curves = []
    for i, entry in enumerate(raw):
        missing = [k for k in ("tile", "points") if k not in entry]
        if missing:
            raise ValueError(f"{filepath}: curve #{i} is missing {missing} — got {list(entry.keys())}.")

        points = np.asarray(entry["points"], dtype=np.float64)
        if points.ndim != 2 or points.shape[1] != 2 or points.shape[0] < 2:
            raise ValueError(
                f"{filepath}: curve #{i} 'points' must be a list of at least 2 [x, y] "
                f"pairs, got shape {points.shape}."
            )
        curves.append(Curve(tile=entry["tile"], points=points, id=entry.get("id", f"curve_{i}")))

    return curves


def save_curves_json(curves: list[Curve], filepath: str) -> None:
    raw = [{"id": c.id, "tile": c.tile, "points": np.asarray(c.points).tolist()} for c in curves]
    with open(filepath, "w") as f:
        json.dump(raw, f, indent=2)


def curves_for_tile(curves: list[Curve], tile_name: str) -> list[Curve]:
    return [c for c in curves if c.tile == tile_name]


def reroll_curve(tile: UnrolledTile, curve: Curve):
    # Map one curve's points onto the tile's 3D surface
    try:
        return reroll_polyline(tile, curve.points)
    except ValueError as e:
        raise ValueError(f"curve '{curve.id}' (tile '{curve.tile}'): {e}") from e



# Lay unrolled tiles as a net for the Compas viewer


def layout_tiles_row(tiles: list[UnrolledTile], gap: float = 50.0) -> None:
    # Orient tiles so that they create the net of the overall 3D surface: fit one
    # plane through every tile's 3D points, project each tile's 3D centroid onto
    # it, and place the tile there. That keeps tiles in the same relative
    # arrangement they have on the real surface, so it's easy to tell which
    # unrolled tile is where. gap pushes tiles outward from the surface centre
    # so neighbours don't touch.
    all_V3d = np.vstack([tile.V3d for tile in tiles])
    point, plane_x, plane_y = bestfit_frame_numpy(all_V3d)

    # bestfit_frame_numpy's axes are arbitrary — pin the plane to world axes
    # instead, so the net's orientation is the same every run.
    normal = np.cross(plane_x, plane_y)
    normal /= np.linalg.norm(normal)
    world_axes = np.eye(3)
    if np.dot(normal, world_axes[np.argmax(np.abs(normal))]) < 0:
        normal = -normal

    xaxis = world_axes[0] - np.dot(world_axes[0], normal) * normal
    if np.linalg.norm(xaxis) < 1e-6:
        xaxis = world_axes[1] - np.dot(world_axes[1], normal) * normal
    xaxis /= np.linalg.norm(xaxis)
    yaxis = np.cross(normal, xaxis)

    frame = Frame(point, xaxis, yaxis)
    T = Transformation.from_change_of_basis(Frame.worldXY(), frame)

    centroids_3d = [tile.V3d.mean(axis=0) for tile in tiles]
    targets = np.array(transform_points_numpy(centroids_3d, T))[:, :2]
    center = targets.mean(axis=0)

    for tile, target in zip(tiles, targets):
        direction = target - center
        norm = np.linalg.norm(direction)
        push = direction / norm * gap if norm > 1e-9 else np.zeros(2)

        uv_center = (tile.UV.min(axis=0) + tile.UV.max(axis=0)) / 2
        tile.net_offset = target + push - uv_center
