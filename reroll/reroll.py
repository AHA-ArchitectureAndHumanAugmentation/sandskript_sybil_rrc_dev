# Unroll double-curved tile and reroll curves back onto it

import json
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from compas.datastructures import Mesh
from compas.geometry import barycentric_coordinates, bestfit_frame_numpy, closest_points_in_cloud_numpy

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


def _natural_sort_key(path: Path):
    # sorting tiles once unrolled
    return [int(chunk) if chunk.isdigit() else chunk for chunk in re.split(r"(\d+)", path.stem)]


def load_tiles_from_folder(folder: str, pattern: str = "*.obj"):
    # Load every OBJ in a folder and the tile name is grabbed from the file name
    folder_path = Path(folder)
    if not folder_path.is_dir():
        raise FileNotFoundError(
            f"Tile folder not found: {folder_path.resolve()} — "
            "export each meshed Rhino tiles here as OBJ."
        )

    paths = sorted(folder_path.glob(pattern), key=_natural_sort_key)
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
    # V3d[F[i]] and UV[F[i]] are always the same triangle. One in 3D and one unrolled flat.

    def __init__(self, V3d: np.ndarray, F: np.ndarray, UV: np.ndarray, name: str = "tile"):
        self.V3d = V3d
        self.F = F
        self.UV = UV
        self.name = name
        self.net_offset = np.zeros(2)

    def to_net(self, points2d) -> np.ndarray:
        # Map points given in this tile's own UV space into unrolled net space
        return np.asarray(points2d, dtype=np.float64) + self.net_offset

    @property
    def net_uv(self) -> np.ndarray:
        return self.to_net(self.UV)


def _rescale_to_true_size(V3d, F, UV):
    # LSCM comes out at a random scale because of the triangulation. Rescales to mm using the median ratio of 3D edge length to unrolled edge length.
    edges = np.concatenate([F[:, (0, 1)], F[:, (1, 2)], F[:, (2, 0)]])
    len3d = np.linalg.norm(V3d[edges[:, 0]] - V3d[edges[:, 1]], axis=1)
    len2d = np.linalg.norm(UV[edges[:, 0]] - UV[edges[:, 1]], axis=1)
    valid = len2d > 1e-12
    scale = np.median(len3d[valid] / len2d[valid])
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


def plane_fit_report(V3d: np.ndarray) -> dict:
    # Extra curvy tiles are split into smaller tiles to prevent distortion. Projects onto the tile's own best-fit plane and checks how far the surface strays off of it.
    point, xaxis, yaxis = bestfit_frame_numpy(V3d)
    zaxis = np.cross(xaxis, yaxis)
    local = (V3d - point) @ np.array([xaxis, yaxis, zaxis]).T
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
    # Find which triangle each point of the curve sits in
    points2d = np.asarray(points2d, dtype=np.float64)
    centroids = tile.UV[tile.F].mean(axis=1)
    nearest_face, _ = closest_points_in_cloud_numpy(_to_xyz(points2d), _to_xyz(centroids))

    results = []
    for p, fi in zip(points2d, nearest_face):
        w = np.array(barycentric_coordinates(p, tile.UV[tile.F[fi]]))
        if w.min() < -tol:
            all_weights = [barycentric_coordinates(p, tile.UV[face]) for face in tile.F]
            fi = int(np.argmax([min(w) for w in all_weights]))
            w = np.array(all_weights[fi])
        results.append((int(fi), w) if w.min() >= -tol else None)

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


def fit_curve_to_tile(tile: UnrolledTile, points2d, margin: float = 0.9) -> np.ndarray:
    # Scale + centre an arbitrary 2D curve onto a tile's real flattened
    # shape, so a curve authored in any coordinate space/units can be
    # dropped onto any tile without needing that tile's actual UV numbers.
    # margin (0-1) is how much of the tile's size the curve should fill.
    points2d = np.asarray(points2d, dtype=np.float64)
    src_size = np.ptp(points2d, axis=0)
    src_size[src_size < 1e-9] = 1.0  # degenerate curve on one axis

    tile_size = tile.UV.max(axis=0) - tile.UV.min(axis=0)
    scale = np.min(tile_size / src_size) * margin
    fitted = (points2d - points2d.mean(axis=0)) * scale + tile.UV.mean(axis=0)

    # a bbox-based fit can still land near a tile's real (non-rectangular)
    # edge — shrink toward the tile's centre until every point actually
    # lands inside the real shape
    tile_center = tile.UV.mean(axis=0)
    for shrink in np.linspace(1.0, 0.1, 10):
        candidate = (fitted - tile_center) * shrink + tile_center
        if all(hit is not None for hit in locate_points_2d(tile, candidate)):
            return candidate

    raise ValueError(f"couldn't fit curve inside tile '{tile.name}' even after shrinking")



# Curves (DM curves can be brought here through a JSON of points)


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
    # Arrange tiles in a grid. Every cell is sized to fit the largest tile to prevent collision.
    cols = int(np.ceil(np.sqrt(len(tiles))))
    sizes = [tile.UV.max(axis=0) - tile.UV.min(axis=0) for tile in tiles]
    cell = np.max(sizes, axis=0) + gap

    for i, tile in enumerate(tiles):
        col, row = i % cols, i // cols
        tile.net_offset = np.array([col, -row]) * cell - tile.UV.min(axis=0)
